"""`ts semantic merge` and `ts semantic record` through the CLI (Typer's CliRunner; no
network). Every fixture is synthetic: ACME_SALES over ORDERS and CUSTOMERS. The store root
is a tmp directory, set through TS_SEMANTIC_SYNC_HOME, so no test touches ~/.claude.

`runner` keeps stdout apart for the JSON; `msg_runner` mixes in stderr for messages
(tests/runners.py says why no test asserts both)."""
from __future__ import annotations

import copy
import json
import os
import re
import stat
from pathlib import Path

import pytest
import yaml
from ts_cli.cli import app
from ts_cli.semantic_sync.store import ENV_HOME, store_path
from ts_cli.tml_common import dump_tml_yaml

from runners import msg_runner, runner  # noqa: E402  (BL-139: one definition, see runners.py)
from tests.semantic_sync.fixtures import (
    MODEL_GUID,
    TABLE_GUIDS,
    export_items,
    model_doc,
    table_doc,
)
# aliased so pytest does not collect the class a second time here
from tests.test_databricks_build_model import TestGoldenEcommerce as _GoldenEcommerce

OTHER_GUID = "00000000-0000-4000-8000-00000000a999"
SOURCE_NAME = "acme.sales.orders_mv"
PROFILE = ("--profile", "dev", "--org", "Primary")
AMOUNT = "column:ORDERS::AMOUNT"
COUNT_ID = "formula_Order Count"
PER_ORDER_ID = "formula_Amount per Order"
OUTPUTS = ("merged.model.tml", "merged-instructions.json", "merge-report.json",
           "merged-identity.json", "next-base.json", "import-steps.md")
F = {"column": ["MV Filter"], "oper": "in", "values": ["true"]}
SCOPED = dict(F, apply_on_tables=["ORDERS"])  # ThoughtSpot scoped the source's filter


@pytest.fixture(autouse=True)
def store_root(tmp_path, monkeypatch):
    root = tmp_path / "store"
    monkeypatch.setenv(ENV_HOME, str(root))
    return root


# --- synthetic inputs ----------------------------------------------------------------------

def _source_doc(count_title: str = "Order Count") -> dict:
    """A build-model Model (no guid): Order Count, and Amount per Order, which references
    it by id. Formula ids follow the display titles, as the Databricks build names them."""
    count_id = f"formula_{count_title}"
    doc = model_doc(guid=None)
    model = doc["model"]
    model["formulas"] = [
        {"id": count_id, "name": count_title, "expr": "unique count ( [ORDERS::ORDER_ID] )"},
        {"id": PER_ORDER_ID, "name": "Amount per Order",
         "expr": f"sum ( [ORDERS::AMOUNT] ) / [{count_id}]"},
    ]
    for column in model["columns"]:
        if column.get("formula_id") == COUNT_ID:
            column.update(name=count_title, formula_id=count_id)
    model["columns"].append({"name": "Amount per Order", "formula_id": PER_ORDER_ID,
                             "properties": {"column_type": "MEASURE"}})
    return doc


def _identity(count_title: str = "Order Count", *, mv_filter: bool = False) -> dict:
    formulas = {f"formula_{count_title}": "order_count", PER_ORDER_ID: "amount_per_order"}
    if mv_filter:  # the build names the Metric View's filter formula __filter__
        formulas["formula_MV Filter"] = "__filter__"
    return {"source": "databricks", "formulas": formulas, "columns": {"Amount": "amount"}}


def _summary(identity: dict) -> dict:
    """A build-model summary JSON: the merge reads its source_identity."""
    return {"model_name": "ACME_SALES", "import_status": "not_requested",
            "source_identity": copy.deepcopy(identity)}


def _imported(doc: dict) -> dict:
    """ThoughtSpot's copy of a source Model after an import: the same Model, with a guid."""
    return {"guid": MODEL_GUID, **copy.deepcopy(doc)}


def _filter_doc(doc: dict, filters: list) -> dict:
    doc["model"]["formulas"].append({"id": "formula_MV Filter", "name": "MV Filter",
                                     "expr": "[ORDERS::STATUS] = 'OPEN'"})
    doc["model"]["columns"].append({"name": "MV Filter", "formula_id": "formula_MV Filter",
                                    "properties": {"column_type": "ATTRIBUTE"}})
    doc["model"]["filters"] = copy.deepcopy(filters)
    return doc


def _formula_doc(formulas: list, *, guid=MODEL_GUID) -> dict:
    columns = [{"name": "Order Id", "column_id": "ORDERS::ORDER_ID",
                "properties": {"column_type": "ATTRIBUTE"}}]
    columns += [{"name": f["name"], "formula_id": f["id"],
                 "properties": {"column_type": "MEASURE"}} for f in formulas]
    return model_doc(columns=columns, formulas=formulas, guid=guid)


