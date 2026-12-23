"""ThoughtSpot-only settings on a Model's filters (fix round 2, ruling A). Pure functions;
stdlib plus the other semantic_sync modules.

A filter's `apply_on_tables` (the tables it applies to; absent, it always applies) and
`is_single_value` (default false) are set only in ThoughtSpot: no source supplies them.
They stay out of the filter comparison (`missing.same`), and the merge treats them as
properties of each filter that the source does not supply. Modes b and c carry
ThoughtSpot's values onto the written list; mode a clears them only with `confirm_clear`
and otherwise keeps them and lists the clear for confirmation. A written filter takes the
settings of the current filter it matches: an identical one (canonical form) first, then
the next unmatched one on the same set of columns. A setting on a filter that the merged
list no longer has goes with that filter.
"""
from __future__ import annotations

import copy
from dataclasses import replace

from .missing import FILTERS, filter_columns, filter_entry_key, is_missing, same
from .resolve import Resolution

SETTINGS = ("apply_on_tables", "is_single_value")


def _entries(filters) -> list:
    return [e for e in filters if isinstance(e, dict)] if isinstance(filters, list) else []


def _settings(entry) -> tuple:
    """An entry's settings as compared: its table names (stripped, as a set), and
    is_single_value only when true, false being its default."""
    if not isinstance(entry, dict):
        return ()
    found = []
    tables = entry.get("apply_on_tables")
    if not is_missing(tables):
        names = tables if isinstance(tables, list) else [tables]
        found.append(("apply_on_tables",
                      tuple(sorted({str(t).strip() for t in names if not is_missing(t)}))))
    if entry.get("is_single_value") is True:
        found.append(("is_single_value", True))
    return tuple(found)


def held_settings(filters) -> list[str]:
    """The settings any entry of `filters` holds, in SETTINGS order."""
    names = {name for entry in _entries(filters) for name, _ in _settings(entry)}
    return [name for name in SETTINGS if name in names]


def _settings_key(filters) -> list:
    return sorted((filter_entry_key(e), s) for e in _entries(filters) if (s := _settings(e)))


def same_settings(a, b) -> bool:
    """True when the same filters (canonical form) carry the same settings in `a` and `b`."""
    return _settings_key(a) == _settings_key(b)


def _column_set(entry) -> frozenset:
    return frozenset(filter_columns(entry))


def _match(written: list, current: list) -> dict[int, int]:
    """Written index to current index: identical filters first, then filters on the same
    set of columns; each current filter is used once, in list order."""
    free = [i for i, e in enumerate(current) if isinstance(e, dict)]
    pairs: dict[int, int] = {}
    for key in (filter_entry_key, _column_set):
        for w, entry in enumerate(written):
            if w in pairs or not isinstance(entry, dict):
                continue
            hit = next((i for i in free if key(current[i]) == key(entry)), None)
            if hit is not None:
                pairs[w] = hit
                free.remove(hit)
    return pairs


def carry_settings(written, current) -> tuple[object, list[str]]:
    """A copy of `written` in which each filter takes the settings of the current filter
    it matches, and the settings this changed, in SETTINGS order."""
    out = copy.deepcopy(written)
    if not isinstance(out, list) or not isinstance(current, list):
        return out, []
    changed = set()
    for w, c in _match(out, current).items():
        before = dict(_settings(out[w]))
        for name in SETTINGS:
            if name in current[c]:
                out[w][name] = copy.deepcopy(current[c][name])
            else:
                out[w].pop(name, None)
        after = dict(_settings(out[w]))
        changed |= {name for name in SETTINGS if before.get(name) != after.get(name)}
    return out, [name for name in SETTINGS if name in changed]


def _why(res: Resolution, mode: str, has_base: bool, base, current, names: list[str]) -> str:
    """The resolver's reason, unless it rests on ThoughtSpot still holding the last-synced
    list: the settings are ThoughtSpot's change to that list, so it no longer does."""
    if not has_base or not same(FILTERS, current, base):
        return res.why
    held = " and ".join(names)
    if is_missing(res.value):
        return (f"{mode}: the source removed the last-synced filters; ThoughtSpot's match "
                f"them apart from its own {held}, which go with them")
    if mode == "c":
        return (f"c: ThoughtSpot's filters are the last-synced ones apart from its own "
                f"{held}; the source's are used")
    return res.why


def settle_filters(res: Resolution, *, mode: str, confirm_clear: bool, has_base: bool,
                   base, current) -> tuple[Resolution, bool]:
    """`res` for the Model's `filters`, as the source supplies them, with ThoughtSpot's
    settings applied per the module docstring; and whether mode a lists their clear for
    confirmation (True only without `confirm_clear`)."""
    names = held_settings(current)
    if not names:
        return res, False
    res = replace(res, why=_why(res, mode, has_base, base, current, names))
    carried, moved = carry_settings(res.value, current)
    if not moved:
        return res, False
    listed = " and ".join(moved)
    if mode != "a":
        return replace(res, value=carried,
                       why=f"{res.why}; ThoughtSpot's {listed} carried over"), False
    # as for an unsupplied property, mode a's clear has the source as its origin
    origin = "source" if res.origin == "unchanged" else res.origin
    if confirm_clear:
        return replace(res, origin=origin, why=f"{res.why}; ThoughtSpot's {listed} cleared, "
                       "as the source cannot supply it"), False
    return replace(res, value=carried, origin=origin,
                   why=f"{res.why}; ThoughtSpot's {listed} kept until confirm_clear"), True
