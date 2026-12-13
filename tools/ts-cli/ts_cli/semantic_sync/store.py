"""The last-sync store (design: "Last-sync store"): one local JSON file per Model, holding
the base for the next three-way merge. Stdlib only. Not pure: it reads and writes that
file and writes notes to stderr.

The base is the source's proposed bundle from the last successful sync, with its formula
ids already rewritten to the ids ThoughtSpot holds, never a ThoughtSpot export: a base
taken from ThoughtSpot would hold ThoughtSpot's own edits, and the next sync would undo
them without reporting it.

File: `{root}/{profile}/{org}/{model_guid}.json`, mode 0600, written atomically; each
directory the store creates for it is mode 0700:

    {"schema": 1, "saved_at": "...Z", "proposed_tml": {...}, "instructions": [...] | null,
     "identity": {source_name: formula_id}, "source": {...},
     "pending": {"since": "...Z", "model_sha256": "...", "stale": false}}

`pending` is optional. `ts semantic merge` adds it (`mark_pending`) to the record it read,
with a fingerprint of the Model export it merged into; `ts semantic record` writes a new
record without it. While it is there the record is the base only for a merge of the same,
unchanged export (a rerun within one sync): once the Model has changed, the merge it marked
may have been imported, so the record may predate the Model, and `load_store` ignores it
until a record replaces it (PR #804 review, blocker 3).

A lost or unusable file degrades the sync to two-way and never blocks it: for a record it
cannot use (absent, unreadable, not JSON, the wrong shape, or a Model `build_bundle`
rejects) `load_store` returns None with one line on stderr instead of raising.
`save_store` refuses, with ValueError, any record `load_store` would discard.

Each path segment is made safe on POSIX and Windows (`_segment`). A relative
`$TS_SEMANTIC_SYNC_HOME` is ignored, with a warning, in favour of `~/.claude/semantic-sync`,
so the store can never land in the working tree (which may be a public repo checkout). A
`root` argument is the caller's choice and is only made absolute. Neither touches the
disk, so a bad root (a symlink loop) degrades `load_store` rather than raising.
"""
from __future__ import annotations

import hashlib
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
PENDING = "pending"
_REQUIRED_KEYS = ("schema", "proposed_tml", "instructions", "identity")
# Characters no segment may hold: separators, the Windows drive colon, the rest of the
# characters Windows forbids in a name, control characters, and lone surrogates (an
# undecodable argv byte), which cannot be encoded to UTF-8.
_UNSAFE_CHARS = re.compile(r'[/\\:<>"|?*\x00-\x1f\x7f\ud800-\udfff]')
# Windows device names, reserved with or without an extension, in any case (Microsoft's
# "Naming Files, Paths, and Namespaces": COM1-9, COM¹²³, LPT1-9, LPT¹²³; not COM0/LPT0).
_RESERVED_NAME = re.compile(
    r"(CON|PRN|AUX|NUL|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])(\..*)?",
    re.IGNORECASE)
_MAX_SEGMENT_BYTES = 200


def default_root() -> Path:
    """`$TS_SEMANTIC_SYNC_HOME` when it is set and absolute (after `~` expansion), else
    `~/.claude/semantic-sync`. A relative value is ignored with a one-line warning: it
    would put the store under whatever directory the command runs in."""
    fallback = Path(os.path.abspath(Path.home() / ".claude" / "semantic-sync"))
    env = os.environ.get(ENV_HOME)
    if not env:
        return fallback
    try:
        root = Path(env).expanduser()
    except RuntimeError:  # `~user` naming no user
        root = Path(env)
    if root.is_absolute():
        return Path(os.path.abspath(root))
    _note(f"semantic-sync: warning: {ENV_HOME}={env!r} is not an absolute path, so it is "
          f"ignored; using {fallback}.")
    return fallback


def _segment(value: str) -> str:
    """`value` as one readable path segment, safe on POSIX and Windows:

    - `/`, `\\`, `:`, `<>"|?*` and control characters become `-`, and so does `..`, so a
      value can neither nest, climb out of the root, nor name a Windows drive;
    - trailing dots and spaces are stripped (Windows drops them);
    - a Windows device name (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`, with
      or without an extension, any case) gets a leading `-`;
    - the result is capped at 200 UTF-8 bytes, cut on a character boundary, and an empty
      result becomes `-`.

    The cut and the strip come before the reserved-name check, so a long value that cuts
    down to a device name is still caught.
    """
    text = _UNSAFE_CHARS.sub("-", str(value)).replace("..", "-")
    text = _cap_bytes(text.rstrip(". "), _MAX_SEGMENT_BYTES).rstrip(". ")
    if _RESERVED_NAME.fullmatch(text):
        # The prefix can push a name at the cap one byte over; cut again. A name starting
        # with "-" is never reserved, so no second check is needed.
        text = _cap_bytes("-" + text, _MAX_SEGMENT_BYTES).rstrip(". ")
    return text or "-"


def _cap_bytes(text: str, limit: int) -> str:
    """`text` cut to at most `limit` UTF-8 bytes, never inside a character."""
    data = text.encode("utf-8")
    return text if len(data) <= limit else data[:limit].decode("utf-8", errors="ignore")


def store_path(profile: str, org: str, model_guid: str, *, root: Path | None = None) -> Path:
    """The store file for one Model: `{root}/{profile}/{org}/{model_guid}.json`, each
    part one path segment, under an absolute root."""
    base = Path(os.path.abspath(Path(root).expanduser())) if root is not None else default_root()
    return base / _segment(profile) / _segment(org) / f"{_segment(model_guid)}.json"


