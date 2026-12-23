"""`ts semantic backup` and `semantic_sync/backup.py`: the pre-import re-check and the
dated backup of the Model an update import overwrites (PR #804 review, blocker 2).
Offline; every fixture is synthetic (ACME_SALES over ORDERS and CUSTOMERS)."""
from __future__ import annotations

import copy
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from ts_cli.cli import app
from ts_cli.semantic_sync.backup import (
    ExportError,
    backup_names,
    export_model,
    model_differences,
)
from ts_cli.semantic_sync.store import ENV_HOME, save_store, store_path

from ansi import plain  # CI forces colour; Rich splits option names in usage errors

from runners import msg_runner, runner  # noqa: E402  (BL-139: one definition, see runners.py)
from tests.semantic_sync.fixtures import MODEL_GUID, export_items, model_doc, table_doc

OTHER_GUID = "00000000-0000-4000-8000-00000000a999"
SCOPE = ("--profile", "dev", "--org", "Primary")


@pytest.fixture(autouse=True)
def store_root(tmp_path, monkeypatch):
    # backup marks the Model's store record; pinned here so no test can reach ~/.claude
    monkeypatch.setenv(ENV_HOME, str(tmp_path / "store"))
    return tmp_path / "store"


def _export(doc=None, *, tables=("ORDERS", "CUSTOMERS"), info=None) -> list[dict]:
    items = export_items(model_doc() if doc is None else doc, [table_doc(t) for t in tables])
    if info is not None:
        items[0]["info"] = info
    return items


def _file(path: Path, items) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items), encoding="utf-8")
    return path


def _backup(tmp: Path, export, *extra, fresh=None, guid=MODEL_GUID, run=runner):
    args = ["semantic", "backup", "--export", str(_file(tmp / "in" / "current.json", export)),
            "--model-guid", guid, *SCOPE, "--backup-dir", str(tmp / "backups"), *extra]
    if fresh is not None:
        args += ["--fresh", str(_file(tmp / "in" / "pre-import.json", fresh))]
    return run.invoke(app, args)


# --- backup.py -----------------------------------------------------------------------------

def test_export_model_finds_the_one_model_and_its_guid():
    doc, guid = export_model(_export())
    assert guid == MODEL_GUID and doc["model"]["name"] == "ACME_SALES"


@pytest.mark.parametrize("items, reason", (
    ({"type": "model"}, "JSON array"),
    ([], "found 0"),
    (_export() + _export(tables=()), "found 2"),
    ([{"type": "model", "guid": MODEL_GUID, "tml": {"table": {}}}], "not a Model TML"),
    ([{"type": "model", "guid": "", "tml": model_doc(guid=None)}], "no guid"),
))
def test_export_model_refuses_what_is_not_one_model(items, reason):
    with pytest.raises(ExportError, match=reason):
        export_model(items)


def test_no_differences_ignores_key_order():
    doc = model_doc()
    reordered = json.loads(json.dumps({k: doc[k] for k in reversed(list(doc))}))
    reordered["model"] = {k: doc["model"][k] for k in reversed(list(doc["model"]))}
    assert model_differences(doc, reordered) == []


def test_differences_name_each_path():
    before, after = model_doc(), model_doc()
    after["model"]["columns"][1]["description"] = "Edited in ThoughtSpot"
    after["model"]["columns"][0]["properties"]["ai_context"] = "new key"
    del after["model"]["description"]
    after["model"]["formulas"].append({"id": "formula_X", "name": "X", "expr": "1"})
    assert model_differences(before, after) == [
        "model.columns[0].properties.ai_context",
        "model.columns[1].description",
        "model.formulas (1 entries, now 2)",
        "model.description",
    ]


def test_a_value_of_another_type_differs():
    before, after = model_doc(), model_doc()
    after["model"]["properties"]["is_bypass_rls"] = 0  # False == 0 in Python
    assert model_differences(before, after) == ["model.properties.is_bypass_rls"]


def test_backup_names_are_dated_in_utc_and_numbered_after_the_first():
    when = datetime(2026, 12, 13, 9, 5, 7, tzinfo=timezone.utc)
    assert backup_names(MODEL_GUID, when) == (
        f"{MODEL_GUID}-20261213T090507Z.export.json", f"{MODEL_GUID}-20261213T090507Z.model.tml")
    assert backup_names(MODEL_GUID, when, 2)[1] == f"{MODEL_GUID}-20261213T090507Z-2.model.tml"


# --- ts semantic backup --------------------------------------------------------------------

