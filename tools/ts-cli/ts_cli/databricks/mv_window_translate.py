"""Windowed-measure translation for `ts databricks translate-formulas`.

Split out of mv_translate.py to keep both files under the file-size warn
line (BL-063 PR3) — pure function move, no behavior change. Pure functions:
parsed window measure + dimensions + alias->table map in, translated entry
dict out. No I/O, no network calls. stdlib only
(a retired Genie-runtime constraint, no longer required — see the package docstring).

Decision-tree rules: agents/shared/mappings/ts-databricks/
ts-from-databricks-rules.md (window decision tree section). BL-098 items 1-2
(sparse-data risk annotation) are implemented here — see _SPARSE_RISK.

Circular-import seam: translate_window_measure is called by
mv_translate.translate_metric_view and re-exported from mv_translate for
that module's public API (tests import it from mv_translate), but its own
helpers (_find_order_dim and the per-range *_wrap builders) need
mv_translate's make_resolver/_formula_measure/display_title back.
To keep both modules independently importable regardless of which loads
first, every cross-reference to mv_translate is a late import inside the
function that needs it — this module has no top-level dependency on
mv_translate.
"""
from __future__ import annotations

import re

from ts_cli.databricks.mv_sql import UntranslatableError, translate_sql_expr

_DATE_TRUNC_DIM_RE = re.compile(
    r"^DATE_TRUNC\s*\(\s*'(\w+)'\s*,\s*(.+?)\s*\)\s*$", re.IGNORECASE | re.DOTALL)
_PLAIN_COLUMN_RE = re.compile(
    r"^(?:`[^`]+`|[A-Za-z_][\w$]*)(?:\.(?:`[^`]+`|[A-Za-z_][\w$]*))*$")
# BL-634: a date built from an integer key, TO_DATE(CAST(key AS STRING), 'yyyyMMdd').
# A digits-only, most-significant-first format sorts the integer exactly as the
# date, so the window is ordered by the key column itself.
_INT_KEY_DATE_RE = re.compile(
    r"^(?i:TO_DATE)\s*\(\s*(?i:CAST)\s*\(\s*(.+?)\s+(?i:AS)\s+(?i:STRING)\s*\)"
    r"\s*,\s*'(yyyyMMdd|yyyyMM)'\s*\)\s*$", re.DOTALL)  # format case-sensitive: mm = minutes
_MOVING_FN = {"SUM": "moving_sum", "AVG": "moving_average",
              "MIN": "moving_min", "MAX": "moving_max"}
_CUMULATIVE_FN = {"SUM": "cumulative_sum", "AVG": "cumulative_average",
                  "MIN": "cumulative_min", "MAX": "cumulative_max"}
_UNIT_MONTHS = {"month": 1, "quarter": 3, "year": 12}
_GRAIN_MONTHS = {"month": 1, "quarter": 3, "year": 12}
_TRUNC_GRAINS = {"day", "week", "month", "quarter", "year"}

_SPARSE_RISK = (
    "range '{raw_range}' is a date-interval frame on Databricks but "
    "row-positional {fn} on ThoughtSpot — numbers match only if order "
    "column '{order}' is dense at the {unit} grain (one row per {unit}, no "
    "gaps). Verify density before trusting the translation (BL-098; "
    "docs/audit/2026-07-09-dbx-semantic-claim-matrix.md E1).")
_ONE_ROW_PER_PERIOD = (
    "the moving_sum LAG idiom is exact only when the query returns exactly "
    "one row per period in order column '{order}' — gaps or multiple rows "
    "per period need a period-grain pre-aggregation first "
    "(ts-databricks-formula-translation.md, Period Filter). The query's "
    "filters must also keep the rows the lag reads: a date filter that "
    "excludes the prior period returns NULL where Databricks still returns a "
    "value (live-verified 2026-09-28).")