def _reversed(value):
    """Every mapping with its keys in reverse order; lists keep theirs."""
    if isinstance(value, dict):
        return {key: _reversed(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reversed(v) for v in value]
    return value


def _reexport(merged_tml: Path) -> dict:
    """What ThoughtSpot's export returns once `merged_tml` is imported: the same Model, its
    keys in another order, its expressions re-spaced, a default written out, and its YAML
    quoted another way (Review Focus 2)."""
    doc = yaml.safe_load(merged_tml.read_text(encoding="utf-8"))
    for formula in doc["model"]["formulas"]:  # a space doubled outside each [reference]
        formula["expr"] = re.sub(r"(\[[^\]]*\])| ", lambda m: m.group(1) or "  ",
                                 formula["expr"])
    for column in doc["model"]["columns"]:
        column.setdefault("properties", {})["is_hidden"] = False
    return yaml.safe_load(yaml.safe_dump(_reversed(doc), default_style="'", sort_keys=False))


# --- running the commands ------------------------------------------------------------------

def _json(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _tml(path: Path, doc: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_tml_yaml(doc), encoding="utf-8")
    return path


def _merge(tmp: Path, proposed: dict, current: dict, *extra, identity=None, mode="b",
           out="merged", run=runner, summary=True, tables=("ORDERS", "CUSTOMERS")):
    """Run `ts semantic merge` on these documents; the result and the output directory.
    `tables` names the Table TMLs the export carries, or gives the documents themselves."""
    identity = _identity() if identity is None else identity
    tables = [table_doc(t) if isinstance(t, str) else t for t in tables]
    inputs = tmp / f"{out}-in"
    args = ["semantic", "merge",
            "--proposed", str(_tml(inputs / "ACME_SALES.model.tml", proposed)),
            "--identity", str(_json(inputs / "summary.json",
                                    _summary(identity) if summary else identity)),
            "--current", str(_json(inputs / "current.json",
                                   export_items(current, tables))),
            "--source", "databricks", "--mode", mode, "--output-dir", str(tmp / out), *extra]
    return run.invoke(app, args), tmp / out


def _record_create(tmp: Path, proposed: dict, *, identity=None, guid=MODEL_GUID, run=runner):
    inputs = tmp / f"create-{guid}"
    args = ["semantic", "record",
            "--proposed", str(_tml(inputs / "ACME_SALES.model.tml", proposed)),
            "--identity", str(_json(inputs / "summary.json",
                                    _summary(_identity() if identity is None else identity))),
            "--model-guid", guid, *PROFILE, "--source-name", SOURCE_NAME]
    return run.invoke(app, args)


def _record_next(next_base: Path, *, guid=MODEL_GUID, run=runner):
    return run.invoke(app, ["semantic", "record", "--next-base", str(next_base),
                            "--model-guid", guid, *PROFILE, "--source-name", SOURCE_NAME])


def _ok(result) -> dict:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _read(out: Path, name: str):
    return json.loads((out / name).read_text(encoding="utf-8"))


def _rows(report: dict) -> list[dict]:
    return report["needs_decision"] + report["changes"]


def _row(report: dict, key: str, prop: str) -> dict | None:
    rows = [r for r in _rows(report) if r["item_key"] == key and r["property"] == prop]
    assert len(rows) <= 1
    return rows[0] if rows else None


def _column(doc: dict, column_id: str) -> dict:
    return next(c for c in doc["model"]["columns"] if c.get("column_id") == column_id)


def _assert_no_outputs(out: Path) -> None:
    assert not [name for name in OUTPUTS if (out / name).exists()]


def _assert_no_rows(report: dict) -> None:
    assert _rows(report) == [], _rows(report)
    assert report["removals"] == [] and report["errors"] == []
    assert report["pending_clears"] == []
    assert report["summary"] == {"needs_decision": 0, "changes": 0, "removals": 0, "errors": 0}


# --- merge: outputs ------------------------------------------------------------------------

@pytest.mark.parametrize("summary", (True, False), ids=("build summary", "bare identity"))
def test_merge_writes_every_file_and_prints_the_report(tmp_path, summary):
    proposed = _source_doc()
    proposed["model"]["columns"].append({"name": "Discount", "column_id": "ORDERS::DISCOUNT",
                                         "properties": {"column_type": "MEASURE"}})
    result, out = _merge(tmp_path, proposed, _imported(_source_doc()), summary=summary)
    report = _ok(result)

    assert report == _read(out, "merge-report.json")
    assert sorted(p.name for p in out.iterdir()) == sorted(OUTPUTS)
    assert report["has_base"] is False and report["mode"] == "b"
    assert report["pending_clears"] == []
    assert _row(report, "column:ORDERS::DISCOUNT", "item")["result"] == "present"
    merged = yaml.safe_load((out / "merged.model.tml").read_text(encoding="utf-8"))
    assert merged["guid"] == MODEL_GUID
    assert _column(merged, "ORDERS::DISCOUNT")["name"] == "Discount"
    assert _read(out, "merged-instructions.json") is None
    assert _read(out, "merged-identity.json") == {"order_count": COUNT_ID,
                                                  "amount_per_order": PER_ORDER_ID}
    next_base = _read(out, "next-base.json")
    assert set(next_base) == {"schema", "source", "proposed_tml", "instructions", "identity"}
    assert (next_base["schema"], next_base["source"]) == (1, "databricks")
    assert next_base["instructions"] is None
    assert next_base["identity"] == _read(out, "merged-identity.json")
    assert next_base["proposed_tml"]["guid"] == MODEL_GUID  # the Model it is the base for
    assert next_base["proposed_tml"]["model"] == proposed["model"]  # the source's, not merged


def test_merge_passes_instructions_through(tmp_path):
    inputs = tmp_path / "instructions"
    current_lines = _json(inputs / "current.json", ["Use the fiscal calendar."])
    proposed_lines = _json(inputs / "proposed.json", ["From the source."])
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()),
                         "--instructions-current", str(current_lines),
                         "--instructions-proposed", str(proposed_lines))
    _ok(result)
    # Databricks supplies no instructions, so mode b keeps ThoughtSpot's
    assert _read(out, "merged-instructions.json") == ["Use the fiscal calendar."]
    assert _read(out, "next-base.json")["instructions"] == ["From the source."]


@pytest.mark.parametrize("confirm", ((), ("--confirm-clear",)), ids=("unconfirmed", "confirmed"))
@pytest.mark.parametrize("mode", ("a", "b", "c"))
def test_merge_carries_thoughtspot_instructions_in_every_mode(tmp_path, mode, confirm):
    # PR #804 review, should-fix 4: mode a cleared them after --confirm-clear
    inputs = tmp_path / "instructions"
    current_lines = _json(inputs / "current.json", ["Use the fiscal calendar."])
    proposed_lines = _json(inputs / "proposed.json", ["From the source."])
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *confirm,
                         "--instructions-current", str(current_lines),
                         "--instructions-proposed", str(proposed_lines), mode=mode)
    report = _ok(result)
    assert _read(out, "merged-instructions.json") == ["Use the fiscal calendar."]
    assert [r for r in _rows(report) if r["item_key"] == "instructions"] == []
    assert all(p["item_key"] != "instructions" for p in report["pending_clears"])


def test_missing_store_means_no_base(tmp_path, store_root):
    result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *PROFILE)
    assert _ok(result)["has_base"] is False
    assert not store_root.exists()  # a merge never writes the store


def test_missing_store_says_the_merge_is_two_way(tmp_path):
    result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *PROFILE,
                       run=msg_runner)
    assert result.exit_code == 0, result.output
    assert "two-way" in result.output


# --- merge: exit codes ---------------------------------------------------------------------

def test_merge_error_exits_1_with_one_line_and_writes_nothing(tmp_path):
    # the source renames Customer Name to a display name Amount already has
    proposed = _source_doc()
    next(c for c in proposed["model"]["columns"]
         if c.get("column_id") == "CUSTOMERS::NAME")["name"] = "Amount"
    result, out = _merge(tmp_path, proposed, _imported(_source_doc()), run=msg_runner)
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert len(lines) == 1 and "display name" in lines[0] and "'Amount'" in lines[0]
    assert not out.exists()


def test_an_unknown_source_exits_1_naming_the_accepted_sources(tmp_path):
    # checked before any file is read: these paths do not exist
    args = ["semantic", "merge", "--proposed", "x.tml", "--identity", "s.json",
            "--current", "c.json", "--source", "snowflake", "--output-dir", str(tmp_path / "o")]
    result = msg_runner.invoke(app, args)
    assert result.exit_code == 1
    assert "'snowflake'" in result.output and "databricks" in result.output
    assert "Traceback" not in result.output and not (tmp_path / "o").exists()


def test_an_unknown_mode_exits_1(tmp_path):
    result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()), mode="d",
                       run=msg_runner)
    assert result.exit_code == 1
    assert "'d'" in result.output and "a, b, c" in result.output


def test_unreadable_inputs_exit_1_without_a_traceback(tmp_path):
    good = ["--proposed", str(_tml(tmp_path / "p.model.tml", _source_doc())),
            "--identity", str(_json(tmp_path / "s.json", _summary(_identity()))),
            "--current", str(_json(tmp_path / "c.json", export_items(_imported(_source_doc()))))]
    bad = {
        "--proposed": str(_json(tmp_path / "not-a-model.json", {"table": {}})),
        "--identity": str(_json(tmp_path / "old-summary.json", {"model_name": "ACME_SALES"})),
        "--current": str(tmp_path / "missing.json"),
    }
    for flag, path in bad.items():
        args = list(good)
        args[args.index(flag) + 1] = path
        result = msg_runner.invoke(app, ["semantic", "merge", *args, "--source", "databricks",
                                         "--output-dir", str(tmp_path / "o")])
        assert result.exit_code == 1, (flag, result.output)
        assert flag in result.output and "Traceback" not in result.output


