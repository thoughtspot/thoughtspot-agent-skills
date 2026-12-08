"""Row-versus-group grain check for measures that read a partitioned LOD dimension.

A Databricks `SUM(x) OVER (PARTITION BY d)` dimension repeats its value on every source
row, so a measure aggregating it adds source rows. Its ThoughtSpot translation,
`group_aggregate ( … , { d } , … )`, is a level-of-detail construct that compiles to a
derived table with one row per group (live-probed 2026-11-16), so an outer SUM, AVERAGE
or COUNT over it adds groups. Split out of mv_translate.py under the file-size gate.

Two rules (BL-629 review, BL-676):

- An LOD in an aggregate's value is refused unless the aggregate is grain-agnostic
  (MIN, MAX, COUNT(DISTINCT), their `*_if` forms, and a running or moving MIN or MAX).
- An LOD in a condition (a `*_if` filter, the test of an `if`) is classified by the
  aggregate around it. A grain-agnostic aggregate passes. Any other passes only when the
  aggregate also reads a column of the MV's source table that is not one of that LOD's
  own partition keys, outside any `group_aggregate`, directly or through a dimension;
  for a running or moving aggregate only its value (first) argument counts, never the
  window's sort column. A joined table's column does not count: it is constant within
  each group of its join key. With no such read (`COUNT(1) FILTER (WHERE lod > 100)`)
  ThoughtSpot would count groups, so the measure is refused. A measure that passes on
  that row-level read carries a `pending_verification` annotation: the premise that the
  read makes ThoughtSpot evaluate the aggregate per source row is not live-probed, and
  nor is the refused shape's group count, which is inferred from the derived-table
  probe (BL-699).

Pure functions, no I/O.
"""
from __future__ import annotations

import re

from ts_cli.databricks.mv_expr import mask_string_literals
from ts_cli.formula_translate.refs import bracket_refs

_AGGREGATES = {"sum", "average", "count", "min", "max", "median", "stddev", "variance",
               "unique count", "sum_if", "count_if", "average_if", "min_if", "max_if",
               "stddev_if", "variance_if", "unique_count_if"}
#: the same answer over source rows or over groups
_GRAIN_AGNOSTIC = ("min", "max", "unique count", "min_if", "max_if", "unique_count_if",
                   None)
_WINDOWED = ("cumulative_", "moving_")
_FN_BEFORE_RE = re.compile(r"(unique count|[a-z_]+)\s*$")
_BRACES_RE = re.compile(r"\{([^{}]*)\}")

_LOD_AGG_REASON = (
    "aggregates the partitioned LOD dimension {ref} with {fn}: in Databricks the window "
    "value repeats on every source row and the measure adds those rows; in ThoughtSpot "
    "group_aggregate gives one row per group, so the outer {fn} would take each group "
    "once and the numbers would differ. Only MIN, MAX and COUNT(DISTINCT) are "
    "unaffected; a hand-built form must still add the value once per source row")
_LOD_COND_REASON = (
    "filters on the partitioned LOD dimension {ref} inside {fn} and reads no column of "
    "the MV's source table other than that LOD's partition keys (BL-676): Databricks "
    "counts or adds every source row that passes, but with no source-row input "
    "ThoughtSpot's {fn} would take each group once (inferred from the derived-table "
    "probe, not live-probed: BL-699). Only MIN, MAX and COUNT(DISTINCT) are unaffected; "
    "a hand-built form must still count source rows")
_PREMISE_NOTE = (
    "filters on the partitioned LOD dimension {ref} inside {fn}; translated on the "
    "premise that its source-table input {col} makes ThoughtSpot evaluate {fn} once per "
    "source row, as Databricks does. Not live-probed (BL-699): check its numbers against "
    "the Metric View.")


def _mask_for_scan(expr: str) -> str:
    """Same-length copy with string literals and [ … ] reference contents blanked, so a
    bracket or comma inside one is not read as formula syntax."""
    masked = list(mask_string_literals(expr))
    depth = 0
    for i, ch in enumerate(masked):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif depth:
            masked[i] = " "
    return "".join(masked)


def _call_at(masked: str, open_pos: int) -> str | None:
    m = _FN_BEFORE_RE.search(masked[:open_pos].rstrip())
    return m.group(1) if m else None


def _close_of(masked: str, open_pos: int) -> int:
    """Index of the ')' matching masked[open_pos], or the end of the text."""
    depth = 0
    for i in range(open_pos, len(masked)):
        if masked[i] == "(":
            depth += 1
        elif masked[i] == ")":
            depth -= 1
            if not depth:
                return i
    return len(masked)


def _first_arg_end(masked: str, open_pos: int, close: int) -> int:
    """Index of the first top-level ',' in the call opened at masked[open_pos], else its
    closing ')'."""
    depth = 0
    for i in range(open_pos + 1, close):
        if masked[i] == "(":
            depth += 1
        elif masked[i] == ")":
            depth -= 1
        elif masked[i] == "," and not depth:
            return i
    return close


def _grain_agnostic(fn: str | None) -> bool:
    # a running or moving MIN/MAX agrees at either grain; SUM/AVERAGE adds
    if fn and fn.startswith(_WINDOWED):
        return fn.endswith(("_min", "_max"))
    return fn in _GRAIN_AGNOSTIC


