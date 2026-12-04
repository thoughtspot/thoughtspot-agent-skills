"""Resolve one property from base (B), current (C) and proposed (P) under a master mode
(design: "Master modes" and "What counts as "no value""). Pure functions, stdlib only.

Modes: "a" source master, replace; "b" source master, keep ThoughtSpot extras;
"c" ThoughtSpot master, augment. Presence is decided on the value as given (an absent
key is "no value" even where the platform has a default), and every equality test goes
through `same`, which fills defaults for the comparison only. The result is the winning
value as given (a list cleaned of blank items), or MISSING; never a filled-in default.

`supplied` says whether the source can express the property at all; a missing P with
`supplied=True` is "no value", which is "no opinion" in modes b and c unless a base shows
the source cleared a value ThoughtSpot still holds.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .missing import MISSING, is_missing, normalise, same

MODES = ("a", "b", "c")


@dataclass(frozen=True)
class Resolution:
    """`value` is the winning value as given (MISSING when the result is no value). `origin` is one of
    "unchanged" (C and P agree), "source", "thoughtspot", "both" or "unknown origin"
    (no base, so who changed what cannot be told). `overwrote_thoughtspot` marks a
    ThoughtSpot value the result replaces that was, or may have been, edited there."""

    value: object
    origin: str
    overwrote_thoughtspot: bool
    why: str


@dataclass(frozen=True)
class _State:
    path: str
    column_type: str | None
    base: object
    current: object
    proposed: object
    has_base: bool
    current_is_default: bool = False

    def same(self, x, y) -> bool:
        return same(self.path, x, y, column_type=self.column_type)

    def has_current(self) -> bool:
        """ThoughtSpot holds a value: a present C, or (see `_holds_default`) the
        default its export leaves out."""
        return self.current_is_default or not is_missing(self.current)


def _clean(path: str, v):
    """MISSING for any missing form; a present value as `normalise` gives it (a list
    cleaned, anything else unchanged). Never fills a default."""
    return MISSING if is_missing(v) else normalise(path, v)


def _holds_default(s: _State) -> bool:
    """With a base, on a path with a platform default, an absent C that differs from B
    is ThoughtSpot holding the default: its export leaves out a key at the default, so
    an un-hide or an index reset reads as absent. Without a base it is a gap."""
    has_default = normalise(s.path, MISSING, column_type=s.column_type) is not MISSING
    return (s.has_base and has_default and is_missing(s.current)
            and not s.same(s.current, s.base))


def _state(path, column_type, base, current, proposed, has_base) -> _State:
    base, current, proposed = (_clean(path, v) for v in (base, current, proposed))
    s = _State(path, column_type, base, current, proposed, has_base)
    return replace(s, current_is_default=_holds_default(s))


def _check_mode(mode: str) -> None:
    if mode not in MODES:
        raise ValueError(f"unknown master mode {mode!r}; expected one of {MODES}")


def _origin(mode: str, supplied: bool, s: _State, value) -> str:
    if not supplied:  # P is ignored, so only a mode-a clear of a present value moves
        return "source" if mode == "a" and _cleared(s, value) else "unchanged"
    if s.same(s.current, s.proposed):
        return "unchanged"
    if not s.has_base:
        return "unknown origin"
    if s.same(s.base, s.current):
        return "source"
    if s.same(s.base, s.proposed):
        return "thoughtspot"
    return "both"


def _cleared(s: _State, value) -> bool:
    return is_missing(value) and not is_missing(s.current)


def _overwrote(s: _State, value) -> bool:
    if not s.has_current() or s.same(value, s.current):
        return False
    return not s.has_base or not s.same(s.current, s.base)


def _not_supplied(mode: str, s: _State):
    if mode == "a":
        return MISSING, "a: the source does not supply this property, so it is cleared"
    return s.current, "the source does not supply this property; ThoughtSpot's value kept"


def _proposed_present(mode: str, s: _State):
    if mode in ("a", "b"):
        return s.proposed, f"{mode}: the source has a value"
    if s.has_base and s.same(s.current, s.base):
        return s.proposed, "c: ThoughtSpot still holds the last-synced value"
    if s.current_is_default:
        return s.current, "c: ThoughtSpot set it back to the default; kept (key left out)"
    if s.has_current():
        return s.current, "c: ThoughtSpot has a value"
    return s.proposed, "c: ThoughtSpot has no value; the source's is used"


def _proposed_missing(mode: str, s: _State):
    if s.has_base and not is_missing(s.base) and s.same(s.current, s.base):
        return MISSING, "the source cleared the last-synced value and ThoughtSpot kept it"
    if mode == "a":
        return MISSING, "a: the source has no value, so it is cleared"
    return s.current, f"{mode}: the source has no value (no opinion); ThoughtSpot's kept"


def _scalar(mode: str, supplied: bool, s: _State):
    if not supplied:
        return _not_supplied(mode, s)
    if not is_missing(s.proposed):
        return _proposed_present(mode, s)
    return _proposed_missing(mode, s)


def _finish(mode: str, supplied: bool, s: _State, value, why: str) -> Resolution:
    value = _clean(s.path, value)
    return Resolution(value, _origin(mode, supplied, s, value), _overwrote(s, value), why)


def resolve_property(path, *, mode, supplied: bool, base, current, proposed,
                     has_base: bool, column_type=None) -> Resolution:
    """Resolve a single-valued property per the mode tables."""
    _check_mode(mode)
    s = _state(path, column_type, base, current, proposed, has_base)
    return _finish(mode, supplied, s, *_scalar(mode, supplied, s))


def _items(v) -> list:
    return [] if is_missing(v) else list(v)


def _union(s: _State):
    """(C | P) - (B - P) with a base, C | P without; current's order, then new items."""
    proposed = _items(s.proposed)
    removed = set(_items(s.base)) - set(proposed) if s.has_base else set()
    merged = dict.fromkeys(_items(s.current) + proposed)
    kept = [x for x in merged if x not in removed]
    if s.has_base:
        return kept, "union of ThoughtSpot and source, less synonyms the source removed"
    return kept, "union of ThoughtSpot and source synonyms"


