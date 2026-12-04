"""What counts as "no value", and how two values are compared (design: "What counts as
"no value""). Pure functions, stdlib only.

A value is missing when it is the `MISSING` sentinel (the key is absent), None, an empty
or whitespace-only string, or a list that is empty once cleaned (string items stripped,
missing items dropped). Zero and False are values. A property with a platform default is
compared after the default is filled in, so an absent key equals it. Strings compare
stripped.
"""
from __future__ import annotations


class _Missing:
    """The one "key absent" marker. Copying returns the same object, so `is MISSING`
    holds after a copy or deepcopy of the document that carries it."""

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


MISSING = _Missing()

# Platform defaults by property path. aggregation's default applies to measures only.
_DEFAULTS = {
    "properties.index_type": "DEFAULT",
    "properties.is_hidden": False,
}
_MEASURE_DEFAULTS = {
    "properties.aggregation": "SUM",
}


def _clean_list(values: list) -> list:
    """String items stripped, missing items dropped, order kept."""
    return [x.strip() if isinstance(x, str) else x for x in values if not is_missing(x)]


def is_missing(v) -> bool:
    if v is MISSING or v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, list):
        return not _clean_list(v)
    return False


def normalise(path: str, v, *, column_type: str | None = None):
    """`MISSING` for any missing form, unless `path` has a default (then the default);
    a present list comes back cleaned, any other present value unchanged (a string keeps
    its text as written)."""
    if not is_missing(v):
        return _clean_list(v) if isinstance(v, list) else v
    if path in _DEFAULTS:
        return _DEFAULTS[path]
    if column_type == "MEASURE" and path in _MEASURE_DEFAULTS:
        return _MEASURE_DEFAULTS[path]
    return MISSING


def _list_key(values: list):
    items = _clean_list(values)
    try:
        return frozenset(items)
    except TypeError:  # unhashable elements (e.g. dicts): fall back to ordered equality
        return items


def same(path: str, a, b, *, column_type: str | None = None) -> bool:
    """True when `a` and `b` are the same value at `path` after normalising. Lists compare
    as sets of cleaned items, case kept; strings compare stripped, case kept."""
    a = normalise(path, a, column_type=column_type)
    b = normalise(path, b, column_type=column_type)
    if a is MISSING or b is MISSING:
        return a is b
    if isinstance(a, list) and isinstance(b, list):
        return _list_key(a) == _list_key(b)
    if isinstance(a, str) and isinstance(b, str):
        return a.strip() == b.strip()
    return a == b
