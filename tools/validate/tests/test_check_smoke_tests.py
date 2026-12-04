"""Unit tests for the ALLOWLIST citation gate in check_smoke_tests.py (audit 6.3, BL-451).

The two-bucket rule (`.claude/rules/repo-audit.md`) says every audit finding must exit to
either a permanent validator or a dated backlog item. `check_allowlist_bl_references()`
re-parses this validator's own source (the runtime `set` literal drops trailing `# ...`
comments) and fails any non-credential entry whose comment cites no backlog item.
Credential-setup skills (`ts-profile-*`) are exempt — they have no API mutation flow to
defer.

BL-451: a BL-shaped string was all it checked, so entries cited a DONE item about
something else (Sisense -> BL-118) and an item that did not name the skill (Power BI ->
BL-076, before BL-076 did). Each cited item is now resolved against docs/backlog.md, and
each failure mode below has a known-bad fixture.

These tests feed the checking function synthetic ALLOWLIST-block source strings and a
synthetic backlog rather than mutating the real files.
"""
import datetime
import sys
from pathlib import Path

import check_smoke_tests

REPO = Path(__file__).resolve().parents[3]
TODAY = datetime.date(2026, 12, 4)
SKILL = "ts-convert-from-foo"
# Synthetic ids, built at runtime: check_backlog_integrity's Rule 2 fails any literal
# BL-NNN under tools/ that the real backlog does not define.
BL_A = "BL-" + "9000"
BL_B = "BL-" + "9001"


def _source(allowlist_body: str) -> str:
    """Wrap a bare ALLOWLIST literal body in a minimal, ast-parseable module source."""
    return f"ALLOWLIST = {{\n{allowlist_body}\n}}\n"


def _entry(skill: str = SKILL, bl: str = BL_A) -> str:
    return _source(f'    "{skill}",   # requires a fixture; smoke test deferred — {bl}\n')


def _backlog(index_rows: str = "", tier4_rows: str = "", sections: str = "") -> str:
    """A backlog shaped like docs/backlog.md: a Priority index with tier tables, then
    `## BL-NNN` sections."""
    return (
        "# Backlog\n\n"
        "## Priority index\n\n"
        "### Tier 2 — Schedule soon\n\n"
        "| Item | Summary | Target |\n|---|---|---|\n"
        f"{index_rows}\n"
        "### Tier 4 — Deferred\n\n"
        "| Item | Summary | Trigger |\n|---|---|---|\n"
        f"{tier4_rows}\n"
        "---\n\n"
        f"{sections}"
    )


def _section(bl: str = BL_A, title: str = f"Smoke test for `{SKILL}`",
             status: str = "OPEN.", target: str = "2027-01-31.") -> str:
    return (
        f"## {bl} — {title} `Tier 2`\n\n"
        f"**Filed:** 2026-07-11.\n"
        f"**Status:** {status}\n\n"
        f"Write the smoke test.\n\n"
        f"**Target:** {target}\n\n---\n\n"
    )


def _good_backlog(**section_kw) -> str:
    return _backlog(
        index_rows=f"| {BL_A} | Smoke test for {SKILL} | 2027-01-31 |\n",
        sections=_section(**section_kw),
    )


def _check(source: str, backlog: str):
    return check_smoke_tests.check_allowlist_bl_references(source, backlog, TODAY)


# --- citation present / absent (audit 6.3) ---------------------------------------------

def test_non_credential_entry_without_bl_reference_fails():
    source = _source(
        '    "ts-convert-from-looker",   # community contribution PR #201 — no ref\n'
    )
    failures, info, lapses = _check(source, _good_backlog())

    assert not info
    assert not lapses
    assert len(failures) == 1
    assert "ts-convert-from-looker" in failures[0]
    assert "FAIL" in failures[0]