def _synonyms(mode: str, supplied: bool, s: _State):
    if not supplied:
        return _not_supplied(mode, s)
    if mode == "a":
        return s.proposed, "a: the source's synonyms replace ThoughtSpot's"
    return _union(s)


def resolve_synonyms(path, *, mode, supplied: bool, base, current, proposed,
                     has_base: bool, column_type=None) -> Resolution:
    """Resolve a synonym list: mode a takes the source's list; b and c take the union,
    and with a base drop a synonym the source removed (it was in the base, so it was not
    added in ThoughtSpot). The value is a list, or MISSING when nothing is left."""
    _check_mode(mode)
    s = _state(path, column_type, base, current, proposed, has_base)
    return _finish(mode, supplied, s, *_synonyms(mode, supplied, s))


def _filters(mode: str, supplied: bool, s: _State):
    if not supplied:
        return _not_supplied(mode, s)
    if mode == "c" and s.has_current():
        return s.current, "c: ThoughtSpot has filters; kept"
    if mode == "c":
        return s.proposed, "c: ThoughtSpot has no filters; the source's are used"
    if is_missing(s.proposed):
        return MISSING, f"{mode}: the source has no filters, so the Model's are removed"
    return s.proposed, f"{mode}: the source's filters replace ThoughtSpot's"


def resolve_filters(path, *, mode, supplied: bool, base, current, proposed,
                    has_base: bool, column_type=None) -> Resolution:
    """Resolve a Model's `filters` list as one value, compared on `same`'s canonical form:
    modes a and b take the source's list, an absent one included, as a filter decides
    every number the Model returns; mode c keeps ThoughtSpot's when it has one, even
    the last-synced list, and otherwise takes the source's."""
    _check_mode(mode)
    s = _state(path, column_type, base, current, proposed, has_base)
    return _finish(mode, supplied, s, *_filters(mode, supplied, s))
