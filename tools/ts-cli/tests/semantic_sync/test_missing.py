import copy

import pytest
from ts_cli.semantic_sync.missing import MISSING, is_missing, normalise, same


@pytest.mark.parametrize("v", [None, "", "   ", [], MISSING])
def test_missing_forms(v):
    assert is_missing(v)


@pytest.mark.parametrize("v", [0, False, "x", ["a"]])
def test_values_are_not_missing(v):
    assert not is_missing(v)


def test_default_fills_absent_aggregation_for_measure():
    assert normalise("properties.aggregation", MISSING, column_type="MEASURE") == "SUM"


def test_absent_and_default_are_equal():
    assert same("properties.index_type", MISSING, "DEFAULT")
    assert same("properties.is_hidden", None, False)


def test_zero_differs_from_missing():
    assert not same("description", 0, None)


def test_lists_compare_as_sets():
    assert same("properties.synonyms", ["b", "a"], ["a", " b"])


# --- beyond the brief's minimum: edges later tasks rely on ---

def test_missing_is_a_singleton_that_survives_copying():
    assert copy.copy(MISSING) is MISSING
    assert copy.deepcopy({"k": MISSING})["k"] is MISSING


def test_normalise_returns_the_sentinel_for_every_missing_form():
    for v in (None, "", "  ", [], MISSING):
        assert normalise("description", v) is MISSING


def test_aggregation_default_applies_only_to_measures():
    assert normalise("properties.aggregation", None, column_type="ATTRIBUTE") is MISSING
    assert normalise("properties.aggregation", None) is MISSING
    assert not same("properties.aggregation", None, "SUM", column_type="ATTRIBUTE")
    assert same("properties.aggregation", None, "SUM", column_type="MEASURE")


def test_present_values_pass_through_normalise_unchanged():
    assert normalise("properties.aggregation", "AVERAGE", column_type="MEASURE") == "AVERAGE"
    assert normalise("properties.is_hidden", True) is True
    assert normalise("description", 0) == 0


def test_a_present_value_differs_from_the_default_when_it_is_not_the_default():
    assert not same("properties.index_type", MISSING, "DONT_INDEX")
    assert not same("properties.is_hidden", None, True)


def test_all_missing_forms_are_the_same_as_each_other():
    assert same("description", None, "")
    assert same("properties.synonyms", [], MISSING)


def test_list_comparison_keeps_case():
    assert not same("properties.synonyms", ["Revenue"], ["revenue"])


def test_list_comparison_ignores_duplicates_and_detects_differences():
    assert same("properties.synonyms", ["a", "a ", "b"], ["b", "a"])
    assert not same("properties.synonyms", ["a", "b"], ["a"])


def test_scalars_compare_by_equality():
    assert same("description", "Net sales", "Net sales")
    assert not same("description", "Net sales", "Gross sales")


def test_lists_of_unhashable_items_compare_in_order():
    assert same("joins", [{"a": 1}], [{"a": 1}])
    assert not same("joins", [{"a": 1}], [{"a": 2}])


# --- fix round 1: blank list items are dropped; strings compare stripped ---

def test_a_list_of_only_blank_items_is_missing():
    assert is_missing([" ", ""])
    assert normalise("properties.synonyms", [" "]) is MISSING


def test_blank_and_null_list_items_are_dropped():
    assert same("properties.synonyms", ["a", " "], ["a"])
    assert same("properties.synonyms", ["a", None], ["a"])
    assert same("properties.synonyms", [" "], MISSING)


def test_normalise_returns_the_cleaned_list():
    assert normalise("properties.synonyms", [" b", None, "a ", ""]) == ["b", "a"]


def test_unhashable_fallback_also_cleans():
    assert same("joins", [{"a": 1}, None, " "], [{"a": 1}])


def test_scalar_strings_compare_stripped():
    assert same("description", "Net sales ", " Net sales")
    assert not same("description", "Net sales", "net sales")


def test_stripped_string_equals_a_filled_default():
    assert same("properties.index_type", " DEFAULT", MISSING)
    assert same("properties.aggregation", "SUM ", None, column_type="MEASURE")


def test_normalise_keeps_a_string_as_written():
    assert normalise("description", " Net sales ") == " Net sales "


# --- a Model's filters (review finding C1): one list, compared on a canonical form ------

OPEN = {"column": ["MV Filter"], "oper": "in", "values": ["true"]}


def test_filters_compare_on_columns_oper_and_sorted_values():
    a = [{"column": ["Region"], "oper": "in", "values": ["West", "East"]}, OPEN]
    b = [copy.deepcopy(OPEN), {"column": [" Region "], "oper": "IN", "values": ["East", "West"]}]
    assert same("filters", a, b)


def test_filters_ignore_keys_outside_the_canonical_form():
    assert same("filters", [OPEN], [dict(OPEN, display_name="Open only")])


@pytest.mark.parametrize("other", [
    {"column": ["Active Only"], "oper": "in", "values": ["true"]},
    {"column": ["MV Filter"], "oper": "not_in", "values": ["true"]},
    {"column": ["MV Filter"], "oper": "in", "values": ["true", "false"]},
    {"column": ["MV Filter"], "oper": "in", "values": ["TRUE"]},
])
def test_filters_differ_on_a_column_oper_or_value(other):
    assert not same("filters", [OPEN], [other])


def test_no_filters_is_missing():
    assert same("filters", [], MISSING)
    assert not same("filters", [OPEN], MISSING)
