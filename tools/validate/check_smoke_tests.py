#!/usr/bin/env python3
"""
check_smoke_tests.py — verify every Claude skill has a smoke test, and vice versa.

Forward direction: every directory under agents/cli/ or agents/claude/ that contains a
tracked SKILL.md must have a corresponding tools/smoke-tests/smoke_<skill_name>.py file
(also tracked), unless the skill is on the allowlist.

The skill name is normalised: hyphens → underscores. A few skills use an abbreviated
smoke filename — those are listed explicitly in NAME_ALIASES below.

Skills on the allowlist (interactive / setup / out-of-scope for live testing)
are skipped. Two kinds of entry:
  - every `ts-profile-*` entry — credential setup; no API mutations to verify
    automatically without test credentials. A permanent exemption.
  - every other entry — a deferral, which cites the OPEN backlog item that will end it
    (see "ALLOWLIST citations" below). Remove the entry when the smoke test lands.

ALLOWLIST citations (audit 6.3, BL-451): each BL-NNN a deferral cites is resolved
against docs/backlog.md, read with check_backlog_integrity.item_status (W1's reading,
so the two validators agree on OPEN/closed, the deadlines and overdue). FAIL when the
item has no `## BL-NNN` section; is closed (struck index row, a closure phrase in its
index Target cell, or, with no index row, its section); says closed in its section
while its index row is open; is not a smoke-test item for the skill, i.e. neither its
`## BL-NNN` heading nor its index row's Summary cell both names the skill's exact
directory name and says "smoke test", "smoke-test" or "smoke tests" as words (the
section body, the rest of the row and a substring such as `smoke_x.py` do not count:
an OPEN item about something else mentions the skill often enough); or has no
ISO-date target. WARN, advisory and never a failure, when the item is overdue by W1's
rule (its earliest deadline has passed): a date lapsing must not turn CI red by itself.
The warning prints a `NOTE  ` line, which pre-commit shows on a pass and pr-ready shows
on its console and in its evidence block, and, under GitHub Actions, a `::warning`
annotation; CI also prints the check's whole output in its folded group. The target
date lives only in the backlog; the ALLOWLIST comment carries the citation and the
reason.

KNOWN LIMITATION (tested; do not assume otherwise). Another skill's smoke-test item
that names this skill in passing still carries this skill's exemption: a heading such
as "Write a smoke test for ts-convert-from-qlik, reusing ts-convert-from-tableau's
parse fixture loader" both names `ts-convert-from-tableau` and says "smoke test". No
free-text rule over a heading tells "the smoke test for X" from "a smoke test that
mentions X"; closing it needs an anchored Summary form (`Smoke test(s) for <skill>[ +
<skill>...]`) or an explicit field on the item. Accepted for now: none of the shapes
is on the backlog, and the citation is reviewed when it is written. Pinned by
`test_known_limitation_another_skills_smoke_item_naming_this_skill_passes`.

Reverse direction: every tools/smoke-tests/smoke_*.py file must resolve back to either
an existing skill directory (by the naming convention above) or a NAME_ALIASES target.
A smoke file that resolves to neither is orphaned — it provides no real coverage and
tends to accumulate hardcoded instance/GUID assumptions that silently rot (audit 6.2:
smoke_ts-metadata-report.py mapped to no skill, hardcoded one dev instance + GUID, and
was never run by any harness).

Usage:
    python tools/validate/check_smoke_tests.py
    python tools/validate/check_smoke_tests.py --root /path/to/repo
    python tools/validate/check_smoke_tests.py --root . --staged
"""
from __future__ import annotations

import argparse
import ast
import datetime
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

from _git import _GitOut, git_paths, tracked_relpaths

from _dirs import ALL_RUNTIMES, ALL_RUNTIME_PATHS

import check_backlog_integrity as cbi

# Trailing-slash prefixes for str.startswith on repo-relative paths.
_CLI_SKILL_PREFIXES = tuple(f"{p}/" for p in ALL_RUNTIME_PATHS)


