"""Row-versus-group grain check for measures that read a partitioned LOD dimension.

A Databricks `SUM(x) OVER (PARTITION BY d)` dimension repeats its value on every source
row, so a measure aggregating it adds source rows. Its ThoughtSpot translation,
`group_aggregate ( … , { d } , … )`, is a level-of-detail construct that compiles to a
derived table with one row per group (live-probed 2026-11-16), so an outer SUM, AVERAGE
or COUNT over it adds groups. Split out of mv_translate.py under the file-size gate.

Two rules (BL-629 review, BL-676):

- An LOD in an aggregate's value is refused unless the aggregate is grain-agnostic
  (MIN, MAX, COUNT(DISTINCT) and their `*_if` forms).
- An LOD in a condition (a `*_if` filter, the test of an `if`) is classified by the
  aggregate around it. A grain-agnostic aggregate passes; any other passes only when the
  aggregate also reads a source column that is not an LOD partition key, outside any
  `group_aggregate`, directly or through a dimension. That is the premise the exemption
  rests on: the aggregate then has a row-level input. With only literals, LODs and
  partition keys (`COUNT(1) FILTER (WHERE lod > 100)`), it counts groups, so it is
  refused. Neither form is live-probed (BL-629 lists LOD positions as unprobed).

Pure functions, no I/O.
"""
from __future__ import annotations

import re

from ts_cli.databricks.mv_expr import mask_string_literals

_AGGREGATES = {"sum", "average", "count", "min", "max", "median", "stddev", "variance",
               "unique count", "sum_if", "count_if", "average_if", "min_if", "max_if",
               "stddev_if", "variance_if", "unique_count_if"}
#: the same answer over source rows or over groups
_GRAIN_AGNOSTIC = ("min", "max", "unique count", "min_if", "max_if", "unique_count_if",
                   None)
_FN_BEFORE_RE = re.compile(r"(unique count|[a-z_]+)\s*$")
_REF_RE = re.compile(r"\[[^\[\]]+\]")
_PHYSICAL_RE = re.compile(r"^\[[^\[\]]+::[^\[\]]+\]$")
_BRACES_RE = re.compile(r"\{([^{}]*)\}")

_LOD_AGG_REASON = (
    "aggregates the partitioned LOD dimension {ref} with {fn}: in Databricks the window "
    "value repeats on every source row and the measure adds those rows; in ThoughtSpot "
    "group_aggregate gives one row per group, so the outer {fn} counts each group once "
    "and the numbers differ. MIN, MAX and COUNT(DISTINCT) agree; build this one by hand")
_LOD_COND_REASON = (
    "filters on the partitioned LOD dimension {ref} inside {fn} and reads no other "
    "source column than LOD partition keys (BL-676): Databricks counts or adds every "
    "source row that passes, but with the LOD as its only column input ThoughtSpot's "
    "{fn} would take each group once, and the numbers differ. MIN, MAX and "
    "COUNT(DISTINCT) agree; build this one by hand")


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


def _enclosing_aggregate(expr: str, pos: int) -> tuple[str | None, bool, int]:
    """(fn, in_condition, open) for expr[pos]: the nearest AGGREGATE whose argument list
    holds it, walking out through row-level calls and plain brackets; whether the walk
    passed a filter on the way (the first argument of a `*_if`, the test of an
    `if ( … )`); and the index of that aggregate's '('. fn is None at top level (an
    ANY_VALUE inline, a row reference)."""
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
            if fn and fn.startswith(("cumulative_", "moving_")):
                # a running or moving MIN/MAX agrees at either grain; SUM/AVERAGE adds
                return ("max" if fn.endswith(("_min", "_max")) else fn), in_condition, i
            if fn in _AGGREGATES:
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


def partition_keys(dim_exprs: dict[str, str]) -> set[str]:
    """Every reference inside a `{ … }` grouping of a dimension's group_aggregate."""
    keys: set[str] = set()
    for expr in dim_exprs.values():
        text = mask_string_literals(expr or "")
        for group in _BRACES_RE.findall(text):
            keys.update(_REF_RE.findall(group))
    return keys


def _reads_row_column(text: str, dim_exprs: dict[str, str], keys: set[str],
                      seen: set[str]) -> bool:
    """Whether text reads a source column that is not a partition key, outside any
    group_aggregate, directly or through a translated dimension. An unknown reference
    counts as not row-level (refusing is the loud side)."""
    for ref in _REF_RE.findall(_outside_group_aggregates(text)):
        if ref in seen:
            continue
        seen.add(ref)
        if dim_exprs.get(ref):           # a formula dimension: read through it
            if _reads_row_column(dim_exprs[ref], dim_exprs, keys, seen):
                return True
        elif _PHYSICAL_RE.match(ref) and ref not in keys:
            return True                  # a source column (or a direct dimension's)
    return False


def _refusal(expr: str, ref: str, dim_exprs: dict[str, str], keys: set[str]) -> str | None:
    for p in _find_all(expr, ref):
        fn, in_condition, open_pos = _enclosing_aggregate(expr, p)
        if fn in _GRAIN_AGNOSTIC:
            continue
        if not in_condition:
            return _LOD_AGG_REASON.format(ref=ref, fn=fn)
        args = expr[open_pos:_close_of(_mask_for_scan(expr), open_pos) + 1]
        if not _reads_row_column(args, dim_exprs, keys, set()):
            return _LOD_COND_REASON.format(ref=ref, fn=fn)
    return None


def refuse_aggregates_over_lods(translated: list, skipped: list, skip_names: set,
                                lod_refs: set, dim_exprs: dict[str, str]) -> None:
    """Skip a measure that sums, averages or counts a partitioned LOD dimension (or one
    built on it), or counts or sums only a literal under a condition on one: the
    row-vs-group grain differs. dim_exprs maps each translated dimension's reference to
    its ts_expr (None for a direct column dimension)."""
    keys = partition_keys(dim_exprs)
    for entry in list(translated):
        if entry.get("role") != "measure":
            continue
        expr = entry.get("ts_expr") or ""
        for ref in sorted(lod_refs):
            reason = _refusal(expr, ref, dim_exprs, keys)
            if reason:
                translated.remove(entry)
                skipped.append({"name": entry["name"], "role": "measure",
                                "reason": reason})
                skip_names.add(entry["name"])
                break


def _find_all(text: str, sub: str) -> list[int]:
    out, i = [], text.find(sub)
    while i != -1:
        out.append(i)
        i = text.find(sub, i + 1)
    return out
