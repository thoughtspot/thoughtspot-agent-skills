"""Unit tests for check_backlog_integrity.py.

Rules 2 and 3 shell out to git, so tests build small real git repos under tmp_path
rather than mocking subprocess — same approach as test_check_repo_hygiene.py.

NOTE: conflict-marker strings are built by repetition ("<" * 7) and never written as
literals. A literal in this file would be picked up by Rule 3 scanning the repo's
own tracked files.

NOTE: the same trap applies to Rule 2. This file lives under tools/, which is inside
CITATION_SCOPE, so any literal, contiguous "BL" + dash + digits placeholder written
here for the dangling-citation tests below would itself become a real, unresolved
citation the moment this file is committed — a false positive baked into the
validator's own suite. The three placeholder ids used by those tests are therefore
built by concatenation, never written as a literal contiguous token.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import check_backlog_integrity as cbi

VALIDATE = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _init_repo(root: Path) -> None:
    _git(["init", "-q"], root)
    _git(["config", "user.email", "test@example.com"], root)
    _git(["config", "user.name", "Test"], root)


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _commit_all(root: Path) -> None:
    _git(["add", "-A"], root)
    _git(["commit", "-qm", "fixture"], root)


def _run(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(VALIDATE / "check_backlog_integrity.py"), "--root", str(root)],
        capture_output=True, text=True,
    )


CLEAN_BACKLOG = """# Backlog

## BL-001 -- First item `Tier 1`

**Status:** OPEN.

## BL-002 -- Second item `Tier 2`

