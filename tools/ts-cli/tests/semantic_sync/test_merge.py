"""Item merge: matching, add/keep/remove per mode, the id rewrite, overrides and the
collision check (design: Part 3 "The merge engine", "Master modes"; plan Review Focus 1,
3, 4 and 5). The base is the source's last proposed bundle (formula ids already in the
ids ThoughtSpot holds); current is a ThoughtSpot export. Fixtures are synthetic."""
import copy
import json

import pytest
from ts_cli.semantic_sync.bundle import (
    Bundle,
    build_bundle,
    bundle_from_export,
    bundle_from_tml,
    get_path,
    set_path,
)
from ts_cli.semantic_sync.merge import MergeError, merge_bundles, rewrite_formula_ids
from ts_cli.semantic_sync.missing import MISSING
from ts_cli.semantic_sync.supplies import ITEM_PROPERTIES, SUPPLIES

from tests.semantic_sync.fixtures import MODEL_GUID, export_items, model_doc, table_doc

SOURCE = "databricks"
MODES = ("a", "b", "c")
AMOUNT = "column:ORDERS::AMOUNT"
ORDER_COUNT = "formula:formula_Order Count"

DISCOUNT = {"name": "Discount", "column_id": "ORDERS::DISCOUNT",
            "properties": {"column_type": "MEASURE", "aggregation": "SUM"}}
MARGIN_FORMULA = {"id": "formula_Margin %", "name": "Margin %",
                  "expr": "sum ( [ORDERS::PROFIT] ) / sum ( [ORDERS::AMOUNT] )"}
MARGIN_COLUMN = {"name": "Margin %", "formula_id": "formula_Margin %",
                 "properties": {"column_type": "MEASURE"}}


# --- builders ---------------------------------------------------------------------------

def _current(doc=None, instructions=None) -> Bundle:
    doc = model_doc() if doc is None else doc
    return bundle_from_export(export_items(doc, (table_doc("ORDERS"), table_doc("CUSTOMERS"))),
                              instructions)


def _source(doc=None) -> Bundle:
    """A proposed or base bundle: build-model output, which carries no guid."""
    return bundle_from_tml(model_doc(guid=None) if doc is None else doc)


def _edit(doc, column_name, path, value):
    for column in doc["model"]["columns"]:
        if column["name"] == column_name:
            set_path(column, path, value)
            return doc
    raise KeyError(column_name)


def _drop_column(doc, column_name):
    doc["model"]["columns"] = [c for c in doc["model"]["columns"] if c["name"] != column_name]
    return doc


def _with_formula(doc, formula, column):
    doc["model"]["formulas"].append(copy.deepcopy(formula))
    if column is not None:
        doc["model"]["columns"].append(copy.deepcopy(column))
    return doc


def _formula_doc(formulas, *, guid=MODEL_GUID):
    """A Model whose formulas are each surfaced by one MEASURE column of the same name."""
    columns = [{"name": "Order Id", "column_id": "ORDERS::ORDER_ID",
                "properties": {"column_type": "ATTRIBUTE"}}]
    columns += [{"name": f["name"], "formula_id": f["id"],
                 "properties": {"column_type": "MEASURE"}} for f in formulas]
    return model_doc(columns=columns, formulas=formulas, guid=guid)


def col(bundle, column_id):
    for column in bundle.model["model"]["columns"]:
        if column.get("column_id") == column_id:
            return column
    return None


def formula_named(bundle, name):
    for formula in bundle.model["model"].get("formulas") or []:
        if formula.get("name") == name:
            return formula
    return None


def formula_by_id(bundle, fid):
    for formula in bundle.model["model"].get("formulas") or []:
        if formula.get("id") == fid:
            return formula
    return None


def current_fqn(table):
    return next(t["fqn"] for t in model_doc()["model"]["model_tables"] if t["name"] == table)


def _row(report, item_key, prop):
    rows = [r for r in report.rows if r.item_key == item_key and r.property == prop]
    assert len(rows) <= 1
    return rows[0] if rows else None


# --- the brief's named tests -------------------------------------------------------------

def test_ai_context_ts_formula_and_edited_description_survive():
    # current: ai_context on AMOUNT, TS-only formula "Margin %", and a description written in
    # ThoughtSpot on a column the source leaves blank (no opinion in mode b)
    current_doc = _with_formula(model_doc(), MARGIN_FORMULA, MARGIN_COLUMN)
    _edit(current_doc, "Amount", "properties.ai_context", "ctx")
    _edit(current_doc, "Customer Name", "description", "Edited in TS")
    # proposed: MV adds column DISCOUNT; changes nothing else
    proposed_doc = model_doc(guid=None)
    proposed_doc["model"]["columns"].append(copy.deepcopy(DISCOUNT))
    P, C, B = _source(proposed_doc), _current(current_doc), _source()

    merged, report, _ = merge_bundles(proposed=P, current=C, base=B, mode="b", source=SOURCE)

    assert get_path(col(merged, "ORDERS::AMOUNT"), "properties.ai_context") == "ctx"
    assert formula_named(merged, "Margin %") is not None
    assert col(merged, "ORDERS::DISCOUNT") is not None
    assert col(merged, "CUSTOMERS::NAME")["description"] == "Edited in TS"
    assert {(r.item_key, r.property, r.origin) for r in report.rows} == {
        ("column:ORDERS::DISCOUNT", "item", "source"),
        ("column:CUSTOMERS::NAME", "description", "thoughtspot"),
    }
    assert not [r for r in report.rows if r.needs_decision]
    assert report.removals == []


def _renamed_order_count_doc():
    """The MV renamed "Order Count" to "Orders" and changed its expression, so neither the
    id nor the expression matches what ThoughtSpot holds."""
    formula = {"id": "formula_Orders", "name": "Orders", "expr": "count ( [ORDERS::ORDER_ID] )"}
    doc = model_doc(guid=None, formulas=[formula])
    doc["model"]["columns"][3].update(name="Orders", formula_id="formula_Orders")
    return doc


def test_renamed_label_matches_by_source_identity():
    identity = {"source": SOURCE, "formulas": {"formula_Orders": "order_count"}, "columns": {}}
    merged, report, merged_identity = merge_bundles(
        proposed=_source(_renamed_order_count_doc()), current=_current(), base=_source(),
        mode="b", source=SOURCE, identity=identity,
        base_identity={"order_count": "formula_Order Count"})

    formulas = merged.model["model"]["formulas"]
    assert [f["id"] for f in formulas] == ["formula_Order Count"]
    assert formulas[0]["name"] == "Orders"
    assert formulas[0]["expr"] == "count ( [ORDERS::ORDER_ID] )"
    surfacing = [c for c in merged.model["model"]["columns"] if "formula_id" in c]
    assert [(c["name"], c["formula_id"]) for c in surfacing] == [("Orders", "formula_Order Count")]
    assert merged_identity == {"order_count": "formula_Order Count"}
    assert report.removals == []
    assert _row(report, ORDER_COUNT, "name").result == "Orders"


def test_without_identity_a_renamed_and_edited_formula_is_added_and_flagged():
    # spec risk 2: neither id nor expression matches, so it reads as an addition plus a
    # removal from the source (kept and flagged in mode b)
    merged, report, merged_identity = merge_bundles(
        proposed=_source(_renamed_order_count_doc()), current=_current(), base=_source(),
        mode="b", source=SOURCE)

    assert {f["id"] for f in merged.model["model"]["formulas"]} == {
        "formula_Order Count", "formula_Orders"}
    assert _row(report, "formula:formula_Orders", "item").origin == "source"
    removed = _row(report, ORDER_COUNT, "item")
    assert removed.needs_decision and removed.result == "present"
    assert merged_identity == {}


def test_proposed_id_refs_rewritten_to_current_ids():
    # Review Focus 1. ThoughtSpot holds the formula as formula_Revenue; the source renamed
    # its label, so its id is formula_Net Revenue and two formulas reference it by that id.
    current = _current(_formula_doc([
        {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Avg Revenue", "name": "Avg Revenue",
         "expr": "[formula_Revenue] / unique count ( [ORDERS::ORDER_ID] )"},
    ]))
    proposed = _source(_formula_doc([
        {"id": "formula_Net Revenue", "name": "Net Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Avg Revenue", "name": "Avg Revenue",
         "expr": "[formula_Net Revenue] / unique count ( [ORDERS::ORDER_ID] )"},
        {"id": "formula_Revenue Share", "name": "Revenue Share",
         "expr": "[formula_Net Revenue] / 100"},
    ], guid=None))

    merged, report, _ = merge_bundles(proposed=proposed, current=current, base=None,
                                      mode="b", source=SOURCE)

    assert formula_by_id(merged, "formula_Revenue")["name"] == "Net Revenue"
    assert formula_by_id(merged, "formula_Avg Revenue")["expr"] == (
        "[formula_Revenue] / unique count ( [ORDERS::ORDER_ID] )")
    assert formula_by_id(merged, "formula_Revenue Share")["expr"] == "[formula_Revenue] / 100"
    assert "formula_Net Revenue" not in repr(merged.model)
    # the rewritten reference equals ThoughtSpot's expression, so it is no change
    assert _row(report, "formula:formula_Avg Revenue", "expr") is None
    assert report.errors == []
    # with no base, an item not in ThoughtSpot may have been deleted there
    assert _row(report, "formula:formula_Revenue Share", "item").origin == "unknown origin"


def test_expr_match_reads_references_to_formulas_already_matched():
    # Both formulas were renamed in the source; the second references the first, so its
    # expression only equals ThoughtSpot's once that reference reads as ThoughtSpot's id.
    current = _current(_formula_doc([
        {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Avg", "name": "Avg", "expr": "[formula_Revenue] / 2"},
    ]))
    proposed = _source(_formula_doc([
        {"id": "formula_Net Revenue", "name": "Net Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Average", "name": "Average", "expr": "[formula_Net Revenue] / 2"},
    ], guid=None))
    merged, _, _ = merge_bundles(proposed=proposed, current=current, base=None, mode="b",
                                 source=SOURCE)
    assert [(f["id"], f["name"]) for f in merged.model["model"]["formulas"]] == [
        ("formula_Revenue", "Net Revenue"), ("formula_Avg", "Average")]


@pytest.mark.parametrize("mode", MODES)
def test_ts_only_formula_removed_only_in_mode_a(mode):
    current = _current(_with_formula(model_doc(), MARGIN_FORMULA, MARGIN_COLUMN))
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=_source(),
                                      mode=mode, source=SOURCE)
    key = "formula:formula_Margin %"
    if mode == "a":
        assert formula_named(merged, "Margin %") is None
        assert all(c["name"] != "Margin %" for c in merged.model["model"]["columns"])
        assert report.removals == [key]
        row = _row(report, key, "item")
        assert row.needs_decision and row.result == "absent" and row.origin == "thoughtspot"
    else:
        assert formula_named(merged, "Margin %") is not None
        assert report.removals == []
        assert _row(report, key, "item") is None


@pytest.mark.parametrize("mode", MODES)
def test_item_deleted_in_ts_not_readded_in_b_and_c(mode):
    # Review Focus 4: in base and proposed, not in current
    current = _current(_drop_column(model_doc(), "Customer Name"))
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=_source(),
                                      mode=mode, source=SOURCE)
    row = _row(report, "column:CUSTOMERS::NAME", "item")
    assert row.needs_decision and row.origin == "thoughtspot"
    assert (row.base, row.current, row.proposed) == ("present", "absent", "present")
    if mode == "a":
        assert col(merged, "CUSTOMERS::NAME") is not None and row.result == "present"
    else:
        assert col(merged, "CUSTOMERS::NAME") is None and row.result == "absent"
    assert report.removals == []


