"""Reading formula sites, and the Model refs, from each TML type the date-format scan covers."""
from __future__ import annotations

from pathlib import Path

import dataclasses
import datetime

import pytest
import yaml

from ts_cli.date_formats.locate import (
    FormulaSite,
    formula_sites,
    object_kind,
    source_model_refs,
)

FIXTURES = Path(__file__).parent / "fixtures" / "date_formats"
SALES_GUID = "00000000-0000-4000-8000-0000000000a1"
LEGACY_GUID = "00000000-0000-4000-8000-0000000000a2"


def _load(name: str) -> dict:
    return yaml.safe_load((FIXTURES / name).read_text())


def _tuples(sites):
    return [(s.formula_id, s.name, s.expr, s.viz_id) for s in sites]


def _ref(id_, name, fqn=None, obj_id=None, viz_id=None):
    return {"id": id_, "name": name, "fqn": fqn, "obj_id": obj_id, "viz_id": viz_id}


# ---------------------------------------------------------------------------
# object_kind
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fixture, kind", [
    ("model.tml", "MODEL"),
    ("worksheet.tml", "WORKSHEET"),
    ("view.tml", "VIEW"),
    ("answer.tml", "ANSWER"),
    ("liveboard.tml", "LIVEBOARD"),
    ("cohort.tml", "SET"),
])
def test_object_kind(fixture, kind):
    assert object_kind(_load(fixture)) == kind


@pytest.mark.parametrize("doc", [
    {"guid": "x", "table": {"name": "ORDERS"}},
    {"guid": "x"},
    {},
    None,
    [],
    "model: x",
])
def test_object_kind_unknown(doc):
    assert object_kind(doc) is None


# ---------------------------------------------------------------------------
# formula_sites, one test per fixture
# ---------------------------------------------------------------------------

def test_model_sites():
    sites = formula_sites(_load("model.tml"))
    assert _tuples(sites) == [
        ("formula_Order Month", "Order Month",
         "to_date ( [ORDERS::MONTH_TEXT] , 'yyyy-mm' )", None),
        ("formula_Month Label", "Month Label",
         "to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )", None),
        ("formula_Year Text", "Year Text", "to_string ( [ORDERS::ORDER_DATE] , 'yyyy' )", None),
    ]
    assert {s.object_kind for s in sites} == {"MODEL"}
    assert {(s.viz_name, s.cohort_name, s.viz_guid) for s in sites} == {(None, None, None)}


def test_worksheet_sites():
    sites = formula_sites(_load("worksheet.tml"))
    assert _tuples(sites) == [
        ("formula_Ship Day", "Ship Day",
         "to_string ( [ORDERS_1::SHIP_DATE] , 'mm/dd/yyyy' )", None),
    ]
    assert sites[0].object_kind == "WORKSHEET"


def test_view_sites():
    sites = formula_sites(_load("view.tml"))
    # The trailing space is the expression as written; it is not trimmed.
    assert _tuples(sites) == [
        ("formula_Period Start", "Period Start",
         "to_date ( [Sales_1::Month Text] , 'yyyy-mm' ) ", None),
    ]
    assert sites[0].object_kind == "VIEW"


def test_answer_sites():
    sites = formula_sites(_load("answer.tml"))
    # The answer-level query Set "Busy Months" has a formula with the same id as a
    # top-level one: both are returned, told apart by cohort_name. The column Set
    # "Amount Bands" has no answer and no formulas.
    assert _tuples(sites) == [
        ("formula_Parsed Month", "Parsed Month", "to_date ( [Month Text] , 'yyyy-mm' )", None),
        ("formula_Order Count", "Order Count", "count ( [Order Date] )", None),
        ("formula_Parsed Month", "Parsed Month", "to_date ( [Month Text] , 'mm-yyyy' )", None),
    ]
    assert [s.cohort_name for s in sites] == [None, None, "Busy Months"]
    assert {s.object_kind for s in sites} == {"ANSWER"}
    assert {(s.viz_name, s.viz_guid) for s in sites} == {(None, None)}


def test_liveboard_sites():
    sites = formula_sites(_load("liveboard.tml"))
    # Viz_3 is a note tile (no answer) and Viz_4 has no formulas: neither yields a site.
    # Viz_2's answer-level query Set "Top Days" contributes its own formula.
    assert _tuples(sites) == [
        ("formula_Month Key", "Month Key", "to_string ( [Order Date] , 'yyyymm' )", "Viz_1"),
        ("formula_Month Key", "Month Key", "to_string ( [Order Date] , 'yyyymm' )", "Viz_2"),
        ("formula_Short Date", "Short Date", "to_string ( [Order Date] , 'dd/mm' )", "Viz_2"),
        ("formula_Day Key", "Day Key", "to_string ( [Order Date] , 'yyyymmdd' )", "Viz_2"),
    ]
    assert [s.viz_name for s in sites] == [
        "Monthly Orders", "Orders by Month Key", "Orders by Month Key", "Orders by Month Key",
    ]
    assert [s.cohort_name for s in sites] == [None, None, None, "Top Days"]
    assert [s.viz_guid for s in sites] == [
        "00000000-0000-4000-8000-0000000000c1", "00000000-0000-4000-8000-0000000000c2",
        "00000000-0000-4000-8000-0000000000c2", "00000000-0000-4000-8000-0000000000c2",
    ]
    assert {s.object_kind for s in sites} == {"LIVEBOARD"}