# BL-322 (2026-09-28): a period comparison has no SAFE ThoughtSpot formula.
# The MV window counts calendar PERIODS of its order dimension; moving_sum
# counts ROWS of the query result, and a formula cannot see the query's grain.
# Number-matched against Databricks on a 136-measure budget/forecast MV
# (ts-model-parity metric matrix): exact ONLY at the order grain with no gaps;
# py_daily by month -> NULL, py_monthly by date -> the value N DAYS back (a
# plausible wrong number), a gap -> a silently shifted period.
ROW_LAG_UNSAFE = (
    "range: current + offset '{offset}' (a period comparison) has no safe "
    "ThoughtSpot formula: moving_sum counts query ROWS, the Metric View counts "
    "calendar PERIODS of '{order}'. They agree only when the query is grouped by "
    "exactly '{order}', every period is present in every group, and no filter "
    "excludes the prior period - otherwise ThoughtSpot returns NULL or a "
    "plausible wrong number with no warning (live-measured 2026-09-28, BL-322). "
    "Build it as a date-shifted join (the fact role-played on date + offset), or "
    "re-run translate-formulas with --allow-row-lag to accept the approximation.")
_ROW_LAG_APPROX = (
    "ROW-LAG APPROXIMATION (--allow-row-lag): correct only when grouped by exactly "
    "'{order}' with every period present in every group and the prior period not "
    "filtered out. At any other grain it returns NULL or a wrong value silently "
    "(BL-322). Restrict its use in the column description / Spotter instructions.")
_ORDER_BY_FORMULA = (
    "ordered by the '{title}' formula, not the raw date column: '{order}' is "
    "not a bucket of the date, and a date-ordered moving_sum forces the query "
    "to daily grain and returns NULL (live-verified 2026-09-28).")
# (order grain, offset unit) pairs whose LAG was number-matched against
# Databricks: month/month at N=1 (matrix C6) and N=12, day/day at N=364,
# week/day at 364 days = 52 rows (2026-09-28, nebula-ts-semview).
_LAG_VERIFIED = {("month", "month", 1), ("month", "month", 12),
                 ("day", "day", 364), ("week", "day", 364)}
# DATE_SUB is deliberately absent: mv_sql does not translate it, so an order
# dimension using it would be skipped while the LAG still named its formula.
_ORDER_FN_OK = frozenset({"DATE_ADD", "DATE_TRUNC"})
_C8_PENDING = (
    "period-offset translation live-verified only for N=1 at month grain "
    "(matrix C6); this {grain}-grain / {unit}-offset combination is the "
    "documented extrapolation of the same idiom, not separately live-tested "
    "(Deferred C8 — docs/audit/2026-07-08-dbx-window-claim-matrix.md).")
_NOT_LIVE_TESTED = (
    "{fn} carries the same 4-arg signature and frame rule as the "
    "live-verified moving_sum/cumulative_sum but was not separately "
    "live-tested (ts-databricks-formula-translation.md).")


