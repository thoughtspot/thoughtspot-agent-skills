#!/usr/bin/env python3
"""
check_backlog_integrity.py — three merge-integrity invariants on docs/backlog.md
that PR #356 proved were ungated.

Background. docs/backlog.md and CHANGELOG.md are append-only lists with a single
fixed insertion point, so two branches always write to the same lines. In PR #356
two branches each independently claimed BL-171 (second occurrence; BL-150 was the
first, 2026-07-28). Stripping the conflict markers — the natural "accept both"
resolution — produced a file with two `## BL-171` sections that passed all 23
pre-commit checks and every CI job. Nothing validated BL-number uniqueness.

Rule 1 — no duplicate `## BL-NNN` heading, and no id carrying a section in both
backlog.md and backlog-archive.md. This matters more than a normal docs nit
because BL-NNN is cited ~1,000 times across ~230 files, so a duplicate silently
changes what those citations mean.

Rule 2 — every BL id cited under agents/, tools/ and .github/ resolves to a
defined id. Protects those citations when a collision IS resolved by renumbering.
docs/ is deliberately out of scope: specs and audit reports are point-in-time
records, so a 2026-07-25 spec citing the numbers as they stood then is correct as
history.

Rule 3 — no git conflict markers in tracked text files. Previously ungated.

Rule 4 (BL-279, opt-in via --base) — no BL id INTRODUCED by this branch may
already own a section on the base. Rule 1 enforces uniqueness within one tree,
which is what BL-171 asked for; it cannot see an id that is unique here and
already taken there, because each branch passes in isolation and the two
additions land in different places in the file, so a three-way merge has no
reason to object. Demonstrated on #484 vs #516: `main`'s highest id was BL-274,
both branches allocated BL-275 for unrelated defects, and the simulated merge
carried two index rows and two full entries under one id. Three points are
compared, not two — an id on both branch and base is normally just inherited,
and only counts when absent at the merge base. `--base` is opt-in because it
needs the base ref, which pre-commit and a `git archive` export do not have; CI
passes it. Two branches open at once still both pass, since neither has collided
yet; the second is caught when it updates from main, which branch protection's
`strict: true` requires before merge.

KNOWN LIMITATION (tested; do not assume otherwise). This does NOT catch the other
half of the PR #356 near-miss: a stale `**Target:**` line git auto-merged onto the
wrong item. After a naive accept-both, EACH of the two BL-171 sections carries
exactly one Target line, so a per-section count rule never fires, and renumbering
to satisfy Rule 1 leaves the misattachment in place. The mitigation is procedural
— see CLAUDE.md: never resolve docs/backlog.md by accepting both sides.

Warning W1 (BL-471, first slice) — OPEN items whose target date has passed, and
OPEN items with no ISO-date target. ADVISORY: printed under its own WARNING
headings, never counted as a problem, never changes the exit code. Many items
carry event-style targets by design ("next Tableau pass"), so a failing gate would
block every PR; the point is that an overdue date is no longer silent (the
2026-12-03 audit found 10+ items past 2026-11-30, reported three sweeps running).
`--today YYYY-MM-DD` fixes the reference date (default: the real today).

How W1 decides OPEN and the target, given the two places backlog.md records them
— the "Priority index" tier tables (one row per item, last column Target; Tier 4's
column is a Trigger) and the `## BL-NNN` sections (a `**Status:**` line and a
`**Target:**` line, sometimes inline in the Filed paragraph):

  * CLOSED if ANY source says so — the index row is struck through (`~~BL-NNN~~`)
    or its Target cell leads with a closure word (DONE, RESOLVED, RETIRED, ...);
    the heading's last dash-separated segment leads with one ("— DONE `Tier 1`",
    "`Tier 2` -- **RESOLVED 2026-07-31**"); the `**Status:**` value leads with one;
    or the Target value leads with a check mark. Closure words count only in
    upper case and only in the LEAD position, so a title saying "fixed" or a
    Tableau keyword like FIXED is not a status, and "OPEN — items 1 and 2 are
    DONE" stays open. PARTIAL / PARTLY / PARTIALLY is always open.
    Any-source-closes is deliberate: when the index and the section disagree the
    section's closure is usually the newer edit, and a warning here must not
    nag about finished work. Reporting the disagreement itself is the next slice
    of BL-471, not this one.
  * TARGET is the section's `**Target:**` value when it STARTS with an ISO date,
    else the index row's Target cell when that starts with one. The section wins
    a disagreement: it is where the target is re-dated with its reason. A date
    later in the value ("after the 2026-10-29 audit fixes") is not a deadline, and
    a struck-through date (`~~2026-08-31~~`) is not a live one.
  * Overdue = today is after the target. No ISO target = reported as missing,
    except items the index (or the heading's `Tier N` tag) puts in Tier 4,
    Deferred, whose triggers are event-style by design.

Exit codes:
  0 — all rules pass (W1 warnings may still print)
  1 — at least one violation
  2 — the check could not run (git unavailable or refused); NOT a pass

Run manually:
    python3 tools/validate/check_backlog_integrity.py --root .
"""
from __future__ import annotations