# --- final review I2: no base, an item not in ThoughtSpot -------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_without_a_base_an_item_not_in_ts_needs_a_decision_in_every_mode(mode):
    # new in the source, or deleted in ThoughtSpot (i.e. hidden for privacy): without a
    # base the two cannot be told apart, so the item is added and the user decides
    current = _current(_drop_column(model_doc(), "Customer Name"))
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=None,
                                      mode=mode, source=SOURCE)
    row = _row(report, "column:CUSTOMERS::NAME", "item")
    assert row.needs_decision and row.origin == "unknown origin"
    assert row.base is MISSING and (row.current, row.proposed) == ("absent", "present")
    assert row.result == "present" and col(merged, "CUSTOMERS::NAME") is not None
    assert row in report.needs_decision()
    assert report.removals == []


@pytest.mark.parametrize("mode", MODES)
def test_without_a_base_take_current_keeps_an_item_deleted_in_ts_out(mode):
    # the remedy the docs give: an override on the item row with take: current
    current = _current(_drop_column(model_doc(), "Customer Name"))
    overrides = [{"item_key": "column:CUSTOMERS::NAME", "property": "item", "take": "current"}]
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=None,
                                      mode=mode, source=SOURCE, overrides=overrides)
    assert col(merged, "CUSTOMERS::NAME") is None
    row = _row(report, "column:CUSTOMERS::NAME", "item")
    assert row.result == "absent" and not row.needs_decision
    assert report.removals == []


def test_display_name_collision_raises():
    # Review Focus 3: the source renames Amount to a name a TS-only formula already uses
    # (ThoughtSpot names are case-insensitive)
    revenue = {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"}
    current = _current(_with_formula(model_doc(), revenue,
                                     {"name": "Revenue", "formula_id": "formula_Revenue"}))
    proposed = _source(_edit(model_doc(guid=None), "Amount", "name", "revenue"))
    with pytest.raises(MergeError) as err:
        merge_bundles(proposed=proposed, current=current, base=_source(), mode="b",
                      source=SOURCE)
    assert AMOUNT in str(err.value) and "formula:formula_Revenue" in str(err.value)


def test_expr_change_needs_decision():
    proposed = _source(model_doc(guid=None, formulas=[
        {"id": "formula_Order Count", "name": "Order Count",
         "expr": "count ( [ORDERS::ORDER_ID] )"}]))
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(), base=_source(),
                                      mode="b", source=SOURCE)
    row = _row(report, ORDER_COUNT, "expr")
    assert row.needs_decision and row.origin == "source"
    assert row.result == "count ( [ORDERS::ORDER_ID] )"
    assert formula_named(merged, "Order Count")["expr"] == "count ( [ORDERS::ORDER_ID] )"


def test_expr_change_kept_by_mode_c_still_needs_decision():
    proposed = _source(model_doc(guid=None, formulas=[
        {"id": "formula_Order Count", "name": "Order Count",
         "expr": "count ( [ORDERS::ORDER_ID] )"}]))
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(), base=None,
                                      mode="c", source=SOURCE)
    row = _row(report, ORDER_COUNT, "expr")
    assert row.needs_decision and row.result == "unique count ( [ORDERS::ORDER_ID] )"
    assert formula_named(merged, "Order Count")["expr"] == "unique count ( [ORDERS::ORDER_ID] )"


def test_override_take_current_wins():
    current = _current(_edit(model_doc(), "Amount", "description", "Edited in TS"))
    overrides = [{"item_key": AMOUNT, "property": "description", "take": "current"}]
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=None,
                                      mode="b", source=SOURCE, overrides=overrides)
    assert col(merged, "ORDERS::AMOUNT")["description"] == "Edited in TS"
    row = _row(report, AMOUNT, "description")
    assert row.result == "Edited in TS" and not row.needs_decision
    assert "current" in row.why


def test_override_naming_an_unknown_row_raises():
    overrides = [{"item_key": AMOUNT, "property": "properties.ai_context", "take": "current"}]
    with pytest.raises(MergeError, match="ORDERS::AMOUNT"):
        merge_bundles(proposed=_source(), current=_current(), base=None, mode="b",
                      source=SOURCE, overrides=overrides)


def test_override_with_a_bad_take_raises():
    current = _current(_edit(model_doc(), "Amount", "description", "Edited in TS"))
    overrides = [{"item_key": AMOUNT, "property": "description", "take": "base"}]
    with pytest.raises(MergeError, match="take"):
        merge_bundles(proposed=_source(), current=current, base=None, mode="b",
                      source=SOURCE, overrides=overrides)


def test_override_on_an_item_row_readds_an_item_deleted_in_ts():
    current = _current(_drop_column(model_doc(), "Customer Name"))
    overrides = [{"item_key": "column:CUSTOMERS::NAME", "property": "item", "take": "proposed"}]
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=_source(),
                                      mode="b", source=SOURCE, overrides=overrides)
    assert col(merged, "CUSTOMERS::NAME")["name"] == "Customer Name"
    row = _row(report, "column:CUSTOMERS::NAME", "item")
    assert row.result == "present" and not row.needs_decision


def test_mode_a_unsupplied_kept_without_confirm_clear():
    current = _current(_edit(model_doc(), "Amount", "properties.ai_context", "ctx"),
                       ["Use the fiscal calendar."])
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=_source(),
                                      mode="a", source=SOURCE)
    assert get_path(col(merged, "ORDERS::AMOUNT"), "properties.ai_context") == "ctx"
    assert merged.instructions == ["Use the fiscal calendar."]
    row = _row(report, AMOUNT, "properties.ai_context")
    assert row.why == "mode a clears this after confirmation"
    assert row.needs_decision and row.result == row.current

    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=_source(),
                                      mode="a", source=SOURCE, confirm_clear=True)
    assert get_path(col(merged, "ORDERS::AMOUNT"), "properties.ai_context") is MISSING
    assert _row(report, AMOUNT, "properties.ai_context").result is MISSING
    # Spotter instructions are carried in every mode, confirmed clears included (should-fix 4)
    assert merged.instructions == ["Use the fiscal calendar."]


def test_mode_a_confirmed_keeps_join_progressive_and_the_spotter_setting():
    # Databricks' build sets join_progressive (review finding I4), so mode a keeps it; the
    # Spotter setting is never merged (task 9b), and keys outside the items stay as exported
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(),
                                      base=_source(), mode="a", source=SOURCE,
                                      confirm_clear=True)
    assert merged.model["model"]["properties"] == model_doc()["model"]["properties"]
    assert [r for r in report.rows if r.item_key == "model"] == []


# PR #804 re-review, item 5: the docs say mode a compares what Databricks supplies plus
# ai_context, hidden, format and index type, and keeps every other property with no row.
# These pin the list the docs give to supplies.py, and the claim to the merge.

def test_the_compared_properties_databricks_does_not_supply_are_the_four_documented():
    unsupplied = {kind: set(ITEM_PROPERTIES[kind]) - SUPPLIES[SOURCE][kind]
                  for kind in ("column", "formula", "join", "model")}
    assert unsupplied == {
        "column": {"properties.ai_context", "properties.is_hidden",
                   "properties.format_pattern", "properties.index_type"},
        "formula": {"properties.ai_context", "properties.is_hidden",
                    "properties.format_pattern"},
        "join": set(), "model": set()}


def test_mode_a_keeps_every_property_it_does_not_compare_with_no_row():
    current = model_doc()
    column = next(c for c in current["model"]["columns"]
                  if c.get("column_id") == "ORDERS::AMOUNT")
    column["properties"].update(
        calendar="fiscal", geo_config={"latitude": True}, custom_order=["b", "a"],
        ai_context="Net of returns", is_hidden=True, format_pattern="#,##0",
        index_type="DONT_INDEX")
    current["model"]["parameters"] = [{"name": "Rate", "data_type": "INT64",
                                       "default_value": "1"}]
    current["model"]["properties"].update(is_bypass_rls=True, spotiq_preference="EXCLUDE")
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(current),
                                      base=_source(), mode="a", source=SOURCE,
                                      confirm_clear=True)
    kept = col(merged, "ORDERS::AMOUNT")["properties"]
    assert (kept["calendar"], kept["geo_config"], kept["custom_order"]) == (
        "fiscal", {"latitude": True}, ["b", "a"])
    assert not {"ai_context", "is_hidden", "format_pattern", "index_type"} & set(kept)
    assert {r.property for r in report.rows if r.item_key == AMOUNT} == {
        "properties.ai_context", "properties.is_hidden", "properties.format_pattern",
        "properties.index_type"}
    model = merged.model["model"]
    assert model["parameters"] == current["model"]["parameters"]
    assert model["properties"]["is_bypass_rls"] is True
    assert model["properties"]["spotiq_preference"] == "EXCLUDE"
    assert [r for r in report.rows if r.item_key == "model"] == []


def test_model_description_from_source_and_other_model_keys_from_current():
    proposed_doc = model_doc(guid=None, description="Sales, from the Metric View")
    proposed_doc["model"]["name"] = "ACME_SALES_V2"
    proposed_doc["model"]["properties"]["is_bypass_rls"] = True
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc), current=_current(),
                                      base=_source(), mode="b", source=SOURCE)
    model = merged.model["model"]
    assert model["description"] == "Sales, from the Metric View"
    assert model["name"] == "ACME_SALES"
    assert model["properties"] == model_doc()["model"]["properties"]
    assert _row(report, "model", "description").origin == "source"


def test_mode_a_clearing_an_explicit_default_is_no_change():
    doc = _edit(model_doc(), "Amount", "properties.index_type", "DEFAULT")
    _edit(doc, "Amount", "properties.is_hidden", False)
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(doc),
                                      base=_source(), mode="a", source=SOURCE,
                                      confirm_clear=True)
    assert _row(report, AMOUNT, "properties.index_type") is None
    assert _row(report, AMOUNT, "properties.is_hidden") is None
    assert get_path(col(merged, "ORDERS::AMOUNT"), "properties.index_type") == "DEFAULT"


def test_first_resync_overwrites_listed_with_ts_text():
    # Review Focus 5: no base, mode b; the source's description overwrites ThoughtSpot's
    current = _current(_edit(model_doc(), "Amount", "description", "Edited in TS"))
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=None,
                                      mode="b", source=SOURCE)
    assert col(merged, "ORDERS::AMOUNT")["description"] == "Order amount in USD"
    decisions = [r for r in report.rows if r.needs_decision]
    assert [(r.item_key, r.property, r.current, r.origin) for r in decisions] == [
        (AMOUNT, "description", "Edited in TS", "unknown origin")]
    assert report.to_json()["needs_decision"][0]["current"] == "Edited in TS"
    assert report.has_base is False


def test_merged_keeps_current_guid():
    proposed = _source(model_doc(guid="00000000-0000-4000-8000-00000000ffff"))
    current = _current(instructions=["Use the fiscal calendar."])
    merged, _, _ = merge_bundles(proposed=proposed, current=current, base=None, mode="b",
                                 source=SOURCE)
    assert merged.guid == MODEL_GUID and merged.model["guid"] == MODEL_GUID
    assert merged.tables == current.tables
    assert merged.instructions == ["Use the fiscal calendar."]