def test_an_identity_naming_a_formula_the_model_lacks_exits_1(tmp_path):
    identity = _identity()
    identity["formulas"]["formula_Gone"] = "gone"
    result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()), identity=identity,
                       run=msg_runner)
    assert result.exit_code == 1
    assert "formula_Gone" in result.output


def test_an_identity_missing_a_formula_matched_by_expression_exits_1(tmp_path):
    # ThoughtSpot holds Rev; the source's Revenue matches it by expression, with no base.
    # Named by nothing, Revenue would keep its own id in next-base, and the next merge
    # would overwrite Per's [formula_Rev] with a dangling [formula_Revenue]
    current = _formula_doc([
        {"id": "formula_Rev", "name": "Rev", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Per", "name": "Per",
         "expr": "[formula_Rev] / count ( [ORDERS::ORDER_ID] )"}])
    proposed = _formula_doc([
        {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Per Order", "name": "Per Order",
         "expr": "[formula_Revenue] / count ( [ORDERS::ORDER_ID] )"}], guid=None)
    identity = {"source": "databricks", "formulas": {"formula_Per Order": "per_order"}}
    result, out = _merge(tmp_path, proposed, current, *PROFILE, identity=identity,
                         run=msg_runner)
    assert result.exit_code == 1 and "Traceback" not in result.output
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert len(lines) == 1 and "formula_Revenue" in lines[0]
    assert "formula_Per Order" not in lines[0]
    _assert_no_outputs(out)


def test_an_identity_missing_a_new_formula_exits_1(tmp_path):
    # The source retitled metric a from B to A and added a new B the identity misses:
    # next-base would hold two formula_B, and every record would fail until it is fixed
    old_b = {"id": "formula_B", "name": "B", "expr": "sum ( [ORDERS::AMOUNT] )"}
    _ok(_record_create(tmp_path, _formula_doc([old_b], guid=None),
                       identity={"source": "databricks", "formulas": {"formula_B": "a"}}))
    proposed = _formula_doc([
        {"id": "formula_A", "name": "A", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_B", "name": "B", "expr": "max ( [ORDERS::AMOUNT] )"}], guid=None)
    result, out = _merge(tmp_path, proposed, _formula_doc([old_b]), *PROFILE,
                         identity={"source": "databricks", "formulas": {"formula_A": "a"}},
                         run=msg_runner)
    assert result.exit_code == 1
    assert "formula_B" in result.output and "formula_A" not in result.output
    _assert_no_outputs(out)


def test_record_create_refuses_an_identity_missing_a_formula(tmp_path, store_root):
    identity = _identity()
    del identity["formulas"][PER_ORDER_ID]
    result = _record_create(tmp_path, _source_doc(), identity=identity, run=msg_runner)
    assert result.exit_code == 1 and PER_ORDER_ID in result.output
    assert not store_root.exists()


def test_malformed_overrides_exit_1_with_one_line(tmp_path):
    for n, entry in enumerate((
            "not a mapping",
            {"item_key": [AMOUNT], "property": "description", "take": "current"},
            {"item_key": AMOUNT, "property": {"path": "description"}, "take": "current"},
            {"item_key": AMOUNT, "property": "description", "take": "both"})):
        overrides = _json(tmp_path / f"overrides-{n}.json", [entry])
        result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()),
                           "--overrides", str(overrides), run=msg_runner, out=f"o{n}")
        assert result.exit_code == 1, (entry, result.output)
        lines = [line for line in result.output.splitlines() if line.strip()]
        assert len(lines) == 1 and "--overrides" in lines[0], (entry, result.output)


def test_profile_and_base_must_be_given_correctly(tmp_path):
    for extra in (("--profile", "dev"), ("--org", "Primary"),
                  (*PROFILE, "--base", str(tmp_path / "store.json"))):
        result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *extra,
                           run=msg_runner)
        assert result.exit_code == 1, (extra, result.output)
        assert "--profile" in result.output


def test_report_errors_exit_3_after_writing_every_file(tmp_path):
    # Revenue was deleted in ThoughtSpot, so mode b does not re-add it, but the source's new
    # Share formula references it
    revenue = {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"}
    share = {"id": "formula_Share", "name": "Share", "expr": "[formula_Revenue] / 100"}
    identity = {"source": "databricks", "formulas": {"formula_Revenue": "revenue"}}
    _ok(_record_create(tmp_path, _formula_doc([revenue], guid=None), identity=identity))
    identity["formulas"]["formula_Share"] = "share"
    result, out = _merge(tmp_path, _formula_doc([revenue, share], guid=None),
                         _formula_doc([]), *PROFILE, identity=identity)

    assert result.exit_code == 3
    report = json.loads(result.stdout)
    assert report["has_base"] is True
    assert len(report["errors"]) == 1 and "formula_Revenue" in report["errors"][0]
    assert sorted(p.name for p in out.iterdir()) == sorted(OUTPUTS)
    assert _read(out, "merge-report.json") == report


def test_a_usage_error_exits_2_and_prints_nothing_on_stdout(tmp_path):
    result = runner.invoke(app, ["semantic", "merge", "--proposed", "p.tml"])
    assert result.exit_code == 2 and result.stdout == ""


@pytest.mark.parametrize("failure", ("unknown source", "unreadable current"))
def test_a_failed_merge_leaves_none_of_an_earlier_runs_outputs(tmp_path, failure):
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()))
    _ok(result)
    (out / "unrelated.txt").write_text("kept", encoding="utf-8")
    inputs = tmp_path / "merged-in"
    args = ["semantic", "merge", "--proposed", str(inputs / "ACME_SALES.model.tml"),
            "--identity", str(inputs / "summary.json"),
            "--current", str(tmp_path / "missing.json"),
            "--source", "snowflake" if failure == "unknown source" else "databricks",
            "--output-dir", str(out)]
    assert msg_runner.invoke(app, args).exit_code == 1
    _assert_no_outputs(out)
    assert (out / "unrelated.txt").read_text(encoding="utf-8") == "kept"


@pytest.mark.parametrize("step", ("writing", "renaming"))
def test_an_os_error_part_way_leaves_none_of_the_outputs(tmp_path, monkeypatch, step):
    # the third file fails: the first two must not stay behind under their final names
    real_write, real_replace = Path.write_text, os.replace

    def write_text(path, *args, **kwargs):
        if step == "writing" and "merge-report.json" in path.name:
            raise OSError("No space left on device")
        return real_write(path, *args, **kwargs)

    def replace(src, dst):
        if step == "renaming" and Path(dst).name == "merge-report.json":
            raise OSError("No space left on device")
        return real_replace(src, dst)

    monkeypatch.setattr(Path, "write_text", write_text)
    monkeypatch.setattr(os, "replace", replace)
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()), run=msg_runner)
    assert result.exit_code == 1
    assert "No space left on device" in result.output and "Traceback" not in result.output
    assert list(out.iterdir()) == []  # no final file and no temporary one


