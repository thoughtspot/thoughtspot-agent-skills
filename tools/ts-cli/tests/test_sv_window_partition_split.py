"""BL-679: PARTITION BY was split on every comma, so a key containing one
(`DATE_TRUNC('MONTH', d)`, a quoted name, a literal) was cut into pieces, each
resolved as a column and reported TRANSLATED. An expression key that survived whole
(`id + 1`, unqualified `EXCLUDING r`) became a column reference too. Keys now split on
top-level commas only, and the group_* path refuses anything but plain columns."""
from __future__ import annotations

import pytest

from ts_cli.formula_common import UntranslatableError
from ts_cli.sv_window import _parse_window_spec, _translate_window


def _tw(spec: str, agg: str = "sum ( [T::x] )") -> str:
    return _translate_window(agg, _parse_window_spec(spec), lambda c: f"[T::{c}]")


# --- the split ----------------------------------------------------------------------
@pytest.mark.parametrize("spec,keys", [
    ("PARTITION BY DATE_TRUNC('MONTH', orders.ORDER_DATE)",
     ["DATE_TRUNC('MONTH', orders.ORDER_DATE)"]),
    ("PARTITION BY DATE_TRUNC('month', d), region", ["DATE_TRUNC('month', d)", "region"]),
    ("PARTITION BY COALESCE(a, ','), b", ["COALESCE(a, ',')", "b"]),
    ('PARTITION BY t."Ship, Mode", r', ['t."Ship, Mode"', "r"]),
    ("PARTITION BY a , b ,c", ["a", "b", "c"]),
])
def test_partition_keys_split_on_top_level_commas_only(spec, keys):
    assert _parse_window_spec(spec)["partition_by"] == keys


def test_order_keys_split_on_top_level_commas_only():
    order = _parse_window_spec('ORDER BY t."Ship, Mode" ASC, d')["order_by"]
    assert order == [{"col": 't."Ship, Mode"', "dir": "asc"}, {"col": "d", "dir": "asc"}]


# --- the group_* path ----------------------------------------------------------------
@pytest.mark.parametrize("spec", [
    "PARTITION BY DATE_TRUNC('MONTH', orders.ORDER_DATE)",
    "PARTITION BY DATE_TRUNC('month', d), region",
    "PARTITION BY region, DATE_TRUNC('month', d)",
    "PARTITION BY id + 1",
    "PARTITION BY UPPER(r)",
    "PARTITION BY 'a,b'",
])
def test_an_expression_partition_is_refused_by_name(spec):
    with pytest.raises(UntranslatableError, match="PARTITION BY an expression"):
        _tw(spec)


def test_the_refusal_names_only_the_expression_keys():
    with pytest.raises(UntranslatableError) as e:
        _tw("PARTITION BY region, DATE_TRUNC('month', d)")
    assert "DATE_TRUNC('month', d)" in str(e.value)
    assert "(region" not in str(e.value)


def test_unordered_excluding_is_refused_not_read_as_a_column():
    with pytest.raises(UntranslatableError, match="BL-260"):
        _tw("PARTITION BY EXCLUDING r")


@pytest.mark.parametrize("spec,ts", [
    ("PARTITION BY r", "group_sum ( [T::x] , [T::r] )"),
    ("PARTITION BY r, s", "group_sum ( [T::x] , [T::r] , [T::s] )"),
    ("PARTITION BY t.r, u.s", "group_sum ( [T::x] , [T::t.r] , [T::u.s] )"),
    # the resolver gets the name unquoted, as the SV expression path gives it (BL-212)
    ('PARTITION BY t."Ship, Mode"', 'group_sum ( [T::x] , [T::t.Ship, Mode] )'),
    ("", "group_sum ( [T::x] )"),
])
def test_plain_column_partitions_still_translate(spec, ts):
    assert _tw(spec) == ts


def test_a_quoted_order_key_with_a_comma_is_a_running_total():
    # was split at the comma and refused as "ordered by an expression"
    assert _tw('ORDER BY t."Ship, Mode"') == 'cumulative_sum ( [T::x] , [T::t.Ship, Mode] )'


