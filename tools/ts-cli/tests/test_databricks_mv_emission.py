"""BL-629, BL-630, BL-637: MV converter emission defects found converting three Metric
Views and validating the Models live (2026-11-26). Synthetic fixtures only."""
import pytest

from ts_cli.databricks.mv_build_model import build_model_tml_dbx
from ts_cli.databricks.mv_parse import parse_metric_view
from ts_cli.databricks.mv_translate import translate_metric_view
from ts_cli.sql_forms import sqlf_aggregate_window_values

TABLES = {"source": "FACT_ORDERS", "chan": "DIM_CHANNEL"}
JOINS = """
joins:
  - name: chan
    source: cat.sch.dim_channel
    "on": source.CHANNEL_KEY = chan.CHANNEL_KEY
"""


def _mv(body: str) -> dict:
    return parse_metric_view("version: 1.1\nsource: cat.sch.fact_orders\n" + JOINS + body)


def _exprs(parsed: dict) -> dict:
    out = translate_metric_view(parsed, TABLES)
    assert not out["skipped"], out["skipped"]
    return {e["name"]: e.get("ts_expr") for e in out["translated"]}


# --- BL-629 ---------------------------------------------------------------------------

DIMS = """
dimensions:
  - name: order_month
    expr: source.ORDER_DATE
    display_name: Order Month
  - name: order_day
    expr: "DATE_TRUNC('DAY', source.ORDER_DATE)"
    display_name: Order Day
  - name: Day Quarter
    expr: QUARTER(order_day)
  - name: Channel Description
    expr: chan.DESCRIPTION
  - name: Channel Group
    expr: "CASE WHEN `Channel Description` ILIKE '%web%' THEN 'Online' ELSE 'Other' END"
  - name: Is Web
    expr: "`channel group` = 'Online'"
measures:
  - name: Web Revenue
    expr: "SUM(CASE WHEN `Channel Group` = 'Online' THEN source.REVENUE ELSE 0 END)"
"""


def test_a_computed_dimension_is_referenced_by_its_formula_id():
    ex = _exprs(_mv(DIMS))
    assert ex["Day Quarter"] == "quarter_number ( [formula_Order Day] )"


def test_a_direct_dimension_is_referenced_by_its_column():
    assert "[DIM_CHANNEL::DESCRIPTION]" in _exprs(_mv(DIMS))["Channel Group"]


def test_dimension_names_match_case_insensitively():
    assert _exprs(_mv(DIMS))["Is Web"] == "[formula_Channel Group] = 'Online'"


def test_a_measure_can_reference_a_dimension():
    assert "[formula_Channel Group]" in _exprs(_mv(DIMS))["Web Revenue"]


def test_no_fake_fact_table_columns_are_emitted():
    for expr in _exprs(_mv(DIMS)).values():
        if expr:
            for bad in ("order_day]", "Channel Description]", "Channel Group]"):
                assert f"[FACT_ORDERS::{bad}" not in expr, expr


def test_a_qualified_name_is_always_a_column():
    ex = _exprs(_mv("""
dimensions:
  - name: Region
    expr: source.REGION
  - name: Region Upper
    expr: UPPER(source.Region)
"""))
    assert "[FACT_ORDERS::Region]" in ex["Region Upper"] and "formula_" not in ex["Region Upper"]


# Databricks scope, live-probed 2026-11-27 (DBSQL 2026.35): only `name` is an
# identifier; a dimension sees only the ones defined before it (and one of those
# shadows a same-named source column); a measure sees all; `filter:` sees columns.

SCOPE = """
dimensions:
  - name: early_ref
    expr: CONCAT('e:', region)
  - name: region
    expr: COALESCE(source.region, 'Unknown')
    display_name: Sales Region
  - name: late_ref
    expr: CONCAT('l:', region)
measures:
  - name: uk
    expr: COUNT(1) FILTER (WHERE region = 'UK')
  - name: by_label
    expr: COUNT(1) FILTER (WHERE sales_region = 'UK')
filter: region <> 'X'
"""


def test_a_dimension_sees_only_dimensions_defined_before_it():
    ex = _exprs(_mv(SCOPE))
    assert ex["early_ref"].endswith("[FACT_ORDERS::region] )"), ex["early_ref"]
    assert "[formula_Sales Region]" in ex["late_ref"]


def test_a_measure_sees_every_dimension():
    assert "[formula_Sales Region]" in _exprs(_mv(SCOPE))["uk"]


def test_a_display_name_is_a_label_not_an_identifier():
    assert "[FACT_ORDERS::sales_region]" in _exprs(_mv(SCOPE))["by_label"]


def test_the_global_filter_reads_source_columns():
    out = translate_metric_view(_mv(SCOPE), TABLES)
    assert out["filter"]["ts_expr"] == "[FACT_ORDERS::region] != 'X'"


def test_a_numeric_display_name_does_not_crash():
    ex = _exprs(_mv("""
dimensions:
  - name: yr
    expr: YEAR(source.ORDER_DATE)
    display_name: 2024
  - name: next_yr
    expr: yr + 1
"""))
    assert ex["next_yr"] == "[formula_2024] + 1"