# --- merge: the base -----------------------------------------------------------------------

def test_a_base_for_another_model_is_ignored_with_a_warning(tmp_path):
    _ok(_record_create(tmp_path, _source_doc(), guid=OTHER_GUID))
    stored = store_path("dev", "Primary", OTHER_GUID)
    assert stored.is_file()
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()),
                         "--base", str(stored), run=msg_runner)
    assert result.exit_code == 0, result.output
    warnings = [line for line in result.output.splitlines() if OTHER_GUID in line]
    assert len(warnings) == 1 and MODEL_GUID in warnings[0] and "two-way" in warnings[0]
    assert _read(out, "merge-report.json")["has_base"] is False


def test_a_base_file_is_ignored_with_a_warning_when_the_export_has_no_guid(tmp_path):
    _ok(_record_create(tmp_path, _source_doc(), guid=OTHER_GUID))
    stored = store_path("dev", "Primary", OTHER_GUID)
    result, out = _merge(tmp_path, _source_doc(), _source_doc(), "--base", str(stored),
                         run=msg_runner)
    assert result.exit_code == 0, result.output
    warnings = [line for line in result.output.splitlines() if "--base" in line]
    assert len(warnings) == 1 and "guid" in warnings[0] and "two-way" in warnings[0]
    assert _read(out, "merge-report.json")["has_base"] is False


def test_base_file_is_used_when_it_is_for_this_model(tmp_path):
    _ok(_record_create(tmp_path, _source_doc()))
    result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()),
                       "--base", str(store_path("dev", "Primary", MODEL_GUID)))
    assert _ok(result)["has_base"] is True


# --- record, then merge --------------------------------------------------------------------

def test_record_from_the_create_path_then_an_unchanged_merge_has_no_rows(tmp_path):
    out = _ok(_record_create(tmp_path, _source_doc()))
    stored = store_path("dev", "Primary", MODEL_GUID)
    assert out == {"store": str(stored)}
    record = json.loads(stored.read_text(encoding="utf-8"))
    assert record["identity"] == {"order_count": COUNT_ID, "amount_per_order": PER_ORDER_ID}
    assert record["source"] == {"source": "databricks", "name": SOURCE_NAME}
    assert record["proposed_tml"]["guid"] == MODEL_GUID
    assert record["instructions"] is None

    result, _ = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *PROFILE)
    report = _ok(result)
    assert report["has_base"] is True
    _assert_no_rows(report)


def test_record_next_base_then_merge_against_a_reexport_has_no_rows(tmp_path):
    # Review Focus 2. The first sync created the Model; the source then renamed Order Count
    # to Orders, so its id is now formula_Orders, while ThoughtSpot keeps formula_Order Count
    _ok(_record_create(tmp_path, _source_doc()))
    renamed, identity = _source_doc("Orders"), _identity("Orders")
    result, out = _merge(tmp_path, renamed, _imported(_source_doc()), *PROFILE,
                         identity=identity)
    report = _ok(result)
    assert report["has_base"] is True
    assert _row(report, f"formula:{COUNT_ID}", "name")["result"] == "Orders"
    merged_tml = out / "merged.model.tml"
    merged = yaml.safe_load(merged_tml.read_text(encoding="utf-8"))
    assert {f["id"] for f in merged["model"]["formulas"]} == {COUNT_ID, PER_ORDER_ID}

    next_base = _read(out, "next-base.json")
    formulas = {f["id"]: f for f in next_base["proposed_tml"]["model"]["formulas"]}
    assert formulas[COUNT_ID]["name"] == "Orders"  # the source's text, ThoughtSpot's id
    assert formulas[PER_ORDER_ID]["expr"] == f"sum ( [ORDERS::AMOUNT] ) / [{COUNT_ID}]"
    assert "formula_Orders" not in json.dumps(next_base["proposed_tml"])
    assert next_base["identity"] == {"order_count": COUNT_ID, "amount_per_order": PER_ORDER_ID}

    _ok(_record_next(out / "next-base.json"))
    result, _ = _merge(tmp_path, renamed, _reexport(merged_tml), *PROFILE, identity=identity,
                       out="second")
    report = _ok(result)
    assert report["has_base"] is True
    _assert_no_rows(report)


@pytest.mark.parametrize("mode", ("b", "c"))
def test_a_thoughtspot_description_edit_is_reported_in_b_and_kept_in_c(tmp_path, mode):
    # C1: the base is the source's last bundle, so the edit is seen as ThoughtSpot's. A base
    # taken from ThoughtSpot would hold the edit, and both modes would revert it silently.
    _ok(_record_create(tmp_path, _source_doc()))
    current = _imported(_source_doc())
    _column(current, "ORDERS::AMOUNT")["description"] = "Edited in TS"
    result, out = _merge(tmp_path, _source_doc(), current, *PROFILE, mode=mode)
    report = _ok(result)
    merged = yaml.safe_load((out / "merged.model.tml").read_text(encoding="utf-8"))
    row = _row(report, AMOUNT, "description")
    assert (row["origin"], row["current"]) == ("thoughtspot", "Edited in TS")
    if mode == "b":  # the source's text wins, and the overwritten edit needs a decision
        assert _column(merged, "ORDERS::AMOUNT")["description"] == "Order amount in USD"
        assert row in report["needs_decision"] and row["result"] == "Order amount in USD"
    else:  # the edit is kept, reported as a change
        assert _column(merged, "ORDERS::AMOUNT")["description"] == "Edited in TS"
        assert row in report["changes"] and row["result"] == "Edited in TS"


# --- mode a: pending clears ----------------------------------------------------------------

def _mode_a(tmp_path, *extra, out="merged"):
    current = _filter_doc(_imported(_source_doc()), [SCOPED])
    _column(current, "ORDERS::AMOUNT").setdefault("properties", {})["ai_context"] = "ctx"
    result, _ = _merge(tmp_path, _filter_doc(_source_doc(), [F]), current, *extra, mode="a",
                       out=out, identity=_identity(mv_filter=True))
    return _ok(result)


def test_mode_a_lists_pending_clears(tmp_path):
    report = _mode_a(tmp_path)
    pending = report["pending_clears"]
    assert all(set(p) == {"item_key", "property"} for p in pending)
    keys = {(p["item_key"], p["property"]) for p in pending}
    # an unsupplied property and the filter scope only ThoughtSpot sets; never the Spotter
    # setting (task 9b)
    assert keys == {(AMOUNT, "properties.ai_context"), ("model", "filters")}
    assert all(_row(report, *key) in report["needs_decision"] for key in keys)


def test_confirm_clear_and_overrides_leave_nothing_pending(tmp_path):
    assert _mode_a(tmp_path, "--confirm-clear", out="confirmed")["pending_clears"] == []
    overrides = _json(tmp_path / "overrides.json", [
        {"item_key": AMOUNT, "property": "properties.ai_context", "take": "current"}])
    report = _mode_a(tmp_path, "--overrides", str(overrides), out="overridden")
    keys = {(p["item_key"], p["property"]) for p in report["pending_clears"]}
    assert (AMOUNT, "properties.ai_context") not in keys and ("model", "filters") in keys


