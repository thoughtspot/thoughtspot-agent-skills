"""The last-sync store (design: "Last-sync store"): one local JSON file per Model, holding
the base for the next three-way merge. Stdlib only. Not pure: it reads and writes that
file and writes notes to stderr.

The base is the source's proposed bundle from the last successful sync, with its formula
ids already rewritten to the ids ThoughtSpot holds, never a ThoughtSpot export: a base
taken from ThoughtSpot would hold ThoughtSpot's own edits, and the next sync would undo
them without reporting it.

File: `{root}/{profile}/{org}/{model_guid}.json`, mode 0600, written atomically:

    {"schema": 1, "saved_at": "...Z", "proposed_tml": {...}, "instructions": [...] | null,
     "identity": {source_name: formula_id}, "source": {...}}

A lost or unusable file degrades the sync to two-way and never blocks it: for a record it
cannot use (absent, unreadable, not JSON, the wrong shape, or a Model `build_bundle`
rejects) `load_store` returns None with one line on stderr instead of raising.
`save_store` refuses, with ValueError, any record `load_store` would discard.

Each path segment is made safe on POSIX and Windows (`_segment`), and the root is made
absolute, so a relative `$TS_SEMANTIC_SYNC_HOME` cannot land in the working tree.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .bundle import Bundle, build_bundle

SCHEMA = 1
ENV_HOME = "TS_SEMANTIC_SYNC_HOME"
_REQUIRED_KEYS = ("schema", "proposed_tml", "instructions", "identity")
# Characters no segment may hold: separators, the Windows drive colon, the rest of the
# characters Windows forbids in a name, and control characters.
_UNSAFE_CHARS = re.compile(r'[/\\:<>"|?*\x00-\x1f\x7f]')
# Windows device names, reserved with or without an extension, in any case.
_RESERVED_NAME = re.compile(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?", re.IGNORECASE)
_MAX_SEGMENT = 100


def default_root() -> Path:
    """`$TS_SEMANTIC_SYNC_HOME` when set, else `~/.claude/semantic-sync`, as an absolute
    path."""
    env = os.environ.get(ENV_HOME)
    root = Path(env) if env else Path.home() / ".claude" / "semantic-sync"
    return root.expanduser().resolve()


def _segment(value: str) -> str:
    """`value` as one readable path segment, safe on POSIX and Windows:

    - `/`, `\\`, `:`, `<>"|?*` and control characters become `-`, and so does `..`, so a
      value can neither nest, climb out of the root, nor name a Windows drive;
    - trailing dots and spaces are stripped (Windows drops them);
    - a Windows device name (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`, with
      or without an extension, any case) gets a leading `-`;
    - the result is capped at 100 characters, and an empty result becomes `-`.
    """
    text = _UNSAFE_CHARS.sub("-", str(value)).replace("..", "-").rstrip(". ")
    if _RESERVED_NAME.fullmatch(text):
        text = "-" + text
    return text[:_MAX_SEGMENT].rstrip(". ") or "-"


def store_path(profile: str, org: str, model_guid: str, *, root: Path | None = None) -> Path:
    """The store file for one Model: `{root}/{profile}/{org}/{model_guid}.json`, each
    part one path segment, under an absolute root."""
    base = Path(root).expanduser().resolve() if root is not None else default_root()
    return base / _segment(profile) / _segment(org) / f"{_segment(model_guid)}.json"


def save_store(path, *, proposed_tml: dict, instructions: list[str] | None,
               identity: dict, source: dict) -> None:
    """Write the base for the next sync to `path`, atomically, mode 0600, creating the
    directories. Raises ValueError, naming the problem, for any record `load_store` would
    discard (`instructions` not None or a list of strings, `identity` not a map of strings
    to strings, `proposed_tml` not a Model `build_bundle` accepts); TypeError when a value
    is not JSON. The file already at `path` is untouched in every failure."""
    record = {
        "schema": SCHEMA,
        "saved_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "proposed_tml": proposed_tml,
        "instructions": instructions,
        "identity": identity,
        "source": source,
    }
    problem = _shape_problem(record) or _build_base(proposed_tml, instructions)[1]
    if problem:
        raise ValueError(f"not saving the last-sync record: {problem}")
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
    line on stderr naming the file, when the record is absent, unreadable, not valid JSON,
    missing a required key, of another `schema`, holding a value of the wrong type, or a
    Model `build_bundle` rejects. It returns None rather than raising in all those cases."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _note("semantic-sync: No last-sync record for this Model; the merge is two-way "
              f"(looked for {path}).")
        return None
    # An OSError, bytes that are not UTF-8, or a NUL in the path (ValueError): an unreadable
    # record degrades the sync to two-way, never blocks it.
    except Exception as exc:  # noqa: BLE001
        return _unusable(path, f"cannot read it: {exc!r}")
    try:
        data = json.loads(text)
    # Invalid JSON (ValueError) or nesting too deep to parse (RecursionError).
    except Exception as exc:  # noqa: BLE001
        return _unusable(path, f"not valid JSON: {exc!r}")
    problem = _shape_problem(data)
    if problem:
        return _unusable(path, problem)
    base, problem = _build_base(data["proposed_tml"], data["instructions"])
    if problem:
        return _unusable(path, problem)
    return base, data["identity"]


def _build_base(doc: dict, instructions) -> tuple[Bundle | None, str | None]:
    """The base Bundle from Model document `doc`, or None and why it is not usable."""
    try:
        return build_bundle(doc, [], instructions, doc.get("guid") or None), None
    # build_bundle raises AttributeError and TypeError, not only ValueError, on a malformed
    # Model (a column that is not a mapping, a list where an id belongs); any of them means
    # there is no usable base.
    except Exception as exc:  # noqa: BLE001
        return None, f"proposed_tml is not a usable Model: {exc!r}"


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