# --- BL-630 ---------------------------------------------------------------------------

def test_a_column_and_a_formula_with_one_title_fail_loud():
    parsed = _mv("""
dimensions:
  - name: order_month
    expr: "DATE_TRUNC('MONTH', source.ORDER_DATE)"
    display_name: Month
  - name: Month
    expr: source.MONTH
measures:
  - name: Orders
    expr: COUNT(1)
""")
    translated = translate_metric_view(parsed, TABLES)
    with pytest.raises(ValueError, match=r"duplicate display title\(s\): \['Month'\]"):
        build_model_tml_dbx(model_name="m", parsed=parsed, translated_doc=translated,
                            tables=TABLES)


# --- BL-637 ---------------------------------------------------------------------------

FV = "first_value ( sum ( [T::a] ) , query_groups ( ) , { [T::d] } )"
LV = "last_value ( sum ( [T::b] ) , query_groups ( ) , { [T::d] } )"


@pytest.mark.parametrize("expr, want", [
    (FV, FV),
    (f"( {FV} )", f"( {FV} )"),
    (f"( ( {FV} ) + ( {LV} ) ) / 2", f"( ( sum ( {FV} ) ) + ( sum ( {LV} ) ) ) / 2"),
    (f"sum ( {FV} ) + 1", f"sum ( {FV} ) + 1"),
])
def test_window_values_in_arithmetic_are_aggregated(expr, want):
    assert sqlf_aggregate_window_values(expr) == want


def test_cross_measure_over_semi_additive_measures_is_aggregated():
    ex = _exprs(_mv("""
dimensions:
  - name: Order Date
    expr: source.ORDER_DATE
measures:
  - name: Opening
    expr: SUM(source.OPENING)
    window:
      - order: Order Date
        semiadditive: first
        range: current
  - name: Closing
    expr: SUM(source.CLOSING)
    window:
      - order: Order Date
        semiadditive: last
        range: current
  - name: Average Base
    expr: (MEASURE(`Opening`) + MEASURE(`Closing`)) / 2
"""))
    assert ex["Opening"].startswith("first_value (")
    assert ex["Average Base"].count("sum ( first_value") == 1
    assert ex["Average Base"].count("sum ( last_value") == 1


def test_a_windowed_measure_over_two_aggregates_is_aggregated():
    ex = _exprs(_mv("""
dimensions:
  - name: Order Date
    expr: source.ORDER_DATE
measures:
  - name: Net Balance
    expr: SUM(source.BAL) - SUM(source.OVERDRAFT)
    window:
      - order: Order Date
        semiadditive: last
        range: current
"""))
    assert ex["Net Balance"].count("sum ( last_value") == 2, ex["Net Balance"]


# --- review round 2: paths that keep the source-column reading -------------------------

LEAK = """
dimensions:
  - name: status
    expr: "CASE WHEN status = 'X' THEN 'Cancelled' ELSE 'Open' END"
  - name: region
    expr: "COALESCE(source.region, 'Unknown')"
  - name: region_total
    expr: SUM(source.net) OVER (PARTITION BY region)
measures:
  - name: share_cancelled
    expr: "SUM(source.amount) / (SELECT SUM(amount) FROM cat.sch.fact_orders WHERE status = 'X')"
"""


def test_a_scalar_subquery_reads_physical_columns_not_dimensions():
    ex = _exprs(_mv(LEAK))
    assert "[formula_Status]" not in ex["share_cancelled"], ex["share_cancelled"]
    assert "[FACT_ORDERS::status] = 'X'" in ex["share_cancelled"]


def test_an_lod_partition_reads_source_columns():
    ex = _exprs(_mv(LEAK))
    assert "{ [FACT_ORDERS::region] }" in ex["region_total"], ex["region_total"]


# --- BL-629 remainder: a dimension named by a direct dimension or a simple aggregate ---
_ALIAS_MV = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: status
    expr: CASE WHEN source.status = 'O' THEN 'Open' ELSE 'Closed' END
  - name: status_code
    expr: status
  - name: amount_usd
    expr: source.amount / 100
measures:
  - name: open_orders
    expr: COUNT(1) FILTER (WHERE status_code = 'Open')
  - name: revenue
    expr: SUM(amount_usd)
  - name: statuses
    expr: COUNT(DISTINCT status)
  - name: raw_amount
    expr: SUM(source.amount)