def test_unchanged_model_writes_the_dated_backup(tmp_path):
    export = _export(info={"name": "ACME_SALES", "status": {"status_code": "OK"}})
    fresh = _export(info={"name": "ACME_SALES", "status": {"status_code": "OK", "n": 2}})
    fresh[1]["tml"]["table"]["columns"] = [{"name": "NEW"}]  # a Table change is not compared
    result = _backup(tmp_path, export, fresh=fresh)
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["checked"] is True and out["changed"] is False and out["model_guid"] == MODEL_GUID
    backup = out["backup"]
    exported = Path(backup["export"])
    assert exported.read_bytes() == (tmp_path / "in" / "current.json").read_bytes()
    model_tml = yaml.safe_load(Path(backup["model_tml"]).read_text(encoding="utf-8"))
    assert model_tml == model_doc()
    assert next(iter(model_tml)) == "guid"  # at the root, first: an in-place update
    assert exported.parent == (tmp_path / "backups").resolve()
    assert exported.name.startswith(f"{MODEL_GUID}-") and exported.name.endswith("Z.export.json")


def test_a_changed_model_exits_3_and_writes_nothing(tmp_path):
    fresh_doc = model_doc()
    fresh_doc["model"]["columns"][1]["description"] = "Edited during the review"
    result = _backup(tmp_path, _export(), fresh=_export(fresh_doc))
    assert result.exit_code == 3
    out = json.loads(result.stdout)
    assert out["changed"] is True and out["backup"] is None
    assert out["differences"] == ["model.columns[1].description"] and out["more"] == 0
    assert not (tmp_path / "backups").exists()


def test_a_changed_model_says_so_on_stderr(tmp_path):
    fresh_doc = model_doc(description="Edited during the review")
    result = _backup(tmp_path, _export(), fresh=_export(fresh_doc), run=msg_runner)
    assert result.exit_code == 3
    assert "changed in ThoughtSpot" in result.output and "nothing written" in result.output


def test_more_than_twenty_differences_are_counted(tmp_path):
    fresh_doc = model_doc()
    for i, column in enumerate(fresh_doc["model"]["columns"]):
        column["properties"].update({f"k{n}": n for n in range(6)})
    result = _backup(tmp_path, _export(), fresh=_export(fresh_doc))
    out = json.loads(result.stdout)
    assert len(out["differences"]) == 20 and out["more"] == 4


def test_without_fresh_it_backs_up_any_export_unchecked(tmp_path):
    # the restore path: pull the Model TML out of an --associated export
    result = _backup(tmp_path, _export())
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["checked"] is False and out["changed"] is False
    assert yaml.safe_load(Path(out["backup"]["model_tml"]).read_text(encoding="utf-8")) \
        == model_doc()


def test_the_export_is_copied_byte_for_byte(tmp_path):
    source = tmp_path / "in" / "current.json"
    source.parent.mkdir(parents=True)
    source.write_bytes(json.dumps(_export(), indent=1).replace("\n", "\r\n").encode("utf-8"))
    result = runner.invoke(app, ["semantic", "backup", "--export", str(source), "--model-guid",
                                 MODEL_GUID, *SCOPE, "--backup-dir", str(tmp_path / "backups")])
    assert result.exit_code == 0, result.output
    assert Path(json.loads(result.stdout)["backup"]["export"]).read_bytes() == source.read_bytes()


def test_a_model_tml_without_a_guid_gets_the_items_guid(tmp_path):
    items = _export(model_doc(guid=None))
    items[0]["guid"] = MODEL_GUID
    out = json.loads(_backup(tmp_path, items).stdout)
    model_tml = yaml.safe_load(Path(out["backup"]["model_tml"]).read_text(encoding="utf-8"))
    assert model_tml["guid"] == MODEL_GUID


def test_a_second_backup_in_the_same_second_never_overwrites(tmp_path, monkeypatch):
    frozen = datetime(2026, 12, 13, 9, 5, 7, tzinfo=timezone.utc)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen

    import ts_cli.commands.semantic_backup as mod
    monkeypatch.setattr(mod, "datetime", _Frozen)
    first = json.loads(_backup(tmp_path, _export()).stdout)["backup"]
    second = json.loads(_backup(tmp_path, _export()).stdout)["backup"]
    assert first["model_tml"] != second["model_tml"]
    assert Path(second["model_tml"]).name.endswith("Z-1.model.tml")
    assert len(list((tmp_path / "backups").iterdir())) == 4


@pytest.mark.parametrize("which", ("--export", "--fresh"))
def test_another_models_export_exits_1(tmp_path, which):
    other = _export(model_doc(guid=OTHER_GUID))
    export, fresh = (other, _export()) if which == "--export" else (_export(), other)
    result = _backup(tmp_path, export, fresh=fresh, run=msg_runner)
    assert result.exit_code == 1
    assert which in result.output and OTHER_GUID in result.output
    assert "Traceback" not in result.output and not (tmp_path / "backups").exists()


def test_an_unreadable_export_exits_1(tmp_path):
    args = ["semantic", "backup", "--export", str(tmp_path / "missing.json"),
            "--model-guid", MODEL_GUID, *SCOPE, "--backup-dir", str(tmp_path / "backups")]
    result = msg_runner.invoke(app, args)
    assert result.exit_code == 1 and "--export" in result.output
    assert "Traceback" not in result.output