import argparse
import datetime
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from _novelty import (
    BaseUnavailable,
    merge_base_with_head,
    read_head,
    novel_id_collisions,
    read_at,
    resolve_base,
)

BACKLOG_REL = "docs/backlog.md"
ARCHIVE_REL = "docs/backlog-archive.md"

# Rule 2 scope — the live, load-bearing surfaces where a stale id misdirects
# current work. docs/ is deliberately absent: specs and audit reports are
# point-in-time records, and forcing them to track later renumbering would be
# wrong. Widening this is a one-line change if it ever proves too narrow.
CITATION_SCOPE = ("agents", "tools", ".github")

# Built by repetition so the literal marker strings never appear in this file.
# A literal here would make this validator flag its own source, and its own tests.
MARK_OURS = "<" * 7
MARK_THEIRS = ">" * 7
MARK_SPLIT = "=" * 7

# Two deliberately different patterns, because the two rules need different
# precision. Do not unify them.
#
# HEADING_RE must capture the FULL id including any suffix, but stop before
# trailing punctuation so it doesn't fold "## BL-171:" into an id distinct from
# "BL-171" (which would let a genuine duplicate escape Rule 1 entirely). The
# archive really does hold BL-003, BL-003b, BL-003c and BL-003-UMBRELLA as four
# separate items — a bare `BL-\d+` capture prefix-matches all four to "BL-003"
# and manufactures a duplicate that isn't there — so the id chars must include
# letters and hyphens, not just digits. `[A-Za-z0-9-]+` gets both properties:
# it stays whole through a suffix, and it stops at the first space, colon,
# period, or em dash that follows the id in a real heading.
#
# ANY_BL_RE stays loose (numeric only) because it drives Rule 2 over PROSE, where
# `BL-[A-Za-z0-9-]+` over-captures: `tools/ts-cli/ts_cli/dependency/mutate.py`
# says "the pre-BL-083-PR2 behaviour", meaning BL-083's second PR, not an id. The
# loose pattern resolves that to BL-083, which is defined, and passes. Since
# defined_ids() applies this same loose pattern to the backlog text, both sides of
# the Rule 2 comparison agree.
HEADING_RE = re.compile(r"^## (BL-[A-Za-z0-9-]+)", re.M)
ANY_BL_RE = re.compile(r"BL-\d+")


def _read(root: Path, rel: str) -> str:
    """File contents, or "" when the file does not exist (the archive is optional)."""
    path = root / rel
    return path.read_text(encoding="utf-8") if path.exists() else ""


class GitUnavailable(RuntimeError):
    """git could not be run, or refused the request. Distinct from "found nothing"."""


def _git_lines(args: list[str], root: Path) -> list[str]:
    """Run git and return non-blank stdout lines.

    Exit-code handling is load-bearing. `git grep` exits **1** on "no matches",
    which is a clean empty result. Anything **above 1** is a real failure (128 =
    not a git repository or bad pathspec, 127 = git not on PATH). Treating those
    as "no matches" makes the gate pass VACUOUSLY — a validator that goes green
    because it could not run is exactly the silent-green failure this whole file
    exists to prevent, so it raises instead.
    """
    result = subprocess.run(
        ["git", *args], capture_output=True, text=True, cwd=root, check=False,
    )
    if result.returncode > 1:
        raise GitUnavailable(
            f"`git {' '.join(args)}` failed with exit {result.returncode}: "
            f"{result.stderr.strip() or '(no stderr)'}"
        )
    return [line for line in result.stdout.splitlines() if line.strip()]