@pytest.mark.parametrize("mode", ("a", "b", "c"))
def test_merged_tml_keeps_spotter_off_and_the_report_never_names_it(tmp_path, mode):
    # task 9b: the source's build stamps Spotter on; ThoughtSpot has it off. An import
    # without spotter_config would turn it on, so the merged TML must still say off.
    proposed = _source_doc()
    proposed["model"]["properties"]["spotter_config"] = {"is_spotter_enabled": True}
    current = _imported(_source_doc())
    current["model"]["properties"]["spotter_config"] = {"is_spotter_enabled": False}
    result, out = _merge(tmp_path, proposed, current, "--confirm-clear", mode=mode)
    report = _ok(result)
    merged = yaml.safe_load((out / "merged.model.tml").read_text(encoding="utf-8"))
    assert merged["model"]["properties"]["spotter_config"] == {"is_spotter_enabled": False}
    assert "spotter" not in json.dumps(report).lower()
    assert "spotter" not in (out / "merge-report.json").read_text(encoding="utf-8").lower()


def test_mode_a_rerun_of_a_databricks_build_has_no_pending_clears(tmp_path):
    # O-1: the build writes index_type DONT_INDEX on every formula measure, so Databricks
    # supplies it, and an unchanged rerun in mode a has nothing to clear
    proposed, _ = _GoldenEcommerce()._build()
    formulas = {f["id"]: f["id"] for f in proposed["model"]["formulas"]}
    formulas["formula_MV Filter"] = "__filter__"
    identity = {"source": "databricks", "formulas": formulas}
    index_types = [c["properties"].get("index_type") for c in proposed["model"]["columns"]]
    assert "DONT_INDEX" in index_types  # what the build writes on a formula measure
    _ok(_record_create(tmp_path, proposed, identity=identity))
    result, out = _merge(tmp_path, proposed, _imported(proposed), *PROFILE, mode="a",
                         identity=identity, tables=())
    _assert_no_rows(_ok(result))
    _ok(_record_next(out / "next-base.json"))
    result, _ = _merge(tmp_path, proposed, _reexport(out / "merged.model.tml"), *PROFILE,
                       mode="a", identity=identity, tables=(), out="rerun")
    _assert_no_rows(_ok(result))


# --- record: inputs ------------------------------------------------------------------------

def test_record_takes_one_of_next_base_or_proposed(tmp_path):
    common = ["--model-guid", MODEL_GUID, *PROFILE, "--source-name", SOURCE_NAME]
    model = str(_tml(tmp_path / "p.model.tml", _source_doc()))
    summary = str(_json(tmp_path / "s.json", _summary(_identity())))
    for args in ([], ["--next-base", "n.json", "--proposed", model, "--identity", summary],
                 ["--proposed", model], ["--next-base", "n.json", "--identity", summary]):
        result = msg_runner.invoke(app, ["semantic", "record", *args, *common])
        assert result.exit_code == 1, (args, result.output)
        assert "--next-base" in result.output or "--identity" in result.output


def test_record_refuses_a_next_base_for_another_model(tmp_path, store_root):
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()))
    _ok(result)
    result = _record_next(out / "next-base.json", guid=OTHER_GUID, run=msg_runner)
    assert result.exit_code == 1
    assert OTHER_GUID in result.output and MODEL_GUID in result.output
    assert not store_root.exists()


def test_record_reports_a_record_the_store_would_discard(tmp_path, store_root):
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()))
    _ok(result)
    next_base = _read(out, "next-base.json")
    next_base["identity"] = {"order_count": 1}
    result = _record_next(_json(tmp_path / "bad.json", next_base), run=msg_runner)
    assert result.exit_code == 1
    assert "identity" in result.output and "Traceback" not in result.output
    assert not store_root.exists()


@pytest.mark.parametrize("guid", ("", "   "), ids=("empty", "whitespace"))
def test_record_refuses_a_blank_model_guid(tmp_path, store_root, guid):
    result = _record_create(tmp_path, _source_doc(), guid=guid, run=msg_runner)
    assert result.exit_code == 1 and "--model-guid" in result.output
    assert not store_root.exists()


def test_record_rejects_a_file_that_is_not_a_next_base(tmp_path):
    result = _record_next(_json(tmp_path / "summary.json", _summary(_identity())),
                          run=msg_runner)
    assert result.exit_code == 1
    assert "--next-base" in result.output


# --- import-steps.md: a files-only sync imported later (PR #804 re-review, item 2) ----------
# The files-only exit kept merged.model.tml "for manual import" with none of Step 11's
# guards. The merge now writes, beside it, the steps a later importer follows.

def _steps(out: Path) -> str:
    return (out / "import-steps.md").read_text(encoding="utf-8")


def _commands(text: str) -> list[str]:
    """Each shell command in the steps, continuation lines joined."""
    lines, out = text.splitlines(), []
    for line in lines:
        if line.startswith("       ts ") or (out and out[-1].endswith("\\")
                                              and line.startswith("         ")):
            if out and out[-1].endswith("\\"):
                out[-1] = out[-1][:-1] + line.strip()
            else:
                out.append(line.strip())
    return out


def test_the_steps_guard_a_later_import_in_order(tmp_path):
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *PROFILE)
    _ok(result)
    commands = _commands(_steps(out))
    current = str((tmp_path / "merged-in" / "current.json").resolve())
    fresh = str((tmp_path / "merged-in" / "pre-import.json").resolve())
    merged = str((out / "merged.model.tml").resolve())
    assert [c.split()[1:3] for c in commands] == [
        ["tml", "export"], ["semantic", "backup"], ["tml", "lint"], ["tml", "import"],
        ["semantic", "record"]]
    export, backup, lint, imp, record = commands
    assert export.startswith(f"ts tml export {MODEL_GUID} --fqn --associated --parse")
    assert export.endswith(f"--profile dev > {fresh}")
    assert backup == (f"ts semantic backup --export {current} --fresh {fresh} --model-guid "
                      f"{MODEL_GUID} --profile dev --org Primary --backup-dir "
                      f"{(tmp_path / 'merged-in' / 'backups').resolve()}")
    assert lint == f"ts tml lint --file {merged}"
    assert imp == (f"ts tml import --file {merged} --no-create-new --policy ALL_OR_NONE "
                   "--profile dev")
    assert record.startswith(f"ts semantic record --next-base "
                             f"{(out / 'next-base.json').resolve()} --model-guid {MODEL_GUID}"
                             " --profile dev --org Primary --source-name")
    text = _steps(out)
    assert "Exit 3" in text and "Import nothing" in text
    assert "Only after a successful import" in text
    assert "Do not import" not in text and "{profile}" not in text


def test_the_steps_undo_names_the_pair_step_2_printed(tmp_path):
    # PR #804 re-review 2, item 2: the backups folder gets a pair on each update import,
    # so the undo names the paths step 2 printed, never a file picked by its name
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *PROFILE)
    _ok(result)
    text = _steps(out)
    undo = text[text.index("To undo the import"):]
    assert "`backup.model_tml`" in undo and "`backup.export`" in undo
    assert "never one picked from" in undo and "Undo an update import" in undo
    assert "the `.model.tml` step 2 wrote" not in text
    # item 4: the backup is the only one for an undo, and may sit in a scratchpad
    step2 = text[text.index("2. Check that it has not changed"):text.index("3. Lint")]
    assert "only backup for undoing the" in step2 and "move both" in step2


