"""Filter scope for Sisense widget measures: conditions and measured values.

Pure functions, no I/O. Used by ``functions.translate_jaql`` (measured values inside a
JAQL formula) and ``widget_fields`` (pivot member conditions). Every expression this
module builds is already in ThoughtSpot's final literal form, so callers splice it in AFTER
``ts_finalize_formula`` has run on the surrounding text.

**Measured value** ``(count([id]), [Status])`` with a member filter on ``[Status]``: the
value's own filter REPLACES any dashboard or widget filter on ``[Status]`` (a HIRED
measured value keeps its count under a ``Status = APPLIED`` widget filter; verified on a
live Sisense cube). ThoughtSpot: ``group_aggregate ( unique_count_if ( [Status] = 'HIRED' ,
[id] ) , <groups> , query_filters ( ) - { [Status] } )``. A plain ``*_if`` would be narrowed
by the filter. This is the only place a widget measure is wrapped in ``group_aggregate``.

A widget's own filters and the dashboard filters it ignores are not handled here: the
filter stays in the tile's search and the tile is excluded from the Liveboard filters it
overrides or ignores (``widget_fields.build_scope``). A condition inside the measure would
not restrict the rows, so a grouped tile would show extra groups.

``<groups>`` is ``{ }`` for a single-value widget (indicator) and ``query_groups ( )``
otherwise, so a grouped chart keeps its rows.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ts_cli.formula_text import ts_string_literal

# A ThoughtSpot aggregate call in translated text. ``unique count`` precedes ``count`` and
# the ``*_if`` forms precede their bases so the longest name wins at each position.
_AGG_NAMES = ("unique_count_if", "unique count", "count_if", "sum_if", "average_if",
              "min_if", "max_if", "sum", "count", "average", "min", "max", "stddev",
              "variance", "median")
_AGG_CALL = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(n) for n in _AGG_NAMES)
                       + r")\s*\(")
_GA_CALL = re.compile(r"(?<![A-Za-z0-9_])group_aggregate\s*\(")
# plain aggregate -> its conditional form; None = no catalogued *_if, use if/then/else null
_COND_FORM = {"sum": "sum_if", "count": "count_if", "unique count": "unique_count_if"}

GROUPS_SINGLE = "{ }"
GROUPS_QUERY = "query_groups ( )"


@dataclass
class Scope:
    """How a widget's measured values are grouped: ``{ }`` for a single-value widget,
    ``query_groups ( )`` otherwise (see module docstring)."""
    groups: str = GROUPS_QUERY


# --------------------------------------------------------------------------- #
# Literals and conditions
# --------------------------------------------------------------------------- #
def _literal(v, numeric: bool = False) -> str:
    """A filter member -> ThoughtSpot literal. Numbers are bare; so is a numeric string
    on a numeric column (JAQL sends members as strings, ``"1"`` for a numeric flag, and
    ``[flag] = '1'`` does not compile against a number column)."""
    if numeric and isinstance(v, str):
        try:
            float(v)
            return v.strip()
        except ValueError:
            pass
    if isinstance(v, bool):
        return ts_string_literal(str(v).lower())
    if isinstance(v, (int, float)):
        return repr(v)
    return ts_string_literal(str(v))


_RANGE_OPS = (("equals", "="), ("from", ">="), ("fromNotEqual", ">"),
              ("to", "<="), ("toNotEqual", "<"))


def _member_values(r: dict) -> tuple:
    """-> ('members' | 'exclude' | None, raw member list)."""
    if "members" in r:
        return "members", list(r.get("members") or [])
    if "exclude" in r:
        return "exclude", list((r.get("exclude") or {}).get("members") or [])
    return None, []


def _member_condition(col_ref: str, kind: str, vals: list) -> str | None:
    if not vals:
        return None
    if kind == "members":
        return f"{col_ref} = {vals[0]}" if len(vals) == 1 else \
            f"{col_ref} in {{ {' , '.join(vals)} }}"
    return f"{col_ref} != {vals[0]}" if len(vals) == 1 else \
        f"not ( {col_ref} in {{ {' , '.join(vals)} }} )"


def _no_form(col_ref: str, r: dict, what: str) -> tuple:
    """An ``all`` (or empty) filter restricts nothing; anything else has no form."""
    if r.get("all") or not r:
        return None, ""
    return None, f"filter on {col_ref} ({', '.join(sorted(r))}) has no {what} form"


def filter_condition(col_ref: str, raw: dict, datatype: str = "") -> tuple:
    """Sisense JAQL filter dict on ``col_ref`` -> (condition | None, error | "").

    members -> ``= v`` / ``in { … }``; exclude -> ``!= v`` / ``not ( … in { … } )``;
    from/to/fromNotEqual/toNotEqual/equals -> comparisons joined by ``and``. An ``all``
    filter (or an empty member list) restricts nothing -> (None, ""). Any other shape
    (relative date, top-N, ranking, nested condition) -> (None, error). ``datatype`` is
    the JAQL item's own (``numeric`` / ``text`` / ``datetime``); a member list on a
    datetime column is refused, since its literal form depends on the warehouse.
    """
    r = raw or {}
    dtype = (datatype or "").lower()
    kind, members = _member_values(r)
    if kind and dtype == "datetime":
        return None, f"member filter on date column {col_ref} has no condition form"
    if kind:
        vals = [_literal(v, dtype == "numeric") for v in members]
        return _member_condition(col_ref, kind, vals), ""
    parts = [f"{col_ref} {op} {_literal(r[k], dtype == 'numeric')}"
             for k, op in _RANGE_OPS if r.get(k) is not None]
    if parts:
        return " and ".join(parts), ""
    return _no_form(col_ref, r, "condition")


def and_conds(conds) -> str | None:
    """Join conditions with ``and`` (each parenthesised when there is more than one)."""
    cs = [c for c in conds if c]
    if not cs:
        return None
    if len(cs) == 1:
        return cs[0]
    return " and ".join(f"( {c} )" for c in cs)


# --------------------------------------------------------------------------- #
# Aggregate-call rewriting
# --------------------------------------------------------------------------- #
def _close_paren(s: str, open_idx: int) -> int:
    """Index of the ')' matching '(' at ``open_idx``, skipping quoted literals; -1 if none."""
    depth, quote = 0, None
    for i in range(open_idx, len(s)):
        ch = s[i]
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def map_agg_calls(expr: str, fn, into_group_aggregate: bool = False) -> str:
    """Apply ``fn(name, arg_text) -> replacement`` to every top-level aggregate call.

    A ``group_aggregate ( … )`` call is left untouched (it is already scoped), unless
    ``into_group_aggregate``: then ``fn`` is applied to the aggregates in its first argument
    and its groups and filter set are kept (a pivot member's condition must reach a measure
    that already drops a filter)."""
    out, i = [], 0
    while i < len(expr):
        m_agg = _AGG_CALL.search(expr, i)
        m_ga = _GA_CALL.search(expr, i)
        if m_ga and (not m_agg or m_ga.start() <= m_agg.start()):
            open_idx = expr.index("(", m_ga.start())
            end = _close_paren(expr, open_idx)
            if end == -1:
                return expr
            if into_group_aggregate:
                first, comma, rest = _split_first_arg(expr[open_idx + 1:end])
                if comma:
                    inner = map_agg_calls(first, fn, True)
                    out.append(f"{expr[i:open_idx + 1]} {inner} , {rest} )")
                    i = end + 1
                    continue
            out.append(expr[i:end + 1])
            i = end + 1
            continue
        if not m_agg:
            out.append(expr[i:])
            break
        open_idx = expr.index("(", m_agg.start())
        end = _close_paren(expr, open_idx)
        if end == -1:
            return expr
        out.append(expr[i:m_agg.start()])
        out.append(fn(m_agg.group(1), expr[open_idx + 1:end].strip()))
        i = end + 1
    return "".join(out)


def _conditional_call(name: str, arg: str, cond: str | None) -> str:
    """``name(arg)`` restricted to rows where ``cond`` holds."""
    if not cond:
        return f"{name} ( {arg} )"
    if name.endswith("_if"):                       # already conditional: AND the conditions
        inner_cond, _, value = _split_first_arg(arg)
        return f"{name} ( ( {inner_cond} ) and ( {cond} ) , {value} )"
    form = _COND_FORM.get(name)
    if form:
        return f"{form} ( {cond} , {arg} )"
    return f"{name} ( if ( {cond} ) then {arg} else null )"


def _split_first_arg(arg: str) -> tuple:
    """'c , v' -> ('c', ',', 'v') at the first top-level comma."""
    depth, quote = 0, None
    for i, ch in enumerate(arg):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            return arg[:i].strip(), ",", arg[i + 1:].strip()
    return arg, "", ""


def measured_expression(expr: str, scope: Scope, cond: str | None, drop_cols) -> str:
    """Restrict every top-level aggregate in translated ``expr`` to ``cond`` and drop the
    query filters on ``drop_cols``: ``group_aggregate ( agg_if ( cond ) , <groups> ,
    query_filters ( ) - { … } )``."""
    drop = " , ".join(sorted(set(drop_cols)))

    def one(name, arg):
        call = _conditional_call(name, arg, cond)
        return f"group_aggregate ( {call} , {scope.groups} , query_filters ( ) - {{ {drop} }} )"

    return map_agg_calls(expr, one)


# --------------------------------------------------------------------------- #
# Measured values in JAQL source
# --------------------------------------------------------------------------- #
_PLACEHOLDER = re.compile(r"^\[[^\[\]]+\]$")


def _jaql_close(s: str, open_idx: int) -> int:
    depth = 0
    for i in range(open_idx, len(s)):
        if s[i] in "([":
            depth += 1
        elif s[i] in ")]":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _split_args(s: str) -> list:
    args, depth, buf = [], 0, []
    for ch in s:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "," and depth == 0:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    args.append("".join(buf).strip())
    return args


def extract_measured_values(source: str) -> tuple:
    """Replace each measured value ``(expr, [k1], [k2]…)`` in JAQL ``source`` by a sentinel.

    A measured value is a GROUPING parenthesis (not a function call: no identifier right
    before it) holding two or more top-level arguments of which all but the first are bare
    ``[placeholder]`` tokens. Returns ``(source_with_sentinels, [(sentinel_key, expr,
    [k1, …]), …])``; sentinels are ``[__mv0]``, ``[__mv1]``, …"""
    found, out, i, n = [], [], 0, 0
    while i < len(source):
        ch = source[i]
        if ch == "(" and not re.search(r"[A-Za-z0-9_]\s*$", source[:i]):
            close = _jaql_close(source, i)
            if close != -1:
                args = _split_args(source[i + 1:close])
                if len(args) >= 2 and all(_PLACEHOLDER.match(a) for a in args[1:]):
                    key = f"__mv{n}"
                    n += 1
                    found.append((key, args[0], [a[1:-1].strip() for a in args[1:]]))
                    out.append(f"[{key}]")
                    i = close + 1
                    continue
        out.append(ch)
        i += 1
    return "".join(out), found