def section_headings(text: str) -> list[str]:
    """Every BL id that owns a `## BL-NNN` section heading, in document order."""
    return HEADING_RE.findall(text)


def duplicate_headings(root: Path) -> list[tuple[str, int]]:
    """Rule 1a — an id with more than one section heading within a single file."""
    out: list[tuple[str, int]] = []
    for rel in (BACKLOG_REL, ARCHIVE_REL):
        counts = Counter(section_headings(_read(root, rel)))
        out.extend((f"{rel}:{bl_id}", n) for bl_id, n in sorted(counts.items()) if n > 1)
    return out


def cross_file_duplicates(root: Path) -> list[str]:
    """Rule 1b — an id with a section in BOTH the live backlog and the archive.
    Archiving moves an item; it must not leave a copy behind."""
    live = set(section_headings(_read(root, BACKLOG_REL)))
    archived = set(section_headings(_read(root, ARCHIVE_REL)))
    return sorted(live & archived)


def id_novelty_violations(root: Path, base: str) -> list[str]:
    """Rule 4 wiring. Raises GitUnavailable if the base cannot be resolved.

    The rule itself lives in `_novelty.novel_id_collisions` — two validators grew
    it independently within four days and the second copy shipped a bug the first
    had already fixed, so it is centralised (same reasoning as `_git.py`).
    """
    try:
        resolve_base(root, base)
        merge_base = merge_base_with_head(root, base)
    except BaseUnavailable as exc:
        raise GitUnavailable(str(exc)) from exc

    def ids_at(rev: str) -> set[str]:
        return set(section_headings(read_at(root, rev, BACKLOG_REL))) | set(
            section_headings(read_at(root, rev, ARCHIVE_REL))
        )

    # The branch's ids, read where its merge base was taken (`read_head`).
    head_ids = set(section_headings(read_head(root, base, BACKLOG_REL))) | set(
        section_headings(read_head(root, base, ARCHIVE_REL))
    )
    return novel_id_collisions(head_ids, ids_at(merge_base), ids_at(base))


def defined_ids(root: Path) -> set[str]:
    """Every BL id that resolves to something. Deliberately broader than
    section_headings(): the archive index and the priority-index tables list ids
    that no longer own a section, and a citation to one of those is still valid."""
    return set(ANY_BL_RE.findall(_read(root, BACKLOG_REL))) | set(
        ANY_BL_RE.findall(_read(root, ARCHIVE_REL))
    )


def dangling_citations(root: Path) -> dict[str, list[str]]:
    """Rule 2 — ids cited inside CITATION_SCOPE that resolve to nothing.

    Greps whole lines rather than using `git grep -o` so one line carrying two ids
    reports both, and so the path:lineno prefix is available for the message.
    """
    defined = defined_ids(root)
    found: dict[str, set[str]] = {}
    for line in _git_lines(
        ["grep", "-nI", "-e", r"BL-[0-9]\+", "--", *CITATION_SCOPE], root
    ):
        parts = line.split(":", 2)
        if len(parts) < 3:
            continue
        path, lineno, body = parts
        for bl_id in ANY_BL_RE.findall(body):
            if bl_id not in defined:
                found.setdefault(bl_id, set()).add(f"{path}:{lineno}")
    return {bl_id: sorted(places) for bl_id, places in sorted(found.items())}


def conflict_markers(root: Path) -> list[str]:
    """Rule 3 — tracked text files carrying git conflict markers.

    The split marker is only counted when the file also has an ours/theirs marker:
    a bare 7-equals line is a legal Markdown setext h1 underline and appears in
    real documents.
    """
    hits: list[str] = []
    for rel in _git_lines(["ls-files"], root):
        try:
            lines = (root / rel).read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue  # binary, symlink, or gone — not a conflict-marker surface
        sides = [
            i + 1
            for i, line in enumerate(lines)
            if line.startswith(MARK_OURS) or line.startswith(MARK_THEIRS)
        ]
        if not sides:
            continue
        splits = [i + 1 for i, line in enumerate(lines) if line.rstrip() == MARK_SPLIT]
        hits.extend(f"{rel}:{n}" for n in sorted(sides + splits))
    return hits