def test_the_steps_run_as_shell_commands(tmp_path):
    # a path with a space and a quote, and an Org with a space, stay one argument each
    import shlex
    odd = tmp_path / "it's a dir"
    result, out = _merge(odd, _source_doc(), _imported(_source_doc()), "--profile", "dev",
                         "--org", "Sales Org", out="out dir")
    _ok(result)
    _, backup, *_ = _commands(_steps(out))
    argv = shlex.split(backup)
    assert argv[argv.index("--export") + 1] == str((odd / "out dir-in" / "current.json").resolve())
    assert argv[argv.index("--org") + 1] == "Sales Org"


def test_the_steps_leave_placeholders_for_what_the_merge_was_not_given(tmp_path):
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()))
    _ok(result)
    text = _steps(out)
    assert "--profile {profile}" in text and "--org {org}" in text
    assert "Replace each `{placeholder}`" in text and "--source-name {source name}" in text


def test_the_steps_say_not_to_import_a_merge_with_errors(tmp_path):
    proposed = _formula_doc([{"id": "formula_A", "name": "A",
                              "expr": "sum ( [ORDERS::AMOUNT] ) / [formula_Gone]"}], guid=None)
    result, out = _merge(tmp_path, proposed, _imported(_source_doc()), *PROFILE,
                         identity={"source": "databricks", "formulas": {"formula_A": "a"},
                                   "columns": {}})
    assert result.exit_code == 3, result.output
    assert _steps(out).startswith("# Import merged.model.tml later\n\n**Do not import")


def test_a_failed_merge_leaves_no_import_steps(tmp_path):
    _ok(_merge(tmp_path, _source_doc(), _imported(_source_doc()))[0])
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()), "--mode", "x",
                         run=msg_runner)
    assert result.exit_code in (1, 2)
    assert not (out / "import-steps.md").exists()


# --- a moved source table (PR #804 review, blocker 1) --------------------------------------

def _orders_fqn(out: Path) -> str:
    merged = yaml.safe_load((out / "merged.model.tml").read_text(encoding="utf-8"))
    return next(t for t in merged["model"]["model_tables"] if t["name"] == "ORDERS")["fqn"]


def test_merge_lists_a_moved_source_table_as_a_decision(tmp_path):
    # the reviewer's run: ORDERS now names another Table object; mode a with
    # --confirm-clear exited 0, kept the old GUID and summarised changes 0, removals 0.
    # Now the row is listed, keeps the old Table, and exits 3 until an override decides it
    # (PR #804 re-review 2, item 1): the export never shows column security rules or
    # column-level sharing, though the old Table here shows no RLS rules either
    moved = "00000000-0000-4000-8000-00000000b0ff"
    old = TABLE_GUIDS["ORDERS"]
    proposed = _source_doc()
    next(t for t in proposed["model"]["model_tables"] if t["name"] == "ORDERS")["fqn"] = moved
    for mode in ("a", "b", "c"):
        result, out = _merge(tmp_path, proposed, _imported(_source_doc()), "--confirm-clear",
                             mode=mode, out=f"m{mode}", run=msg_runner)
        assert result.exit_code == 3, result.output
        report = json.loads(result.stdout)
        row = _row(report, "table:ORDERS", "fqn")
        assert row in report["needs_decision"]
        assert row["result"] == old and "ACME.SALES.ORDERS" in row["why"]
        assert len(report["errors"]) == 1
        assert "column-level sharing cannot be read" in report["errors"][0]
        # PR #804 re-review 3: the CSR read is named; sharing is the user's word
        for text in (row["why"], report["errors"][0]):
            assert f"ts security column-rules get {old} --profile {{profile}}" in text
            assert "share status" not in text
        assert _orders_fqn(out) == old
        assert "**Do not import" in _steps(out)
    overrides = _json(tmp_path / "take.json",
                      [{"item_key": "table:ORDERS", "property": "fqn", "take": "proposed"}])
    result, out = _merge(tmp_path, proposed, _imported(_source_doc()), "--confirm-clear",
                         "--overrides", str(overrides), mode="a", out="taken")
    report = _ok(result)
    assert report["errors"] == [] and _orders_fqn(out) == moved


def test_merge_exits_3_on_a_table_kept_at_another_location(tmp_path):
    # PR #804 re-review, item 3: the build summary's tables say where each source table
    # is; ORDERS's Table object in the export is ACME.SALES.ORDERS, the source moved
    identity = dict(_identity(), tables={"ORDERS": ["acme_new", "sales", "orders"]})
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()), *PROFILE,
                         identity=identity, run=msg_runner)
    assert result.exit_code == 3, result.output
    report = _read(out, "merge-report.json")
    assert len(report["errors"]) == 1 and "acme_new.sales.orders" in report["errors"][0]
    assert "error(s) to fix before importing" in result.output
    assert "**Do not import" in _steps(out)


@pytest.mark.parametrize("tables, rls, guard", (
    (("ORDERS", "CUSTOMERS"), True, "RLS rules"),
    (("ORDERS", "CUSTOMERS"), False, "column-level sharing cannot be read"),
    (("CUSTOMERS",), True, "RLS rules cannot be read")),
    ids=("RLS on the old Table", "no RLS shown", "old Table not exported"))
def test_merge_exits_3_until_a_moved_table_is_decided(tmp_path, tables, rls, guard):
    # PR #804 re-review, item 4 (W11), and re-review 2, item 1: the build names another
    # Table for ORDERS; whatever the export shows of the old one, no mode takes the new
    orders = table_doc("ORDERS")
    if rls:
        orders["table"]["rls_rules"] = {
            "rules": [{"name": "r", "expr": "[o::REGION] = ts_groups"}]}
    tables = [orders if t == "ORDERS" else t for t in tables]
    moved = _source_doc()
    next(t for t in moved["model"]["model_tables"] if t["name"] == "ORDERS")["fqn"] = (
        "00000000-0000-4000-8000-00000000b0ff")
    for mode in ("a", "b", "c"):
        result, out = _merge(tmp_path, moved, _imported(_source_doc()), mode=mode,
                             tables=tables, out=f"m{mode}", run=msg_runner)
        assert result.exit_code == 3, result.output
        report = _read(out, "merge-report.json")
        assert len(report["errors"]) == 1 and guard in report["errors"][0]
        assert "**Do not import" in _steps(out)
    overrides = _json(tmp_path / "decide.json",
                      [{"item_key": "table:ORDERS", "property": "fqn", "take": "proposed"}])
    result, out = _merge(tmp_path, moved, _imported(_source_doc()), "--overrides",
                         str(overrides), tables=tables, out="decided", run=msg_runner)
    assert result.exit_code == 0, result.output
    assert _read(out, "merge-report.json")["errors"] == []
    assert "**Do not import" not in _steps(out)


_BUILT_VIEW = "00000000-0000-4000-8000-00000000b0ff"
_BUILT_QUERY = "SELECT * FROM acme_new.sales.orders WHERE status = 'shipped'"


