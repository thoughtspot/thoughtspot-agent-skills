"""Parsed Metric View -> translated ThoughtSpot formulas
(`ts databricks translate-formulas`).

Pure functions: parse-mv dict + alias->table map in, JSON-ready dict out.
No I/O, no network calls. stdlib only
(a retired Genie-runtime constraint, no longer required — see the package docstring).

Mapping rules: agents/shared/mappings/ts-databricks/
ts-databricks-formula-translation.md and ts-from-databricks-rules.md
(window decision tree). Cross-measure refs are INLINED via the dependency
DAG (topological substitution) — Databricks needs no phased import; do not
port split_for_phased_import/build_formula_levels (spec §Background).

Windowed-measure translation (trailing/leading/cumulative/current decision
tree) lives in the sibling mv_window_translate.py (split out under the
file-size warn line, BL-063 PR3); this module re-exports
translate_window_measure so it remains part of this module's public API.
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from typing import Callable

from ts_cli.databricks.mv_expr import (
    mask_string_literals,
    split_dot_path,
    strip_sql_comments,
)
from ts_cli.databricks.mv_latest_period import (
    PASSTHROUGH_NOTE, names_in, references, translate_latest_period_flag, whole_table_lods)
from ts_cli.databricks.mv_sql import UntranslatableError, translate_sql_expr
from ts_cli.sql_forms import sqlf_aggregate_window_values
from ts_cli.formula_week import week_start_note
from ts_cli.databricks.mv_window_translate import translate_window_measure


def reused_physicals(tables: dict) -> set:
    """Physical TS tables mapped by more than one alias path (role-plays).

    ``tables`` is the flattened alias-path -> physical-name map. A physical table
    reached via multiple alias paths is a role-play; each such alias path becomes
    its own ThoughtSpot model node (identified by the alias path) so the instances
    don't collapse onto one shared physical name."""
    from collections import Counter
    counts = Counter(tables.values())
    return {name for name, n in counts.items() if n > 1}


def resolve_parts(tables: dict, path: str) -> tuple[str, str]:
    """Resolve a dot-path column ref to (node_identity, column_name).

    Bare columns resolve through the 'source' alias; `a.b.COL` resolves the
    alias path 'a.b'. The returned node identity is the **alias path** when the
    physical table is reused (role-play) so a reused table's columns stay
    distinct per role; otherwise it is the physical table name (unchanged for
    single-use tables and single-use renames). Raises UntranslatableError for an
    unmapped alias."""
    segs = split_dot_path(path.strip())
    if any("." in s for s in segs):
        raise UntranslatableError(
            f"dot inside a backtick-quoted identifier in {path!r}")
    column = segs[-1]
    alias_path = ".".join(segs[:-1]) or "source"
    physical = tables.get(alias_path)
    if physical is None:
        raise UntranslatableError(
            f"no ThoughtSpot table mapped for alias '{alias_path}' "
            f"(add it to --tables)")
    node = alias_path if physical in reused_physicals(tables) else physical
    return node, column


def formula_id(title: str) -> str:
    """The formulas[].id build-model stamps for a formula column named `title`.
    One owner (I13): build-model and the formula-ordered window both use it."""
    return f"formula_{title}"


def display_title(entry: dict) -> str:
    """The ThoughtSpot column name build-model gives a parsed/translated entry."""
    if entry.get("display_name"):
        return entry["display_name"]
    name = str(entry["name"])
    # BL-631: a name cased by its author — upper and lower case letters, no
    # underscore (`SKU Type`, `Is eBook`, `CustomerName`) — is used as written; a
    # snake_case, all-lower or all-upper name is title-cased (`order_month`,
    # `net sales`, `REVENUE`).
    if "_" not in name and name != name.lower() and name != name.upper():
        return name
    return name.replace("_", " ").title()


_SCALAR_RE = re.compile(r"^__MVSCALAR_(\d+)__$")
# Option (a), agreed 2026-09-28: inside a window, the whole-table LOD cannot be
# used (ThoughtSpot fails to compile group_aggregate nested in moving_sum —
# "Failed to transform QuerySpec", live-probed on nebula-ts-semview), so
# MAX(<date>) of the actuals is taken to be yesterday.
_SCALAR_IN_WINDOW = "add_days ( today ( ) , -1 )"
SCALAR_WINDOW_ASSUMPTION = (
    "scalar subquery {sql} is emitted as add_days ( today ( ) , -1 ): "
    "ThoughtSpot cannot nest group_aggregate inside moving_sum, so the latest "
    "{arg}{where} is assumed to be yesterday. Exact only while that data is "
    "loaded through yesterday; on a stale load the cap drifts one day per day.")
SCALAR_LOD_NOTE = (
    "scalar subquery {sql} -> group_aggregate ( … , {{ }} , {{ }} ): whole-table, "
    "blind to the query's grouping and search filters, like the subquery "
    "(BL-316 item 1).")

