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

Warning W1 (BL-471, first slice) — OPEN items whose target date has passed, OPEN
items with no ISO-date target, items whose section says closed while their index
row is open, and, on a line of their own, OPEN Tier 4 (Deferred) items that carry
only an event trigger. ADVISORY: printed after the rules' output, never counted as
a problem, never changes the exit code (its printing is guarded, and its output is
ASCII so no stdout encoding can make it raise). Many items carry event-style
targets by design ("next Tableau pass"), so a failing gate would block every PR;
the point is that an overdue date stops being silent (BL-471). A passing run's
output is hidden by pre-commit and folded by CI, so W1 also prints one
`NOTE  backlog targets: ...` summary line with all four counts (pre-commit shows
`NOTE ` lines on a pass) and, under GitHub Actions, one `::warning` annotation.
`--today YYYY-MM-DD` fixes the reference date (default: the real today).

How W1 decides OPEN and the target, given the two places backlog.md records them
— the "Priority index" tier tables (one row per item, last column Target; Tier 4's
column is a Trigger) and the `## BL-NNN` sections (`**Status:**` and `**Target:**`
fields, sometimes inline in the Filed paragraph):

  * FIELDS are read whole. Each `**Status:**` / `**Target:**` value runs to the
    next blank line or the next `**Field:**` marker, with code spans dropped and
    whitespace collapsed, so a qualifier or a date wrapped onto line 2 counts. A
    section may carry several Target fields; all of them are read.
  * THE INDEX DECIDES, BY CONSTRUCTION. An item with an index row is CLOSED only
    when the row is struck through (`~~BL-NNN~~`) or its Target cell is a bare
    closure phrase (below). Its section text never closes it: if the section
    leads with a closure word at all (heading, Status, or a check-mark Target),
    the item goes on the "section says closed, index row open" line for a person
    to settle — qualified or not, it is reported, never dropped. An item with no
    index row is CLOSED by its section: the heading's last " — " / " -- " segment
    ("— DONE `Tier 1`", "`Tier 2` -- **RESOLVED 2026-07-31**"), its first Status,
    or a Target that is a check mark followed by a closure phrase ("✅ done").
  * A BARE CLOSURE PHRASE is an upper-case closure word (DONE, RESOLVED, CLOSED,
    RETIRED, FIXED, COMPLETE(D), SUPERSEDED, SHIPPED, DELIVERED) that IS the status:
    optionally followed by "BY DESIGN [CHANGE]", "in PR #N", a date, or one
    parenthesised note, then the end of the value or a separator (em dash, "--",
    ".", ":", ","). Anything else after the word is a qualifier or a title and the
    phrase does not close: "DONE in part", "DONE 2026-07-28 for the three filed
    skills", "FIXED with an empty dimension list drops rows", "fixed for
    Snowflake" (lower case is prose). As extra protection, a QUALIFIERS word
    anywhere in the value also stops it closing: partial, partly, partially, "in
    part", scoped, "still open", "not yet", "not started", except, only, pending,
    outstanding, remains, "part N of", and a lower-case "open". Words inside code
    spans or hyphen-joined words ("datasource-scoped", "read-only") do not count.
  * TARGET is read from the section's Target fields, else from the index row's
    Target cell. Struck-through text is dropped first (so the live date after
    `~~2026-10-31~~` counts) and parenthesised notes are ignored ("2026-11-30
    (re-dated 2026-10-29, ...)"). A date is a deadline when it opens the value or
    follows "by", "before", "until", "or", "due" or "target:" ("Assess feasibility
    by 2026-09-30; ship by 2026-12-31", "next pass, or 2026-12-31, whichever comes
    first"); any other date is context ("after the 2026-10-29 audit fixes"). The
    section wins a disagreement: it is where the target is re-dated.
  * Overdue = the earliest deadline is before today (several deadlines: the
    earliest that has passed). No deadline = "no ISO-date target", or the separate
    Tier 4 line when the index (or, with no index row, the heading's `Tier N` tag)
    puts the item in Tier 4.

The rules above are pinned by `tests/test_check_backlog_integrity.py -k w1`;
`tests/w1_mutation_check.py` removes each closure word, qualifier, separator and
deadline word in turn, plus a hand-listed set of structural edits, and checks that
a test fails for every one.

Exit codes:
  0 — all rules pass (W1 warnings may still print)
  1 — at least one violation
  2 — the check could not run (git unavailable or refused), or `--today` is not
      a YYYY-MM-DD date; NOT a pass

Run manually:
    python3 tools/validate/check_backlog_integrity.py --root .
"""
from __future__ import annotations

import argparse
import datetime
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import NamedTuple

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
# Warning W1 (BL-471, first slice) - overdue and non-date targets on OPEN items.
# Advisory only: never changes the exit code. See the module docstring for the
# OPEN / target resolution rules.
# ---------------------------------------------------------------------------

ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIER_RE = re.compile(r"`Tier (\d)`")
INDEX_TIER_RE = re.compile(r"^### Tier (\d)", re.M)
INDEX_ROW_ID_RE = re.compile(r"BL-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
STRUCK_RE = re.compile(r"~~.*?~~", re.S)
CODE_SPAN_RE = re.compile(r"`[^`]*`")
# A `**Field:**` marker: where the previous field's paragraph ends. Emphasis such as
# `**RESOLVED 2026-07-31**` has no colon before its closing `**`, so it is not one.
FIELD_MARK_RE = re.compile(r"\*\*[A-Z][^*\n]{0,60}:\*\*")
BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")

# A closure phrase: an upper-case closure word that is the WHOLE status, optionally
# followed by "BY DESIGN [CHANGE]", "in/via [PR] #N", a date, and one parenthesised
# note, and then the end of the value or a separator (em dash, "--", ".", ":", ","),
# after which anything goes. Any other word after the closure word ("DONE in part",
# "FIXED with an empty dimension list") is a qualifier or a title, and the item
# stays OPEN. Case-sensitive on purpose: a lower-case "fixed" is prose.
CLOSED_WORDS = ("DONE", "RESOLVED", "CLOSED", "RETIRED", "FIXED", "COMPLETE",
                "COMPLETED", "SUPERSEDED", "SHIPPED", "DELIVERED")
CLOSURE_SEPARATORS = ("$", "—", "--", r"\.", ":", ",")


def _closure_re(flags: int = 0) -> re.Pattern:
    return re.compile(
        r"(?:" + "|".join(CLOSED_WORDS) + r")\b"
        r"(?:\s+BY\s+DESIGN(?:\s+CHANGE)?)?"
        r"(?:\s+(?:in|via)\s+(?:PR\s+)?#\d+)?"
        r"(?:\s*,?\s*\d{4}-\d{2}-\d{2})?"
        r"(?:\s*\([^()]*(?:\)|$))?"
        r"[\s*]*(?:" + "|".join(CLOSURE_SEPARATORS) + r")",
        flags,
    )


# Extra protection on top of the structural rule (see _classify): any of these in a
# closing value keeps the item OPEN. Matched as whole words, never inside a
# hyphen-joined word ("datasource-scoped", "read-only") and never inside a code span
# (dropped before the scan, so `--policy PARTIAL` is not a status). Case-insensitive
# except a bare lower-case "open", so "the OPEN questions" in prose is not read as
# one while "(b) open" is.
QUALIFIERS: tuple[tuple[str, int], ...] = (
    ("partial", re.I),
    ("partly", re.I),
    ("partially", re.I),
    ("in part", re.I),
    ("scoped", re.I),
    ("still open", re.I),
    ("not yet", re.I),
    ("not started", re.I),
    ("except", re.I),
    ("only", re.I),
    ("pending", re.I),
    ("outstanding", re.I),
    ("remains", re.I),
    (r"part \d+ of", re.I),
    ("open", 0),
)


def _qualifier_res() -> list[re.Pattern]:
    return [re.compile(r"(?<![\w-])" + pat + r"(?![\w-])", flags) for pat, flags in QUALIFIERS]


# A date in a target value is a deadline only when it opens the value or follows
# one of these words: "by 2026-11-15", "or 2026-12-31, whichever comes first",
# "hard target: 2026-12-31". Anything else is context: "after the 2026-10-29 audit
# fixes", "fixed 2026-08-07", "the first target, 2026-10-31, passed".
DEADLINE_WORDS = ("by", "before", "until", "or", "due", "target:")

# Tier 4 is "Deferred" and its index column is a Trigger, not a Target. Its items
# without an ISO date are listed on their own line, not with the rest.
DEFERRED_TIER = "4"


def _flatten(text: str) -> str:
    """Code spans dropped, whitespace (newlines included) collapsed to one space."""
    return " ".join(CODE_SPAN_RE.sub(" ", text).split())


def _strip_lead(text: str) -> str:
    """Leading emphasis, check marks and whitespace off a flattened value."""
    return text.strip().lstrip("*` \t✅").strip()


def field_values(body: str, name: str) -> list[str]:
    """Every `**<name>:**` value in a section, each read to the end of its paragraph:
    up to the next blank line or the next `**Field:**` marker, flattened. A Status
    whose "(b) still open" wraps onto line 2 is read whole, and a section with two
    Target lines yields two values."""
    out: list[str] = []
    for m in re.finditer(r"\*\*" + re.escape(name) + r":\*\*", body):
        rest = body[m.end():]
        end = len(rest)
        blank = BLANK_LINE_RE.search(rest)
        if blank:
            end = blank.start()
        nxt = FIELD_MARK_RE.search(rest, 0, end)
        if nxt:
            end = nxt.start()
        out.append(_flatten(rest[:end]))
    return out


def _is_closure(value: str, any_case: bool = False, qualified_ok: bool = False) -> bool:
    """True when a flattened value (a Status, an index Target cell, a heading's last
    segment, or what follows a check mark) is a bare closure phrase with no
    qualifier anywhere in it. `qualified_ok` skips the qualifier scan: used only to
    decide what to REPORT, never to close an item."""
    text = _strip_lead(_flatten(value))
    if not _closure_re(re.I if any_case else 0).match(text):
        return False
    return qualified_ok or not any(q.search(text) for q in _qualifier_res())


def _check_mark_closure(target_value: str, qualified_ok: bool = False) -> bool:
    """A Target value that is a check mark followed by a closure phrase, in any
    case ("**Target:** ✅ done"). "✅ (a) shipped; (b) ..." is not one."""
    text = _flatten(target_value).lstrip("*` ")
    if not text.startswith("✅"):
        return False
    return _is_closure(text[1:], any_case=True, qualified_ok=qualified_ok)


def _heading_closed(after_id: str, qualified_ok: bool = False) -> bool:
    """A heading says closed only when its LAST " — " / " -- " segment is a bare
    closure phrase: "— DONE `Tier 1`", "`Tier 2` -- **RESOLVED 2026-07-31**".
    Code spans are dropped first so a `Tier N` tag is never the lead. A title that
    happens to start a segment with a closure word ("— FIXED with an empty
    dimension list drops rows") is not a status. Split on the literal separators:
    a `\\s+` pattern is quadratic on a long run of spaces."""
    text = CODE_SPAN_RE.sub("", after_id).rstrip()
    for sep in (" — ", " -- "):
        text = text.split(sep)[-1]
    return _is_closure(text, qualified_ok=qualified_ok)


def _to_date(token: str) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(token)
    except ValueError:
        return None


def _deadlines(value: str) -> list[datetime.date]:
    """Every ISO date in a target value that reads as a deadline.

    The value is flattened (code spans dropped, lines joined). Struck-through text
    (`~~2026-10-31~~`) is dropped, so the live date after a re-date opens the value
    and counts. Parenthesised text is a note, never a deadline ("2026-11-30
    (re-dated 2026-10-29, ...)"). Of what is left, a date counts when it opens the
    value or follows a DEADLINE_WORDS word.
    """
    lead = re.compile(
        r"(?:^|\b(?:" + "|".join(re.escape(w) for w in DEADLINE_WORDS) + r"))[\s*]*$",
        re.I)
    text = STRUCK_RE.sub(" ", _flatten(value))
    text = re.sub(r"\([^()]*\)?", " ", text)
    out: list[datetime.date] = []
    for m in ISO_DATE_RE.finditer(text):
        if not lead.search(text[:m.start()]):
            continue
        date = _to_date(m.group(0))
        if date is not None:
            out.append(date)
    return out


def index_rows(text: str) -> dict[str, dict]:
    """Rows of the `## Priority index` tier tables, keyed by BL id.

    Each value: {"struck": bool, "target": str, "tier": str, "line": str}. The first
    id in the row's first cell is the row's id; the last cell is its Target (Tier 4:
    Trigger); "line" is the whole row as written.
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
            "line": line,
        })
    return rows


def backlog_sections(text: str) -> dict[str, str]:
    """`## BL-NNN` section bodies (heading line included), keyed by id. First wins
    on a duplicate - Rule 1 reports duplicates separately."""
    out: dict[str, str] = {}
    for chunk in re.split(r"(?m)^(?=## )", text):
        m = HEADING_RE.match(chunk)
        if m:
            out.setdefault(m.group(1), chunk)
    return out


class TargetReport(NamedTuple):
    overdue: list[tuple[str, str, int]]
    missing: list[str]
    deferred: list[str]
    section_closed: list[str]


def _section_says_closed(heading_tail: str, statuses: list[str], targets: list[str],
                         qualified_ok: bool = False) -> bool:
    return (
        _heading_closed(heading_tail, qualified_ok)
        or any(_is_closure(s, qualified_ok=qualified_ok) for s in statuses[:1])
        or any(_check_mark_closure(t, qualified_ok) for t in targets)
    )


def _classify(row: dict | None, heading_tail: str, statuses: list[str],
              targets: list[str]) -> str:
    """"closed", "open", or "disagree" (see the module docstring).

    The index decides when the item has a row: only a struck row or a Target cell
    that is an unqualified closure phrase closes it. Section text never closes an
    item that has an open index row: if the section leads with a closure word at
    all, qualified or not, the item is reported as "disagree" for a human to
    settle. Only an item with no index row is closed by its section, and then only
    by an unqualified closure phrase.
    """
    if row is not None:
        if row["struck"] or _is_closure(row["target"]):
            return "closed"
        if _section_says_closed(heading_tail, statuses, targets, qualified_ok=True):
            return "disagree"
        return "open"
    return "closed" if _section_says_closed(heading_tail, statuses, targets) else "open"


class ItemStatus(NamedTuple):
    state: str                       # "closed", "open" or "disagree" (see _classify)
    deadlines: list[datetime.date]   # every ISO deadline in its target, possibly none
    tier: str                        # "1".."4", or "" when neither index nor heading says


def item_status(bl_id: str, sections: dict[str, str], index: dict[str, dict]) -> ItemStatus:
    """How W1 reads one item: OPEN or not, its deadlines, and its tier, by the rules in
    the module docstring. `sections` and `index` come from backlog_sections() and
    index_rows(). Shared with check_smoke_tests.py, which resolves the BL item each
    smoke-test ALLOWLIST exemption cites (BL-451) - one reading of the backlog, not two.
    """
    body = sections.get(bl_id, "")
    row = index.get(bl_id)
    heading = body.split("\n", 1)[0]
    heading_tail = heading.split(bl_id, 1)[-1] if heading else ""
    targets = field_values(body, "Target")
    state = _classify(row, heading_tail, field_values(body, "Status"), targets)
    dates = [d for t in targets for d in _deadlines(t)]
    if not dates and row is not None:
        dates = _deadlines(row["target"])
    tier = row["tier"] if row is not None else ""
    if not tier:
        tm = TIER_RE.search(heading)
        tier = tm.group(1) if tm else ""
    return ItemStatus(state, dates, tier)


def target_report(text: str, today: datetime.date) -> TargetReport:
    """W1 for a backlog text.

    overdue:        (id, ISO target, days past), most overdue first. With several
                    deadlines, the earliest one that has passed.
    missing:        OPEN items with no ISO-date deadline, Tier 1-3 or untiered.
    deferred:       the same for Tier 4 (Deferred) items - listed separately.
    section_closed: items whose section says closed while their index row is open.
    """
    sections = backlog_sections(text)
    index = index_rows(text)
    report = TargetReport([], [], [], [])
    for bl_id in sorted(set(sections) | set(index), key=_id_sort_key):
        status = item_status(bl_id, sections, index)
        if status.state == "closed":
            continue
        if status.state == "disagree":
            report.section_closed.append(bl_id)
            continue

        dates = status.deadlines
        if not dates:
            tier = status.tier
            (report.deferred if tier == DEFERRED_TIER else report.missing).append(bl_id)
            continue
        due = overdue_deadline(dates, today)
        if due is not None:
            report.overdue.append((bl_id, due.isoformat(), (today - due).days))
    report.overdue.sort(key=lambda r: (-r[2], _id_sort_key(r[0])))
    return report


def overdue_deadline(deadlines: list[datetime.date],
                     today: datetime.date) -> datetime.date | None:
    """W1's overdue rule: the earliest deadline that is before `today`, or None when
    none has passed. Shared with check_smoke_tests.py so the two agree on overdue."""
    passed = sorted(d for d in deadlines if d < today)
    return passed[0] if passed else None


def advisory_summary_lines(label: str, summary: str, title: str, hint: str,
                           github_actions: bool = False) -> list[str]:
    """The two lines that keep an advisory warning visible on a PASS: a `NOTE  ` line,
    which pre-commit's run_check shows for a passing check, and, under GitHub Actions,
    a `::warning` annotation, which stays visible when run_checks.py folds a PASS into
    a group. Callers pass ASCII only. Shared with check_smoke_tests.py."""
    out = [f"NOTE  {label}: {summary}"]
    if github_actions:
        out.append(f"::warning title={title}::{summary}. {hint}")
    return out


def _id_sort_key(bl_id: str) -> tuple[int, str]:
    m = re.match(r"BL-(\d+)", bl_id)
    return (int(m.group(1)) if m else 10**9, bl_id)


def _wrapped_ids(ids: list[str]) -> list[str]:
    lines, line = [], "  "
    for bl_id in ids:
        if len(line) + len(bl_id) + 1 > 88:
            lines.append(line.rstrip())
            line = "  "
        line += bl_id + " "
    lines.append(line.rstrip())
    return lines


def target_warning_lines(
    report: TargetReport, today: datetime.date, github_actions: bool = False,
) -> list[str]:
    """W1 output, ASCII only so no stdout encoding can make it raise.

    The `NOTE ` summary line is the one pre-commit shows for a passing check
    (scripts/pre-commit.sh, run_check); the `::warning` line is a GitHub Actions
    annotation, which stays visible when run_checks.py folds a PASS into a group.
    """
    overdue, missing, deferred, section_closed = report
    if not (overdue or missing or deferred or section_closed):
        return []
    summary = (f"{len(overdue)} OPEN backlog item(s) past their target, "
               f"{len(missing)} with no ISO-date target, {len(deferred)} Tier 4 "
               f"trigger-only, {len(section_closed)} closed in the section but open "
               f"in the index (as of {today.isoformat()}; advisory, BL-471)")
    out = advisory_summary_lines(
        "backlog targets", summary, "Backlog targets (advisory)",
        "Run tools/validate/check_backlog_integrity.py for the lists.", github_actions)
    if overdue:
        out.append(f"WARNING (advisory, not a failure) - {len(overdue)} OPEN backlog "
                   f"item(s) past their target as of {today.isoformat()}:")
        out.extend(f"  ! {bl_id}  target {due}  ({days} day{'s' if days != 1 else ''} overdue)"
                   for bl_id, due, days in overdue)
        out.append("  Re-date each with a one-line reason, or close it; see BL-471.")
    if missing:
        out.append(f"WARNING (advisory, not a failure) - {len(missing)} OPEN backlog "
                   "item(s) with no ISO-date target (event-style or none):")
        out.extend(_wrapped_ids(missing))
    if section_closed:
        out.append(f"WARNING (advisory, not a failure) - {len(section_closed)} item(s): "
                   "section says closed, index row open (strike the row, or reopen "
                   "the section):")
        out.extend(_wrapped_ids(section_closed))
    if deferred:
        out.append(f"NOTE: {len(deferred)} OPEN Tier 4 (Deferred) item(s) carry only "
                   "an event trigger, by design:")
        out.extend(_wrapped_ids(deferred))
    return out


def emit_target_warnings(text: str, today: datetime.date) -> None:
    """Compute and print W1. Never raises: a bug or an unprintable stdout here must
    not change the exit code of the gate it rides along with."""
    try:
        lines = target_warning_lines(
            target_report(text, today), today,
            github_actions=bool(os.environ.get("GITHUB_ACTIONS")),
        )
        if lines:
            print()
            print("\n".join(lines))
    except Exception as exc:  # noqa: BLE001 - advisory output must never fail the gate
        try:
            print(f"NOTE  backlog target warning could not run: {type(exc).__name__}")
        except Exception:  # noqa: BLE001
            pass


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
        # The pattern first: fromisoformat accepts more forms on 3.11+ than on
        # 3.10 ("20261204", week dates), and the flag must mean one thing everywhere.
        if args.today and not ISO_DATE_RE.fullmatch(args.today):
            raise ValueError(args.today)
        today = (datetime.date.fromisoformat(args.today) if args.today
                 else datetime.date.today())
    except ValueError:
        print(f"--today must be YYYY-MM-DD, got {args.today!r}", file=sys.stderr)
        return 2

    rc = run_rules(root, args.base)
    # W1 is advisory: printed after the rules, never part of their verdict, and
    # emit_target_warnings() never raises, so it cannot change `rc`.
    emit_target_warnings(_read(root, BACKLOG_REL), today)
    return rc


def run_rules(root: Path, base: str | None) -> int:
    """Rules 1-4. Returns the exit code (see the Exit codes block)."""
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
        collisions = id_novelty_violations(root, base) if base else []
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
            f"BL id introduced here but already taken on {base} — Rule 4:")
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
    if base:
        scope += f", no id colliding with {base}"
    print(f"Backlog integrity clean: {scope}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
