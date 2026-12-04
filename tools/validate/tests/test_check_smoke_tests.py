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
    failures, info, warnings = _check(source, _good_backlog())

    assert not info
    assert not warnings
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
    failures, info, warnings = _check(source, "")

    assert not failures
    assert not warnings
    assert len(info) == 1
    assert "PASS" in info[0]
    assert "credential-setup exemption" in info[0]


# --- BL-451: the cited item is resolved ------------------------------------------------

def test_open_dated_item_naming_the_skill_passes():
    failures, info, warnings = _check(_entry(), _good_backlog())

    assert not failures, failures
    assert not warnings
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


def test_cited_item_that_does_not_name_the_skill_fails():
    # The Power BI case: BL-076 was cited before it said anything about Power BI.
    backlog = _backlog(
        index_rows=f"| {BL_A} | Smoke test for ts-object-answer-promote | 2027-01-31 |\n",
        sections=_section(title="Smoke test for `ts-object-answer-promote`"),
    )
    failures, info, _ = _check(_entry(), backlog)

    assert not info
    assert len(failures) == 1
    assert f"does not name {SKILL!r}" in failures[0]


def test_a_longer_skill_name_does_not_name_the_skill():
    backlog = _backlog(
        index_rows=f"| {BL_A} | Smoke test for {SKILL}-live | 2027-01-31 |\n",
        sections=_section(title=f"Smoke test for `{SKILL}-live`"),
    )
    failures, _, _ = _check(_entry(), backlog)

    assert len(failures) == 1
    assert f"does not name {SKILL!r}" in failures[0]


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
    failures, info, warnings = _check(_entry(), backlog)

    assert not failures, failures
    assert len(info) == 1
    assert len(warnings) == 1
    assert BL_A in warnings[0]
    assert "2026-11-15 has passed" in warnings[0]
    assert "advisory" in warnings[0]


def test_lapsed_target_reads_the_latest_deadline():
    # Two deadlines, one passed and one not: the item is still in date.
    backlog = _good_backlog(target="assess by 2026-11-15; ship by 2027-01-31.")
    failures, info, warnings = _check(_entry(), backlog)

    assert not failures, failures
    assert not warnings
    assert "target 2027-01-31" in info[0]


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
    target and main() prints WARN lines but keeps exit code 0."""
    monkeypatch.setattr(check_smoke_tests, "_today", lambda: datetime.date(2099, 1, 1))
    exit_code = _run_main()

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "WARN  ALLOWLIST entry" in out
