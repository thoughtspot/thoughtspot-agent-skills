"""`ts_cli.sets.render` — review lists, Markdown and self-contained HTML."""
import pytest

from ts_cli.sets.render import NEXT, render_html, render_markdown, review_lists


def _grant(name, prov, ptype="USER", perm="READ_ONLY"):
    return {"principal_id": f"id-{name}", "principal_name": name, "principal_type": ptype,
            "permission": perm, "provenance": prov}


def _set(name="Basket", cls="REVIEW_DELETE", grants=None, guid="s1"):
    return {"guid": guid, "name": name, "class": cls, "reason": "r", "target": None,
            "cohort_type": "ADVANCED", "anchor_column": "col-guid-1", "author": "pin",
            "dependents": [], "dependents_complete": True, "liveboards": {},
            "grants": grants or [_grant("pin", "DIRECT", perm="MODIFY")]}


def _inv(set_name="Basket", grants=None, cls="REVIEW_DELETE", notes=(), top_notes=()):
    return {"schema": "ts-sets-inventory/1", "generated_at": "2026-10-01T00:00:00+00:00",
            "profile": "se", "scope": {}, "notes": list(top_notes),
            "summary": {"models": 1, "models_incomplete": 0, "sets": 1,
                        "by_class": {cls: 1}, "unexplained_grants": 0},
            "orgs": [{"org": "Primary", "notes": list(notes), "models": [
                {"guid": "m1", "name": "Dunder", "discovery": "COMPLETE", "set_count": 1,
                 "sets": [_set(set_name, cls, grants)]}]}]}


def test_review_list_never_contains_required():
    g = [_grant("u", "REQUIRED"), _grant("v", "UNEXPLAINED")]
    names = [x["principal_name"] for x in review_lists(_inv(grants=g))["grants"]]
    assert names == ["v"]


def test_review_list_excludes_unknown_and_markdown_counts_it():
    g = [_grant("u", "UNKNOWN"), _grant("w", "UNKNOWN"), _grant("v", "UNEXPLAINED"),
         _grant("x", "EXPLAINED"), _grant("y", "DIRECT")]
    inv = _inv(grants=g)
    assert [x["principal_name"] for x in review_lists(inv)["grants"]] == ["v"]
    md = render_markdown(inv)
    assert "Unknown grants (could not determine)" in md
    # the summary row carries the computed count (2) beside the unexplained count
    row = next(line for line in md.splitlines() if line.startswith("| 1 | 0 | 1 |"))
    assert row.rstrip().endswith("| 2 |")
    assert "Unknown grants (could not determine)" in render_html(inv)


def test_delete_list_only_review_delete():
    assert len(review_lists(_inv())["delete"]) == 1
    assert review_lists(_inv(cls="KEEP_SHARED"))["delete"] == []


def test_names_are_html_escaped():
    html = render_html(_inv(set_name="<script>x</script>"))
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html


def test_html_escapes_org_model_and_note_text():
    inv = _inv(notes=[{"kind": "dependents_failed", "object": "<b>o</b>", "detail": "<i>d</i>"}],
               grants=[_grant("<u>p</u>", "UNEXPLAINED")])
    inv["orgs"][0]["org"] = "<org>"
    inv["orgs"][0]["models"][0]["name"] = "<model>"
    inv["orgs"][0]["models"][0]["sets"][0]["reason"] = "<em>why</em>"
    html = render_html(inv)
    for raw in ("<org>", "<model>", "<b>o</b>", "<i>d</i>", "<em>why</em>", "<u>p</u>"):
        assert raw not in html


def test_html_is_self_contained():
    html = render_html(_inv())
    for ext in ("<script src", "<link", "http://", "https://", "@import"):
        assert ext not in html


def test_markdown_has_summary_and_notes():
    md = render_markdown(_inv(notes=[{"kind": "dependents_failed", "object": "Dunder / X",
                                      "detail": "d"}]))
    assert "REVIEW_DELETE" in md and "dependents_failed" in md and "Basket" in md


def test_top_level_notes_are_rendered_in_both_outputs():
    top = [{"kind": "org_skipped", "object": "Old Org (7)", "detail": "status 'INACTIVE'"}]
    inv = _inv(top_notes=top)
    for out in (render_markdown(inv), render_html(inv)):
        assert "org_skipped" in out and "Old Org (7)" in out


def test_anchor_column_labelled_as_column_id():
    inv = _inv()
    md, html = render_markdown(inv), render_html(inv)
    assert "Anchor (column id)" in md and "col-guid-1" in md
    assert "Anchor (column id)" in html and "col-guid-1" in html


def test_incomplete_model_says_unknown_not_zero():
    inv = _inv()
    inv["orgs"][0]["models"][0].update(discovery="INCOMPLETE", set_count=None, sets=[])
    for out in (render_markdown(inv), render_html(inv)):
        assert "INCOMPLETE" in out and "unknown" in out.lower()
        assert "Dunder — 0 Set" not in out