# Skills exempt from the smoke-test requirement.
# Add a comment for each entry explaining why; remove when the exemption no longer applies.
#
# Two-bucket rule (audit 6.3): a non-credential-setup exemption is a deferral, not a
# permanent pass — it MUST cite an OPEN, dated smoke-test backlog item (`BL-NNN`) whose
# heading or index Summary cell names the skill's exact directory name and says "smoke
# test" (or "smoke-test", "smoke tests"), in its trailing comment. Do not
# copy the item's target date into the comment: the backlog is the only copy, and inline
# dates went stale (BL-451). To close a cited item, strike its index row (`~~BL-NNN~~`):
# that is the closure this check reads reliably. A closure worded outside W1's
# vocabulary ("Done", "WONTFIX", "SUPERSEDED by BL-N" in an unstruck row) reads OPEN.
# Credential-setup skills (`ts-profile-*`) are exempt from that citation requirement — they
# have no API mutation flow to test, so there is nothing to defer to a backlog item.
# `check_allowlist_bl_references()` below enforces this by parsing this file's own source
# and resolving each citation against docs/backlog.md.
ALLOWLIST = {
    "ts-profile-thoughtspot",   # interactive credential setup — no API mutation flow to test
    "ts-profile-snowflake",     # interactive credential setup
    "ts-profile-databricks",    # interactive credential setup
    "ts-profile-tableau",       # interactive credential setup — no API mutation flow to test
    "ts-object-answer-promote", # legacy gap; smoke test deferred — BL-076
    "ts-convert-from-tableau",  # requires .twb fixture file; smoke test deferred — BL-076
    "ts-convert-from-looker",   # community contribution PR #201; smoke test deferred — BL-115
    "ts-convert-from-powerbi",  # requires a .pbip project fixture (TMDL + PBIR); smoke test deferred — BL-076
}

# Skills whose smoke test uses an abbreviated filename rather than the default convention.
# Add an entry here when the smoke test name is shortened from the skill name.
NAME_ALIASES = {
    "ts-convert-to-snowflake-sv":    "tools/smoke-tests/smoke_ts_to_snowflake.py",
    "ts-convert-from-snowflake-sv":  "tools/smoke-tests/smoke_ts_from_snowflake.py",
    # Points at the hyphenated file deliberately: it invokes the shipped
    # `ts databricks build-mv`, whereas smoke_ts_to_databricks.py re-implements
    # its own MV YAML builder and asserted against a string it had just built
    # (audit 6.1/6.2 — the emitter had zero smoke coverage while the harness
    # reported PASS).
    "ts-convert-to-databricks-mv":   "tools/smoke-tests/smoke_ts-convert-to-databricks-mv.py",
    "ts-convert-from-databricks-mv": "tools/smoke-tests/smoke_ts_from_databricks.py",
}


# Smoke files that legitimately accompany a skill's PRIMARY (aliased) smoke test
# rather than replacing it, mapped to the skill they support plus a justification.
# Excluded from the orphan and double-claim checks.
#
# Why this exists: `ts-convert-to-databricks-mv` genuinely needs two, because they
# cover disjoint paths. The aliased file is offline (local fixture -> build-mv ->
# assert shape) so pre-push can run it with no credentials; the companion is a live
# end-to-end (ThoughtSpot auth -> export real model TML -> build-mv -> execute in
# Databricks -> verify -> cleanup) and needs both platforms. Collapsing them would
# lose one path or make the credential-free gate uncredentialable.
#
# Keep this list SHORT. A companion must cover a path the aliased file cannot, not
# merely add assertions — two files covering the same path is the audit-6.1 bug.
COMPANION_SMOKE_TESTS = {
    "tools/smoke-tests/smoke_ts_to_databricks.py": (
        "ts-convert-to-databricks-mv",
        "live end-to-end (TS export -> build-mv -> execute in Databricks); the "
        "aliased file covers the same emitter offline against a fixture",
    ),
}


_BL_REF_RE = re.compile(r"BL-\d+")