# --- item rules not named in the brief -------------------------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_item_removed_from_source_flagged_in_b_and_c_removed_in_a(mode):
    proposed = _source(_drop_column(model_doc(guid=None), "Customer Name"))
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(), base=_source(),
                                      mode=mode, source=SOURCE)
    row = _row(report, "column:CUSTOMERS::NAME", "item")
    assert row.needs_decision and row.origin == "source"
    if mode == "a":
        assert col(merged, "CUSTOMERS::NAME") is None
        assert report.removals == ["column:CUSTOMERS::NAME"]
    else:
        assert col(merged, "CUSTOMERS::NAME") is not None
        assert report.removals == []


@pytest.mark.parametrize("mode", MODES)
def test_formula_column_kept_verbatim_in_every_mode(mode):
    # a second column surfacing one formula is ThoughtSpot-only by construction
    copy_column = {"name": "Orders (copy)", "formula_id": "formula_Order Count",
                   "description": " TS copy ", "properties": {"column_type": "MEASURE",
                                                              "ai_context": "ctx"}}
    doc = model_doc()
    doc["model"]["columns"].append(copy.deepcopy(copy_column))
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(doc),
                                      base=_source(), mode=mode, source=SOURCE,
                                      confirm_clear=True)
    assert merged.model["model"]["columns"][-1] == copy_column
    assert not [r for r in report.rows if r.item_key.startswith("formula_column:")]
    assert report.removals == []


def test_formula_column_goes_with_its_removed_formula():
    copy_column = {"name": "Margin (copy)", "formula_id": "formula_Margin %"}
    doc = _with_formula(model_doc(), MARGIN_FORMULA, MARGIN_COLUMN)
    doc["model"]["columns"].append(copy.deepcopy(copy_column))
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(doc),
                                      base=_source(), mode="a", source=SOURCE)
    assert all("Margin" not in c["name"] for c in merged.model["model"]["columns"])
    assert report.removals == ["formula:formula_Margin %",
                               "formula_column:formula_Margin %:Margin (copy)"]
    assert _row(report, "formula_column:formula_Margin %:Margin (copy)", "item").needs_decision


def test_same_id_wins_over_an_expression_match():
    # Gross now has the expression ThoughtSpot's Net holds; matching by expression first
    # would hand Gross's id to Net's formula
    current = _current(_formula_doc([
        {"id": "formula_Gross", "name": "Gross", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Net", "name": "Net", "expr": "sum ( [ORDERS::NET] )"},
    ]))
    proposed = _source(_formula_doc([
        {"id": "formula_Gross", "name": "Gross", "expr": "sum ( [ORDERS::NET] )"},
        {"id": "formula_Net", "name": "Net", "expr": "sum ( [ORDERS::NET] ) - 1"},
    ], guid=None))
    merged, report, _ = merge_bundles(proposed=proposed, current=current, base=None,
                                      mode="b", source=SOURCE)
    assert [(f["id"], f["name"]) for f in merged.model["model"]["formulas"]] == [
        ("formula_Gross", "Gross"), ("formula_Net", "Net")]
    assert {r.item_key for r in report.rows} == {"formula:formula_Gross", "formula:formula_Net"}


def test_new_formula_whose_id_is_taken_gets_a_fresh_id():
    # The source renamed "Revenue" to "Sales" (identity keeps it on formula_Revenue) and
    # added a new formula titled "Revenue", whose id is now taken.
    base = _source(_formula_doc([
        {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"}],
        guid=None))
    current = _current(_formula_doc([
        {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"}]))
    proposed = _source(_formula_doc([
        {"id": "formula_Sales", "name": "Sales", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::NET] )"},
    ], guid=None))
    identity = {"source": SOURCE, "formulas": {"formula_Sales": "revenue",
                                               "formula_Revenue": "net_revenue"}}
    merged, _, merged_identity = merge_bundles(
        proposed=proposed, current=current, base=base, mode="b", source=SOURCE,
        identity=identity, base_identity={"revenue": "formula_Revenue"})
    assert formula_by_id(merged, "formula_Revenue")["name"] == "Sales"
    fresh = merged_identity["net_revenue"]
    assert fresh not in ("formula_Revenue", "formula_Sales")
    assert formula_by_id(merged, fresh)["expr"] == "sum ( [ORDERS::NET] )"
    assert merged_identity["revenue"] == "formula_Revenue"


def test_dangling_formula_reference_is_reported():
    # Revenue was deleted in ThoughtSpot and is not re-added in b, but a new source formula
    # references it
    revenue = {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"}
    share = {"id": "formula_Share", "name": "Share", "expr": "[formula_Revenue] / 100"}
    base = _source(_formula_doc([revenue], guid=None))
    current = _current(_formula_doc([]))
    proposed = _source(_formula_doc([revenue, share], guid=None))
    _, report, _ = merge_bundles(proposed=proposed, current=current, base=base, mode="b",
                                 source=SOURCE)
    assert len(report.errors) == 1
    assert "Share" in report.errors[0] and "formula_Revenue" in report.errors[0]


# --- properties -------------------------------------------------------------------------

def test_expr_formatting_difference_is_no_change():
    # Review Focus 2: the server re-spaces expressions on import
    proposed = _source(model_doc(guid=None, formulas=[
        {"id": "formula_Order Count", "name": "Order Count",
         "expr": "unique count (  [ORDERS::ORDER_ID]  )"}]))
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(), base=_source(),
                                      mode="b", source=SOURCE)
    assert report.rows == []
    assert formula_named(merged, "Order Count")["expr"] == "unique count ( [ORDERS::ORDER_ID] )"


def test_defaults_left_out_of_the_export_are_no_change():
    # Review Focus 2: ThoughtSpot's export leaves out a measure's aggregation at SUM
    current = _current(_edit(model_doc(), "Amount", "properties.aggregation", MISSING))
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=_source(),
                                      mode="b", source=SOURCE)
    assert report.rows == []
    assert get_path(col(merged, "ORDERS::AMOUNT"), "properties.aggregation") is MISSING


def test_unchanged_rerun_reports_nothing():
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(), base=_source(),
                                      mode="b", source=SOURCE)
    assert report.rows == [] and report.removals == [] and report.errors == []
    assert merged.model["model"] == model_doc()["model"]


@pytest.mark.parametrize("mode", ("b", "c"))
def test_unsupplied_values_written_exactly_as_exported(mode):
    lines = ["  Indented line", "", "Last line "]
    doc = _edit(model_doc(), "Amount", "properties.ai_context", " ctx ")
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(doc, lines),
                                      base=_source(), mode=mode, source=SOURCE)
    assert merged.instructions == lines
    assert get_path(col(merged, "ORDERS::AMOUNT"), "properties.ai_context") == " ctx "
    assert report.rows == []


def test_ts_edit_to_supplied_description_is_overwritten_and_flagged_in_b():
    # with a base the source left the description unchanged, ThoughtSpot edited it: mode b
    # takes the source's value and the report flags the overwrite as ThoughtSpot's change
    current = _current(_edit(model_doc(), "Amount", "description", "Edited in TS"))
    merged, report, _ = merge_bundles(proposed=_source(), current=current, base=_source(),
                                      mode="b", source=SOURCE)
    assert col(merged, "ORDERS::AMOUNT")["description"] == "Order amount in USD"
    row = _row(report, AMOUNT, "description")
    assert row.origin == "thoughtspot" and row.needs_decision


def test_column_type_resolved_first_for_aggregation():
    # The source turns Amount from a measure into an attribute and drops aggregation;
    # ThoughtSpot holds aggregation SUM explicitly. Judged as the merged ATTRIBUTE (no
    # default), that SUM is a ThoughtSpot value the source lacks, so it is reported.
    base_doc = _edit(model_doc(guid=None), "Amount", "properties.aggregation", MISSING)
    proposed_doc = _edit(copy.deepcopy(base_doc), "Amount", "properties.column_type",
                         "ATTRIBUTE")
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc), current=_current(),
                                      base=_source(base_doc), mode="b", source=SOURCE)
    assert get_path(col(merged, "ORDERS::AMOUNT"), "properties.column_type") == "ATTRIBUTE"
    row = _row(report, AMOUNT, "properties.aggregation")
    assert row is not None and row.origin == "thoughtspot" and row.result == "SUM"


def test_column_only_property_on_unsurfaced_formula_is_skipped_with_a_row():
    # ThoughtSpot holds the formula with no surfacing column; the source surfaces it with a
    # description, which only a columns[] entry can hold
    helper = {"id": "formula_Helper", "name": "Helper", "expr": "[ORDERS::AMOUNT] > 100",
              "properties": {"column_type": "ATTRIBUTE"}}
    current = _current(_with_formula(model_doc(), helper, None))
    proposed_doc = _with_formula(model_doc(guid=None), helper,
                                 {"name": "Helper", "formula_id": "formula_Helper",
                                  "description": "Helper flag",
                                  "properties": {"column_type": "ATTRIBUTE"}})
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc), current=current,
                                      base=None, mode="b", source=SOURCE)
    assert formula_by_id(merged, "formula_Helper") == helper
    row = _row(report, "formula:formula_Helper", "description")
    assert row.result is MISSING and not row.needs_decision
    assert "no column" in row.why


def test_join_change_resolved_and_new_join_added():
    joins = copy.deepcopy(model_doc()["model"]["model_tables"][0]["joins"])
    joins[0]["type"] = "LEFT_OUTER"
    joins.append({"with": "PRODUCTS", "on": "[ORDERS::PRODUCT_ID] = [PRODUCTS::PRODUCT_ID]",
                  "type": "INNER", "cardinality": "MANY_TO_ONE"})
    proposed_doc = model_doc(guid=None, joins=joins)
    proposed_doc["model"]["model_tables"].append({"name": "PRODUCTS"})
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc), current=_current(),
                                      base=_source(), mode="b", source=SOURCE)
    tables = merged.model["model"]["model_tables"]
    assert [t["name"] for t in tables] == ["ORDERS", "CUSTOMERS", "PRODUCTS"]
    assert [(j["with"], j["type"]) for j in tables[0]["joins"]] == [
        ("CUSTOMERS", "LEFT_OUTER"), ("PRODUCTS", "INNER")]
    assert tables[0]["fqn"] == current_fqn("ORDERS")
    assert _row(report, "join:ORDERS->CUSTOMERS", "type").result == "LEFT_OUTER"
    assert _row(report, "join:ORDERS->PRODUCTS", "item").result == "present"


@pytest.mark.parametrize("mode", MODES)
def test_table_deleted_in_ts_is_re_added_only_in_mode_a(mode):
    # ThoughtSpot removed CUSTOMERS from the Model: its table, column and join
    current_doc = _drop_column(model_doc(joins=[]), "Customer Name")
    current_doc["model"]["model_tables"].pop()
    merged, report, _ = merge_bundles(proposed=_source(), current=_current(current_doc),
                                      base=_source(), mode=mode, source=SOURCE)
    tables = [t["name"] for t in merged.model["model"]["model_tables"]]
    assert tables == (["ORDERS", "CUSTOMERS"] if mode == "a" else ["ORDERS"])
    assert _row(report, "join:ORDERS->CUSTOMERS", "item").needs_decision