# BL-629: an MV expression may name another dimension. Databricks scope, live-probed
# 2026-11-27 (DBSQL 2026.35): only a dimension's `name` is an identifier (a
# `display_name` is a label: a backticked one fails UNRESOLVED_COLUMN); a dimension
# sees only the dimensions defined before it, and one of those shadows a same-named
# source column; a measure sees every dimension; the global `filter:` sees source
# columns only. translate_metric_view fills the map as dimensions translate, so a
# later or skipped dimension is never a target.
_DIM_REFS: ContextVar[dict[str, str]] = ContextVar("_DIM_REFS", default={})
#: The map's value for a dimension the converter skipped: Databricks still reads the name
#: as that dimension (it shadows a same-named source column), so it is refused, never
#: read as the column (BL-629).
_SKIPPED = "\0skipped"


def visible_dims() -> dict[str, str]:
    """The translated dimensions in the current map (skipped ones left out)."""
    return {k: v for k, v in _DIM_REFS.get().items() if v != _SKIPPED}


def dimension_ref(entry: dict) -> str:
    """The reference an expression naming a translated dimension gets: its column for a
    direct dimension, its formula id otherwise."""
    if entry["output_kind"] == "column":
        return f"[{entry['table']}::{entry['column']}]"
    return f"[{formula_id(display_title(entry))}]"


def _dimension_ref(path: str) -> str | None:
    """The reference for an unqualified name that is a visible dimension, else None
    (`source.X` is always a column). Matched case-insensitively, as Databricks does."""
    segs = split_dot_path(path.strip())
    if len(segs) != 1:
        return None
    ref = _DIM_REFS.get().get(segs[0].casefold())
    if ref == _SKIPPED:
        raise UntranslatableError(
            f"'{segs[0]}' names a dimension that was skipped; Databricks reads the "
            f"dimension there, not the same-named source column")
    return ref


def make_resolver(tables: dict, scalars: list[dict] | None = None,
                  in_window: bool = False,
                  window_date_ref: str | None = None) -> Callable[[str], str]:
    """Column resolver; also expands `__MVSCALAR_n__` placeholders that
    parse-mv lifted out of the measure (BL-316 item 1).

    window_date_ref: inside a windowed measure, the resolved date column the
    window is ordered by — the only column a scalar MAX may stand in for."""
    def resolve(path: str) -> str:
        m = _SCALAR_RE.match(path.strip())
        if m:
            return _scalar_text(scalars or [], int(m.group(1)), tables, in_window,
                                window_date_ref)
        dim_ref = _dimension_ref(path)
        if dim_ref is not None:
            return dim_ref
        table, column = resolve_parts(tables, path)
        return f"[{table}::{column}]"
    return resolve


def _scalar_text(scalars: list[dict], n: int, tables: dict,
                 in_window: bool, window_date_ref: str | None = None) -> str:
    if n >= len(scalars):
        raise UntranslatableError(f"scalar placeholder #{n} has no parsed subquery")
    sc = scalars[n]
    # A scalar subquery reads the physical table, so a name in it is that table's
    # column, never an MV dimension (BL-629 review).
    token = _DIM_REFS.set({})
    try:
        return _scalar_text_body(sc, tables, in_window, window_date_ref)
    finally:
        _DIM_REFS.reset(token)


def _scalar_text_body(sc: dict, tables: dict, in_window: bool,
                      window_date_ref: str | None) -> str:
    base = make_resolver(tables)
    if in_window:
        # The yesterday stand-in is only meaningful for the latest value of the
        # window's OWN date column — the one column proven to be a date. MAX of
        # anything else (an amount, another date) is refused, not guessed.
        try:
            arg_ref = base(sc["arg"])
        except UntranslatableError:
            arg_ref = None
        if sc["agg"] != "MAX" or window_date_ref is None or arg_ref != window_date_ref:
            raise UntranslatableError(
                f"scalar subquery {sc['sql']} inside a windowed measure: only "
                f"MAX(<the window's order date column>) has a row-level stand-in "
                f"(group_aggregate cannot nest inside moving_sum)")
        return _SCALAR_IN_WINDOW
    arg = "1" if sc["arg"].strip() == "*" else translate_sql_expr(sc["arg"], base)
    if sc["where"] is not None:
        arg = f"if ( {translate_sql_expr(sc['where'], base)} ) then {arg} else null"
    return f"group_aggregate ( {_LOD_AGG[sc['agg']]} ( {arg} ) , {{ }} , {{ }} )"


def scalar_annotations(measure: dict, in_window: bool) -> list[dict]:
    template = SCALAR_WINDOW_ASSUMPTION if in_window else SCALAR_LOD_NOTE
    kind = "cap_assumption" if in_window else "scalar_subquery"
    return [{"kind": kind, "detail": template.format(
                sql=sc["sql"], arg=sc["arg"],
                where=(f" where {sc['where']}" if sc.get("where") else ""))}
            for sc in measure.get("scalar_subqueries") or []]


_LOD_AGG = {"SUM": "sum", "COUNT": "count", "AVG": "average",
            "MIN": "min", "MAX": "max", "MEDIAN": "median"}

