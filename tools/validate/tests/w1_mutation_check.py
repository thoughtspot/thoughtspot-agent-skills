#!/usr/bin/env python3
"""Mutation check for warning W1 of check_backlog_integrity.py (BL-471).

Not a pytest module (no `test_` prefix): it is slow and edits a source file, so it
runs by hand when W1's rules change:

    python3 tools/validate/tests/w1_mutation_check.py

Each mutation below weakens one W1 rule; the W1 tests
(`test_check_backlog_integrity.py -k w1`) must fail for every one of them. Two
kinds:

  * GENERATED: one mutation per element of the four rule tuples — every closure
    word (CLOSED_WORDS), every qualifier (QUALIFIERS), every closure separator
    (CLOSURE_SEPARATORS) and every deadline word (DEADLINE_WORDS) is removed in
    turn, so adding an element without a fixture that needs it shows up here.
  * STRUCTURAL: the hand-listed edits in STRUCTURAL below (the index-decides rule,
    the section-closed report, paragraph reading, deadline parsing, output).

It mutates the validator IN PLACE and restores it in a `finally` (and on SIGINT /
SIGTERM): the tests' conftest puts tools/validate first on sys.path, so a copy
elsewhere would not be the module under test. It refuses to start if the file
does not match HEAD (unless `--allow-dirty`), so an interrupted run can be undone
with git.

Exit 0 when every mutation is caught; 1 when any survives or a mutation's
anchor text is missing (the list has drifted from the code).
"""
from __future__ import annotations

import ast
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TARGET = ROOT / "tools/validate/check_backlog_integrity.py"
TESTS = "tools/validate/tests/test_check_backlog_integrity.py"
RULE_TUPLES = ("CLOSED_WORDS", "QUALIFIERS", "CLOSURE_SEPARATORS", "DEADLINE_WORDS")

STRUCTURAL: dict[str, tuple[str, str]] = {
    "index: struck row no longer closes": (
        'if row["struck"] or _is_closure(row["target"]):', 'if _is_closure(row["target"]):'),
    "index: closed Target cell no longer closes": (
        'if row["struck"] or _is_closure(row["target"]):', 'if row["struck"]:'),
    "section-closed report: drops qualified closures": (
        "_section_says_closed(heading_tail, statuses, targets, qualified_ok=True)",
        "_section_says_closed(heading_tail, statuses, targets)"),
    "section-closed report: silently closes instead": (
        'return "disagree"', 'return "closed"'),
    "no index row: section can no longer close": (
        'return "closed" if _section_says_closed(heading_tail, statuses, targets) else "open"',
        'return "open"'),
    "heading closure removed": (
        "        _heading_closed(heading_tail, qualified_ok)\n        or ", "        False\n        or "),
    "status closure removed": (
        "any(_is_closure(s, qualified_ok=qualified_ok) for s in statuses[:1])", "False"),
    "check-mark closure removed": (
        "any(_check_mark_closure(t, qualified_ok) for t in targets)", "False"),
    "qualifier scan disabled": (
        "return qualified_ok or not any(q.search(text) for q in _qualifier_res())",
        "return True"),
    "closure word read in any case": (
        "_closure_re(re.I if any_case else 0)", "_closure_re(re.I)"),
    "qualifiers matched inside hyphen-joined words": (
        'r"(?<![\\w-])" + pat + r"(?![\\w-])"', 'r"\\b" + pat + r"\\b"'),
    "code spans kept in the scan": (
        '" ".join(CODE_SPAN_RE.sub(" ", text).split())', '" ".join(text.split())'),
    "paragraph not cut at a blank line": (
        "        if blank:\n            end = blank.start()\n", ""),
    "paragraph not cut at the next field marker": (
        "        if nxt:\n            end = nxt.start()\n", ""),
    "field read as its first line only": (
        "out.append(_flatten(rest[:end]))", 'out.append(_flatten(rest[:end].split("\\n")[0]))'),
    "only the first Target line read": (
        "dates = [d for t in targets for d in _deadlines(t)]",
        "dates = [d for t in targets[:1] for d in _deadlines(t)]"),
    "heading Tier 4 fallback removed": (
        'tier = tm.group(1) if tm else ""', 'tier = ""'),
    "Tier 4 items dropped instead of listed": (
        "(report.deferred if tier == DEFERRED_TIER else report.missing).append(bl_id)",
        "_ = None if tier == DEFERRED_TIER else report.missing.append(bl_id)"),
    "struck dates kept": (
        'text = STRUCK_RE.sub(" ", _flatten(value))', "text = _flatten(value)"),
    "parenthesised dates kept": (
        '    text = re.sub(r"\\([^()]*\\)?", " ", text)\n', ""),
    "any date counts as a deadline": (
        "        if not lead.search(text[:m.start()]):\n            continue\n", ""),
    "latest passed deadline, not earliest": ("passed[0]", "passed[-1]"),
    "heading read whole, not its last segment": (
        '    for sep in (" — ", " -- "):\n        text = text.split(sep)[-1]\n', ""),
    "non-ASCII output": (
        '"WARNING (advisory, not a failure) - {len(overdue)}',
        '"WARNING (advisory, not a failure) — {len(overdue)}'),
    "NOTE summary line removed": (
        'out = [f"NOTE  backlog targets: {summary}"]', 'out = [f"Backlog targets: {summary}"]'),
    "GitHub Actions annotation removed": ("    if github_actions:\n", "    if False:\n"),
    "W1 unguarded": (
        "    except Exception as exc:  # noqa: BLE001 - advisory output must never fail the gate",
        "    except ZeroDivisionError as exc:"),
    "W1 printed before the rules": (
        "    rc = run_rules(root, args.base)\n",
        "    emit_target_warnings(_read(root, BACKLOG_REL), today)\n"
        "    rc = run_rules(root, args.base)\n    return rc\n"),
    "--today pattern check removed": (
        "if args.today and not ISO_DATE_RE.fullmatch(args.today):", "if False:"),
}


