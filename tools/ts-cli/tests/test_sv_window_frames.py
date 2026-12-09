"""Window frames in the Snowflake Semantic View translator: moving offsets (the N in
`N PRECEDING` was dropped), the default frame of an ORDER BY (a running total, not a
grand total), and a fixed PARTITION BY (BL-242: dropped, turning YTD into lifetime)."""
from __future__ import annotations

import pytest

from ts_cli.formula_common import UntranslatableError
from ts_cli.sv_window import _parse_window_spec, _translate_window


def _tw(spec: str, agg: str = "sum ( [T::x] )") -> str:
    return _translate_window(agg, _parse_window_spec(spec), lambda c: f"[T::{c}]")


@pytest.mark.parametrize("spec,ts", [
    ("ORDER BY d ROWS BETWEEN 2 PRECEDING AND CURRENT ROW", "moving_sum ( [T::x] , 2 , 0 , [T::d] )"),
    ("ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW", "moving_sum ( [T::x] , 6 , 0 , [T::d] )"),
    ("ORDER BY d ROWS 3 PRECEDING", "moving_sum ( [T::x] , 3 , 0 , [T::d] )"),
    ("ORDER BY d ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING", "moving_sum ( [T::x] , 1 , 1 , [T::d] )"),
    ("ORDER BY d ROWS BETWEEN CURRENT ROW AND 2 FOLLOWING", "moving_sum ( [T::x] , 0 , 2 , [T::d] )"),
])
def test_moving_offsets_follow_the_frame(spec, ts):
    assert _tw(spec) == ts


@pytest.mark.parametrize("spec", [
    "ORDER BY d",                                                    # SQL default frame
    "ORDER BY d ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
    "ORDER BY d RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
    "PARTITION BY EXCLUDING d ORDER BY d ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
])
def test_running_total(spec):
    assert _tw(spec) == "cumulative_sum ( [T::x] , [T::d] )"


@pytest.mark.parametrize("spec,why", [
    ("PARTITION BY y ORDER BY d ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW", "PARTITION BY"),
    ("PARTITION BY y ORDER BY d ROWS BETWEEN 2 PRECEDING AND CURRENT ROW", "PARTITION BY"),
    ("ORDER BY d DESC ROWS BETWEEN 2 PRECEDING AND CURRENT ROW", "DESC"),
    ("ORDER BY d ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING", "LAG/LEAD"),
    ("ORDER BY d ROWS BETWEEN 1 FOLLOWING AND 1 FOLLOWING", "LAG/LEAD"),
    ("ORDER BY COALESCE(a, b) ROWS BETWEEN 2 PRECEDING AND CURRENT ROW", "expression"),
    ("PARTITION BY EXCLUDING c ORDER BY d", "EXCLUDING its"),
    ("ORDER BY d RANGE BETWEEN INTERVAL 7 DAYS PRECEDING AND CURRENT ROW", "RANGE"),
    ("ORDER BY d ROWS BETWEEN 2 PRECEDING AND UNBOUNDED FOLLOWING", "UNBOUNDED FOLLOWING"),
])
def test_unmappable_windows_are_refused(spec, why):
    with pytest.raises(UntranslatableError, match=why):
        _tw(spec)


def test_unordered_partition_is_still_a_group_function():
    assert _tw("PARTITION BY r") == "group_sum ( [T::x] , [T::r] )"


# --- PR #776 review round 1 --------------------------------------------------------
def test_a_column_named_range_is_not_the_frame():
    assert _tw("PARTITION BY products.range") == "group_sum ( [T::x] , [T::products.range] )"
    with pytest.raises(UntranslatableError, match="PARTITION BY"):
        _tw("PARTITION BY products.range ORDER BY d ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW")
    assert _tw('ORDER BY d ROWS BETWEEN 2 PRECEDING AND CURRENT ROW') == \
        "moving_sum ( [T::x] , 2 , 0 , [T::d] )"
    # quotes stripped before the resolver, as the SV expression path does (BL-212)
    assert _tw('PARTITION BY t."Price Range"') == 'group_sum ( [T::x] , [T::t.Price Range] )'


def test_multi_column_excluding_keeps_every_order_column():
    assert _tw("PARTITION BY EXCLUDING y, d ORDER BY y, d ROWS BETWEEN UNBOUNDED PRECEDING "
               "AND CURRENT ROW") == "cumulative_sum ( [T::x] , [T::y] , [T::d] )"


def test_an_expression_after_over_is_refused():
    from ts_cli.sv_window import _extract_over_clause, _find_over_split
    expr = "SUM(m) OVER (PARTITION BY c) * 100"
    with pytest.raises(UntranslatableError, match="continuing after OVER"):
        _extract_over_clause(expr, _find_over_split(expr))


def test_an_emitted_window_carries_the_grain_note_end_to_end():
    from tests.test_sv_translate import _parsed_window
    from ts_cli.sv_translate import translate_sv_formulas
    parsed = _parsed_window()
    parsed["metrics"].append(dict(
        parsed["metrics"][0], source_column="RUNNING", alias_name="running",
        expr="SUM(orders.AMOUNT) OVER (PARTITION BY EXCLUDING orders.ORDER_DATE "
             "ORDER BY orders.ORDER_DATE ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"))
    out = translate_sv_formulas(parsed)
    running = next(e for e in out["translated"] if e["name"] == "RUNNING")
    assert running["ts_expr"].startswith("cumulative_sum (")
    assert any("BL-323" in a for a in running["annotations"])
    regional = next(e for e in out["translated"] if e["name"] == "REGIONAL_TOTAL")
    assert not any("BL-323" in a for a in regional["annotations"])


# --- PR #776 review round 2 --------------------------------------------------------
@pytest.mark.parametrize("spec", [
    "PARTITION BY EXCLUDING dates.d ORDER BY dates.d RANGE INTERVAL '6 days' PRECEDING",
    "ORDER BY dates.d RANGE INTERVAL '6 days' PRECEDING",
    "PARTITION BY EXCLUDING dates.yr ORDER BY dates.yr * 100 + dates.mo",
    "ORDER BY a || b",
    "ORDER BY d GROUPS BETWEEN 2 PRECEDING AND CURRENT ROW",
])
def test_order_items_and_frames_are_read_whole(spec):
    with pytest.raises(UntranslatableError):
        _tw(spec)


def test_order_item_modifiers_and_quoted_keys():
    assert _tw("ORDER BY t.d ASC NULLS FIRST") == "cumulative_sum ( [T::x] , [T::t.d] )"
    assert _tw('ORDER BY dates."Order Date"') == 'cumulative_sum ( [T::x] , [T::dates.Order Date] )'