_LOD_ASYMMETRY_NOTE = (
    "group_aggregate(..., query_filters()) reproduces a Databricks MV's own "
    "global filter: behavior; a DBX consumer's ad hoc query-time WHERE is "
    "filter-blind for this LOD — reproduce that composite with "
    "group_aggregate(..., {}) plus a mirrored model-level filters: block "
    "(A1/A2/A3; docs/audit/2026-07-09-dbx-semantic-claim-matrix.md).")


def _entry(name: str, role: str, output_kind: str, column_type: str,
           meta: dict, *, table: str | None = None, column: str | None = None,
           ts_expr: str | None = None, aggregation: str | None = None,
           inlined_refs: list[str] | None = None,
           annotations: list[dict] | None = None) -> dict:
    return {"name": name, "role": role, "output_kind": output_kind,
            "column_type": column_type, "table": table, "column": column,
            "ts_expr": ts_expr, "aggregation": aggregation,
            "inlined_refs": list(inlined_refs or []),
            "display_name": meta.get("display_name"),
            "comment": meta.get("comment"),
            "synonyms": list(meta.get("synonyms") or []),
            "format": meta.get("format"),
            "annotations": _with_week_note(annotations, ts_expr)}


#: Annotation kind carrying ``formula_week.week_start_note`` (BL-334 item 2).
WEEK_START_KIND = "week_start_assumption"


def _with_week_note(annotations: list[dict] | None, ts_expr: str | None) -> list[dict]:
    """``annotations`` plus the shared Monday-week-start advisory when ``ts_expr``
    calls a week-dependent function — a review flag, never a skip."""
    out = list(annotations or [])
    note = week_start_note(ts_expr, "databricks")
    if note and not any(a.get("kind") == WEEK_START_KIND for a in out):
        out.append({"kind": WEEK_START_KIND, "detail": note})
    return out


_WHOLE_TABLE_LOD_NOTE = (
    "AGG(...) OVER () -> group_aggregate ( … , { } , { } ): one value over the "
    "whole (MV-filtered) source, blind to the query's grouping and search "
    "filters (live-verified 2026-11-26 on its own and grouped on). Do not "
    "compare a row-level value to it in another formula: ThoughtSpot's SQL for "
    "that flag is wrong (BL-638).")


def translate_dimension(dim: dict, tables: dict) -> dict:
    """Translate one parsed dimension. Raises UntranslatableError to skip."""
    kind = dim["kind"]
    if kind == "direct":
        alias = _dimension_ref(dim["expr"])
        if alias is not None:
            # BL-629: `status_code: status` after a dimension `status` reads that
            # dimension in Databricks (an earlier dimension shadows the column)
            return _entry(dim["name"], "dimension", "formula", "ATTRIBUTE", dim,
                          ts_expr=alias)
        table, column = resolve_parts(tables, dim["expr"])
        return _entry(dim["name"], "dimension", "column", "ATTRIBUTE", dim,
                      table=table, column=column)
    if kind == "computed":
        ts = translate_sql_expr(dim["expr"], make_resolver(tables))
        return _entry(dim["name"], "dimension", "formula", "ATTRIBUTE", dim,
                      ts_expr=ts)
    if kind == "lod_window":
        return _translate_lod(dim, tables)
    raise UntranslatableError(f"unknown dimension kind {kind!r}")


def _translate_lod(dim: dict, tables: dict) -> dict:
    agg = _LOD_AGG.get(dim["inner_agg"])
    if agg is None:
        raise UntranslatableError(
            f"LOD aggregate '{dim['inner_agg']}' not mapped "
            f"(SUM|COUNT|AVG|MIN|MAX|MEDIAN — ts-databricks-formula-translation.md)")
    if not dim["partition_by"]:
        _refuse_dimension_names_in_window(dim)
    # Source columns only: whether Databricks resolves an OVER (PARTITION BY …) name
    # to an earlier dimension is unprobed, so an LOD keeps the pre-BL-629 reading.
    token = _DIM_REFS.set({})
    try:
        resolver = make_resolver(tables)
        inner = translate_sql_expr(dim["inner_expr"], resolver)
        dims = " , ".join(resolver(p) for p in dim["partition_by"])
    finally:
        _DIM_REFS.reset(token)
    if not dim["partition_by"]:
        # BL-635: OVER () is whole-table and blind to the query's filters, as
        # in Databricks; { } still respects the model filter that build-model
        # mirrors from the MV filter: (A3), which the window also sees.
        return _entry(dim["name"], "dimension", "formula", "ATTRIBUTE", dim,
                      ts_expr=f"group_aggregate ( {agg} ( {inner} ) , {{ }} , {{ }} )",
                      annotations=[{"kind": "whole_table_lod",
                                    "detail": _WHOLE_TABLE_LOD_NOTE}])
    ts = (f"group_aggregate ( {agg} ( {inner} ) , {{ {dims} }} , "
          f"query_filters ( ) )")
    return _entry(dim["name"], "dimension", "formula", "ATTRIBUTE", dim,
                  ts_expr=ts,
                  annotations=[{"kind": "lod_filter_asymmetry",
                                "detail": _LOD_ASYMMETRY_NOTE}])