def _find_allowlist_entries(source_text: str) -> list[tuple[str, int, str]]:
    """Parse ALLOWLIST out of this validator's own source and return, in source order,
    (skill_name, line_no, trailing_comment) for every entry.

    ALLOWLIST is a runtime `set` literal — by the time this module is imported, the
    trailing `# ...` justification comments are gone. Enforcing the BL-reference rule
    (audit 6.3) means re-reading the source text and pairing each element with the
    comment on its own line. Uses `ast` to find the `ALLOWLIST = {...}` assignment and
    the exact source line each string literal lives on (robust to reordering or
    reformatting of the block), then a line-scoped regex to pull the trailing comment
    off that specific line.
    """
    tree = ast.parse(source_text)
    lines = source_text.splitlines()
    entries: list[tuple[str, int, str]] = []

    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "ALLOWLIST"):
            continue
        if not isinstance(node.value, ast.Set):
            continue  # ALLOWLIST is expected to be a set literal of skill-name strings

        for elt in node.value.elts:
            if not (isinstance(elt, ast.Constant) and isinstance(elt.value, str)):
                continue
            line_no = elt.lineno
            line_text = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
            comment = line_text.split("#", 1)[1].strip() if "#" in line_text else ""
            entries.append((elt.value, line_no, comment))

    return entries


def _today() -> datetime.date:
    """The reference date for the lapsed-target warning (a seam for tests)."""
    return datetime.date.today()


# "smoke test", "smoke-test" or "smoke tests" as words: not "smoke" inside a file name
# (`smoke_ts_audit.py`) or a longer word ("smoke-tested").
_SMOKE_RE = re.compile(r"(?<![\w-])smoke[- ]tests?(?![\w-])", re.I)


def _names_skill(text: str, skill_name: str) -> bool:
    """True when `text` mentions the exact skill directory name, not as part of a longer
    hyphenated name (`ts-convert-from-tableau` is not named by
    `ts-convert-from-tableau-live`)."""
    return re.search(r"(?<![\w-])" + re.escape(skill_name) + r"(?![\w-])", text) is not None


def _is_smoke_item_for(text: str, skill_name: str) -> bool:
    """One piece of text (a `## BL-NNN` heading or an index row's Summary cell) that
    names the skill AND says "smoke test": the item is about this skill's smoke test,
    not merely about the skill. See the module docstring's KNOWN LIMITATION."""
    return _names_skill(text, skill_name) and _SMOKE_RE.search(text) is not None


def _summary_cell(row_line: str) -> str:
    """An index row's Summary cell, the second column (`| Item | Summary | Target |`;
    Tier 4's last column is a Trigger). The Target cell is not read: a date note such as
    "(land with the smoke fixture)" says nothing about what the item is."""
    cells = [c.strip() for c in row_line.strip().strip("|").split("|")]
    return cells[1] if len(cells) >= 3 else ""


def _citation_problems(bl_id: str, skill_name: str, sections: dict[str, str],
                       index: dict[str, dict]) -> tuple[list[str], list[datetime.date]]:
    """Why a cited BL item cannot carry this exemption (empty when it can), and its
    deadlines. OPEN/closed and the deadlines come from check_backlog_integrity's W1
    reading (item_status), so the two validators cannot disagree about either."""
    if bl_id not in sections:
        return [f"{bl_id} has no `## {bl_id}` section in {cbi.BACKLOG_REL} "
                f"(archived, renumbered or never filed)"], []
    status = cbi.item_status(bl_id, sections, index)
    problems: list[str] = []
    if status.state == "closed":
        problems.append(f"{bl_id} is closed (struck index row, or a closure phrase in its "
                        f"index Target cell or section)")
    elif status.state == "disagree":
        problems.append(f"{bl_id}'s section says closed while its index row is open; "
                        f"settle that in {cbi.BACKLOG_REL} first")
    heading = sections[bl_id].split("\n", 1)[0]
    summary = _summary_cell(index.get(bl_id, {}).get("line", ""))
    if not (_is_smoke_item_for(heading, skill_name) or _is_smoke_item_for(summary, skill_name)):
        problems.append(f"{bl_id} is not a smoke-test item for {skill_name!r}: neither its "
                        f"heading nor its index Summary cell names the skill's exact "
                        f"directory name and says 'smoke test', so it is not the item "
                        f"that ends this exemption")
    if not status.deadlines:
        problems.append(f"{bl_id} has no ISO-date target (an event-style target is never "
                        f"checked)")
    return problems, status.deadlines