def translate_window_measure(measure: dict, dimensions: list[dict],
                             tables: dict, allow_row_lag: bool = False) -> dict:
    """Translate a windowed measure per the rules-doc decision tree.

    The window is applied to EVERY aggregate in the expression (BL-316 item
    7): the range decides a wrap(AGG, inner) function, and the tokenizer hands
    it each aggregate call. A single-aggregate measure gets the same text it
    always did; a ratio `SUM(a) / NULLIF(SUM(b), 0)` gets
    safe_divide ( moving_sum ( a ) , moving_sum ( b ) ).
    """
    from ts_cli.databricks.mv_translate import (
        _formula_measure, make_resolver, scalar_annotations)
    if measure["cross_refs"] or measure["lod_refs"]:
        raise UntranslatableError(
            "a windowed measure combining MEASURE()/ANY_VALUE() cross-refs "
            "has no documented translation")
    window = measure["window"]
    from ts_cli.databricks.mv_translate import _DIM_REFS, _SKIPPED
    if _DIM_REFS.get().get(str(window["order"]).casefold()) == _SKIPPED:
        raise UntranslatableError(
            f"window order dimension '{window['order']}' was skipped; the window cannot "
            f"be ordered by it (it would read the same-named source column)")
    rng = window["range"]
    if rng["type"] == "all":
        raise UntranslatableError(
            "range: all requires a partition-dimension judgment call (which "
            "dims scope the window is a per-MV decision, not derivable from "
            "the YAML) — build group_aggregate ( sum ( [m] ) , { dims } , "
            "query_filters ( ) ) manually per ts-from-databricks-rules.md "
            "All-Partition Window")
    order = _order_dim_by_source_columns(window["order"], dimensions, tables)
    if order.get("formula_title") and rng["type"] != "current":
        raise UntranslatableError(
            f"range '{window['raw_range']}' over the derived order dimension "
            f"'{window['order']}' has no verified mapping (only range: current "
            f"is verified with a formula-ordered window)")
    annotations: list[dict] = _int_key_annotations(window, order)
    if rng["type"] in ("trailing", "leading"):
        wrap = _moving_wrap(window, order, annotations)
    elif rng["type"] == "cumulative":
        wrap = _cumulative_wrap(order, annotations)
    else:
        wrap = _current_wrap(window, order, annotations, allow_row_lag)
    wrapped: list[str] = []

    def hook(agg: str, inner: str) -> str:
        # An aggregate nested inside another (SUM(SUM(a))) would be windowed
        # twice — cumulative_sum ( cumulative_sum ( … ) ) — refuse it.
        if any(w in inner for w in wrapped):
            raise UntranslatableError(
                "nested aggregate inside a windowed measure: the window would "
                "apply twice")
        out = wrap(agg, inner)
        wrapped.append(out)
        return out

    resolver = make_resolver(tables, measure.get("scalar_subqueries"),
                             in_window=True, window_date_ref=order.get("date_ref"))
    ts = translate_sql_expr(measure["expr"], resolver, agg_hook=hook)
    if not wrapped:
        raise UntranslatableError(
            "windowed measure expr contains no aggregate for the window to "
            "apply to (worked-example rule 9)")
    if order.get("formula_title") and order["sort_ref"] in ts:
        annotations.append({"kind": "order_by_formula", "detail":
                            _ORDER_BY_FORMULA.format(title=order["formula_title"],
                                                     order=window["order"])})
    annotations.extend(scalar_annotations(measure, in_window=True))
    # A semi-additive measure over several aggregates (`SUM(a) - SUM(b)`, range:
    # current) gives arithmetic over first_value / last_value calls, which
    # ThoughtSpot rejects at import; aggregate them as cross-measure inlining does
    # (BL-637, review of the first fix).
    from ts_cli.sql_forms import sqlf_aggregate_window_values
    if ts.count("first_value (") + ts.count("last_value (") >= 2:
        ts = sqlf_aggregate_window_values(ts)  # only the probed multi-call shape
    return _formula_measure(measure, ts, annotations=_dedupe(annotations))


def _int_key_annotations(window: dict, order: dict) -> list[dict]:
    """BL-634: an integer-key order maps range: current without an offset only."""
    if not order.get("int_key"):
        return []
    if window["range"]["type"] != "current" or window["offset"] is not None:
        raise UntranslatableError(
            f"window order dimension '{window['order']}' is a date built from an "
            f"integer key: it orders the window exactly, but only range: current "
            f"without an offset is mapped (a date interval cannot be counted on "
            f"the key)")
    return [{"kind": "order_by_int_key", "detail": (
        f"window ordered by the integer key behind '{window['order']}' "
        f"(a date-formatted integer key sorts as the date does, for keys that are "
        f"valid dates)")}]


def _trunc_order(m, resolver) -> dict | None:
    """DATE_TRUNC('<day|month|quarter|year>', <column>): ordered by the column."""
    if not (m and _PLAIN_COLUMN_RE.match(m.group(2).strip())):
        return None
    unit = m.group(1).lower()
    if unit != "day" and unit not in _GRAIN_MONTHS:
        return None
    ref = resolver(m.group(2).strip())
    return {"grain": unit, "sort_ref": ref, "date_ref": ref}