def _refuse_dimension_names_in_window(dim: dict) -> None:
    """Whether Databricks reads a bare name inside an OVER () argument as an earlier
    dimension or as the source column is unprobed (BL-629), and the two can differ
    (a truncated month vs the raw date), so a name that is both is refused."""
    shadowed = [n for n in names_in(dim["inner_expr"]) if n.casefold() in visible_dims()]
    if shadowed:
        raise UntranslatableError(
            f"'{shadowed[0]}' inside the OVER () argument names an earlier dimension; "
            f"whether Databricks reads it as that dimension or as the source column "
            f"there is unprobed (BL-629)")


def translate_filter(filter_sql: str, tables: dict) -> dict:
    """Translate the MV global filter: to the MV Filter boolean formula. The filter
    reads source columns only, never a dimension (BL-629, live-probed)."""
    token = _DIM_REFS.set({})
    try:
        ts = translate_sql_expr(filter_sql, make_resolver(tables))
    finally:
        _DIM_REFS.reset(token)
    # Same annotations[] channel as translated[] entries, so the skill's review
    # step surfaces a week-dependent filter too (BL-334 review).
    return {"name": "MV Filter", "column_type": "ATTRIBUTE", "ts_expr": ts,
            "annotations": _with_week_note([], ts)}


_COLUMN_AGG = {"SUM": "SUM", "AVG": "AVERAGE", "MIN": "MIN", "MAX": "MAX",
               "COUNT": "COUNT", "STDDEV": "STD_DEVIATION",
               "VARIANCE": "VARIANCE"}
_AGG_IF = {"SUM": "sum_if", "COUNT": "count_if", "AVG": "average_if",
           "MIN": "min_if", "MAX": "max_if", "STDDEV": "stddev_if",
           "VARIANCE": "variance_if"}
_FILTER_SPLIT_RE = re.compile(
    r"^(?P<agg>[A-Za-z_]\w*)\s*\(\s*(?P<distinct>DISTINCT\s+)?(?P<inner>.*)\)"
    r"\s*FILTER\s*\(\s*WHERE\s+(?P<cond>.*)\)\s*$",
    re.IGNORECASE | re.DOTALL)
_MEASURE_SUB_RE = re.compile(
    r"\b(MEASURE|ANY_VALUE)\s*\(\s*(`[^`]+`|[A-Za-z_]\w*)\s*\)", re.IGNORECASE)


def translate_measure(measure: dict, tables: dict) -> dict:
    """Translate one parsed non-window measure. Raises to skip.

    complex_cross_measure output is INTERMEDIATE: __MVREF_n__ placeholders
    remain until the orchestrator (translate_metric_view) inlines them in
    dependency order."""
    if measure.get("window") is not None:
        raise UntranslatableError(
            "translate_measure received a windowed measure — route via "
            "translate_window_measure")
    kind = measure["expr_kind"]
    resolver = make_resolver(tables, measure.get("scalar_subqueries"))
    entry = _translate_measure_kind(measure, kind, tables, resolver)
    entry["annotations"].extend(scalar_annotations(measure, in_window=False))
    return entry


def _translate_measure_kind(measure: dict, kind: str, tables: dict,
                            resolver) -> dict:
    if kind == "simple":
        return _translate_simple(measure, tables)
    if kind == "count_distinct" and _dimension_ref(measure["physical_ref"]) is not None:
        return _formula_measure(measure, translate_sql_expr(measure["expr"], resolver))
    if kind == "count_distinct":
        table, column = resolve_parts(tables, measure["physical_ref"])
        return _formula_measure(measure,
                                f"unique count ( [{table}::{column}] )")
    if kind == "count_star":
        return _formula_measure(measure, "count ( 1 )")
    if kind == "conditional":
        return _formula_measure(measure,
                                _translate_conditional(measure, resolver))
    if kind == "complex":
        return _formula_measure(measure,
                                translate_sql_expr(measure["expr"], resolver))
    if kind == "complex_cross_measure":
        sql, refs = _prepare_cross_measure(measure["expr"])
        return _formula_measure(measure, translate_sql_expr(sql, resolver),
                                inlined_refs=refs)
    raise UntranslatableError(f"unknown measure expr_kind {kind!r}")


def _formula_measure(measure: dict, ts_expr: str, *,
                     inlined_refs: list[str] | None = None,
                     annotations: list[dict] | None = None) -> dict:
    return _entry(measure["name"], "measure", "formula", "MEASURE", measure,
                  ts_expr=ts_expr, aggregation="SUM",
                  inlined_refs=inlined_refs, annotations=annotations)