# ---------------------------------------------------------------------------
# Warning W1 (BL-471, first slice) — overdue and non-date targets on OPEN items.
# Advisory only: never changes the exit code. See the module docstring for the
# OPEN / target resolution rules.
# ---------------------------------------------------------------------------

ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
TARGET_RE = re.compile(r"\*\*Target:\*\*([^\n]*)")
STATUS_RE = re.compile(r"\*\*Status:\*\*([^\n]*)")
TIER_RE = re.compile(r"`Tier (\d)`")
INDEX_TIER_RE = re.compile(r"^### Tier (\d)", re.M)
INDEX_ROW_ID_RE = re.compile(r"BL-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")

# Upper-case closure words. Matched as whole words and upper-case only, so a title
# that merely says "fixed" or "complete" in prose is not read as a status.
CLOSED_WORDS = ("DONE", "RESOLVED", "CLOSED", "RETIRED", "FIXED", "COMPLETE",
                "COMPLETED", "SUPERSEDED", "SHIPPED", "DELIVERED")
CLOSED_WORD_RE = re.compile(r"\b(" + "|".join(CLOSED_WORDS) + r")\b")
# A partial closure is still open: "PARTIAL", "PARTLY DONE", "PARTIALLY RESOLVED".
PARTIAL_RE = re.compile(r"\bPART(IAL|LY|IALLY)\b", re.I)

# Tier 4 is "Deferred" and its index column is a Trigger, not a Target: event
# triggers are its design, so a missing ISO date there is not reported.
DEFERRED_TIER = "4"


def _strip_markup(text: str) -> str:
    """Leading emphasis, code ticks, check marks and whitespace off a field value."""
    return text.strip().lstrip("*`✅ \t").strip()


def _leading_date(text: str) -> datetime.date | None:
    """The ISO date a target value STARTS with, or None.

    Start-only on purpose: "after the 2026-10-29 audit fixes" carries a date that
    is not a deadline. A struck-through date (`~~2026-08-31~~ Completed …`) is not
    a live target either, and `_strip_markup` leaves the `~~` in place so it fails
    this match.
    """
    m = ISO_DATE_RE.match(_strip_markup(text))
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _says_closed(text: str) -> bool:
    """True when a status-bearing fragment declares the item closed."""
    return bool(CLOSED_WORD_RE.search(text)) and not PARTIAL_RE.search(text)


def _status_closed(value: str) -> bool:
    """A `**Status:**` value closes the item only when it LEADS with a closure word:
    "OPEN — items 1 and 2 are DONE" is open; "databricks-mv fixed (#315); OTHER…"
    is open."""
    head = _strip_markup(value).split()[:1]
    return bool(head) and _says_closed(head[0].upper())


def index_rows(text: str) -> dict[str, dict]:
    """Rows of the `## Priority index` tier tables, keyed by BL id.

    Each value: {"struck": bool, "target": str, "tier": str}. The first id in the
    row's first cell is the row's id; the last cell is its Target (Tier 4: Trigger).
    """
    start = text.find("\n## Priority index")
    if start < 0:
        return {}
    end = text.find("\n## ", start + 1)
    block = text[start:end if end > 0 else len(text)]
    rows: dict[str, dict] = {}
    tier = ""
    for line in block.splitlines():
        m = INDEX_TIER_RE.match(line)
        if m:
            tier = m.group(1)
            continue
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        id_match = INDEX_ROW_ID_RE.search(cells[0])
        if not id_match or not cells[0].lstrip("~").startswith("BL-"):
            continue
        rows.setdefault(id_match.group(0), {
            "struck": cells[0].startswith("~~"),
            "target": cells[-1],
            "tier": tier,
        })
    return rows


def backlog_sections(text: str) -> dict[str, str]:
    """`## BL-NNN` section bodies (heading line included), keyed by id. First wins
    on a duplicate — Rule 1 reports duplicates separately."""
    out: dict[str, str] = {}
    for chunk in re.split(r"(?m)^(?=## )", text):
        m = HEADING_RE.match(chunk)
        if m:
            out.setdefault(m.group(1), chunk)
    return out