def test_document_order_is_preserved_not_resorted():
    inv = _inv()
    m = inv["orgs"][0]["models"][0]
    m["sets"] = [_set("Zeta", guid="z"), _set("Alpha", guid="a")]
    inv["orgs"].insert(0, {"org": "Zorg", "notes": [], "models": [
        {"guid": "m9", "name": "Zmodel", "discovery": "COMPLETE", "set_count": 0, "sets": []}]})
    for out in (render_markdown(inv), render_html(inv)):
        assert out.index("Zorg") < out.index("Primary")
        assert out.index("Zeta") < out.index("Alpha")
    assert [d["set"] for d in review_lists(inv)["delete"]] == ["Zeta", "Alpha"]


def test_liveboard_usage_shown_in_html_detail():
    inv = _inv()
    s = inv["orgs"][0]["models"][0]["sets"][0]
    s["dependents"] = [{"guid": "lb1", "name": "Sales LB", "type": "LIVEBOARD", "author_id": "a"}]
    s["liveboards"] = {"lb1": {"vizzes": [{"id": "v1", "title": "Top <baskets>"}], "filter": True}}
    html = render_html(inv)
    assert "Sales LB" in html and "Top &lt;baskets&gt;" in html and "Liveboard filter" in html


def _only_set(inv):
    return inv["orgs"][0]["models"][0]["sets"][0]


def _md_set_row(md, name="Basket"):
    return next(line for line in md.splitlines() if line.startswith(f"| {name} |"))


def test_failed_empty_dependents_lookup_never_reads_zero():
    inv = _inv()
    _only_set(inv).update(dependents=[], dependents_complete=False)
    md, html = render_markdown(inv), render_html(inv)
    row = _md_set_row(md)
    assert "| 0 |" not in row and "unknown (lookup incomplete)" in row
    assert "unknown (lookup incomplete)" in html and "0 dependent(s)" not in html


def test_partial_dependents_lookup_reads_as_floor():
    inv = _inv()
    _only_set(inv).update(dependents=[{"guid": "a", "name": "A", "type": "ANSWER",
                                       "author_id": "u"}], dependents_complete=False)
    md, html = render_markdown(inv), render_html(inv)
    assert "≥1 (incomplete)" in _md_set_row(md)
    assert "≥1 (incomplete)" in html


def test_complete_dependents_lookup_shows_plain_count():
    inv = _inv()
    _only_set(inv)["dependents_complete"] = True
    assert "| 0 |" in _md_set_row(render_markdown(inv))


def test_markdown_set_table_has_reason_column():
    inv = _inv()
    _only_set(inv)["reason"] = "no consumers found"
    md = render_markdown(inv)
    assert "| Reason |" in md and "no consumers found" in _md_set_row(md)


def test_null_fields_do_not_crash_and_render_blank():
    inv = _inv()
    _only_set(inv).update(author=None, anchor_column=None, reason=None, cohort_type=None)
    html, md = render_html(inv), render_markdown(inv)
    assert "None" not in html and "None" not in _md_set_row(md)


def test_markdown_escapes_html_and_backticks():
    md = render_markdown(_inv(set_name="<img src=x>`code`"))
    assert "<img" not in md and "&lt;img src=x&gt;" in md and "\\`code\\`" in md


def test_incomplete_models_make_sets_total_a_floor():
    inv = _inv()
    inv["summary"].update(models=2, models_incomplete=1)
    for out in (render_markdown(inv), render_html(inv)):
        assert "≥1" in out
        assert "(1 Model(s) incomplete — totals are a floor)" in out


def test_complete_scan_sets_total_is_plain():
    md = render_markdown(_inv())
    assert "totals are a floor" not in md and "| 1 | 0 | 1 |" in md


def test_summary_unknown_grants_field_is_preferred():
    inv = _inv(grants=[_grant("u", "UNKNOWN")])
    inv["summary"]["unknown_grants"] = 7
    row = next(line for line in render_markdown(inv).splitlines()
               if line.startswith("| 1 | 0 | 1 |"))
    assert row.rstrip().endswith("| 7 |")


def test_missing_dependents_complete_flag_reads_as_unknown():
    # Final review must-fix 3: a record without the flag is NOT assumed complete.
    inv = _inv()
    _only_set(inv).pop("dependents_complete", None)
    assert "unknown (lookup incomplete)" in _md_set_row(render_markdown(inv))


# --- Skipped Orgs: scope choice vs floor (final review should-fix 6) ---------------

def _sets_cell(md):
    line = next(l for l in md.splitlines() if l.startswith("| 1 |"))
    return line.split("|")[3].strip()


def test_inactive_org_skip_is_a_scope_choice_not_a_floor():
    top = [{"kind": "org_skipped", "reason": "inactive", "object": "Old (7)",
            "detail": "status 'INACTIVE', orgId 7; not scanned"}]
    md = render_markdown(_inv(top_notes=top))
    assert _sets_cell(md) == "1" and "floor" not in md