def _enclosing_aggregate(expr: str, pos: int) -> tuple[str | None, bool, int]:
    """(fn, in_condition, open) for expr[pos]: the nearest AGGREGATE (or running or
    moving one) whose argument list holds it, walking out through row-level calls and
    plain brackets; whether the walk passed a filter on the way (the first argument of a
    `*_if`, the test of an `if ( … )`); and the index of that aggregate's '('. fn is None
    at top level (an ANY_VALUE inline, a row reference)."""
    masked = _mask_for_scan(expr)
    depth, commas, in_condition = 0, 0, False
    for i in range(pos - 1, -1, -1):
        ch = masked[i]
        if ch == ")":
            depth += 1
        elif ch == "," and not depth:
            commas += 1
        elif ch == "(":
            if depth:
                depth -= 1
                continue
            fn = _call_at(masked, i)
            if fn == "if" or (fn and fn.endswith("_if") and not commas):
                in_condition = True
            if fn and (fn.startswith(_WINDOWED) or fn in _AGGREGATES):
                return fn, in_condition, i
            commas = 0
    return None, in_condition, -1


def _outside_group_aggregates(expr: str) -> str:
    """expr with every `group_aggregate ( … )` call blanked: what it reads is at a
    fixed grain, never a row."""
    masked = _mask_for_scan(expr)
    out = list(expr)
    for m in re.finditer(r"group_aggregate\s*\(", masked):
        start, end = m.start(), _close_of(masked, m.end() - 1)
        out[start:end + 1] = " " * (end + 1 - start)
    return "".join(out)


def _refs(text: str) -> list[str]:
    """Every [ … ] reference outside string literals, brackets kept."""
    return [f"[{name}]" for name in bracket_refs(text)]


def lod_partition_keys(ref: str, dim_exprs: dict[str, str],
                       seen: set[str] | None = None) -> set[str]:
    """The partition keys of the LOD dimension `ref`: every reference inside a `{ … }`
    grouping of its group_aggregate, and of any dimension it is built on."""
    seen = set() if seen is None else seen
    if ref in seen:
        return set()
    seen.add(ref)
    expr = dim_exprs.get(ref) or ""
    keys: set[str] = set()
    for group in _BRACES_RE.findall(mask_string_literals(expr)):
        keys.update(_refs(group))
    for inner in _refs(expr):
        if dim_exprs.get(inner):
            keys |= lod_partition_keys(inner, dim_exprs, seen)
    return keys


def _row_level_read(text: str, dim_exprs: dict[str, str], keys: set[str],
                    source_node: str, seen: set[str]) -> str | None:
    """The first column of the MV's source table that text reads, outside any
    group_aggregate and string literal, directly or through a translated dimension, and
    that is not a partition key; None if there is none. A joined table's column, an
    unknown reference and a partition key (physical or computed) do not count (refusing
    is the loud side)."""
    for ref in _refs(_outside_group_aggregates(text)):
        if ref in seen:
            continue
        seen.add(ref)
        if ref in keys:
            continue                     # constant within the group, even if computed
        if dim_exprs.get(ref):           # a formula dimension: read through it
            found = _row_level_read(dim_exprs[ref], dim_exprs, keys, source_node, seen)
            if found:
                return found
        elif "::" in ref and ref[1:-1].split("::", 1)[0] == source_node:
            return ref                   # a source column (or a direct dimension's)
    return None


def _check(expr: str, ref: str, dim_exprs: dict[str, str], keys: set[str],
           source_node: str) -> tuple[str | None, dict | None]:
    """(refusal reason, premise annotation) for the uses of `ref` in expr."""
    note = None
    masked = _mask_for_scan(expr)
    for p in _find_all(expr, ref):
        fn, in_condition, open_pos = _enclosing_aggregate(expr, p)
        if _grain_agnostic(fn):
            continue
        if not in_condition:
            return _LOD_AGG_REASON.format(ref=ref, fn=fn), None
        close = _close_of(masked, open_pos)
        # a running or moving aggregate adds its value argument only; the rest is the
        # window (sort column, bounds), which the aggregate never reads per row
        end = _first_arg_end(masked, open_pos, close) if fn.startswith(_WINDOWED) else close
        col = _row_level_read(expr[open_pos + 1:end], dim_exprs, keys, source_node, set())
        if col is None:
            return _LOD_COND_REASON.format(ref=ref, fn=fn), None
        note = note or {"kind": "pending_verification",
                        "detail": _PREMISE_NOTE.format(ref=ref, fn=fn, col=col)}
    return None, note


def refuse_aggregates_over_lods(translated: list, skipped: list, skip_names: set,
                                lod_refs: set, dim_exprs: dict[str, str],
                                source_node: str) -> None:
    """Skip a measure that sums, averages or counts a partitioned LOD dimension (or one
    built on it), or counts or sums under a condition on one without reading a column of
    the MV's source table other than that LOD's partition keys: the row-vs-group grain
    differs. Flag one that passes only on that row-level read. dim_exprs maps each
    translated dimension's reference to its ts_expr (None for a direct column dimension);
    source_node is the ThoughtSpot node of the MV's source table."""
    keys = {ref: lod_partition_keys(ref, dim_exprs) for ref in lod_refs}
    for entry in list(translated):
        if entry.get("role") != "measure":
            continue
        expr = entry.get("ts_expr") or ""
        notes = []
        for ref in sorted(lod_refs):
            reason, note = _check(expr, ref, dim_exprs, keys[ref], source_node)
            if reason:
                translated.remove(entry)
                skipped.append({"name": entry["name"], "role": "measure",
                                "reason": reason})
                skip_names.add(entry["name"])
                break
            if note:
                notes.append(note)
        else:
            entry.setdefault("annotations", []).extend(notes)


def _find_all(text: str, sub: str) -> list[int]:
    out, i = [], text.find(sub)
    while i != -1:
        out.append(i)
        i = text.find(sub, i + 1)
    return out