"""


def _alias_out():
    from ts_cli.databricks.mv_parse import parse_metric_view
    from ts_cli.databricks.mv_translate import translate_metric_view
    out = translate_metric_view(parse_metric_view(_ALIAS_MV), {"source": "ORDERS"})
    return {e["name"]: e for e in out["translated"]}


def test_direct_dimension_naming_a_dimension_is_an_alias_formula():
    e = _alias_out()["status_code"]
    assert e["output_kind"] == "formula" and e["ts_expr"] == "[formula_Status]"


def test_measure_filter_through_the_alias_reads_the_dimension():
    # was count_if ( [ORDERS::status] = 'Open' , 1 ): 0 in ThoughtSpot (status holds 'O')
    assert _alias_out()["open_orders"]["ts_expr"] == "count_if ( [formula_Status Code] = 'Open' , 1 )"


def test_simple_aggregate_over_a_computed_dimension():
    out = _alias_out()
    assert out["revenue"]["ts_expr"] == "sum ( [formula_Amount Usd] )"
    assert out["statuses"]["ts_expr"] == "unique count ( [formula_Status] )"


def test_qualified_source_column_is_unchanged():
    e = _alias_out()["raw_amount"]
    assert (e["output_kind"], e["table"], e["column"], e["aggregation"]) == \
        ("column", "ORDERS", "amount", "SUM")


# --- PR #775 review round 1 -------------------------------------------------------
_LOD_MV = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: region
    expr: source.region
  - name: region_total
    expr: SUM(source.amount) OVER (PARTITION BY region)
  - name: rt
    expr: region_total
  - name: rt2
    expr: region_total * 2
measures:
  - name: sum_rt
    expr: SUM(region_total)
  - name: avg_rt
    expr: AVG(region_total)
  - name: sum_alias
    expr: SUM(rt)
  - name: sum_computed
    expr: SUM(rt2)
  - name: sum_filtered_value
    expr: SUM(region_total) FILTER (WHERE source.amount > 0)
  - name: max_rt
    expr: MAX(region_total)
  - name: distinct_rt
    expr: COUNT(DISTINCT region_total)
  - name: filtered_by_lod
    expr: SUM(source.amount) FILTER (WHERE region_total > 100)
"""


def _run_mv(mv, tables=None):
    from ts_cli.databricks.mv_parse import parse_metric_view
    from ts_cli.databricks.mv_translate import translate_metric_view
    out = translate_metric_view(parse_metric_view(mv), tables or {"source": "ORDERS"})
    return ({e["name"]: e for e in out["translated"]},
            {s["name"]: s["reason"] for s in out["skipped"]})


def test_aggregating_a_partitioned_lod_is_skipped():
    # Databricks repeats the window value per row; ThoughtSpot's group_aggregate has one row per group
    _, skipped = _run_mv(_LOD_MV)
    for name in ("sum_rt", "avg_rt", "sum_alias", "sum_computed", "sum_filtered_value"):
        assert "partitioned LOD" in skipped[name], name


def test_lod_aggregates_that_agree_still_translate():
    done, _ = _run_mv(_LOD_MV)
    assert done["max_rt"]["ts_expr"] == "max ( [formula_Region Total] )"
    assert done["distinct_rt"]["ts_expr"] == "unique count ( [formula_Region Total] )"
    assert done["filtered_by_lod"]["ts_expr"].startswith("sum_if ( [formula_Region Total] > 100")


_SKIPPED_MV = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: status
    expr: CASE WHEN BIT_COUNT(source.status_bits) > 2 THEN 'Open' ELSE 'Closed' END
  - name: status_code
    expr: status
measures:
  - name: open_orders
    expr: COUNT(1) FILTER (WHERE status_code = 'Open')
  - name: open_orders2
    expr: COUNT(1) FILTER (WHERE status = 'Open')
  - name: n_status
    expr: COUNT(DISTINCT status)
  - name: max_status
    expr: MAX(status)
  - name: raw
    expr: SUM(source.amount)
"""


def test_a_skipped_dimension_is_never_read_as_the_column():
    done, skipped = _run_mv(_SKIPPED_MV)
    assert set(skipped) == {"status", "status_code", "open_orders", "open_orders2",
                            "n_status", "max_status"}
    assert all("skipped" in skipped[n] for n in skipped if n != "status")
    assert done["raw"]["output_kind"] == "column"


# --- PR #775 review round 2 -------------------------------------------------------
_R2_MV = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: region
    expr: source.region
  - name: order_date
    expr: source.order_date
  - name: region_total
    expr: SUM(source.amount) OVER (PARTITION BY region)
  - name: rt
    expr: region_total
measures:
  - name: lit_max
    expr: SUM(region_total) FILTER (WHERE region = 'max(')
  - name: comma_cond
    expr: SUM(source.amount) FILTER (WHERE region = 'A,B' AND region_total > 100)
  - name: case_cond
    expr: SUM(CASE WHEN region_total > 100 THEN source.amount ELSE 0 END)
  - name: max_round
    expr: MAX(ROUND(region_total, 0))
  - name: q
    expr: SUM(source.amount)
  - name: ratio_alias
    expr: MEASURE(q) / ANY_VALUE(rt)
  - name: rt_cum
    expr: SUM(region_total)
    window:
      - order: order_date
        range: cumulative
        semiadditive: last
"""


def test_lod_check_reads_past_literals_and_row_functions():
    done, skipped = _run_mv(_R2_MV)
    assert "partitioned LOD" in skipped["lit_max"]       # 'max(' inside a literal
    assert "partitioned LOD" in skipped["rt_cum"]        # a running SUM adds the LOD
    for name in ("comma_cond", "case_cond", "max_round", "ratio_alias"):
        assert name in done, name