def target_report(text: str, today: datetime.date) -> tuple[list[tuple[str, str, int]], list[str]]:
    """W1 — (overdue, missing) for the OPEN items in a backlog text.

    overdue: (id, ISO target, days past) sorted most overdue first.
    missing: ids of OPEN items with no ISO-date target, Tier 4 excepted.
    """
    sections = backlog_sections(text)
    index = index_rows(text)
    overdue: list[tuple[str, str, int]] = []
    missing: list[str] = []
    for bl_id in sorted(set(sections) | set(index), key=_id_sort_key):
        body = sections.get(bl_id, "")
        row = index.get(bl_id)
        heading = body.split("\n", 1)[0]
        heading_status = heading.split(bl_id, 1)[-1] if heading else ""
        status = STATUS_RE.search(body)
        target_line = TARGET_RE.search(body)
        target_value = target_line.group(1) if target_line else ""

        closed = (
            (row is not None and row["struck"])
            or (row is not None and _status_closed(row["target"]))
            or _heading_closed(heading_status)
            or (status is not None and _status_closed(status.group(1)))
            or target_value.strip().lstrip("*").strip().startswith("✅")
        )
        if closed:
            continue

        due = _leading_date(target_value)
        if due is None and row is not None:
            due = _leading_date(row["target"])
        if due is None:
            tier = row["tier"] if row is not None else ""
            if not tier:
                tm = TIER_RE.search(heading)
                tier = tm.group(1) if tm else ""
            if tier != DEFERRED_TIER:
                missing.append(bl_id)
            continue
        days = (today - due).days
        if days > 0:
            overdue.append((bl_id, due.isoformat(), days))
    overdue.sort(key=lambda r: (-r[2], _id_sort_key(r[0])))
    return overdue, missing


def _heading_closed(after_id: str) -> bool:
    """A heading closes the item only when its LAST dash-separated segment leads
    with a closure word: "— DONE `Tier 1`", "`Tier 2` -- **RESOLVED 2026-07-31**".

    Matching anywhere in the heading is wrong: BL-660's title says "a whole-table
    FIXED LOD" — a Tableau keyword, upper-case, and the item is open. Code spans
    are dropped first so a `Tier N` tag or a quoted identifier is never the lead.
    """
    segments = re.split(r"\s+(?:—|--)\s+", re.sub(r"`[^`]*`", "", after_id))
    lead = _strip_markup(segments[-1]).split()[:1] if segments else []
    return bool(lead) and _says_closed(lead[0].rstrip(":,."))


def _id_sort_key(bl_id: str) -> tuple[int, str]:
    m = re.match(r"BL-(\d+)", bl_id)
    return (int(m.group(1)) if m else 10**9, bl_id)


