import copy

import pytest
from ts_cli.semantic_sync.bundle import (
    Bundle,
    bundle_from_export,
    bundle_from_tml,
    get_path,
    set_path,
    split_formula,
)
from ts_cli.semantic_sync.missing import MISSING
from ts_cli.semantic_sync.supplies import ITEM_PROPERTIES, SUPPLIES

from tests.semantic_sync.fixtures import (
    MODEL_GUID,
    TABLE_GUIDS,
    export_items,
    model_doc,
    table_doc,
)


def _export_bundle(doc=None, **kw) -> Bundle:
    doc = model_doc() if doc is None else doc
    return bundle_from_export(export_items(doc, (table_doc("ORDERS"), table_doc("CUSTOMERS"))),
                              **kw)


def test_physical_column_keyed_by_column_id():
    item = _export_bundle().items["column:ORDERS::AMOUNT"]
    assert item.kind == "column"
    assert item.key == "column:ORDERS::AMOUNT"
    assert item.name == "Amount"
    assert item.props["properties.aggregation"] == "SUM"
    assert item.props["description"] == "Order amount in USD"


def test_renamed_column_keeps_its_key():
    doc = model_doc()
    doc["model"]["columns"][1]["name"] = "Revenue"
    item = _export_bundle(doc).items["column:ORDERS::AMOUNT"]
    assert item.name == "Revenue"
    assert item.props["name"] == "Revenue"


def test_formula_props_include_expr():
    item = _export_bundle().items["formula:formula_Order Count"]
    assert item.kind == "formula"
    assert item.props["expr"] == "unique count ( [ORDERS::ORDER_ID] )"
    # name, description and properties.* come from the surfacing column
    assert item.props["description"] == "Distinct orders"
    assert item.props["properties.column_type"] == "MEASURE"
    assert item.props["properties.aggregation"] == "SUM"


def test_join_keyed_by_endpoints():
    item = _export_bundle().items["join:ORDERS->CUSTOMERS"]
    assert item.kind == "join"
    assert item.props == {
        "on": "[ORDERS::CUSTOMER_ID] = [CUSTOMERS::CUSTOMER_ID]",
        "type": "INNER",
        "cardinality": "MANY_TO_ONE",
    }


def test_export_without_model_item_raises():
    items = [it for it in export_items(model_doc(), (table_doc("ORDERS"),))
             if it["type"] != "model"]
    with pytest.raises(ValueError, match="table"):
        bundle_from_export(items)


def test_set_path_missing_deletes_key():
    raw = {"name": "x", "properties": {"ai_context": "ctx", "synonyms": ["a"]}}
    set_path(raw, "properties.ai_context", MISSING)
    assert raw == {"name": "x", "properties": {"synonyms": ["a"]}}


def test_databricks_does_not_supply_ai_context_or_instructions():
    assert "properties.ai_context" not in SUPPLIES["databricks"]["column"]
    assert not SUPPLIES["databricks"]["instructions"]


# --- beyond the brief's minimum: edges later tasks rely on ---

def test_supplies_are_subsets_of_item_properties():
    for source, kinds in SUPPLIES.items():
        assert set(kinds) == set(ITEM_PROPERTIES), source
        for kind, paths in kinds.items():
            assert paths <= set(ITEM_PROPERTIES[kind]), (source, kind)
    assert "expr" in SUPPLIES["databricks"]["formula"]
    assert "expr" not in SUPPLIES["databricks"]["column"]
    assert SUPPLIES["databricks"]["join"] == frozenset({"on", "type", "cardinality"})
    assert SUPPLIES["databricks"]["model"] == frozenset({"description"})


def test_every_item_has_every_property_path_raw_and_unnormalised():
    doc = model_doc()
    doc["model"]["columns"][0]["properties"]["synonyms"] = []
    doc["model"]["columns"][0]["description"] = "  padded  "
    b = _export_bundle(doc)
    for item in b.items.values():
        assert set(item.props) == set(ITEM_PROPERTIES[item.kind]), item.key
    order_id = b.items["column:ORDERS::ORDER_ID"]
    assert order_id.props["properties.synonyms"] == []        # not normalised to MISSING
    assert order_id.props["description"] == "  padded  "      # not stripped
    assert order_id.props["properties.ai_context"] is MISSING  # absent key


def test_export_bundle_model_tables_guid_and_instructions():
    b = _export_bundle(instructions=["Use fiscal year."])
    assert b.guid == MODEL_GUID
    assert b.model["model"]["name"] == "ACME_SALES"
    assert [t["table"]["name"] for t in b.tables] == ["ORDERS", "CUSTOMERS"]
    assert b.instructions == ["Use fiscal year."]
    assert b.items["model"].props["description"] == "Synthetic sales model"
    assert b.items["model"].props["properties.join_progressive"] is True
    assert b.items["instructions"].props == {"text": ["Use fiscal year."]}