@pytest.mark.parametrize("spec", [
    'PARTITION BY EXCLUDING t."D" ORDER BY t.D',
    'PARTITION BY EXCLUDING t.D ORDER BY t."D"',
])
def test_excluding_matches_its_order_key_quoted_or_not(spec):
    assert _tw(spec) == "cumulative_sum ( [T::x] , [T::t.D] )"


# --- end to end ----------------------------------------------------------------------
def _translate(over: str, expr: str | None = None, dimensions: tuple = ()) -> dict:
    from tests.test_sv_translate import _parsed_window
    from ts_cli.sv_translate import translate_sv_formulas
    parsed = _parsed_window()
    parsed["dimensions"] = list(dimensions)
    parsed["metrics"] = [dict(parsed["metrics"][0], source_column="M",
                              expr=expr or f"SUM(orders.AMOUNT) OVER ({over})")]
    return translate_sv_formulas(parsed)


def _ts_expr(over: str, **kw) -> str:
    out = _translate(over, **kw)
    m = [e for e in out["translated"] if e["name"] == "M"]
    assert m, [e["reason"] for e in out["skipped"] if e["name"] == "M"]
    return m[0]["ts_expr"]


@pytest.mark.parametrize("over", [
    "PARTITION BY DATE_TRUNC('MONTH', orders.ORDER_DATE)",
    "PARTITION BY DATE_TRUNC('month', orders.ORDER_DATE), regions.REGION",
    "PARTITION BY orders.ID + 1",
    "PARTITION BY EXCLUDING REGION",
])
def test_an_expression_partition_is_skipped_not_translated(over):
    out = _translate(over)
    assert not [e for e in out["translated"] if e["name"] == "M"]
    skipped = [e for e in out["skipped"] if e["name"] == "M"]
    assert len(skipped) == 1 and skipped[0]["reason"]


def test_a_plain_multi_column_partition_still_translates_end_to_end():
    out = _translate("PARTITION BY regions.REGION, orders.ID")
    m = next(e for e in out["translated"] if e["name"] == "M")
    assert m["ts_expr"] == "group_sum ( [ORDERS::AMOUNT] , [REGIONS::REGION] , [ORDERS::ID] )"


# --- quoted keys, end to end: unquoted as the SV expression path does (BL-212) -----------
@pytest.mark.parametrize("over,ts", [
    ('PARTITION BY orders."Ship, Mode"',
     "group_sum ( [ORDERS::AMOUNT] , [ORDERS::Ship, Mode] )"),
    ('PARTITION BY orders."Ship, Mode", regions.REGION',
     "group_sum ( [ORDERS::AMOUNT] , [ORDERS::Ship, Mode] , [REGIONS::REGION] )"),
    ('ORDER BY orders."Ship, Mode"',
     "cumulative_sum ( [ORDERS::AMOUNT] , [ORDERS::Ship, Mode] )"),
    ('PARTITION BY EXCLUDING orders."Ship, Mode" ORDER BY orders."Ship, Mode"',
     "cumulative_sum ( [ORDERS::AMOUNT] , [ORDERS::Ship, Mode] )"),
    ('ORDER BY "orders"."ID" ROWS BETWEEN 2 PRECEDING AND CURRENT ROW',
     "moving_sum ( [ORDERS::AMOUNT] , 2 , 0 , [ORDERS::ID] )"),
])
def test_a_quoted_window_key_resolves_unquoted(over, ts):
    assert _ts_expr(over) == ts
    assert '"' not in _ts_expr(over)


def test_a_quoted_key_resolves_like_the_same_key_in_an_expression():
    # the expression path is the reference behaviour: MAX(orders."Ship, Mode")
    assert _ts_expr("", expr='MAX(orders."Ship, Mode")') == "max ( [ORDERS::Ship, Mode] )"


# GET_DDL quotes a reserved word such as DATE; the quoted key must still find the
# dimension that declares it, as MAX(orders."DATE") does
_DATE_DIM = {
    "source_table": "ORDERS", "source_column": "DATE",
    "alias_table": "orders", "alias_name": "DATE",
    "expr": "orders.ORDER_DT", "block": "dimensions",
    "comment": None, "synonyms": None, "sample_values": None,
    "is_enum": False, "is_filter": False, "is_private": False,
    "cortex_search_service": None,
}


