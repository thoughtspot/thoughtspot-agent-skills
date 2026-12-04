"""BloX cards that plot nothing read as text cards; a script on one is still reported.

Pure functions over synthetic widgets. A BloX card with every panel empty runs no query, so
its TextBlocks are what it shows. A script can rewrite that text (typically with the
dashboard's filter values) and is not run by the converter, so it stays NEEDS REVIEW.
"""
import importlib.util
from pathlib import Path

from ts_cli.sisense.allowlist import blox_text, widget_unsupported
from ts_cli.sisense.answers import _widget_answer, chart_type_for
from ts_cli.sisense.parsing import parse_widget
from ts_cli.sisense.target_answers import is_note_widget

SCRIPT = "widget.on('ready', function(){ document.querySelector('#d').innerText = 'x'; });"
RENDERER = (Path(__file__).resolve().parents[3] / "agents" / "cli" / "ts-convert-from-sisense"
            / "scripts" / "render_report_html.py")


def _blox(items=None, text="Candidates at each stage <span id='d'>All time</span>", script=None):
    w = {"oid": "b1", "type": "BloX", "subtype": "BloX", "title": "",
         "metadata": {"panels": [{"name": "Items", "items": items or []},
                                 {"name": "Values", "items": []}, {"name": "filters", "items": []}]},
         "style": {"currentCard": {"body": [{"type": "Container", "items": [
             {"type": "TextBlock", "text": text}]}]}, "currentConfig": {}, "currentCardName": "default",
             "narration": {}}}
    if script is not None:
        w["script"] = script
    return w


def _row(parsed):
    a, tile, row = _widget_answer(parsed, 0, "Main", "M", None, {}, set(), build_answer=None)
    assert a is None and tile is None
    return row


def test_blox_without_data_is_a_text_card():
    w = _blox()
    assert blox_text(w) == "Candidates at each stage <span id='d'>All time</span>"
    assert not any(u.startswith("panels of widget type") for u in widget_unsupported(w))
    parsed = parse_widget(w, [])
    assert parsed["text_card"] is True
    assert parsed["richtext"]["html"].startswith("Candidates at each stage")
    assert is_note_widget(parsed)


def test_blox_text_card_without_script_is_skipped():
    row = _row(parse_widget(_blox(), []))
    assert row["status"] == "Skipped" and "text banner" in row["note"]


def test_blox_text_card_with_script_is_needs_review():
    w = _blox(script=SCRIPT)
    assert "script" in widget_unsupported(w)          # never exempted for a text card
    row = _row(parse_widget(w, []))
    assert row["status"] == "NEEDS REVIEW" and "script" in row["note"]


def test_blox_with_only_a_comment_script_is_skipped():
    row = _row(parse_widget(_blox(script="// nothing here\n"), []))
    assert row["status"] == "Skipped"


def test_blox_with_data_is_still_flagged():
    w = _blox(items=[{"jaql": {"dim": "[T.Status]", "datatype": "text", "title": "Status"}}],
              script=SCRIPT)
    assert blox_text(w) is None
    assert "script" in widget_unsupported(w)
    assert not is_note_widget(parse_widget(w, []))
    assert chart_type_for("BloX")[1] == "NEEDS REVIEW"


def test_report_renderer_uses_the_converter_predicate():
    spec = importlib.util.spec_from_file_location("render_report_html", RENDERER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.note_widget(_blox())                     # text card: no report row
    assert mod.note_widget({"oid": "r", "type": "richtexteditor", "metadata": {"panels": []}})
    assert not mod.note_widget(_blox(items=[{"jaql": {"dim": "[T.Status]", "title": "S"}}]))
    assert not hasattr(mod, "CONTAINERS")              # no hand-kept copy left


def _target_result(raw):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_sisense_target_answers import _inv, _target, build_target_liveboard
    return build_target_liveboard(_inv([parse_widget(raw, [])]), _target())


def test_target_model_text_card_is_a_note_tile_with_no_row():
    res = _target_result(_blox())
    assert res["visual_rows"] == []
    tiles = res["liveboard"]["liveboard"]["visualizations"]
    assert "Candidates at each stage" in tiles[0]["note_tile"]["html_parsed_string"]


def test_target_model_scripted_text_card_keeps_a_needs_review_row():
    res = _target_result(_blox(script=SCRIPT))
    assert [r["status"] for r in res["visual_rows"]] == ["NEEDS REVIEW"]
    assert "script" in res["visual_rows"][0]["note"]
    assert not is_note_widget(parse_widget(_blox(script=SCRIPT), []))