class Lapse(NamedTuple):
    skill: str
    line_no: int
    bl_id: str
    due: datetime.date      # W1's overdue deadline: the earliest one that has passed


def check_allowlist_bl_references(
    source_text: str, backlog_text: str, today: datetime.date | None = None,
) -> tuple[list[str], list[str], list[Lapse]]:
    """Return (failures, info, lapses) for the ALLOWLIST citation rule (audit 6.3,
    BL-451).

    Two-bucket rule: every non-credential-setup ALLOWLIST entry is a deferral, not a
    permanent pass, so it must cite a backlog item (`BL-\\d+`) in its trailing comment,
    and every item it cites must, in `backlog_text` (docs/backlog.md): have a
    `## BL-NNN` section, be OPEN, be a smoke-test item for the skill (heading or index
    row names it and says "smoke"), and carry an ISO-date target. Any miss is a
    failure. An item that is overdue by W1's rule is returned in `lapses`, a warning
    only (advisory, never a failure: a date lapsing must not turn CI red by itself);
    lapse_warning_lines() formats them.
    Credential-setup entries are exempt — classified by the `ts-profile-` prefix (not a
    hardcoded name list), so a future `ts-profile-bigquery` is covered without editing
    this check.
    """
    today = today or _today()
    sections = cbi.backlog_sections(backlog_text)
    index = cbi.index_rows(backlog_text)
    failures: list[str] = []
    info: list[str] = []
    lapses: list[Lapse] = []

    for skill_name, line_no, comment in _find_allowlist_entries(source_text):
        if skill_name.startswith("ts-profile-"):
            # Credential-setup skills have no API mutation flow to test — nothing to
            # defer to a backlog item, so no BL-NNN citation is required.
            info.append(f"  PASS  {skill_name}  (line {line_no})  →  credential-setup exemption")
            continue

        cited = list(dict.fromkeys(_BL_REF_RE.findall(comment)))
        if not cited:
            failures.append(
                f"FAIL  ALLOWLIST entry {skill_name!r} (line {line_no}) has no dated "
                f"backlog reference in its trailing comment. Non-credential-setup "
                f"exemptions must cite an OPEN, dated smoke-test backlog item whose "
                f"heading or index Summary names the skill's exact directory name and "
                f"says 'smoke test' (audit 6.3 two-bucket rule) — e.g. "
                f"'# deferred — BL-123'."
            )
            continue

        passed: list[str] = []
        for bl_id in cited:
            problems, deadlines = _citation_problems(bl_id, skill_name, sections, index)
            if problems:
                failures.append(
                    f"FAIL  ALLOWLIST entry {skill_name!r} (line {line_no}) cites {bl_id}, "
                    f"which cannot carry the exemption: " + "; ".join(problems) + ". "
                    f"Cite the OPEN, dated smoke-test item for this skill that will end "
                    f"the exemption, or file one (BL-451)."
                )
                continue
            targets = ", ".join(sorted({d.isoformat() for d in deadlines}))
            passed.append(f"{bl_id} OPEN, target {targets}")
            due = cbi.overdue_deadline(deadlines, today)
            if due is not None:
                lapses.append(Lapse(skill_name, line_no, bl_id, due))
        if len(passed) == len(cited):
            info.append(f"  PASS  {skill_name}  (line {line_no})  →  cites {', '.join(passed)}")

    return failures, info, lapses


def lapse_warning_lines(lapses: list[Lapse], today: datetime.date,
                        github_actions: bool = False) -> list[str]:
    """The lapsed-target warning, ASCII only, shown the way W1's is.
    check_backlog_integrity.advisory_summary_lines gives the `NOTE  ` line, which
    pre-commit shows on a pass and pr-ready shows on its console and in its evidence
    block (run_checks.pass_notes), and, under GitHub Actions, the `::warning`
    annotation; CI also prints the check's whole output in its folded group. Whether
    GitHub registers an annotation printed inside a group is BL-693's open question.
    One `WARN` line per lapse follows, for a direct run."""
    if not lapses:
        return []
    entries = ", ".join(f"{lp.skill} -> {lp.bl_id} (target {lp.due.isoformat()})"
                        for lp in lapses)
    summary = (f"{len(lapses)} ALLOWLIST exemption(s) cite a backlog item past its "
               f"target: {entries} (as of {today.isoformat()}; advisory, BL-451)")
    out = cbi.advisory_summary_lines(
        "smoke-test exemptions", summary, "Smoke-test exemptions (advisory)",
        "Land the smoke test or re-date the item in docs/backlog.md.", github_actions)
    out.extend(
        f"WARN  ALLOWLIST entry {lp.skill!r} (line {lp.line_no}) cites {lp.bl_id}, whose "
        f"target {lp.due.isoformat()} has passed (as of {today.isoformat()}; advisory, "
        f"not a failure). Land the smoke test or re-date {lp.bl_id} in {cbi.BACKLOG_REL}."
        for lp in lapses)
    return out


