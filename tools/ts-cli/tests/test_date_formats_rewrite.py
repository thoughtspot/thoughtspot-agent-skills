"""Rewriting formula expressions in exported TML text without re-dumping it.

The oracle in every test is independent of the implementation: the result is parsed with
`yaml.safe_load` and compared with the original parse after the intended `expr` changes,
and the changed lines are compared with the exact lines expected.
"""
from __future__ import annotations

import difflib
from pathlib import Path

import pytest
import yaml

from ts_cli.date_formats import rewrite
from ts_cli.date_formats.detect import find_format_calls
from ts_cli.date_formats.locate import formula_sites
from ts_cli.date_formats.rewrite import (
    Edit,
    apply_edits,
    replace_format_literals,
    unified_diff,
)
from ts_cli.date_formats.yaml_text import load as load_yaml
from ts_cli.formula_text import ts_string_literal

FIXTURES = Path(__file__).parent / "fixtures" / "date_formats"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def _changed_lines(old: str, new: str):
    """(removed lines, added lines) between two texts, in order."""
    a, b = old.splitlines(True), new.splitlines(True)
    removed, added = [], []
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            removed += a[i1:i2]
            added += b[j1:j2]
    return removed, added


def _site(text, formula_id, viz_id=None, cohort_name=None):
    [site] = [s for s in formula_sites(yaml.safe_load(text))
              if (s.formula_id, s.viz_id, s.cohort_name) == (formula_id, viz_id, cohort_name)]
    return site


def _edit(text, formula_id, old, new, viz_id=None, cohort_name=None):
    """An Edit replacing ``old`` by ``new`` inside the site's expression."""
    expr = _site(text, formula_id, viz_id, cohort_name).expr
    assert expr.count(old) == 1, expr
    return Edit(formula_id, viz_id, cohort_name, expr, expr.replace(old, new))