def print_target_warnings(
    overdue: list[tuple[str, str, int]], missing: list[str], today: datetime.date,
) -> None:
    """W1 output. Advisory: the caller never folds this into the exit code."""
    if overdue:
        print(f"WARNING (advisory, not a failure) — {len(overdue)} OPEN backlog "
              f"item(s) past their target as of {today.isoformat()}:")
        for bl_id, due, days in overdue:
            print(f"  ! {bl_id}  target {due}  ({days} day{'s' if days != 1 else ''} overdue)")
        print("  Re-date each with a one-line reason, or close it; see BL-471.")
    if missing:
        print(f"WARNING (advisory, not a failure) — {len(missing)} OPEN backlog "
              "item(s) with no ISO-date target (event-style or none; Tier 4 excepted):")
        line = "  "
        for bl_id in missing:
            if len(line) + len(bl_id) + 1 > 88:
                print(line.rstrip())
                line = "  "
            line += bl_id + " "
        print(line.rstrip())
    if overdue or missing:
        print()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="Repository root (default: cwd)")
    parser.add_argument(
        "--today", default=None, metavar="YYYY-MM-DD",
        help="Date the overdue-target warning measures against (default: today). "
             "For tests and for re-running a past day's report.",
    )
    parser.add_argument(
        "--base", default=None,
        help="Also require every BL id this branch introduces to be unused on "
             "this revision (e.g. --base origin/main). Needs git; CI passes it. "
             "Omitted for pre-commit and for non-git exports.",
    )
    args = parser.parse_args()
    root = Path(args.root).resolve()
    try:
        today = (datetime.date.fromisoformat(args.today) if args.today
                 else datetime.date.today())
    except ValueError:
        print(f"--today must be YYYY-MM-DD, got {args.today!r}", file=sys.stderr)
        return 2

    # W1 is advisory: printed first, never part of `problems`, never the exit code.
    print_target_warnings(*target_report(_read(root, BACKLOG_REL), today), today)

    problems: list[str] = []

    dups = duplicate_headings(root)
    if dups:
        problems.append("Duplicate BL section heading(s) — Rule 1:")
        problems.extend(f"  ✗ {where} has {n} sections" for where, n in dups)
        problems.append("  Two branches likely each claimed the next free number.")
        problems.append("  Citation count decides: keep the number for whichever item")
        problems.append("  is already cited elsewhere in the repo; renumber the other.")
        problems.append("  If neither (or both) are cited, keep main's and renumber")
        problems.append("  the incoming one.")

    both = cross_file_duplicates(root)
    if both:
        problems.append("BL id sectioned in BOTH backlog.md and backlog-archive.md — Rule 1:")
        problems.extend(f"  ✗ {bl_id}" for bl_id in both)

    # Both remaining rules shell out to git, so one guard covers both. Exit 2 means
    # "could not run", which must never read as clean — see the Exit codes block.
    try:
        dangling = dangling_citations(root)
        markers = conflict_markers(root)
        # Rule 4 shares the guard: an unresolvable base raises GitUnavailable and
        # exits 2 ("could not run"), never 0. See the Exit codes block.
        collisions = id_novelty_violations(root, args.base) if args.base else []
    except GitUnavailable as exc:
        # Rule 1 may have already found real violations above (problems is
        # populated before this try block runs) — print them rather than
        # discarding them, so the operator sees BOTH "problems were found" and
        # "some rules could not run", not just the git error.
        if problems:
            print("\n" + "\n".join(problems))
            print()
            print(
                "The findings above were collected before the check below failed to "
                "run — some rules found problems, others could not run at all.",
                file=sys.stderr,
            )
        print(f"Backlog integrity check could not run: {exc}", file=sys.stderr)
        return 2

    if dangling:
        problems.append("BL id cited but never defined — Rule 2:")
        for bl_id, places in dangling.items():
            shown = ", ".join(places[:4])
            more = f" (+{len(places) - 4} more)" if len(places) > 4 else ""
            problems.append(f"  ✗ {bl_id} cited at {shown}{more}")
        problems.append("  Either the id was renumbered and a citation was missed,")
        problems.append("  or the backlog entry was deleted instead of archived.")

    if collisions:
        problems.append(
            f"BL id introduced here but already taken on {args.base} — Rule 4:")
        problems.extend(f"  ✗ {bl_id}" for bl_id in collisions)
        problems.append("  Both branches allocated from the same highest-id fencepost.")
        problems.append("  Nothing conflicts in git, because the two entries land in")
        problems.append("  different places in the file. Citation count decides which")
        problems.append("  keeps the number; renumber the other, index row and all.")

    if markers:
        problems.append("Git conflict marker(s) in tracked file(s) — Rule 3:")
        problems.extend(f"  ✗ {hit}" for hit in markers[:20])
        if len(markers) > 20:
            problems.append(f"  ... and {len(markers) - 20} more")

    if problems:
        print("\n" + "\n".join(problems))
        print()
        # Generic on purpose — this prints for a Rule 2 or Rule 3 hit too, where a
        # specific renumbering directive wouldn't apply. The citation-count decision
        # procedure itself lives in the Rule 1 block above (where it's relevant) and
        # in CLAUDE.md (in full); this is a pointer, not a restatement.
        print("For docs/backlog.md, never resolve a conflict by accepting both sides —")
        print("see CLAUDE.md ('Resolving conflicts...') for the full decision procedure.")
        return 1

    # Name Rule 4 only when it actually ran. Claiming a clean novelty check on a
    # run that never made one is the false confidence these gates exist to stop —
    # the same slip was shipped and then fixed twice in check_version_sync.
    scope = "no duplicate BL ids, no dangling citations, no conflict markers"
    if args.base:
        scope += f", no id colliding with {args.base}"
    print(f"Backlog integrity clean: {scope}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