def _int_key_order(expr: str, resolver) -> dict | None:
    """BL-634: TO_DATE(CAST(<column> AS STRING), 'yyyyMMdd'|'yyyyMM') orders by the
    column. Ordering only: the key is not a date, so no date_ref (a date interval or
    a scalar MAX stand-in cannot use it)."""
    k = _INT_KEY_DATE_RE.match(expr)
    if not (k and _PLAIN_COLUMN_RE.match(k.group(1).strip())):
        return None
    return {"grain": "day", "sort_ref": resolver(k.group(1).strip()),
            "date_ref": None, "int_key": True}


def _dedupe(annotations: list[dict]) -> list[dict]:
    seen, out = set(), []
    for a in annotations:
        key = (a["kind"], a["detail"])
        if key not in seen:
            seen.add(key)
            out.append(a)
    return out


def _order_dim_by_source_columns(order_name: str, dimensions: list[dict],
                                 tables: dict) -> dict:
    """_find_order_dim with dimension references switched off: the order dimension's
    own expression is resolved as before BL-629, against source columns, which is the
    live-verified window shape (review of the first BL-629 fix: resolving it
    through the dimension map re-routed a self-named order dimension to its own
    formula and bypassed the formula-ordered guard)."""
    from ts_cli.databricks.mv_translate import _DIM_REFS
    token = _DIM_REFS.set({})
    try:
        return _find_order_dim(order_name, dimensions, tables)
    finally:
        _DIM_REFS.reset(token)


def _find_order_dim(order_name: str, dimensions: list[dict],
                    tables: dict) -> dict:
    """Classify the order: dimension -> {'grain': day|week|month|quarter|year,
    'sort_ref': '[T::col]' or '[<Formula Title>]', 'formula_title'?}.

    'day' == raw date. A week grain, or any truncation wrapped in date shifts
    (the Friday-start `DATE_ADD(DATE_TRUNC('WEEK', DATE_ADD(dt, 3)), -3)`), is
    ordered by the dimension's own formula (BL-316 item 6), referenced by the
    same formula_id() build-model stamps — a renamed/colliding formula then
    fails `ts tml lint`'s dangling-ref check instead of importing wrong.
    'date_ref' is the resolved underlying date column."""
    from ts_cli.databricks.mv_translate import display_title, formula_id, make_resolver
    dim = next((d for d in dimensions if d["name"] == order_name), None)
    if dim is None:
        raise UntranslatableError(
            f"window order dimension '{order_name}' not found in the MV's "
            f"dimensions")
    resolver = make_resolver(tables)
    if dim["kind"] == "direct":
        ref = resolver(dim["expr"])
        return {"grain": "day", "sort_ref": ref, "date_ref": ref}
    if dim["kind"] == "computed":
        stripped = dim["expr"].strip()
        m = _DATE_TRUNC_DIM_RE.match(stripped)
        direct = _trunc_order(m, resolver) or _int_key_order(stripped, resolver)
        if direct:
            return direct
        shifted = _shifted_trunc_unit(stripped)
        if shifted is not None:
            unit, column = shifted
            title = display_title(dim)
            try:  # the LAG references this dimension's formula: it must exist
                translate_sql_expr(stripped, resolver)
            except UntranslatableError as exc:
                raise UntranslatableError(
                    f"window order dimension '{order_name}' does not translate "
                    f"({exc}), so the window cannot be ordered by it") from exc
            return {"grain": unit, "sort_ref": f"[{formula_id(title)}]",
                    "formula_title": title, "date_ref": resolver(column)}
        if m and not _PLAIN_COLUMN_RE.match(m.group(2).strip()):
            raise UntranslatableError(
                f"order dimension '{order_name}' truncates a non-column "
                f"expression — cannot derive the physical sort column")
        if m:
            raise UntranslatableError(
                f"order dimension '{order_name}' truncates to "
                f"'{m.group(1).lower()}' — only day/week/month/quarter/year "
                f"grains are mapped")
    raise UntranslatableError(
        f"cannot determine the physical sort column for window order "
        f"dimension '{order_name}' (expr must be a direct column, "
        f"DATE_TRUNC('<unit>', col), or a date-shifted DATE_TRUNC of one column)")


