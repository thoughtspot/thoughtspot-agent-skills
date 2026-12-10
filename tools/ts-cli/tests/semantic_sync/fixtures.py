"""Synthetic bundle builders for the semantic_sync tests: an `ACME_SALES` Model over
`ORDERS` and `CUSTOMERS`. Every builder returns fresh dicts, so a test can edit what it
gets without touching another test's data."""
from __future__ import annotations

import copy

MODEL_GUID = "00000000-0000-4000-8000-00000000a001"
TABLE_GUIDS = {
    "ORDERS": "00000000-0000-4000-8000-00000000b001",
    "CUSTOMERS": "00000000-0000-4000-8000-00000000b002",
}

_COLUMNS = [
    {"name": "Order Id", "column_id": "ORDERS::ORDER_ID",
     "properties": {"column_type": "ATTRIBUTE"}},
    {"name": "Amount", "column_id": "ORDERS::AMOUNT",
     "description": "Order amount in USD",
     "properties": {"column_type": "MEASURE", "aggregation": "SUM",
                    "synonyms": ["sales", "order value"]}},
    {"name": "Customer Name", "column_id": "CUSTOMERS::NAME",
     "properties": {"column_type": "ATTRIBUTE"}},
    {"name": "Order Count", "formula_id": "formula_Order Count",
     "description": "Distinct orders",
     "properties": {"column_type": "MEASURE", "aggregation": "SUM"}},
]
_FORMULAS = [
    {"id": "formula_Order Count", "name": "Order Count",
     "expr": "unique count ( [ORDERS::ORDER_ID] )"},
]
_JOINS = [
    {"with": "CUSTOMERS", "on": "[ORDERS::CUSTOMER_ID] = [CUSTOMERS::CUSTOMER_ID]",
     "type": "INNER", "cardinality": "MANY_TO_ONE"},
]


def model_doc(columns=None, formulas=None, joins=None, *, guid: str | None = MODEL_GUID,
              description: str | None = "Synthetic sales model") -> dict:
    """A Model TML document. `None` for a list means the default; pass `[]` for none.
    `joins` sit on the ORDERS entry, as joins live on the source table."""
    orders = {"name": "ORDERS", "fqn": TABLE_GUIDS["ORDERS"]}
    join_list = copy.deepcopy(_JOINS if joins is None else joins)
    if join_list:
        orders["joins"] = join_list
    model = {
        "name": "ACME_SALES",
        "model_tables": [orders, {"name": "CUSTOMERS", "fqn": TABLE_GUIDS["CUSTOMERS"]}],
        "columns": copy.deepcopy(_COLUMNS if columns is None else columns),
        "formulas": copy.deepcopy(_FORMULAS if formulas is None else formulas),
        "properties": {"is_bypass_rls": False, "join_progressive": True,
                       "spotter_config": {"is_spotter_enabled": True}},
    }
    if description is not None:
        model["description"] = description
    doc = {"model": model}
    if guid is not None:
        doc = {"guid": guid, **doc}
    return doc


def table_doc(name: str) -> dict:
    """A minimal Table TML document for ORDERS or CUSTOMERS."""
    return {
        "guid": TABLE_GUIDS[name],
        "table": {
            "name": name,
            "db": "ACME", "schema": "SALES", "db_table": name,
            "connection": {"name": "ACME_CONNECTION"},
            "columns": [],
        },
    }


def export_items(model_doc: dict, tables=()) -> list[dict]:
    """The `ts tml export --parse` shape: `{type, guid, tml, info}` per object, Model first."""
    items = [{"type": "model", "guid": model_doc.get("guid", ""),
              "tml": copy.deepcopy(model_doc),
              "info": {"name": model_doc["model"]["name"]}}]
    for t in tables:
        items.append({"type": "table", "guid": t.get("guid", ""), "tml": copy.deepcopy(t),
                      "info": {"name": t["table"]["name"]}})
    return items