**Status:** OPEN.
"""


def test_duplicate_heading_detected(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", (FIXTURES / "backlog_dup_bl171.md").read_text())
    _commit_all(tmp_path)

    dups = cbi.duplicate_headings(tmp_path)

    assert dups == [("docs/backlog.md:BL-171", 2)]


def test_clean_backlog_has_no_duplicates(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _commit_all(tmp_path)

    assert cbi.duplicate_headings(tmp_path) == []


def test_duplicate_heading_fails_cli_and_names_the_id(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", (FIXTURES / "backlog_dup_bl171.md").read_text())
    _commit_all(tmp_path)

    result = _run(tmp_path)

    assert result.returncode == 1
    assert "BL-171" in result.stdout


def test_id_sectioned_in_both_live_and_archive_is_flagged(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(tmp_path, "docs/backlog-archive.md", "# Archive\n\n## BL-002 -- Second item\n\nDone.\n")
    _commit_all(tmp_path)

    assert cbi.cross_file_duplicates(tmp_path) == ["BL-002"]


def test_suffixed_ids_stay_distinct(tmp_path):
    """BL-003, BL-003b, BL-003c and BL-003-UMBRELLA are four separate archived items.
    A `BL-\\d+` pattern prefix-matches all four to "BL-003" and manufactures a
    duplicate. This test fails against that regex and is the regression guard for it.
    """
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(
        tmp_path,
        "docs/backlog-archive.md",
        "# Archive\n\n"
        "## BL-003 -- Umbrella parent\n\nDone.\n\n"
        "## BL-003b -- Second part\n\nDone.\n\n"
        "## BL-003c -- Third part\n\nDone.\n\n"
        "## BL-003-UMBRELLA -- The umbrella\n\nDone.\n",
    )
    _commit_all(tmp_path)

    assert cbi.section_headings(
        cbi._read(tmp_path, "docs/backlog-archive.md")
    ) == ["BL-003", "BL-003b", "BL-003c", "BL-003-UMBRELLA"]
    assert cbi.duplicate_headings(tmp_path) == []


def test_heading_id_stops_before_trailing_punctuation(tmp_path):
    """A heading written as "## BL-171: Something" must resolve to the id "BL-171",
    not "BL-171:" — otherwise a genuine duplicate written with adjacent punctuation
    would evade Rule 1 entirely (the id would never collide with a plain "BL-171")."""
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", "# Backlog\n\n## BL-171: Something\n\nDone.\n")
    _commit_all(tmp_path)

    assert cbi.section_headings(cbi._read(tmp_path, "docs/backlog.md")) == ["BL-171"]


# Placeholder ids for the dangling-citation tests below. Built by concatenation
# (never as a literal contiguous "BL" + dash + digits token) — see the module
# docstring note on why a literal here would be a self-inflicted false positive.
_UNDEFINED_BL_A = "BL-" + "999"
_UNDEFINED_BL_B = "BL-" + "888"
_UNDEFINED_BL_C = "BL-" + "777"


def test_dangling_citation_detected(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(tmp_path, "agents/cli/demo/SKILL.md", f"Fixed under {_UNDEFINED_BL_A}.\n")
    _commit_all(tmp_path)

    dangling = cbi.dangling_citations(tmp_path)

    assert list(dangling) == [_UNDEFINED_BL_A]
    assert dangling[_UNDEFINED_BL_A] == ["agents/cli/demo/SKILL.md:1"]


def test_dangling_citation_two_ids_on_one_line_both_reported(tmp_path):
    """Docstring claim: dangling_citations() greps whole lines rather than using
    `git grep -o`, specifically so one line carrying two ids reports both. Pin it
    here — if the implementation ever collapsed to capturing only the first id per
    line (e.g. `.search()` instead of `.findall()` over the line body), this test
    fails while the single-id test above would still pass."""
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(
        tmp_path,
        "tools/demo/two_ids.md",
        f"Superseded {_UNDEFINED_BL_A} and also touches {_UNDEFINED_BL_B} here.\n",
    )
    _commit_all(tmp_path)

    dangling = cbi.dangling_citations(tmp_path)

    assert _UNDEFINED_BL_A in dangling
    assert _UNDEFINED_BL_B in dangling
    assert dangling[_UNDEFINED_BL_A] == ["tools/demo/two_ids.md:1"]
    assert dangling[_UNDEFINED_BL_B] == ["tools/demo/two_ids.md:1"]


def test_resolvable_citation_is_not_flagged(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(tmp_path, "tools/ts-cli/ts_cli/demo.py", "# See BL-001 for context.\n")
    _commit_all(tmp_path)

    assert cbi.dangling_citations(tmp_path) == {}


def test_citation_in_docs_is_out_of_scope(tmp_path):
    """docs/ is a point-in-time record — a spec citing a since-renumbered id is
    correct as history and must not fail the gate."""
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(
        tmp_path,
        "docs/superpowers/specs/2026-01-01-old-design.md",
        f"Filed as {_UNDEFINED_BL_B}.\n",
    )
    _commit_all(tmp_path)

    assert cbi.dangling_citations(tmp_path) == {}


def test_archive_index_row_counts_as_defined(tmp_path):
    """An archived item keeps its number and stays a legitimate citation target,
    even when it no longer owns a `## BL-NNN` section."""
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG + "\n- BL-003 — Archived thing — Done\n")
    _write(tmp_path, "agents/cli/demo/SKILL.md", "Historical: BL-003.\n")
    _commit_all(tmp_path)

    assert cbi.dangling_citations(tmp_path) == {}


def test_untracked_file_citation_is_ignored(tmp_path):
    """Rule 2 uses `git grep`, so it sees tracked content only — an uncommitted
    scratch file must not fail the gate."""
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _commit_all(tmp_path)
    _write(tmp_path, "agents/scratch.md", f"{_UNDEFINED_BL_C} notes\n")  # deliberately not committed

    assert cbi.dangling_citations(tmp_path) == {}


def test_git_lines_raises_on_non_repo_directory(tmp_path):
    """`git grep` exits 128 ("not a git repository") outside any repo — the exit-1
    "no matches" shortcut must not swallow that. Deliberately skips _init_repo: a
    fail-open here means the gate reports clean because it could not run at all,
    which is worse than reporting nothing."""
    with pytest.raises(cbi.GitUnavailable):
        cbi._git_lines(["grep", "-nI", "-e", "BL-[0-9]+", "--", "agents"], tmp_path)


def test_cli_exits_2_when_git_is_unavailable(tmp_path):
    """The CLI must fail loudly (exit 2), not silently report clean (exit 0), when
    run against a directory git refuses to operate on. This is the regression guard
    for the fail-open bug: against the old _git_lines (non-zero exit -> []), this
    same setup returns exit 0 with "Backlog integrity clean" — a validator reporting
    success because it could not run at all."""
    result = _run(tmp_path)  # tmp_path is not a git repo — no _init_repo call

    assert result.returncode == 2
    assert result.returncode != 0
    assert result.returncode != 1
    combined = result.stdout + result.stderr
    assert "could not run" in combined
    assert "not a git repository" in combined


# Built by repetition, never as literals — a literal here would be found by Rule 3
# when it scans this repo's own tracked files.
_OURS = "<" * 7
_THEIRS = ">" * 7
_SPLIT = "=" * 7


def test_conflict_markers_detected(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(
        tmp_path,
        "notes.md",
        f"intro\n{_OURS} HEAD\nmine\n{_SPLIT}\ntheirs\n{_THEIRS} origin/main\noutro\n",
    )
    _commit_all(tmp_path)

    hits = cbi.conflict_markers(tmp_path)

    assert hits == ["notes.md:2", "notes.md:4", "notes.md:6"]


def test_setext_underline_alone_is_not_a_conflict(tmp_path):
    """A bare 7-equals line is a legal Markdown setext h1 underline. It counts only
    when the same file also carries an ours/theirs marker."""
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(tmp_path, "readme.md", f"Title\n{_SPLIT}\n\nBody text.\n")
    _commit_all(tmp_path)

    assert cbi.conflict_markers(tmp_path) == []


def test_conflict_marker_fails_cli(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _write(tmp_path, "notes.md", f"{_OURS} HEAD\nmine\n")
    _commit_all(tmp_path)

    result = _run(tmp_path)

    assert result.returncode == 1
    assert "notes.md:1" in result.stdout


def test_binary_file_does_not_crash_the_scan(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    (tmp_path / "blob.bin").write_bytes(bytes(range(256)))
    _commit_all(tmp_path)

    assert cbi.conflict_markers(tmp_path) == []


def test_cli_exits_2_when_conflict_markers_rule_hits_git_unavailable(tmp_path, monkeypatch):
    """Regression guard for the widened guard itself. dangling_citations() is called
    first in main() and, against a plain non-repo directory, always raises before
    conflict_markers() is ever reached — so the plain non-repo scenario in
    test_cli_exits_2_when_git_is_unavailable above passes identically whether the
    try/except wraps both rules or only dangling_citations(). It cannot tell the two
    implementations apart.

    This test forces the discriminating case directly: dangling_citations() succeeds
    (real, valid repo) and conflict_markers() is the one that raises GitUnavailable.
    If the guard is scoped tightly around dangling_citations() only, this call escapes
    as an uncaught traceback instead of returning 2.
    """
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _commit_all(tmp_path)

    def _boom(root):
        raise cbi.GitUnavailable("simulated failure for the widened-guard test")

    monkeypatch.setattr(cbi, "conflict_markers", _boom)
    monkeypatch.setattr(sys, "argv", ["check_backlog_integrity.py", "--root", str(tmp_path)])

    assert cbi.main() == 2


# ---------------------------------------------------------------------------
# Warning W1 (BL-471 first slice): overdue and non-date targets on OPEN items.
#
# Same Rule 2 trap as above: every placeholder id below is built by _bl(), never
# written as a contiguous literal, so this file cites nothing undefined.
#
# Each fixture item isolates ONE rule: a closed item is closed by exactly one
# source and is otherwise open with a past target, so removing that rule makes it
# reappear as overdue; an open item is a known-bad wording that a looser rule
# would silently close.
# ---------------------------------------------------------------------------

import datetime

TODAY = datetime.date(2026, 12, 4)
PAST = "2026-11-01"  # 33 days before TODAY


def _bl(n: int) -> str:
    return "BL" + "-" + f"{900 + n}"


# (n, index row or None, heading tail, body lines)
# index row: (struck, target cell, tier)
W1_ITEMS = [
    # --- closed, each by one source only ---------------------------------------
    (1, (True, PAST, "2"), "struck index row only `Tier 2`",
     ["**Status:** OPEN.", f"**Target:** {PAST}."]),
    (2, (False, "DONE (2026-11-20)", "2"), "index Target cell only `Tier 2`",
     ["**Status:** OPEN.", f"**Target:** {PAST}."]),
    (3, None, "heading only `Tier 2` -- **RESOLVED 2026-11-02**",
     [f"**Target:** {PAST}."]),
    (4, None, "heading only, plain — DONE `Tier 3`",
     [f"**Target:** {PAST}."]),
    (5, None, "status only `Tier 3`",
     ["**Status:** DONE (2026-11-03, PR #1).", f"**Target:** {PAST}."]),
    (6, None, "check-mark target only `Tier 3`",
     ["**Status:** OPEN.", "**Target:** ✅ done"]),
    (7, None, "status with a check mark and a PR ref `Tier 3`",
     ["**Status:** ✅ DONE in PR #229 (ts-cli v0.1.0).", f"**Target:** {PAST}."]),
    (8, None, "status resolved by design, em dash `Tier 3`",
     ["**Status:** RESOLVED BY DESIGN CHANGE 2026-07-28 — see the spec.",
      f"**Target:** {PAST}."]),
    # one per closure word and per separator, so removing any one is caught
    (9, None, "closure word SHIPPED `Tier 3`", ["**Status:** SHIPPED (2026-11-02).", f"**Target:** {PAST}."]),
    (10, None, "closure word RETIRED `Tier 3`", ["**Status:** RETIRED 2026-11-08.", f"**Target:** {PAST}."]),
    (11, None, "closure word CLOSED `Tier 3`", ["**Status:** CLOSED (2026-11-02).", f"**Target:** {PAST}."]),
    (12, None, "closure word FIXED `Tier 3`", ["**Status:** FIXED (2026-11-02).", f"**Target:** {PAST}."]),
    (13, None, "closure word COMPLETE `Tier 3`", ["**Status:** COMPLETE (2026-11-02).", f"**Target:** {PAST}."]),
    (14, None, "closure word COMPLETED `Tier 3`", ["**Status:** COMPLETED (2026-11-02).", f"**Target:** {PAST}."]),
    (15, None, "closure word SUPERSEDED `Tier 3`", ["**Status:** SUPERSEDED (2026-11-02).", f"**Target:** {PAST}."]),
    (16, None, "closure word DELIVERED `Tier 3`", ["**Status:** DELIVERED (2026-11-02).", f"**Target:** {PAST}."]),
    (17, None, "separator comma `Tier 3`", ["**Status:** DONE, see #3.", f"**Target:** {PAST}."]),
    (18, None, "separator colon `Tier 3`", ["**Status:** DONE: shipped in #12.", f"**Target:** {PAST}."]),
    (19, None, "separator double hyphen `Tier 3`", ["**Status:** DONE -- see the spec.", f"**Target:** {PAST}."]),
    (28, None, "separator full stop `Tier 3`", ["**Status:** DONE.", f"**Target:** {PAST}."]),
    (29, None, "separator end of value `Tier 3`", ["**Status:** DONE", f"**Target:** {PAST}."]),
    # the Status paragraph ends at a blank line or the next **Field:** marker
    (30, None, "status cut at a field marker `Tier 3`",
     ["**Status:** DONE (2026-11-02). **Owner:** pending review.", f"**Target:** {PAST}."]),
    (31, None, "status cut at a blank line `Tier 3`",
     ["**Status:** DONE (2026-11-02).", "The follow-up is still open elsewhere.",
      f"**Target:** {PAST}."]),
    # qualifier words inside a code span or a hyphen-joined word are not qualifiers
    (32, None, "code span is not a qualifier `Tier 3`",
     ["**Status:** DONE (2026-11-02) — documents `--policy PARTIAL`.", f"**Target:** {PAST}."]),
    (33, None, "hyphen-joined words are not qualifiers `Tier 3`",
     ["**Status:** DONE (2026-11-02) — counts datasource-scoped sets, read-only.",
      f"**Target:** {PAST}."]),
    # --- open: known-bad wordings a looser rule would close ---------------------
    (20, (False, "—", "3"), "half done, check mark on the done half `Tier 3`",
     ["**Status:** PARTIAL — (a) DONE (2026-07-11, ts-cli v0.47.0).",
      "**Target:** ✅ (a) shipped; (b) alongside the next converter."]),
    (21, None, "done in part `Tier 3`",
     ["**Status:** DONE in part (2026-11-04, ts-audit 3.17.0); S16 remains.",
      f"**Target:** {PAST}."]),
    (22, None, "done, partially `Tier 3`",
     ["**Status:** DONE (partially).", f"**Target:** {PAST}."]),
    (23, None, "a partial heading `Tier 3` — RESOLVED (partly)",
     [f"**Target:** {PAST}."]),
    (24, None, "lower-case status `Tier 3`",
     ["**Status:** fixed: the Snowflake half, see #12.", f"**Target:** {PAST}."]),
    (25, None, "Tableau LOD — FIXED with an empty dimension list drops rows `Tier 2`",
     ["**Status:** OPEN.", f"**Target:** {PAST}."]),
    (26, None, "done for some of it `Tier 3`",
     ["**Status:** DONE 2026-07-28 for the three filed skills — two remain.",
      f"**Target:** {PAST}."]),
    (27, None, "a qualifier in the check-mark target `Tier 3`",
     ["**Status:** OPEN.", "**Target:** ✅ done (partly)."]),
    # the reviewer's wordings; each carries exactly one qualifier unless noted
    (60, None, "remains `Tier 3`", ["**Status:** DONE — (b) remains.", f"**Target:** {PAST}."]),
    (61, None, "bare open `Tier 3`", ["**Status:** DONE (a). (b) open.", f"**Target:** {PAST}."]),
    (62, None, "except `Tier 3`", ["**Status:** DONE, except the Databricks half.", f"**Target:** {PAST}."]),
    (63, None, "only `Tier 3`", ["**Status:** DONE (Snowflake only).", f"**Target:** {PAST}."]),
    (64, None, "pending `Tier 3`", ["**Status:** FIXED (Databricks pending).", f"**Target:** {PAST}."]),
    (65, None, "part of, not started (two) `Tier 3`",
     ["**Status:** RESOLVED — part 1 of 2; part 2 is not started.", f"**Target:** {PAST}."]),
    (66, None, "outstanding `Tier 3`",
     ["**Status:** SHIPPED: phase 1. Phase 2 outstanding.", f"**Target:** {PAST}."]),
    (67, None, "a heading with an open half `Tier 3` — DONE (a), (b) open",
     [f"**Target:** {PAST}."]),
    (68, (False, "DONE (a only)", "3"), "index cell with a qualifier `Tier 3`",
     ["**Status:** OPEN.", f"**Target:** {PAST}."]),
    (69, None, "check mark with except `Tier 3`",
     ["**Status:** OPEN.", "**Target:** ✅ done, except (b)."]),
    (70, None, "partial `Tier 3`", ["**Status:** DONE — partial.", f"**Target:** {PAST}."]),
    (71, None, "partly `Tier 3`", ["**Status:** DONE — partly.", f"**Target:** {PAST}."]),
    (72, None, "in part `Tier 3`", ["**Status:** DONE — in part.", f"**Target:** {PAST}."]),
    (73, None, "scoped `Tier 3`", ["**Status:** DONE (scoped).", f"**Target:** {PAST}."]),
    (74, None, "still open, upper case `Tier 3`",
     ["**Status:** DONE — Databricks still OPEN.", f"**Target:** {PAST}."]),
    (75, None, "not yet `Tier 3`", ["**Status:** DONE — not yet released.", f"**Target:** {PAST}."]),
    (76, None, "not started `Tier 3`", ["**Status:** DONE — phase two not started.", f"**Target:** {PAST}."]),
    (77, None, "part N of `Tier 3`", ["**Status:** DONE — part 1 of 2.", f"**Target:** {PAST}."]),
    # wrapped lines: the qualifier is on line 2
    (78, None, "qualifier on the second line `Tier 3`",
     ["**Status:** DONE (2026-11-03) — the Snowflake half;\n(b) still open.",
      f"**Target:** {PAST}."]),
    # --- section closed, index row open: reported, never dropped -----------------
    (80, (False, "next SF pass", "2"), "index open, heading closed `Tier 2` — DONE",
     [f"**Target:** {PAST}."]),
    (81, (False, "next SF pass", "2"), "index open, status closed `Tier 2`",
     ["**Status:** RESOLVED 2026-07-31 -- fixed in v0.1.", f"**Target:** {PAST}."]),
    (82, (False, "next SF pass", "2"), "index open, status closed with a qualifier `Tier 2`",
     ["**Status:** RESOLVED (2026-09-08) — what remains is cosmetic.", f"**Target:** {PAST}."]),
    (83, (False, "next SF pass", "2"), "index open, check-mark target `Tier 2`",
     ["**Status:** OPEN.", "**Target:** ✅ done"]),
    # --- targets -----------------------------------------------------------------
    (40, (False, "2026-12-31", "2"), "section re-dated earlier than the index `Tier 2`",
     ["**Status:** OPEN.", "**Target:** 2026-11-30."]),
    (41, (False, "2026-11-30 (re-dated 2026-10-29; was due by 2026-10-15)", "2"),
     "index-only target with a parenthesised note `Tier 2`", ["**Status:** OPEN."]),
    (42, None, "deadline after 'by' `Tier 2`", ["**Target:** by 2026-11-15."]),
    (43, None, "live date after a struck one `Tier 2`",
     ["**Target:** ~~2026-10-31~~ 2026-11-20 (re-dated)."]),
    (44, (False, "demand-driven", "4"), "two deadlines, in Tier 4 `Tier 4`",
     ["**Status:** Open",
      "**Target:** Assess feasibility by 2026-09-30; ship first recipe by 2026-12-31."]),
    (45, None, "future deadline after 'or' `Tier 2`",
     ["**Target:** next Tableau skill touch, or 2026-12-31, whichever comes first."]),
    (46, None, "a date that is context, not a deadline `Tier 2`",
     ["**Target:** after the 2026-10-29 audit fixes."]),
    (47, None, "re-dated, with the lapsed date in prose `Tier 2`",
     ["**Filed:** 2026-10-01. **Target:** 2027-01-31. Re-dated 2026-11-18: the first "
      "target, 2026-10-31, passed."]),
    (48, None, "future target `Tier 2`", ["**Target:** 2027-01-31."]),
    (49, (False, "next Tableau pass", "2"), "event-style `Tier 2`",
     ["**Target:** next Tableau pass."]),
    (50, (False, "demand-driven", "4"), "deferred, index tier `Tier 4`", []),
    (51, None, "deferred, heading tier only `Tier 4`",
     ["**Target:** when data access is available."]),
    (52, None, "two passed deadlines `Tier 2`",
     ["**Target:** High-severity items by 2026-07-15. Medium-severity items by 2026-09-30."]),
    (53, None, "deadline after 'until' `Tier 2`", ["**Target:** hold until 2026-11-12."]),
    (54, None, "deadline after 'before' `Tier 2`", ["**Target:** land it before 2026-11-13."]),
    (55, None, "deadline after 'due' `Tier 2`", ["**Target:** first half due 2026-11-14."]),
    (56, None, "deadline after 'target:' `Tier 2`",
     ["**Target:** next validator pass; hard target: 2026-11-16."]),
    (57, None, "deadline after 'or' on the second line `Tier 2`",
     ["**Target:** the next converter pass, or\n2026-11-20, whichever comes first."]),
    (58, None, "a second-line deadline in a two-part target `Tier 2`",
     ["**Target:** 2027-01-31 for part (b);\npart (a) by 2026-11-15."]),
    (59, None, "two Target lines `Tier 2`",
     ["**Target:** 2027-01-31.", "Some prose between the two.", "**Target:** 2026-11-10."]),
]

CLOSED_IDS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 28, 29,
              30, 31, 32, 33]
QUALIFIED_OVERDUE_IDS = [21, 22, 23, 24, 25, 26, 60, 61, 62, 63, 64, 65, 66, 67, 68,
                         70, 71, 72, 73, 74, 75, 76, 77, 78]
SECTION_CLOSED_IDS = [80, 81, 82, 83]
DEADLINES = {
    40: ("2026-11-30", 4), 41: ("2026-11-30", 4), 42: ("2026-11-15", 19),
    43: ("2026-11-20", 14), 44: ("2026-09-30", 65), 52: ("2026-07-15", 142),
    53: ("2026-11-12", 22), 54: ("2026-11-13", 21), 55: ("2026-11-14", 20),
    56: ("2026-11-16", 18), 57: ("2026-11-20", 14), 58: ("2026-11-15", 19),
    59: ("2026-11-10", 24),
}


def _w1_backlog() -> str:
    tiers: dict[str, list[str]] = {}
    for n, row, _, _ in W1_ITEMS:
        if row is None:
            continue
        struck, target, tier = row
        cell = f"~~{_bl(n)}~~" if struck else _bl(n)
        tiers.setdefault(tier, []).append(f"| {cell} | summary | {target} |")
    out = ["# Backlog", "", "## Priority index", ""]
    for tier in sorted(tiers):
        out += [f"### Tier {tier} — x", "", "| Item | Summary | Target |", "|---|---|---|"]
        out += tiers[tier] + [""]
    out += ["---", ""]
    for n, _, heading, body in W1_ITEMS:
        out += [f"## {_bl(n)} — {heading}", ""]
        for line in body:
            out += [line, ""]
    return "\n".join(out)


def _w1(today: datetime.date = TODAY):
    report = cbi.target_report(_w1_backlog(), today)
    return ({r[0]: (r[1], r[2]) for r in report.overdue}, report.missing,
            report.deferred, report.section_closed)


def _everywhere(n: int) -> bool:
    overdue, missing, deferred, section_closed = _w1()
    return any(_bl(n) in lst for lst in (overdue, missing, deferred, section_closed))


@pytest.mark.parametrize("n", CLOSED_IDS)
def test_w1_each_closure_rule_closes_on_its_own(n):
    assert not _everywhere(n)


@pytest.mark.parametrize("n", QUALIFIED_OVERDUE_IDS)
def test_w1_qualified_or_title_closure_word_stays_open_and_overdue(n):
    overdue, _, _, _ = _w1()
    assert overdue.get(_bl(n)) == (PAST, 33)


@pytest.mark.parametrize("n", [20, 27, 69])
def test_w1_half_done_check_mark_target_is_open_and_missing(n):
    """BL-111's shape and its siblings: a check mark over a half-done target."""
    _, missing, _, _ = _w1()
    assert _bl(n) in missing