def test_a_dimension_parse_mv_dropped_is_refused():
    mv = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: status
    expr: CASE WHEN source.status IN (SELECT code FROM cat.sch.codes) THEN 'Open' ELSE 'Closed' END
  - name: status_code
    expr: status
measures:
  - name: open_orders
    expr: COUNT(1) FILTER (WHERE status_code = 'Open')
  - name: n_status
    expr: COUNT(DISTINCT status)
"""
    _, skipped = _run_mv(mv)
    assert {"status_code", "open_orders", "n_status"} <= set(skipped)


# --- BL-676: a literal counted or summed under a condition on a partitioned LOD ---------
# The LOD is the only column such an aggregate reads, so nothing ties it to the source
# rows: on the module's premise Databricks counts rows and ThoughtSpot counts groups.
_LIT_MV = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: region
    expr: source.region
  - name: region_total
    expr: SUM(source.amount) OVER (PARTITION BY region)
  - name: grand_max
    expr: MAX(source.amount) OVER ()
  - name: rt2
    expr: region_total * 2
  - name: region_u
    expr: UPPER(source.region)
  - name: amt2
    expr: source.amount * 2
  - name: channel
    expr: source.channel
  - name: order_date
    expr: source.order_date
  - name: chan_total
    expr: SUM(source.amount) OVER (PARTITION BY channel)
measures:
  - name: c1
    expr: COUNT(1) FILTER (WHERE region_total > 100)
  - name: cstar
    expr: COUNT(*) FILTER (WHERE region_total > 100)
  - name: sum_case
    expr: SUM(CASE WHEN region_total > 100 THEN 1 ELSE 0 END)
  - name: count_case
    expr: COUNT(CASE WHEN region_total > 100 THEN 1 END)
  - name: avg_case
    expr: AVG(CASE WHEN region_total > 100 THEN 1 ELSE 0 END)
  - name: sum5
    expr: SUM(5) FILTER (WHERE region_total > 100)
  - name: sum_iff
    expr: SUM(IF(region_total > 100, 1, 0))
  - name: c1_derived
    expr: COUNT(1) FILTER (WHERE rt2 > 100)
  - name: c1_whole_table
    expr: COUNT(1) FILTER (WHERE region_total > grand_max)
  - name: c1_partition_key
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND region = 'A')
  - name: c1_partition_key_dim
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND region_u = 'A')
  - name: sum_case_partition_key
    expr: SUM(CASE WHEN region_total > 100 THEN CASE WHEN region = 'A' THEN 1 ELSE 2 END ELSE 0 END)
  - name: c1_scalar_only
    expr: COUNT(1) FILTER (WHERE region_total > (SELECT MAX(amount) FROM cat.sch.orders))
  - name: c1_row_column
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND source.amount > 0)
  - name: c1_row_dim
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND amt2 > 0)
  - name: sum_value
    expr: SUM(source.amount) FILTER (WHERE region_total > 100)
  - name: sum_case_value
    expr: SUM(CASE WHEN region_total > 100 THEN source.amount ELSE 0 END)
  - name: max1
    expr: MAX(1) FILTER (WHERE region_total > 100)
  - name: max_case
    expr: MAX(CASE WHEN region_total > 100 THEN 1 ELSE 0 END)
  - name: distinct_case
    expr: COUNT(DISTINCT CASE WHEN region_total > 100 THEN 1 END)
  - name: max_lod_value
    expr: MAX(region_total) FILTER (WHERE source.amount > 0)
  - name: win_cum_case
    expr: SUM(CASE WHEN region_total > 100 THEN 1 ELSE 0 END)
    window:
      - order: order_date
        range: cumulative
        semiadditive: last
  - name: win_trail_filter
    expr: SUM(1) FILTER (WHERE region_total > 100)
    window:
      - order: order_date
        range: trailing 7 day
        semiadditive: last
  - name: win_trail_value
    expr: SUM(source.amount) FILTER (WHERE region_total > 100)
    window:
      - order: order_date
        range: trailing 7 day
        semiadditive: last
  - name: win_cum_nested_comma
    expr: SUM(CASE WHEN region_total > 100 THEN GREATEST(1, source.amount) ELSE 0 END)
    window:
      - order: order_date
        range: cumulative
        semiadditive: last
  - name: lit_bracket
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND region <> 'A[ORDERS::amount]')
  - name: other_lod_key
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND channel = 'Web')
  - name: both_lod_keys
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND chan_total > 5 AND channel = 'Web')
  - name: lod_twice
    expr: SUM(source.amount) FILTER (WHERE region_total > 100 AND region_total < 900)
"""

_LIT_REFUSED = ("c1", "cstar", "sum_case", "count_case", "avg_case", "sum5", "sum_iff",
                "c1_derived", "c1_whole_table", "c1_partition_key",
                "c1_partition_key_dim", "sum_case_partition_key", "c1_scalar_only",
                # review of 4a2af8c4: the window's sort column is not a row-level read
                "win_cum_case", "win_trail_filter",
                # a [ref] inside a string literal is not a reference
                "lit_bracket",
                # a condition on chan_total plus only its own key, channel
                "both_lod_keys")


