"""Tests for ts_cli.sv_translate — Semantic View formula translation orchestrator.

Tests the orchestrator-level concerns: column classification, identifier
resolution with facts/metrics, semi-additive wrapping, window handling,
USING relationships. SQL-level function mapping is tested in test_sv_sql.py.
"""
from __future__ import annotations

import pytest

from ts_cli.sv_parse import parse_sv_ddl
from ts_cli.formula_common import bare_column_name
from ts_cli.sv_translate import (
    fact_column_type,
    _find_over_split,
    _is_simple_agg,
    _parse_window_spec,
    _unwrap_agg,
    make_resolver,
    translate_sv_formulas,
)


# ---------------------------------------------------------------------------
# Fixtures — minimal parsed SV structures
# ---------------------------------------------------------------------------

def _parsed_workforce():
    """Minimal parsed SV matching the COMPANY_WORKFORCE test fixture."""
    return {
        "view_name": "AGENT_SKILLS.TEST.COMPANY_WORKFORCE_SV",
        "database": "AGENT_SKILLS",
        "schema": "TEST",
        "name": "COMPANY_WORKFORCE_SV",
        "comment": "Company workforce analytics",
        "tables": [
            {"fqn": "AGENT_SKILLS.TEST.COMPANIES", "name": "COMPANIES",
             "alias": "companies", "primary_key": ["COMPANY_ID"],
             "comment": "Parent company master data",
             "synonyms": None, "sample_values": None, "is_enum": False,
             "subquery": None, "range_constraints": None},
            {"fqn": "AGENT_SKILLS.TEST.EMPLOYEES", "name": "EMPLOYEES",
             "alias": "employees", "primary_key": ["EMPLOYEE_ID"],
             "comment": "Employee records", "synonyms": None,
             "sample_values": None, "is_enum": False, "subquery": None,
             "range_constraints": None},
        ],
        "relationships": [
            {"name": "EMPLOYEES_TO_COMPANIES",
             "from_table": "EMPLOYEES", "from_column": "COMPANY_ID",
             "to_table": "COMPANIES", "to_column": "COMPANY_ID",
             "join_type": "equi"},
        ],
        "dimensions": [
            {"source_table": "COMPANIES", "source_column": "COMPANY_ID",
             "alias_table": "companies", "alias_name": "COMPANY_ID",
             "expr": None, "block": "dimensions",
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "COMPANIES", "source_column": "COMPANY_NAME",
             "alias_table": "companies", "alias_name": "COMPANY_NAME",
             "expr": None, "block": "dimensions",
             "comment": "The registered company name",
             "synonyms": ["Company", "Organisation"],
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "EMPLOYEES", "source_column": "DEPARTMENT",
             "alias_table": "employees", "alias_name": "DEPARTMENT",
             "expr": None, "block": "dimensions",
             "comment": "Department the employee belongs to",
             "synonyms": ["Team", "Division"],
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "facts": [
            {"source_table": "EMPLOYEES", "source_column": "TENURE_MONTHS",
             "alias_table": "employees", "alias_name": "tenure_months",
             "expr": "DATEDIFF(month, HIRE_DATE, CURRENT_DATE())",
             "block": "facts",
             "comment": "Months since hired", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "EMPLOYEES", "source_column": "SALARY_BAND",
             "alias_table": "employees", "alias_name": "salary_band",
             "expr": "CASE WHEN SALARY >= 90000 THEN 'Senior' "
                     "WHEN SALARY >= 70000 THEN 'Mid' ELSE 'Junior' END",
             "block": "facts",
             "comment": "Salary classification band", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "metrics": [
            {"source_table": "EMPLOYEES", "source_column": "HEADCOUNT",
             "alias_table": "employees", "alias_name": "headcount",
             "expr": "COUNT(EMPLOYEE_ID)", "block": "metrics",
             "comment": "Total employees",
             "synonyms": ["Employee Count", "Staff Count"],
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "EMPLOYEES", "source_column": "TOTAL_SALARY",
             "alias_table": "employees", "alias_name": "total_salary",
             "expr": "SUM(SALARY)", "block": "metrics",
             "comment": "Sum of salaries", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "EMPLOYEES", "source_column": "AVG_TENURE",
             "alias_table": "employees", "alias_name": "avg_tenure",
             "expr": "AVG(employees.tenure_months)", "block": "metrics",
             "comment": "Avg tenure in months", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "custom_instructions": None,
        "verified_queries": [],
        "extension": None,
        "warnings": [],
        "unsupported": [],
    }


def _parsed_passthrough_fact():
    """Parsed SV with a passthrough fact and a computed fact on one table.

    The passthrough fact (`expr is None`) aliases a physical column; the computed
    fact is a genuine formula. BL-178 defect 1 hinges on the two resolving
    differently.
    """
    return {
        "view_name": "TPCDS.PUBLIC.PROBE", "database": "TPCDS",
        "schema": "PUBLIC", "name": "PROBE", "comment": None,
        "tables": [
            {"fqn": "TPCDS.PUBLIC.STORE_SALES", "name": "STORE_SALES",
             "alias": "store_sales", "primary_key": ["SS_ITEM_SK"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
        ],
        "relationships": [],
        "dimensions": [],
        "facts": [
            {"source_table": "STORE_SALES",
             "source_column": "ss_ext_sales_price",
             "alias_table": "store_sales",
             "alias_name": "ss_ext_sales_price",
             "expr": None, "block": "facts", "comment": None,
             "synonyms": None, "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "STORE_SALES", "source_column": "net_line",
             "alias_table": "store_sales", "alias_name": "net_line",
             "expr": "store_sales.ss_ext_sales_price - 1",
             "block": "facts", "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "is_filter": False,
             "is_private": False, "cortex_search_service": None},
        ],
        "metrics": [],
        "custom_instructions": None, "verified_queries": [],
        "extension": None, "warnings": [], "unsupported": [],
    }


def _parsed_renamed_passthrough():
    """A RENAMED passthrough fact plus a non-renamed one, on one table.

    PR #424 review F1: `alias_name` is the physical column for a passthrough, so
    the construct was indexed ONLY under that column and a reference by its
    declared name (`store_sales.revenue`) missed both indexes.
    """
    def _f(declared, physical):
        return {"source_table": "STORE_SALES", "source_column": declared,
                "alias_table": "store_sales", "alias_name": physical,
                "expr": None, "block": "facts", "comment": None,
                "synonyms": None, "sample_values": None, "is_enum": False,
                "is_filter": False, "is_private": False,
                "cortex_search_service": None}
    return {
        "view_name": "T.P.RENAMED", "database": "T", "schema": "P",
        "name": "RENAMED", "comment": None,
        "tables": [
            {"fqn": "T.P.STORE_SALES", "name": "STORE_SALES",
             "alias": "store_sales", "primary_key": ["SS_ITEM_SK"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
        ],
        "relationships": [], "dimensions": [],
        "facts": [_f("revenue", "ss_ext_sales_price"),
                  _f("ss_net_profit", "ss_net_profit")],
        "metrics": [],
        "custom_instructions": None, "verified_queries": [],
        "extension": None, "warnings": [], "unsupported": [],
    }


def _parsed_degenerate_group():
    """Inner metric aggregates the very column the double-agg would group by.

    `group_count ( [COMPANIES::COMPANY_ID] , [COMPANIES::COMPANY_ID] )` is 1 for
    every group — silently wrong rather than loudly wrong (PR #424 review F6).
    """
    return {
        "view_name": "T.P.DEGEN", "database": "T", "schema": "P",
        "name": "DEGEN", "comment": None,
        "tables": [
            {"fqn": "T.P.COMPANIES", "name": "COMPANIES", "alias": "companies",
             "primary_key": ["COMPANY_ID"], "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "subquery": None,
             "range_constraints": None},
            {"fqn": "T.P.EMPLOYEES", "name": "EMPLOYEES", "alias": "employees",
             "primary_key": ["EMPLOYEE_ID"], "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "subquery": None,
             "range_constraints": None},
        ],
        "relationships": [
            {"name": "E_TO_C", "from_table": "EMPLOYEES",
             "from_column": "COMPANY_ID", "to_table": "COMPANIES",
             "to_column": "COMPANY_ID", "join_type": "equi"},
        ],
        "dimensions": [], "facts": [],
        "metrics": [
            # simple aggregate -> the `col_info` arm of the guard
            {"source_table": "COMPANIES", "source_column": "COMPANY_TALLY",
             "alias_table": "companies", "alias_name": "COMPANY_TALLY",
             "expr": "COUNT(companies.COMPANY_ID)", "block": "metrics",
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            # NOT a simple aggregate (trailing arithmetic), so `col_info` is None
            # and only the full-`group_aggregate`-form arm of the guard can catch
            # it — the arm N3 flagged as untested.
            {"source_table": "COMPANIES", "source_column": "TALLY_SCALED",
             "alias_table": "companies", "alias_name": "TALLY_SCALED",
             "expr": "COUNT(companies.COMPANY_ID) * 1", "block": "metrics",
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "custom_instructions": None, "verified_queries": [],
        "extension": None, "warnings": [], "unsupported": [],
    }


def _parsed_dimension_shapes():
    """All three dimension shapes on one table, for resolution by declared name.

    PR #424 re-review N1: `_index_constructs` covered facts and metrics only, so a
    renamed DIMENSION referenced by its declared name fell through to
    assumed-physical and emitted a column that does not exist. Reproducible from
    ts-from-snowflake-dunder.md (`DM_CATEGORY.CATEGORY as dm_category.CATEGORY_NAME`
    referenced as `PARTITION BY dm_category.category`).
    """
    def _d(declared, physical, expr, synonyms=None):
        return {"source_table": "T", "source_column": declared,
                "alias_table": "t", "alias_name": physical, "expr": expr,
                "block": "dimensions", "comment": None, "synonyms": synonyms,
                "sample_values": None, "is_enum": False, "is_filter": False,
                "is_private": False, "cortex_search_service": None}
    return {
        "view_name": "D.P.V", "database": "D", "schema": "P", "name": "V",
        "comment": None,
        "tables": [
            {"fqn": "D.P.T", "name": "T", "alias": "t", "primary_key": ["ID"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
        ],
        "relationships": [],
        "dimensions": [
            # 1. renamed passthrough — declared name != physical column
            _d("CATEGORY", "CATEGORY_NAME", None),
            # 2. plain passthrough — the two names coincide
            _d("PLAIN", "PLAIN", None),
            # 3. bare-column rename — the physical column is the EXPRESSION
            _d("RENAMED_BARE", "RENAMED_BARE", "ID"),
            # 4. computed — becomes a formula, referenced by minted id
            _d("COMPUTED", "COMPUTED", "CONCAT(t.A, ', ', t.B)", ["Full Name"]),
        ],
        "facts": [], "metrics": [],
        "custom_instructions": None, "verified_queries": [],
        "extension": None, "warnings": [], "unsupported": [],
    }


def _parsed_same_table_ratio():
    """The BL-194 shape — a same-table ratio of two simple-aggregate metrics."""
    def _m(name, expr):
        return {"source_table": "ORDERS", "source_column": name,
                "alias_table": "orders", "alias_name": name, "expr": expr,
                "block": "metrics", "comment": None, "synonyms": None,
                "sample_values": None, "is_enum": False, "is_filter": False,
                "is_private": False, "cortex_search_service": None}
    return {
        "view_name": "T.P.ORD", "database": "T", "schema": "P", "name": "ORD",
        "comment": None,
        "tables": [
            {"fqn": "T.P.ORDERS", "name": "ORDERS", "alias": "orders",
             "primary_key": ["ID"], "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "subquery": None,
             "range_constraints": None},
        ],
        "relationships": [],
        "dimensions": [
            {"source_table": "ORDERS", "source_column": "ID",
             "alias_table": "orders", "alias_name": "ID", "expr": None,
             "block": "dimensions", "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "is_filter": False,
             "is_private": False, "cortex_search_service": None},
        ],
        "facts": [],
        "metrics": [_m("TOTAL_REV", "SUM(AMOUNT)"),
                    _m("ORDER_COUNT", "COUNT(QTY)"),
                    _m("AOV", "orders.TOTAL_REV / orders.ORDER_COUNT")],
        "custom_instructions": None, "verified_queries": [],
        "extension": None, "warnings": [], "unsupported": [],
    }


def _parsed_passthrough_metric():
    """A metric whose right-hand side is a bare physical column (`expr is None`).

    PR #424 review F8: `_translate_metric` had no expr-is-None branch, so this
    crashed with a raw `AttributeError: 'NoneType' object has no attribute
    'strip'` instead of being skipped with a reason.
    """
    return {
        "view_name": "T.P.PT", "database": "T", "schema": "P", "name": "PT",
        "comment": None,
        "tables": [
            {"fqn": "T.P.ORDERS", "name": "ORDERS", "alias": "orders",
             "primary_key": ["ID"], "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "subquery": None,
             "range_constraints": None},
        ],
        "relationships": [], "dimensions": [], "facts": [],
        "metrics": [
            {"source_table": "ORDERS", "source_column": "amt",
             "alias_table": "orders", "alias_name": "AMOUNT",
             "expr": None, "block": "metrics", "comment": None,
             "synonyms": None, "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "custom_instructions": None, "verified_queries": [],
        "extension": None, "warnings": [], "unsupported": [],
    }


def _parsed_cyclic_metrics():
    """Two related tables whose metrics reference each other (invalid SV, but a
    hand-written DDL can express it). Guards step 3's nested resolver."""
    def _m(table, name, expr):
        return {"source_table": table.upper(), "source_column": name,
                "alias_table": table, "alias_name": name, "expr": expr,
                "block": "metrics", "comment": None, "synonyms": None,
                "sample_values": None, "is_enum": False, "is_filter": False,
                "is_private": False, "cortex_search_service": None}
    return {
        "view_name": "DB.S.CYCLE", "database": "DB", "schema": "S",
        "name": "CYCLE", "comment": None,
        "tables": [
            {"fqn": "DB.S.A", "name": "A", "alias": "a", "primary_key": ["A_ID"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
            {"fqn": "DB.S.B", "name": "B", "alias": "b", "primary_key": ["B_ID"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
        ],
        "relationships": [
            {"name": "B_TO_A", "from_table": "B", "from_column": "A_ID",
             "to_table": "A", "to_column": "A_ID", "join_type": "equi"},
        ],
        "dimensions": [], "facts": [],
        "metrics": [_m("a", "M_A", "SUM(b.M_B)"), _m("b", "M_B", "SUM(a.M_A)")],
        "custom_instructions": None, "verified_queries": [],
        "extension": None, "warnings": [], "unsupported": [],
    }


def _parsed_semi_additive():
    """Parsed SV with semi-additive metrics."""
    return {
        "view_name": "DB.S.STOCK_SV",
        "database": "DB", "schema": "S", "name": "STOCK_SV",
        "comment": None,
        "tables": [
            {"fqn": "DB.S.INVENTORY", "name": "INVENTORY",
             "alias": "inv", "primary_key": ["ID"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
        ],
        "relationships": [],
        "dimensions": [
            {"source_table": "INVENTORY", "source_column": "DATE",
             "alias_table": "inv", "alias_name": "DATE",
             "expr": None, "block": "dimensions",
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "facts": [],
        "metrics": [
            {"source_table": "INVENTORY", "source_column": "CLOSING_STOCK",
             "alias_table": "inv", "alias_name": "closing_stock",
             "expr": "SUM(inv.QUANTITY)",
             "block": "metrics",
             "semi_additive": {
                 "order_col": "INVENTORY.BALANCE_DATE",
                 "direction": "asc", "nulls": "last",
             },
             "comment": "Latest inventory", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "INVENTORY", "source_column": "OPENING_STOCK",
             "alias_table": "inv", "alias_name": "opening_stock",
             "expr": "SUM(inv.QUANTITY)",
             "block": "metrics",
             "semi_additive": {
                 "order_col": "INVENTORY.BALANCE_DATE",
                 "direction": "desc", "nulls": "last",
             },
             "comment": "Earliest inventory", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "custom_instructions": None,
        "verified_queries": [],
        "extension": None,
        "warnings": [],
        "unsupported": [],
    }


def _parsed_window():
    """Parsed SV with a window/LOD metric."""
    return {
        "view_name": "DB.S.SALES_SV",
        "database": "DB", "schema": "S", "name": "SALES_SV",
        "comment": None,
        "tables": [
            {"fqn": "DB.S.ORDERS", "name": "ORDERS",
             "alias": "orders", "primary_key": ["ID"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
            {"fqn": "DB.S.REGIONS", "name": "REGIONS",
             "alias": "regions", "primary_key": ["REGION_ID"],
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "subquery": None, "range_constraints": None},
        ],
        "relationships": [],
        "dimensions": [],
        "facts": [],
        "metrics": [
            {"source_table": "ORDERS", "source_column": "REGIONAL_TOTAL",
             "alias_table": "orders", "alias_name": "regional_total",
             "expr": "SUM(orders.AMOUNT) OVER (PARTITION BY regions.REGION)",
             "block": "metrics",
             "comment": "Sum by region", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
            {"source_table": "ORDERS", "source_column": "GRAND_TOTAL",
             "alias_table": "orders", "alias_name": "grand_total",
             "expr": "SUM(orders.AMOUNT) OVER ()",
             "block": "metrics",
             "comment": "Grand total", "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "custom_instructions": None,
        "verified_queries": [],
        "extension": None,
        "warnings": [],
        "unsupported": [],
    }


def _parsed_using():
    """Parsed SV with a USING relationship metric."""
    return {
        "view_name": "DB.S.TEST_SV",
        "database": "DB", "schema": "S", "name": "TEST_SV",
        "comment": None,
        "tables": [
            {"fqn": "DB.S.A", "name": "A", "alias": "a",
             "primary_key": ["ID"], "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "subquery": None,
             "range_constraints": None},
            {"fqn": "DB.S.B", "name": "B", "alias": "b",
             "primary_key": ["ID"], "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False, "subquery": None,
             "range_constraints": None},
        ],
        "relationships": [
            {"name": "A_TO_B", "from_table": "A", "from_column": "FK",
             "to_table": "B", "to_column": "PK", "join_type": "equi"},
        ],
        "dimensions": [
            {"source_table": "A", "source_column": "ID",
             "alias_table": "a", "alias_name": "ID",
             "expr": None, "block": "dimensions",
             "comment": None, "synonyms": None, "sample_values": None,
             "is_enum": False, "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "facts": [],
        "metrics": [
            {"source_table": "A", "source_column": "TOTAL",
             "alias_table": "a", "alias_name": "total",
             "expr": "SUM(a.AMOUNT)",
             "using_relationship": "A_TO_B",
             "block": "metrics",
             "comment": None, "synonyms": None,
             "sample_values": None, "is_enum": False,
             "is_filter": False, "is_private": False,
             "cortex_search_service": None},
        ],
        "custom_instructions": None,
        "verified_queries": [],
        "extension": None,
        "warnings": [],
        "unsupported": [],
    }


# ---------------------------------------------------------------------------
# Helper unit tests
# ---------------------------------------------------------------------------

class TestHelpers:
    def test_is_simple_agg_sum(self):
        assert _is_simple_agg("SUM(SALARY)") == "SUM"

    def test_is_simple_agg_count(self):
        assert _is_simple_agg("COUNT(EMPLOYEE_ID)") == "COUNT"

    def test_is_simple_agg_avg(self):
        assert _is_simple_agg("AVG(emp.COL)") == "AVERAGE"

    def test_is_simple_agg_none_for_complex(self):
        assert _is_simple_agg("SUM(a.X) / COUNT(a.Y)") is None

    def test_is_simple_agg_none_for_none(self):
        assert _is_simple_agg(None) is None

    def test_is_simple_agg_none_for_nested(self):
        assert _is_simple_agg("SUM(CASE WHEN x THEN 1 END)") is None

    def test_unwrap_agg(self):
        fn, inner = _unwrap_agg("sum ( [T::X] )")
        assert fn == "sum"
        assert inner == "[T::X]"

    def test_unwrap_unique_count(self):
        fn, inner = _unwrap_agg("unique count ( [T::X] )")
        assert fn == "unique count"

    def test_find_over_split_present(self):
        pos = _find_over_split("SUM(a.X) OVER (PARTITION BY a.Y)")
        assert pos is not None
        assert pos == 9  # position of 'O' in OVER

    def test_find_over_split_absent(self):
        assert _find_over_split("SUM(a.X)") is None

    def test_find_over_in_string(self):
        assert _find_over_split("'OVER' = a.X") is None

    def test_find_over_nested(self):
        assert _find_over_split("SUM(IFF(a.X OVER 1, 0, 1))") is None

    def test_parse_window_spec_empty(self):
        spec = _parse_window_spec("")
        assert spec["partition_by"] == []
        assert spec["order_by"] == []
        assert spec["frame"] is None

    def test_parse_window_spec_partition(self):
        spec = _parse_window_spec("PARTITION BY region")
        assert spec["partition_by"] == ["region"]

    def test_parse_window_spec_order(self):
        spec = _parse_window_spec("ORDER BY date DESC")
        assert spec["order_by"] == [{"col": "date", "dir": "desc"}]


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------

class TestResolver:
    def test_bare_ident(self):
        parsed = _parsed_workforce()
        resolver = make_resolver(parsed, "employees")
        assert resolver("SALARY") == "[EMPLOYEES::SALARY]"

    def test_qualified_physical(self):
        parsed = _parsed_workforce()
        resolver = make_resolver(parsed, "employees")
        assert resolver("companies.COMPANY_NAME") == \
            "[COMPANIES::COMPANY_NAME]"

    def test_fact_reference(self):
        # BL-178 defect 2: the reference must be the `id` build-model mints —
        # `formula_<display title>` — not `formula_<sql token>`. Ground truth:
        # ts-from-snowflake-identifier-resolution.md:233.
        parsed = _parsed_workforce()
        resolver = make_resolver(parsed, "employees")
        assert resolver("employees.tenure_months") == \
            "[formula_Tenure Months]"

    def test_metric_reference(self):
        """Same-table metric-on-metric falls back to the inner metric's formula id.

        NOT an endorsement of the fallback — it pins current behaviour, and the
        behaviour is only half-right. The id is correct (that is BL-178 defect 2,
        fixed), but the reference resolves **only if the inner metric becomes a
        `formulas[]` entry**. A same-table reference to a *simple aggregate*
        (`SUM(col)`) resolves to a `columns[]` entry with an `aggregation:`, which
        has no formula id, so the reference dangles and I13 correctly fails the
        build. HEADCOUNT survives here only because `promote_duplicate_column_ids`
        promotes it (the Employee Id dimension claims the column_id first). The
        real fix is to inline the inner aggregation — **BL-194**.
        """
        parsed = _parsed_workforce()
        resolver = make_resolver(parsed, "employees")
        # BL-179: the declared name wins by default; the synonym
        # ('Employee Count') is an alternate NL name, not the identifier.
        assert resolver("employees.headcount") == "[formula_Headcount]"
        promoted = make_resolver(parsed, "employees", promote_synonym=True)
        assert promoted("employees.headcount") == "[formula_Employee Count]"

    def test_same_table_ratio_of_simple_aggs_fails_the_lint_gate(self):
        """The BL-194 shape, pinned so the limitation is visible in the suite.

        A same-table ratio of two simple-aggregate metrics dangles. This asserts
        the CURRENT (loud-failure) behaviour on purpose: when BL-194 lands this
        test must be replaced by one asserting the inlined expression, not
        deleted quietly.
        """
        from ts_cli.sv_build_model import build_model_tml_sv
        from ts_cli.tml_lint import lint_tml
        parsed = _parsed_same_table_ratio()
        translated = translate_sv_formulas(parsed)
        doc, _ = build_model_tml_sv(
            model_name="Orders", parsed=parsed, translated_doc=translated,
            tables={"ORDERS": {"name": "ORDERS", "fqn": "g"}})
        findings = [f for f in lint_tml(doc) if f.startswith("I13:")]
        # BOTH referents are simple aggregates on unique columns, so both stay
        # `columns[]` entries and both references dangle.
        assert len(findings) == 2
        assert any("formula_Total Rev" in f for f in findings)
        assert any("formula_Order Count" in f for f in findings)

    def test_passthrough_fact_resolves_to_physical_column(self):
        """BL-178 defect 1 — documented resolution order is physical-column-first.

        A fact whose expression IS a physical column (`expr` is None) aliases
        that column: step 1 of ts-from-snowflake-rules.md:585-593 applies and the
        reference must be `[TABLE::col]`. The pre-fix code checked the fact index
        first and emitted a formula id for a construct build-model emits as a
        plain `columns[]` entry — every TPC-DS measure dangled as a result.
        """
        parsed = _parsed_passthrough_fact()
        resolver = make_resolver(parsed, "store_sales")
        assert resolver("store_sales.ss_ext_sales_price") == \
            "[STORE_SALES::ss_ext_sales_price]"

    def test_computed_fact_still_resolves_to_formula_id(self):
        # The counterpart to the test above: only a *passthrough* fact takes
        # step 1. A computed fact is a formula and keeps step 2.
        parsed = _parsed_passthrough_fact()
        resolver = make_resolver(parsed, "store_sales")
        assert resolver("store_sales.net_line") == "[formula_Net Line]"

    def test_cyclic_metric_reference_terminates(self):
        """A cyclic SV must not recurse forever in step 3's nested resolver.

        Step 3 builds a resolver for the inner metric's own expression, so
        A-over-B-over-A would recurse without the `_resolving` guard. The guard
        bounds the nesting and breaks the cycle into a formula-id reference — a
        wrong answer for invalid input, never a crash, and never a dangling ref.
        """
        parsed = _parsed_cyclic_metrics()
        resolver = make_resolver(parsed, "a")
        out = resolver("b.M_B")            # terminates
        assert "[formula_M B]" in out      # the cycle broke into an id ref
        assert out.count("group_aggregate") == 2  # bounded, not runaway
        # the whole translate pass completes rather than raising RecursionError
        assert translate_sv_formulas(parsed)["stats"]["translated"] == 2

    def test_metric_on_metric_across_relationship_double_aggregates(self):
        """Step 3 — a metric reference across a relationship becomes `group_*`.

        Ground truth: ts-from-snowflake-rules.md "Double Aggregation
        (Metric-on-Metric)" and ts-from-snowflake-identifier-resolution.md:244.
        The grouping key is the PK on the parent (TO) side.
        """
        parsed = _parsed_workforce()
        resolver = make_resolver(parsed, "companies")
        assert resolver("employees.headcount") == (
            "group_count ( [EMPLOYEES::EMPLOYEE_ID] , [COMPANIES::COMPANY_ID] )")

    def test_double_aggregation_emits_the_review_marker(self):
        """ts-from-snowflake-rules.md "Double Aggregation (Metric-on-Metric)" / "Report line requirement" (:759-762) requires a 🔄 review marker on every
        double-aggregation formula — the grouping key and relationship direction
        have to be verified by hand (PR #424 review F5)."""
        parsed = _parsed_workforce()
        notes: list[str] = []
        resolver = make_resolver(parsed, "companies", annotations=notes)
        resolver("employees.headcount")
        assert any(n.startswith("🔄") for n in notes), notes
        assert any("EMPLOYEES_TO_COMPANIES" in n for n in notes), notes

    def test_degenerate_grouping_is_skipped_and_flagged(self):
        """Guard the case where the inner measure IS the grouping column.

        `group_count([COMPANIES::COMPANY_ID], [COMPANIES::COMPANY_ID])` counts 1
        per group — a plausible-looking formula with wrong numbers, which is worse
        than no formula. Skip the double-agg and say why (PR #424 review F6).
        """
        parsed = _parsed_degenerate_group()
        notes: list[str] = []
        resolver = make_resolver(parsed, "employees", annotations=notes)
        out = resolver("companies.company_tally")
        assert "group_count" not in out
        assert out == "[formula_Company Tally]"
        assert any("grouping column" in n for n in notes), notes

    def test_degenerate_grouping_full_form_arm_is_also_guarded(self):
        """The `group_aggregate` full-form arm of the F6 guard (N3).

        A non-simple inner expression takes the full form, where `col_info` is
        None and the shorthand arm cannot fire — so the guard has to re-check the
        translated expression's own references. Untested until now.
        """
        parsed = _parsed_degenerate_group()
        notes: list[str] = []
        resolver = make_resolver(parsed, "employees", annotations=notes)
        out = resolver("companies.tally_scaled")
        assert "group_aggregate" not in out
        assert out == "[formula_Tally Scaled]"
        assert any("reads only" in n and "grouping column" in n
                   for n in notes), notes

    def test_renamed_passthrough_resolves_by_declared_name(self):
        """PR #424 review F1 — index the construct under its DECLARED name too.

        `store_sales.revenue` is the only name the SV namespace gives the fact;
        resolving it as an assumed-physical column emitted
        `[STORE_SALES::revenue]`, a column that does not exist.
        """
        parsed = _parsed_renamed_passthrough()
        resolver = make_resolver(parsed, "store_sales")
        assert resolver("store_sales.revenue") == \
            "[STORE_SALES::ss_ext_sales_price]"

    def test_renamed_passthrough_still_resolves_by_physical_name(self):
        parsed = _parsed_renamed_passthrough()
        resolver = make_resolver(parsed, "store_sales")
        assert resolver("store_sales.ss_ext_sales_price") == \
            "[STORE_SALES::ss_ext_sales_price]"

    def test_renamed_passthrough_reference_is_flagged_not_silent(self):
        """The name-collision case must not silently aggregate another column.

        A renamed passthrough's declared name may ALSO be a real physical column
        on the same table — the resolver has no column inventory, so it cannot
        tell. It resolves to the construct (SV-namespace semantics) and annotates
        both candidates so the ambiguity reaches the translation log rather than
        the numbers.
        """
        parsed = _parsed_renamed_passthrough()
        notes: list[str] = []
        resolver = make_resolver(parsed, "store_sales", annotations=notes)
        resolver("store_sales.revenue")
        assert any("revenue" in n and "ss_ext_sales_price" in n for n in notes), \
            notes

    # --- dimensions: the same three-case resolution (N1) -------------------

    def test_renamed_dimension_resolves_by_declared_name(self):
        parsed = _parsed_dimension_shapes()
        notes: list[str] = []
        resolver = make_resolver(parsed, "t", annotations=notes)
        assert resolver("t.category") == "[T::CATEGORY_NAME]"
        assert any("CATEGORY_NAME" in n for n in notes), notes

    def test_renamed_dimension_resolves_by_physical_name_without_flag(self):
        parsed = _parsed_dimension_shapes()
        notes: list[str] = []
        resolver = make_resolver(parsed, "t", annotations=notes)
        assert resolver("t.CATEGORY_NAME") == "[T::CATEGORY_NAME]"
        assert notes == []

    def test_plain_passthrough_dimension_is_unchanged(self):
        parsed = _parsed_dimension_shapes()
        notes: list[str] = []
        resolver = make_resolver(parsed, "t", annotations=notes)
        assert resolver("t.PLAIN") == "[T::PLAIN]"
        assert notes == []

    def test_bare_column_rename_dimension_resolves_to_the_expression(self):
        # `T.RENAMED_BARE as ID` is emitted as a column on `ID`, not on
        # `RENAMED_BARE` — the physical column is the EXPRESSION here, not
        # `alias_name`, which is the declared name for this shape.
        parsed = _parsed_dimension_shapes()
        notes: list[str] = []
        resolver = make_resolver(parsed, "t", annotations=notes)
        assert resolver("t.renamed_bare") == "[T::ID]"
        assert any("ID" in n for n in notes), notes

    def test_computed_dimension_resolves_to_its_formula_id(self):
        # Previously `[T::computed]` — a column that does not exist, because a
        # computed dimension is a formula.
        parsed = _parsed_dimension_shapes()
        resolver = make_resolver(parsed, "t")
        assert resolver("t.computed") == "[formula_Computed]"
        promoted = make_resolver(parsed, "t", promote_synonym=True)
        assert promoted("t.computed") == "[formula_Full Name]"

    def test_unknown_name_on_a_table_with_dimensions_still_assumes_physical(self):
        # The assumed-physical fallback must survive — most references are to
        # columns no dimension block declares.
        parsed = _parsed_dimension_shapes()
        resolver = make_resolver(parsed, "t")
        assert resolver("t.SOME_OTHER_COL") == "[T::SOME_OTHER_COL]"

    def test_unrenamed_passthrough_reference_is_not_flagged(self):
        # No ambiguity when the declared name IS the physical column name.
        parsed = _parsed_renamed_passthrough()
        notes: list[str] = []
        resolver = make_resolver(parsed, "store_sales", annotations=notes)
        assert resolver("store_sales.ss_net_profit") == \
            "[STORE_SALES::ss_net_profit]"
        assert notes == []

    def test_unknown_alias_raises(self):
        parsed = _parsed_workforce()
        resolver = make_resolver(parsed, "employees")
        with pytest.raises(Exception, match="unknown table alias"):
            resolver("nonexistent.COL")

    def test_roleplay_alias_resolves_to_distinct_nodes(self):
        # One physical USER table played by two aliases must resolve to distinct
        # role-play nodes, not collapse onto the shared physical name.
        parsed = {"tables": [
            {"alias": "CASE", "name": "CASE"},
            {"alias": "OWNER", "name": "USER"},
            {"alias": "RESOLVED_BY", "name": "USER"},
        ]}
        resolver = make_resolver(parsed, "case")
        assert resolver("owner.NAME") == "[OWNER::NAME]"
        assert resolver("resolved_by.NAME") == "[RESOLVED_BY::NAME]"
        # single-use physical table keeps its physical name as the node id
        assert resolver("case.ID") == "[CASE::ID]"


# ---------------------------------------------------------------------------
# Full orchestrator — workforce fixture
# ---------------------------------------------------------------------------

class TestPassthroughMetric:
    """PR #424 review F8 — a metric whose RHS is a bare physical column."""

    def test_passthrough_metric_is_skipped_not_crashed(self):
        result = translate_sv_formulas(_parsed_passthrough_metric())
        assert result["stats"]["translated"] == 0
        assert result["stats"]["skipped"] == 1
        skip = result["skipped"][0]
        assert skip["name"] == "amt"
        assert skip["block"] == "metrics"
        # the reason has to name the shape, not leak a Python error string
        assert "no aggregate" in skip["reason"]
        assert "NoneType" not in skip["reason"]


class TestTranslateWorkforce:
    def test_stats(self):
        result = translate_sv_formulas(_parsed_workforce())
        assert result["stats"]["total"] == 8  # 3 dims + 2 facts + 3 metrics
        assert result["stats"]["skipped"] == 0

    def test_dimension_column(self):
        result = translate_sv_formulas(_parsed_workforce())
        dim = next(t for t in result["translated"]
                   if t["name"] == "COMPANY_ID")
        assert dim["role"] == "dimension"
        assert dim["output_kind"] == "column"
        assert dim["column_type"] == "ATTRIBUTE"
        assert dim["table"] == "COMPANIES"

    def test_dimension_with_metadata(self):
        result = translate_sv_formulas(_parsed_workforce())
        dim = next(t for t in result["translated"]
                   if t["name"] == "COMPANY_NAME")
        assert dim["comment"] == "The registered company name"
        assert dim["synonyms"] == ["Company", "Organisation"]

    def test_fact_formula(self):
        result = translate_sv_formulas(_parsed_workforce())
        fact = next(t for t in result["translated"]
                    if t["name"] == "TENURE_MONTHS")
        assert fact["role"] == "fact"
        assert fact["output_kind"] == "formula"
        assert "diff_months" in fact["ts_expr"]
        assert "today ( )" in fact["ts_expr"]

    def test_fact_case(self):
        result = translate_sv_formulas(_parsed_workforce())
        fact = next(t for t in result["translated"]
                    if t["name"] == "SALARY_BAND")
        assert "if (" in fact["ts_expr"]
        assert "'Senior'" in fact["ts_expr"]

    def test_simple_agg_metric_column(self):
        result = translate_sv_formulas(_parsed_workforce())
        metric = next(t for t in result["translated"]
                      if t["name"] == "HEADCOUNT")
        assert metric["role"] == "metric"
        assert metric["output_kind"] == "column"
        assert metric["column_type"] == "MEASURE"
        assert metric["aggregation"] == "COUNT"

    def test_simple_agg_metric_sum(self):
        result = translate_sv_formulas(_parsed_workforce())
        metric = next(t for t in result["translated"]
                      if t["name"] == "TOTAL_SALARY")
        assert metric["aggregation"] == "SUM"
        assert metric["table"] == "EMPLOYEES"
        assert metric["column"] == "SALARY"

    def test_metric_on_fact_formula(self):
        result = translate_sv_formulas(_parsed_workforce())
        metric = next(t for t in result["translated"]
                      if t["name"] == "AVG_TENURE")
        assert metric["output_kind"] == "formula"
        assert metric["column_type"] == "MEASURE"
        # BL-178 defect 2: the reference is the id build-model mints, so this
        # asserts the full expression rather than a substring — a wrong-token
        # reference passed the old substring check for five weeks.
        assert metric["ts_expr"] == "average ( [formula_Tenure Months] )"


# ---------------------------------------------------------------------------
# Semi-additive metrics
# ---------------------------------------------------------------------------

class TestSemiAdditive:
    def test_asc_last_value(self):
        result = translate_sv_formulas(_parsed_semi_additive())
        m = next(t for t in result["translated"]
                 if t["name"] == "CLOSING_STOCK")
        assert "last_value" in m["ts_expr"]
        assert "query_groups" in m["ts_expr"]

    def test_desc_first_value(self):
        result = translate_sv_formulas(_parsed_semi_additive())
        m = next(t for t in result["translated"]
                 if t["name"] == "OPENING_STOCK")
        assert "first_value" in m["ts_expr"]


# ---------------------------------------------------------------------------
# Window / LOD metrics
# ---------------------------------------------------------------------------

class TestWindow:
    def test_partition_by(self):
        result = translate_sv_formulas(_parsed_window())
        m = next(t for t in result["translated"]
                 if t["name"] == "REGIONAL_TOTAL")
        assert "group_sum" in m["ts_expr"]
        assert "[REGIONS::REGION]" in m["ts_expr"]

    def test_empty_over(self):
        result = translate_sv_formulas(_parsed_window())
        m = next(t for t in result["translated"]
                 if t["name"] == "GRAND_TOTAL")
        assert "group_sum" in m["ts_expr"]
        assert "PARTITION" not in m["ts_expr"]


# ---------------------------------------------------------------------------
# USING relationship metrics
# ---------------------------------------------------------------------------

class TestUsing:
    def test_using_group_aggregate(self):
        result = translate_sv_formulas(_parsed_using())
        m = next(t for t in result["translated"]
                 if t["name"] == "TOTAL")
        assert "group_sum" in m["ts_expr"] or "group_aggregate" in m["ts_expr"]
        assert "B::PK" in m["ts_expr"]
        assert "query_filters" in m["ts_expr"]


class TestFactColumnType:
    """BL-181 — `_translate_fact` hardcoded ATTRIBUTE on both branches, so
    quantities, prices and profit were declared categorical. The SV's own
    `facts()` block is the signal: it holds row-level numeric values."""

    def _fact(self, expr):
        return {"source_table": "T", "source_column": "F", "alias_table": "t",
                "alias_name": "f", "expr": expr, "comment": None,
                "synonyms": [], "is_private": False}

    @pytest.mark.parametrize("expr", [
        None,                                   # passthrough physical column
        "t.amount",
        "t.qty * t.price",
        "t.revenue - t.cost",
        "t.a / t.b",
        "ABS(t.delta)",
        "ROUND(t.rate, 2)",
        "CASE WHEN t.flag THEN 1 ELSE 0 END",   # numeric CASE
    ])
    def test_numeric_facts_are_measures(self, expr):
        assert fact_column_type(self._fact(expr)) == "MEASURE"

    @pytest.mark.parametrize("expr", [
        "CONCAT(t.first, t.last)",
        "t.first || t.last",
        "TO_CHAR(t.d, 'YYYY')",
        "UPPER(t.code)",
        "SUBSTR(t.code, 1, 3)",
        "DATE_TRUNC(month, t.d)",
        "t.amount > 0",
        "t.status = 'X'",
        "CASE WHEN t.n > 1 THEN 'many' ELSE 'one' END",
    ])
    def test_non_numeric_facts_are_attributes(self, expr):
        assert fact_column_type(self._fact(expr)) == "ATTRIBUTE"

    def test_passthrough_fact_translates_as_a_measure_column(self):
        parsed = {"tables": [{"alias": "T", "name": "T", "primary_key": ["ID"]}],
                  "relationships": [], "dimensions": [], "metrics": [],
                  "facts": [self._fact(None)]}
        out = translate_sv_formulas(parsed)["translated"][0]
        assert out["output_kind"] == "column"
        assert out["column_type"] == "MEASURE"

    def test_string_fact_translates_as_an_attribute_formula(self):
        f = self._fact("CONCAT(t.a, t.b)")
        parsed = {"tables": [{"alias": "T", "name": "T", "primary_key": ["ID"]}],
                  "relationships": [], "dimensions": [], "metrics": [], "facts": [f]}
        out = translate_sv_formulas(parsed)["translated"][0]
        assert out["column_type"] == "ATTRIBUTE"


class TestTranslateRecordsNamingDecision:
    """The promotion decision is made once and recorded, so build-model reads
    it rather than being told a second time — two independent naming paths is
    the BL-178 defect-2 shape."""

    PARSED = {"tables": [{"alias": "T", "name": "T", "primary_key": ["ID"]}],
              "relationships": [], "facts": [], "metrics": [],
              "dimensions": [{"source_table": "T", "source_column": "STATUS",
                              "alias_table": "t", "alias_name": "status",
                              "expr": None, "comment": None,
                              "synonyms": ["State", "Condition"],
                              "is_private": False}]}

    def test_default_is_no_promotion(self):
        r = translate_sv_formulas(self.PARSED)
        assert r["options"]["promote_first_synonym"] is False
        assert r["translated"][0]["name"] == "STATUS"

    def test_opt_in_is_recorded(self):
        r = translate_sv_formulas(self.PARSED, promote_synonym=True)
        assert r["options"]["promote_first_synonym"] is True

    def test_synonyms_are_preserved_either_way(self):
        for flag in (False, True):
            r = translate_sv_formulas(self.PARSED, promote_synonym=flag)
            assert r["translated"][0]["synonyms"] == ["State", "Condition"]


# ---------------------------------------------------------------------------
# BL-213 — translating an unqualified derived metric
#
# A derived metric combines metrics that have already aggregated on their own
# entity, so each reference must point at what that metric is EMITTED as. The
# generic resolver always emits [formula_<id>], which DANGLES against a
# simple-agg metric (emitted as a plain column) — the BL-178 shape I13 rejects.
# ---------------------------------------------------------------------------

_D_DDL = """
create or replace semantic view SV_T
  tables ( F, T )
  relationships ( )
  dimensions ( F.PID as F.PRODUCT_ID )
  metrics (
    F.AMOUNT as SUM(F.LINE_TOTAL),
    F.AVG_ORDER_VALUE as DIV0(SUM(F.LINE_TOTAL), COUNT(DISTINCT F.OID)),
    T.TARGET_REVENUE as SUM(T.TARGET_AMOUNT),
    ATTAINMENT as F.AMOUNT / T.TARGET_REVENUE,
    RATIO_TO_FORMULA as F.AVG_ORDER_VALUE / T.TARGET_REVENUE
  );
"""


def _t(name: str) -> dict:
    out = translate_sv_formulas(parse_sv_ddl(_D_DDL))
    return next(e for e in out["translated"] if e["name"] == name)


# ---------------------------------------------------------------------------
# Audit 17.1 — every test above uses FULLY-QUALIFIED inner expressions
# (`SUM(F.LINE_TOTAL)`), so the unqualified form — which is the canonical
# Semantic View style and what the repo's own worked example uses — was
# untested, and BL-213 silently filed every such derived metric into skipped[].
# ---------------------------------------------------------------------------

_D_DDL_UNQUALIFIED = """
create or replace semantic view SV_U
  tables ( F, T )
  relationships ( )
  metrics (
    F.AMOUNT as SUM(LINE_TOTAL),
    T.TARGET_REVENUE as SUM(TARGET_AMOUNT),
    ATTAINMENT as F.AMOUNT / T.TARGET_REVENUE
  );
"""

_D_DDL_QUALIFIED = """
create or replace semantic view SV_Q
  tables ( F, T )
  relationships ( )
  metrics (
    F.AMOUNT as SUM(F.LINE_TOTAL),
    T.TARGET_REVENUE as SUM(T.TARGET_AMOUNT),
    ATTAINMENT as F.AMOUNT / T.TARGET_REVENUE
  );
"""


class TestDerivedMetricUnqualifiedInner:
    """A derived metric must survive an inner metric written the documented way."""

    def test_unqualified_inner_is_not_skipped(self):
        out = translate_sv_formulas(parse_sv_ddl(_D_DDL_UNQUALIFIED))
        assert [s["name"] for s in out["skipped"]] == [], (
            "derived metric skipped for an unqualified inner column: "
            f"{out['skipped']}"
        )
        assert "ATTAINMENT" in [e["name"] for e in out["translated"]]

    def test_unqualified_inner_resolves_to_the_inner_metrics_own_table(self):
        """The bare column must qualify to the INNER metric's table, not the
        derived metric's (which has none — it owns no entity)."""
        out = translate_sv_formulas(parse_sv_ddl(_D_DDL_UNQUALIFIED))
        expr = next(e for e in out["translated"] if e["name"] == "ATTAINMENT")["ts_expr"]
        assert "[F::LINE_TOTAL]" in expr, expr
        assert "[T::TARGET_AMOUNT]" in expr, expr

    def test_qualified_and_unqualified_agree(self):
        """Both spellings describe the same semantic view, so they must emit the
        same formula — this is the assertion that would have caught 17.1."""
        unq = translate_sv_formulas(parse_sv_ddl(_D_DDL_UNQUALIFIED))
        qual = translate_sv_formulas(parse_sv_ddl(_D_DDL_QUALIFIED))
        pick = lambda o: next(e for e in o["translated"] if e["name"] == "ATTAINMENT")["ts_expr"]
        assert pick(unq) == pick(qual)


class TestDerivedMetricTranslation:

    def test_nothing_skipped(self):
        assert translate_sv_formulas(parse_sv_ddl(_D_DDL))["skipped"] == []

    def test_emitted_as_a_measure_formula(self):
        e = _t("ATTAINMENT")
        assert e["output_kind"] == "formula" and e["column_type"] == "MEASURE"

    def test_simple_agg_reference_inlines_the_physical_aggregate(self):
        # AMOUNT is SUM(col) -> a plain columns[] entry, so there is no formula
        # id to point at, and ThoughtSpot REJECTS a display-name reference
        # ("Search did not find ..."). Its own aggregate is inlined instead.
        assert _t("ATTAINMENT")["ts_expr"] == (
            "sum ( [F::LINE_TOTAL] ) / sum ( [T::TARGET_AMOUNT] )")

    def test_computed_metric_reference_uses_the_formula_id(self):
        # AVG_ORDER_VALUE is a real formula, so the minted id is correct here
        assert _t("RATIO_TO_FORMULA")["ts_expr"] == (
            "[formula_Avg Order Value] / sum ( [T::TARGET_AMOUNT] )")

    def test_no_reference_dangles(self):
        """Every bracketed reference is either a physical TABLE::col or a
        declared formula id. A bare display name would import-fail."""
        import re
        out = translate_sv_formulas(parse_sv_ddl(_D_DDL))
        formulas = {f"formula_{e['name'].replace('_', ' ').title()}"
                    for e in out["translated"] if e["output_kind"] == "formula"}
        for e in out["translated"]:
            for ref in re.findall(r"\[([^\]]+)\]", e["ts_expr"] or ""):
                if "::" in ref:
                    continue
                assert ref in formulas, (
                    f"{ref!r} in {e['name']} is neither TABLE::col nor a "
                    f"declared formula id — ThoughtSpot will reject it")

    def test_qualified_metrics_still_translate(self):
        assert _t("AVG_ORDER_VALUE")["output_kind"] == "formula"
        assert _t("AMOUNT")["output_kind"] == "column"


class TestBareColumnName:
    """A rename must classify as a COLUMN, including qualified/quoted forms.

    `DM_DATE_DIM.DATE_VALUE as dm_date_dim."DATE"` was classified as *computed*
    and emitted as a formula, because the old pattern only matched an
    unqualified, unquoted identifier. On a date dimension whose only other
    references are join keys, that left the table with ZERO column_id entries and
    ThoughtSpot refused the import outright: "One or more tables have been added
    to the model without selecting any of their columns ... DM_DATE_DIM"
    (live, TEST_SV_DUNDER_MIFFLIN_SALES_INVENTORY, 2026-09-02).
    """

    def test_plain_identifier(self):
        assert bare_column_name("ORDER_ID") == "ORDER_ID"
        assert bare_column_name("  ORDER_ID  ") == "ORDER_ID"

    def test_quoted_identifier(self):
        assert bare_column_name('"DATE"') == "DATE"

    def test_qualified_and_quoted(self):
        assert bare_column_name('dm_date_dim."DATE"', "dm_date_dim") == "DATE"
        assert bare_column_name("dm_order.ORDER_DATE", "dm_order") == "ORDER_DATE"
        assert bare_column_name('"dm_order"."ORDER_DATE"', "dm_order") == "ORDER_DATE"

    def test_qualifier_must_match_the_construct_table(self):
        """A reference to a DIFFERENT table is not a rename of this one's column,
        so it must fall through to the formula path rather than silently emit a
        column on the wrong table."""
        assert bare_column_name("other_table.SOME_COL", "dm_order") is None

    def test_qualifier_ignored_when_no_alias_table_given(self):
        assert bare_column_name("anything.COL") == "COL"

    def test_real_expressions_are_not_bare_columns(self):
        for expr in ("CONCAT(a, b)", "A + B", "SUM(x)", "CASE WHEN x THEN 1 END",
                     "a.b.c", "", None, "COUNT(DISTINCT x)"):
            assert bare_column_name(expr) is None, expr

    def test_dimension_with_qualified_quoted_rename_emits_a_column(self):
        """End to end: the shape that broke the import must yield output_kind
        'column' with the physical column, not a formula."""
        parsed = {
            "tables": [{"fqn": "D.S.DM_DATE_DIM", "name": "DM_DATE_DIM",
                        "alias": "DM_DATE_DIM", "primary_key": ["DATE_VALUE"]}],
            "relationships": [],
            "dimensions": [{
                "source_table": "DM_DATE_DIM", "source_column": "DATE_VALUE",
                "alias_table": "dm_date_dim", "alias_name": "DATE_VALUE",
                "expr": 'dm_date_dim."DATE"', "block": "dimensions",
                "comment": None, "synonyms": [], "sample_values": [],
                "is_enum": False, "is_filter": False, "is_private": False,
                "cortex_search_service": None,
            }],
            "metrics": [], "facts": [],
        }
        out = translate_sv_formulas(parsed)
        e = out["translated"][0]
        assert e["output_kind"] == "column", e
        assert e["table"] == "DM_DATE_DIM"
        assert e["column"] == "DATE"          # the physical column, unquoted
        assert e["ts_expr"] is None


class TestFactDefaultAggregation:
    """A fact's Cortex Analyst ``default_aggregation`` lives only in the
    ``with extension (CA='…')`` JSON. Cortex Analyst answers a bare fact with it, so
    the Model column takes it too; without one, ThoughtSpot's SUM stands."""

    DDL = """create or replace semantic view SV
\ttables ( S as DB.SCH.SALES primary key (ID) )
\tfacts ( S.GROSS_PROFIT as gross - costs, S.COST_PER_ROW as costs, S.LABEL as UPPER(region),
\t        S.SPREAD as gross - costs )
\tdimensions ( S.REGION as region )
\tmetrics ( S.TOTAL_GROSS as SUM(s.gross) )
\twith extension (CA='{"tables":[{"name":"S","dimensions":[{"name":"REGION"}],"facts":[{"name":"COST_PER_ROW","default_aggregation":"avg"},{"name":"LABEL","default_aggregation":"max"},{"name":"SPREAD","default_aggregation":"median"}],"metrics":[{"name":"TOTAL_GROSS"}]}]}');"""

    def _facts(self, ddl=None):
        out = translate_sv_formulas(parse_sv_ddl(ddl or self.DDL))["translated"]
        return {e["name"]: e for e in out if e["role"] == "fact"}

    def test_declared_default_is_carried(self):
        f = self._facts()["COST_PER_ROW"]
        assert f["column_type"] == "MEASURE" and f["aggregation"] == "AVERAGE"
        assert any("default_aggregation 'avg'" in a for a in f["annotations"])

    def test_no_declared_default_keeps_sum(self):
        f = self._facts()["GROSS_PROFIT"]
        assert f["aggregation"] is None   # build-model writes SUM for a MEASURE

    def test_attribute_fact_ignores_a_declared_default(self):
        f = self._facts()["LABEL"]
        assert f["column_type"] == "ATTRIBUTE" and f["aggregation"] is None

    def test_unmappable_default_flagged_and_sum_kept(self):
        f = self._facts()["SPREAD"]
        assert f["aggregation"] is None
        assert any("'median'" in a and "kept SUM" in a for a in f["annotations"])

    def test_names_match_case_insensitively(self):
        ddl = self.DDL.replace('"name":"S"', '"name":"s"').replace('"COST_PER_ROW"', '"cost_per_row"')
        assert self._facts(ddl)["COST_PER_ROW"]["aggregation"] == "AVERAGE"

    def test_no_extension_changes_nothing(self):
        ddl = self.DDL.split("\twith extension")[0] + ";"
        assert all(f["aggregation"] is None for f in self._facts(ddl).values())

    def test_model_column_gets_the_aggregation(self):
        from ts_cli.sv_build_model import _column_props
        f = self._facts()["COST_PER_ROW"]
        assert _column_props(f, is_formula=True)["aggregation"] == "AVERAGE"
        g = self._facts()["GROSS_PROFIT"]
        assert _column_props(g, is_formula=True)["aggregation"] == "SUM"

    # BL-448: the CA extension names a fact by its DECLARED name. A pass-through fact
    # that renames its column (`S.UNIQUE_CUSTOMERS as s.customer_id`) parses with
    # alias_name = the physical column, and the lookup was keyed on that, so the
    # renamed fact lost its own default and could take another fact's.
    RENAMED = """create or replace semantic view SV
\ttables ( S as DB.SCH.SALES primary key (ID) )
\tfacts ( S.UNIQUE_CUSTOMERS as s.customer_id, S.TOTAL_COST as s.costs,
\t        S.COSTS as gross - margin )
\tdimensions ( S.REGION as region )
\twith extension (CA='{"tables":[{"name":"S","dimensions":[{"name":"REGION"}],"facts":[{"name":"UNIQUE_CUSTOMERS","default_aggregation":"count_distinct"},{"name":"COSTS","default_aggregation":"avg"}]}]}');"""

    def test_renamed_passthrough_fact_takes_its_own_default(self):
        f = self._facts(self.RENAMED)["UNIQUE_CUSTOMERS"]
        assert f["column_type"] == "MEASURE"
        assert any("default_aggregation 'count_distinct'" in a for a in f["annotations"]), f
        # The declared count_distinct was lost (summed) before BL-448; since BL-447
        # it is carried as a `unique count` formula, never a COUNT_DISTINCT column.
        assert f["output_kind"] == "formula", f
        assert f["ts_expr"] == "unique count ( [SALES::customer_id] )"

    def test_renamed_passthrough_fact_does_not_take_another_facts_default(self):
        facts = self._facts(self.RENAMED)
        # TOTAL_COST aliases physical column `costs`; the `avg` belongs to the fact
        # DECLARED as COSTS, which is a different construct.
        assert facts["TOTAL_COST"]["aggregation"] is None, facts["TOTAL_COST"]
        assert not any("default_aggregation" in a for a in facts["TOTAL_COST"]["annotations"])
        assert facts["COSTS"]["aggregation"] == "AVERAGE"


class TestDistinctCountFact:
    """BL-447 / I5: a fact Cortex Analyst answers with ``count_distinct`` becomes a
    ``unique count`` formula in every fact form. ``aggregation: COUNT_DISTINCT`` on a
    column, or on a formula that only wraps one, is stored as an ATTRIBUTE by
    ThoughtSpot on a text or date column (live 2026-10-29), so search lists the values
    instead of counting them, silently."""

    DDL = """create or replace semantic view SV
\ttables ( S as DB.SCH.SALES primary key (ID), C as DB.SCH.CUSTOMERS primary key (CUSTOMER_ID) )
\trelationships ( S_TO_C as S(CUSTOMER_ID) references C(CUSTOMER_ID) )
\tfacts ( S.UNIQUE_CUSTOMERS as s.customer_id, S.BUYER as customer_id,
\t        S.BASKET_KEY as order_id * 1000 + line_no, S.GROSS as gross,
\t        C.HEADCOUNT as c.customer_id )
\tdimensions ( S.REGION as region )
\tmetrics ( S.BUYERS as COUNT(DISTINCT s.buyer), S.ROW_BUYERS as COUNT(s.buyer),
\t          S.BASKETS as COUNT(DISTINCT s.basket_key) )
\twith extension (CA='{"tables":[{"name":"S","facts":[{"name":"UNIQUE_CUSTOMERS","default_aggregation":"count_distinct"},{"name":"BUYER","default_aggregation":"count_distinct"},{"name":"BASKET_KEY","default_aggregation":"count_distinct"},{"name":"GROSS","default_aggregation":"sum"}]},{"name":"C","facts":[{"name":"HEADCOUNT","default_aggregation":"count_distinct"}]}]}');"""

    TABLES = {"S": {"name": "SALES", "fqn": "guid-s"},
              "C": {"name": "CUSTOMERS", "fqn": "guid-c"}}

    def _out(self):
        return {e["name"]: e for e in translate_sv_formulas(parse_sv_ddl(self.DDL))["translated"]}

    def test_passthrough_fact_is_a_unique_count_formula(self):
        e = self._out()["UNIQUE_CUSTOMERS"]
        assert (e["output_kind"], e["column_type"], e["aggregation"]) == ("formula", "MEASURE", None)
        assert e["ts_expr"] == "unique count ( [SALES::customer_id] )"

    def test_renamed_fact_is_a_unique_count_formula(self):
        # `T.COL as col` used to be a formula `[SALES::customer_id]` carrying
        # aggregation COUNT_DISTINCT — the silent path (audit 9.1, path B).
        e = self._out()["BUYER"]
        assert (e["output_kind"], e["aggregation"]) == ("formula", None)
        assert e["ts_expr"] == "unique count ( [SALES::customer_id] )"

    def test_computed_fact_counts_its_expression(self):
        e = self._out()["BASKET_KEY"]
        assert e["aggregation"] is None
        assert e["ts_expr"].startswith("unique count ( ") and "[SALES::order_id]" in e["ts_expr"]

    def test_other_defaults_unchanged(self):
        e = self._out()["GROSS"]
        assert e["aggregation"] == "SUM" and e["ts_expr"] == "[SALES::gross]"

    def test_a_metric_over_the_fact_reads_its_row_value(self):
        # The fact's own formula is now an aggregate; `[formula_Buyer]` inside
        # COUNT(DISTINCT …) would nest one aggregate in another.
        # The reference is the bare column; COUNT(s.buyer) stays a formula because the
        # simple-aggregate classifier refuses a distinct-count fact's key (a physical
        # COUNT column on it is demoted on text, BL-265).
        out = self._out()
        assert out["BUYERS"]["ts_expr"] == "unique count ( [SALES::customer_id] )"
        assert out["ROW_BUYERS"]["output_kind"] == "formula", out["ROW_BUYERS"]
        assert out["ROW_BUYERS"]["ts_expr"] == "count ( [SALES::customer_id] )"
        assert "formula_" not in out["BASKETS"]["ts_expr"], out["BASKETS"]
        assert "[SALES::order_id]" in out["BASKETS"]["ts_expr"]

    def _model(self):
        from ts_cli.sv_build_model import build_model_tml_sv
        parsed = parse_sv_ddl(self.DDL)
        doc, info = build_model_tml_sv(
            model_name="Probe", parsed=parsed,
            translated_doc=translate_sv_formulas(parsed), tables=self.TABLES)
        return doc["model"], info

    def test_model_has_no_count_distinct_aggregation_and_lints_clean(self):
        from ts_cli.tml_lint import lint_tml
        model, _ = self._model()
        assert not [c for c in model["columns"]
                    if (c.get("properties") or {}).get("aggregation") == "COUNT_DISTINCT"]
        findings = lint_tml({"model": model})
        assert not [f for f in findings if f.startswith(("I5", "I1", "I13"))], findings
        by_name = {c["name"]: c for c in model["columns"]}
        uc = by_name["Unique Customers"]
        assert uc["formula_id"] == "formula_Unique Customers"
        assert uc["properties"]["aggregation"] == "SUM"
        assert uc["properties"]["index_type"] == "DONT_INDEX"

    def test_a_table_left_without_a_column_is_selected_again(self):
        # CUSTOMERS' only construct is the count; as a formula it leaves the table
        # with no column_id entry, which ThoughtSpot refuses at import.
        model, info = self._model()
        cust = [c for c in model["columns"] if str(c.get("column_id", "")).startswith("CUSTOMERS::")]
        assert cust == [{"name": "customer_id", "column_id": "CUSTOMERS::customer_id",
                         "properties": {"column_type": "ATTRIBUTE"}}], cust
        assert info["reselected_columns"] == ["customer_id"]
        # SALES keeps its own columns, so nothing is added there.
        assert all(not str(c.get("column_id", "")).startswith("SALES::customer_id")
                   for c in model["columns"])


class TestMetricOverPassthroughDistinctCountFact:
    """Review blocker on BL-447: a COUNT/MIN/MAX metric over a PASS-THROUGH distinct-count
    fact resolved the fact at step 1 to a bare `[T::c]`, so the simple-aggregate
    classifier made the metric a physical `column_id` measure (aggregation COUNT/MIN),
    which ThoughtSpot demotes on a text or date key (BL-265). Before BL-447 the fact
    itself held that column_id, so the metric was promoted to a formula (I8)."""

    DDL = """create or replace semantic view SV
\ttables ( O as DB.SCH.ORDERS primary key (ORDER_ID) )
\tfacts ( O.CUSTOMER_ID as o.customer_id, O.AMOUNT as o.amount )
\tdimensions ( O.REGION as region )
\tmetrics ( O.ORDER_LINES as COUNT(o.customer_id), O.FIRST_CUSTOMER as MIN(o.customer_id),
\t          O.TOTAL as SUM(o.amount) )
\twith extension (CA='{"tables":[{"name":"O","facts":[{"name":"CUSTOMER_ID","default_aggregation":"count_distinct"}]}]}');"""

    def _out(self):
        return {e["name"]: e for e in translate_sv_formulas(parse_sv_ddl(self.DDL))["translated"]}

    def test_count_and_min_over_the_fact_stay_formulas(self):
        out = self._out()
        for name, fn in (("ORDER_LINES", "count"), ("FIRST_CUSTOMER", "min")):
            e = out[name]
            assert e["output_kind"] == "formula", e
            assert e["ts_expr"] == f"{fn} ( [ORDERS::customer_id] )", e

    # Re-review blocker: an UNQUALIFIED reference resolves through the one-part branch,
    # which never consults the fact index, so it became a physical measure on the key.
    UNQUALIFIED = DDL.replace(
        "metrics ( O.ORDER_LINES as COUNT(o.customer_id), O.FIRST_CUSTOMER as MIN(o.customer_id),\n\t          O.TOTAL as SUM(o.amount) )",
        "metrics ( O.ORDER_LINES as COUNT(customer_id), O.FIRST_CUSTOMER as MIN(customer_id),\n\t          O.LAST_CUSTOMER as MAX(customer_id), O.TOTAL as SUM(amount) )")

    def test_unqualified_count_min_max_stay_formulas(self):
        assert self.UNQUALIFIED != self.DDL
        out = {e["name"]: e for e in
               translate_sv_formulas(parse_sv_ddl(self.UNQUALIFIED))["translated"]}
        for name, fn in (("ORDER_LINES", "count"), ("FIRST_CUSTOMER", "min"),
                         ("LAST_CUSTOMER", "max")):
            assert (out[name]["output_kind"], out[name]["ts_expr"]) == \
                ("formula", f"{fn} ( [ORDERS::customer_id] )"), out[name]
        assert (out["TOTAL"]["output_kind"], out["TOTAL"]["aggregation"]) == ("column", "SUM")

    WINDOWS = DDL.replace(
        "O.TOTAL as SUM(o.amount) )",
        "O.TOTAL as SUM(o.amount),\n"
        "\t          O.PER_CUST as SUM(o.amount) OVER (PARTITION BY o.customer_id),\n"
        "\t          O.RUNNING as SUM(o.amount) OVER (ORDER BY o.customer_id ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW),\n"
        "\t          O.MOVING as SUM(o.amount) OVER (ORDER BY o.customer_id ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) )")

    def test_window_positions_take_the_bare_column(self):
        # PARTITION BY / ORDER BY / moving: `group_sum ( … , [T::c] )` is the
        # documented form; a parenthesised `( [T::c] )` never was.
        assert self.WINDOWS != self.DDL
        out = {e["name"]: e for e in
               translate_sv_formulas(parse_sv_ddl(self.WINDOWS))["translated"]}
        for name in ("PER_CUST", "RUNNING", "MOVING"):
            expr = out[name]["ts_expr"] or ""
            assert "[ORDERS::customer_id]" in expr and "( [ORDERS::customer_id] )" not in expr, \
                (name, expr)
        assert out["PER_CUST"]["ts_expr"] == "group_sum ( [ORDERS::amount] , [ORDERS::customer_id] )"




    def test_a_metric_over_an_ordinary_passthrough_fact_is_unchanged(self):
        e = self._out()["TOTAL"]
        assert (e["output_kind"], e["table"], e["column"], e["aggregation"]) == \
            ("column", "ORDERS", "amount", "SUM")

    def test_no_physical_measure_on_the_counted_key(self):
        from ts_cli.sv_build_model import build_model_tml_sv
        parsed = parse_sv_ddl(self.DDL)
        doc, _ = build_model_tml_sv(model_name="M", parsed=parsed,
                                    translated_doc=translate_sv_formulas(parsed),
                                    tables={"O": {"name": "ORDERS", "fqn": "g"}})
        measures_on_key = [c for c in doc["model"]["columns"]
                           if c.get("column_id") == "ORDERS::customer_id"
                           and c["properties"].get("column_type") == "MEASURE"]
        assert measures_on_key == [], measures_on_key


class TestDistinctCountDegeneracyGuard:
    """Re-review (b): a COUNT metric over a distinct-count fact that is also the
    relationship's key, re-aggregated across that relationship, groups a measure by
    itself (always 1). Base skipped it with a ⚑ note; the parenthesised reference
    bypassed the guard, and the fallback compared refs case-sensitively."""

    DDL = """create or replace semantic view SV
\ttables ( S as DB.SCH.SALES primary key (ID), C as DB.SCH.CUSTOMERS primary key (CUSTOMER_ID) )
\trelationships ( S_TO_C as S(CUSTOMER_ID) references C(CUSTOMER_ID) )
\tfacts ( S.AMOUNT as s.amount, C.HEADCOUNT as c.customer_id )
\tdimensions ( S.REGION as region )
\tmetrics ( C.N_CUST as COUNT(c.headcount), S.AVG_N as AVG(c.n_cust) )
\twith extension (CA='{"tables":[{"name":"C","facts":[{"name":"HEADCOUNT","default_aggregation":"count_distinct"}]}]}');"""

    def test_grouping_a_measure_by_itself_is_skipped(self):
        out = {e["name"]: e for e in translate_sv_formulas(parse_sv_ddl(self.DDL))["translated"]}
        e = out["AVG_N"]
        assert any("grouping a measure by itself" in a for a in e["annotations"]), e
        assert "group_aggregate ( count" not in (e["ts_expr"] or ""), e


# --- task 8b, trap 6: a string comparison carries an "approximate" note (BL-333) -----------

_CASE_DDL = """
create or replace semantic view ACME_SALES
  tables ( ORDERS )
  relationships ( )
  dimensions (
    ORDERS.IS_WEST as ORDERS.REGION = 'West',
    ORDERS.IS_GOLD as ORDERS.TIER IN ('Gold', 'Platinum'),
    ORDERS.HAS_PRO as CONTAINS(ORDERS.PRODUCT, 'Pro'),
    ORDERS.STARTS_A as STARTSWITH(ORDERS.PRODUCT, 'A'),
    ORDERS.ENDS_X as ENDSWITH(ORDERS.PRODUCT, 'X'),
    ORDERS.AFTER_M as ORDERS.REGION > 'M',
    ORDERS.IS_BIG as ORDERS.AMOUNT > 100,
    ORDERS.LIKE_A as ORDERS.PRODUCT LIKE 'A%',
    ORDERS.SAME_CITY as ORDERS.SHIP_CITY = ORDERS.BILL_CITY
  )
  metrics ( ORDERS.WEST_ORDERS as SUM(CASE WHEN ORDERS.REGION = 'abc' THEN 1 ELSE 0 END) );
"""


class TestStringCaseNote:
    @pytest.fixture(scope="class")
    @classmethod
    def by_name(cls):
        from ts_cli.sv_translate import translate_sv_formulas
        out = translate_sv_formulas(parse_sv_ddl(_CASE_DDL))
        assert not out["skipped"]
        return {e["name"]: e for e in out["translated"]}

    @pytest.mark.parametrize("name", ["IS_WEST", "IS_GOLD", "HAS_PRO", "STARTS_A", "ENDS_X",
                                      "AFTER_M", "WEST_ORDERS"])
    def test_string_comparison_is_annotated(self, by_name, name):
        from ts_cli.formula_text import STRING_CASE_NOTE
        assert STRING_CASE_NOTE in by_name[name]["annotations"]
        assert "ignoring case" in STRING_CASE_NOTE and "approximate" in STRING_CASE_NOTE

    @pytest.mark.parametrize("name", ["IS_BIG", "LIKE_A"])
    def test_number_comparison_and_like_pass_through_are_not(self, by_name, name):
        from ts_cli.formula_text import STRING_CASE_NOTE
        assert STRING_CASE_NOTE not in by_name[name]["annotations"]

    def test_formula_is_unchanged(self, by_name):
        assert by_name["WEST_ORDERS"]["ts_expr"] == \
            "sum ( if ( [ORDERS::REGION] = 'abc' ) then 1 else 0 )"

    def test_column_to_column_comparison_is_not_seen(self, by_name):
        # documented limit: the formula text carries no column types
        from ts_cli.formula_text import STRING_CASE_NOTE
        assert STRING_CASE_NOTE not in by_name["SAME_CITY"]["annotations"]

    @pytest.mark.parametrize("ts,compares", [
        ("'Abc' = [T::s]", True),                         # literal on the left
        ("left ( [T::s] , 2 ) = [T::t]", True),           # a text call against a column
        ('[T::s] != "it\'s"', True),                      # double-quoted literal
        ("strpos ( [T::s] , 'b' )", True),
        ("[T::n] >= 5", False),
        ("[T::d] >= to_date ( '2024-01-01' , 'yyyy-MM-dd' )", False),
        ("sql_bool_op ( \"{0} = 'A'\" , [T::s] )", False),  # the warehouse compares
        ("if ( [T::s] != null ) then 'a' else 'b'", False),
    ])
    def test_detector(self, ts, compares):
        from ts_cli.formula_text import string_case_note, ts_compares_strings
        assert ts_compares_strings(ts) is compares
        assert (string_case_note(ts) is not None) is compares