def test_unknown_mode_or_source_raises():
    with pytest.raises(MergeError, match="mode"):
        merge_bundles(proposed=_source(), current=_current(), base=None, mode="d",
                      source=SOURCE)
    with pytest.raises(MergeError, match="databricks"):
        merge_bundles(proposed=_source(), current=_current(), base=None, mode="b",
                      source="looker")


# --- rewrite_formula_ids ----------------------------------------------------------------

def test_rewrite_formula_ids_is_pure_and_simultaneous():
    doc = _formula_doc([
        {"id": "formula_A", "name": "A", "expr": "sum ( [ORDERS::AMOUNT] )"},
        {"id": "formula_B", "name": "B", "expr": "[formula_A] + [formula_B2]"},
        {"id": "formula_B2", "name": "B2", "expr": "[formula_B] * 2"},
    ])
    before = copy.deepcopy(doc)
    out = rewrite_formula_ids(doc, {"formula_A": "formula_X", "formula_B": "formula_B2",
                                    "formula_B2": "formula_B"})
    assert doc == before
    model = out["model"]
    assert [f["id"] for f in model["formulas"]] == ["formula_X", "formula_B2", "formula_B"]
    assert [f["expr"] for f in model["formulas"]] == [
        "sum ( [ORDERS::AMOUNT] )", "[formula_X] + [formula_B]", "[formula_B2] * 2"]
    assert [c.get("formula_id") for c in model["columns"]] == [
        None, "formula_X", "formula_B2", "formula_B"]


def test_rewrite_formula_ids_reaches_join_conditions_and_leaves_columns_alone():
    doc = model_doc()
    doc["model"]["model_tables"][0]["joins"][0]["on"] = "[ORDERS::CUSTOMER_ID] = [formula_K]"
    out = rewrite_formula_ids(doc, {"formula_K": "formula_Key"})
    assert out["model"]["model_tables"][0]["joins"][0]["on"] == (
        "[ORDERS::CUSTOMER_ID] = [formula_Key]")
    assert out["model"]["columns"] == doc["model"]["columns"]


# --- fix round 1: Model filters (C1) ----------------------------------------------------

MV_FILTER = [{"column": ["MV Filter"], "oper": "in", "values": ["true"]}]


def _with_filter(doc, column_name="MV Filter", values=("true",)):
    """The Databricks build's filter: a formula, its column, and a Model filter on it."""
    doc["model"]["formulas"].append({"id": "formula_MV Filter", "name": column_name,
                                     "expr": "[ORDERS::STATUS] = 'OPEN'"})
    doc["model"]["columns"].append({"name": column_name, "formula_id": "formula_MV Filter",
                                    "properties": {"column_type": "ATTRIBUTE"}})
    doc["model"]["filters"] = [{"column": [column_name], "oper": "in", "values": list(values)}]
    return doc


def test_filter_added_by_the_source_is_merged_in_b_and_needs_decision():
    # review probe1 P1: the Metric View gained a filter since the last sync. ThoughtSpot
    # had none, so nothing of ThoughtSpot's is replaced, but a new filter changes every
    # number the Model returns: rule B makes every filters change a decision
    proposed_doc = _with_filter(model_doc(
        guid=None, description="Synthetic sales model MV Filter applied automatically."))
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc), current=_current(),
                                      base=_source(), mode="b", source=SOURCE)
    assert merged.model["model"]["filters"] == MV_FILTER
    row = _row(report, "model", "filters")
    assert row.origin == "source" and row.result == MV_FILTER and row.needs_decision
    assert row.current is MISSING
    assert {(r.item_key, r.property) for r in report.rows} == {
        ("formula:formula_MV Filter", "item"), ("model", "description"), ("model", "filters")}


@pytest.mark.parametrize("mode", MODES)
def test_filter_edited_in_ts_taken_from_the_source_in_a_and_b_kept_in_c(mode):
    current = _current(_with_filter(model_doc(), values=("true", "unknown")))
    merged, report, _ = merge_bundles(proposed=_source(_with_filter(model_doc(guid=None))),
                                      current=current,
                                      base=_source(_with_filter(model_doc(guid=None))),
                                      mode=mode, source=SOURCE)
    row = _row(report, "model", "filters")
    assert row.origin == "thoughtspot"
    if mode == "c":
        assert merged.model["model"]["filters"] == current.model["model"]["filters"]
        assert not row.needs_decision
    else:
        assert merged.model["model"]["filters"] == MV_FILTER
        assert row.needs_decision


def test_filter_c_takes_the_source_list_when_thoughtspot_has_none():
    current_doc = _with_filter(model_doc())
    del current_doc["model"]["filters"]
    merged, report, _ = merge_bundles(proposed=_source(_with_filter(model_doc(guid=None))),
                                      current=_current(current_doc), base=None, mode="c",
                                      source=SOURCE)
    assert merged.model["model"]["filters"] == MV_FILTER
    assert _row(report, "model", "filters").origin == "unknown origin"


def test_filter_value_and_entry_order_is_no_change():
    current_doc = _with_filter(model_doc(), values=("unknown", "true"))
    current_doc["model"]["filters"][0]["oper"] = "IN"
    proposed_doc = _with_filter(model_doc(guid=None), values=("true", "unknown"))
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc),
                                      current=_current(current_doc),
                                      base=_source(proposed_doc), mode="b", source=SOURCE)
    assert report.rows == []
    assert merged.model["model"]["filters"] == current_doc["model"]["filters"]


def test_filter_column_renamed_in_ts_is_renamed_back_with_its_filter_in_b():
    # review probe3: ThoughtSpot renamed the filter column; the source supplies both the
    # name and the filter, so mode b takes both and the filter still names its column
    source_doc = _with_filter(model_doc(guid=None))
    merged, report, _ = merge_bundles(
        proposed=_source(source_doc),
        current=_current(_with_filter(model_doc(), "Active Only")),
        base=_source(copy.deepcopy(source_doc)), mode="b", source=SOURCE)
    assert merged.model["model"]["filters"] == MV_FILTER
    assert formula_by_id(merged, "formula_MV Filter")["name"] == "MV Filter"
    assert _row(report, "formula:formula_MV Filter", "name").needs_decision
    assert _row(report, "model", "filters").needs_decision


def test_filter_naming_no_merged_column_raises():
    # probe3 again, with the name row overridden to keep ThoughtSpot's name: the filter
    # (from the source) would name a column the merged Model no longer has
    source_doc = _with_filter(model_doc(guid=None))
    overrides = [{"item_key": "formula:formula_MV Filter", "property": "name",
                  "take": "current"}]
    with pytest.raises(MergeError, match="MV Filter"):
        merge_bundles(proposed=_source(source_doc),
                      current=_current(_with_filter(model_doc(), "Active Only")),
                      base=_source(copy.deepcopy(source_doc)), mode="b", source=SOURCE,
                      overrides=overrides)


def test_filter_column_renamed_by_the_source_is_followed_in_c():
    # ThoughtSpot still holds the last-synced name and filter, so mode c takes the source's
    # rename of both and the filter keeps naming its column (review concern 1)
    base_doc = _with_filter(model_doc(guid=None))
    proposed_doc = _with_filter(model_doc(guid=None), "Open Orders")
    merged, report, _ = merge_bundles(
        proposed=_source(proposed_doc), current=_current(_with_filter(model_doc())),
        base=_source(base_doc), mode="c", source=SOURCE)
    assert merged.model["model"]["filters"] == [
        {"column": ["Open Orders"], "oper": "in", "values": ["true"]}]
    assert formula_by_id(merged, "formula_MV Filter")["name"] == "Open Orders"
    row = _row(report, "model", "filters")
    assert row.origin == "source" and row.needs_decision  # rule B


@pytest.mark.parametrize("mode,with_base,ts_edited,kept", [
    ("b", True, False, False),   # ThoughtSpot still holds the last-synced list: cleared
    ("b", True, True, True),     # ThoughtSpot changed it: kept
    ("b", False, False, True),   # no base: no opinion, kept
    ("a", True, True, False),    # mode a clears it
], ids=["b-base-last-synced", "b-base-ts-edited", "b-no-base", "a-base-ts-edited"])
def test_source_with_no_filters(mode, with_base, ts_edited, kept):
    current_doc = _with_filter(model_doc(), values=("true", "unknown") if ts_edited else
                               ("true",))
    if not ts_edited:  # the last-synced list, spelt differently
        current_doc["model"]["filters"][0]["oper"] = "IN"
    proposed_doc = _with_filter(model_doc(guid=None))
    del proposed_doc["model"]["filters"]
    base = _source(_with_filter(model_doc(guid=None))) if with_base else None
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc),
                                      current=_current(current_doc), base=base, mode=mode,
                                      source=SOURCE)
    row = _row(report, "model", "filters")
    if kept:
        assert merged.model["model"]["filters"] == current_doc["model"]["filters"]
        assert row.result == current_doc["model"]["filters"] and not row.needs_decision
    else:
        assert "filters" not in merged.model["model"]
        assert row.result is MISSING and row.needs_decision  # rule B: a cleared list too


# --- fix round 1: string literals (C2) --------------------------------------------------

def _count_if_doc(literal, *, guid=MODEL_GUID):
    return model_doc(guid=guid, formulas=[{
        "id": "formula_Order Count", "name": "Order Count",
        "expr": f"count_if ( [ORDERS::STATUS] = '{literal}' , [ORDERS::ORDER_ID] )"}])


@pytest.mark.parametrize("old,new", [("Open", "OPEN"), ("New  York", "New York")])
@pytest.mark.parametrize("with_base", (True, False), ids=("base", "no-base"))
def test_a_string_literal_change_needs_decision(old, new, with_base):
    # review probe1 P4: normalise_expr lowercases and re-spaces single-quoted text
    proposed = _source(_count_if_doc(new, guid=None))
    base = _source(_count_if_doc(old, guid=None)) if with_base else None
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(_count_if_doc(old)),
                                      base=base, mode="b", source=SOURCE)
    row = _row(report, ORDER_COUNT, "expr")
    assert row is not None and row.needs_decision
    assert formula_named(merged, "Order Count")["expr"] == (
        f"count_if ( [ORDERS::STATUS] = '{new}' , [ORDERS::ORDER_ID] )")


def test_a_literal_change_does_not_match_formulas_by_expression():
    current = _current(_formula_doc([{"id": "formula_Open", "name": "Open",
                                      "expr": "count_if ( [ORDERS::STATUS] = 'Open' , 1 )"}]))
    proposed = _source(_formula_doc([{"id": "formula_Opened", "name": "Opened",
                                      "expr": "count_if ( [ORDERS::STATUS] = 'OPEN' , 1 )"}],
                                    guid=None))
    merged, _, _ = merge_bundles(proposed=proposed, current=current, base=None, mode="b",
                                 source=SOURCE)
    assert {f["id"] for f in merged.model["model"]["formulas"]} == {
        "formula_Open", "formula_Opened"}


# --- fix round 1: no base, only in ThoughtSpot (I1) -------------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_without_a_base_an_item_only_in_ts_is_flagged_and_kept_in_b_and_c(mode):
    # review probe1 P2: the source renamed and edited "Order Count"; nothing matches it
    merged, report, _ = merge_bundles(proposed=_source(_renamed_order_count_doc()),
                                      current=_current(), base=None, mode=mode,
                                      source=SOURCE)
    row = _row(report, ORDER_COUNT, "item")
    assert row.needs_decision and row.origin == "unknown origin"
    assert row.base is MISSING and (row.current, row.proposed) == ("present", "absent")
    if mode == "a":
        assert row.result == "absent" and formula_by_id(merged, "formula_Order Count") is None
    else:
        assert row.result == "present" and "not in the source" in row.why
        assert formula_by_id(merged, "formula_Order Count") is not None
    assert _row(report, "formula:formula_Orders", "item").result == "present"