def _shifted_trunc_unit(expr: str) -> tuple[str, str] | None:
    """(unit, column) of an expr that is one DATE_TRUNC('<unit>', …) of ONE
    column, wrapped only in DATE_ADD shifts by integer literals — else None."""
    from ts_cli.databricks.mv_sql import tokenize
    try:
        toks = tokenize(expr)
    except UntranslatableError:
        return None
    fns, cols, units = [], set(), []
    for i, tok in enumerate(toks):
        role = _shift_token_role(toks, i)
        if role is None:
            return None  # arithmetic or anything else: not a plain date shift
        if role == "fn":
            fns.append(tok[1].upper())
        elif role == "col":
            cols.add(tok[1])
        elif role == "unit":
            units.append(tok[1].strip("'").lower())
    if (fns.count("DATE_TRUNC") != 1 or not set(fns) <= _ORDER_FN_OK
            or len(cols) != 1 or len(units) != 1
            or units[0] not in _TRUNC_GRAINS):
        return None
    return units[0], next(iter(cols))


def _shift_token_role(toks: list, i: int) -> str | None:
    """fn | col | unit | punct for a token allowed in a date-shifted truncation."""
    kind, text = toks[i]
    prv = toks[i - 1][1] if i else None
    nxt = toks[i + 1] if i + 1 < len(toks) else (None, None)
    if kind == "ident":
        return "fn" if nxt == ("op", "(") else "col"
    if kind == "string":
        return "unit"
    if kind == "op" and text in ("(", ")", ","):
        return "punct"
    if kind == "op" and text == "-" and nxt[0] == "number" and prv in ("(", ","):
        return "punct"  # a negative integer argument: DATE_ADD(x, -3)
    if kind == "number" and prv in (",", "-"):
        return "punct"
    return None


def _moving_wrap(window, order, annotations):
    rng = window["range"]
    if rng["unit"] != "day":
        raise UntranslatableError(
            f"range '{window['raw_range']}': unit '{rng['unit']}' — only "
            f"day grain trailing/leading windows are live-verified "
            f"(BL-098 item 3 / C8); non-day units need a live probe first")
    if order["grain"] != "day":
        raise UntranslatableError(
            f"trailing/leading window over non-daily order dimension "
            f"'{window['order']}' has no verified mapping")
    n = rng["n"]
    if rng["type"] == "trailing":
        start, end = (n, -1) if rng["anchor"] == "exclusive" else (n - 1, 0)
    else:  # leading
        start, end = (-1, n) if rng["anchor"] == "exclusive" else (0, n - 1)

    def wrap(agg: str, inner: str) -> str:
        fn = _MOVING_FN.get(agg)
        if fn is None:
            raise UntranslatableError(
                f"aggregate '{agg}' has no moving_* ThoughtSpot function")
        annotations.append({"kind": "sparse_data_risk",
                            "detail": _SPARSE_RISK.format(
                                raw_range=window["raw_range"], fn=fn,
                                order=window["order"], unit=rng["unit"])})
        if agg in ("MIN", "MAX"):
            annotations.append({"kind": "pending_verification",
                                "detail": _NOT_LIVE_TESTED.format(fn=fn)})
        return f"{fn} ( {inner} , {start} , {end} , {order['sort_ref']} )"
    return wrap


def _cumulative_wrap(order, annotations):
    def wrap(agg: str, inner: str) -> str:
        fn = _CUMULATIVE_FN.get(agg)
        if fn is None:
            raise UntranslatableError(
                f"aggregate '{agg}' has no cumulative_* ThoughtSpot function")
        if agg != "SUM":
            annotations.append({"kind": "pending_verification",
                                "detail": _NOT_LIVE_TESTED.format(fn=fn)})
        return f"{fn} ( {inner} , {order['sort_ref']} )"
    return wrap