def test_no_instructions_reads_as_missing():
    b = _export_bundle()
    assert b.instructions is None
    assert b.items["instructions"].props == {"text": MISSING}


def test_export_ignores_other_object_types():
    items = export_items(model_doc(), (table_doc("ORDERS"),))
    items.append({"type": "connection", "guid": "c", "tml": {"connection": {}}, "info": {}})
    assert [t["table"]["name"] for t in bundle_from_export(items).tables] == ["ORDERS"]


def test_export_with_two_models_raises():
    items = export_items(model_doc()) + export_items(model_doc())
    with pytest.raises(ValueError, match="2"):
        bundle_from_export(items)


def test_bundle_from_tml_without_guid():
    b = bundle_from_tml(model_doc(guid=None))
    assert b.guid is None
    assert b.tables == []
    assert b.instructions is None
    assert "column:ORDERS::AMOUNT" in b.items


def test_bundle_from_tml_rejects_identity_naming_an_unknown_formula():
    identity = {"source": "databricks", "formulas": {"formula_Gone": "gone_measure"},
                "columns": {}}
    with pytest.raises(ValueError, match="formula_Gone"):
        bundle_from_tml(model_doc(), identity)
    ok = {"source": "databricks", "formulas": {"formula_Order Count": "order_count"},
          "columns": {}}
    assert "formula:formula_Order Count" in bundle_from_tml(model_doc(), ok).items


def test_formula_without_surfacing_column_uses_formula_entry():
    doc = model_doc()
    doc["model"]["formulas"].append({"id": "formula_Filter", "name": "Filter",
                                     "expr": "[ORDERS::AMOUNT] > 0"})
    item = _export_bundle(doc).items["formula:formula_Filter"]
    assert item.name == "Filter"
    assert item.props["expr"] == "[ORDERS::AMOUNT] > 0"
    assert item.props["description"] is MISSING


def test_split_formula_round_trips():
    doc = model_doc()
    item = _export_bundle(doc).items["formula:formula_Order Count"]
    formula, column = split_formula(item.raw)
    assert formula == doc["model"]["formulas"][0]
    assert column == doc["model"]["columns"][3]


def test_split_formula_without_column():
    doc = model_doc(columns=[])
    item = _export_bundle(doc).items["formula:formula_Order Count"]
    formula, column = split_formula(item.raw)
    assert formula == doc["model"]["formulas"][0]
    assert column is None


def test_join_source_prefers_id_then_alias():
    doc = model_doc(joins=[])
    tables = doc["model"]["model_tables"]
    tables.append({"name": "ORDERS", "alias": "ORDERS_2", "fqn": TABLE_GUIDS["ORDERS"],
                   "joins": [{"with": "CUSTOMERS", "on": "[ORDERS_2::CUSTOMER_ID] = "
                              "[CUSTOMERS::CUSTOMER_ID]", "type": "LEFT_OUTER",
                              "cardinality": "MANY_TO_ONE"}]})
    tables[1]["id"] = "CUSTOMERS"
    tables[1]["joins"] = [{"with": "ORDERS", "referencing_join": "SYS_CONSTRAINT_1"}]
    b = _export_bundle(doc)
    assert b.items["join:ORDERS_2->CUSTOMERS"].props["type"] == "LEFT_OUTER"
    referencing = b.items["join:CUSTOMERS->ORDERS"]
    assert referencing.props == {"on": MISSING, "type": MISSING, "cardinality": MISSING}


def test_duplicate_key_raises():
    doc = model_doc()
    doc["model"]["columns"].append(copy.deepcopy(doc["model"]["columns"][1]))
    with pytest.raises(ValueError, match="column:ORDERS::AMOUNT"):
        _export_bundle(doc)


def test_items_are_copies_and_input_is_untouched():
    doc = model_doc()
    before = copy.deepcopy(doc)
    b = bundle_from_tml(doc)
    set_path(b.items["column:ORDERS::AMOUNT"].raw, "name", "Revenue")
    assert doc == before
    assert b.model["model"]["columns"][1]["name"] == "Amount"


def test_get_path_nested_absent_and_non_dict():
    raw = {"properties": {"currency_type": {"iso_code": "USD"}}, "name": "x"}
    assert get_path(raw, "properties.currency_type") == {"iso_code": "USD"}
    assert get_path(raw, "properties.currency_type.iso_code") == "USD"
    assert get_path(raw, "properties.ai_context") is MISSING
    assert get_path(raw, "name.inner") is MISSING
    assert get_path({"description": None}, "description") is None  # raw, not normalised


def test_set_path_creates_parents_and_prunes_emptied_ones():
    raw = {"name": "x"}
    set_path(raw, "properties.ai_context", "ctx")
    assert raw == {"name": "x", "properties": {"ai_context": "ctx"}}
    set_path(raw, "properties.ai_context", MISSING)
    assert raw == {"name": "x"}
    set_path(raw, "properties.synonyms", MISSING)  # absent: no error, nothing created
    assert raw == {"name": "x"}
