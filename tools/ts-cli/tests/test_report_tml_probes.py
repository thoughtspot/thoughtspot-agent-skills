# tools/ts-cli/tests/test_report_tml_probes.py
"""Tests for report.tml_probes — TML inspection helpers."""
from __future__ import annotations

import pytest

from ts_cli.report.tml_probes import (
    find_currency_uses, find_rls_column_uses, find_rls_path_uses, find_table_join_uses,
    warehouse_name,
)


class TestFindRlsColumnUses:
    def test_finds_column_in_rule_expr(self):
        table_tml = {
            "table": {
                "rls_rules": {
                    "table_paths": [{"id": "T_1", "table": "T", "column": ["ZIPCODE"]}],
                    "rules": [{"name": "geo", "expr": "[T_1::ZIPCODE] = ts_groups_int"}],
                }
            }
        }
        hits = find_rls_column_uses(table_tml, {"ZIPCODE"})
        assert len(hits) == 1
        assert hits[0]["rule_name"] == "geo"
        assert hits[0]["column"] == "ZIPCODE"

    def test_no_rls_block_returns_empty(self):
        table_tml = {"table": {"name": "T"}}
        hits = find_rls_column_uses(table_tml, {"ZIPCODE"})
        assert hits == []

    def test_column_not_referenced_returns_empty(self):
        table_tml = {
            "table": {
                "rls_rules": {
                    "table_paths": [{"id": "T_1", "table": "T", "column": ["NAME"]}],
                    "rules": [{"name": "x", "expr": "[T_1::NAME] != ''"}],
                }
            }
        }
        hits = find_rls_column_uses(table_tml, {"ZIPCODE"})
        assert hits == []


from ts_cli.report.tml_probes import find_alert_column_uses


class TestFindRlsPathUses:
    """Rules on another Table that reach the source Table ORDERS."""

    def _hits(self, columns=("REGION",), name="REGIONS", source="ORDERS", **path):
        return find_rls_path_uses({"table": {"name": name, "rls_rules": {
            "table_paths": [{"id": "O_1", "table": "ORDERS", "column": ["REGION", "AMOUNT"],
                             "join_path": [{"join": ["j"]}], **path}],
            "rules": [{"name": "r", "expr": "[O_1::REGION] = ts_groups"}]}}}, source, columns)

    def test_a_path_to_the_column(self):
        (hit,) = self._hits()
        assert (hit["rule_name"], hit["column"]) == ("r", "REGION")

    def test_one_name_without_a_list(self):
        assert self._hits(column="REGION")

    def test_a_path_no_rule_uses_still_counts(self):
        (hit,) = self._hits(id="O_9")
        assert hit["rule_name"] is None

    def test_other_tables_and_columns(self):
        assert self._hits(columns=["ID"]) == self._hits(source="SALES") == []

    def test_any_column_for_a_whole_table(self):
        assert self._hits(columns=None) and self._hits(columns=None, column=None)

    def test_a_table_of_the_same_name_counts_only_through_a_join(self):
        assert self._hits(name="ORDERS")
        assert self._hits(name="ORDERS", join_path=None) == []

    def test_no_rules(self):
        assert find_rls_path_uses({"table": {"name": "X"}}, "ORDERS", None) == []
        assert find_rls_path_uses({"model": {}}, "ORDERS", None) == []


class TestTableColumnUses:
    TABLE = {"table": {"name": "ORDERS", "columns": [
        {"name": "Region", "db_column_name": "REGION_CD"}, {"name": "Bare"},
        {"name": "Amount", "properties": {"currency_type": {"column": "Region"}}},
        {"name": "Tax", "properties": {"currency_type": {"iso_code": "EUR"}}}],
        "joins_with": [{"name": "j", "on": "[ORDERS::Region] = [REGIONS::ID]"}, {"name": "k"}]}}

    def test_warehouse_name(self):
        assert warehouse_name(self.TABLE, "Region") == "REGION_CD"
        assert warehouse_name(self.TABLE, "Bare") is warehouse_name(self.TABLE, "None") is None
        assert warehouse_name({}, "Region") is None

    def test_currency(self):
        assert find_currency_uses(self.TABLE, ["Region"]) == ["Amount"]
        assert find_currency_uses(self.TABLE, ["Tax"]) == find_currency_uses({}, ["Region"]) == []

    def test_joins(self):
        assert find_table_join_uses(self.TABLE, "ORDERS", ["Region"]) == ["j"]
        assert find_table_join_uses(self.TABLE, "REGIONS", ["ID", "x"]) == ["j"]
        assert find_table_join_uses(self.TABLE, "REGIONS", ["Region"]) == []
        assert find_table_join_uses({}, "ORDERS", ["Region"]) == []