def _translate_simple(measure: dict, tables: dict) -> dict:
    if _dimension_ref(measure["physical_ref"]) is not None:
        # BL-629: SUM(amount_usd) over a dimension aggregates the dimension, not a
        # same-named column; the resolver reads the name as the dimension
        return _formula_measure(
            measure, translate_sql_expr(measure["expr"], make_resolver(tables)))
    if measure["distinct"]:
        raise UntranslatableError(
            f"{measure['agg_function']}(DISTINCT …) has no ThoughtSpot "
            f"mapping (only COUNT(DISTINCT col) -> unique count)")
    aggregation = _COLUMN_AGG.get(measure["agg_function"])
    if aggregation is None:
        # Not a TML column aggregation — try the full formula path (which
        # fail-louds on an unmapped function, naming it).
        ts = translate_sql_expr(measure["expr"], make_resolver(tables))
        return _formula_measure(measure, ts)
    table, column = resolve_parts(tables, measure["physical_ref"])
    return _entry(measure["name"], "measure", "column", "MEASURE", measure,
                  table=table, column=column, aggregation=aggregation)


def _translate_conditional(measure: dict, resolver) -> str:
    e = strip_sql_comments(measure["expr"])
    masked = mask_string_literals(e)
    m = _FILTER_SPLIT_RE.match(masked)
    if not m or not (_balanced(masked[m.start("inner"):m.end("inner")])
                     and _balanced(masked[m.start("cond"):m.end("cond")])):
        # Not ONE whole-expression `AGG(x) FILTER (WHERE c)` — e.g.
        # `SUM(a) FILTER (…) / NULLIF(SUM(b), 0)`, where the greedy split used
        # to hand a half-expression to the tokenizer ("unexpected trailing
        # token ')'"). The tokenizer handles FILTER per call (BL-316 item 4).
        return translate_sql_expr(e, resolver)
    agg = e[m.start("agg"):m.end("agg")].upper()
    distinct = bool(m.group("distinct"))
    inner_sql = e[m.start("inner"):m.end("inner")]
    # COUNT(*) FILTER (…) -> count_if ( c , 1 ), as count ( 1 ) everywhere else
    inner = ("1" if inner_sql.strip() == "*"
             else translate_sql_expr(inner_sql, resolver))
    cond = translate_sql_expr(e[m.start("cond"):m.end("cond")], resolver)
    if agg == "COUNT" and distinct:
        return f"unique_count_if ( {cond} , {inner} )"
    if distinct:
        raise UntranslatableError(
            f"{agg}(DISTINCT …) FILTER (WHERE …) has no ThoughtSpot mapping")
    fn = _AGG_IF.get(agg)
    if fn is not None:
        return f"{fn} ( {cond} , {inner} )"
    # Every doc-mapped aggregate has a native *_if form, so the doc's
    # agg(if(cond, x, null)) fallback is unreachable today — fail loud
    # instead of shipping a dead branch; add the fallback when a mapped
    # aggregate without a *_if actually appears.
    raise UntranslatableError(
        f"aggregate '{agg}' under FILTER (WHERE …) has no native *_if "
        f"function mapping (ts-databricks-formula-translation.md)")


def _prepare_cross_measure(expr: str) -> tuple[str, list[str]]:
    """Replace MEASURE(x)/ANY_VALUE(y) with __MVREF_n__ placeholders.

    Scans the same surface parse-mv's extract_cross_refs scans
    (comment-stripped, string-literals masked) so the placeholder list
    always agrees with the parsed cross_refs/lod_refs."""
    e = strip_sql_comments(expr)
    masked = mask_string_literals(e)
    refs: list[str] = []
    out: list[str] = []
    last = 0
    for m in _MEASURE_SUB_RE.finditer(masked):
        refs.append(e[m.start(2):m.end(2)].strip("`"))
        out.append(e[last:m.start()])
        out.append(f"__MVREF_{len(refs) - 1}__")
        last = m.end()
    out.append(e[last:])
    return "".join(out), refs


def _balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


_PLACEHOLDER_RE = re.compile(r"__MVREF_(\d+)__")


def translate_metric_view(parsed: dict, tables: dict, *,
                          allow_row_lag: bool = False) -> dict:
    """Translate a parse-mv result. Content failures -> skipped[]; only a
    malformed tables map raises (ValueError -> command exit 1)."""
    tables = normalize_tables(tables)
    token = _DIM_REFS.set({})
    try:
        return _translate_metric_view(parsed, tables, allow_row_lag)
    finally:
        _DIM_REFS.reset(token)


def _refuse_skipped_earlier_dimension(dim: dict, parsed: dict,
                                      lods: dict[str, dict]) -> None:
    """An OVER () dimension, or a flag reading one, that names an earlier dimension the
    converter skipped would fall through to the same-named source column, which that
    dimension shadows in Databricks — silently, in these two paths (BL-638 review)."""
    whole = dim["kind"] == "lod_window" and not dim["partition_by"]
    if not whole and not (dim["kind"] == "computed" and references(dim["expr"], lods)):
        return
    earlier = []
    for d in parsed["dimensions"]:
        if d is dim:
            break
        earlier.append(str(d["name"]).casefold())
    skipped = {n for n in earlier if _DIM_REFS.get().get(n, _SKIPPED) == _SKIPPED}
    hit = [n for n in names_in(dim["inner_expr"] if whole else dim["expr"])
           if n.casefold() in skipped]
    if hit:
        raise UntranslatableError(
            f"'{hit[0]}' names an earlier dimension that was skipped; it would fall "
            f"through to the same-named source column, which that dimension shadows "
            f"in Databricks")


