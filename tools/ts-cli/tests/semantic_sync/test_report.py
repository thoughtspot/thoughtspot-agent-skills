"""The merge's change report: JSON for the skill, a console layout for the user
(design: Part 3 "Change report"). Values are synthetic."""
import json

from ts_cli.semantic_sync.missing import MISSING
from ts_cli.semantic_sync.report import Report, Row


def _row(**kw) -> Row:
    fields = dict(item_key="column:ORDERS::AMOUNT", item_name="Amount", property="description",
                  base="Order amount", current="Edited in TS", proposed="Order amount in USD",
                  result="Order amount in USD", origin="unknown origin",
                  why="b: the source has a value", needs_decision=False)
    fields.update(kw)
    return Row(**fields)


def _report() -> Report:
    rows = [
        _row(item_key="column:ORDERS::DISCOUNT", item_name="Discount", property="item",
             base="absent", current="absent", proposed="present", result="present",
             origin="source", why="new in the source; added"),
        _row(needs_decision=True, base=MISSING),
        _row(property="properties.synonyms", base=["sales"], current=["sales", "rev"],
             proposed=["sales"], result=["sales", "rev"], origin="thoughtspot",
             why="union of ThoughtSpot and source"),
    ]
    return Report(mode="b", has_base=True, rows=rows, removals=["formula:formula_Margin %"],
                  errors=[])


def test_to_json_keys_and_counts():
    out = _report().to_json()
    assert set(out) == {"mode", "has_base", "needs_decision", "changes", "removals",
                        "errors", "warnings", "summary"}
    assert out["warnings"] == []
    assert (out["mode"], out["has_base"]) == ("b", True)
    assert [r["property"] for r in out["needs_decision"]] == ["description"]
    assert [r["property"] for r in out["changes"]] == ["item", "properties.synonyms"]
    assert out["removals"] == ["formula:formula_Margin %"]
    assert out["summary"] == {"needs_decision": 1, "changes": 2, "removals": 1, "errors": 0}


def test_to_json_rows_carry_every_field_and_missing_is_null():
    out = _report().to_json()
    row = out["needs_decision"][0]
    assert set(row) == {"item_key", "item_name", "property", "base", "current", "proposed",
                        "result", "origin", "why", "needs_decision"}
    assert row["base"] is None
    assert row["current"] == "Edited in TS"
    json.dumps(out)  # serialisable as it stands: no MISSING sentinel left in it


def test_render_console_puts_needs_a_decision_first_and_shows_three_versions():
    text = _report().render_console()
    assert text.index("Needs a decision") < text.index("Changes")
    decision = text[text.index("Needs a decision"):text.index("Changes")]
    assert "Amount" in decision and "column:ORDERS::AMOUNT" in decision
    for label, value in (("base", "(none)"), ("current", '"Edited in TS"'),
                         ("proposed", '"Order amount in USD"'),
                         ("result", '"Order amount in USD"')):
        assert any(line.split(":", 1)[0].strip() == label and value in line
                   for line in decision.splitlines()), (label, value)
    assert "formula:formula_Margin %" in text[text.index("Removals"):]


def test_render_console_shows_item_presence_as_words():
    changes = _report().render_console().split("Changes", 1)[1]
    assert "proposed:  present" in changes and '"present"' not in changes


def test_render_console_groups_changes_by_item():
    rows = [_row(item_key="column:ORDERS::AMOUNT", property="description"),
            _row(item_key="column:CUSTOMERS::NAME", item_name="Customer Name",
                 property="description"),
            _row(item_key="column:ORDERS::AMOUNT", property="properties.synonyms",
                 base=["a"], current=["a"], proposed=["a", "b"], result=["a", "b"])]
    text = Report(mode="b", has_base=True, rows=rows, removals=[], errors=[]).render_console()
    changes = text[text.index("Changes"):]
    assert changes.count("[column:ORDERS::AMOUNT]") == 1
    amount = changes.index("[column:ORDERS::AMOUNT]")
    name = changes.index("[column:CUSTOMERS::NAME]")
    assert amount < changes.index("properties.synonyms") < name


def test_render_console_lists_errors_and_says_when_there_is_no_base():
    rep = Report(mode="c", has_base=False, rows=[], removals=[],
                 errors=["formula 'Share' references [formula_Revenue]"])
    text = rep.render_console()
    assert "no base" in text
    assert "formula 'Share' references [formula_Revenue]" in text


def test_warnings_lead_the_console_report_and_the_json():
    report = _report()
    report.warnings = ["ignoring the last-sync record at /tmp/x.json: stale"]
    out = report.to_json()
    assert out["warnings"] == report.warnings
    assert "warnings" not in out["summary"]
    text = report.render_console()
    assert "Warnings (1)" in text
    assert text.index("Warnings (1)") < text.index("Needs a decision")
    assert "  - ignoring the last-sync record at /tmp/x.json: stale" in text


def test_no_warnings_section_without_warnings():
    assert "Warnings" not in _report().render_console()