def save_store(path, *, proposed_tml: dict, instructions: list[str] | None,
               identity: dict, source: dict) -> None:
    """Write the base for the next sync to `path`, atomically, mode 0600, creating any
    missing directory mode 0700. Raises ValueError, naming the problem, for any record `load_store` would
    discard (`instructions` not None or a list of strings, `identity` not a map of strings
    to strings, `proposed_tml` not a Model `build_bundle` accepts); TypeError when a value
    is not JSON. The file already at `path` is untouched in every failure."""
    record = {
        "schema": SCHEMA,
        "saved_at": _now(),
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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _make_dirs(directory: Path) -> None:
    """Create `directory` and each missing parent, mode 0700 whatever the umask: the path
    names a profile, an Org id and a Model guid, which other local accounts need not list
    (final review M4). Each level is chmod-ed after mkdir, since the umask can strip
    the owner's bits too. A directory that already existed keeps its mode."""
    missing = []
    for level in (directory, *directory.parents):
        if level.is_dir():
            break
        missing.append(level)
    for level in reversed(missing):
        try:
            level.mkdir(mode=0o700)
        except FileExistsError:
            if not level.is_dir():
                raise
            continue  # another process made it meanwhile: not this store's to chmod
        level.chmod(0o700)


def _write_atomic(path: Path, text: str) -> None:
    """Write `text` to a temp file beside `path`, chmod 0600, then replace `path`."""
    _make_dirs(path.parent)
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


def load_store(path, fingerprint: str | None = None,
               warnings: list[str] | None = None) -> tuple[Bundle, dict] | None:
    """The base Bundle (built from the stored `proposed_tml`, with the stored instructions
    and no Tables) and the stored identity `{source_name: formula_id}`; or None, with one
    line on stderr naming the file, when the record is absent, unreadable, not valid JSON,
    missing a required key, of another `schema`, holding a value of the wrong type, or a
    Model `build_bundle` rejects. It returns None rather than raising in all those cases.

    A record marked `pending` is the base only when `fingerprint` (`model_fingerprint` of
    the export being merged) equals the mark's and the mark is not stale; otherwise None,
    and the reason is also appended to `warnings` when one is given."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _note("semantic-sync: no last-sync record for this Model; the merge is two-way "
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
    if PENDING in data:
        reason = _pending_problem(data[PENDING], fingerprint)
        if reason:
            return _stale(path, reason, warnings)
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


def _stale(path: Path, reason: str, warnings: list[str] | None) -> None:
    message = (f"ignoring the last-sync record at {path}: {reason}. The merge is two-way; "
               "run `ts semantic record` after the import so the next merge has a base")
    _note(f"semantic-sync: warning: {message}.")
    if warnings is not None:
        warnings.append(message)
    return None


def _note(message: str) -> None:
    print(" ".join(message.splitlines()), file=sys.stderr)


# --- a merge not followed by a record (PR #804 review, blocker 3) -------------------------

def model_fingerprint(doc) -> str:
    """sha256 of Model TML document `doc` as canonical JSON (keys sorted), so two exports
    of an unchanged Model match whatever their key order."""
    text = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pending_problem(pending, fingerprint: str | None) -> str | None:
    """Why a record marked `pending` can no longer serve as the base, or None.

    The mark says a merge was made from the record and `ts semantic record` has not run
    since; it holds `model_fingerprint` of the export that merge read. The record is still
    the base only while the Model is unchanged since then: an unchanged Model means that
    merge's output was not imported, i.e. this is a rerun of the merge within one sync. A
    changed one may mean it was imported, and the record then predates what ThoughtSpot
    holds. Once found so, the record stays unusable until a record replaces it."""
    if not isinstance(pending, dict) or pending.get("stale") is not False:
        return ("an earlier merge from it found the Model changed in ThoughtSpot since the "
                "merge before it, and `ts semantic record` has not run since")
    if fingerprint is None or pending.get("model_sha256") != fingerprint:
        since = pending.get("since")
        when = f" at {since}" if isinstance(since, str) else ""
        return (f"a merge from it{when} was not followed by `ts semantic record`, and the "
                "Model has changed in ThoughtSpot since that merge read it: if that merge "
                "was imported, the record predates the Model")
    return None


def mark_pending(path, fingerprint: str) -> bool:
    """Mark the record at `path` as merged from and not yet recorded, holding
    `fingerprint` (`model_fingerprint` of the export the merge read), so the next merge
    can tell whether this merge's output may have been imported (`load_store`).
    `ts semantic record` clears the mark: `save_store` writes a record without one.

    Rewrites the record atomically, mode 0600, as `save_store` does, and returns True when
    it wrote. Writes nothing, and returns False, for an absent, unreadable or misshapen
    record (the merge was two-way, and the next one is too), for one already marked for
    this export, and for one already found stale. Raises OSError when the rewrite fails;
    the record is then as it was."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    # Absent, unreadable, not UTF-8, not JSON: load_store ignores such a record too.
    except Exception:  # noqa: BLE001
        return False
    if _shape_problem(data):
        return False
    stale = PENDING in data  # marked, and (below) the Model changed since: stale for good
    if stale:
        old = data[PENDING]
        if isinstance(old, dict) and old.get("stale") is True:
            return False
        if _pending_problem(old, fingerprint) is None:
            return False
    data[PENDING] = {"since": _now(), "model_sha256": fingerprint, "stale": stale}
    _write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return True