def test_profile_prefix_entry_without_bl_reference_passes_credential_exemption():
    # ts-profile-* is the credential-setup exemption — no BL-NNN required, and this must
    # hold for a name NOT in the current four (BL requirement is prefix-based, not a
    # hardcoded name list — a future ts-profile-bigquery is covered automatically).
    source = _source(
        '    "ts-profile-bigquery",   # interactive credential setup\n'
    )
    failures, info, lapses = _check(source, "")

    assert not failures
    assert not lapses
    assert len(info) == 1
    assert "PASS" in info[0]
    assert "credential-setup exemption" in info[0]


# --- BL-451: the cited item is resolved ------------------------------------------------

def test_open_dated_item_naming_the_skill_passes():
    failures, info, lapses = _check(_entry(), _good_backlog())

    assert not failures, failures
    assert not lapses
    assert len(info) == 1
    assert SKILL in info[0]
    # The PASS line reports what was resolved, which a regex-only check cannot know.
    assert f"{BL_A} OPEN, target 2027-01-31" in info[0]


def test_cited_item_with_no_section_fails():
    backlog = _backlog(index_rows=f"| {BL_A} | Smoke test for {SKILL} | 2027-01-31 |\n")
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert BL_A in failures[0]
    assert f"no `## {BL_A}` section" in failures[0]