def _translate_dimension_in_mv(dim: dict, parsed: dict, tables: dict,
                               lods: dict[str, dict]) -> dict:
    """translate_dimension, except a flag comparing a row to an earlier whole-table
    OVER () dimension, which becomes a scalar subquery (BL-638)."""
    _refuse_skipped_earlier_dimension(dim, parsed, lods)
    if dim["kind"] == "computed":
        named = [n for n in references(dim["expr"], lods) if n in visible_dims()]
        if named:
            resolver = make_resolver(tables)
            ts = translate_latest_period_flag(
                dim, parsed, lods, lambda e: translate_sql_expr(e, resolver))
            return _entry(dim["name"], "dimension", "formula", "ATTRIBUTE", dim,
                          ts_expr=ts, annotations=[{"kind": "subquery_passthrough",
                                                    "detail": PASSTHROUGH_NOTE.format(
                                                        lod=lods[named[0]]["name"])}])
    entry = translate_dimension(dim, tables)
    # Fail closed: whatever the expression's form, a dimension whose translation
    # still reads a whole-table LOD is the comparison BL-638 found wrong.
    leaked = [lods[n]["name"] for n, ref in visible_dims().items()
              if n in lods and ref in (entry.get("ts_expr") or "")]
    if leaked:
        raise UntranslatableError(
            f"dimension '{dim['name']}' reads the whole-table OVER () dimension "
            f"'{leaked[0]}' in a form not emitted as a subquery; the group_aggregate "
            f"comparison gives wrong numbers in ThoughtSpot (BL-638)")
    return entry


_LOD_IN_MEASURE_NOTE = (
    "references the whole-table '{lod}' ({ref}). A row compared to it in a "
    "dimension gives wrong numbers in ThoughtSpot (BL-638); inside a measure this is "
    "unverified, so check its numbers against the Metric View.")


def _register_dimension(dim: dict, by_name: dict, skip_names: set, visible: dict,
                        lod_refs: set) -> None:
    """Add a dimension to the name map once translated (or as skipped), and note it
    when it is a partitioned LOD or is built on one."""
    key = str(dim["name"]).casefold()
    if dim["name"] in skip_names or dim["name"] not in by_name:
        visible.setdefault(key, _SKIPPED)
        return
    entry = by_name[dim["name"]]
    ref = dimension_ref(entry)
    visible.setdefault(key, ref)
    partitioned = dim["kind"] == "lod_window" and dim["partition_by"]
    if partitioned or any(r in (entry.get("ts_expr") or "") for r in lod_refs):
        lod_refs.add(ref)


_AGGREGATES = {"sum", "average", "count", "min", "max", "median", "stddev", "variance",
               "unique count", "sum_if", "count_if", "average_if", "min_if", "max_if",
               "stddev_if", "variance_if", "unique_count_if"}
_ROW_SAFE_AGGS = ("min", "max", "unique count", "condition", None)
_FN_BEFORE_RE = re.compile(r"(unique count|[a-z_]+)\s*$")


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


def _enclosing_function(expr: str, pos: int) -> str | None:
    """The nearest AGGREGATE whose argument list holds expr[pos], walking out through
    row-level calls and plain brackets. "condition" when the position is a filter: the
    first argument of a `*_if`, or the condition of an `if ( … )`. None at top level
    (an ANY_VALUE inline, a row reference)."""
    masked = _mask_for_scan(expr)
    depth, commas = 0, 0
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
                return "condition"
            if fn and fn.startswith(("cumulative_", "moving_")):
                # a running or moving MIN/MAX agrees at either grain; SUM/AVERAGE adds
                return "max" if fn.endswith(("_min", "_max")) else fn
            if fn in _AGGREGATES:
                return fn
            commas = 0
    return None


_LOD_AGG_REASON = (
    "aggregates the partitioned LOD dimension {ref} with {fn}: in Databricks the window "
    "value repeats on every source row and the measure adds those rows; in ThoughtSpot "
    "group_aggregate gives one row per group, so the outer {fn} counts each group once "
    "and the numbers differ. MIN, MAX and COUNT(DISTINCT) agree; build this one by hand")


def _refuse_aggregates_over_lods(translated: list, skipped: list, skip_names: set,
                                 lod_refs: set) -> None:
    """Skip a measure that sums, averages or counts a partitioned LOD dimension, or one
    built on it (BL-629 review): the row-vs-group grain differs."""
    for entry in list(translated):
        if entry.get("role") != "measure":
            continue
        expr = entry.get("ts_expr") or ""
        for ref in lod_refs:
            fns = {_enclosing_function(expr, p) for p in _find_all(expr, ref)}
            bad = sorted(f for f in fns if f not in _ROW_SAFE_AGGS)
            if bad:
                translated.remove(entry)
                skipped.append({"name": entry["name"], "role": "measure", "reason":
                                _LOD_AGG_REASON.format(ref=ref, fn=bad[0])})
                skip_names.add(entry["name"])
                break