def test_a_literal_aggregated_under_an_lod_condition_is_skipped():
    done, skipped = _run_mv(_LIT_MV)
    for name in _LIT_REFUSED:
        assert name not in done, (name, done.get(name, {}).get("ts_expr"))
        assert "partitioned LOD" in skipped[name], name
        assert "BL-676" in skipped[name], name


def test_an_lod_condition_with_a_row_level_input_still_translates():
    done, _ = _run_mv(_LIT_MV)
    assert done["c1_row_column"]["ts_expr"] == (
        "count_if ( [formula_Region Total] > 100 and [ORDERS::amount] > 0 , 1 )")
    assert done["c1_row_dim"]["ts_expr"] == (
        "count_if ( [formula_Region Total] > 100 and [formula_Amt2] > 0 , 1 )")
    assert done["sum_value"]["ts_expr"] == (
        "sum_if ( [formula_Region Total] > 100 , [ORDERS::amount] )")
    assert done["sum_case_value"]["ts_expr"].startswith(
        "sum ( if ( [formula_Region Total] > 100 ) then [ORDERS::amount]")


def test_grain_agnostic_aggregates_under_an_lod_condition_translate():
    # MIN, MAX and COUNT(DISTINCT) give the same answer over rows or over groups
    done, _ = _run_mv(_LIT_MV)
    assert done["max1"]["ts_expr"] == "max_if ( [formula_Region Total] > 100 , 1 )"
    assert done["max_case"]["ts_expr"].startswith("max ( if ( [formula_Region Total]")
    assert done["distinct_case"]["ts_expr"].startswith("unique count (")
    assert done["max_lod_value"]["ts_expr"] == (
        "max_if ( [ORDERS::amount] > 0 , [formula_Region Total] )")


# --- review of 4a2af8c4: windows, literals, per-LOD keys, joined tables, the premise flag ---

def _premise_notes(entry):
    return [a for a in entry["annotations"]
            if a["kind"] == "pending_verification" and "BL-699" in a["detail"]]


def test_a_windowed_value_with_a_source_column_translates_flagged():
    done, _ = _run_mv(_LIT_MV)
    assert done["win_trail_value"]["ts_expr"].startswith(
        "moving_sum ( if ( [formula_Region Total] > 100 ) then [ORDERS::amount]")
    assert _premise_notes(done["win_trail_value"])
    # a comma nested in the value argument does not end it before the source column
    assert "greatest ( 1 , [ORDERS::amount] )" in done["win_cum_nested_comma"]["ts_expr"]
    assert _premise_notes(done["win_cum_nested_comma"])


def test_another_lods_partition_key_is_a_row_level_read():
    # channel varies within a region: it is chan_total's key, not region_total's
    done, _ = _run_mv(_LIT_MV)
    assert done["other_lod_key"]["ts_expr"] == (
        "count_if ( [formula_Region Total] > 100 and [ORDERS::channel] = 'Web' , 1 )")
    assert _premise_notes(done["other_lod_key"])


def test_premise_passes_are_flagged_once_per_lod_and_agnostic_ones_are_not():
    done, _ = _run_mv(_LIT_MV)
    for name in ("c1_row_column", "c1_row_dim", "sum_value", "sum_case_value"):
        assert len(_premise_notes(done[name])) == 1, name
    assert len(_premise_notes(done["lod_twice"])) == 1
    for name in ("max1", "max_case", "distinct_case", "max_lod_value"):
        assert not _premise_notes(done[name]), name


def test_skip_reasons_do_not_invite_a_grain_agnostic_rewrite():
    _, skipped = _run_mv(_LIT_MV)
    for name in ("c1", "sum_case"):
        assert "build this one by hand" not in skipped[name]
        assert "a hand-built form must still count source rows" in skipped[name]
        assert "BL-699" in skipped[name]
    _, skipped = _run_mv(_LOD_MV)
    assert "must still add the value once per source row" in skipped["sum_rt"]


_JOIN_MV = """
version: 1.1
source: cat.sch.orders
joins:
  - name: chan
    source: cat.sch.dim_channel
    "on": source.channel_key = chan.channel_key
dimensions:
  - name: chan_desc
    expr: chan.description
  - name: chan_total
    expr: SUM(source.amount) OVER (PARTITION BY source.channel_key)
measures:
  - name: joined_only
    expr: COUNT(1) FILTER (WHERE chan_total > 100 AND chan.description = 'Web')
  - name: joined_dim
    expr: COUNT(1) FILTER (WHERE chan_total > 100 AND chan_desc = 'Web')
  - name: joined_value
    expr: SUM(chan.weight) FILTER (WHERE chan_total > 100)
  - name: joined_and_source
    expr: COUNT(1) FILTER (WHERE chan_total > 100 AND chan.description = 'Web' AND source.amount > 0)
"""