# --- fix round 1: no expression matching with a base (I2) -------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_with_a_base_a_new_formula_is_never_matched_by_expression(mode):
    # review probe1 P3: ThoughtSpot's own "Total Amount" has the expression of the
    # source's new "Gross"; they are two formulas, not a rename
    total = {"id": "formula_Total Amount", "name": "Total Amount",
             "expr": "sum ( [ORDERS::AMOUNT] )"}
    gross = {"id": "formula_Gross", "name": "Gross", "expr": "sum ( [ORDERS::AMOUNT] )"}
    current = _current(_with_formula(model_doc(), total, {
        "name": "Total Amount", "formula_id": "formula_Total Amount",
        "properties": {"column_type": "MEASURE"}}))
    proposed = _source(_with_formula(model_doc(guid=None), gross, {
        "name": "Gross", "formula_id": "formula_Gross", "description": "Gross sales",
        "properties": {"column_type": "MEASURE"}}))
    identity = {"source": SOURCE, "formulas": {"formula_Order Count": "order_count",
                                               "formula_Gross": "gross"}}
    merged, report, merged_identity = merge_bundles(
        proposed=proposed, current=current, base=_source(), mode=mode, source=SOURCE,
        identity=identity, base_identity={"order_count": "formula_Order Count"})
    assert formula_by_id(merged, "formula_Gross")["name"] == "Gross"
    assert merged_identity == {"order_count": "formula_Order Count", "gross": "formula_Gross"}
    added = _row(report, "formula:formula_Gross", "item")
    assert added.origin == "source" and added.result == "present"
    kept = formula_by_id(merged, "formula_Total Amount")
    assert (kept is None) == (mode == "a")
    if kept is not None:
        assert kept["name"] == "Total Amount"


# --- fix round 1: tables nothing uses (I3) ----------------------------------------------

def _without_customers(doc):
    doc = _drop_column(doc, "Customer Name")
    doc["model"]["model_tables"] = [t for t in doc["model"]["model_tables"]
                                    if t["name"] != "CUSTOMERS"]
    doc["model"]["model_tables"][0].pop("joins", None)
    return doc


@pytest.mark.parametrize("mode", MODES)
def test_mode_a_drops_a_table_nothing_uses(mode):
    # review probe2 P6: the source dropped CUSTOMERS, its column and its join
    merged, report, _ = merge_bundles(proposed=_source(_without_customers(model_doc(guid=None))),
                                      current=_current(), base=_source(), mode=mode,
                                      source=SOURCE, confirm_clear=True)
    tables = [t["name"] for t in merged.model["model"]["model_tables"]]
    row = _row(report, "table:CUSTOMERS", "item")
    if mode == "a":
        assert tables == ["ORDERS"]
        assert report.removals == ["column:CUSTOMERS::NAME", "join:ORDERS->CUSTOMERS",
                                   "table:CUSTOMERS"]
        assert (row.base, row.current, row.proposed, row.result) == (
            "present", "present", "absent", "absent")
        assert row.origin == "source"
    else:
        assert tables == ["ORDERS", "CUSTOMERS"] and row is None


def test_mode_a_keeps_a_table_a_formula_reads():
    # no column and no join on CUSTOMERS, but a formula reads it
    customers = {"id": "formula_Customers", "name": "Customers",
                 "expr": "unique count ( [CUSTOMERS::NAME] )"}
    proposed_doc = _with_formula(_without_customers(model_doc(guid=None)), customers, {
        "name": "Customers", "formula_id": "formula_Customers",
        "properties": {"column_type": "MEASURE"}})
    proposed_doc["model"]["model_tables"].append({"name": "CUSTOMERS"})
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc), current=_current(),
                                      base=_source(), mode="a", source=SOURCE,
                                      confirm_clear=True)
    assert [t["name"] for t in merged.model["model"]["model_tables"]] == [
        "ORDERS", "CUSTOMERS"]
    assert _row(report, "table:CUSTOMERS", "item") is None


def test_an_override_on_a_table_row_is_refused_with_its_remedy():
    overrides = [{"item_key": "table:CUSTOMERS", "property": "item", "take": "current"}]
    with pytest.raises(MergeError, match="cannot be overridden.*mode b or c"):
        merge_bundles(proposed=_source(_without_customers(model_doc(guid=None))),
                      current=_current(), base=_source(), mode="a", source=SOURCE,
                      overrides=overrides)


@pytest.mark.parametrize("mode", MODES)
def test_only_mode_a_drops_an_unused_ts_table_and_never_one_the_source_adds(mode):
    current_doc = model_doc()
    current_doc["model"]["model_tables"].append(
        {"name": "RETURNS", "fqn": "00000000-0000-4000-8000-00000000b003"})
    proposed_doc = model_doc(guid=None)
    proposed_doc["model"]["model_tables"].append({"name": "PRODUCTS"})
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc),
                                      current=_current(current_doc), base=_source(),
                                      mode=mode, source=SOURCE, confirm_clear=True)
    tables = [t["name"] for t in merged.model["model"]["model_tables"]]
    if mode == "a":
        assert tables == ["ORDERS", "CUSTOMERS", "PRODUCTS"]
        row = _row(report, "table:RETURNS", "item")
        assert (row.base, row.proposed, row.origin) == ("absent", "absent", "thoughtspot")
        assert report.removals == ["table:RETURNS"]
    else:
        assert tables == ["ORDERS", "CUSTOMERS", "RETURNS", "PRODUCTS"]
        assert report.removals == []


def test_mode_a_keeps_a_table_only_a_column_reads():
    proposed_doc = model_doc(guid=None, joins=[])
    merged, report, _ = merge_bundles(proposed=_source(proposed_doc), current=_current(),
                                      base=_source(), mode="a", source=SOURCE,
                                      confirm_clear=True)
    assert [t["name"] for t in merged.model["model"]["model_tables"]] == [
        "ORDERS", "CUSTOMERS"]
    assert report.removals == ["join:ORDERS->CUSTOMERS"]


def test_mode_a_keeps_the_target_of_a_join_whose_condition_does_not_name_it():
    # a join that reuses a Table-level join has no `on`; only `with` names its target
    joins = [{"with": "CUSTOMERS", "referencing_join": "ORDERS_CUSTOMERS"}]
    current = _current(model_doc(joins=joins))
    proposed = _source(_drop_column(model_doc(guid=None, joins=joins), "Customer Name"))
    merged, report, _ = merge_bundles(proposed=proposed, current=current,
                                      base=_source(model_doc(guid=None, joins=joins)),
                                      mode="a", source=SOURCE, confirm_clear=True)
    tables = merged.model["model"]["model_tables"]
    assert [t["name"] for t in tables] == ["ORDERS", "CUSTOMERS"]
    assert tables[0]["joins"] == joins
    assert report.removals == ["column:CUSTOMERS::NAME"]


# --- fix round 2: every filters change is a decision (rule B) ---------------------------

@pytest.mark.parametrize("mode", MODES)
def test_a_filter_deleted_in_ts_and_readded_needs_decision(mode):
    # probe4 B: ThoughtSpot deleted the last-synced filter, the source still has it. The
    # mode table re-adds it (origin thoughtspot), so it is a decision in every mode
    current_doc = _with_filter(model_doc())
    del current_doc["model"]["filters"]
    merged, report, _ = merge_bundles(proposed=_source(_with_filter(model_doc(guid=None))),
                                      current=_current(current_doc),
                                      base=_source(_with_filter(model_doc(guid=None))),
                                      mode=mode, source=SOURCE)
    assert merged.model["model"]["filters"] == MV_FILTER
    row = _row(report, "model", "filters")
    assert row.origin == "thoughtspot" and row.result == MV_FILTER and row.needs_decision


@pytest.mark.parametrize("mode,changes", [("b", True), ("c", False)])
def test_a_filter_added_in_ts_is_a_decision_only_where_the_merge_drops_it(mode, changes):
    # probe4 B2: ThoughtSpot added a second filter; the source's list is the last-synced one
    region = {"column": ["Customer Name"], "oper": "not_in", "values": ["Test"]}
    current_doc = _with_filter(model_doc())
    current_doc["model"]["filters"].append(region)
    merged, report, _ = merge_bundles(proposed=_source(_with_filter(model_doc(guid=None))),
                                      current=_current(current_doc),
                                      base=_source(_with_filter(model_doc(guid=None))),
                                      mode=mode, source=SOURCE)
    row = _row(report, "model", "filters")
    assert row.origin == "thoughtspot" and row.needs_decision is changes
    expected = MV_FILTER if changes else MV_FILTER + [region]
    assert merged.model["model"]["filters"] == expected


# --- fix round 2: a collision names the rows that exist (M4) ----------------------------

def _collision(proposed_doc, current_doc, **kw):
    with pytest.raises(MergeError) as err:
        merge_bundles(proposed=_source(proposed_doc), current=_current(current_doc),
                      source=SOURCE, **{"base": _source(), "mode": "b", **kw})
    return str(err.value)


def test_a_collision_with_a_new_source_column_names_its_item_row():
    # probe2 P9: a new source column takes the name of a formula added in ThoughtSpot,
    # which has no row (with a base, mode b keeps it silently)
    region = {"id": "formula_Region", "name": "Region", "expr": "'x'"}
    current_doc = _with_formula(model_doc(), region,
                                {"name": "Region", "formula_id": "formula_Region",
                                 "properties": {"column_type": "ATTRIBUTE"}})
    proposed_doc = model_doc(guid=None)
    proposed_doc["model"]["columns"].append({"name": "Region", "column_id": "CUSTOMERS::REGION",
                                             "properties": {"column_type": "ATTRIBUTE"}})
    message = _collision(proposed_doc, current_doc)
    assert "column:CUSTOMERS::REGION" in message and "formula:formula_Region" in message
    assert "override the item row for column:CUSTOMERS::REGION with take 'current'" in message
    assert "name row" not in message


def test_a_collision_after_a_source_rename_names_the_name_row():
    revenue = {"id": "formula_Revenue", "name": "Revenue", "expr": "sum ( [ORDERS::AMOUNT] )"}
    message = _collision(_edit(model_doc(guid=None), "Amount", "name", "revenue"),
                         _with_formula(model_doc(), revenue,
                                       {"name": "Revenue", "formula_id": "formula_Revenue"}))
    assert f"override the name row for {AMOUNT}" in message
    assert "item row" not in message


def test_a_collision_between_two_item_rows_names_both():
    # review: with a base but no base_identity, a source-side formula id change that keeps
    # the display name leaves the old formula (kept in b) beside the new one
    old = {"id": "formula_Old Margin", "name": "Margin %", "expr": "sum ( [ORDERS::AMOUNT] )"}
    new = dict(old, id="formula_Margin %")
    base_doc = _with_formula(model_doc(guid=None), old, dict(MARGIN_COLUMN,
                                                             formula_id=old["id"]))
    message = _collision(_with_formula(model_doc(guid=None), new, MARGIN_COLUMN),
                         _with_formula(model_doc(), old, dict(MARGIN_COLUMN,
                                                              formula_id=old["id"])),
                         base=_source(base_doc))
    assert "the item row for formula:formula_Old Margin with take 'proposed'" in message
    assert "the item row for formula:formula_Margin % with take 'current'" in message


