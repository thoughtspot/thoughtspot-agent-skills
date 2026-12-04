"""The last-sync store (design: "Last-sync store"): one local JSON file per Model, holding
the base for the next three-way merge. Stdlib only.

The base is the source's proposed bundle from the last successful sync, with its formula
ids already rewritten to the ids ThoughtSpot holds, never a ThoughtSpot export: a base
taken from ThoughtSpot would hold ThoughtSpot's own edits, and the next sync would undo
them without reporting it.

File: `{root}/{profile}/{org}/{model_guid}.json`, mode 0600, written atomically:

    {"schema": 1, "saved_at": "...Z", "proposed_tml": {...}, "instructions": [...] | null,
     "identity": {source_name: formula_id}, "source": {...}}

A lost or unreadable file degrades the sync to two-way and never blocks it, so
`load_store` returns None with a one-line note on stderr rather than raising.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .bundle import Bundle, build_bundle

SCHEMA = 1
ENV_HOME = "TS_SEMANTIC_SYNC_HOME"
_REQUIRED_KEYS = ("schema", "proposed_tml", "instructions", "identity")


def default_root() -> Path:
    """`$TS_SEMANTIC_SYNC_HOME` when set, else `~/.claude/semantic-sync`."""
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env).expanduser()
    return Path.home() / ".claude" / "semantic-sync"


def _segment(value: str) -> str:
    """`value` as one readable path segment: `/`, `\\` and `..` become `-`, so it can
    neither nest nor climb out of the root. An empty or `.` value becomes `-` too, as
    either would otherwise drop a level."""
    text = str(value).replace("/", "-").replace("\\", "-").replace("..", "-")
    return "-" if text in ("", ".") else text


def store_path(profile: str, org: str, model_guid: str, *, root: Path | None = None) -> Path:
    """The store file for one Model: `{root}/{profile}/{org}/{model_guid}.json`, each
    part one path segment."""
    base = Path(root) if root is not None else default_root()
    return base / _segment(profile) / _segment(org) / f"{_segment(model_guid)}.json"


def save_store(path, *, proposed_tml: dict, instructions: list[str] | None,
               identity: dict, source: dict) -> None:
    """Write the base for the next sync to `path`, atomically, mode 0600, creating the
    directories. Raises ValueError when `proposed_tml` is not a Model TML document (it
    could not be loaded back as a base), and TypeError when a value is not JSON; the file
    already at `path` is untouched either way."""
    build_bundle(proposed_tml, [], instructions, None)  # the same check load_store makes
    record = {
        "schema": SCHEMA,
        "saved_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "proposed_tml": proposed_tml,
        "instructions": None if instructions is None else list(instructions),
        "identity": identity,
        "source": source,
    }
    text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    _write_atomic(Path(path), text)


def _write_atomic(path: Path, text: str) -> None:
    """Write `text` to a temp file beside `path`, chmod 0600, then replace `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.chmod(0o600)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_store(path) -> tuple[Bundle, dict] | None:
    """The base Bundle (built from the stored `proposed_tml`, with the stored instructions
    and no Tables) and the stored identity `{source_name: formula_id}`; or None, with one
    line on stderr, when the file is absent, unreadable, not valid JSON, missing a
    required key, or of another `schema`. Never raises for those cases."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _note(f"semantic-sync: no last-sync record at {path}; this is the first sync for "
              "this Model, so the merge is two-way.")
        return None
    except (OSError, UnicodeDecodeError) as exc:
        return _unusable(path, f"cannot read it: {exc}")
    try:
        data = json.loads(text)
    except ValueError as exc:
        return _unusable(path, f"not valid JSON: {exc}")
    problem = _shape_problem(data)
    if problem:
        return _unusable(path, problem)
    doc = data["proposed_tml"]
    try:
        base = build_bundle(doc, [], data["instructions"], doc.get("guid") or None)
    except ValueError as exc:
        return _unusable(path, f"its proposed_tml is not a usable Model: {exc}")
    return base, data["identity"]


def _shape_problem(data) -> str | None:
    """Why `data` is not a usable store record, or None when it is."""
    if not isinstance(data, dict):
        return "not a JSON object"
    schema = data.get("schema", None)
    if "schema" in data and (isinstance(schema, bool) or schema != SCHEMA):
        return f"schema {schema!r}, expected {SCHEMA}"
    missing = [key for key in _REQUIRED_KEYS if key not in data]
    if missing:
        return "missing " + ", ".join(missing)
    return _value_problem(data)


def _value_problem(data: dict) -> str | None:
    """Why a record holding every required key has a value of the wrong type, or None."""
    if not isinstance(data["proposed_tml"], dict):
        return "proposed_tml is not an object"
    identity = data["identity"]
    if not isinstance(identity, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in identity.items()):
        return "identity is not a map of names to formula ids"
    instructions = data["instructions"]
    if instructions is not None and not (
            isinstance(instructions, list) and all(isinstance(t, str) for t in instructions)):
        return "instructions is neither null nor a list of strings"
    return None


def _unusable(path: Path, reason: str) -> None:
    _note(f"semantic-sync: warning: ignoring the last-sync record at {path} ({reason}); "
          "the merge is two-way.")
    return None


def _note(message: str) -> None:
    print(" ".join(message.splitlines()), file=sys.stderr)