def _emit_lapse_warnings(lapses: list[Lapse], today: datetime.date) -> None:
    """Print the lapsed-target warning. Never raises: a date-triggered path must not be
    able to change the exit code (as check_backlog_integrity.emit_target_warnings)."""
    try:
        lines = lapse_warning_lines(
            lapses, today, github_actions=bool(os.environ.get("GITHUB_ACTIONS")))
        if lines:
            print()
            print("\n".join(lines))
    except Exception as exc:  # noqa: BLE001 - advisory output must never fail the gate
        try:
            print(f"NOTE  smoke-test exemption warning could not run: {type(exc).__name__}")
        except Exception:  # noqa: BLE001
            pass


def _get_tracked_paths(repo_root: Path) -> set[str]:
    """Return set of repo-relative paths currently tracked by git."""
    return set(tracked_relpaths(repo_root))


def _get_staged_names(repo_root: Path) -> list[str]:
    result = _GitOut("\n".join(git_paths(["diff", "--cached", "--name-only", "--diff-filter=ACM"], repo_root)))
    return result.stdout.splitlines()


def _staged_touches_skills_or_smoke(staged: list[str]) -> bool:
    """Return True if staged files include anything that would change a skill or smoke test."""
    for f in staged:
        if f.startswith(_CLI_SKILL_PREFIXES) or f.startswith("tools/smoke-tests/"):
            return True
    return False


def _candidate_smoke_paths(skill_name: str) -> list[str]:
    """
    Return the candidate smoke-test filenames for a skill.

    1. If the skill is in NAME_ALIASES, that exact path is the only candidate
    2. Otherwise the default convention: `tools/smoke-tests/smoke_<skill>.py`
       (with hyphens converted to underscores)
    """
    if skill_name in NAME_ALIASES:
        return [NAME_ALIASES[skill_name]]
    base = skill_name.replace("-", "_")
    return [f"tools/smoke-tests/smoke_{base}.py"]


def _find_double_claimed_skills(repo_root: Path, tracked: set[str]) -> list[str]:
    """Fail when TWO tracked smoke files resolve to one skill.

    The failure this exists for (audit 6.1/6.2): `ts-convert-to-databricks-mv` had
    both `smoke_ts-convert-to-databricks-mv.py` (calls the shipped
    `ts databricks build-mv`) and `smoke_ts_to_databricks.py` (re-implements its own
    MV YAML builder, then asserted `"WITH METRICS LANGUAGE YAML" in ddl` against the
    string it had just built — an assertion that cannot fail). NAME_ALIASES routed the
    harness to the weaker one, so the real emitter had ZERO coverage while the gate
    reported PASS, and the stronger file was unreachable.

    Neither existing rule caught it. The per-skill loop is satisfied by any one file,
    and `_find_orphan_smoke_tests` only flags a file resolving to NO tracked skill —
    both of these resolve to a real skill, so both passed.

    Resolution is the author's call, not this validator's: delete the weaker file, or
    fold its coverage into the aliased one. Two files is always a bug, because only one
    can ever run.
    """
    smoke_dir = repo_root / "tools" / "smoke-tests"
    if not smoke_dir.is_dir():
        return []

    known_skills: set[str] = set()
    for runtime in ALL_RUNTIMES:
        runtime_dir = repo_root / "agents" / runtime
        if runtime_dir.is_dir():
            known_skills |= {d.name for d in runtime_dir.iterdir() if d.is_dir()}

    # skill -> [smoke files claiming it]
    claims: dict[str, list[str]] = {}
    for f in sorted(smoke_dir.glob("smoke_*.py")):
        rel = str(f.relative_to(repo_root))
        if rel not in tracked or rel in COMPANION_SMOKE_TESTS:
            continue
        stem = f.stem[len("smoke_"):]
        # A file claims a skill either by being its NAME_ALIASES target, or by the
        # smoke_<skill>.py convention (underscores standing in for hyphens).
        for skill in known_skills:
            if NAME_ALIASES.get(skill) == rel or stem in (skill, skill.replace("-", "_")):
                claims.setdefault(skill, []).append(rel)

    out = []
    for skill, files in sorted(claims.items()):
        if len(files) > 1:
            aliased = NAME_ALIASES.get(skill)
            detail = f" (NAME_ALIASES runs {aliased}; the other never executes)" if aliased else ""
            out.append(
                f"{skill}: {len(files)} smoke files claim this skill{detail}\n"
                + "".join(f"      - {f}\n" for f in files)
                + "      Only one can run. Delete the redundant file or merge its\n"
                  "      coverage into the aliased one (audit 6.1/6.2)."
            )
    return out