def test_malformed_org_row_marks_totals_as_floor():
    top = [{"kind": "org_skipped", "reason": "malformed", "object": "NoId (None)",
            "detail": "status 'ACTIVE', orgId None; not scanned"}]
    inv = _inv(top_notes=top)
    md, html = render_markdown(inv), render_html(inv)
    assert _sets_cell(md) == "≥1" and "floor" in md and "floor" in html


def test_org_skip_without_reason_is_read_as_malformed():
    # A note written before `reason` existed cannot prove it was a scope choice (§7).
    top = [{"kind": "org_skipped", "object": "Old (7)", "detail": "status 'INACTIVE'"}]
    assert _sets_cell(render_markdown(_inv(top_notes=top))) == "≥1"


@pytest.mark.parametrize("cls", ["CANDIDATE_ANSWER", "CANDIDATE_VIZ", "REVIEW_DELETE"])
def test_next_text_carries_no_filter_only_caveat(cls):
    # Open item #8 (2026-10-02): a Liveboard that uses the Set ONLY as a filter is listed
    # as a dependent and classifies KEEP_FILTER, so no class's NEXT text may tell the
    # reader to hunt for filter-only Liveboards by hand.
    inv = _inv(cls=cls)
    md, html = render_markdown(inv), render_html(inv)
    for text in (md, html):
        assert "check by hand for Liveboard filters" not in text
        assert "not verified to be listed" not in text


def test_candidate_viz_next_text_is_plain():
    assert NEXT["CANDIDATE_VIZ"] == "v2: move into the visualization"


# ---------------------------------------------------------------- links (0.153.1)

from ts_cli.sets.render import object_url  # noqa: E402

BASE = "https://se.example.thoughtspot.cloud"
MG = "829a3344-657c-4d34-918d-84a7438afb59"
AG = "b8b5788b-986f-4999-9408-224d88082e3f"
LG = "da4f1be1-b6cd-47a2-84bd-f8cffe1d0696"


def _linked_inv():
    inv = _inv()
    inv["base_url"] = BASE
    m = inv["orgs"][0]["models"][0]
    m["guid"] = MG
    s = m["sets"][0]
    s.update(dependents_complete=True, dependents=[
        {"guid": AG, "name": "Basket Analysis", "type": "ANSWER", "author_id": "u"},
        {"guid": LG, "name": "Sales LB", "type": "LIVEBOARD", "author_id": "u"}],
        liveboards={LG: {"vizzes": [{"id": "Viz_2", "title": "Top"}], "filter": True}})
    return inv


def test_object_url_per_type():
    assert object_url(BASE, "MODEL", MG) == f"{BASE}/#/data/tables/{MG}"
    assert object_url(BASE + "/", "ANSWER", AG) == f"{BASE}/#/saved-answer/{AG}"
    assert object_url(BASE, "LIVEBOARD", LG) == f"{BASE}/#/pinboard/{LG}"
    # a Worksheet and a View open on the Model's data page
    assert object_url(BASE, "WORKSHEET", MG) == f"{BASE}/#/data/tables/{MG}"
    assert object_url(BASE, "VIEW", MG) == f"{BASE}/#/data/tables/{MG}"


def test_object_url_refuses_what_it_cannot_link():
    assert object_url(BASE, "SET", MG) is None              # a Set has no page
    assert object_url(None, "MODEL", MG) is None            # no base_url
    assert object_url("javascript:alert(1)", "MODEL", MG) is None
    assert object_url(BASE, "MODEL", 'x"><script>') is None  # not a GUID


def test_html_links_models_answers_and_liveboards():
    html = render_html(_linked_inv())
    assert f'href="{BASE}/#/data/tables/{MG}"' in html
    assert f'href="{BASE}/#/saved-answer/{AG}"' in html
    assert f'href="{BASE}/#/pinboard/{LG}"' in html
    assert 'target="_blank"' in html and 'rel="noopener"' in html
    # viz / filter lines name the Liveboard (linked), not just its GUID
    lb = f'<a href="{BASE}/#/pinboard/{LG}" target="_blank" rel="noopener">Sales LB</a>'
    assert f"<li>Liveboard {lb} — Liveboard filter</li>" in html
    assert f"<li>Liveboard {lb} — viz Viz_2: Top</li>" in html


def test_markdown_links_models_and_dependents():
    md = render_markdown(_linked_inv())
    assert f"/ [Dunder]({BASE}/#/data/tables/{MG})" in md
    assert f"[Basket Analysis]({BASE}/#/saved-answer/{AG})" in md
    assert f"[Sales LB]({BASE}/#/pinboard/{LG})" in md


def test_no_base_url_renders_plain_names():
    inv = _linked_inv()
    del inv["base_url"]
    html, md = render_html(inv), render_markdown(inv)
    assert "href=" not in html and "](http" not in md
    assert "Basket Analysis" in html and "Basket Analysis" in md
