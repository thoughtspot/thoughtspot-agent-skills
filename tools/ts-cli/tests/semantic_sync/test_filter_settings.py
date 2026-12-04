"""ThoughtSpot-only filter settings, `apply_on_tables` and `is_single_value` (fix round 2,
ruling A): left out of the filter comparison, carried from ThoughtSpot onto the written
list in modes b and c, and in mode a cleared only with confirm_clear and listed for
confirmation otherwise. The merge cases are the round-1 re-review's probe4 A, A2 and A3
and probe5. Fixtures are synthetic."""
import copy

import pytest
from ts_cli.semantic_sync.bundle import bundle_from_export, bundle_from_tml
from ts_cli.semantic_sync.filters import carry_settings, held_settings, same_settings
from ts_cli.semantic_sync.merge import merge_bundles
from ts_cli.semantic_sync.missing import MISSING, same

from tests.semantic_sync.fixtures import export_items, model_doc, table_doc

SOURCE = "databricks"
F = {"column": ["MV Filter"], "oper": "in", "values": ["true"]}
SCOPED = dict(F, apply_on_tables=["ORDERS"])  # ThoughtSpot scoped the filter (ts-audit P3)
WIDER = dict(F, values=["true", "yes"])  # the source's edit to the filter's values
REGION_IN = {"column": ["Region"], "oper": "in", "values": ["West"]}
REGION_OUT = {"column": ["Region"], "oper": "not_in", "values": ["Test"]}


def _doc(filters, *, source=False, formula=True):
    """The Databricks build's filter: a formula, its column and the Model filter list."""
    doc = model_doc(guid=None) if source else model_doc()
    if formula:
        doc["model"]["formulas"].append({"id": "formula_MV Filter", "name": "MV Filter",
                                         "expr": "[ORDERS::STATUS] = 'OPEN'"})
        doc["model"]["columns"].append({"name": "MV Filter", "formula_id": "formula_MV Filter",
                                        "properties": {"column_type": "ATTRIBUTE"}})
    if filters is not None:
        doc["model"]["filters"] = copy.deepcopy(filters)
    return doc


def _merge(mode, current, proposed, *, base=(F,), formula=True, **kw):
    """Merge with a base holding `base` (None: no base); `proposed=None` is a source with
    no filter list, and `formula=False` drops the filter's formula from the source too."""
    return merge_bundles(
        proposed=bundle_from_tml(_doc(proposed, source=True, formula=formula)),
        current=bundle_from_export(export_items(_doc(current),
                                                (table_doc("ORDERS"), table_doc("CUSTOMERS")))),
        base=None if base is None else bundle_from_tml(_doc(list(base), source=True)),
        mode=mode, source=SOURCE, **kw)


def _filters(merged):
    return merged.model["model"].get("filters", MISSING)


def _filters_row(report):
    rows = [r for r in report.rows if r.item_key == "model" and r.property == "filters"]
    assert len(rows) <= 1
    return rows[0] if rows else None


# --- the helpers ---------------------------------------------------------------------------

def test_settings_stay_out_of_the_filter_comparison():
    assert same("filters", [SCOPED], [F])
    assert same("filters", [dict(F, is_single_value=True)], [F])


def test_held_settings_names_what_thoughtspot_set_and_ignores_defaults():
    assert held_settings([F, SCOPED]) == ["apply_on_tables"]
    assert held_settings([dict(SCOPED, is_single_value=True)]) == [
        "apply_on_tables", "is_single_value"]
    # is_single_value defaults to false, and an empty table list is no scope
    assert held_settings([dict(F, is_single_value=False, apply_on_tables=[])]) == []
    assert held_settings(MISSING) == []


def test_same_settings_compares_them_entry_by_entry():
    assert not same_settings([SCOPED], [F])
    assert same_settings([dict(F, apply_on_tables=[" ORDERS"])], [SCOPED])
    assert same_settings([dict(F, is_single_value=False)], [F])
    assert not same_settings([SCOPED, REGION_IN], [F, dict(REGION_IN, apply_on_tables=["ORDERS"])])
    assert same_settings(MISSING, [])


def test_carry_copies_settings_onto_the_filter_on_the_same_columns():
    written = [WIDER]
    carried, moved = carry_settings(written, [SCOPED])
    assert carried == [dict(WIDER, apply_on_tables=["ORDERS"])] and moved == ["apply_on_tables"]
    assert written == [WIDER]  # not changed in place


def test_carry_pairs_an_identical_filter_first_then_by_columns_in_order():
    current = [dict(REGION_IN, apply_on_tables=["CUSTOMERS"]), REGION_OUT]
    written = [REGION_OUT, dict(REGION_IN, values=["West", "East"])]
    carried, moved = carry_settings(written, current)
    assert carried == [REGION_OUT,
                       dict(REGION_IN, values=["West", "East"], apply_on_tables=["CUSTOMERS"])]
    assert moved == ["apply_on_tables"]