def _find_orphan_smoke_tests(repo_root: Path, tracked: set[str]) -> list[str]:
    """Return failure messages for tracked smoke_*.py files that resolve to no skill.

    The reverse of the main per-skill loop below: instead of asking "does this skill
    have a smoke test", ask "does this smoke test belong to a skill". A file that is
    neither a NAME_ALIASES target nor named after a tracked skill directory (by the
    smoke_<skill_with_underscores>.py convention) is orphaned.
    """
    smoke_dir = repo_root / "tools" / "smoke-tests"
    if not smoke_dir.is_dir():
        return []

    alias_targets = set(NAME_ALIASES.values()) | set(COMPANION_SMOKE_TESTS)

    known_skills: set[str] = set()
    for runtime in ALL_RUNTIMES:
        runtime_dir = repo_root / "agents" / runtime
        if not runtime_dir.is_dir():
            continue
        for skill_dir in runtime_dir.iterdir():
            if skill_dir.is_dir() and f"agents/{runtime}/{skill_dir.name}/SKILL.md" in tracked:
                known_skills.add(skill_dir.name)

    orphans: list[str] = []
    for py_file in sorted(smoke_dir.glob("smoke_*.py")):
        rel = f"tools/smoke-tests/{py_file.name}"
        if rel not in tracked:
            continue  # untracked local scratch file — not our concern
        if rel in alias_targets:
            continue

        candidate_skill = py_file.stem[len("smoke_"):].replace("_", "-")
        if candidate_skill in known_skills:
            continue

        orphans.append(
            f"FAIL  {rel}  →  resolves to no tracked skill "
            f"(expected a skill named {candidate_skill!r}) and is not a "
            f"NAME_ALIASES target. Delete it, fold its assertions into an "
            f"existing skill's smoke test, or add a NAME_ALIASES entry."
        )

    return orphans


def _find_undocumented_smoke_tests(repo_root: Path, tracked: set[str]) -> list[str]:
    """Every tracked smoke suite must appear in tools/smoke-tests/README.md.

    Five tracked files were missing from that table (2026-08-26 audit, finding 6.7),
    which made them invisible to anyone auditing coverage from the docs — and nothing
    checked it: `check_consistency` covers the README/SETUP *skill* tables, not this
    one. A file-not-in-table check is cheap and closes the drift for good.
    """
    readme = repo_root / "tools" / "smoke-tests" / "README.md"
    if not readme.is_file():
        return []
    text = readme.read_text(encoding="utf-8")
    missing = []
    for rel in sorted(tracked):
        if not rel.startswith("tools/smoke-tests/smoke_") or not rel.endswith(".py"):
            continue
        name = Path(rel).name
        if name not in text:
            missing.append(
                f"FAIL  {name}  →  tracked but absent from tools/smoke-tests/README.md.  "
                f"Add a row (with its tier: Pure / CLI-only / Live) so coverage is "
                f"visible from the docs."
            )
    return missing


