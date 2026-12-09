"""SQL window and semi-additive constructs -> ThoughtSpot window functions.

Split out of ``sv_translate`` (with ``sv_resolve``) when that module reached the
1000-line gate. Everything here answers "how does an aggregate over an
``OVER (...)`` clause, or a ``NON ADDITIVE BY`` metric, become a ThoughtSpot
``group_*`` / ``cumulative_*`` / ``moving_*`` / ``last_value`` call?" It takes a
resolver as a parameter and knows nothing about how identifiers are resolved,
so it sits below both ``sv_resolve`` and ``sv_translate`` in the import graph.
Names are re-exported from ``sv_translate`` so callers and tests import
unchanged.

Pure functions, no I/O.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from ts_cli.formula_common import UntranslatableError, split_top_level_args
from ts_cli.sv_sql import _split_dotted, _unquote_ident

# --- window expression handling ----------------------------------------------

_OVER_RE = re.compile(r"\bOVER\s*\(", re.IGNORECASE)

_AGG_TO_GROUP = {
    "sum": "group_sum", "count": "group_count",
    "average": "group_average", "min": "group_min", "max": "group_max",
    "unique count": "group_unique_count",
    "median": "group_aggregate", "stddev": "group_aggregate",
    "variance": "group_aggregate",
}

_AGG_TO_CUMULATIVE = {
    "sum": "cumulative_sum", "average": "cumulative_average",
    "min": "cumulative_min", "max": "cumulative_max",
}

_AGG_TO_MOVING = {
    "sum": "moving_sum", "average": "moving_average",
    "min": "moving_min", "max": "moving_max",
}


def _skip_string_literal(expr: str, i: int, n: int) -> int:
    """Advance past a single-quoted string literal starting at position i.

    Returns the index after the closing quote."""
    i += 1
    while i < n:
        if expr[i] == "'" and i + 1 < n and expr[i + 1] == "'":
            i += 2
            continue
        if expr[i] == "'":
            return i + 1
        i += 1
    return i


def _find_over_split(expr: str) -> int | None:
    """Find the position of OVER keyword outside string literals and parens.

    Returns the char index of the 'O' in OVER, or None if not found."""
    depth = 0
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "'":
            i = _skip_string_literal(expr, i, n)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and expr[i:i + 4].upper() == "OVER":
            after = i + 4
            while after < n and expr[after] in " \t\n\r":
                after += 1
            if after < n and expr[after] == "(":
                return i
        i += 1
    return None


def _extract_over_clause(expr: str, over_pos: int) -> tuple[str, str]:
    """Split expr at OVER position into (agg_sql, window_spec_inner).

    Returns the SQL before OVER and the content inside OVER(...)."""
    agg_sql = expr[:over_pos].rstrip()
    rest = expr[over_pos + 4:].lstrip()
    if not rest.startswith("("):
        raise UntranslatableError("OVER without opening paren")
    depth = 0
    for i, ch in enumerate(rest):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                inner = rest[1:i].strip()
                if rest[i + 1:].strip():
                    # `SUM(m) OVER (…) * 100` or `… / SUM(m) OVER ()`: the tail would
                    # be dropped, so the whole expression is refused
                    raise UntranslatableError(
                        "an expression continuing after OVER (...) has no translation "
                        "here (only a single windowed aggregate is mapped)")
                return agg_sql, inner
    raise UntranslatableError("OVER clause: unbalanced parentheses")


def _mask_quoted(text: str) -> str:
    """Same-length copy with quoted text ('…', "…") blanked, so keywords inside a
    quoted name or literal are not read as clauses."""
    out, quote = [], None
    for ch in text:
        if quote:
            out.append(" " if ch != quote else ch)
            if ch == quote:
                quote = None
        else:
            out.append(ch)
            if ch in "'\"":
                quote = ch
    return "".join(out)


_FRAME_KW_RE = re.compile(
    r"\b(ROWS|RANGE|GROUPS)\s+(?=BETWEEN\b|UNBOUNDED\b|CURRENT\b|INTERVAL\b|'|\d)")


def _clause_boundaries(upper: str) -> tuple:
    """Find PARTITION BY, ORDER BY and the frame (ROWS or RANGE). Searched with quoted
    text blanked, and the frame only after ORDER BY and only when a bound follows, so a
    column named `range` is not read as the frame."""
    masked = _mask_quoted(upper)
    pb = re.search(r"\bPARTITION\s+BY\b", masked)
    ob = re.search(r"\bORDER\s+BY\b", masked)
    rows = _FRAME_KW_RE.search(masked, ob.end()) if ob else None
    return pb, ob, rows


def _parse_partition_cols(spec: str, start: int, end: int) -> list[str]:
    """The PARTITION BY keys, split on top-level commas only (BL-679): a comma inside
    a call (`DATE_TRUNC('MONTH', d)`), a literal or a quoted name is part of its key.
    An expression key stays whole so the plain-column test can refuse it."""
    return split_top_level_args(spec[start:end].strip())


def _parse_order_cols(spec: str, start: int, end: int) -> list[dict]:
    text = spec[start:end].strip()
    cols: list[dict] = []
    for part in split_top_level_args(text):
        m = _ORDER_ITEM_RE.match(part)
        if not m:
            # an expression key (`yr * 100 + mo`, `a || b`) or stray text: kept whole so
            # the plain-column test refuses it, never cut to its first word
            cols.append({"col": part, "dir": "asc"})
            continue
        cols.append({"col": m.group(1), "dir": (m.group(2) or "asc").lower()})
    return cols


_ORDER_ITEM_RE = re.compile(
    r'^((?:"[^"]+"|[A-Za-z_][\w$]*)(?:\.(?:"[^"]+"|[A-Za-z_][\w$]*))*)'
    r'(?:\s+(ASC|DESC))?(?:\s+NULLS\s+(?:FIRST|LAST))?\s*$', re.IGNORECASE)


_BOUND_RE = re.compile(r"^(UNBOUNDED|\d+)\s+(PRECEDING|FOLLOWING)$|^CURRENT\s+ROW$")


def _bound(text: str) -> tuple[str, int] | None:
    """('unbounded', 0) | ('rows', n preceding; negative = following), or None."""
    m = _BOUND_RE.match(" ".join(text.split()))
    if not m:
        return None
    if m.group(1) is None:
        return ("rows", 0)
    if m.group(1) == "UNBOUNDED":
        return ("unbounded", 0 if m.group(2) == "PRECEDING" else 1)
    n = int(m.group(1))
    return ("rows", n if m.group(2) == "PRECEDING" else -n)


def _parse_frame(spec: str, kind_start: int, start: int) -> dict:
    """The frame clause as {'kind': cumulative|moving|other, 'unit': ROWS|RANGE,
    'preceding': N, 'following': M}. ThoughtSpot's moving_* takes (N preceding,
    M following); `N PRECEDING AND CURRENT ROW` is (N, 0) — offset table,
    thoughtspot-formula-patterns.md, verified 2026-06-15."""
    unit = spec[kind_start:start].strip().upper()
    text = " ".join(spec[start:].strip().upper().split())
    m = re.match(r"^BETWEEN (.+) AND (.+)$", text)
    lo, hi = (_bound(m.group(1)), _bound(m.group(2))) if m else (_bound(text), ("rows", 0))
    if lo is None or hi is None:
        return {"kind": "other", "unit": unit}
    if lo == ("unbounded", 0) and hi == ("rows", 0):
        return {"kind": "cumulative", "unit": unit}
    if lo[0] == "unbounded" or hi[0] == "unbounded" or unit != "ROWS":
        return {"kind": "other", "unit": unit}
    return {"kind": "moving", "unit": unit, "preceding": lo[1], "following": -hi[1]}


def _parse_window_spec(spec: str) -> dict[str, Any]:
    """Parse the inner content of OVER(...) into structured components."""
    if not spec.strip():
        return {"partition_by": [], "order_by": [], "frame": None}

    pb, ob, rows = _clause_boundaries(spec.upper())

    partition = []
    if pb:
        end = ob.start() if ob else (rows.start() if rows else len(spec))
        partition = _parse_partition_cols(spec, pb.end(), end)

    order = []
    if ob:
        end = rows.start() if rows else len(spec)
        order = _parse_order_cols(spec, ob.end(), end)

    frame = _parse_frame(spec, rows.start(), rows.end()) if rows else None

    return {"partition_by": partition, "order_by": order, "frame": frame}


def _unwrap_agg(ts_expr: str) -> tuple[str, str]:
    """Extract (agg_function_name, inner_args) from translated TS agg expr.

    E.g. 'sum ( [T::x] )' -> ('sum', '[T::x]')."""
    m = re.match(r"^(\w[\w ]*?)\s*\(\s*(.*)\s*\)$", ts_expr, re.DOTALL)
    if not m:
        raise UntranslatableError(
            f"cannot unwrap aggregate from '{ts_expr}' for window translation")
    return m.group(1).strip(), m.group(2).strip()


def _frame_kind(frame: dict | None, order: list) -> str | None:
    """cumulative | moving | other, or None for an unordered window (an LOD).
    An ORDER BY with no frame is SQL's default RANGE BETWEEN UNBOUNDED PRECEDING AND
    CURRENT ROW: a running total, not a grand total."""
    if not order:
        return None
    if frame is None:
        return "cumulative"
    return frame["kind"]


def _refuse_unmappable_order(partition: list, order: list) -> None:
    """moving_* / cumulative_* take their partition from the query and order ascending
    by one column (thoughtspot-formula-patterns.md, Window Functions, 2026-07-30).
    `PARTITION BY EXCLUDING <dim>` (the query's dimensions minus <dim>) is that same
    query partition, so it passes; a fixed PARTITION BY does not."""
    order_keys = [_key_name(o["col"]).casefold() for o in order]
    if partition and _excluded(partition) != order_keys:
        raise UntranslatableError(
            "a running or moving window with a PARTITION BY other than EXCLUDING its "
            "own ORDER BY columns has no native ThoughtSpot form (the partition comes "
            "from the search); build it as a sql_*_aggregate_op pass-through wrapped in "
            "group_aggregate")
    if any(not _PLAIN_COL_RE.match(o["col"]) for o in order):
        raise UntranslatableError(
            "a running or moving window ordered by an expression has no ThoughtSpot "
            "form (moving_* / cumulative_* order by columns)")
    if any(o["dir"] != "asc" for o in order):
        raise UntranslatableError(
            "a running or moving window ordered DESC has no ThoughtSpot form "
            "(moving_* / cumulative_* order ascending)")


_PLAIN_COL_RE = re.compile(r'^(?:"[^"]+"|[A-Za-z_][\w$]*)(?:\.(?:"[^"]+"|[A-Za-z_][\w$]*))*$')


def _key_name(col: str) -> str:
    """A window key as the resolver takes it: Snowflake's double quotes stripped from
    each dotted segment, as the SV expression path does before it resolves
    (`sv_sql._unquote_ident`, BL-212). `orders."Ship, Mode"` -> `orders.Ship, Mode`,
    `orders."DATE"` -> `orders.DATE`, so the key finds the construct that declares it.
    Applied only after the plain-column test, which reads the quotes.

    A quoted segment holding a dot is refused: `"regions.REGION"` names one column
    whose name is literally `regions.REGION`, and once unquoted the resolver would
    split it into table `regions`, column `REGION` (BL-679 re-review). The check is
    per segment, because a regex over the whole key also matches the `"."` between
    the segments of `"regions"."REGION"`."""
    col = col.strip()
    if any(seg.startswith('"') and seg.endswith('"') and "." in seg[1:-1]
           for seg in _split_dotted(col)):
        raise UntranslatableError(
            f"window key {col} is a quoted name containing a dot: it names one column, "
            f"not a table and a column, and the resolver splits names on dots, so it "
            f"is not translated")
    return _unquote_ident(col)


def _resolve_key(col: str, resolver: Callable[[str], str]) -> str:
    return resolver(_key_name(col))


def _refuse_unmappable_partition(partition: list[str]) -> None:
    """The documented group_* form partitions by dimension columns
    (thoughtspot-formula-patterns.md, Function Composition Rules); an expression
    partition is not a documented form, so an unordered window partitioned by
    anything but plain columns is refused (BL-679). Before this,
    `PARTITION BY DATE_TRUNC('MONTH', d)` was cut at its inner comma and each half
    resolved as a column, and `PARTITION BY id + 1` became the column `[T::id + 1]`:
    both reported TRANSLATED."""
    if _excluded(partition) is not None:
        raise UntranslatableError(
            "PARTITION BY EXCLUDING on a window with no ORDER BY is not translated yet "
            "(BL-260; it maps to group_aggregate with query_groups() minus the "
            "excluded columns)")
    bad = [p for p in partition if not _PLAIN_COL_RE.match(p)]
    if bad:
        raise UntranslatableError(
            f"PARTITION BY an expression ({' ; '.join(bad)}) is not translated: the "
            f"documented group_* form partitions by columns. Partition by a column "
            f"that holds the expression's value, or build it as a sql_*_aggregate_op "
            f"pass-through")


def _excluded(partition: list[str]) -> list[str] | None:
    """The column list of `PARTITION BY EXCLUDING a, b`, casefolded; None for any
    other partition."""
    m = re.match(r"(?i)^EXCLUDING\s+(.+)$", partition[0].strip())
    if not m:
        return None
    return [_key_name(c).casefold() for c in [m.group(1), *partition[1:]]]


def _translate_window(
    ts_agg_expr: str,
    window_spec: dict[str, Any],
    resolver: Callable[[str], str],
) -> str:
    """Translate an aggregate + OVER window spec to TS formula."""
    agg_fn, inner = _unwrap_agg(ts_agg_expr)
    partition = window_spec["partition_by"]
    order = window_spec["order_by"]
    frame = window_spec["frame"]
    kind = _frame_kind(frame, order)
    if kind in ("cumulative", "moving"):
        _refuse_unmappable_order(partition, order)

    if kind == "cumulative":
        fn = _AGG_TO_CUMULATIVE.get(agg_fn)
        if fn is None:
            raise UntranslatableError(
                f"cumulative window for '{agg_fn}' not mapped")
        cols = " , ".join(_resolve_key(o["col"], resolver) for o in order)
        return f"{fn} ( {inner} , {cols} )"

    if kind == "moving":
        fn = _AGG_TO_MOVING.get(agg_fn)
        if fn is None:
            raise UntranslatableError(
                f"moving window for '{agg_fn}' not mapped")
        if frame["preceding"] < 0 or frame["following"] < 0:
            # BL-323: a frame that leaves out the current row is a LAG/LEAD; as a
            # row-positional moving_* it is valid only at the order grain (BL-322)
            raise UntranslatableError(
                "a window frame that leaves out the current row is a LAG/LEAD, which "
                "moving_* reproduces only at the order column's own grain (BL-322, "
                "BL-323); build it with a date-shifted join instead")
        cols = " , ".join(_resolve_key(o["col"], resolver) for o in order)
        return f"{fn} ( {inner} , {frame['preceding']} , {frame['following']} , {cols} )"
    if kind == "other":
        raise UntranslatableError(
            f"window frame {frame.get('unit', '')} with these bounds has no ThoughtSpot "
            f"form (moving_* counts ROWS between N preceding and M following; a RANGE "
            f"offset, an UNBOUNDED FOLLOWING end, or an unparsed bound is refused)")

    group_fn = _AGG_TO_GROUP.get(agg_fn)
    if group_fn is None:
        raise UntranslatableError(
            f"window function for '{agg_fn}' not mapped")
    if not partition:
        return f"{group_fn} ( {inner} )"
    _refuse_unmappable_partition(partition)
    resolved_parts = [_resolve_key(p, resolver) for p in partition]
    parts_str = " , ".join(resolved_parts)
    return f"{group_fn} ( {inner} , {parts_str} )"


# --- semi-additive wrapping --------------------------------------------------

def _wrap_semi_additive(
    ts_expr: str,
    semi_additive: dict[str, str],
    resolver: Callable[[str], str],
) -> str:
    """Wrap a translated expression with last_value/first_value for
    semi-additive metrics.

    asc -> last_value (latest value); desc -> first_value (earliest value)."""
    order_col = resolver(semi_additive["order_col"])
    direction = semi_additive.get("direction", "asc")
    fn = "last_value" if direction == "asc" else "first_value"
    return f"{fn} ( {ts_expr} , query_groups ( ) , {{{order_col}}} )"