@pytest.mark.parametrize("n", SECTION_CLOSED_IDS)
def test_w1_section_closed_with_open_index_row_is_reported_not_dropped(n):
    overdue, missing, _, section_closed = _w1()
    assert _bl(n) in section_closed
    assert _bl(n) not in overdue and _bl(n) not in missing


@pytest.mark.parametrize("n", sorted(DEADLINES))
def test_w1_deadline_reading(n):
    overdue, _, _, _ = _w1()
    assert overdue.get(_bl(n)) == DEADLINES[n]


def test_w1_future_deadline_after_or_is_neither_overdue_nor_missing():
    assert not _everywhere(45)


def test_w1_context_date_is_not_a_deadline():
    overdue, missing, _, _ = _w1()
    assert _bl(46) in missing and _bl(46) not in overdue


def test_w1_lapsed_date_in_re_date_prose_is_not_a_deadline():
    assert not _everywhere(47)


def test_w1_future_target_not_reported_and_target_day_is_not_overdue():
    assert not _everywhere(48)
    on_day, _, _, _ = _w1(datetime.date(2027, 1, 31))
    assert _bl(48) not in on_day


def test_w1_event_style_target_reported_as_missing():
    _, missing, _, _ = _w1()
    assert _bl(49) in missing


def test_w1_tier4_without_a_date_is_listed_separately_not_dropped():
    _, missing, deferred, _ = _w1()
    for n in (50, 51):  # by the index's tier, and by the heading tag alone
        assert _bl(n) in deferred and _bl(n) not in missing