def test_a_joined_tables_column_is_not_a_row_level_read():
    done, skipped = _run_mv(_JOIN_MV, {"source": "ORDERS", "chan": "DIM_CHANNEL"})
    for name in ("joined_only", "joined_dim", "joined_value"):
        assert name not in done, (name, done.get(name, {}).get("ts_expr"))
        assert "BL-676" in skipped[name], name
    assert "[ORDERS::amount] > 0" in done["joined_and_source"]["ts_expr"]
    assert _premise_notes(done["joined_and_source"])


def test_a_self_joined_source_is_matched_by_its_alias_node():
    # a role-played source table is the node 'source', not its physical name
    mv = _JOIN_MV.replace("cat.sch.dim_channel", "cat.sch.orders")
    done, skipped = _run_mv(mv, {"source": "ORDERS", "chan": "ORDERS"})
    assert "joined_only" in skipped
    assert "[source::amount] > 0" in done["joined_and_source"]["ts_expr"]


def test_a_computed_partition_key_is_not_a_row_level_read():
    # parse-mv reads PARTITION BY <dimension> as the source column today (BL-629), so
    # the computed key is built directly here, as the conversion-consistency audit did
    from ts_cli.databricks.mv_lod_grain import refuse_aggregates_over_lods
    dims = {
        "[formula_Region Group]": "if ( [T::region] = 'a' ) then 'ab' else 'other'",
        "[formula_Rg Total]": ("group_aggregate ( sum ( [T::amount] ) , "
                               "{ [formula_Region Group] } , { } )"),
        "[formula_Rg Upper]": "upper ( [formula_Region Group] )",
        "[formula_Rg2]": "[formula_Rg Total] * 2",
    }
    exprs = {
        "key": "count_if ( [formula_Rg Total] > 100 and [formula_Region Group] = 'ab' , 1 )",
        "key_dim": "count_if ( [formula_Rg Total] > 100 and [formula_Rg Upper] = 'AB' , 1 )",
        "built_on": "count_if ( [formula_Rg2] > 100 and [formula_Region Group] = 'ab' , 1 )",
        "row": "count_if ( [formula_Rg Total] > 100 and [T::amount] > 0 , 1 )",
    }
    translated = [{"name": n, "role": "measure", "ts_expr": e, "annotations": []}
                  for n, e in exprs.items()]
    skipped, skip_names = [], set()
    refuse_aggregates_over_lods(translated, skipped, skip_names,
                                {"[formula_Rg Total]", "[formula_Rg2]"}, dims, "T")
    assert skip_names == {"key", "key_dim", "built_on"}
    assert [e["name"] for e in translated] == ["row"]
    assert _premise_notes(translated[0])


def test_a_dimension_built_on_two_lods_carries_both_lods_keys():
    from ts_cli.databricks.mv_lod_grain import refuse_aggregates_over_lods
    dims = {
        "[formula_Rg Total]": "group_aggregate ( sum ( [T::amount] ) , { [T::region] } , { } )",
        "[formula_Ch Total]": "group_aggregate ( sum ( [T::amount] ) , { [T::channel] } , { } )",
        "[formula_Both]": "[formula_Rg Total] + [formula_Ch Total]",
    }
    exprs = {
        "channel_key": "count_if ( [formula_Both] > 1 and [T::channel] = 'x' , 1 )",
        "region_key": "count_if ( [formula_Both] > 1 and [T::region] = 'x' , 1 )",
        "row": "count_if ( [formula_Both] > 1 and [T::amount] > 0 , 1 )",
    }
    translated = [{"name": n, "role": "measure", "ts_expr": e, "annotations": []}
                  for n, e in exprs.items()]
    skipped, skip_names = [], set()
    refuse_aggregates_over_lods(translated, skipped, skip_names, set(dims), dims, "T")
    assert skip_names == {"channel_key", "region_key"}
    assert [e["name"] for e in translated] == ["row"]


# --- re-review of 5b64f75f: an apostrophe inside a [ … ] reference ---------------------
# The scan masked ThoughtSpot text with the Databricks SQL literal lexer, so the quote in
# [OWNER'S ORDERS::amount] or [formula_Region's Total] opened a fake literal that ran on
# to the next quote, and the check read the wrong aggregate, or no aggregate at all.
_APOS_MV = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: region
    expr: source.region
  - name: key_flag
    expr: source.key_flag
  - name: region_total
    expr: SUM(source.amount) OVER (PARTITION BY region, key_flag)
    display_name: "LOD_TITLE"
  - name: owner_flag
    expr: UPPER(source.owner)
    display_name: "OWNER_TITLE"
  - name: order_date
    expr: source.order_date