@pytest.mark.parametrize("over,ts", [
    ('PARTITION BY orders."DATE"', "group_sum ( [ORDERS::AMOUNT] , [ORDERS::ORDER_DT] )"),
    ('ORDER BY orders."DATE"', "cumulative_sum ( [ORDERS::AMOUNT] , [ORDERS::ORDER_DT] )"),
    ('PARTITION BY EXCLUDING orders.DATE ORDER BY orders."DATE"',
     "cumulative_sum ( [ORDERS::AMOUNT] , [ORDERS::ORDER_DT] )"),
])
def test_a_quoted_reserved_word_key_finds_its_declared_dimension(over, ts):
    assert _ts_expr("", expr='MAX(orders."DATE")', dimensions=(_DATE_DIM,)) \
        == "max ( [ORDERS::ORDER_DT] )"
    assert _ts_expr(over, dimensions=(_DATE_DIM,)) == ts


@pytest.mark.parametrize("over", [
    "PARTITION BY EXCLUDING REGION",
    "PARTITION BY EXCLUDING regions.REGION",
    'PARTITION BY EXCLUDING "regions"."REGION"',
    "PARTITION BY EXCLUDING regions.REGION, orders.ID",
])
def test_a_mapped_aggregates_unordered_excluding_is_skipped_with_the_bl_260_reason(over):
    # qualified (the GET_DDL spelling) or not; was "unknown table alias 'EXCLUDING
    # regions'" for the qualified spelling before BL-679
    out = _translate(over)
    assert not [e for e in out["translated"] if e["name"] == "M"]
    (m,) = [e for e in out["skipped"] if e["name"] == "M"]
    assert "BL-260" in m["reason"] and "unknown table alias" not in m["reason"]


# --- a quoted key with a dot inside its quotes is one column, not table.column --------
# `"regions.REGION"` names a column literally called `regions.REGION`. Unquoted, the
# resolver split it on the dot and found column REGION of table regions, reported
# TRANSLATED (BL-679 re-review). It is skipped, as it was before quoted keys resolved.
@pytest.mark.parametrize("over", [
    'PARTITION BY "regions.REGION"',
    'PARTITION BY orders.ID, "regions.REGION"',
    'ORDER BY "orders.ORDER_DATE"',
    'ORDER BY "orders.ORDER_DATE" ROWS BETWEEN 2 PRECEDING AND CURRENT ROW',
    'PARTITION BY EXCLUDING "orders.ORDER_DATE" ORDER BY orders.ORDER_DATE',
    'PARTITION BY EXCLUDING orders.ORDER_DATE ORDER BY "orders.ORDER_DATE"',
    'PARTITION BY EXCLUDING "regions.REGION"',
])
def test_a_quoted_key_with_a_dot_inside_is_skipped(over):
    out = _translate(over)
    assert not [e for e in out["translated"] if e["name"] == "M"]
    (m,) = [e for e in out["skipped"] if e["name"] == "M"]
    assert "quoted name containing a dot" in m["reason"]


@pytest.mark.parametrize("spec", [
    'PARTITION BY "t.r"',
    'ORDER BY "t.r"',
    'PARTITION BY EXCLUDING "t.r" ORDER BY t.r',
    'PARTITION BY t."a.b"',
])
def test_a_quoted_segment_with_a_dot_is_refused_at_the_key(spec):
    with pytest.raises(UntranslatableError, match="quoted name containing a dot"):
        _tw(spec)


@pytest.mark.parametrize("over,ts", [
    # the dot between two quoted segments is a separator, not part of a name
    ('PARTITION BY "regions"."REGION"', "group_sum ( [ORDERS::AMOUNT] , [REGIONS::REGION] )"),
    ('ORDER BY "orders"."ORDER_DATE"',
     "cumulative_sum ( [ORDERS::AMOUNT] , [ORDERS::ORDER_DATE] )"),
    ('PARTITION BY EXCLUDING "orders"."ORDER_DATE" ORDER BY orders.ORDER_DATE',
     "cumulative_sum ( [ORDERS::AMOUNT] , [ORDERS::ORDER_DATE] )"),
])
def test_quoted_segments_separated_by_a_dot_still_translate(over, ts):
    assert _ts_expr(over) == ts