def test_a_collision_no_row_covers_says_so():
    # an export that already holds two columns of one name (ThoughtSpot refuses this, so
    # it is only the message's last branch)
    current_doc = _with_formula(model_doc(), {"id": "formula_Amount2", "name": "AMOUNT",
                                              "expr": "sum ( [ORDERS::AMOUNT] )"},
                                {"name": "AMOUNT", "formula_id": "formula_Amount2"})
    message = _collision(model_doc(guid=None), current_doc)
    assert "no item or name row" in message


# --- task 9b: the Spotter setting is never modified ----------------------------------------
# User decision 2026-12-10: semantic sync carries ThoughtSpot's current Spotter setting into
# the merged Model unchanged, in every mode, and never lists it. An import without
# `spotter_config` turns Spotter on (task 9, fix round 1), so a clear would not be neutral.

SPOTTER = "properties.spotter_config"
SPOTTER_ON = {"is_spotter_enabled": True}
SPOTTER_OFF = {"is_spotter_enabled": False}
# (current, proposed): the brief's two cases, and a Model with no setting at all
SPOTTER_CASES = {
    "current_off_proposed_on": (SPOTTER_OFF, SPOTTER_ON),
    "current_on_proposed_absent": (SPOTTER_ON, MISSING),
    "current_absent_proposed_on": (MISSING, SPOTTER_ON),
}


def _spotter_doc(value, *, guid=MODEL_GUID):
    doc = model_doc(guid=guid)
    set_path(doc["model"], SPOTTER, copy.deepcopy(value))
    return doc


def _assert_no_spotter_rows(report):
    rows = [r for r in report.rows
            if "spotter" in f"{r.item_key} {r.property} {r.why}".lower()]
    assert rows == [], rows
    assert "spotter_config" not in json.dumps(report.to_json(), default=str)
    assert "spotter_config" not in report.render_console()
    assert all(p["property"] != SPOTTER for p in report.pending_clears())


@pytest.mark.parametrize("confirm_clear", (False, True))
@pytest.mark.parametrize("declared", (False, True), ids=("not_supplied", "declared_supplied"))
@pytest.mark.parametrize("base_like", (None, "proposed", "current"))
@pytest.mark.parametrize("case", SPOTTER_CASES)
@pytest.mark.parametrize("mode", MODES)
def test_spotter_setting_is_never_modified(monkeypatch, mode, case, base_like, declared,
                                           confirm_clear):
    # `declared`: even a source declared to supply the setting (as a phase 2 source whose
    # build stamps one might be) cannot move it
    if declared:
        monkeypatch.setitem(SUPPLIES[SOURCE], "model", SUPPLIES[SOURCE]["model"] | {SPOTTER})
    current_value, proposed_value = SPOTTER_CASES[case]
    proposed = _source(_spotter_doc(proposed_value, guid=None))
    base = None if base_like is None else _source(_spotter_doc(
        proposed_value if base_like == "proposed" else current_value, guid=None))
    merged, report, _ = merge_bundles(proposed=proposed,
                                      current=_current(_spotter_doc(current_value)),
                                      base=base, mode=mode, source=SOURCE,
                                      confirm_clear=confirm_clear)
    assert get_path(merged.model["model"], SPOTTER) == current_value
    _assert_no_spotter_rows(report)


def test_spotter_setting_is_not_a_merged_property():
    # the one place the rule lives: the model item does not carry the setting, so no
    # source can supply it and the rebuild keeps ThoughtSpot's as exported
    assert SPOTTER not in ITEM_PROPERTIES["model"]
    assert all(SPOTTER not in kinds["model"] for kinds in SUPPLIES.values())


@pytest.mark.parametrize("take", ("current", "proposed"))
def test_an_override_on_the_spotter_setting_is_refused(take):
    # the task 9 docs told users to override this row; with no row, the override names
    # nothing, so no CLI input can ask the merge to change the setting
    overrides = [{"item_key": "model", "property": SPOTTER, "take": take}]
    with pytest.raises(MergeError, match="names no row"):
        merge_bundles(proposed=_source(_spotter_doc(SPOTTER_ON, guid=None)),
                      current=_current(_spotter_doc(SPOTTER_OFF)), base=None, mode="a",
                      source=SOURCE, overrides=overrides)


# --- a source table that moved under the same name (PR #804 review, blocker 1) ------------
# The Metric View's source moves to another catalog or schema and keeps its table name. The
# build then names another Table object (`fqn`) for the same `model_tables` key. Keeping
# current's in silence left the Model on the old source with no row in the report.

MOVED_FQN = "00000000-0000-4000-8000-00000000b0ff"
ORDERS_FQN = "00000000-0000-4000-8000-00000000b001"
ORDERS_TABLE = "table:ORDERS"


def _on_table(doc, table, fqn):
    for entry in doc["model"]["model_tables"]:
        if entry["name"] == table:
            if fqn is MISSING:
                entry.pop("fqn", None)
            else:
                entry["fqn"] = fqn
    return doc


def _table_fqn(bundle, table):
    return next(t.get("fqn", MISSING) for t in bundle.model["model"]["model_tables"]
                if t["name"] == table)


def _assert_names_the_security_check(text, ref):
    # PR #804 re-review 3: the CSR read is named, and a failed read is never "none";
    # column-level sharing has no reliable read (`ts share status --columns` lists grants,
    # and prints [] with exit 0 when it cannot read them), so the text names no command
    # for it as proof and leaves that half to the user
    assert f"ts security column-rules get {ref} --profile {{profile}}" in text
    assert "a failed read is unknown, never none" in text
    assert "the user must confirm whether the old Table restricts columns by sharing" in text
    assert "share status" not in text


@pytest.mark.parametrize("confirm_clear", (False, True))
@pytest.mark.parametrize("with_base", (True, False))
@pytest.mark.parametrize("mode", MODES)
def test_a_moved_source_table_fails_closed_in_every_mode(mode, with_base, confirm_clear):
    # PR #804 re-review 2, item 1: the old Table's Table TML shows no RLS rules, and the
    # export carries no column security rules or column-level sharing at all (`ts tml
    # export` requests neither). So no mode takes the new Table: the row keeps the old
    # one, and the report lists an error until an override decides it
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", MOVED_FQN))
    base = _source() if with_base else None
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(), base=base,
                                      mode=mode, source=SOURCE, confirm_clear=confirm_clear)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row is not None and row.needs_decision
    assert (row.current, row.proposed) == (ORDERS_FQN, MOVED_FQN)
    assert row.result == ORDERS_FQN
    assert _table_fqn(merged, "ORDERS") == ORDERS_FQN
    assert _table_fqn(merged, "CUSTOMERS") == current_fqn("CUSTOMERS")
    assert report.to_json()["summary"]["needs_decision"] >= 1
    # the current Table's location is named, from the export's Table TML
    assert "ACME.SALES.ORDERS" in row.why
    # no RLS rules to name; what the export cannot show is named, with the commands
    assert "RLS" not in row.why
    for text in (row.why, report.errors[0]):
        assert "column security rules and column-level sharing cannot be read" in text
        _assert_names_the_security_check(text, ORDERS_FQN)
    assert "take proposed" in row.why
    assert len(report.errors) == 1 and report.errors[0].startswith(f"{ORDERS_TABLE}:")
    assert report.to_json()["summary"]["errors"] == 1


def test_a_moved_table_row_reads_ts_origin_when_thoughtspot_repointed_it():
    # the last sync used the new Table; ThoughtSpot points ORDERS back at the old one
    base = _source(_on_table(model_doc(guid=None), "ORDERS", MOVED_FQN))
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", MOVED_FQN))
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(), base=base,
                                      mode="c", source=SOURCE)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.origin == "thoughtspot" and row.needs_decision
    assert row.result == ORDERS_FQN and _table_fqn(merged, "ORDERS") == ORDERS_FQN


@pytest.mark.parametrize("fqn", (MISSING, ORDERS_FQN, f"  {ORDERS_FQN} "),
                         ids=("no fqn", "same fqn", "same fqn, spaced"))
def test_no_table_row_when_the_build_names_the_same_or_no_table(fqn):
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", fqn))
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(), base=_source(),
                                      mode="a", source=SOURCE, confirm_clear=True)
    assert [r for r in report.rows if r.item_key.startswith("table:")] == []
    assert _table_fqn(merged, "ORDERS") == ORDERS_FQN


@pytest.mark.parametrize("take, expected", (("current", ORDERS_FQN), ("proposed", MOVED_FQN)))
@pytest.mark.parametrize("with_base", (True, False))
@pytest.mark.parametrize("mode", MODES)
def test_an_override_decides_a_moved_table(mode, with_base, take, expected):
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", MOVED_FQN))
    overrides = [{"item_key": ORDERS_TABLE, "property": "fqn", "take": take}]
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(),
                                      base=_source() if with_base else None, mode=mode,
                                      source=SOURCE, overrides=overrides)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.result == expected and not row.needs_decision
    assert row.why.endswith(f"override: took the {take} value")
    assert _table_fqn(merged, "ORDERS") == expected
    assert report.errors == []


def test_a_table_item_row_still_cannot_be_overridden():
    overrides = [{"item_key": ORDERS_TABLE, "property": "item", "take": "current"}]
    with pytest.raises(MergeError, match="item row cannot be overridden"):
        merge_bundles(proposed=_source(), current=_current(), base=None, mode="a",
                      source=SOURCE, overrides=overrides)


def test_an_fqn_override_on_a_table_with_no_row_names_no_row():
    overrides = [{"item_key": ORDERS_TABLE, "property": "fqn", "take": "proposed"}]
    with pytest.raises(MergeError, match="names no row"):
        merge_bundles(proposed=_source(), current=_current(), base=None, mode="b",
                      source=SOURCE, overrides=overrides)


def test_a_moved_table_without_its_table_tml_names_no_location_and_stays():
    # an export without --associated carries no Table TML: the row still comes, unlocated,
    # and since the old Table's security cannot be read, it keeps the old Table (item 4)
    current = bundle_from_export(export_items(model_doc()))
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", MOVED_FQN))
    _, report, _ = merge_bundles(proposed=proposed, current=current, base=None, mode="b",
                                 source=SOURCE)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.needs_decision and "ACME" not in row.why
    assert row.result == ORDERS_FQN and "its RLS rules cannot be read" in report.errors[0]


# --- a moved table fails closed on security (PR #804 re-review, item 4; re-review 2, item 1) --
# Taking the build's Table re-points every column on the table. RLS rules, column security
# rules and column-level sharing live on the Table object, and Step 8B creates the new one
# with none of them, so rows and columns the old Table restricted would become visible
# through the Model. The export shows RLS rules at most: `ts tml export` requests neither
# column security rules nor column-level sharing. So no mode takes the new Table by
# default, whatever the export shows: the row keeps the old one and is a report error until
# an override decides it.

RLS = {"tables": [{"name": "ORDERS"}],
       "table_paths": [{"id": "ORDERS_1", "table": "ORDERS", "column": ["REGION"]}],
       "rules": [{"name": "region", "expr": "[ORDERS_1::REGION] = ts_groups"}]}