def _find_all(text: str, sub: str) -> list[int]:
    out, i = [], text.find(sub)
    while i != -1:
        out.append(i)
        i = text.find(sub, i + 1)
    return out


def _flag_measures_on_whole_table_lods(translated: list[dict], lods: dict[str, dict],
                                       visible: dict[str, str],
                                       by_name: dict[str, dict]) -> None:
    refs = {visible[n]: lods[n]["name"] for n in lods if n in visible}
    # ANY_VALUE(latest) inlines the LOD's own text rather than its reference
    refs.update({by_name[lods[n]["name"]]["ts_expr"]: lods[n]["name"]
                 for n in lods if n in visible and lods[n]["name"] in by_name})
    for entry in translated:
        if entry.get("role") != "measure":
            continue
        for ref, name in refs.items():
            if ref in (entry.get("ts_expr") or ""):
                entry["annotations"].append({"kind": "pending_verification",
                                             "detail": _LOD_IN_MEASURE_NOTE.format(
                                                 lod=name, ref=ref)})


def _translate_metric_view(parsed: dict, tables: dict, allow_row_lag: bool) -> dict:
    translated: list[dict] = []
    skipped: list[dict] = []
    by_name: dict[str, dict] = {}       # name -> translated entry
    skip_names: set[str] = set()
    dag: dict[str, list[str]] = {}
    window_measures: list[str] = []

    visible = _DIM_REFS.get()  # the dict set for this run, filled in place
    lods = whole_table_lods(parsed)
    lod_refs: set[str] = set()  # partitioned-LOD dimensions and those built on them
    for u in parsed.get("unsupported") or []:
        # parse-mv dropped these; Databricks still reads the name as the dimension.
        # Their position is lost, so they are refused everywhere (over-refusing only
        # an earlier dimension naming a later one, which is loud).
        if u.get("kind") == "dimension":
            visible.setdefault(str(u["name"]).casefold(), _SKIPPED)
    for dim in parsed["dimensions"]:
        _translate_item(lambda: _translate_dimension_in_mv(dim, parsed, tables, lods),
                        dim["name"], "dimension",
                        translated, skipped, by_name, skip_names)
        _register_dimension(dim, by_name, skip_names, visible, lod_refs)

    deferred: list[dict] = []
    for m in parsed["measures"]:
        if parsed.get("filter") is not None and m.get("scalar_subqueries"):
            # group_aggregate ( … , { } , { } ) is model-filter-AWARE (A3) and
            # build-model mirrors the MV filter: into the model, while the
            # Databricks subquery reads the unfiltered source — the numbers
            # would differ with nothing flagging it (review 2026-09-28).
            skipped.append({"name": m["name"], "role": "measure", "reason": (
                "scalar subquery on an MV with a global filter: — the Databricks "
                "subquery reads the unfiltered source, but group_aggregate ( … , { } , "
                "{ } ) would apply the mirrored model filter. Move the filter into "
                "the subquery's WHERE (or accept the difference) and build manually")})
            skip_names.add(m["name"])
            continue
        refs = list(m["cross_refs"]) + list(m["lod_refs"])
        if refs:
            dag[m["name"]] = refs
            deferred.append(m)
            continue
        fn = ((lambda m=m: translate_window_measure(m, parsed["dimensions"], tables,
                                                    allow_row_lag))
              if m.get("window") else (lambda m=m: translate_measure(m, tables)))
        if m.get("window"):
            window_measures.append(m["name"])
        _translate_item(fn, m["name"], "measure",
                        translated, skipped, by_name, skip_names)

    _translate_cross_measures(deferred, parsed, tables, translated, skipped,
                              by_name, skip_names, window_measures, allow_row_lag)

    _flag_measures_on_whole_table_lods(translated, lods, visible_dims(), by_name)
    _refuse_aggregates_over_lods(translated, skipped, skip_names, lod_refs)
    filter_out = None
    total = len(parsed["dimensions"]) + len(parsed["measures"])
    if parsed["filter"] is not None:
        total += 1
        try:
            filter_out = translate_filter(parsed["filter"], tables)
        except UntranslatableError as exc:
            skipped.append({"name": "MV Filter", "role": "filter",
                            "reason": str(exc)})
    n_skipped = len(skipped)
    return {"translated": translated, "skipped": skipped,
            "filter": filter_out, "dependency_dag": dag,
            "window_measures": window_measures,
            "stats": {"total": total, "translated": total - n_skipped,
                      "skipped": n_skipped}}