def _built_view_export(path: Path) -> Path:
    """--proposed-tables: what `ts tml export {guid} --parse` prints for Step 5T's view."""
    doc = {"guid": _BUILT_VIEW, "sql_view": {"name": "ORDERS", "sql_query": _BUILT_QUERY,
                                              "connection": {"name": "ACME_CONNECTION"}}}
    return _json(path, [{"type": "sql_view", "guid": _BUILT_VIEW, "tml": doc,
                         "info": {"name": "ORDERS"}}])


def test_merge_reads_the_build_view_from_proposed_tables(tmp_path):
    # PR #804 re-review 3, item 2: the fqn row reads both Table objects, the build's from
    # --proposed-tables, and says what take current keeps
    moved = _source_doc()
    next(t for t in moved["model"]["model_tables"] if t["name"] == "ORDERS")["fqn"] = (
        _BUILT_VIEW)
    built = _built_view_export(tmp_path / "proposed-tables.json")
    result, out = _merge(tmp_path, moved, _imported(_source_doc()), "--proposed-tables",
                         str(built), run=msg_runner)
    assert result.exit_code == 3, result.output
    row = _row(json.loads(result.stdout), "table:ORDERS", "fqn")
    assert (f"the build replaces ThoughtSpot's Table {TABLE_GUIDS['ORDERS']} "
            f"(ACME.SALES.ORDERS) with a SQL View {_BUILT_VIEW}, which runs: "
            f"{json.dumps(_BUILT_QUERY)}") in row["why"]
    assert row["why"].endswith(
        "Take current keeps the old Table at ACME.SALES.ORDERS, the old location")
    # without the flag the row still comes, and cannot describe the new side
    result, out = _merge(tmp_path, moved, _imported(_source_doc()), out="no-flag",
                         run=msg_runner)
    row = _row(json.loads(result.stdout), "table:ORDERS", "fqn")
    assert f"another Table object {_BUILT_VIEW}" in row["why"]
    assert "SQL View" not in row["why"]


@pytest.mark.parametrize("content", ("{}", "[1]", "not json"),
                         ids=("an object", "not items", "not json"))
def test_merge_refuses_unreadable_proposed_tables(tmp_path, content):
    bad = tmp_path / "proposed-tables.json"
    bad.write_text(content, encoding="utf-8")
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()),
                         "--proposed-tables", str(bad), run=msg_runner)
    assert result.exit_code == 1, result.output
    assert "--proposed-tables" in result.output
    _assert_no_outputs(out)


def test_merge_refuses_a_missing_proposed_tables_file(tmp_path):
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()),
                         "--proposed-tables", str(tmp_path / "absent.json"), run=msg_runner)
    assert result.exit_code == 1, result.output
    _assert_no_outputs(out)


@pytest.mark.parametrize("tables", ({"ORDERS": "a.b.c"}, {"ORDERS": ["a", "b"]},
                                    {"ORDERS": ["a", "", "c"]}, ["ORDERS"]))
def test_an_identity_with_malformed_tables_exits_1(tmp_path, tables):
    result, out = _merge(tmp_path, _source_doc(), _imported(_source_doc()),
                         identity=dict(_identity(), tables=tables), run=msg_runner)
    assert result.exit_code == 1
    assert "tables is not a map of table keys" in result.output
    _assert_no_outputs(out)


# --- an import not followed by `ts semantic record` (PR #804 review, blocker 3) -------------
# The record was the last sync's build until the next record. An import without one left it
# behind the Model, and the next merge read ThoughtSpot's copy of that import as ThoughtSpot's
# own edits. `ts semantic backup`, run just before every update import, now marks the record
# "import attempted"; a marked record is never the base, whatever the Model looks like, until
# `ts semantic record` writes a new one. A merge, a rerun, an override, a detour, a refused
# backup or a stopped sync marks nothing, so the record stays the base.

def _imported_merge(out: Path) -> dict:
    """ThoughtSpot's Model after importing `out`'s merged.model.tml."""
    return yaml.safe_load((out / "merged.model.tml").read_text(encoding="utf-8"))


def _without_customer_name(doc: dict) -> dict:
    doc["model"]["columns"] = [c for c in doc["model"]["columns"]
                               if c.get("column_id") != "CUSTOMERS::NAME"]
    return doc


def _described(doc: dict, text: str) -> dict:
    _column(doc, "ORDERS::AMOUNT")["description"] = text
    return doc


def _pending(store_root: Path) -> dict | None:
    return json.loads(store_path("dev", "Primary", MODEL_GUID).read_text(
        encoding="utf-8")).get("pending")


def _backup(tmp: Path, current: dict, *, fresh: dict | None = None, name="backup",
            run=runner):
    """Step 11's `ts semantic backup` before the import: the export the merge read, and the
    one taken just before the import (the same Model unless `fresh` says otherwise)."""
    tables = [table_doc(t) for t in ("ORDERS", "CUSTOMERS")]
    export = _json(tmp / f"{name}-in" / "current.json", export_items(current, tables))
    again = _json(tmp / f"{name}-in" / "fresh.json",
                  export_items(current if fresh is None else fresh, tables))
    return run.invoke(app, ["semantic", "backup", "--export", str(export),
                            "--fresh", str(again), "--model-guid", MODEL_GUID, *PROFILE,
                            "--backup-dir", str(tmp / f"{name}-files")])


def _import(tmp: Path, out: Path, current: dict, *, name="backup") -> dict:
    """Back up `current`, as Step 11 does, then ThoughtSpot's Model once `out` is imported."""
    _ok(_backup(tmp, current, name=name))
    return _imported_merge(out)


def _two_way(report: dict) -> None:
    assert report["has_base"] is False
    assert len(report["warnings"]) == 1
    assert "an update import was attempted" in report["warnings"][0]
    assert "run `ts semantic record` after each successful import" in report["warnings"][0]


def _with_base(report: dict) -> None:
    assert report["has_base"] is True and report["warnings"] == []


def test_a_column_readded_after_an_unrecorded_import_is_a_decision(tmp_path, store_root):
    # Review scenario 1. Sync 1 recorded a Model with Customer Name. Sync 2's source dropped
    # it, mode a removed it, the import ran, the record did not. Sync 3's source adds it back.
    # Read against sync 1's record, ThoughtSpot "deleted" it, so it stayed out unreported.
    _ok(_record_create(tmp_path, _source_doc()))
    synced = _imported(_source_doc())
    _, second = _merge(tmp_path, _without_customer_name(_source_doc()), synced, *PROFILE,
                       "--confirm-clear", mode="a", out="second")
    now = _import(tmp_path, second, synced)
    result, _ = _merge(tmp_path, _source_doc(), now, *PROFILE, out="third")
    report = _ok(result)
    _two_way(report)
    row = _row(report, "column:CUSTOMERS::NAME", "item")
    assert row["needs_decision"] and row["result"] == "present"
    assert row["origin"] == "unknown origin"


