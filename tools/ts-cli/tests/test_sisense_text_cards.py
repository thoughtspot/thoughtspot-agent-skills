"""BloX cards that plot nothing read as text cards only when nothing else on them is unread.

Pure functions over synthetic widgets and one sanitised real card. A BloX card with every
panel empty runs no query, so its TextBlocks are what it shows. Anything the allowlist does not
read (a widget or template script, an action, another element, a placeholder, an iframe, an
unknown key) can change that text or what the card does, so the card stays NEEDS REVIEW.
"""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

from ts_cli.sisense.allowlist import blox_text, widget_unsupported
from ts_cli.sisense.answers import _widget_answer, chart_type_for
from ts_cli.sisense.parsing import parse_widget
from ts_cli.sisense.target_answers import is_note_widget

SCRIPT = "widget.on('ready', function(){ document.querySelector('#d').innerText = 'x'; });"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sisense" / "blox_banner_widget.json"
RENDERER = (Path(__file__).resolve().parents[3] / "agents" / "cli" / "ts-convert-from-sisense"
            / "scripts" / "render_report_html.py")


def _blox(items=None, text="Candidates at each stage <span id='d'>All time</span>", script=None):
    """A synthetic BloX card with only keys the allowlist reads."""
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


def _card(w):
    return w["style"]["currentCard"]


@pytest.mark.parametrize("change", [
    pytest.param(lambda c: c.update(script="widget.on('ready', f);"), id="template-script"),
    pytest.param(lambda c: c.update(actions=[{"type": "Action.OpenUrl", "url": "x"}]),
                 id="actions"),
    pytest.param(lambda c: c["body"][0]["items"].append({"type": "Image", "url": "x"}),
                 id="other-element"),
    pytest.param(lambda c: c["body"][0]["items"][0].update(text="Jobs: {panel:Values}"),
                 id="placeholder"),
    pytest.param(lambda c: c["body"][0]["items"][0].update(text="<iframe src='x'></iframe>"),
                 id="iframe"),
    pytest.param(lambda c: c.update(onLoad="x"), id="unknown-template-key"),
])
def test_blox_card_that_is_not_static_text_is_not_a_text_card(change):
    w = _blox()
    change(_card(w))
    assert blox_text(w) is None
    parsed = parse_widget(w, [])
    assert not parsed.get("text_card") and not is_note_widget(parsed)


def test_blox_text_card_needs_no_unsupported_key_on_the_widget():
    w = dict(_blox(), someNewSetting=True)               # a widget key the allowlist does not read
    assert blox_text(w) is not None
    parsed = parse_widget(w, [])
    assert "someNewSetting" in parsed["unsupported"]
    assert not parsed.get("text_card") and not is_note_widget(parsed)
    row = _row(parsed)
    assert row["status"] == "NEEDS REVIEW" and "someNewSetting" in row["note"]
    res = _target_result(w)
    assert [r["status"] for r in res["visual_rows"]] == ["NEEDS REVIEW"]


# A real BloX banner from a production Sisense instance, sanitised: every identifier, title,
# datasource and the card text replaced; the script reduced to a stub of the same shape (it
# writes the dashboard's filter values into the text). It also carries a chart plugin's
# ``custom`` block, which the allowlist does not read. All six banners on the source
# dashboards keep their script at the widget level, with an empty template script and no
# actions, and use only Container and TextBlock.
def _fixture():
    return json.loads(FIXTURE.read_text())


def test_real_blox_banner_is_reported_for_its_script_and_plugin_setting():
    w = _fixture()
    assert w["script"].strip() and _card(w)["script"] == "" and _card(w)["actions"] == []
    assert blox_text(w) == "Pipeline overview"
    unread = widget_unsupported(w)
    assert len(unread) == 2 and unread[0].startswith("custom=") and unread[1] == "script"
    parsed = parse_widget(w, [])
    assert parsed["blox_card"] and not parsed.get("text_card")
    row = _row(parsed)
    assert row["status"] == "NEEDS REVIEW" and "script" in row["note"]


def test_real_blox_banner_without_its_script_and_plugin_setting_is_a_text_card():
    w = copy.deepcopy(_fixture())
    w["script"] = ""
    del w["custom"]
    parsed = parse_widget(w, [])
    assert parsed["text_card"] and is_note_widget(parsed)
    assert _row(parsed)["status"] == "Skipped"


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