def test_w1_tier4_with_a_passed_deadline_is_overdue_not_deferred():
    _, _, deferred, _ = _w1()
    assert _bl(44) not in deferred


def test_w1_most_overdue_first():
    overdue = cbi.target_report(_w1_backlog(), TODAY).overdue
    assert overdue[0][0] == _bl(52)


def test_w1_field_values_reads_the_whole_paragraph():
    body = ("## x\n\n**Status:** DONE (a) —\n  `code` (b) still open.\n\n"
            "**Filed:** 2026-01-01. **Target:** 2027-01-31 for (b);\npart (a) by 2026-11-15."
            " **Owner:** someone.\n\n**Target:** 2026-11-10.\n")
    assert cbi.field_values(body, "Status") == ["DONE (a) — (b) still open."]
    assert cbi.field_values(body, "Target") == [
        "2027-01-31 for (b); part (a) by 2026-11-15.", "2026-11-10."]


def _counts() -> tuple[int, int, int, int]:
    overdue, missing, deferred, section_closed = _w1()
    return len(overdue), len(missing), len(deferred), len(section_closed)


def _cli(root: Path, *extra: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(VALIDATE / "check_backlog_integrity.py"),
         "--root", str(root), "--today", "2026-12-04", *extra],
        capture_output=True, text=True, env=env,
    )