class TestFindAlertColumnUses:
    def test_finds_alert_filtering_on_column(self):
        alert_tml = {
            "monitor_alert": [{
                "guid": "a-1", "name": "Alert 1",
                "metric_id": {"pinboard_viz_id": {"viz_id": "v-1"}},
                "personalised_view_info": {
                    "filters": [
                        {"column": ["TEST_MODEL::Customer Zipcode"]},
                        {"column": ["TEST_MODEL::Other Column"]},
                    ]
                }
            }]
        }
        hits = find_alert_column_uses(alert_tml, {"Customer Zipcode"}, source_model_name="TEST_MODEL")
        assert len(hits) == 1
        assert hits[0]["alert_guid"] == "a-1"
        assert hits[0]["column"] == "Customer Zipcode"

    def test_ignores_alerts_on_other_models(self):
        alert_tml = {
            "monitor_alert": [{
                "guid": "a-1", "name": "Alert 1",
                "metric_id": {"pinboard_viz_id": {"viz_id": "v-1"}},
                "personalised_view_info": {
                    "filters": [{"column": ["OTHER_MODEL::Customer Zipcode"]}]
                }
            }]
        }
        hits = find_alert_column_uses(alert_tml, {"Customer Zipcode"}, source_model_name="TEST_MODEL")
        assert hits == []

    def test_empty_alert_tml(self):
        hits = find_alert_column_uses({}, {"X"}, source_model_name=None)
        assert hits == []


from ts_cli.report.tml_probes import find_alias_column_uses


class TestFindAliasColumnUses:
    def test_finds_alias_for_target_column(self):
        alias_tml = {
            "column_alias": {
                "model": {"name": "M", "fqn": "m-guid"},
                "columns": [
                    {"name": "Customer Zipcode", "locales": [{"name": "de-DE"}, {"name": "en-AU"}]},
                    {"name": "Order ID", "locales": [{"name": "en-AU"}]},
                ],
            }
        }
        hits = find_alias_column_uses(alias_tml, {"Customer Zipcode"})
        assert len(hits) == 1
        assert hits[0]["name"] == "Customer Zipcode"
        assert hits[0]["locale_count"] == 2

    def test_no_aliases_for_column(self):
        alias_tml = {
            "column_alias": {
                "model": {"name": "M"},
                "columns": [{"name": "Order ID", "locales": []}],
            }
        }
        hits = find_alias_column_uses(alias_tml, {"Customer Zipcode"})
        assert hits == []

    def test_empty_alias_tml(self):
        hits = find_alias_column_uses({}, {"X"})
        assert hits == []


from ts_cli.report.tml_probes import (
    find_join_column_uses,
    find_ai_surface_uses,
)


class TestFindJoinColumnUses:
    def test_finds_column_in_join_on(self):
        model_tml = {
            "model": {
                "model_tables": [{
                    "name": "ORDERS",
                    "joins_with": [
                        {"name": "j1", "on": "[ORDERS::CUSTOMER_ID] = [CUSTOMERS::ID]"},
                    ],
                }],
            }
        }
        hits = find_join_column_uses(model_tml, {"CUSTOMER_ID"})
        assert len(hits) == 1
        assert hits[0]["table"] == "ORDERS"
        assert hits[0]["join"] == "j1"

    def test_no_match(self):
        model_tml = {"model": {"model_tables": [{"name": "X", "joins_with": []}]}}
        assert find_join_column_uses(model_tml, {"Y"}) == []


