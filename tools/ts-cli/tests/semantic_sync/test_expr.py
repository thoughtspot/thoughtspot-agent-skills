"""The merge's formula expression comparator: `normalise_expr` with string literals kept
verbatim (review finding C2). Expressions are synthetic."""
import pytest
from ts_cli.semantic_sync.expr import normalise_formula_expr as norm


def test_spacing_and_keyword_case_outside_literals_are_no_change():
    assert norm("unique count (  [ORDERS::ORDER_ID]  )") == norm(
        "UNIQUE COUNT ( [ORDERS::ORDER_ID] )")


@pytest.mark.parametrize("old,new", [
    ("[ORDERS::STATUS] = 'Open'", "[ORDERS::STATUS] = 'OPEN'"),
    ("[CUSTOMERS::CITY] = 'New  York'", "[CUSTOMERS::CITY] = 'New York'"),
])
def test_a_literal_change_of_case_or_inner_spacing_is_a_change(old, new):
    assert norm(old) != norm(new)


def test_a_doubled_quote_stays_inside_its_literal():
    # '' is an escaped quote, not the end of the literal: the text after it is still
    # literal, so its case counts
    assert norm("[ORDERS::NOTE] = 'it''s OPEN'") != norm("[ORDERS::NOTE] = 'it''s open'")
    assert norm("[ORDERS::NOTE] = 'it''s OPEN'") == norm("[ORDERS::NOTE]  =  'it''s OPEN'")


def test_a_quote_inside_a_reference_opens_no_literal():
    # the apostrophe in the column name must not swallow the code after it
    assert norm("[ORDERS::O'NEIL] + SUM ( [ORDERS::AMOUNT] ) + 'x'") == norm(
        "[ORDERS::O'NEIL] + sum ( [ORDERS::AMOUNT] ) + 'x'")


def test_the_literal_text_comes_back_as_written():
    assert norm("IF ( [ORDERS::STATUS] = 'Open' ) THEN 1 ELSE 0") == (
        "if ( [ORDERS::STATUS] = 'Open' ) then 1 else 0")


@pytest.mark.parametrize("value", [None, "", "   ", 3])
def test_no_expression_is_none(value):
    assert norm(value) is None