def test_carry_leaves_a_filter_with_no_match_and_a_list_already_current_alone():
    assert carry_settings([REGION_IN], [SCOPED]) == ([REGION_IN], [])
    assert carry_settings([SCOPED], [SCOPED]) == ([SCOPED], [])
    assert carry_settings(MISSING, [SCOPED]) == (MISSING, [])


def test_carry_takes_thoughtspot_values_including_an_absent_one():
    # ThoughtSpot's settings win as an unsupplied property's do: a matched filter whose
    # ThoughtSpot twin has no scope loses one it carried
    assert carry_settings([SCOPED], [F]) == ([F], ["apply_on_tables"])


# --- probe4 A and A3: the source changes a filter ThoughtSpot scoped -----------------------

@pytest.mark.parametrize("mode", ("b", "c"))
@pytest.mark.parametrize("setting,value", [("apply_on_tables", ["ORDERS"]),
                                           ("is_single_value", True)])
def test_b_and_c_carry_thoughtspot_settings_onto_the_source_change(mode, setting, value):
    merged, report, _ = _merge(mode, [dict(F, **{setting: value})], [WIDER])
    assert _filters(merged) == [dict(WIDER, **{setting: value})]
    row = _filters_row(report)
    assert row.result == _filters(merged) and row.needs_decision
    assert setting in row.why and "carried over" in row.why
    # ThoughtSpot set a setting since the last sync, so it no longer "holds" the base
    assert "still holds" not in row.why


def test_mode_a_clears_thoughtspot_settings_with_confirm_clear():
    merged, report, _ = _merge("a", [SCOPED], [WIDER], confirm_clear=True)
    assert _filters(merged) == [WIDER]
    row = _filters_row(report)
    assert row.needs_decision and "apply_on_tables" in row.why and "cleared" in row.why


def test_mode_a_keeps_and_lists_thoughtspot_settings_without_confirm_clear():
    merged, report, _ = _merge("a", [SCOPED], [WIDER])
    assert _filters(merged) == [dict(WIDER, apply_on_tables=["ORDERS"])]
    row = _filters_row(report)
    assert row.needs_decision and "apply_on_tables" in row.why and "confirm" in row.why


# --- probe4 A2: the source left the list alone ---------------------------------------------

def test_a2_mode_a_clears_a_scope_on_an_unchanged_list_with_confirm_clear():
    merged, report, _ = _merge("a", [SCOPED], [F], confirm_clear=True)
    assert _filters(merged) == [F]
    row = _filters_row(report)
    assert row.result == [F] and row.needs_decision and row.origin == "source"


def test_a2_mode_a_lists_a_scope_on_an_unchanged_list_without_confirm_clear():
    merged, report, _ = _merge("a", [SCOPED], [F])
    assert _filters(merged) == [SCOPED]
    row = _filters_row(report)
    assert row.result == [SCOPED] and row.needs_decision and "confirm" in row.why


@pytest.mark.parametrize("mode", ("b", "c"))
def test_a2_b_and_c_keep_a_scope_on_an_unchanged_list_with_no_row(mode):
    merged, report, _ = _merge(mode, [SCOPED], [F], confirm_clear=True)
    assert _filters(merged) == [SCOPED]
    assert report.rows == []


# --- probe5: the Metric View drops the filter ThoughtSpot scoped or edited -----------------

@pytest.mark.parametrize("mode", ("a", "b", "c"))
def test_probe5_a_dropped_filter_thoughtspot_scoped_is_cleared_as_a_decision(mode):
    merged, report, _ = _merge(mode, [SCOPED], None, formula=False, confirm_clear=True)
    assert _filters(merged) is MISSING
    row = _filters_row(report)
    assert row.result is MISSING and row.needs_decision
    # the scope is ThoughtSpot's change, so ThoughtSpot did not "keep" the last-synced list
    assert "kept" not in row.why and "apply_on_tables" in row.why


@pytest.mark.parametrize("mode,kept", [("a", False), ("b", True), ("c", True)])
def test_probe5_a_dropped_filter_thoughtspot_edited_is_kept_in_b_and_c(mode, kept):
    edited = [dict(F, values=["true", "unknown"])]
    merged, report, _ = _merge(mode, edited, None, formula=False, confirm_clear=True)
    row = _filters_row(report)
    if kept:
        assert _filters(merged) == edited and not row.needs_decision
    else:
        assert _filters(merged) is MISSING and row.needs_decision


# --- overrides -----------------------------------------------------------------------------

def test_an_override_taking_the_source_list_keeps_thoughtspot_settings_in_c():
    # ThoughtSpot scoped the filter and changed its values, so mode c keeps its list; taking
    # the source's list instead still carries the scope, as in a merge without the override
    current = [dict(SCOPED, values=["true", "unknown"])]
    overrides = [{"item_key": "model", "property": "filters", "take": "proposed"}]
    merged, report, _ = _merge("c", current, [WIDER], overrides=overrides)
    assert _filters(merged) == [dict(WIDER, apply_on_tables=["ORDERS"])]
    assert _filters_row(report).result == _filters(merged)