class TestFindAiSurfaceUses:
    def test_finds_column_in_data_model_instructions(self):
        model_tml = {
            "model": {
                "model_instructions": {
                    "data_model_instructions": "Always filter by [Customer Zipcode] when computing regional totals.",
                },
                "columns": [],
            }
        }
        hits = find_ai_surface_uses(model_tml, {"Customer Zipcode"})
        assert any(h["surface"] == "data_model_instructions" for h in hits)

    def test_finds_column_in_synonyms(self):
        model_tml = {
            "model": {
                "columns": [{"name": "Customer Zipcode", "properties": {"synonyms": ["zip"]}}],
            }
        }
        hits = find_ai_surface_uses(model_tml, {"Customer Zipcode"})
        assert any(h["surface"] == "synonyms" for h in hits)

    def test_no_ai_uses(self):
        model_tml = {"model": {"columns": []}}
        assert find_ai_surface_uses(model_tml, {"X"}) == []


from ts_cli.report.tml_probes import (
    find_formula_column_uses,
    find_model_filter_column_uses,
    find_sql_view_column_uses,
)


class TestFindFormulaColumnUses:
    def test_finds_physical_column_in_formula_expr(self):
        model_tml = {
            "model": {
                "formulas": [
                    {"id": "f1", "name": "Unique Franchises", "expr": "unique count [franchiseID]"},
                    {"id": "f2", "name": "Revenue", "expr": "sum [revenue]"},
                ],
            }
        }
        hits = find_formula_column_uses(model_tml, "franchiseID")
        assert len(hits) == 1
        assert hits[0]["formula_id"] == "f1"
        assert hits[0]["name"] == "Unique Franchises"

    def test_case_insensitive_match(self):
        model_tml = {"model": {"formulas": [{"id": "f1", "name": "X", "expr": "[FranchiseID]"}]}}
        assert len(find_formula_column_uses(model_tml, "franchiseid")) == 1

    def test_no_formulas_returns_empty(self):
        assert find_formula_column_uses({"model": {}}, "franchiseID") == []

    def test_empty_physical_column_returns_empty(self):
        model_tml = {"model": {"formulas": [{"id": "f1", "name": "X", "expr": "[anything]"}]}}
        assert find_formula_column_uses(model_tml, "") == []


class TestFindModelFilterColumnUses:
    def test_finds_column_in_model_filter(self):
        model_tml = {
            "model": {
                "filters": [{"column": "STATUS", "oper": "EQ", "values": ["ACTIVE"]}],
            }
        }
        hits = find_model_filter_column_uses(model_tml, {"STATUS"})
        assert len(hits) == 1
        assert hits[0]["column"] == "STATUS"

    def test_no_filters_returns_empty(self):
        assert find_model_filter_column_uses({"model": {}}, {"STATUS"}) == []

    def test_column_not_targeted_returns_empty(self):
        model_tml = {"model": {"filters": [{"column": "OTHER"}]}}
        assert find_model_filter_column_uses(model_tml, {"STATUS"}) == []


class TestFindSqlViewColumnUses:
    def test_finds_column_in_sql_query(self):
        doc = {"guid": "sv-1", "sql_view": {"name": "V", "sql_query": "SELECT franchiseID FROM t"}}
        hit = find_sql_view_column_uses(doc, "franchiseID")
        assert hit is not None
        assert hit["guid"] == "sv-1"
        assert hit["in_sql"] is True
        assert hit["in_output_columns"] is False

    def test_finds_column_in_output_columns(self):
        doc = {
            "guid": "sv-1",
            "sql_view": {
                "name": "V", "sql_query": "SELECT * FROM t",
                "sql_view_columns": [{"sql_output_column": "franchiseID"}],
            },
        }
        hit = find_sql_view_column_uses(doc, "franchiseID")
        assert hit is not None
        assert hit["in_output_columns"] is True

    def test_no_sql_view_block_returns_none(self):
        assert find_sql_view_column_uses({"guid": "sv-1"}, "franchiseID") is None

    def test_column_not_referenced_returns_none(self):
        doc = {"guid": "sv-1", "sql_view": {"name": "V", "sql_query": "SELECT other FROM t"}}
        assert find_sql_view_column_uses(doc, "franchiseID") is None