def normalize_tables(tables: dict) -> dict:
    """Flatten tables.json v2 values to plain name strings.

    Values may be a ThoughtSpot table name (str) or an object with at least
    a "name" key (build-model's richer form). Raises ValueError naming the
    offending alias so the CLI can fail loud. This is the single validation
    path for the --tables map: translate_metric_view calls it first, and
    build-model (Task 3+) imports it directly to flatten tables.json before
    constructing resolvers.
    """
    if not isinstance(tables, dict):
        raise ValueError("tables map must be a JSON object of alias -> table name")
    flat: dict[str, str] = {}
    for alias, value in tables.items():
        if isinstance(value, str) and value.strip():
            flat[alias] = value
        elif isinstance(value, dict):
            name = value.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(
                    f"tables map entry '{alias}' is an object without a non-empty "
                    f"'name' string")
            flat[alias] = name
        else:
            raise ValueError(
                f"tables map entry '{alias}' must be a table-name string or an "
                f"object with a 'name' key, got {type(value).__name__}")
    if not flat.get("source"):
        raise ValueError("tables map must contain a non-empty 'source' entry")
    return flat


def _translate_item(fn, name, role, translated, skipped, by_name,
                    skip_names) -> None:
    try:
        entry = fn()
    except UntranslatableError as exc:
        skipped.append({"name": name, "role": role, "reason": str(exc)})
        skip_names.add(name)
        return
    translated.append(entry)
    by_name[name] = entry


def _kahn_order(deferred: list[dict], names: set[str]) -> list[str]:
    """Kahn topological order over the deferred measures (ref -> referrer)."""
    # Dedupe refs: the loop below decrements once per completed node
    # (membership check), so duplicate refs (MEASURE(b) + MEASURE(b)) must
    # count once here or the referrer never reaches indegree 0.
    indegree = {m["name"]: sum(1 for r in set(m["cross_refs"] + m["lod_refs"])
                               if r in names)
                for m in deferred}
    queue = [n for n, d in indegree.items() if d == 0]
    order: list[str] = []
    while queue:
        n = queue.pop(0)
        order.append(n)
        for other in deferred:
            if n in (other["cross_refs"] + other["lod_refs"]):
                indegree[other["name"]] -= 1
                if indegree[other["name"]] == 0:
                    queue.append(other["name"])
    return order


def _translate_cross_measures(deferred, parsed, tables, translated, skipped,
                              by_name, skip_names, window_measures,
                              allow_row_lag: bool = False) -> None:
    """Kahn topo-sort the MEASURE()/ANY_VALUE() referrers, inline in order."""
    names = {m["name"] for m in deferred}
    waiting = {m["name"]: m for m in deferred}
    order = _kahn_order(deferred, names)
    for m_name in order:
        m = waiting[m_name]
        if m.get("window"):
            window_measures.append(m_name)
        _translate_item(
            lambda m=m: _inline_and_translate(m, parsed, tables, by_name,
                                              skip_names, allow_row_lag),
            m_name, "measure", translated, skipped, by_name, skip_names)
    for m_name in names - set(order):  # cycle members
        if waiting[m_name].get("window"):
            window_measures.append(m_name)
        skipped.append({"name": m_name, "role": "measure",
                        "reason": "circular MEASURE() reference "
                                  f"(cycle involves: {sorted(names - set(order))})"})
        skip_names.add(m_name)


def _inline_and_translate(m, parsed, tables, by_name, skip_names,
                          allow_row_lag: bool = False) -> dict:
    if m.get("window"):
        return translate_window_measure(m, parsed["dimensions"], tables, allow_row_lag)
    entry = translate_measure(m, tables)
    refs = entry["inlined_refs"]

    def substitute(match: re.Match) -> str:
        ref = refs[int(match.group(1))]
        if ref in skip_names or ref not in by_name:
            raise UntranslatableError(
                f"references '{ref}', which was skipped or does not exist")
        return f"( {_inline_text(by_name[ref])} )"

    entry["ts_expr"] = sqlf_aggregate_window_values(
        _PLACEHOLDER_RE.sub(substitute, entry["ts_expr"]))
    # The week note must see the INLINED text: MEASURE(mon_rev) / 2 carries the
    # referenced measure's start_of_week only after substitution (BL-334 review).
    entry["annotations"] = _with_week_note(entry["annotations"], entry["ts_expr"])
    return entry


def _inline_text(ref_entry: dict) -> str:
    if ref_entry["output_kind"] == "formula":
        return ref_entry["ts_expr"]
    if ref_entry["aggregation"] is None:  # attribute column (direct dimension)
        # ANY_VALUE(y) of a direct dimension -> the bare column reference
        # (mapping doc: ANY_VALUE(name) -> [name]).
        return f"[{ref_entry['table']}::{ref_entry['column']}]"
    # column-kind simple measure: synthesize its aggregate expression
    lower = {"AVERAGE": "average", "STD_DEVIATION": "stddev"}.get(
        ref_entry["aggregation"], ref_entry["aggregation"].lower())
    if ref_entry["aggregation"] == "COUNT":
        return f"count ( [{ref_entry['table']}::{ref_entry['column']}] )"
    return f"{lower} ( [{ref_entry['table']}::{ref_entry['column']}] )"