def _secured(security) -> Bundle:
    orders = table_doc("ORDERS")
    if security == "rls":
        orders["table"]["rls_rules"] = copy.deepcopy(RLS)
    elif security == "empty rls":
        orders["table"]["rls_rules"] = {}
    tables = (table_doc("CUSTOMERS"),) if security == "no table tml" else (
        orders, table_doc("CUSTOMERS"))
    return bundle_from_export(export_items(model_doc(), tables))


# what the export shows of the old Table -> the words the row and the error carry
_GUARD_WORDS = {"none shown": "the old Table's column security rules",
                "empty rls": "the old Table's column security rules",
                "rls": "the old Table carries RLS rules",
                "no table tml": "is not in the export"}


def _moved_onto(current, mode, *, base=None, overrides=None, proposed_tables=None,
                identity=None):
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", MOVED_FQN))
    return merge_bundles(proposed=proposed, current=current, base=base, mode=mode,
                         source=SOURCE, confirm_clear=True, overrides=overrides,
                         proposed_tables=proposed_tables, identity=identity)


@pytest.mark.parametrize("security", tuple(_GUARD_WORDS))
@pytest.mark.parametrize("with_base", (True, False))
@pytest.mark.parametrize("mode", MODES)
def test_a_moved_table_is_never_left_by_default(mode, with_base, security):
    merged, report, _ = _moved_onto(_secured(security), mode,
                                    base=_source() if with_base else None)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.needs_decision and row.result == ORDERS_FQN
    assert _table_fqn(merged, "ORDERS") == ORDERS_FQN
    assert len(report.errors) == 1 and report.errors[0].startswith(f"{ORDERS_TABLE}:")
    for text in (row.why, report.errors[0]):
        assert _GUARD_WORDS[security].lower() in text.lower()
        assert "column-level sharing cannot be read from the export" in text
        assert ("RLS rules the new Table will not have" in text) == (security == "rls")
        _assert_names_the_security_check(text, ORDERS_FQN)
    assert "take proposed" in row.why


@pytest.mark.parametrize("take, expected", (("current", ORDERS_FQN), ("proposed", MOVED_FQN)))
@pytest.mark.parametrize("security", tuple(_GUARD_WORDS))
@pytest.mark.parametrize("mode", MODES)
def test_an_override_decides_a_secured_table(mode, security, take, expected):
    overrides = [{"item_key": ORDERS_TABLE, "property": "fqn", "take": take}]
    merged, report, _ = _moved_onto(_secured(security), mode, overrides=overrides)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.result == expected and not row.needs_decision
    assert _table_fqn(merged, "ORDERS") == expected
    assert report.errors == []


def test_column_security_rules_in_the_export_do_not_clear_the_error():
    # a column_security_rules document an export somehow carries changes nothing: the
    # row still fails closed, as for every other change of Table object
    csr = {"type": "column_security_rules", "guid": "", "info": {},
           "tml": {"column_security_rules": {"table": {"name": "CUSTOMERS"}, "rules": []}}}
    items = export_items(model_doc(), (table_doc("ORDERS"), table_doc("CUSTOMERS"))) + [csr]
    _, report, _ = _moved_onto(bundle_from_export(items), "b")
    assert _row(report, ORDERS_TABLE, "fqn").result == ORDERS_FQN
    assert len(report.errors) == 1


# --- a SQL View source (Step 5T) gets a new SQL View on each build ------------------------
# Step 5T imports a new SQL View each run, so every update names another Table object for
# its table. The SQL View is a Table object like any other: its security cannot be read
# from the export either, so the row fails closed as well, an override on each run.

OLD_QUERY = "SELECT * FROM acme.sales.orders"
_KEEPS_OLD_QUERY = f"Take current keeps the old SQL View and its query: {json.dumps(OLD_QUERY)}"


def _sql_view(rls=False, query=OLD_QUERY, guid=ORDERS_FQN) -> dict:
    body = {"name": "ORDERS", "connection": {"name": "ACME_CONNECTION"},
            "sql_view_columns": []}
    if query is not None:
        body["sql_query"] = query
    if rls:
        body["rls_rules"] = copy.deepcopy(RLS)
    return {"guid": guid, "sql_view": body}


def _on_sql_view(rls=False, query=OLD_QUERY) -> Bundle:
    items = export_items(model_doc(), (table_doc("CUSTOMERS"),))
    items.append({"type": "sql_view", "guid": ORDERS_FQN, "tml": _sql_view(rls, query),
                  "info": {"name": "ORDERS"}})
    return bundle_from_export(items)


def _built_view(query) -> list[dict]:
    """--proposed-tables: the SQL View this run's Step 5T imported."""
    return [_sql_view(query=query, guid=MOVED_FQN)]


@pytest.mark.parametrize("rls", (False, True), ids=("no RLS shown", "RLS"))
@pytest.mark.parametrize("with_base", (True, False))
@pytest.mark.parametrize("mode", MODES)
def test_a_new_sql_view_fails_closed_in_every_mode(mode, with_base, rls):
    merged, report, _ = _moved_onto(_on_sql_view(rls), mode,
                                    base=_source() if with_base else None)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.needs_decision and row.result == ORDERS_FQN
    assert _table_fqn(merged, "ORDERS") == ORDERS_FQN
    # PR #804 re-review 3: without the build's SQL View (--proposed-tables), the queries
    # cannot be compared, and the row says so, and what take current keeps
    assert f"the build replaces ThoughtSpot's SQL View {ORDERS_FQN}" in row.why
    assert ("The two queries could not be compared: --proposed-tables does not carry "
            f"{MOVED_FQN}") in row.why
    assert row.why.endswith(_KEEPS_OLD_QUERY)
    assert "same" not in row.why and "may have moved" not in row.why
    assert len(report.errors) == 1 and report.errors[0].startswith(f"{ORDERS_TABLE}:")
    assert "column-level sharing cannot be read from the export" in report.errors[0]
    assert ("RLS rules the new Table will not have" in report.errors[0]) == rls
    for text in (row.why, report.errors[0]):
        _assert_names_the_security_check(text, ORDERS_FQN)


@pytest.mark.parametrize("take, expected", (("current", ORDERS_FQN), ("proposed", MOVED_FQN)))
def test_an_override_decides_a_new_sql_view(take, expected):
    overrides = [{"item_key": ORDERS_TABLE, "property": "fqn", "take": take}]
    merged, report, _ = _moved_onto(_on_sql_view(), "b", overrides=overrides)
    assert _table_fqn(merged, "ORDERS") == expected and report.errors == []


# --- what take current keeps, and the two queries (PR #804 re-review 3, item 2) -----------
# A SQL View source gets an fqn row on every build. take current keeps the old SQL View
# with exit 0, and so its old query: a filter the Metric View gained since would go on
# being ignored, with no sign. So the row compares the two queries as written (ends
# trimmed) and says what take current keeps; never "the same" unless both were read and
# their text is identical (whitespace can be data: re-review 4). Queries show JSON-quoted.

SHIPPED = "SELECT * FROM (SELECT * FROM acme.sales.orders) _mv WHERE status = 'shipped'"


@pytest.mark.parametrize("mode", MODES)
def test_two_sql_views_with_the_same_query_say_so(mode):
    trimmed = f"\n  {OLD_QUERY}  \n"  # only the ends differ
    _, report, _ = _moved_onto(_on_sql_view(), mode, proposed_tables=_built_view(trimmed))
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.needs_decision and row.result == ORDERS_FQN and len(report.errors) == 1
    assert f"The two queries are the same: {json.dumps(OLD_QUERY)}" in row.why
    assert row.why.endswith("Take current keeps the old SQL View, which runs the same query")
    assert "differ" not in row.why and "could not be compared" not in row.why


@pytest.mark.parametrize("mode", MODES)
def test_two_sql_views_whose_queries_differ_show_both(mode):
    _, report, _ = _moved_onto(_on_sql_view(), mode, proposed_tables=_built_view(SHIPPED))
    row = _row(report, ORDERS_TABLE, "fqn")
    assert row.needs_decision and row.result == ORDERS_FQN and len(report.errors) == 1
    assert "and the queries differ" in row.why
    assert f"ThoughtSpot's SQL View {ORDERS_FQN} runs: {json.dumps(OLD_QUERY)}." in row.why
    assert f"The build's runs: {json.dumps(SHIPPED)}." in row.why
    assert row.why.endswith(
        "Take current keeps the old SQL View and its old query, so the Model's numbers stay "
        "as they were, not as the Metric View now defines them")
    assert "are the same" not in row.why
    assert "what take current keeps" in report.errors[0]


@pytest.mark.parametrize("query", ("SELECT * FROM acme.sales.orders WHERE 1 = 1",
                                   "select * from acme.sales.orders"),
                         ids=("a filter", "case only"))
def test_any_change_but_whitespace_is_a_difference(query):
    _, report, _ = _moved_onto(_on_sql_view(), "b", proposed_tables=_built_view(query))
    why = _row(report, ORDERS_TABLE, "fqn").why
    assert "and the queries differ. " in why and "only in whitespace" not in why


# Whitespace is data inside a quoted value or a backtick name, and a newline ends a `--`
# comment: each pair below runs differently, and none may read "the same" (re-review 4).
@pytest.mark.parametrize("old, new", (
    ("SELECT * FROM t WHERE region = 'North  East'",
     "SELECT * FROM t WHERE region = 'North East'"),
    ("SELECT `order  id` FROM t", "SELECT `order id` FROM t"),
    ("SELECT * FROM t -- recent\nWHERE day > '2026-01-01'",
     "SELECT * FROM t -- recent WHERE day > '2026-01-01'"),
    ("SELECT *\n  FROM   acme.sales.orders", OLD_QUERY)),
    ids=("quoted value", "backtick name", "comment newline", "layout only"))
def test_queries_that_differ_only_in_whitespace_are_not_the_same(old, new):
    _, report, _ = _moved_onto(_on_sql_view(query=old), "b",
                               proposed_tables=_built_view(new))
    row = _row(report, ORDERS_TABLE, "fqn")
    assert "and the queries differ only in whitespace" in row.why
    assert f"runs: {json.dumps(old)}. The build's runs: {json.dumps(new)}" in row.why
    assert "are the same" not in row.why and "runs the same query" not in row.why
    assert row.why.endswith("or ends a -- comment")
    assert row.result == ORDERS_FQN and len(report.errors) == 1


@pytest.mark.parametrize("old, new, lacks", (
    (None, SHIPPED, f"ThoughtSpot's SQL View {ORDERS_FQN} has no sql_query"),
    ("  ", SHIPPED, f"ThoughtSpot's SQL View {ORDERS_FQN} has no sql_query"),
    (OLD_QUERY, None, f"the build's new SQL View {MOVED_FQN} has no sql_query")),
    ids=("old absent", "old blank", "new absent"))
def test_an_unreadable_query_could_not_be_compared(old, new, lacks):
    _, report, _ = _moved_onto(_on_sql_view(query=old), "b",
                               proposed_tables=_built_view(new))
    row = _row(report, ORDERS_TABLE, "fqn")
    assert f"The two queries could not be compared: {lacks}" in row.why
    assert "are the same" not in row.why and "differ" not in row.why
    keeps = (_KEEPS_OLD_QUERY if old == OLD_QUERY else
             "Take current keeps the old SQL View and whatever query it runs: the export "
             "carries no sql_query for it")
    assert row.why.endswith(keeps)
    assert row.result == ORDERS_FQN and len(report.errors) == 1


