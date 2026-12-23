"""The pre-import check and backup behind `ts semantic backup` (design: the update import
overwrites the Model in place, so the skill keeps what it overwrites and checks nothing
changed since the merge read it). Pure functions, stdlib only; the command does the I/O.

- `export_model`: the one Model in a `ts tml export --parse` array, and its guid.
- `model_differences`: where two Model TML documents differ, as dotted paths. Only the
  Model's `tml` is compared. The export's envelope (`info`, which carries the export's own
  status) and the Tables `--associated` adds are not: the import replaces the Model alone.
- `backup_names`: the dated file names of one backup.
"""
from __future__ import annotations

from datetime import datetime

DIFF_LIMIT = 20


class ExportError(ValueError):
    """The input is not a `ts tml export --parse` array holding exactly one Model."""


def export_model(items) -> tuple[dict, str]:
    """The Model TML document of the one `type: model` item in `items`, and its guid
    (the item's, else the document's). ExportError when there is not exactly one Model,
    its `tml` is not a Model document, or it carries no guid."""
    if not isinstance(items, list):
        raise ExportError("not the JSON array `ts tml export --parse` prints")
    models = [it for it in items if isinstance(it, dict) and it.get("type") == "model"]
    if len(models) != 1:
        raise ExportError(f"expected exactly one model item, found {len(models)}")
    doc = models[0].get("tml")
    if not isinstance(doc, dict) or not isinstance(doc.get("model"), dict):
        raise ExportError("the model item's tml is not a Model TML document")
    guid = models[0].get("guid") or doc.get("guid")
    if not isinstance(guid, str) or not guid.strip():
        raise ExportError("the model item carries no guid")
    return doc, guid.strip()


def _walk_dicts(path: str, a: dict, b: dict, out: list[str]) -> None:
    for key in list(a) + [k for k in b if k not in a]:
        child = f"{path}.{key}" if path else str(key)
        if key not in a or key not in b:
            out.append(child)
        else:
            _walk(child, a[key], b[key], out)


def _walk_lists(path: str, a: list, b: list, out: list[str]) -> None:
    if len(a) != len(b):
        out.append(f"{path} ({len(a)} entries, now {len(b)})")
        return
    for i, (x, y) in enumerate(zip(a, b)):
        _walk(f"{path}[{i}]", x, y, out)


def _walk(path: str, a, b, out: list[str]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        _walk_dicts(path, a, b, out)
    elif isinstance(a, list) and isinstance(b, list):
        _walk_lists(path, a, b, out)
    elif type(a) is not type(b) or a != b:
        out.append(path or "(document)")


def model_differences(before: dict, after: dict) -> list[str]:
    """Each dotted path at which Model document `after` differs from `before`: a key on
    one side only, a value that differs, or a list whose length changed (named once).
    Key order is ignored; list order is not. Empty when the two are the same."""
    out: list[str] = []
    _walk("", before, after, out)
    return out


def backup_names(guid: str, when: datetime, attempt: int = 0) -> tuple[str, str]:
    """`{guid}-{YYYYMMDDTHHMMSSZ}.export.json` and `….model.tml`, `when` in UTC; a second
    backup stamped the same second takes `-1`, then `-2`, after the stamp."""
    stem = f"{guid}-{when.strftime('%Y%m%dT%H%M%SZ')}" + (f"-{attempt}" if attempt else "")
    return f"{stem}.export.json", f"{stem}.model.tml"