def generated(src: str) -> dict[str, tuple[str, str]]:
    """One mutation per element of each rule tuple: the tuple without it."""
    out: dict[str, tuple[str, str]] = {}
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign):
            name = node.targets[0].id if isinstance(node.targets[0], ast.Name) else ""
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
        else:
            continue
        if name not in RULE_TUPLES or not isinstance(node.value, ast.Tuple):
            continue
        whole = ast.get_source_segment(src, node.value)
        parts = [ast.get_source_segment(src, e) for e in node.value.elts]
        for i, part in enumerate(parts):
            rest = parts[:i] + parts[i + 1:]
            out[f"{name}: remove {part}"] = (whole, "(" + ", ".join(rest) + ",)")
    missing = set(RULE_TUPLES) - {k.split(":")[0] for k in out}
    if missing:
        raise SystemExit(f"rule tuple(s) not found: {sorted(missing)}")
    return out


def _w1_tests_fail() -> tuple[bool, str]:
    r = subprocess.run(
        [sys.executable, "-m", "pytest", TESTS, "-q", "-x", "-k", "w1", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True,
    )
    lines = r.stdout.strip().splitlines()
    return r.returncode != 0, (lines[-1] if lines else r.stderr.strip()[-200:])


def main() -> int:
    clean = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", str(TARGET)], cwd=ROOT)
    if clean.returncode != 0 and "--allow-dirty" not in sys.argv[1:]:
        print(f"{TARGET.relative_to(ROOT)} differs from HEAD; commit it first, or pass "
              "--allow-dirty (an interrupted run then cannot be undone with git).")
        return 1
    orig = TARGET.read_text(encoding="utf-8")
    mutations = {**generated(orig), **STRUCTURAL}

    def _stop(signum, frame):  # restore happens in the finally below
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    survivors: list[str] = []
    try:
        for name, (old, new) in mutations.items():
            if old not in orig:
                print(f"ANCHOR MISSING  {name}")
                survivors.append(name)
                continue
            TARGET.write_text(orig.replace(old, new), encoding="utf-8")
            killed, last = _w1_tests_fail()
            TARGET.write_text(orig, encoding="utf-8")
            print(f"{'killed  ' if killed else 'SURVIVED'}  {name}  ({last})")
            if not killed:
                survivors.append(name)
    finally:
        TARGET.write_text(orig, encoding="utf-8")
    print(f"\n{len(mutations) - len(survivors)}/{len(mutations)} mutations caught.")
    if survivors:
        print("Not caught:", *survivors, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
