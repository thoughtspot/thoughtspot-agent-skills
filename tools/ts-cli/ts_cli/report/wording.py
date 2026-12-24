"""ts_cli.report.wording — how the report names objects and gives reasons.

A failure can meet thousands of objects and ThoughtSpot's error body may quote anything, so names
are capped, a reason is given once for all the objects it applies to, and only ThoughtSpot's own
short message is quoted.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List

MAX_NAMED = 20      # names in one list
MAX_REASONS = 5     # different reasons in one text
MAX_QUOTED = 200    # characters of a message from ThoughtSpot

# Goes with a LOW, MEDIUM or HIGH verdict on a column: uses that no row above looks for.
COLUMN_LIMITS = (
    "Not read by this report: the formulas, filters and joins inside a View; uses of a Model "
    "column that has another name than the source column; alerts that show the column without "
    "filtering on it; what is built on a matching SQL View, past its direct dependents. The rows "
    "above do not count these, so check them by hand.")


def capped(labels: Iterable[str]) -> str:
    every = list(labels)
    more = len(every) - MAX_NAMED
    return ", ".join(every[:MAX_NAMED]) + (f" and {more} more" if more > 0 else "")


def name_objects(guids: Iterable[str], names: Dict[str, str]) -> str:
    return capped(f"{names[g]!r} ({g})" if names.get(g) else str(g)
                  for g in sorted(guids, key=str))


def by_reason(unread: Dict[str, str], names: Dict[str, str]) -> str:
    """The objects that could not be read (GUID -> why), each reason given once."""
    groups: Dict[str, List[str]] = {}
    for guid, why in unread.items():
        groups.setdefault(why, []).append(guid)
    largest = sorted(groups.items(), key=lambda group: (-len(group[1]), group[0]))
    told = [f"{name_objects(guids, names)}: {why}" for why, guids in largest[:MAX_REASONS]]
    rest = sum(len(guids) for _why, guids in largest[MAX_REASONS:])
    return "; ".join(told + ([f"{rest} more for other reasons"] if rest else []))


def reasons_only(reasons: Iterable[str]) -> str:
    """Different reasons that belong to no named object."""
    every = sorted(set(reasons))
    more = len(every) - MAX_REASONS
    return "; ".join(every[:MAX_REASONS] + ([f"{more} more"] if more > 0 else []))


def short(text: Any) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= MAX_QUOTED else line[:MAX_QUOTED] + "…"


def refusal(resp: Any) -> str:
    """The status of a failed request and ThoughtSpot's own message, never the rest of the body."""
    try:
        found = resp.json()
    except ValueError:
        found = None
    while isinstance(found, dict):
        found = next((found[key] for key in ("error", "message", "debug") if found.get(key)), None)
    message = f": {short(found)}" if isinstance(found, str) else ""
    return f"HTTP {resp.status_code}{message}"


def without_guid(text: str, guid: str) -> str:
    """A message about one object without its GUID, so that the same refusal of many is one
    reason."""
    return re.sub(rf"\s*\[?{re.escape(guid)}\]?", "", text)