def test_set_sites():
    sites = formula_sites(_load("cohort.tml"))
    assert _tuples(sites) == [
        ("formula_Month Number", "Month Number",
         "to_string ( [Sales_1::Order Date] , 'mm' )", None),
    ]
    assert sites[0].object_kind == "SET"
    assert sites[0].cohort_name is None


def test_column_set_without_answer_has_no_sites():
    doc = {"guid": "g", "cohort": {
        "name": "Revenue Bands",
        "worksheet": {"id": "Sales", "name": "Sales"},
        "config": {"cohort_type": "SIMPLE", "cohort_grouping_type": "GROUP_BASED"},
    }}
    assert formula_sites(doc) == []
    assert source_model_refs(doc) == []


def test_site_is_a_formula_site():
    [site] = formula_sites(_load("worksheet.tml"))
    assert site == FormulaSite(
        object_kind="WORKSHEET", formula_id="formula_Ship Day", name="Ship Day",
        expr="to_string ( [ORDERS_1::SHIP_DATE] , 'mm/dd/yyyy' )",
        viz_id=None, viz_name=None, cohort_name=None, viz_guid=None,
    )
    assert [f.name for f in dataclasses.fields(FormulaSite)] == [
        "object_kind", "formula_id", "name", "expr", "viz_id", "viz_name",
        "cohort_name", "viz_guid",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        site.expr = "x"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Malformed documents: [] for the malformed part, never an exception
# ---------------------------------------------------------------------------

_GOOD = {"id": "formula_A", "name": "A", "expr": "to_date ( [x] , 'yyyy' )"}


@pytest.mark.parametrize("formulas", [None, "to_date ( [x] , 'yyyy' )", {"id": "f"}, 3])
@pytest.mark.parametrize("root", ["model", "worksheet", "view", "answer"])
def test_formulas_not_a_list(root, formulas):
    assert formula_sites({root: {"name": "N", "formulas": formulas}}) == []


@pytest.mark.parametrize("expr", [None, 12, ["to_date"], {"x": 1}])
def test_expr_not_a_string_drops_that_formula(expr):
    doc = {"model": {"formulas": [{"id": "formula_B", "name": "B", "expr": expr}, _GOOD]}}
    assert _tuples(formula_sites(doc)) == [
        ("formula_A", "A", "to_date ( [x] , 'yyyy' )", None),
    ]


def test_non_dict_formula_entries_dropped():
    doc = {"answer": {"formulas": ["formula_B", None, 7, _GOOD]}}
    assert [s.formula_id for s in formula_sites(doc)] == ["formula_A"]


_DOCS_WITH = {
    "model": lambda fs: {"model": {"formulas": fs}},
    "worksheet": lambda fs: {"worksheet": {"formulas": fs}},
    "view": lambda fs: {"view": {"formulas": fs}},
    "answer": lambda fs: {"answer": {"formulas": fs}},
    "liveboard": lambda fs: {"liveboard": {"visualizations": [
        {"id": "Viz_1", "answer": {"formulas": fs}}]}},
    "cohort": lambda fs: {"cohort": {"answer": {"formulas": fs}}},
    "answer-level set": lambda fs: {"answer": {"cohorts": [
        {"name": "S", "answer": {"formulas": fs}}]}},
}


@pytest.mark.parametrize("root", sorted(_DOCS_WITH))
def test_name_missing_falls_back_to_id(root):
    doc = _DOCS_WITH[root]([{"id": "formula_B", "expr": "1"}, _GOOD])
    assert [(s.formula_id, s.name) for s in formula_sites(doc)] == [
        ("formula_B", "formula_B"), ("formula_A", "A")]


@pytest.mark.parametrize("root", sorted(_DOCS_WITH))
def test_id_missing_falls_back_to_name(root):
    doc = _DOCS_WITH[root]([{"name": "B", "expr": "1"}, _GOOD])
    assert [(s.formula_id, s.name) for s in formula_sites(doc)] == [
        ("B", "B"), ("formula_A", "A")]


def test_name_and_id_missing_still_a_site():
    doc = {"answer": {"formulas": [{"expr": "to_date ( [x] , 'yyyy' )"}]}}
    assert _tuples(formula_sites(doc)) == [("", "", "to_date ( [x] , 'yyyy' )", None)]


def test_pyyaml_typed_name_and_id_are_text():
    # Unquoted, PyYAML reads these as int, bool, base-60 int and date; the site keeps them.
    text = """
answer:
  formulas:
  - id: 2024
    name: Yes
    expr: "to_date ( [x] , 'yyyy' )"
  - id: 12:30
    name: 2024-01-31
    expr: "to_string ( [d] , 'mm' )"
  - name: 3.5
    expr: "1"
"""
    doc = yaml.safe_load(text)
    assert isinstance(doc["answer"]["formulas"][1]["name"], datetime.date)
    assert [(s.formula_id, s.name) for s in formula_sites(doc)] == [
        ("2024", "True"), ("750", "2024-01-31"), ("3.5", "3.5")]


def test_pyyaml_typed_viz_id_is_text():
    doc = yaml.safe_load("""
liveboard:
  visualizations:
  - id: 1
    viz_guid: 2
    answer:
      name: 2024
      tables:
      - id: Sales
        name: Sales
      formulas:
      - id: formula_A
        name: A
        expr: "1"
""")
    [site] = formula_sites(doc)
    assert (site.viz_id, site.viz_name, site.viz_guid) == ("1", "2024", "2")
    assert source_model_refs(doc) == [_ref("Sales", "Sales", viz_id="1")]


@pytest.mark.parametrize("value", [["B"], {"x": 1}])
def test_non_scalar_name_or_id_treated_as_missing(value):
    doc = {"model": {"formulas": [{"id": value, "name": "B", "expr": "1"},
                                  {"id": "formula_C", "name": value, "expr": "2"}]}}
    assert [(s.formula_id, s.name) for s in formula_sites(doc)] == [
        ("B", "B"), ("formula_C", "formula_C")]


@pytest.mark.parametrize("doc", [
    {"model": None},
    {"model": "Sales"},
    {"answer": []},
    {"cohort": {"answer": "x"}},
    {"cohort": {"answer": {"formulas": "x"}}},
    {"liveboard": None},
    {"liveboard": {"visualizations": None}},
    {"liveboard": {"visualizations": {"id": "Viz_1"}}},
    {"liveboard": {"visualizations": [None, "Viz_1", {"id": "Viz_1", "answer": None}]}},
    {"liveboard": {"visualizations": [{"id": "Viz_1", "answer": {"formulas": 5}}]}},
    {"table": {"formulas": [_GOOD]}},
    None,
    "answer: x",
])
def test_malformed_docs_yield_nothing(doc):
    assert formula_sites(doc) == []
    assert source_model_refs(doc) == []


def test_malformed_viz_does_not_hide_the_others():
    doc = {"liveboard": {"visualizations": [
        {"id": "Viz_1", "answer": {"formulas": "not a list"}},
        {"answer": {"formulas": [_GOOD]}},              # no viz id: Task 4 cannot locate it
        {"id": ["Viz_3"], "answer": {"formulas": [_GOOD]}},   # id not a scalar
        {"id": "Viz_4", "answer": {"name": ["x"], "cohorts": "x", "formulas": [_GOOD]}},
        {"id": "Viz_5", "answer": {"cohorts": [None, {"name": "S", "answer": None},
                                               {"name": "T", "answer": {"formulas": 3}}]}},
    ]}}
    sites = formula_sites(doc)
    assert _tuples(sites) == [("formula_A", "A", "to_date ( [x] , 'yyyy' )", "Viz_4")]
    assert sites[0].viz_name is None


# ---------------------------------------------------------------------------
# source_model_refs
# ---------------------------------------------------------------------------

def test_answer_refs():
    # The answer's own table, then its answer-level query Set's.
    assert source_model_refs(_load("answer.tml")) == [
        _ref("Sales", "Sales", fqn=SALES_GUID),
        _ref("Sales", "Sales", fqn=SALES_GUID),
    ]


def test_liveboard_refs_one_per_viz_table():
    assert source_model_refs(_load("liveboard.tml")) == [
        _ref("Sales", "Sales", fqn=SALES_GUID, viz_id="Viz_1"),
        _ref("Sales", "Sales", fqn=SALES_GUID, viz_id="Viz_2"),
        _ref("Sales", "Sales", obj_id="Sales-00000000", viz_id="Viz_2"),   # Set "Top Days"
        _ref("Sales Legacy", "Sales Legacy", fqn=LEGACY_GUID, viz_id="Viz_4"),
    ]


def test_set_refs():
    assert source_model_refs(_load("cohort.tml")) == [_ref("Sales", "Sales", fqn=SALES_GUID)]


def test_view_refs():
    # A View sits on a Model: its view.tables[] names it.
    assert source_model_refs(_load("view.tml")) == [_ref(None, "Sales", fqn=SALES_GUID)]


@pytest.mark.parametrize("fixture", ["model.tml", "worksheet.tml"])
def test_models_have_no_source_model_refs(fixture):
    assert source_model_refs(_load(fixture)) == []


def test_refs_tolerate_missing_keys_and_bad_entries():
    doc = {"answer": {"tables": [
        None, "Sales", {}, {"id": "Sales", "name": "Sales"}, {"fqn": SALES_GUID, "id": [3]},
        {"obj_id": "Sales-00000000"},
    ]}}
    assert source_model_refs(doc) == [
        _ref("Sales", "Sales"),
        _ref(None, None, fqn=SALES_GUID),
        _ref(None, None, obj_id="Sales-00000000"),
    ]
    assert source_model_refs({"answer": {"tables": "Sales"}}) == []