def _w1_repo(tmp_path: Path) -> Path:
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", _w1_backlog())
    _commit_all(tmp_path)
    return tmp_path


def _env(**overrides: str) -> dict:
    import os
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    env.update(overrides)
    return env


def test_w1_fixture_counts_are_what_the_fixture_says():
    """Guards the CLI tests below: their counts come from the fixture's own lists."""
    overdue = len(QUALIFIED_OVERDUE_IDS) + len(DEADLINES)
    missing = 3 + 2  # 20, 27, 69 (half-done check marks) + 46, 49
    assert _counts() == (overdue, missing, 2, len(SECTION_CLOSED_IDS))


def test_w1_cli_warns_after_the_rules_and_exits_0(tmp_path):
    result = _cli(_w1_repo(tmp_path), env=_env())

    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert out.index("Backlog integrity clean") < out.index("NOTE  backlog targets:")
    o, m, d, s = _counts()
    # The one line pre-commit shows on a pass.
    note = [line for line in out.splitlines() if line.startswith("NOTE ")]
    assert note == [f"NOTE  backlog targets: {o} OPEN backlog item(s) past their target, "
                    f"{m} with no ISO-date target, {d} Tier 4 trigger-only, "
                    f"{s} closed in the section but open in the index "
                    "(as of 2026-12-04; advisory, BL-471)"]
    assert f"{_bl(40)}  target 2026-11-30  (4 days overdue)" in out
    assert "section says closed, index row open" in out
    assert "::warning" not in out
    out.encode("ascii")  # ASCII only, so no stdout encoding can make it raise


