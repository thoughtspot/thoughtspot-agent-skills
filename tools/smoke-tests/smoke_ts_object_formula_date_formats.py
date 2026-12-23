#!/usr/bin/env python3
"""smoke_ts_object_formula_date_formats.py — live smoke for ts-object-formula-date-formats.

Runs `ts formula date-formats --type MODEL` (read-only) on one Model, with the command's
hidden test flag `--assume-warehouse GOOGLE_BIGQUERY` so a `%`-less format in the Model gets
a replacement, corrected TML and a VALIDATE_ONLY check even on a cluster with no BigQuery
connection. `--type MODEL` keeps the scan to the Model itself: with the default types a
`--guid` scan also reads, and VALIDATE_ONLYs, the Model's Sets, which check 5 does not
watch. Checks:

1. exit 0, the summary carries the keys the skill reads, and the scan read exactly the
   one Model and skipped nothing (`scanned` is `{"MODEL": 1}`, `skipped` is 0), so a
   View or Worksheet GUID, or an export failure, fails here;
2. every corrected `tml/*.tml` parses as YAML;
3. every `.diff` changes nothing but `expr` values: the diff is applied in reverse to the
   corrected TML, and the two documents must be equal once every `expr` is blanked;
4. VALIDATE_ONLY ran on every corrected TML and accepted it (`validation` is `ok` on each
   object in findings.json, and `validation_failures` is 0);
5. the VALIDATE_ONLY calls changed nothing: before and after the scan, the number of
   objects named exactly as the Model and the Model's `modified` time are the same.
   (VALIDATE_ONLY posts the Model's own TML under its own name, so a search for a scratch
   name cannot see it.) A `modified` time missing either time fails the step: an
   in-place update would be invisible.

Steps 2–5 need corrected TML, since only then is there a VALIDATE_ONLY call to watch.
When the Model has no `%`-less format with a replacement they are SKIPPED with that
reason (step 5 still reports whether the read-only scan left the Model unchanged, and
fails if it did not), never passed on zero files. Pick a Model with a
formula such as `to_string ( [date] , 'yyyymm' )` to run them.

The output goes to a temporary directory outside the repo (the command refuses one inside
it) and is deleted afterwards.

Usage:
    python tools/smoke-tests/smoke_ts_object_formula_date_formats.py --ts-profile simba-test \\
        --model-guid 61e2e4fd-6b79-4cad-8c6e-972165f6d428
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ts-cli"))
from _common import SkipStep, SmokeTestResult, run_ts, ts_auth_check  # noqa: E402

ASSUMED = "GOOGLE_BIGQUERY"
SUMMARY_KEYS = ("cluster_version", "version_note", "org", "assumed_warehouse", "scope",
                "notes", "gaps", "complete", "unknown_warehouse", "total", "by_rating",
                "by_kind", "review_by_hand", "information_only", "not_checkable",
                "skipped", "system_unreadable", "scanned", "corrected_tml",
                "rewrite_errors", "validation_failures", "out")


def read_tml(text):
    """``text`` read as the scan reads TML: a plain `=` is the text `=` (PyYAML's own safe
    loader cannot construct it)."""
    from ts_cli.date_formats.yaml_text import load
    return load(text)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _fail(msg: str) -> None:
    # Explicit raise, not `assert`: `python -O` strips asserts and would pass silently.
    raise RuntimeError(msg)


def reverse_patch(new_text: str, diff_text: str) -> str:
    """The text before the diff: ``new_text`` with each hunk's `+` lines swapped back for
    its `-` lines. A `\\ No newline` marker is dropped; YAML does not read it."""
    new = new_text.splitlines()
    old, pos = [], 0
    lines = [ln for ln in diff_text.splitlines() if not ln.startswith("\\")]
    i = 0
    while i < len(lines):
        m = _HUNK.match(lines[i])
        i += 1
        if not m:
            continue
        start = max(int(m.group(1)) - 1, 0)
        old.extend(new[pos:start])
        pos = start
        while i < len(lines) and not lines[i].startswith("@@"):
            tag, body = lines[i][:1], lines[i][1:]
            if tag in (" ", "-"):
                old.append(body)
            if tag in (" ", "+"):
                pos += 1
            i += 1
    old.extend(new[pos:])
    return "\n".join(old) + "\n"


def blank_exprs(node):
    """``node`` with every `expr` value replaced by a placeholder."""
    if isinstance(node, dict):
        return {k: ("<expr>" if k == "expr" else blank_exprs(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [blank_exprs(v) for v in node]
    return node


def model_state(guid: str, profile: str) -> tuple:
    """`(name, modified, number of objects named exactly that)` for the Model."""
    found = run_ts(["metadata", "search", "--guid", guid, "--include-hidden"], profile)
    if len(found) != 1:
        _fail(f"expected one object with GUID {guid}, found {len(found)}")
    header = found[0]["metadata_header"]
    name = found[0]["metadata_name"]
    # LIKE treats `_` and `%` as wildcards, so compare names exactly here.
    same = [o for o in run_ts(["metadata", "search", "--name", name, "--include-hidden"],
                              profile) if o.get("metadata_name") == name]
    return name, header.get("modified"), len(same)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ts-profile", required=True)
    ap.add_argument("--model-guid", required=True)
    a = ap.parse_args()
    r = SmokeTestResult()
    ok, _ = r.step("auth", ts_auth_check, a.ts_profile)
    if not ok:
        return r.summary()
    tmp = Path(tempfile.mkdtemp(prefix="smoke-date-formats-"))
    try:
        return _run(a, r, tmp / "out")
    finally:  # also on an early return when the scan step fails
        shutil.rmtree(tmp, ignore_errors=True)


def _run(a, r: SmokeTestResult, out: Path) -> int:
    ok, before = r.step("read the Model before the scan", model_state, a.model_guid,
                        a.ts_profile)
    if not ok:
        return r.summary()
    r.info(f"{before[0]!r}: modified {before[1]}, {before[2]} object(s) with that name")

    ok, summary = r.step("scan (exit 0)", run_ts,
                         ["formula", "date-formats", "--guid", a.model_guid, "--type",
                          "MODEL", "--out", str(out), "--assume-warehouse", ASSUMED],
                         a.ts_profile)
    if not ok:
        return r.summary()

    def check_summary():
        missing = [k for k in SUMMARY_KEYS if k not in summary]
        if missing:
            _fail(f"summary keys missing: {missing}")
        if summary["assumed_warehouse"] != ASSUMED:
            _fail(f"assumed_warehouse {summary['assumed_warehouse']!r}, expected {ASSUMED}")
        if Path(summary["out"]).resolve() != out.resolve():
            _fail(f"out {summary['out']!r} is not {out}")
        # A View or Worksheet GUID, or an export failure, would otherwise end as SKIPs.
        if summary["scanned"] != {"MODEL": 1}:
            _fail(f"scanned {summary['scanned']!r}, expected {{'MODEL': 1}}: is "
                  f"{a.model_guid} a Model?")
        if summary["skipped"] != 0:
            _fail(f"skipped {summary['skipped']}: see findings.json `skipped` for the reason")
        for name in ("findings.json", "report.md"):
            if not (out / name).is_file():
                _fail(f"{name} not written")
        r.info(f"total {summary['total']}, by_rating {summary['by_rating']}, review by hand "
               f"{summary['review_by_hand']}, corrected_tml {summary['corrected_tml']}, "
               f"complete {summary['complete']}, gaps {summary['gaps']}")

    r.step("summary keys", check_summary)

    tml_files = sorted((out / "tml").glob("*.tml")) if (out / "tml").is_dir() else []

    def need_tml():
        if not tml_files:
            raise SkipStep(f"no corrected TML: the Model has no %-less format with a "
                           f"replacement (total {summary.get('total')}, review by hand "
                           f"{summary.get('review_by_hand')}); use a Model that has one")
        if len(tml_files) != summary.get("corrected_tml"):
            _fail(f"{len(tml_files)} TML file(s), summary says {summary.get('corrected_tml')}")

    def check_tml():
        need_tml()
        for path in tml_files:
            doc = read_tml(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict) or "guid" not in doc:
                _fail(f"{path.name} is not a TML document with a guid")

    r.step("corrected TML parses", check_tml)

    def check_diffs():
        need_tml()
        for path in tml_files:
            diff = path.with_suffix(".diff")
            if not diff.is_file():
                _fail(f"{diff.name} missing beside {path.name}")
            new_text = path.read_text(encoding="utf-8")
            old_text = reverse_patch(new_text, diff.read_text(encoding="utf-8"))
            old, new = read_tml(old_text), read_tml(new_text)
            if old == new:
                _fail(f"{diff.name} changes nothing")
            if blank_exprs(old) != blank_exprs(new):
                _fail(f"{diff.name} changes something other than an expr value")

    r.step("diffs change only expr values", check_diffs)

    def check_validation():
        need_tml()
        if summary.get("validation_failures") != 0:
            _fail(f"validation_failures {summary.get('validation_failures')}: see "
                  f"findings.json objects.<guid>.validation")
        objects = json.loads((out / "findings.json").read_text(encoding="utf-8"))["objects"]
        written = {g: o for g, o in objects.items() if o.get("tml_path")}
        not_ok = {g: o.get("validation") for g, o in written.items()
                  if o.get("validation") != "ok"}
        if len(written) != len(tml_files) or not_ok:
            _fail(f"VALIDATE_ONLY did not accept every corrected TML: {not_ok or written}")

    r.step("VALIDATE_ONLY ran and accepted the corrected TML", check_validation)

    def check_unchanged():
        after = model_state(a.model_guid, a.ts_profile)
        if before[1] is None or after[1] is None:
            _fail(f"the Model's modified time could not be read (before {before[1]!r}, "
                  f"after {after[1]!r}), so an in-place change would be invisible")
        if after != before:
            _fail(f"the Model changed during the scan: before {before}, after {after}")
        if not tml_files:
            raise SkipStep(f"no VALIDATE_ONLY call happened (no corrected TML), so the "
                           f"write path was not exercised; the read-only scan left the "
                           f"Model unchanged (modified {after[1]}, {after[2]} object(s) "
                           f"named {after[0]!r})")

    r.step("VALIDATE_ONLY changed nothing", check_unchanged)
    return r.summary()


if __name__ == "__main__":
    sys.exit(main())