_CURRENT_AGGS = {"SUM", "AVG", "MIN", "MAX", "COUNT", "STDDEV", "VARIANCE"}
_LOWER = {"AVG": "average", "STDDEV": "stddev", "VARIANCE": "variance"}


def _current_wrap(window, order, annotations, allow_row_lag: bool = False):
    offset = window["offset"]
    if offset is not None:
        # BL-315: the day-grain branch below used to run first and return
        # last_value(...) with the offset silently dropped. BL-322: the LAG
        # that replaced it is itself only safe at one grain, so it is no
        # longer emitted by default - refused with the reason instead.
        if not allow_row_lag:
            raise UntranslatableError(ROW_LAG_UNSAFE.format(
                offset=window.get("raw_offset") or f"{offset['n']} {offset['unit']}",
                order=window["order"]))
        annotations.append({"kind": "row_lag_approximation",
                            "detail": _ROW_LAG_APPROX.format(order=window["order"])})
        return _lag_wrap(window, order, offset, annotations)

    def check(agg: str) -> str:
        if agg not in _CURRENT_AGGS:
            raise UntranslatableError(
                f"aggregate '{agg}' has no ThoughtSpot aggregate-function "
                f"mapping for a range: current window")
        return _LOWER.get(agg, agg.lower())

    if order["grain"] == "day":  # raw date -> true semi-additive (C7)
        fn = "last_value" if window["semiadditive"] == "last" else "first_value"

        def wrap(agg: str, inner: str) -> str:
            lower = check(agg)
            if agg != "SUM":
                annotations.append({"kind": "pending_verification",
                                    "detail": _NOT_LIVE_TESTED.format(fn=fn)})
            return (f"{fn} ( {lower} ( {inner} ) , query_groups ( ) , "
                    f"{{ {order['sort_ref']} }} )")
        return wrap

    def plain(agg: str, inner: str) -> str:  # period filter, no offset (C6)
        return f"{check(agg)} ( {inner} )"
    return plain


def _lag_periods(grain: str, offset: dict) -> int:
    """Rows back for a `range: current` + `offset:` window at this grain."""
    unit, n = offset["unit"], abs(offset["n"])
    if grain == "day":
        if unit in ("day", "week"):
            return n * (7 if unit == "week" else 1)
        raise UntranslatableError(
            f"offset '{offset['n']} {unit}' over a daily order dimension: a "
            f"calendar {unit} is not a fixed number of day rows")
    if grain == "week":
        if unit == "week":
            return n
        if unit == "day" and n % 7 == 0:
            return n // 7
        raise UntranslatableError(
            f"offset '{offset['n']} {unit}' does not divide evenly into the "
            f"'week' order grain")
    unit_months = _UNIT_MONTHS.get(unit)
    if unit_months is None:
        raise UntranslatableError(
            f"offset unit '{unit}' has no period-offset mapping "
            f"(month|quarter|year — day/week offsets are not periods)")
    grain_months = _GRAIN_MONTHS[grain]
    total = n * unit_months
    if total % grain_months:
        raise UntranslatableError(
            f"offset '{offset['n']} {unit}' does not divide evenly "
            f"into the '{grain}' order grain")
    return total // grain_months


def _lag_wrap(window, order, offset, annotations):
    p = _lag_periods(order["grain"], offset)
    annotations.append({"kind": "one_row_per_period",
                        "detail": _ONE_ROW_PER_PERIOD.format(order=window["order"])})
    if (order["grain"], offset["unit"], abs(offset["n"])) not in _LAG_VERIFIED:
        annotations.append({"kind": "pending_verification",
                            "detail": _C8_PENDING.format(
                                grain=order["grain"], unit=offset["unit"])})

    def wrap(agg: str, inner: str) -> str:
        if agg != "SUM":
            raise UntranslatableError(
                f"period-offset windows are documented for SUM measures only "
                f"(the moving_sum LAG idiom); aggregate '{agg}' needs a live probe")
        return f"moving_sum ( {inner} , {p} , -{p} , {order['sort_ref']} )"
    return wrap