measures:
  - name: max_plus_c1
    expr: MAX(amount) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: distinct_ratio
    expr: COUNT(DISTINCT customer_id) / COUNT(1) FILTER (WHERE region_total > 100)
  - name: key_only
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND region = 'A')
  - name: key_plus_sum
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND key_flag = 1) + SUM(amount)
  - name: lod_max_plus_c1
    expr: MAX(region_total) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: owner_max
    expr: MAX(owner_flag) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: owner_distinct
    expr: COUNT(DISTINCT owner_flag) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: owner_min
    expr: MIN(owner_flag) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: win_cum_case
    expr: SUM(CASE WHEN region_total > 100 THEN 1 ELSE 0 END)
    window:
      - order: order_date
        range: cumulative
        semiadditive: last
  - name: win_trail_filter
    expr: SUM(1) FILTER (WHERE region_total > 100)
    window:
      - order: order_date
        range: trailing 7 day
        semiadditive: last
  - name: win_cum_value
    expr: SUM(CASE WHEN region_total > 100 THEN GREATEST(1, source.amount) ELSE 0 END)
    window:
      - order: order_date
        range: cumulative
        semiadditive: last
  - name: row_read
    expr: COUNT(1) FILTER (WHERE region_total > 100 AND source.amount > 0)
"""
_APOS_REFUSED = ("max_plus_c1", "distinct_ratio", "key_only", "key_plus_sum",
                 "lod_max_plus_c1", "owner_max", "owner_distinct", "owner_min",
                 "win_cum_case", "win_trail_filter")


def _apos_mv(lod_title, owner_title="Owner Flag"):
    return _APOS_MV.replace("LOD_TITLE", lod_title).replace("OWNER_TITLE", owner_title)


@pytest.mark.parametrize("lod_title, owner_title, table", [
    # the control, no apostrophe anywhere: these verdicts held before the fix too
    ("Region Total", "Owner Flag", "OWNERS ORDERS"),
    # in the table name, through the tables map
    ("Region Total", "Owner Flag", "OWNER'S ORDERS"),
    # in the LOD's display name
    ("Region's Total", "Owner Flag", "ORDERS"),
    # in another dimension's display name, ahead of the count
    ("Region Total", "Owner's Flag", "ORDERS"),
    # everywhere at once
    ("Region's Total", "Owner's Flag", "OWNER'S ORDERS"),
])
def test_an_apostrophe_in_a_reference_does_not_turn_the_check_off(lod_title, owner_title,
                                                                  table):
    done, skipped = _run_mv(_apos_mv(lod_title, owner_title), {"source": table})
    for name in _APOS_REFUSED:
        assert name not in done, (name, done.get(name, {}).get("ts_expr"))
        assert "BL-676" in skipped[name], name
    # a real source-row read still passes, flagged once
    assert done["row_read"]["ts_expr"] == (
        f"count_if ( [formula_{lod_title}] > 100 and [{table}::amount] > 0 , 1 )")
    assert len(_premise_notes(done["row_read"])) == 1


def test_an_apostrophe_does_not_hide_the_window_value_argument():
    # the sort column [ORDERS::order_date] must not be read as the source-row input
    done, skipped = _run_mv(_apos_mv("Region's Total"), {"source": "ORDERS"})
    for name in ("win_cum_case", "win_trail_filter"):
        assert name not in done, (name, done.get(name, {}).get("ts_expr"))
        assert "BL-676" in skipped[name], name
    # and a value argument that does read a source column is still found past its comma
    assert "greatest ( 1 , [ORDERS::amount] )" in done["win_cum_value"]["ts_expr"]
    assert len(_premise_notes(done["win_cum_value"])) == 1


def test_a_partition_key_cased_differently_is_still_a_key():
    mv = _LIT_MV.replace("(PARTITION BY region)", "(PARTITION BY Region)", 1)
    done, skipped = _run_mv(mv)
    assert "c1_partition_key" not in done, done.get("c1_partition_key")
    assert "BL-676" in skipped["c1_partition_key"]


# --- re-review of 9adcaae3: a bracket inside a name ------------------------------------
# The translator writes `Amount [USD]` as [formula_Amount [USD]] and a backticked column
# `price [usd]` as [ORDERS::price [usd]]. REF_GRAMMAR reads the `]]` as an escaped `]`,
# so the scan mask ran on past the name and hid the LOD (or the aggregate around it),
# and the check passed SUM/COUNT over a partitioned LOD silently. Such a measure is
# refused (refs.bracketed_name: how ThoughtSpot escapes a bracket is unverified, BL-699).
_BRACKET_MV = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: region
    expr: source.region
  - name: region_total
    expr: SUM(source.amount) OVER (PARTITION BY region)
  - name: amount_usd
    expr: source.amount / 100
    display_name: "AMOUNT_TITLE"
  - name: owner_flag
    expr: UPPER(source.owner)
    display_name: "OWNER_TITLE"
  - name: region_label
    expr: UPPER(source.region)
    display_name: "LABEL_TITLE"
  - name: order_date
    expr: source.order_date
measures:
  - name: max_amount_sum_lod
    expr: MAX(amount_usd) + SUM(region_total)
  - name: max_amount_c1
    expr: MAX(amount_usd) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: min_owner_avg_lod
    expr: MIN(owner_flag) + AVG(region_total)
  - name: max_owner_c1
    expr: MAX(owner_flag) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: distinct_owner_c1
    expr: COUNT(DISTINCT owner_flag) + COUNT(1) FILTER (WHERE region_total > 100)
  - name: label_key_c1
    expr: COUNT(1) FILTER (WHERE region_label = 'A' AND region_total > 100)
  - name: max_owner_key_c1
    expr: MAX(owner_flag) + COUNT(1) FILTER (WHERE region = 'A' AND region_total > 100)
  - name: win_label_case
    expr: SUM(CASE WHEN region_label = 'A' AND region_total > 100 THEN 1 ELSE 0 END)
    window:
      - order: order_date
        range: cumulative
        semiadditive: last
  - name: price_sum_lod
    expr: MAX(source.`PRICE_COL`) + SUM(region_total)
  - name: no_lod
    expr: SUM(amount_usd)
"""
_BRACKET_REFUSED = ("max_amount_sum_lod", "max_amount_c1", "min_owner_avg_lod",
                    "max_owner_c1", "distinct_owner_c1", "label_key_c1",
                    "max_owner_key_c1", "win_label_case", "price_sum_lod")
