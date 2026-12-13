import copy
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

import pytest
from ts_cli.semantic_sync.bundle import Bundle, bundle_from_tml
from ts_cli.semantic_sync import store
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


def test_save_sets_0600_even_under_a_restrictive_umask(tmp_path):
    # Under umask 0o277 mkstemp's file is 0400, so only the explicit chmod makes it 0600.
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    old = os.umask(0o277)
    try:
        _save(path)
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# --- final review M4: the directories the store creates are the owner's only -------------

_POSIX_MODES = pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")


@_POSIX_MODES
@pytest.mark.parametrize("umask", [0o022, 0o002, 0o000, 0o277], ids=oct)
def test_save_creates_each_new_directory_0700_whatever_the_umask(tmp_path, umask):
    # the path names a profile, an Org id and a Model guid: other local accounts should
    # not list them. 0o277 leaves mkdir's 0o700 at 0o500, so only a chmod makes it 0700
    root = tmp_path / "store"
    path = store_path("dev", "Primary", MODEL_GUID, root=root)
    old = os.umask(umask)
    try:
        _save(path)
    finally:
        os.umask(old)
    for directory in (root, root / "dev", path.parent):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700, directory
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@_POSIX_MODES
def test_save_leaves_the_mode_of_a_directory_that_already_existed(tmp_path):
    root = tmp_path / "store"
    (root / "dev").mkdir(parents=True)
    for directory in (tmp_path, root, root / "dev"):
        directory.chmod(0o755)
    path = store_path("dev", "Primary", MODEL_GUID, root=root)
    _save(path)
    for directory in (tmp_path, root, root / "dev"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o755, directory
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_save_under_a_file_where_a_directory_belongs_raises(tmp_path):
    (tmp_path / "dev").write_text("not a directory", encoding="utf-8")
    path = store_path("dev", "Primary", MODEL_GUID, root=tmp_path)
    with pytest.raises(OSError):
        _save(path)
    assert (tmp_path / "dev").read_text(encoding="utf-8") == "not a directory"


def test_failed_replace_keeps_the_old_file_and_no_temp(tmp_path, monkeypatch):
    path = _path(tmp_path)
    _save(path, instructions=["first"])
    calls = []

    def boom(src, dst):
        calls.append(Path(src))
        assert Path(src).exists()  # the temp file was written before the replace
        raise OSError("simulated replace failure")

    monkeypatch.setattr(store.os, "replace", boom)
    with pytest.raises(OSError, match="simulated"):
        _save(path, instructions=["second"])
    assert len(calls) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["instructions"] == ["first"]
    assert [p.name for p in path.parent.iterdir()] == [path.name]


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


def test_absent_file_is_a_plain_note(tmp_path, capsys):
    assert load_store(_path(tmp_path)) is None
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "semantic-sync: no last-sync record for this Model; the merge is two-way" in err
    assert "first sync" not in err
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


# --- fix round 1 --------------------------------------------------------------------

WINDOWS_ROOT = PureWindowsPath(r"C:\Users\u\.claude\semantic-sync")


def _windows_join(tmp_path, profile, org, guid) -> PureWindowsPath:
    """The store path's three segments joined onto a Windows root, as WindowsPath would."""
    parts = store_path(profile, org, guid, root=tmp_path).relative_to(tmp_path).parts
    return WINDOWS_ROOT.joinpath(*parts)


@pytest.mark.parametrize("profile, org, guid", [
    ("D:evil", "Primary", MODEL_GUID),
    ("dev", "A: Sales", MODEL_GUID),
    ("dev", "Primary", "D:x"),
    ("CON", "Primary", MODEL_GUID),
    ("dev", "nul.txt", MODEL_GUID),
    ("dev", "Primary", "com1"),
    ("C:\\evil", "\\\\server\\share", "LPT9.json"),
])
def test_store_path_stays_under_the_root_on_windows(tmp_path, profile, org, guid):
    joined = _windows_join(tmp_path, profile, org, guid)
    assert joined.is_relative_to(WINDOWS_ROOT), joined
    assert len(joined.relative_to(WINDOWS_ROOT).parts) == 3
    assert all(":" not in part for part in joined.relative_to(WINDOWS_ROOT).parts)


@pytest.mark.parametrize("value, expected", [
    ("A: Sales", "A- Sales"),
    ("CON", "-CON"),
    ("con.txt", "-con.txt"),
    ("Lpt3", "-Lpt3"),
    ("CONSOLE", "CONSOLE"),
    ('a<b>c"d|e?f*g', "a-b-c-d-e-f-g"),
    ("tab\there\x00nul\x1fend", "tab-here-nul-end"),
    ("trailing. . ", "trailing"),
    ("COM\u00b9", "-COM\u00b9"),
    ("lpt\u00b3.log", "-lpt\u00b3.log"),
    ("COM0", "COM0"),
    ("LPT0", "LPT0"),
    ("COM1   ", "-COM1"),
    ("Sales Org", "Sales Org"),
])
def test_store_path_segments_are_windows_safe(tmp_path, value, expected):
    path = store_path(value, "Primary", MODEL_GUID, root=tmp_path)
    assert path.relative_to(tmp_path).parts[0] == expected


def test_store_path_caps_segment_at_200_utf8_bytes(tmp_path):
    parts = store_path("p" * 300, "o" * 300, "g" * 300, root=tmp_path).relative_to(tmp_path).parts
    assert parts[0] == "p" * 200 and parts[1] == "o" * 200
    assert parts[2] == "g" * 200 + ".json"


@pytest.mark.parametrize("char, kept", [
    ("\u6570", 66),         # CJK: 3 bytes each, 300 bytes -> 66 whole characters (198 bytes)
    ("\U0001F600", 50),     # emoji: 4 bytes each, 400 bytes -> 50 whole characters
])
def test_store_path_byte_cap_cuts_on_a_character_boundary(tmp_path, char, kept):
    part = store_path(char * 100, "Primary", MODEL_GUID, root=tmp_path).relative_to(tmp_path).parts[0]
    assert part == char * kept
    assert len(part.encode("utf-8")) <= 200


def test_store_path_cjk_profile_round_trips(tmp_path):
    path = store_path("\u6570" * 100, "\U0001F600" * 100, MODEL_GUID, root=tmp_path)
    _save(path)
    assert load_store(path) is not None


@pytest.mark.parametrize("value, expected", [
    ("COM1" + " " * 196 + "x", "-COM1"),   # the cut leaves "COM1" + spaces; strip; reserved
    ("CON" + "." * 197 + "x", "CON" + "-" * 98 + ".x"),  # ".." pairs become "-": not reserved
    ("nul" + " " * 197 + "tail", "-nul"),
    ("a" * 199 + "\u6570", "a" * 199),      # a 3-byte character that would cross the cap
])
def test_store_path_cut_then_strip_then_reserved_check(tmp_path, value, expected):
    part = store_path(value, "Primary", MODEL_GUID, root=tmp_path).relative_to(tmp_path).parts[0]
    assert part == expected
    assert len(part.encode("utf-8")) <= 200


def test_store_path_lone_surrogate_does_not_raise(tmp_path):
    part = store_path("a\udcffb", "Primary", MODEL_GUID, root=tmp_path).relative_to(tmp_path).parts[0]
    assert part == "a-b"


def test_store_path_long_profile_round_trips(tmp_path):
    path = store_path("p" * 300, "Primary", MODEL_GUID, root=tmp_path)
    _save(path)
    assert load_store(path) is not None


def test_store_path_relative_env_root_falls_back_to_default(tmp_path, monkeypatch, capsys):
    work = tmp_path / "checkout"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TS_SEMANTIC_SYNC_HOME", "sync")
    path = store_path("dev", "Primary", MODEL_GUID)
    assert path == (tmp_path / "home" / ".claude" / "semantic-sync" / "dev" / "Primary"
                    / f"{MODEL_GUID}.json")
    assert not path.is_relative_to(work)
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "warning" in err.lower() and "TS_SEMANTIC_SYNC_HOME" in err


def test_store_path_env_root_with_tilde_is_used(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TS_SEMANTIC_SYNC_HOME", "~/sync-home")
    assert store_path("dev", "Primary", MODEL_GUID).is_relative_to(tmp_path / "sync-home")
    assert capsys.readouterr().err == ""


def test_symlink_loop_root_never_raises(tmp_path, capsys):
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    path = store_path("dev", "Primary", MODEL_GUID, root=loop)
    assert path.is_absolute()
    assert load_store(path) is None
    assert "warning" in capsys.readouterr().err.lower()


def test_symlink_loop_env_root_never_raises(tmp_path, monkeypatch):
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    monkeypatch.setenv("TS_SEMANTIC_SYNC_HOME", str(loop))
    assert load_store(store_path("dev", "Primary", MODEL_GUID)) is None


def test_store_path_relative_root_argument_is_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert store_path("dev", "Primary", MODEL_GUID, root=Path("rel")).is_absolute()


def _malformed_models():
    base = model_doc()["model"]
    cases = {}

    def case(label, edit):
        model = copy.deepcopy(base)
        edit(model)
        cases[label] = model

    case("columns: list of str", lambda m: m.update(columns=["Order Id"]))
    case("columns: object", lambda m: m.update(columns={"Order Id": {}}))
    case("columns: number", lambda m: m.update(columns=5))
    case("formulas: [null]", lambda m: m.update(formulas=[None]))
    case("formula id: list", lambda m: m.update(formulas=[{"id": ["x"], "expr": "1"}]))
    case("model_tables: list of str", lambda m: m.update(model_tables=["ORDERS"]))
    case("joins: list of str", lambda m: m["model_tables"][0].update(joins=["x"]))
    return cases


@pytest.mark.parametrize("label", sorted(_malformed_models()))
def test_malformed_model_inside_valid_envelope_returns_none(tmp_path, capsys, label):
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    record = {"schema": 1, "saved_at": "2026-12-05T00:00:00Z",
              "proposed_tml": {"guid": MODEL_GUID, "model": _malformed_models()[label]},
              "instructions": None, "identity": {}, "source": {}}
    path.write_text(json.dumps(record), encoding="utf-8")
    assert load_store(path) is None
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "warning" in err.lower() and str(path) in err


def test_deeply_nested_json_returns_none(tmp_path, capsys):
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
    assert load_store(path) is None
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "warning" in err.lower()


def test_nul_in_path_returns_none(tmp_path, capsys):
    path = store_path("a\x00b", "Primary", MODEL_GUID, root=tmp_path)
    assert load_store(tmp_path / "a\x00b.json") is None
    assert load_store(path) is None  # the segment rule maps NUL away; absent is a note
    assert "warning" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("kw", [
    {"identity": {"ACME.order_count": 1}},
    {"identity": ["formula_Order Count"]},
    {"instructions": [1]},
    {"instructions": "text"},
    {"instructions": ("a tuple",)},
    {"proposed_tml": ["not", "a", "dict"]},
])
def test_save_refuses_what_load_would_discard(tmp_path, kw):
    path = _path(tmp_path)
    with pytest.raises(ValueError):
        _save(path, **kw)
    assert not path.exists()


@pytest.mark.parametrize("label", sorted(_malformed_models()))
def test_save_refuses_a_malformed_model_with_value_error(tmp_path, label):
    path = _path(tmp_path)
    with pytest.raises(ValueError):
        _save(path, proposed_tml={"guid": MODEL_GUID, "model": _malformed_models()[label]})
    assert not path.exists()


# --- the pending mark: a merge not followed by a record (PR #804 review, blocker 3) --------

FP = "a" * 64
OTHER_FP = "b" * 64


def _marked(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")).get("pending")


def test_model_fingerprint_ignores_key_order_and_sees_a_value():
    doc = model_doc()
    reordered = {k: doc[k] for k in reversed(list(doc))}
    assert store.model_fingerprint(doc) == store.model_fingerprint(reordered)
    edited = copy.deepcopy(doc)
    edited["model"]["columns"][0]["description"] = "Edited"
    assert store.model_fingerprint(doc) != store.model_fingerprint(edited)


def test_mark_pending_on_no_record_writes_nothing(tmp_path):
    path = _path(tmp_path)
    assert store.mark_pending(path, FP) is False
    assert not path.parent.exists()


@pytest.mark.parametrize("text", ("not json", "[]", '{"schema": 1}', "\udcff"))
def test_mark_pending_leaves_an_unusable_record_alone(tmp_path, text):
    path = _path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(text.encode("utf-8", "surrogateescape"))
    assert store.mark_pending(path, FP) is False
    assert path.read_bytes() == text.encode("utf-8", "surrogateescape")


def test_mark_pending_adds_the_mark_and_keeps_the_record(tmp_path):
    path = _path(tmp_path)
    _save(path)
    before = json.loads(path.read_text(encoding="utf-8"))
    assert store.mark_pending(path, FP) is True
    after = json.loads(path.read_text(encoding="utf-8"))
    pending = after.pop("pending")
    assert after == before
    assert pending["model_sha256"] == FP and pending["stale"] is False
    assert datetime.fromisoformat(pending["since"].replace("Z", "+00:00")).tzinfo
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temp file left


def test_a_second_mark_for_the_same_export_writes_nothing(tmp_path, monkeypatch):
    path = _path(tmp_path)
    _save(path)
    store.mark_pending(path, FP)
    monkeypatch.setattr(store, "_write_atomic", lambda *a: pytest.fail("rewrote the record"))
    assert store.mark_pending(path, FP) is False


def test_a_mark_for_another_export_makes_the_record_stale_for_good(tmp_path, monkeypatch):
    path = _path(tmp_path)
    _save(path)
    store.mark_pending(path, FP)
    assert store.mark_pending(path, OTHER_FP) is True
    assert _marked(path)["stale"] is True
    monkeypatch.setattr(store, "_write_atomic", lambda *a: pytest.fail("rewrote the record"))
    assert store.mark_pending(path, FP) is False
    assert store.mark_pending(path, OTHER_FP) is False


def test_a_failed_mark_raises_and_keeps_the_record(tmp_path, monkeypatch):
    path = _path(tmp_path)
    _save(path)
    text = path.read_text(encoding="utf-8")

    def _fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(store.os, "replace", _fail)
    with pytest.raises(OSError, match="disk full"):
        store.mark_pending(path, FP)
    assert path.read_text(encoding="utf-8") == text
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_save_store_clears_the_mark(tmp_path):
    path = _path(tmp_path)
    _save(path)
    store.mark_pending(path, FP)
    _save(path)
    assert _marked(path) is None


def test_a_marked_record_is_the_base_while_the_model_is_unchanged(tmp_path, capsys):
    path = _path(tmp_path)
    _save(path)
    store.mark_pending(path, FP)
    warnings: list[str] = []
    loaded = load_store(path, FP, warnings)
    assert loaded is not None and loaded[1] == IDENTITY
    assert warnings == [] and capsys.readouterr().err == ""


@pytest.mark.parametrize("fingerprint", (OTHER_FP, None))
def test_a_marked_record_is_ignored_once_the_model_changed(tmp_path, capsys, fingerprint):
    path = _path(tmp_path)
    _save(path)
    store.mark_pending(path, FP)
    warnings: list[str] = []
    assert load_store(path, fingerprint, warnings) is None
    assert len(warnings) == 1 and "not followed by `ts semantic record`" in warnings[0]
    err = capsys.readouterr().err
    assert str(path) in err and "two-way" in err and err.count("\n") == 1


@pytest.mark.parametrize("pending", ("yes", None, [], {"stale": True, "model_sha256": FP},
                                     {"model_sha256": FP}))
def test_a_stale_or_misshapen_mark_is_ignored(tmp_path, pending):
    path = _path(tmp_path)
    _save(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["pending"] = pending
    path.write_text(json.dumps(data), encoding="utf-8")
    warnings: list[str] = []
    assert load_store(path, FP, warnings) is None
    assert len(warnings) == 1