def test_cited_item_closed_by_struck_index_row_fails():
    # The struck row alone closes it: the Target cell is a live date and the section
    # still says OPEN, so only the strike-through can produce this failure.
    backlog = _backlog(
        index_rows=f"| ~~{BL_A}~~ | ~~Smoke test for {SKILL}~~ | 2027-01-31 |\n",
        sections=_section(),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert "is closed" in failures[0]


def test_cited_item_closed_by_index_target_cell_fails():
    backlog = _backlog(
        index_rows=f"| {BL_A} | Smoke test for {SKILL} | DONE (2026-11-26) |\n",
        sections=_section(),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert "is closed" in failures[0]


def test_cited_item_closed_by_status_fails():
    # No index row, so the section decides (the Sisense case: BL-118 was DONE).
    backlog = _backlog(sections=_section(status="DONE 2026-07-20."))
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert "is closed" in failures[0]


def test_cited_item_whose_section_says_closed_but_index_row_is_open_fails():
    backlog = _good_backlog(status="RESOLVED 2026-11-30.")
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert "section says closed while its index row is open" in failures[0]


NOT_SMOKE_ITEM = f"is not a smoke-test item for {SKILL!r}"


def test_cited_item_that_does_not_name_the_skill_fails():
    # The Power BI case: BL-076 was cited before it said anything about Power BI.
    backlog = _backlog(
        index_rows=f"| {BL_A} | Smoke test for ts-object-answer-promote | 2027-01-31 |\n",
        sections=_section(title="Smoke test for `ts-object-answer-promote`"),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert NOT_SMOKE_ITEM in failures[0]


def test_a_longer_skill_name_does_not_name_the_skill():
    backlog = _backlog(
        index_rows=f"| {BL_A} | Smoke test for {SKILL}-live | 2027-01-31 |\n",
        sections=_section(title=f"Smoke test for `{SKILL}-live`"),
    )
    failures, _, _ = _check(_entry(), backlog)

    assert len(failures) == 1
    assert NOT_SMOKE_ITEM in failures[0]


def _unrelated_section(bl: str, title: str) -> str:
    """An OPEN, dated item about something else whose BODY discusses the skill at length
    (the BL-460 shape: a Tableau formula item citing ts-convert-from-tableau)."""
    return (
        f"## {bl} — {title} `Tier 2`\n\n"
        f"**Status:** OPEN.\n\n"
        f"`{SKILL}` passes unknown functions through; its smoke test would not catch "
        f"this either.\n\n"
        f"**Target:** 2027-01-31.\n\n---\n\n"
    )


def test_open_dated_item_mentioning_the_skill_only_in_its_body_fails():
    # BL-451's class: an unrelated OPEN item carried the exemption because its section
    # mentioned the skill (and even the word "smoke") somewhere in the body.
    backlog = _backlog(
        index_rows=f"| {BL_A} | Unknown-function pass-through in formulas | 2027-01-31 |\n",
        sections=_unrelated_section(BL_A, "Unknown-function pass-through in formulas"),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert NOT_SMOKE_ITEM in failures[0]


def test_item_naming_the_skill_in_its_heading_but_not_about_smoke_fails():
    backlog = _backlog(
        index_rows=f"| {BL_A} | {SKILL}: wrong join type on a role-playing date | 2027-01-31 |\n",
        sections=_section(title=f"`{SKILL}` emits the wrong join type on a role-playing date"),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert NOT_SMOKE_ITEM in failures[0]


def test_neighbouring_id_of_the_right_item_fails():
    # The BL-118 / BL-119 near miss: the cited id is one off the smoke-test item, and the
    # neighbour is OPEN, dated and mentions the skill in its body.
    backlog = _backlog(
        index_rows=(f"| {BL_A} | Smoke test for {SKILL} | 2027-01-31 |\n"
                    f"| {BL_B} | Unknown-function pass-through in formulas | 2027-01-31 |\n"),
        sections=_section() + _unrelated_section(BL_B, "Unknown-function pass-through"),
    )
    failures, info, _ = _check(_entry(bl=BL_B), backlog)
    assert not info
    assert len(failures) == 1
    assert BL_B in failures[0] and NOT_SMOKE_ITEM in failures[0]

    # ...and the right id passes against the same backlog.
    failures, info, _ = _check(_entry(bl=BL_A), backlog)
    assert not failures, failures


def test_smoke_in_the_target_cell_does_not_make_a_smoke_item():
    # Re-review input 1: only the Summary cell is read, so a Target note that mentions
    # the smoke test fixture says nothing about what the item is.
    backlog = _backlog(
        index_rows=(f"| {BL_A} | {SKILL}: LOD formulas mistranslated | "
                    f"2027-01-31 (land with the smoke test fixture) |\n"),
        sections=_section(title=f"`{SKILL}`: LOD formulas mistranslated"),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert NOT_SMOKE_ITEM in failures[0]


def test_smoke_inside_a_file_name_is_not_smoke_test():
    # Re-review input 2: "smoke" as a substring of `smoke_ts_audit.py` is not the
    # words "smoke test".
    title = f"{SKILL}: parse crash on a .twbx with no extract (see smoke_ts_audit.py notes)"
    backlog = _backlog(index_rows=f"| {BL_A} | {title} | 2027-01-31 |\n",
                       sections=_section(title=title))
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert NOT_SMOKE_ITEM in failures[0]


def test_smoke_tested_is_not_smoke_test():
    title = f"{SKILL} output is smoke-tested only by hand"
    backlog = _backlog(index_rows=f"| {BL_A} | {title} | 2027-01-31 |\n",
                       sections=_section(title=title))
    failures, _, _ = _check(_entry(), backlog)

    assert len(failures) == 1
    assert NOT_SMOKE_ITEM in failures[0]


def test_smoke_tests_plural_and_hyphenated_are_smoke_test():
    for title in (f"Smoke tests for `{SKILL}`", f"Smoke-test backfills: `{SKILL}`"):
        backlog = _backlog(index_rows=f"| {BL_A} | {title} | 2027-01-31 |\n",
                           sections=_section(title="Backfills"))
        failures, info, _ = _check(_entry(), backlog)
        assert not failures, (title, failures)
        assert f"{BL_A} OPEN" in info[0]


def test_known_limitation_another_skills_smoke_item_naming_this_skill_passes():
    """KNOWN LIMITATION, pinned (module docstring): another skill's smoke-test item that
    names this skill in passing still carries this skill's exemption. Re-review input 3.
    If a stricter rule lands, this test should flip to expect a failure."""
    title = (f"Write a smoke test for ts-convert-from-qlik, reusing `{SKILL}`'s parse "
             f"fixture loader")
    backlog = _backlog(
        index_rows=f"| {BL_A} | Smoke test for ts-convert-from-qlik | 2027-01-31 |\n",
        sections=_section(title=title),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not failures, failures
    assert f"{BL_A} OPEN, target 2027-01-31" in info[0]


def test_skill_named_only_in_the_index_row_passes():
    backlog = _backlog(
        index_rows=f"| {BL_A} | Smoke test for {SKILL} | 2027-01-31 |\n",
        sections=_section(title="Smoke-test backfills for the converters"),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not failures, failures
    assert f"{BL_A} OPEN, target 2027-01-31" in info[0]


def test_cited_item_with_no_iso_date_target_fails():
    # The BL-119 shape: Tier 4, an event trigger and no date.
    backlog = _backlog(
        tier4_rows=f"| {BL_A} | Smoke test for {SKILL} | first fixture bundle |\n",
        sections=_section(target="first live end-to-end verification."),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert "no ISO-date target" in failures[0]


def test_every_cited_item_must_resolve():
    source = _source(
        f'    "{SKILL}",   # deferred — {BL_A}; see also {BL_B}\n'
    )
    failures, info, _ = _check(source, _good_backlog())

    assert not info
    assert len(failures) == 1
    assert BL_B in failures[0]


def test_lapsed_target_warns_and_does_not_fail():
    backlog = _good_backlog(target="2026-11-15.")
    failures, info, lapses = _check(_entry(), backlog)

    assert not failures, failures
    assert len(info) == 1
    assert lapses == [check_smoke_tests.Lapse(SKILL, 2, BL_A, datetime.date(2026, 11, 15))]
    lines = check_smoke_tests.lapse_warning_lines(lapses, TODAY)
    warn = [ln for ln in lines if ln.startswith("WARN  ")]
    assert len(warn) == 1
    assert BL_A in warn[0]
    assert "2026-11-15 has passed" in warn[0]
    assert "advisory" in warn[0]


def test_overdue_agrees_with_w1():
    # One rule for overdue: the earliest deadline that has passed, as W1 reads it. The
    # reviewer's input is overdue for W1 on 2026-12-04, so it must be for this gate too.
    backlog = _good_backlog(target="assess by 2026-11-15; ship by 2027-01-31.")
    failures, info, lapses = _check(_entry(), backlog)
    w1 = check_smoke_tests.cbi.target_report(backlog, TODAY).overdue

    assert not failures, failures
    assert w1 == [(BL_A, "2026-11-15", 19)]
    assert [(lp.bl_id, lp.due.isoformat(), (TODAY - lp.due).days) for lp in lapses] == w1
    assert "target 2026-11-15, 2027-01-31" in info[0]


def test_lapse_lines_are_visible_on_a_pass_and_ascii():
    lapses = [check_smoke_tests.Lapse(SKILL, 7, BL_A, datetime.date(2026, 11, 15))]
    lines = check_smoke_tests.lapse_warning_lines(lapses, TODAY)

    # pre-commit's run_check shows only `^NOTE ` lines for a passing check.
    assert lines[0].startswith("NOTE  smoke-test exemptions: 1 ALLOWLIST exemption(s)")
    assert f"{SKILL} -> {BL_A} (target 2026-11-15)" in lines[0]
    assert not any(ln.startswith("::warning") for ln in lines)
    assert all(ln.isascii() for ln in lines)


def test_lapse_lines_carry_an_annotation_under_github_actions():
    lapses = [check_smoke_tests.Lapse(SKILL, 7, BL_A, datetime.date(2026, 11, 15))]
    lines = check_smoke_tests.lapse_warning_lines(lapses, TODAY, github_actions=True)

    annotations = [ln for ln in lines if ln.startswith("::warning title=")]
    assert len(annotations) == 1
    assert "Smoke-test exemptions (advisory)::" in annotations[0]
    assert BL_A in annotations[0]
    assert all(ln.isascii() for ln in lines)


def test_no_lapse_prints_nothing():
    assert check_smoke_tests.lapse_warning_lines([], TODAY, github_actions=True) == []


def test_mixed_block_reports_only_the_bad_entry():
    backlog = _good_backlog()
    source = _source(
        '    "ts-profile-thoughtspot",   # interactive credential setup\n'
        f'    "{SKILL}", # smoke test deferred — {BL_A}\n'
        '    "ts-convert-from-tableau",  # requires fixture; no ref here\n'
    )
    failures, info, _ = _check(source, backlog)

    assert len(failures) == 1
    assert "ts-convert-from-tableau" in failures[0]
    assert len(info) == 2
    passed_skills = {line.split()[1] for line in info}
    assert passed_skills == {"ts-profile-thoughtspot", SKILL}


# --- the real repo ---------------------------------------------------------------------

def _real_inputs() -> tuple[str, str]:
    source = (REPO / "tools" / "validate" / "check_smoke_tests.py").read_text(encoding="utf-8")
    backlog = (REPO / "docs" / "backlog.md").read_text(encoding="utf-8")
    return source, backlog


def test_real_file_passes_the_gate():
    """Integration check: the actual ALLOWLIST must satisfy its own rule against the
    actual backlog with zero failures (warnings allowed: a lapsed date never fails)."""
    source, backlog = _real_inputs()
    failures, info, _ = check_smoke_tests.check_allowlist_bl_references(source, backlog)

    assert not failures, failures
    # Every current ALLOWLIST member should show up as a PASS line.
    assert len(info) == len(check_smoke_tests.ALLOWLIST)


def test_real_allowlist_comments_carry_no_inline_dates():
    """BL-451: the backlog is the only copy of a target date; dates copied into the
    ALLOWLIST comments went stale (BL-076's said 2026-09-30 after it was re-dated)."""
    source, _ = _real_inputs()
    for skill, line_no, comment in check_smoke_tests._find_allowlist_entries(source):
        assert not check_smoke_tests.cbi.ISO_DATE_RE.search(comment), (skill, line_no, comment)


def _run_main() -> int:
    argv = sys.argv
    sys.argv = ["check_smoke_tests.py", "--root", str(REPO)]
    try:
        return check_smoke_tests.main()
    finally:
        sys.argv = argv


def test_main_exits_zero_for_the_real_repo(capsys):
    """End-to-end: main() runs both the smoke-test-presence check and the citation gate
    against the real repo and must exit 0."""
    exit_code = _run_main()

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "BL-NNN reference" in out


def test_main_still_exits_zero_when_every_real_target_has_lapsed(capsys, monkeypatch):
    """A date lapsing must never turn CI red by itself: move today past every real
    target and main() prints the NOTE line and WARN lines but keeps exit code 0."""
    monkeypatch.setattr(check_smoke_tests, "_today", lambda: datetime.date(2099, 1, 1))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    exit_code = _run_main()

    out = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert any(ln.startswith("NOTE  smoke-test exemptions: ") for ln in out)
    assert any(ln.startswith("WARN  ALLOWLIST entry") for ln in out)
    assert not any(ln.startswith("::warning") for ln in out)


def test_main_annotates_lapses_under_github_actions(capsys, monkeypatch):
    monkeypatch.setattr(check_smoke_tests, "_today", lambda: datetime.date(2099, 1, 1))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    exit_code = _run_main()

    out = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert any(ln.startswith("::warning title=Smoke-test exemptions (advisory)::") for ln in out)


def test_a_failing_lapse_printer_never_changes_the_exit_code(capsys, monkeypatch):
    """The lapse warning is advisory and date-triggered: a bug in it must not turn the
    gate red on the day a date lapses (guarded as W1's emit_target_warnings is)."""
    def boom(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(check_smoke_tests, "lapse_warning_lines", boom)
    monkeypatch.setattr(check_smoke_tests, "_today", lambda: datetime.date(2099, 1, 1))
    exit_code = _run_main()

    out = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert "NOTE  smoke-test exemption warning could not run: RuntimeError" in out
