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

Every scan reads ThoughtSpot formula text with the shared ThoughtSpot lexer
(`formula_translate/refs.py` `split_literals`, the one `bracket_refs` uses), so an
apostrophe in `[OWNER'S ORDERS::amount]` or `[formula_Region's Total]` opens no string
literal. Parentheses and arguments are then found with `formula_common.close_paren` and
`split_top_level_args` on that mask. A `[ … ]` reference is opaque only when its name
holds no bracket: the translator writes `Amount [USD]` as `[formula_Amount [USD]]`, and
`REF_GRAMMAR` reads its `]]` as an escaped `]`, so the reference runs on and hides what
follows. A measure that uses a partitioned LOD is therefore refused when its formula, or
a dimension formula it reads, holds a name with a bracket (`refs.bracketed_name`: how
ThoughtSpot escapes a bracket inside a reference is unverified), and when `bracket_refs`
sees an LOD reference that this scan cannot locate (BL-699).
A lone `]` followed by a quote, a parenthesis or another reference (`p]'x`) is not
caught by either test: the translator does not escape it, so no reference parser can
read such a name back (BL-699 item 6).

Pure functions, no I/O.
"""
from __future__ import annotations

import re

from ts_cli.formula_common import close_paren, split_top_level_args
from ts_cli.formula_translate.refs import (REF_GRAMMAR, bracket_refs, bracketed_name,
                                           split_literals)

_AGGREGATES = {"sum", "average", "count", "min", "max", "median", "stddev", "variance",
               "unique count", "sum_if", "count_if", "average_if", "min_if", "max_if",
               "stddev_if", "variance_if", "unique_count_if"}
#: the same answer over source rows or over groups
_GRAIN_AGNOSTIC = ("min", "max", "unique count", "min_if", "max_if", "unique_count_if",
                   None)
_WINDOWED = ("cumulative_", "moving_")
_FN_BEFORE_RE = re.compile(r"(unique count|[a-z_]+)\s*$")
_BRACES_RE = re.compile(r"\{([^{}]*)\}")
_REF_RE = re.compile(REF_GRAMMAR)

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
_BRACKETED_NAME_REASON = (
    "uses the partitioned LOD dimension {ref}, and the name {name} holds a bracket: how "
    "ThoughtSpot escapes a bracket inside a reference is unverified, so the row-versus-"
    "group grain check (BL-629, BL-676) cannot read this formula and the measure is "
    "refused rather than translated unchecked (BL-699). Rename the column or display "
    "name without '[' or ']'")
_UNLOCATED_REASON = (
    "uses the partitioned LOD dimension {ref}, but the row-versus-group grain check "
    "(BL-629, BL-676) could not locate that reference in the formula, so the measure is "
    "refused rather than translated unchecked (BL-699)")
_PREMISE_NOTE = (
    "filters on the partitioned LOD dimension {ref} inside {fn}; translated on the "
    "premise that its source-table input {col} makes ThoughtSpot evaluate {fn} once per "
    "source row, as Databricks does. Not live-probed (BL-699): check its numbers against "
    "the Metric View.")


def _blank(token: str) -> str:
    return token[0] + " " * (len(token) - 2) + token[-1]


def _mask_for_scan(expr: str) -> str:
    """Same-length copy of ThoughtSpot formula text with the inside of every string
    literal and [ … ] reference blanked (delimiters kept), so a bracket, comma, quote or
    parenthesis inside one is not read as formula syntax. Literals and references are
    found by split_literals, which reads a reference first: a quote inside one opens
    nothing (BL-369)."""
    return "".join(_blank(seg) if lit else _REF_RE.sub(lambda m: _blank(m.group(0)), seg)
                   for lit, seg in split_literals(expr))


def _call_at(masked: str, open_pos: int) -> str | None:
    m = _FN_BEFORE_RE.search(masked[:open_pos].rstrip())
    return m.group(1) if m else None


def _close_of(masked: str, open_pos: int) -> int:
    """Index of the ')' matching masked[open_pos], or the end of the text."""
    close = close_paren(masked, open_pos)
    return close if close >= 0 else len(masked)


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
    for m in _BRACES_RE.finditer(_mask_for_scan(expr)):
        keys.update(_refs(expr[m.start(1):m.end(1)]))
    for inner in _refs(expr):
        if dim_exprs.get(inner):
            keys |= lod_partition_keys(inner, dim_exprs, seen)
    return keys


def _row_level_read(text: str, dim_exprs: dict[str, str], keys: set[str],
                    source_node: str, seen: set[str]) -> str | None:
    """The first column of the MV's source table that text reads, outside any
    group_aggregate and string literal, directly or through a translated dimension, and
    that is not a partition key; None if there is none. A joined table's column, an
    unknown reference and a partition key (physical or computed; keys are lower-cased,
    since a Databricks identifier may be written in either case) do not count (refusing
    is the loud side)."""
    for ref in _refs(_outside_group_aggregates(text)):
        if ref in seen:
            continue
        seen.add(ref)
        if ref.lower() in keys:
            continue                     # constant within the group, even if computed
        if dim_exprs.get(ref):           # a formula dimension: read through it
            found = _row_level_read(dim_exprs[ref], dim_exprs, keys, source_node, seen)
            if found:
                return found
        elif "::" in ref and ref[1:-1].split("::", 1)[0] == source_node:
            return ref                   # a source column (or a direct dimension's)
    return None


def _bracketed_name_read(expr: str, dim_exprs: dict[str, str]) -> str | None:
    """The first reference whose name holds a bracket in expr or in any dimension formula
    it reads, directly or through another (found by plain text, since such a name is
    exactly what the lexers disagree on), or None."""
    texts, seen = [expr], set()
    while texts:
        text = texts.pop()
        name = bracketed_name(text)
        if name:
            return name
        for ref, inner in dim_exprs.items():
            if inner and ref not in seen and ref in text:
                seen.add(ref)
                texts.append(inner)
    return None


def _check(expr: str, ref: str, dim_exprs: dict[str, str], keys: set[str],
           source_node: str) -> tuple[str | None, dict | None]:
    """(refusal reason, premise annotation) for the uses of `ref` in expr."""
    note = None
    masked = _mask_for_scan(expr)
    found = _find_all(expr, ref, masked)
    if not found and ref[1:-1].strip() in bracket_refs(expr):
        return _UNLOCATED_REASON.format(ref=ref), None    # the two lexers disagree
    for p in found:
        fn, in_condition, open_pos = _enclosing_aggregate(expr, p)
        if _grain_agnostic(fn):
            continue
        if not in_condition:
            return _LOD_AGG_REASON.format(ref=ref, fn=fn), None
        close = _close_of(masked, open_pos)
        # a running or moving aggregate adds its value argument only; the rest is the
        # window (sort column, bounds), which the aggregate never reads per row
        end = close
        if fn.startswith(_WINDOWED):
            inner = masked[open_pos + 1:close]
            args = split_top_level_args(inner)
            if args:
                end = open_pos + 1 + len(inner) - len(inner.lstrip()) + len(args[0])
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
    keys = {ref: {k.lower() for k in lod_partition_keys(ref, dim_exprs)}
            for ref in lod_refs}
    for entry in list(translated):
        if entry.get("role") != "measure":
            continue
        expr = entry.get("ts_expr") or ""
        notes = []
        used = sorted(r for r in lod_refs if r in expr)      # plain text: the loud side
        bracketed = _bracketed_name_read(expr, dim_exprs) if used else None
        for ref in sorted(lod_refs):
            if bracketed:                # no scan below can be trusted on this formula
                reason, note = _BRACKETED_NAME_REASON.format(ref=used[0],
                                                             name=bracketed), None
            else:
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


def _find_all(text: str, ref: str, masked: str) -> list[int]:
    """Where the reference `ref` starts in text, outside string literals (masked is
    _mask_for_scan(text), where a reference keeps its '[' and a literal's inside is
    blank)."""
    out, i = [], text.find(ref)
    while i != -1:
        if masked[i] == "[":
            out.append(i)
        i = text.find(ref, i + 1)
    return out