def test_a_source_description_after_an_unrecorded_import_stays_thoughtspots_in_c(tmp_path):
    # Review scenario 2. Sync 2 took the source's new description and was imported without a
    # record. Against sync 1's record, mode c read that text as ThoughtSpot's own edit and
    # kept it over sync 3's, calling it ThoughtSpot's. Two-way, it cannot tell: mode c keeps
    # ThoughtSpot's value, says it cannot tell who changed it, and asks for no decision.
    # Once sync 2 is recorded, the base says the source wrote it, and sync 3's text wins.
    _ok(_record_create(tmp_path, _source_doc()))
    synced = _imported(_source_doc())
    _, second = _merge(tmp_path, _described(_source_doc(), "Sync 2 text"), synced, *PROFILE,
                       out="second")
    now = _import(tmp_path, second, synced)
    assert _column(now, "ORDERS::AMOUNT")["description"] == "Sync 2 text"
    sync_3 = _described(_source_doc(), "Sync 3 text")

    result, third = _merge(tmp_path, sync_3, now, *PROFILE, mode="c", out="third",
                           run=msg_runner)
    assert result.exit_code == 0, result.output
    assert "Warnings (1)" in result.output and "two-way" in result.output
    report = _read(third, "merge-report.json")
    _two_way(report)
    row = _row(report, AMOUNT, "description")
    assert row["origin"] == "unknown origin" and row["needs_decision"] is False
    assert (row["base"], row["current"], row["proposed"], row["result"]) == (
        None, "Sync 2 text", "Sync 3 text", "Sync 2 text")
    assert _column(_imported_merge(third), "ORDERS::AMOUNT")["description"] == "Sync 2 text"

    _ok(_record_next(second / "next-base.json"))
    assert _pending(tmp_path / "store") is None
    report = _ok(_merge(tmp_path, sync_3, now, *PROFILE, mode="c", out="fourth")[0])
    _with_base(report)
    row = _row(report, AMOUNT, "description")
    assert row["origin"] == "source" and row["result"] == "Sync 3 text"


def test_an_import_that_changed_nothing_still_drops_the_base(tmp_path, store_root):
    # The re-review's first case: an export fingerprint cannot tell this import from none.
    # The source changed a description, ThoughtSpot already held it, so the Model reads the
    # same before and after; the record is still sync 1's, and only the mark says so.
    _ok(_record_create(tmp_path, _source_doc()))
    synced = _described(_imported(_source_doc()), "Agreed text")
    _, second = _merge(tmp_path, _described(_source_doc(), "Agreed text"), synced, *PROFILE,
                       out="second")
    now = _import(tmp_path, second, synced)
    assert now == synced  # the import changed nothing ThoughtSpot holds
    _two_way(_ok(_merge(tmp_path, _source_doc(), now, *PROFILE, out="third")[0]))
    assert _pending(store_root)["import"] == "attempted"


def test_a_model_put_back_after_an_import_still_drops_the_base(tmp_path, store_root):
    # The re-review's second case: the import ran, then someone restored the old TML. The
    # Model matches the export the merge read, so a fingerprint would trust the record.
    _ok(_record_create(tmp_path, _source_doc()))
    synced = _imported(_source_doc())
    _, second = _merge(tmp_path, _described(_source_doc(), "Sync 2 text"), synced, *PROFILE,
                       out="second")
    _import(tmp_path, second, synced)
    _two_way(_ok(_merge(tmp_path, _source_doc(), synced, *PROFILE, out="third")[0]))


@pytest.mark.parametrize("path", ("rerun", "override", "detour", "stopped", "files only"))
def test_no_import_keeps_the_base(tmp_path, store_root, path):
    # Each path the skill can take without an update import: rerunning 10U.1 after an
    # override, the 10U.4 detour (a dependent removed in ThoughtSpot, then 10U.1 again), a
    # sync stopped after the report, and the files-only exit with nothing imported yet.
    _ok(_record_create(tmp_path, _source_doc()))
    path_ = store_path("dev", "Primary", MODEL_GUID)
    text = path_.read_text(encoding="utf-8")
    current = _described(_imported(_source_doc()), "Edited in TS")
    _, first = _merge(tmp_path, _source_doc(), current, *PROFILE, out="first")
    extra, later = (), current
    if path == "override":
        extra = ("--overrides", str(_json(tmp_path / "o.json", [
            {"item_key": AMOUNT, "property": "description", "take": "proposed"}])))
    elif path == "detour":
        later = _without_customer_name(copy.deepcopy(current))
    for n in range(2):
        report = _ok(_merge(tmp_path, _source_doc(), later, *PROFILE, *extra,
                            out=f"again-{n}")[0])
        _with_base(report)
        assert _row(report, AMOUNT, "description")["origin"] == "thoughtspot"
    assert path_.read_text(encoding="utf-8") == text  # no merge marks the record
    assert (first / "merged.model.tml").exists()


def test_a_backup_refused_for_a_changed_model_keeps_the_base(tmp_path, store_root):
    # Step 11's exit 3: the Model changed after the merge, so the backup stops and nothing
    # is imported; the merge is rerun against the new export, still with the base
    _ok(_record_create(tmp_path, _source_doc()))
    current = _imported(_source_doc())
    _merge(tmp_path, _described(_source_doc(), "Sync 2 text"), current, *PROFILE,
           out="second")
    edited = _described(copy.deepcopy(current), "Edited after the merge")
    assert _backup(tmp_path, current, fresh=edited).exit_code == 3
    assert _pending(store_root) is None
    report = _ok(_merge(tmp_path, _described(_source_doc(), "Sync 2 text"), edited, *PROFILE,
                        out="rerun")[0])
    _with_base(report)
    assert _row(report, AMOUNT, "description")["origin"] == "both"


def test_a_record_after_the_import_restores_the_base(tmp_path, store_root):
    _ok(_record_create(tmp_path, _source_doc()))
    current = _imported(_source_doc())
    _, first = _merge(tmp_path, _source_doc(), current, *PROFILE, out="first")
    now = _import(tmp_path, first, current)
    _two_way(_ok(_merge(tmp_path, _source_doc(), now, *PROFILE, out="unrecorded")[0]))
    _ok(_record_next(first / "next-base.json"))
    assert _pending(store_root) is None
    _with_base(_ok(_merge(tmp_path, _source_doc(), now, *PROFILE, out="recorded")[0]))


def test_a_merge_marks_nothing(tmp_path, store_root):
    _ok(_record_create(tmp_path, _source_doc()))
    path = store_path("dev", "Primary", MODEL_GUID)
    text = path.read_text(encoding="utf-8")
    _ok(_merge(tmp_path, _source_doc(), _imported(_source_doc()), *PROFILE)[0])
    assert path.read_text(encoding="utf-8") == text


def test_a_base_file_is_never_marked(tmp_path, store_root):
    _ok(_record_create(tmp_path, _source_doc()))
    path = store_path("dev", "Primary", MODEL_GUID)
    text = path.read_text(encoding="utf-8")
    _ok(_merge(tmp_path, _source_doc(), _imported(_source_doc()), "--base", str(path))[0])
    assert path.read_text(encoding="utf-8") == text


def test_a_merge_with_no_store_asked_for_writes_no_warning(tmp_path):
    report = _ok(_merge(tmp_path, _source_doc(), _imported(_source_doc()))[0])
    assert report["warnings"] == []
