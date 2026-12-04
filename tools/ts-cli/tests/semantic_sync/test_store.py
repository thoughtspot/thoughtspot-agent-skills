import json
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest
from ts_cli.semantic_sync.bundle import Bundle, bundle_from_tml
from ts_cli.semantic_sync.store import load_store, save_store, store_path

from tests.semantic_sync.fixtures import MODEL_GUID, model_doc

IDENTITY = {"ACME.SALES.ORDERS.order_count": "formula_Order Count"}
SOURCE = {"source": "databricks", "name": "acme.sales.orders_mv"}
INSTRUCTIONS = ["Amount is in USD.", "Order Count counts distinct orders."]


def _save(path: Path, **kw) -> None:
    args = {"proposed_tml": model_doc(), "instructions": INSTRUCTIONS,
            "identity": IDENTITY, "source": SOURCE}
    args.update(kw)
    save_store(path, **args)


def _path(tmp_path: Path) -> Path:
    return store_path("dev", "Primary", MODEL_GUID, root=tmp_path)


# --- store_path ---------------------------------------------------------------------

def test_store_path_layout(tmp_path):
    assert _path(tmp_path) == tmp_path / "dev" / "Primary" / f"{MODEL_GUID}.json"


def test_store_path_slash_in_profile_is_one_segment(tmp_path):
    path = store_path("team/dev", "Primary", MODEL_GUID, root=tmp_path)
    assert path.parent.parent.parent == tmp_path
    assert path.relative_to(tmp_path).parts == ("team-dev", "Primary", f"{MODEL_GUID}.json")


def test_store_path_backslash_and_dotdot_never_escape(tmp_path):
    path = store_path("..", "a\\b", "../../etc/passwd", root=tmp_path)
    parts = path.relative_to(tmp_path).parts
    assert len(parts) == 3
    assert all("/" not in p and "\\" not in p and ".." not in p for p in parts)
    assert parts[1] == "a-b"


def test_store_path_keeps_spaces(tmp_path):
    path = store_path("my dev profile", "Sales Org", MODEL_GUID, root=tmp_path)
    assert path.relative_to(tmp_path).parts[:2] == ("my dev profile", "Sales Org")


@pytest.mark.parametrize("segment", ["", "."])
def test_store_path_empty_or_dot_segment_stays_a_level(tmp_path, segment):
    path = store_path(segment, "Primary", MODEL_GUID, root=tmp_path)
    assert len(path.relative_to(tmp_path).parts) == 3


def test_store_path_root_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TS_SEMANTIC_SYNC_HOME", str(tmp_path / "home"))
    assert store_path("dev", "Primary", MODEL_GUID) == (
        tmp_path / "home" / "dev" / "Primary" / f"{MODEL_GUID}.json")


def test_store_path_root_argument_beats_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TS_SEMANTIC_SYNC_HOME", str(tmp_path / "env"))
    assert store_path("dev", "Primary", MODEL_GUID, root=tmp_path / "arg").is_relative_to(
        tmp_path / "arg")


def test_store_path_default_root_under_home(tmp_path, monkeypatch):
    monkeypatch.delenv("TS_SEMANTIC_SYNC_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert store_path("dev", "Primary", MODEL_GUID) == (
        tmp_path / ".claude" / "semantic-sync" / "dev" / "Primary" / f"{MODEL_GUID}.json")


# --- save_store ---------------------------------------------------------------------