# main's BL-629 rule (an additive aggregate over a partitioned LOD) on the plain names
_BL629 = ("max_amount_sum_lod", "min_owner_avg_lod", "price_sum_lod")


def _bracket_mv(amount, owner, label, price):
    return (_BRACKET_MV.replace("AMOUNT_TITLE", amount).replace("OWNER_TITLE", owner)
            .replace("LABEL_TITLE", label).replace("PRICE_COL", price))


def test_bracket_fixture_control_without_brackets():
    # the same measures with plain names: every one refused, the SUMs/AVG by BL-629
    done, skipped = _run_mv(_bracket_mv("Amount Usd", "Owner Flag", "Region Label",
                                        "price usd"))
    for name in _BRACKET_REFUSED:
        assert name not in done, (name, done.get(name, {}).get("ts_expr"))
    for name in _BL629:
        assert "aggregates the partitioned LOD dimension" in skipped[name], name
    for name in set(_BRACKET_REFUSED) - set(_BL629):
        assert "BL-676" in skipped[name], name
    assert done["no_lod"]["ts_expr"] == "sum ( [formula_Amount Usd] )"


@pytest.mark.parametrize("amount, owner, label, price", [
    ("Amount [USD]", "Owner [flag]", "Region [label]", "price [usd]"),
    ("Amount [USD]", "Revenue (net) [EUR]", "Region [label]", "price [usd]"),
])
def test_a_bracket_in_a_name_does_not_turn_the_lod_check_off(amount, owner, label, price):
    done, skipped = _run_mv(_bracket_mv(amount, owner, label, price))
    for name in _BRACKET_REFUSED:
        assert name not in done, (name, done.get(name, {}).get("ts_expr"))
        assert "partitioned LOD dimension [formula_Region Total]" in skipped[name], name
        assert "holds a bracket" in skipped[name], name
        assert "BL-699" in skipped[name], name
    # a bracketed name with no partitioned LOD in the measure is not this check's business
    assert "no_lod" in done


def test_a_bracket_in_a_dimension_the_measure_reads_is_refused_too():
    # the bracket sits in a dimension formula read through, not in the measure's own text
    from ts_cli.databricks.mv_lod_grain import refuse_aggregates_over_lods
    dims = {"[formula_Region Total]":
            "group_aggregate ( sum ( [T::price [usd]] ) , { [T::region] } , { } )",
            "[formula_Rt2]": "[formula_Region Total] * 2"}
    translated = [{"name": "key_only", "role": "measure", "annotations": [],
                   "ts_expr": "count_if ( [formula_Rt2] > 1 and [T::region] = 'A' , 1 )"}]
    skipped, skip_names = [], set()
    refuse_aggregates_over_lods(translated, skipped, skip_names, set(dims), dims, "T")
    assert skip_names == {"key_only"}
    assert "holds a bracket" in skipped[0]["reason"]


def test_an_lod_the_scan_cannot_locate_is_refused():
    # the consistency guard: bracket_refs sees the LOD, the scan's own lexer does not
    from ts_cli.databricks.mv_lod_grain import _check
    expr = "count_if ( [formula_Owner [flag]] = 'X' and [formula_Region Total] > 100 , 1 )"
    reason, note = _check(expr, "[formula_Region Total]", {}, set(), "T")
    assert reason and "could not locate" in reason and "BL-699" in reason
    assert note is None


def test_an_lod_reference_inside_a_string_literal_is_not_a_use():
    mv = _LOD_MV + """  - name: lit_only
    expr: COUNT(1) FILTER (WHERE region <> '[formula_Region Total]')
"""
    done, skipped = _run_mv(mv)
    assert "lit_only" not in skipped, skipped.get("lit_only")
    assert done["lit_only"]["ts_expr"] == (
        "count_if ( [ORDERS::region] != '[formula_Region Total]' , 1 )")
    # no BL-699 premise flag: the LOD sits in a literal. The one note is the case
    # advisory every translated string comparison gets (BL-333).
    assert not _premise_notes(done["lit_only"])
    assert [a["kind"] for a in done["lit_only"]["annotations"]] == ["string_case_approximate"]