def _without_exprs(value):
    """The parsed document with every `expr` value blanked."""
    if isinstance(value, dict):
        return {k: (None if k == "expr" else _without_exprs(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_without_exprs(v) for v in value]
    return value


def _assert_only_these_exprs_changed(old_text, new_text, edits):
    """Every formula site reads as before except the edited ones, which read their
    new_expr; and nothing outside the `expr` values differs."""
    old_doc, new_doc = yaml.safe_load(old_text), yaml.safe_load(new_text)
    assert _without_exprs(new_doc) == _without_exprs(old_doc)
    want = {(e.formula_id, e.viz_id, e.cohort_name): e.new_expr for e in edits}
    old_sites, new_sites = formula_sites(old_doc), formula_sites(new_doc)
    assert len(new_sites) == len(old_sites)
    for old, new in zip(old_sites, new_sites):
        key = (old.formula_id, old.viz_id, old.cohort_name)
        assert new.expr == want.get(key, old.expr)
        assert (new.formula_id, new.viz_id, new.cohort_name, new.name) == \
            (old.formula_id, old.viz_id, old.cohort_name, old.name)


# ---------------------------------------------------------------------------
# replace_format_literals
# ---------------------------------------------------------------------------

def test_replace_only_the_format_argument_not_an_equal_literal():
    expr = "if ( [f] = 'yyyy-mm' ) then to_string ( [d] , 'yyyy-mm' ) else 'yyyy-mm'"
    [call] = find_format_calls(expr)
    out = replace_format_literals(expr, [(call.start, call.end, ts_string_literal("%Y-%m"))])
    assert out == "if ( [f] = 'yyyy-mm' ) then to_string ( [d] , '%Y-%m' ) else 'yyyy-mm'"


def test_replace_two_literals_given_out_of_order():
    expr = "concat ( to_string ( [d] , 'yyyy' ) , to_date ( [s] , 'mm-dd' ) )"
    first, second = find_format_calls(expr)
    out = replace_format_literals(expr, [
        (second.start, second.end, "'%m-%d'"),
        (first.start, first.end, "'%Y'"),
    ])
    assert out == "concat ( to_string ( [d] , '%Y' ) , to_date ( [s] , '%m-%d' ) )"


def test_replace_double_quoted_literal_and_new_literal_needing_double_quotes():
    expr = 'to_string ( [d] , "yyyy" )'
    [call] = find_format_calls(expr)
    new = ts_string_literal("%Y'x")
    assert new == "\"%Y'x\""
    assert replace_format_literals(expr, [(call.start, call.end, new)]) == \
        "to_string ( [d] , \"%Y'x\" )"


def test_replace_nothing():
    assert replace_format_literals("to_date ( [s] , 'yyyy' )", []) == "to_date ( [s] , 'yyyy' )"


@pytest.mark.parametrize("swaps", [
    [(16, 22, "'%Y'"), (16, 22, "'%m'")],     # the literal twice
    [(20, 23, "'%m'"), (16, 22, "'%Y'")],     # overlapping, given out of order
])
def test_replace_refuses_overlapping_spans(swaps):
    with pytest.raises(ValueError, match="overlap"):
        replace_format_literals("to_date ( [s] , 'yyyy' )", swaps)


@pytest.mark.parametrize("start, end", [
    (0, 7),      # code: `to_date`
    (10, 13),    # a reference: `[s]`
    (17, 21),    # inside the literal
    (16, 21),    # the literal without its closing quote
    (16, 16),    # empty
    (16, 99),    # past the end
])
def test_replace_refuses_a_span_that_is_not_a_literal(start, end):
    expr = "to_date ( [s] , 'yyyy' )"
    assert expr[16:22] == "'yyyy'"
    with pytest.raises(ValueError, match="not a quoted literal"):
        replace_format_literals(expr, [(start, end, "'%Y'")])


@pytest.mark.parametrize("new_literal", [
    "%Y",                                  # bare text
    "concat ( '%Y' , '\"' )",              # not one literal
    "'%Y' + '%m'",
    "",
])
def test_replace_refuses_a_new_value_that_is_not_one_literal(new_literal):
    with pytest.raises(ValueError, match="not one quoted literal"):
        replace_format_literals("to_date ( [s] , 'yyyy' )", [(16, 22, new_literal)])


def test_replace_refuses_a_literal_that_would_run_into_its_neighbour():
    # Two literals with nothing between them: a single-quoted replacement for the second
    # would read as one literal `'x''%Y'`.
    expr = "'x'\"yyyy\""
    with pytest.raises(ValueError, match="run into"):
        replace_format_literals(expr, [(3, 9, "'%Y'")])


# ---------------------------------------------------------------------------
# apply_edits: one formula in each YAML scalar style
# ---------------------------------------------------------------------------

STYLES = """\
guid: 00000000-0000-4000-8000-0000000000d1
model:
  name: Styles
  formulas:
  - id: f_plain
    name: Plain
    expr: to_string ( [ORDERS::ORDER_DATE] , 'yyyy' )
  - id: f_double
    name: Double
    expr: "to_date ( [ORDERS::MONTH_TEXT] , 'yyyy-mm' )"
    was_auto_generated: false
  - id: f_single
    name: Single
    expr: 'to_date ( [ORDERS::MONTH_TEXT] , ''yyyy-mm'' )'
  - id: f_literal
    name: Literal
    expr: |-
      to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )
  - id: f_literal_clip
    name: Literal clip
    expr: |
      to_string ( [ORDERS::ORDER_DATE] , 'dd/mm' )
  - id: f_folded
    name: Folded
    expr: >-
      to_string ( [ORDERS::ORDER_DATE] , 'yyyymmdd' )

  - id: f_folded_clip
    name: Folded clip
    expr: >
      to_date ( [ORDERS::MONTH_TEXT] , 'mm-yyyy' )
    # a comment after the block
  columns:
  - name: Plain
    formula_id: f_plain
"""

STYLE_CASES = [
    ("f_plain", 0, "'yyyy'", "'%Y'",
     "    expr: to_string ( [ORDERS::ORDER_DATE] , 'yyyy' )\n",
     "    expr: to_string ( [ORDERS::ORDER_DATE] , '%Y' )\n"),
    ("f_double", 1, "'yyyy-mm'", "'%Y-%m'",
     "    expr: \"to_date ( [ORDERS::MONTH_TEXT] , 'yyyy-mm' )\"\n",
     "    expr: \"to_date ( [ORDERS::MONTH_TEXT] , '%Y-%m' )\"\n"),
    ("f_single", 2, "'yyyy-mm'", "'%Y-%m'",
     "    expr: 'to_date ( [ORDERS::MONTH_TEXT] , ''yyyy-mm'' )'\n",
     "    expr: 'to_date ( [ORDERS::MONTH_TEXT] , ''%Y-%m'' )'\n"),
    ("f_literal", 3, "'yyyymm'", "'%Y%m'",
     "      to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )\n",
     "      to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\n"),
    ("f_literal_clip", 4, "'dd/mm'", "'%d/%m'",
     "      to_string ( [ORDERS::ORDER_DATE] , 'dd/mm' )\n",
     "      to_string ( [ORDERS::ORDER_DATE] , '%d/%m' )\n"),
    ("f_folded", 5, "'yyyymmdd'", "'%Y%m%d'",
     "      to_string ( [ORDERS::ORDER_DATE] , 'yyyymmdd' )\n",
     "      to_string ( [ORDERS::ORDER_DATE] , '%Y%m%d' )\n"),
    ("f_folded_clip", 6, "'mm-yyyy'", "'%m-%Y'",
     "      to_date ( [ORDERS::MONTH_TEXT] , 'mm-yyyy' )\n",
     "      to_date ( [ORDERS::MONTH_TEXT] , '%m-%Y' )\n"),
]


@pytest.mark.parametrize("formula_id, index, old, new, removed, added", STYLE_CASES)
def test_each_style_changes_only_its_expr_line(formula_id, index, old, new, removed, added):
    edit = _edit(STYLES, formula_id, old, new)
    out, reason = apply_edits(STYLES, [edit])
    assert reason is None
    want = yaml.safe_load(STYLES)
    want["model"]["formulas"][index]["expr"] = edit.new_expr
    assert yaml.safe_load(out) == want
    assert _changed_lines(STYLES, out) == ([removed], [added])


def test_every_style_in_one_call():
    edits = [_edit(STYLES, fid, old, new) for fid, _, old, new, _, _ in STYLE_CASES]
    out, reason = apply_edits(STYLES, edits)
    assert reason is None
    _assert_only_these_exprs_changed(STYLES, out, edits)
    assert _changed_lines(STYLES, out) == (
        [c[4] for c in STYLE_CASES], [c[5] for c in STYLE_CASES])


def test_block_values_keep_their_trailing_newline():
    out, _ = apply_edits(STYLES, [_edit(STYLES, "f_literal_clip", "'dd/mm'", "'%d/%m'"),
                                  _edit(STYLES, "f_folded_clip", "'mm-yyyy'", "'%m-%Y'")])
    formulas = yaml.safe_load(out)["model"]["formulas"]
    assert formulas[4]["expr"] == "to_string ( [ORDERS::ORDER_DATE] , '%d/%m' )\n"
    assert formulas[6]["expr"] == "to_date ( [ORDERS::MONTH_TEXT] , '%m-%Y' )\n"


KEEP = """\
guid: 00000000-0000-4000-8000-0000000000d4
model:
  name: Keep
  formulas:
  - id: f_literal_keep
    name: Literal keep
    expr: |+
      to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )

  - id: f_folded_keep
    name: Folded keep
    expr: >+
      to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )


  columns: []
"""


@pytest.mark.parametrize("formula_id, index, trailing", [
    ("f_literal_keep", 0, "\n\n"),
    ("f_folded_keep", 1, "\n\n\n"),
])
def test_keep_chomping_keeps_the_trailing_blank_lines(formula_id, index, trailing):
    edit = _edit(KEEP, formula_id, "'yyyymm'", "'%Y%m'")
    assert edit.old_expr.endswith(")" + trailing)
    out, reason = apply_edits(KEEP, [edit])
    assert reason is None
    want = yaml.safe_load(KEEP)
    want["model"]["formulas"][index]["expr"] = edit.new_expr
    assert yaml.safe_load(out) == want
    assert _changed_lines(KEEP, out) == (
        ["      to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )\n"],
        ["      to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\n"])


def test_keep_chomping_can_add_a_trailing_line_break():
    site = _site(KEEP, "f_literal_keep")
    edit = Edit("f_literal_keep", None, None, site.expr, site.expr + "\n")
    out, reason = apply_edits(KEEP, [edit])
    assert reason is None
    assert yaml.safe_load(out)["model"]["formulas"][0]["expr"] == site.expr + "\n"


# ---------------------------------------------------------------------------
# apply_edits: expressions over several lines
# ---------------------------------------------------------------------------

MULTI = """\
guid: 00000000-0000-4000-8000-0000000000d2
model:
  name: Multi-line
  formulas:
  - id: f_literal_lines
    name: Literal lines
    expr: |-
      if ( [ORDERS::AMOUNT] > 0 )
      then to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )
      else 'none'
  - id: f_folded_breaks
    name: Folded breaks
    expr: >-
      if ( [ORDERS::AMOUNT] > 0 )

      then to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )
  - id: f_folded_wrapped
    name: Folded wrapped
    expr: >-
      to_string ( [ORDERS::ORDER_DATE] ,
      'yyyymm' )

  - id: f_double_wrapped
    name: Double wrapped
    expr: "to_string ( [ORDERS::ORDER_DATE] ,
      'yyyymm' )"
  - id: f_plain_wrapped
    name: Plain wrapped
    expr: to_string ( [ORDERS::ORDER_DATE] ,
      'yyyymm' )
"""


@pytest.mark.parametrize("formula_id, removed, added", [
    ("f_literal_lines",
     ["      then to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )\n"],
     ["      then to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\n"]),
    ("f_folded_breaks",
     ["      then to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )\n"],
     ["      then to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\n"]),
    ("f_folded_wrapped",
     ["      to_string ( [ORDERS::ORDER_DATE] ,\n", "      'yyyymm' )\n"],
     ["      to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\n"]),
    ("f_double_wrapped",
     ["    expr: \"to_string ( [ORDERS::ORDER_DATE] ,\n", "      'yyyymm' )\"\n"],
     ["    expr: \"to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\"\n"]),
    ("f_plain_wrapped",
     ["    expr: to_string ( [ORDERS::ORDER_DATE] ,\n", "      'yyyymm' )\n"],
     ["    expr: to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\n"]),
])
def test_multi_line_expressions(formula_id, removed, added):
    edit = _edit(MULTI, formula_id, "'yyyymm'", "'%Y%m'")
    out, reason = apply_edits(MULTI, [edit])
    assert reason is None
    _assert_only_these_exprs_changed(MULTI, out, [edit])
    assert _changed_lines(MULTI, out) == (removed, added)


def test_crlf_text_keeps_its_line_breaks():
    text = STYLES.replace("\n", "\r\n")
    edit = _edit(text, "f_literal", "'yyyymm'", "'%Y%m'")
    out, reason = apply_edits(text, [edit])
    assert reason is None
    assert "\n" not in out.replace("\r\n", "")
    _assert_only_these_exprs_changed(text, out, [edit])


# ---------------------------------------------------------------------------
# apply_edits: which site an edit changes
# ---------------------------------------------------------------------------

def test_two_visualizations_with_an_identical_expr_both_edited():
    text = _fixture("liveboard.tml")
    edits = [_edit(text, "formula_Month Key", "'yyyymm'", "'%Y%m'", viz_id=viz)
             for viz in ("Viz_1", "Viz_2")]
    assert edits[0].old_expr == edits[1].old_expr
    out, reason = apply_edits(text, edits)
    assert reason is None
    _assert_only_these_exprs_changed(text, out, edits)
    line = "        expr: \"to_string ( [Order Date] , '{}' )\"\n"
    assert _changed_lines(text, out) == (
        [line.format("yyyymm")] * 2, [line.format("%Y%m")] * 2)


@pytest.mark.parametrize("viz_id", ["Viz_1", "Viz_2"])
def test_only_the_identified_visualization_is_edited(viz_id):
    text = _fixture("liveboard.tml")
    edit = _edit(text, "formula_Month Key", "'yyyymm'", "'%Y%m'", viz_id=viz_id)
    out, reason = apply_edits(text, [edit])
    assert reason is None
    _assert_only_these_exprs_changed(text, out, [edit])
    removed, added = _changed_lines(text, out)
    assert len(removed) == len(added) == 1
    vizzes = yaml.safe_load(out)["liveboard"]["visualizations"]
    exprs = {v["id"]: v["answer"]["formulas"][0]["expr"] for v in vizzes[:2]}
    other = "Viz_2" if viz_id == "Viz_1" else "Viz_1"
    assert exprs[viz_id] == "to_string ( [Order Date] , '%Y%m' )"
    assert exprs[other] == "to_string ( [Order Date] , 'yyyymm' )"


def test_a_visualization_set_formula():
    text = _fixture("liveboard.tml")
    edit = _edit(text, "formula_Day Key", "'yyyymmdd'", "'%Y%m%d'",
                 viz_id="Viz_2", cohort_name="Top Days")
    out, reason = apply_edits(text, [edit])
    assert reason is None
    _assert_only_these_exprs_changed(text, out, [edit])


@pytest.mark.parametrize("cohort_name, old, new", [
    (None, "''yyyy-mm''", "''%Y-%m''"),           # the Answer's own, single-quoted
    ("Busy Months", "'mm-yyyy'", "'%m-%Y'"),      # its Set's, same formula id
])
def test_an_answer_formula_and_its_set_formula_with_the_same_id(cohort_name, old, new):
    text = _fixture("answer.tml")
    site = _site(text, "formula_Parsed Month", cohort_name=cohort_name)
    decoded_old = old.replace("''", "'")
    decoded_new = new.replace("''", "'")
    edit = Edit("formula_Parsed Month", None, cohort_name, site.expr,
                site.expr.replace(decoded_old, decoded_new))
    out, reason = apply_edits(text, [edit])
    assert reason is None
    _assert_only_these_exprs_changed(text, out, [edit])
    removed, added = _changed_lines(text, out)
    assert len(removed) == 1 and old in removed[0]
    assert len(added) == 1 and new in added[0]


@pytest.mark.parametrize("fixture", [
    "model.tml", "worksheet.tml", "view.tml", "answer.tml", "liveboard.tml", "cohort.tml",
])
def test_every_format_literal_in_every_fixture(fixture):
    """The scan's own path: offsets from find_format_calls, literals printed by
    ts_string_literal, one Edit per site."""
    text = _fixture(fixture)
    edits = []
    for site in formula_sites(yaml.safe_load(text)):
        swaps = [(c.start, c.end, ts_string_literal("%Y")) for c in find_format_calls(site.expr)
                 if c.literal is not None]
        if swaps:
            new_expr = replace_format_literals(site.expr, swaps)
            edits.append(Edit(site.formula_id, site.viz_id, site.cohort_name, site.expr, new_expr))
    assert edits
    out, reason = apply_edits(text, edits)
    assert reason is None
    _assert_only_these_exprs_changed(text, out, edits)


def test_model_fixture_exact_output():
    text = _fixture("model.tml")
    edits = [
        _edit(text, "formula_Order Month", "'yyyy-mm'", "'%Y-%m'"),
        _edit(text, "formula_Month Label", "'yyyymm'", "'%Y%m'"),
        _edit(text, "formula_Year Text", "'yyyy'", "'%Y'"),
    ]
    out, reason = apply_edits(text, edits)
    assert reason is None
    assert out == text.replace(
        "expr: \"to_date ( [ORDERS::MONTH_TEXT] , 'yyyy-mm' )\"",
        "expr: \"to_date ( [ORDERS::MONTH_TEXT] , '%Y-%m' )\"",
    ).replace(
        "      to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )\n",
        "      to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\n",
    ).replace(
        "expr: to_string ( [ORDERS::ORDER_DATE] , 'yyyy' )",
        "expr: to_string ( [ORDERS::ORDER_DATE] , '%Y' )",
    )


def test_view_trailing_space_kept():
    text = _fixture("view.tml")
    edit = _edit(text, "formula_Period Start", "'yyyy-mm'", "'%Y-%m'")
    out, reason = apply_edits(text, [edit])
    assert reason is None
    assert yaml.safe_load(out)["view"]["formulas"][0]["expr"].endswith(" ) ")


# ---------------------------------------------------------------------------
# apply_edits: refusals — (None, reason), never a partial file
# ---------------------------------------------------------------------------

def test_unknown_formula_not_found():
    edit = Edit("formula_Missing", None, None, "x", "y")
    out, reason = apply_edits(STYLES, [edit])
    assert out is None
    assert reason.startswith("formula ") and "not found in the exported text" in reason


def test_old_expr_not_found():
    edit = Edit("f_double", None, None, "to_date ( [ORDERS::MONTH_TEXT] , 'yyyy' )",
                "to_date ( [ORDERS::MONTH_TEXT] , '%Y' )")
    out, reason = apply_edits(STYLES, [edit])
    assert out is None
    assert reason.startswith("formula ") and "not found in the exported text" in reason


def test_wrong_visualization_not_found():
    text = _fixture("liveboard.tml")
    edit = _edit(text, "formula_Month Key", "'yyyymm'", "'%Y%m'", viz_id="Viz_1")
    out, reason = apply_edits(text, [Edit("formula_Month Key", "Viz_4", None,
                                          edit.old_expr, edit.new_expr)])
    assert out is None and "not found in the exported text" in reason


REFUSED = """\
guid: 00000000-0000-4000-8000-0000000000d3
model:
  name: Refused
  formulas:
  - id: f_ok
    name: Ok
    expr: "to_string ( [ORDERS::ORDER_DATE] , 'yyyy' )"
  - id: f_indicator
    name: Indicator
    expr: |2-
        to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )
  - id: f_more_indented
    name: More indented
    expr: >-
      if ( [ORDERS::AMOUNT] > 0 )
        then to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )
      else 'none'
  - id: f_anchored
    name: Anchored
    expr: &shared "to_string ( [ORDERS::ORDER_DATE] , 'mm' )"
  - id: f_aliased
    name: Aliased
    expr: *shared
  - id: f_tagged
    name: Tagged
    expr: !!str to_string ( [ORDERS::ORDER_DATE] , 'dd' )
"""


@pytest.mark.parametrize("formula_id, old, why", [
    ("f_indicator", "'yyyymm'", "indentation indicator"),
    ("f_more_indented", "'yyyymm'", "starts with white space"),
    ("f_anchored", "'mm'", "anchor"),
    ("f_aliased", "'mm'", "anchor"),
    ("f_tagged", "'dd'", "anchor"),
])
def test_scalar_that_cannot_be_rewritten_faithfully_refuses_the_whole_object(
        formula_id, old, why):
    edits = [_edit(REFUSED, "f_ok", "'yyyy'", "'%Y'"), _edit(REFUSED, formula_id, old, "'%Y'")]
    out, reason = apply_edits(REFUSED, edits)
    assert out is None
    assert formula_id in reason and why in reason


def test_refused_object_alone_also_ok():
    out, reason = apply_edits(REFUSED, [_edit(REFUSED, "f_ok", "'yyyy'", "'%Y'")])
    assert reason is None and "'%Y'" in out


SHARED = """\
guid: 00000000-0000-4000-8000-0000000000d5
liveboard:
  name: Shared formula
  visualizations:
  - id: Viz_1
    answer:
      name: First
      formulas:
      - &shared
        id: formula_Month Key
        name: Month Key
        expr: "to_string ( [Order Date] , 'yyyymm' )"
  - id: Viz_2
    answer:
      name: Second
      formulas:
      - *shared
"""
# The same, with Viz_2's formula a merge of Viz_1's and no key of its own.
SHARED_BY_MERGE = SHARED.replace("      - *shared\n", "      - <<: *shared\n")


def _shared_edit(text, viz_id):
    return _edit(text, "formula_Month Key", "'yyyymm'", "'%Y%m'", viz_id=viz_id)


@pytest.mark.parametrize("text", [SHARED, SHARED_BY_MERGE], ids=["alias", "merge"])
def test_shared_formula_node_two_sites_one_node(text):
    sites = formula_sites(yaml.safe_load(text))
    assert [(s.formula_id, s.viz_id) for s in sites] == [
        ("formula_Month Key", "Viz_1"), ("formula_Month Key", "Viz_2")]
    assert sites[0].expr == sites[1].expr


@pytest.mark.parametrize("viz_id", ["Viz_1", "Viz_2"])
@pytest.mark.parametrize("text", [SHARED, SHARED_BY_MERGE], ids=["alias", "merge"])
def test_editing_one_site_of_a_shared_formula_node_is_refused(text, viz_id):
    # The anchor is on the formula mapping, not on the expr scalar, so the scalar's own
    # span is clean; rewriting it would change the other visualization's formula too.
    out, reason = apply_edits(text, [_shared_edit(text, viz_id)])
    assert out is None
    assert "used in more than one place" in reason


@pytest.mark.parametrize("text", [SHARED, SHARED_BY_MERGE], ids=["alias", "merge"])
def test_editing_both_sites_of_a_shared_formula_node_is_refused(text):
    edits = [_shared_edit(text, "Viz_1"), _shared_edit(text, "Viz_2")]
    out, reason = apply_edits(text, edits)
    assert out is None
    assert "Viz_2" in reason and "used in more than one place" in reason


@pytest.mark.parametrize("formula_id, make_new, why", [
    ("f_single", lambda e: e.replace(" , ", " ,\n"), "single-quoted"),
    ("f_plain", lambda e: e + " # note", "plain"),
    ("f_plain", lambda e: e.replace(" , ", " : "), "plain"),
    ("f_literal", lambda e: " " + e, "starts with a space"),
    ("f_literal", lambda e: e + "\n", "trailing line break"),
    ("f_literal_clip", lambda e: e.rstrip("\n"), "trailing line break"),
    ("f_folded", lambda e: e.replace(" , ", "\n  , "), "starts with white space"),
    ("f_folded", lambda e: e.replace(" , ", " ,\x07"), "folded"),
])
def test_value_the_style_cannot_hold_is_refused(formula_id, make_new, why):
    site = _site(STYLES, formula_id)
    edit = Edit(formula_id, None, None, site.expr, make_new(site.expr))
    out, reason = apply_edits(STYLES, [edit])
    assert out is None
    assert formula_id in reason and why in reason


def test_double_quoted_takes_any_value():
    site = _site(STYLES, "f_double")
    new = site.expr.replace(" , ", " ,\n\t\"\\ é\x07 ")
    edit = Edit("f_double", None, None, site.expr, new)
    out, reason = apply_edits(STYLES, [edit])
    assert reason is None
    _assert_only_these_exprs_changed(STYLES, out, [edit])
    removed, added = _changed_lines(STYLES, out)
    assert len(removed) == len(added) == 1


def test_double_quoted_accepts_a_str_subclass():
    class Text(str):
        pass

    edit = _edit(STYLES, "f_double", "'yyyy-mm'", "'%Y-%m'")
    out, reason = apply_edits(STYLES, [Edit("f_double", None, None, edit.old_expr,
                                            Text(edit.new_expr))])
    assert reason is None
    _assert_only_these_exprs_changed(STYLES, out, [edit])


def test_edit_that_changes_nothing_is_refused():
    site = _site(STYLES, "f_double")
    out, reason = apply_edits(STYLES, [Edit("f_double", None, None, site.expr, site.expr)])
    assert out is None and "changes nothing" in reason


def test_two_edits_for_one_site_are_refused():
    edit = _edit(STYLES, "f_double", "'yyyy-mm'", "'%Y-%m'")
    out, reason = apply_edits(STYLES, [edit, edit])
    assert out is None and "more than one edit" in reason


def test_no_edits_is_refused():
    out, reason = apply_edits(STYLES, [])
    assert out is None and reason


def test_ambiguous_formula_id_is_refused():
    text = STYLES.replace("id: f_single", "id: f_double")
    site = formula_sites(yaml.safe_load(text))[1]
    edit = Edit("f_double", None, None, site.expr, site.expr.replace("'yyyy-mm'", "'%Y-%m'"))
    out, reason = apply_edits(text, [edit])
    assert out is None and "2 times" in reason


def test_duplicate_key_is_refused():
    text = STYLES.replace("    name: Double\n", "    name: Double\n    name: Again\n")
    edit = _edit(STYLES, "f_plain", "'yyyy'", "'%Y'")
    out, reason = apply_edits(text, [edit])
    assert out is None and "repeats a key" in reason


@pytest.mark.parametrize("text", [
    "model: [unclosed\n",
    STYLES + "---\nmodel: {}\n",
])
def test_text_that_is_not_one_yaml_document_is_refused(text):
    out, reason = apply_edits(text, [Edit("f_plain", None, None, "a", "b")])
    assert out is None and "does not parse" in reason


def test_guard_refuses_a_rewrite_that_adds_a_key(monkeypatch):
    real = rewrite._emit

    def adds_a_key(text, expr, value):
        written, why = real(text, expr, value)
        return written + "\n    extra: 1", why

    monkeypatch.setattr(rewrite, "_emit", adds_a_key)
    out, reason = apply_edits(STYLES, [_edit(STYLES, "f_double", "'yyyy-mm'", "'%Y-%m'")])
    assert (out, reason) == (None, "rewrite changed more than the formula")


def test_guard_refuses_a_rewrite_that_reads_back_differently(monkeypatch):
    monkeypatch.setattr(rewrite, "_emit", lambda text, expr, value: ('"something else"', None))
    out, reason = apply_edits(STYLES, [_edit(STYLES, "f_double", "'yyyy-mm'", "'%Y-%m'")])
    assert out is None and "f_double" in reason and "read back" in reason


def test_guard_refuses_a_rewrite_that_does_not_parse(monkeypatch):
    monkeypatch.setattr(rewrite, "_emit", lambda text, expr, value: ('"unterminated', None))
    out, reason = apply_edits(STYLES, [_edit(STYLES, "f_double", "'yyyy-mm'", "'%Y-%m'")])
    assert out is None and "does not parse" in reason


# ---------------------------------------------------------------------------
# unified_diff
# ---------------------------------------------------------------------------

def test_unified_diff():
    out, _ = apply_edits(STYLES, [_edit(STYLES, "f_double", "'yyyy-mm'", "'%Y-%m'")])
    diff = unified_diff(STYLES, out, "model-x.tml")
    lines = diff.splitlines()
    assert lines[:2] == ["--- a/model-x.tml", "+++ b/model-x.tml"]
    assert [line for line in lines[2:] if line.startswith(("+", "-"))] == [
        "-    expr: \"to_date ( [ORDERS::MONTH_TEXT] , 'yyyy-mm' )\"",
        "+    expr: \"to_date ( [ORDERS::MONTH_TEXT] , '%Y-%m' )\"",
    ]


def test_unified_diff_identical_is_empty():
    assert unified_diff(STYLES, STYLES, "x.tml") == ""


def test_unified_diff_marks_a_missing_final_newline():
    diff = unified_diff("a: 1\nb: 2", "a: 1\nb: 3", "x.tml")
    assert diff.endswith("-b: 2\n\\ No newline at end of file\n+b: 3\n\\ No newline at end of file\n")


# A plain `=` is YAML 1.1's `value` tag, which PyYAML's safe loader cannot construct;
# ThoughtSpot exports such values (live 2026-12-13). The scan's loader reads it as "=".
EQUALS = """\
guid: 00000000-0000-4000-8000-0000000000d7
model:
  name: Equals
  formulas:
  - id: f_month
    name: Month
    expr: "to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )"
  columns:
  - name: Month
    formula_id: f_month
    properties:
      column_type: ATTRIBUTE
      oper: =
"""
EQUALS_EDIT = Edit("f_month", None, None, "to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )",
                   "to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )")


def test_the_stock_safe_loader_cannot_read_a_plain_equals():
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml.safe_load(EQUALS)


def test_a_plain_equals_value_is_read_and_kept_as_written():
    out, reason = apply_edits(EQUALS, [EQUALS_EDIT])
    assert reason is None
    assert _changed_lines(EQUALS, out) == (
        ["    expr: \"to_string ( [ORDERS::ORDER_DATE] , 'yyyymm' )\"\n"],
        ["    expr: \"to_string ( [ORDERS::ORDER_DATE] , '%Y%m' )\"\n"])
    assert "      oper: =\n" in out
    assert load_yaml(out)["model"]["columns"][0]["properties"]["oper"] == "="


def test_guard_still_refuses_a_real_mismatch_beside_a_plain_equals(monkeypatch):
    real = rewrite._emit
    # a rewrite that adds a key (holding `=`) beside the expression is still caught
    monkeypatch.setattr(rewrite, "_emit",
                        lambda text, expr, value: (real(text, expr, value)[0]
                                                   + "\n    extra: =", None))
    out, reason = apply_edits(EQUALS, [EQUALS_EDIT])
    assert (out, reason) == (None, "rewrite changed more than the formula")