def test_a_blank_model_guid_exits_1(tmp_path):
    result = _backup(tmp_path, _export(), guid="  ", run=msg_runner)
    assert result.exit_code == 1 and "--model-guid" in result.output


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="POSIX permissions")
def test_an_unwritable_backup_dir_exits_1_leaving_no_file(tmp_path):
    backups = tmp_path / "backups"
    backups.mkdir()
    backups.chmod(0o500)
    try:
        result = _backup(tmp_path, _export(), run=msg_runner)
    finally:
        backups.chmod(0o700)
    assert result.exit_code == 1 and "--backup-dir" in result.output
    assert list(backups.iterdir()) == []


@pytest.mark.parametrize("where", ("a file", "under a file"))
def test_a_backup_dir_that_cannot_be_created_exits_1_in_one_line(tmp_path, where):
    # PR #804 re-review nit: the mkdir ran outside the error handling, so this was a
    # FileExistsError / NotADirectoryError traceback, not the one-line failure
    blocker = tmp_path / "backups"
    blocker.write_text("not a directory", encoding="utf-8")
    target = blocker if where == "a file" else blocker / "inner"
    args = ["semantic", "backup", "--export",
            str(_file(tmp_path / "in" / "current.json", _export())), "--model-guid",
            MODEL_GUID, *SCOPE, "--backup-dir", str(target)]
    result = msg_runner.invoke(app, args)
    assert result.exit_code == 1, result.output
    assert "cannot create --backup-dir" in result.output
    assert "Traceback" not in result.output and len(result.output.strip().splitlines()) == 1
    assert blocker.read_text(encoding="utf-8") == "not a directory"


# --- the last-sync record is marked "import attempted" (PR #804 re-review, blocker 1) -------
# The mark moved from the merge to the import: backup runs just before every update import,
# so it marks the record; `ts semantic record` clears it after a successful import.

def _record() -> Path:
    path = store_path("dev", "Primary", MODEL_GUID)
    save_store(path, proposed_tml=model_doc(), instructions=None,
               identity={"order_count": "formula_Order Count"},
               source={"source": "databricks", "name": "acme.sales.orders_mv"})
    return path


def _mark(path: Path):
    return json.loads(path.read_text(encoding="utf-8")).get("pending")


def test_a_backup_marks_the_record_import_attempted(tmp_path):
    path = _record()
    result = _backup(tmp_path, _export(), fresh=_export())
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["record"] == {"path": str(path), "marked": True}
    assert _mark(path)["import"] == "attempted"


def test_a_backup_without_fresh_marks_too(tmp_path):
    # the restore and a hand export run the same command before their import
    path = _record()
    assert json.loads(_backup(tmp_path, _export()).stdout)["record"]["marked"] is True
    assert _mark(path) is not None


def test_a_backup_with_no_record_marks_nothing(tmp_path, store_root):
    out = json.loads(_backup(tmp_path, _export()).stdout)
    assert out["record"]["marked"] is False and out["backup"] is not None
    assert not store_root.exists()


def test_a_changed_model_marks_nothing(tmp_path):
    # Step 11's exit 3: nothing is imported, so the record stays the base
    path = _record()
    text = path.read_text(encoding="utf-8")
    fresh_doc = model_doc(description="Edited during the review")
    assert _backup(tmp_path, _export(), fresh=_export(fresh_doc)).exit_code == 3
    assert path.read_text(encoding="utf-8") == text


def test_a_failed_backup_marks_nothing(tmp_path):
    path = _record()
    text = path.read_text(encoding="utf-8")
    other = _export(model_doc(guid=OTHER_GUID))
    assert _backup(tmp_path, other, run=msg_runner).exit_code == 1
    assert path.read_text(encoding="utf-8") == text


def test_a_mark_that_cannot_be_written_exits_1_and_leaves_no_backup(tmp_path, monkeypatch):
    import ts_cli.commands.semantic_backup as mod

    def _refuse(path):
        raise PermissionError(13, "Permission denied", str(path))

    path = _record()
    monkeypatch.setattr(mod, "mark_import_attempted", _refuse)
    result = _backup(tmp_path, _export(), fresh=_export(), run=msg_runner)
    assert result.exit_code == 1
    assert "cannot mark the last-sync record" in result.output
    assert "do not import" in result.output and "Traceback" not in result.output
    assert list((tmp_path / "backups").iterdir()) == []
    assert _mark(path) is None


@pytest.mark.parametrize("missing", ("--profile", "--org"))
def test_profile_and_org_are_required(tmp_path, missing):
    args = ["semantic", "backup", "--export", str(_file(tmp_path / "in" / "c.json", _export())),
            "--model-guid", MODEL_GUID, "--backup-dir", str(tmp_path / "backups")]
    args += [a for pair in zip(SCOPE[::2], SCOPE[1::2]) if pair[0] != missing for a in pair]
    result = msg_runner.invoke(app, args)
    assert result.exit_code == 2 and missing in plain(result)
    assert not (tmp_path / "backups").exists()