def test_save_writes_schema_timestamp_and_fields(tmp_path):
    path = _path(tmp_path)
    _save(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema"] == 1
    assert data["proposed_tml"] == model_doc()
    assert data["instructions"] == INSTRUCTIONS
    assert data["identity"] == IDENTITY
    assert data["source"] == SOURCE
    saved = data["saved_at"]
    assert saved.endswith(("Z", "+00:00"))
    parsed = datetime.fromisoformat(saved.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timezone.utc.utcoffset(None)


def test_save_creates_directories_and_mode_0600(tmp_path):
    path = _path(tmp_path)
    assert not path.parent.exists()
    _save(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_overwrites_and_leaves_no_temp_files(tmp_path):
    path = _path(tmp_path)
    _save(path, instructions=["first"])
    _save(path, instructions=["second"])
    assert json.loads(path.read_text(encoding="utf-8"))["instructions"] == ["second"]
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_save_failure_keeps_the_previous_file(tmp_path):
    path = _path(tmp_path)
    _save(path, instructions=["first"])
    with pytest.raises(TypeError):
        _save(path, source={"when": object()})  # not JSON-serialisable
    assert json.loads(path.read_text(encoding="utf-8"))["instructions"] == ["first"]
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_save_rejects_a_document_that_is_not_a_model(tmp_path):
    path = _path(tmp_path)
    with pytest.raises(ValueError):
        _save(path, proposed_tml={"table": {"name": "ORDERS"}})
    assert not path.exists()


# --- load_store ---------------------------------------------------------------------

def test_round_trip(tmp_path):
    path = _path(tmp_path)
    _save(path)
    loaded = load_store(path)
    assert loaded is not None
    base, identity = loaded
    assert isinstance(base, Bundle)
    assert identity == IDENTITY
    assert base.instructions == INSTRUCTIONS
    assert base.items["instructions"].raw == {"text": INSTRUCTIONS}
    assert base.model == model_doc()
    assert base.tables == []
    assert base.guid == MODEL_GUID


def test_round_trip_items_match_bundle_from_tml(tmp_path):
    path = _path(tmp_path)
    _save(path)
    base, _ = load_store(path)
    expected = bundle_from_tml(model_doc())
    assert list(base.items) == list(expected.items)
    for key, item in expected.items.items():
        if key != "instructions":
            assert base.items[key].props == item.props, key


def test_round_trip_without_instructions(tmp_path):
    path = _path(tmp_path)
    _save(path, instructions=None)
    base, _ = load_store(path)
    assert base.instructions is None
    assert base.items["instructions"].raw == {}


def test_absent_file_is_a_plain_first_sync_note(tmp_path, capsys):
    assert load_store(_path(tmp_path)) is None
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "first sync" in err
    assert "warning" not in err.lower() and "error" not in err.lower()


def test_corrupt_json_returns_none_with_warning(tmp_path, capsys):
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert load_store(path) is None
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "warning" in err.lower()
    assert str(path) in err


@pytest.mark.parametrize("schema", [2, 0, "1", True, None])
def test_other_schema_returns_none_with_warning(tmp_path, capsys, schema):
    path = _path(tmp_path)
    _save(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema"] = schema
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_store(path) is None
    assert "schema" in capsys.readouterr().err


@pytest.mark.parametrize("key", ["schema", "proposed_tml", "identity", "instructions"])
def test_missing_required_key_returns_none_with_warning(tmp_path, capsys, key):
    path = _path(tmp_path)
    _save(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    del data[key]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_store(path) is None
    assert "warning" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("data", [
    [1, 2, 3],
    {"schema": 1, "proposed_tml": {"table": {}}, "identity": {}, "instructions": None},
    {"schema": 1, "proposed_tml": model_doc(), "identity": ["x"], "instructions": None},
    {"schema": 1, "proposed_tml": model_doc(), "identity": {"a": 1}, "instructions": None},
    {"schema": 1, "proposed_tml": model_doc(), "identity": {}, "instructions": "text"},
    {"schema": 1, "proposed_tml": model_doc(), "identity": {}, "instructions": [1]},
])
def test_malformed_content_returns_none_with_warning(tmp_path, capsys, data):
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_store(path) is None
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "warning" in err.lower()


def test_unreadable_path_returns_none_with_warning(tmp_path, capsys):
    path = _path(tmp_path)
    path.mkdir(parents=True)  # a directory where the file should be
    assert load_store(path) is None
    assert "warning" in capsys.readouterr().err.lower()


def test_non_utf8_file_returns_none_with_warning(tmp_path, capsys):
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe\x00garbage")
    assert load_store(path) is None
    assert "warning" in capsys.readouterr().err.lower()


def test_package_reexports():
    import ts_cli.semantic_sync as pkg
    from ts_cli.semantic_sync.merge import merge_bundles

    assert pkg.merge_bundles is merge_bundles
    assert pkg.load_store is load_store
    assert pkg.save_store is save_store