def check(repo_root: Path, staged_only: bool = False) -> tuple[list[str], list[str]]:
    """Return (failures, info_messages)."""
    failures: list[str] = []
    info: list[str] = []

    if staged_only:
        staged = _get_staged_names(repo_root)
        if not _staged_touches_skills_or_smoke(staged):
            return failures, info  # no relevant changes; skip

    tracked = _get_tracked_paths(repo_root)

    # Canonical CLI skills live in agents/cli/; agents/claude/ holds Claude-only skills.
    for runtime in ALL_RUNTIMES:
        runtime_dir = repo_root / "agents" / runtime
        if not runtime_dir.is_dir():
            continue

        for skill_dir in sorted(runtime_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_name = skill_dir.name
            skill_md_rel = f"agents/{runtime}/{skill_name}/SKILL.md"
            if skill_md_rel not in tracked:
                continue  # untracked / wip skill; not yet enforced

            if skill_name in ALLOWLIST:
                info.append(f"  SKIP  {skill_name}  (on allowlist)")
                continue

            candidates = _candidate_smoke_paths(skill_name)
            if any(c in tracked for c in candidates):
                matched = next(c for c in candidates if c in tracked)
                info.append(f"  PASS  {skill_name}  →  {matched}")
            else:
                failures.append(
                    f"FAIL  {skill_name}  →  no smoke test found.  "
                    f"Expected one of: {', '.join(candidates)}"
                )

    failures.extend(_find_orphan_smoke_tests(repo_root, tracked))
    failures.extend(_find_double_claimed_skills(repo_root, tracked))
    failures.extend(_find_undocumented_smoke_tests(repo_root, tracked))

    return failures, info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Repo root (default: cwd)")
    parser.add_argument("--staged", action="store_true",
                        help="Only run if staged changes touch skills or smoke tests")
    args = parser.parse_args()

    repo_root = Path(args.root).resolve()
    failures, info = check(repo_root, staged_only=args.staged)

    # ALLOWLIST BL-reference gate (audit 6.3). This parses the validator's OWN source
    # (comments are stripped from the ALLOWLIST set at import time), so it runs
    # unconditionally — it is a self-contained integrity check on this file, not tied
    # to whichever other files happen to be staged in this commit.
    # The citations are resolved against docs/backlog.md (BL-451); with no backlog file
    # every citation is unresolved, so each non-credential entry fails.
    self_source = Path(__file__).resolve().read_text(encoding="utf-8")
    backlog_path = repo_root / cbi.BACKLOG_REL
    backlog_text = backlog_path.read_text(encoding="utf-8") if backlog_path.is_file() else ""
    today = _today()
    bl_failures, bl_info, lapses = check_allowlist_bl_references(
        self_source, backlog_text, today)
    failures = failures + bl_failures
    info = info + bl_info

    for msg in info:
        print(msg)
    _emit_lapse_warnings(lapses, today)

    if failures:
        print()
        for f in failures:
            print(f)
        print()
        print(f"{len(failures)} problem(s): skills missing a smoke test, smoke tests "
              f"resolving to no skill (orphaned), and/or ALLOWLIST entries whose BL-NNN "
              f"citation is missing or does not resolve to an OPEN, dated smoke-test "
              f"item for the skill.")
        print()
        print("To fix:")
        print("  1. Create tools/smoke-tests/smoke_<skill_name>.py")
        print("  2. Use tools/smoke-tests/_common.py for shared auth + cleanup helpers")
        print("  3. Mirror an existing smoke test (e.g. smoke_ts_dependency_manager.py)")
        print()
        print("If the skill genuinely cannot be smoke-tested (interactive setup, etc.),")
        print("add it to ALLOWLIST in this file with a justification comment. Non-")
        print("credential-setup exemptions must also cite an OPEN, dated BL-NNN backlog")
        print("item whose heading or index Summary names the skill's exact directory")
        print("name and says \"smoke test\".")
        return 1

    print()
    print("All skills have smoke tests (or are on the allowlist), and all "
          "non-credential-setup ALLOWLIST entries cite an OPEN, dated BL-NNN reference "
          "to a smoke-test item for the skill.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