def test_proposed_tables_without_the_build_view_could_not_be_compared():
    other = [_sql_view(query=OLD_QUERY, guid="00000000-0000-4000-8000-0000000000aa")]
    _, report, _ = _moved_onto(_on_sql_view(), "b", proposed_tables=other)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert "could not be compared: --proposed-tables does not carry" in row.why
    assert "are the same" not in row.why


def test_a_sql_view_replaced_by_a_table_says_so():
    # the build's Table object is a Table: from --proposed-tables, or from where the
    # source says the table is (the identity's `tables`)
    built = table_doc("ORDERS")
    built["guid"] = MOVED_FQN
    built["table"].update(db="ACME_NEW", schema="SALES", db_table="ORDERS")
    identity = {"tables": {"ORDERS": ["acme_new", "sales", "orders"]}}
    for kwargs, at in (({"proposed_tables": [built]}, "ACME_NEW.SALES.ORDERS"),
                       ({"identity": identity}, "acme_new.sales.orders")):
        _, report, _ = _moved_onto(_on_sql_view(), "b", **kwargs)
        row = _row(report, ORDERS_TABLE, "fqn")
        assert (f"the build replaces ThoughtSpot's SQL View {ORDERS_FQN} with a Table "
                f"{MOVED_FQN} at {at}") in row.why
        assert "new SQL View" not in row.why and "could not be compared" not in row.why
        assert row.why.endswith(_KEEPS_OLD_QUERY)
        assert row.result == ORDERS_FQN and len(report.errors) == 1


def test_a_table_replaced_by_a_sql_view_says_so():
    _, report, _ = _moved_onto(_current(), "b", proposed_tables=_built_view(SHIPPED))
    row = _row(report, ORDERS_TABLE, "fqn")
    assert (f"the build replaces ThoughtSpot's Table {ORDERS_FQN} (ACME.SALES.ORDERS) with "
            f"a SQL View {MOVED_FQN}, which runs: {json.dumps(SHIPPED)}") in row.why
    assert row.why.endswith(
        "Take current keeps the old Table at ACME.SALES.ORDERS, the old location")
    assert "may have moved" not in row.why


@pytest.mark.parametrize("identity, where", (
    (None, "the source may have moved to another db or schema"),
    ({"tables": {"ORDERS": ["acme_new", "sales", "orders"]}},
     f"with a Table {MOVED_FQN} at acme_new.sales.orders")),
    ids=("source location unknown", "source location known"))
def test_a_moved_table_says_take_current_keeps_the_old_location(identity, where):
    _, report, _ = _moved_onto(_current(), "b", identity=identity)
    row = _row(report, ORDERS_TABLE, "fqn")
    assert f"ThoughtSpot's Table {ORDERS_FQN} (ACME.SALES.ORDERS)" in row.why
    assert where in row.why
    assert row.why.endswith(
        "Take current keeps the old Table at ACME.SALES.ORDERS, the old location")
    assert "SQL View" not in row.why
    assert row.result == ORDERS_FQN and len(report.errors) == 1


def test_a_moved_table_not_in_the_export_keeps_whatever_it_reads():
    current = bundle_from_export(export_items(model_doc()))
    _, report, _ = _moved_onto(current, "b", proposed_tables=_built_view(SHIPPED))
    row = _row(report, ORDERS_TABLE, "fqn")
    assert (f"ThoughtSpot's Table {ORDERS_FQN} is not in the export, so what it reads "
            f"cannot be shown; the build names a SQL View {MOVED_FQN}") in row.why
    assert row.why.endswith(f"Take current keeps ThoughtSpot's Table {ORDERS_FQN}, "
                            "whatever it reads")


@pytest.mark.parametrize("take, expected", (("current", ORDERS_FQN), ("proposed", MOVED_FQN)))
def test_an_override_still_decides_a_differing_sql_view(take, expected):
    overrides = [{"item_key": ORDERS_TABLE, "property": "fqn", "take": take}]
    merged, report, _ = _moved_onto(_on_sql_view(), "c", overrides=overrides,
                                    proposed_tables=_built_view(SHIPPED))
    assert _table_fqn(merged, "ORDERS") == expected and report.errors == []
    assert "and the queries differ" in _row(report, ORDERS_TABLE, "fqn").why


def test_the_export_keeps_its_other_documents():
    bundle = _on_sql_view()
    assert [doc["sql_view"]["name"] for doc in bundle.associated] == ["ORDERS"]
    assert {doc["table"]["name"] for doc in bundle.tables} == {"CUSTOMERS"}


# --- a Table object kept at another location (PR #804 re-review, item 3) -----------------
# Step 8A matched by name, so a moved source could reuse the old Table: the build then names
# the same Table object as ThoughtSpot, no `fqn` row comes, and the Model keeps reading the
# old location. The build's identity now says where each source table is; the merge
# compares that with the Table object's location in the export.

def _located(tables: dict) -> dict:
    return {"source": SOURCE, "formulas": {"formula_Order Count": "order_count"},
            "columns": {}, "tables": tables}


ORDERS_HERE = {"ORDERS": ["ACME", "SALES", "ORDERS"], "CUSTOMERS": ["ACME", "SALES", "CUSTOMERS"]}


@pytest.mark.parametrize("fqn", (ORDERS_FQN, MISSING), ids=("same Table", "no fqn"))
@pytest.mark.parametrize("with_base", (True, False))
@pytest.mark.parametrize("mode", MODES)
def test_a_table_kept_at_another_location_is_an_error(mode, with_base, fqn):
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", fqn))
    identity = _located({**ORDERS_HERE, "ORDERS": ["acme_new", "sales", "orders"]})
    merged, report, _ = merge_bundles(proposed=proposed, current=_current(),
                                      base=_source() if with_base else None, mode=mode,
                                      source=SOURCE, identity=identity, confirm_clear=True)
    assert len(report.errors) == 1
    error = report.errors[0]
    assert error.startswith("table:ORDERS:") and "ACME.SALES.ORDERS" in error
    assert "acme_new.sales.orders" in error and "Step 8" in error
    assert _row(report, ORDERS_TABLE, "fqn") is None
    assert report.to_json()["summary"]["errors"] == 1


def test_the_same_location_in_another_case_is_no_error():
    identity = _located({"ORDERS": ["acme", "sales", "orders"],
                         "CUSTOMERS": ["Acme", "Sales", "Customers"]})
    _, report, _ = merge_bundles(proposed=_source(), current=_current(), base=None,
                                 mode="b", source=SOURCE, identity=identity)
    assert report.errors == []


def test_a_moved_table_with_a_row_is_not_also_a_location_error():
    # the build names the new Table: the fqn row decides, and its why names the old place;
    # the one error is the row's own, until an override decides it
    proposed = _source(_on_table(model_doc(guid=None), "ORDERS", MOVED_FQN))
    identity = _located({**ORDERS_HERE, "ORDERS": ["acme_new", "sales", "orders"]})
    _, report, _ = merge_bundles(proposed=proposed, current=_current(), base=None,
                                 mode="b", source=SOURCE, identity=identity)
    assert _row(report, ORDERS_TABLE, "fqn").needs_decision
    assert len(report.errors) == 1 and "acme_new" not in report.errors[0]
    overrides = [{"item_key": ORDERS_TABLE, "property": "fqn", "take": "proposed"}]
    _, report, _ = merge_bundles(proposed=proposed, current=_current(), base=None,
                                 mode="b", source=SOURCE, identity=identity,
                                 overrides=overrides)
    assert report.errors == []


@pytest.mark.parametrize("identity", (
    {"source": SOURCE, "formulas": {}, "columns": {}},
    _located({"CUSTOMERS": ["ACME", "SALES", "CUSTOMERS"]}),
), ids=("no tables", "no entry for the table"))
def test_no_location_from_the_source_checks_nothing(identity):
    # a SQL View source (Step 5T) has no location, nor does an older build summary
    _, report, _ = merge_bundles(proposed=_source(), current=_current(), base=None,
                                 mode="b", source=SOURCE, identity=identity)
    assert report.errors == []


def test_a_table_the_export_does_not_carry_is_not_checked():
    current = bundle_from_export(export_items(model_doc()))  # no --associated
    identity = _located({**ORDERS_HERE, "ORDERS": ["acme_new", "sales", "orders"]})
    _, report, _ = merge_bundles(proposed=_source(), current=current, base=None, mode="b",
                                 source=SOURCE, identity=identity)
    assert report.errors == []


# --- Spotter instructions are never modified (PR #804 review, should-fix 4) ---------------
# Mode a cleared them after --confirm-clear, as a value Databricks cannot supply. They are
# carried from the current Model in every mode exactly as the Spotter setting is: no row,
# and an override naming them names no row.

INSTRUCTIONS = ("instructions", "text")
INSTRUCTION_CASES = {
    "current_has_proposed_none": (["Use the fiscal calendar."], None),
    "current_has_proposed_other": (["Use the fiscal calendar."], ["From the source."]),
    "current_none_proposed_has": (None, ["From the source."]),
    "current_empty_proposed_has": ([], ["From the source."]),
}


def _source_with(instructions) -> Bundle:
    proposed = _source()
    return build_bundle(proposed.model, [], instructions, proposed.guid)


def _assert_no_instruction_rows(report):
    assert [r for r in report.rows if r.item_key == "instructions"] == []
    assert all(p["item_key"] != "instructions" for p in report.pending_clears())
    assert "Spotter instructions" not in report.render_console()


@pytest.mark.parametrize("confirm_clear", (False, True))
@pytest.mark.parametrize("declared", (False, True), ids=("not_supplied", "declared_supplied"))
@pytest.mark.parametrize("base_like", (None, "proposed", "current"))
@pytest.mark.parametrize("case", INSTRUCTION_CASES)
@pytest.mark.parametrize("mode", MODES)
def test_spotter_instructions_are_never_modified(monkeypatch, mode, case, base_like, declared,
                                                 confirm_clear):
    if declared:
        monkeypatch.setitem(SUPPLIES[SOURCE], "instructions", frozenset({"text"}))
    current_lines, proposed_lines = INSTRUCTION_CASES[case]
    base = None if base_like is None else _source_with(
        proposed_lines if base_like == "proposed" else current_lines)
    merged, report, _ = merge_bundles(proposed=_source_with(proposed_lines),
                                      current=_current(instructions=current_lines),
                                      base=base, mode=mode, source=SOURCE,
                                      confirm_clear=confirm_clear)
    assert merged.instructions == current_lines
    _assert_no_instruction_rows(report)


def test_spotter_instructions_are_not_a_merged_property():
    assert ITEM_PROPERTIES["instructions"] == ()
    assert all(not kinds["instructions"] for kinds in SUPPLIES.values())


@pytest.mark.parametrize("take", ("current", "proposed"))
@pytest.mark.parametrize("mode", MODES)
def test_an_override_on_spotter_instructions_is_refused(mode, take):
    overrides = [{"item_key": "instructions", "property": "text", "take": take}]
    with pytest.raises(MergeError, match="names no row"):
        merge_bundles(proposed=_source_with(["From the source."]),
                      current=_current(instructions=["Use the fiscal calendar."]), base=None,
                      mode=mode, source=SOURCE, overrides=overrides, confirm_clear=True)