def test_w1_cli_annotates_under_github_actions(tmp_path):
    result = _cli(_w1_repo(tmp_path), env=_env(GITHUB_ACTIONS="true"))

    assert result.returncode == 0
    warnings = [l for l in result.stdout.splitlines() if l.startswith("::warning")]
    assert len(warnings) == 1
    assert f"{_counts()[0]} OPEN backlog item(s) past their target" in warnings[0]


def test_w1_cli_survives_an_ascii_stdout(tmp_path):
    result = _cli(_w1_repo(tmp_path), env=_env(PYTHONIOENCODING="ascii"))
    assert result.returncode == 0, result.stderr


def test_w1_never_changes_the_exit_code_when_it_crashes(tmp_path, monkeypatch, capsys):
    root = _w1_repo(tmp_path)

    def _boom(text, today):
        raise RuntimeError("simulated W1 bug")

    monkeypatch.setattr(cbi, "target_report", _boom)
    monkeypatch.setattr(sys, "argv", ["check_backlog_integrity.py", "--root", str(root)])

    assert cbi.main() == 0
    assert "NOTE  backlog target warning could not run: RuntimeError" in capsys.readouterr().out


def test_w1_still_prints_when_a_rule_fails(tmp_path):
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md",
           (FIXTURES / "backlog_dup_bl171.md").read_text() + "\n" + _w1_backlog())
    _commit_all(tmp_path)

    result = _cli(tmp_path, env=_env())

    assert result.returncode == 1
    assert "NOTE  backlog targets:" in result.stdout


@pytest.mark.parametrize("bad", ["04/12/2026", "20261204", "2026-W49-5"])
def test_w1_cli_rejects_a_malformed_today(tmp_path, bad):
    """YYYY-MM-DD only, on every Python: 3.11+'s fromisoformat would accept the
    compact and week-date forms that 3.10 rejects."""
    _init_repo(tmp_path)
    _write(tmp_path, "docs/backlog.md", CLEAN_BACKLOG)
    _commit_all(tmp_path)

    result = subprocess.run(
        [sys.executable, str(VALIDATE / "check_backlog_integrity.py"),
         "--root", str(tmp_path), "--today", bad],
        capture_output=True, text=True,
    )

    assert result.returncode == 2
    assert f"--today must be YYYY-MM-DD, got '{bad}'" in result.stderr
