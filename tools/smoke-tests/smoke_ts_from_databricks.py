#!/usr/bin/env python3
"""
smoke_ts_from_databricks.py — smoke test for ts-convert-from-databricks-mv.

Offline, always: checks that SKILL.md still describes the update path (Step 3.5, the
merge with `ts semantic merge`, the record with `ts semantic record`, and the update
import with `--no-create-new`, never a `build-model --existing-guid` rebuild).

Live, with --dbx-profile and --mv-fqn, verifies the full path:
  1. Databricks auth (databricks CLI)
  2. List Metric Views in a catalog
  3. Fetch a known Metric View definition via DESCRIBE TABLE EXTENDED
  4. `ts databricks parse-mv` — parse the YAML into structured JSON
  5. Derive tables.json (alias -> ThoughtSpot table name) from the parsed source/joins
  6. `ts databricks translate-formulas` — translate expressions to ThoughtSpot formulas
  7. `ts databricks build-model` (files only) — assemble + lint the Model TML
  8. (Optional, --import-model) resolve real ThoughtSpot table GUIDs, re-run
     build-model with --profile to import, verify, and clean up

Usage:
    # Offline SKILL.md checks only (no credentials):
    python tools/smoke-tests/smoke_ts_from_databricks.py

    python tools/smoke-tests/smoke_ts_from_databricks.py \\
        --dbx-profile Production \\
        --mv-fqn "demo_qsr.prayansh.ecommerce_transactions_basic_sales_metrics_view"

    # Also exercise the live ThoughtSpot import (requires the source table(s)
    # to already exist as ThoughtSpot Table objects — this smoke test does
    # NOT create them; see Step 8B of ts-convert-from-databricks-mv/SKILL.md):
    python tools/smoke-tests/smoke_ts_from_databricks.py \\
        --dbx-profile Production \\
        --mv-fqn "demo_qsr.prayansh.ecommerce_transactions_basic_sales_metrics_view" \\
        --ts-profile production --connection "APJ_DBX" --import-model

Notes:
  - The Metric View must already exist in Databricks.
  - The SQL warehouse must be on the Preview channel.
  - --import-model creates a real ThoughtSpot Model named SMOKE_{table}_MV and
    deletes it at the end (use --no-cleanup to leave it for inspection).
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML is required. Run: pip install PyYAML")
    sys.exit(1)

from _common import (
    SmokeTestResult,
    load_dbx_profile, get_dbx_warehouse_id,
    databricks_sql, dbx_sql_rows,
    skill_body,
)

REPO = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO / "agents" / "cli" / "ts-convert-from-databricks-mv"


# ---------------------------------------------------------------------------
# Offline: the SKILL.md text describes the update path
# ---------------------------------------------------------------------------

def _procedure() -> str:
    """The SKILL.md body without its frontmatter and its Changelog, whose rows record
    what earlier releases did (`--existing-guid` included)."""
    return skill_body(SKILL_DIR / "SKILL.md").split("\n## Changelog", 1)[0]


def _section(text: str, heading: str) -> str:
    """The text from a `### {heading}` line to the next `### ` or `## ` heading."""
    start = text.find(f"\n### {heading}")
    if start < 0:
        raise AssertionError(f"SKILL.md has no '### {heading}' heading")
    rest = text[start + 1:]
    ends = [i for i in (rest.find("\n### ", 1), rest.find("\n## ", 1)) if i > 0]
    return rest[:min(ends)] if ends else rest


def _check_step_3_5():
    sec = _section(_procedure(), "Step 3.5")
    assert "create or update" in sec.lower(), "Step 3.5 does not ask create or update"
    for mode in ("**b**", "**a**", "**c**"):
        assert mode in sec, f"Step 3.5 does not offer master mode {mode}"
    assert "default" in sec.lower(), "Step 3.5 does not name the default mode"
    assert "by name" in sec, "Step 3.5 does not say a Model is never matched by name"


def _check_merge_and_record():
    text = _procedure()
    merge = [ln for ln in text.splitlines() if ln.lstrip().startswith("ts semantic merge")]
    assert merge, "the update path never runs `ts semantic merge`"
    # The command itself: from the first line that starts with it, to the blank line after.
    block = text[text.find("\n" + merge[0]) + 1:].split("\n\n", 1)[0]
    for flag in ("--source databricks", "--mode {mode}", "--profile {profile}",
                 "--org {org}", "--output-dir ./merged"):
        assert flag in block, f"`ts semantic merge` is missing {flag}"
    assert "ts semantic record --next-base" in text, \
        "the update path never records with `ts semantic record --next-base`"
    assert "ts semantic record --proposed" in text, \
        "the create path never records with `ts semantic record --proposed`"
    assert (SKILL_DIR / "references" / "update-mode.md").is_file(), \
        "references/update-mode.md is missing"
    assert "references/update-mode.md" in text, "SKILL.md does not link update-mode.md"


def _check_update_import():
    text = _procedure()
    sec = _section(text, "Step 11")
    assert "--no-create-new" in sec, "Step 11's update import does not use --no-create-new"
    assert "./merged/merged.model.tml" in sec, "Step 11 does not import the merged Model"
    assert "--existing-guid" not in sec, "Step 11 still imports with --existing-guid"
    # The only mention left is the instruction NOT to pass it ("without `--existing-guid`").
    uses = text.count("--existing-guid") - text.count("without `--existing-guid`")
    assert uses == 0, \
        "SKILL.md still rebuilds with --existing-guid; an update merges instead"


def _check_update_backup():
    """PR #804 review, blocker 2: the update import overwrote the Model with no backup,
    no restore and no check that it was unchanged since the merge read it."""
    sec = _section(_procedure(), "Step 11")
    for needle in ('> "{work}/pre-import.json"', "ts semantic backup",
                   '--export "{work}/current.json" --fresh "{work}/pre-import.json"',
                   '--backup-dir "{work}/backups"', "Exit 3", "--policy ALL_OR_NONE",
                   "update-mode.md#undo-an-update-import"):
        assert needle in sec, f"Step 11's update path does not say {needle!r}"
    assert sec.index("ts semantic backup") < sec.index("ts tml import --file ./merged"), \
        "Step 11 imports before it re-checks and backs up the Model"
    undo = _reference("update-mode.md")
    assert "## Undo an update import" in undo, "update-mode.md says nothing on undoing an import"
    assert '--file "{backup model}" --no-create-new' in undo \
        and "ts semantic backup --export" in undo, \
        "update-mode.md does not give the restore commands"
    restore = undo.split("## Undo an update import", 1)[1].split("\n## ", 1)[0]
    # PR #804 re-review, item 2: the restore is an update import, with Step 11's guards
    for needle in ('> "{work}/pre-restore.json"', '--export "{work}/pre-restore.json"',
                   "cascade-preview", "ts tml lint --file", "--policy ALL_OR_NONE",
                   "never edit the backup", "#r1--"):
        assert needle in restore, f"update-mode.md's restore does not say {needle!r}"
    assert restore.index("pre-restore.json") < restore.index("ts tml import"), \
        "the restore imports before it backs up the Model it replaces"
    # PR #804 re-review 2, items 2 and 3: the restore's own backup goes to a folder of its
    # own, the file put back is the one Step 11 printed, and a re-check just before the
    # import catches an edit made during the previews
    for needle in ("`backup.model_tml`", "never pick one by its name",
                   '--export "{backup export}" --fresh "{work}/pre-restore.json"',
                   '--fresh "{work}/pre-restore-now.json"',
                   '--backup-dir "{work}/pre-restore"', "start the restore again from step 1"):
        assert needle in restore, f"update-mode.md's restore does not say {needle!r}"
    steps = restore.split("Step 4 marks", 1)[0]
    assert '--backup-dir "{work}/backups"' not in steps, \
        "the restore writes its own backup among Step 11's"
    assert "{guid}-{stamp}.model.tml\" --no-create-new" not in restore, \
        "the restore imports a backup named by pattern"
    assert steps.index('--fresh "{work}/pre-restore-now.json"') \
        < steps.index("ts tml import"), "the restore imports before its re-check"
    files_only = _procedure().split("#### 10U.6", 1)[1].split("\n### ", 1)[0]
    for needle in ("./merged/import-steps.md", "--fresh", "--policy ALL_OR_NONE",
                   "ts semantic record"):
        assert needle in files_only, f"the files-only exit does not say {needle!r}"
    assert "Step 11 — Update import backup" in _reference("console-templates.md"), \
        "console-templates.md has no template naming the backup"
    # PR #804 re-review 2, item 4: {work} may be a scratchpad, and the backup is the only
    # one an undo has, so Step 12 and both templates say where it is and to keep it
    report = _section(_procedure(), "Step 12")
    assert "only backup for an undo" in report and "somewhere durable" in report, \
        "Step 12 does not say the backup is the only one, or to move it out of a scratchpad"
    templates = _reference("console-templates.md")
    for heading in ("## Step 11 — Update import backup", "## Step 12 — Summary report template"):
        part = templates.split(heading, 1)[1].split("\n---", 1)[0]  # the template holds "## "
        assert "only backup for undoing this import" in part and "durable" in part, \
            f"console-templates.md's {heading[3:]!r} does not say to keep the backup"


def _check_stale_record_handled():
    """PR #804 review, blocker 3: an import without `ts semantic record` left the record
    behind the Model, and 11b said the next update merged two-way. It did not. The re-review
    moved the mark from the merge to the backup that runs just before every import."""
    text = _procedure()
    record = _section(text, "Step 11b")
    assert "two-way with a warning" in record, \
        "Step 11b does not say what a failed record does to the next update"
    assert "this machine only" in record, "Step 11b does not say the record is per machine"
    assert "**Warnings**" in _subsection(text, "10U.3 Show the report"), \
        "10U.3 does not say how to show the merge report's warnings"
    assert "--profile {profile} --org {org} --backup-dir" in _section(text, "Step 11"), \
        "Step 11's backup does not name the record it marks"
    base = _reference("update-mode.md")
    for needle in ('marks the record "import attempted"', "A marked record is never the base",
                   "The merge marks nothing", "Another machine is not detected"):
        assert needle in base, f"update-mode.md does not say {needle!r}"


def _check_instructions_carried():
    """PR #804 review, should-fix 4: mode a cleared Spotter instructions."""
    text = _reference("update-mode.md")
    assert "## Spotter instructions" in text, "update-mode.md does not say who owns them"
    assert "Spotter instructions and reference questions stay ThoughtSpot's in every mode" \
        in text, "update-mode.md does not say every mode keeps Spotter instructions"


def _check_mode_a_described():
    """PR #804 review, should-fix 5: four places said mode a removes ThoughtSpot's extras;
    it keeps parameters, the RLS bypass, the Spotter settings and reference questions."""
    assert "extras are removed" not in _procedure(), \
        "SKILL.md still says mode a removes ThoughtSpot's extras"
    text = _reference("update-mode.md")
    assert "extras are removed" not in text, "update-mode.md still says mode a removes extras"
    for needle in ("`properties.is_bypass_rls`", "parameters", "reference questions"):
        assert needle in text, f"update-mode.md does not say mode a keeps {needle}"
    # PR #804 re-review, item 5: say what mode a compares, not only a few things it keeps
    for needle in ("Mode a compares only what", "Every other column and Model property",
                   "`ITEM_PROPERTIES`"):
        assert needle in text, f"update-mode.md does not say {needle!r}"
    assert "values it cannot supply are cleared" not in text, \
        "update-mode.md still says mode a clears every value Databricks cannot supply"


def _subsection(text: str, heading: str) -> str:
    """The text from a `#### {heading}` line to the next `#### `, `### ` or `## ` heading."""
    start = text.find(f"\n#### {heading}")
    if start < 0:
        raise AssertionError(f"SKILL.md has no '#### {heading}' heading")
    rest = text[start + 1:]
    ends = [i for i in (rest.find("\n#### ", 1), rest.find("\n### ", 1),
                        rest.find("\n## ", 1)) if i > 0]
    return rest[:min(ends)] if ends else rest


def _reference(name: str) -> str:
    return (SKILL_DIR / "references" / name).read_text(encoding="utf-8")


def _check_dependency_check_fails_closed():
    """Fix round 1, Important 1 and 2: a removal counts as checked only on a PREVIEW;
    every other outcome keeps the item, and physical columns use the same preview."""
    sec = _subsection(_procedure(), "10U.4")
    assert "ts dependency cascade-preview {guid} --column" in sec, \
        "10U.4 does not preview the Model column with cascade-preview"
    assert "ts columns impact" not in sec and "unique_affected_objects" not in sec, \
        "10U.4 still reads ts columns impact, which counts the Table column's dependants"
    assert 'checked only on exit 0 with `"status": "PREVIEW"`' in sec, \
        "10U.4 does not count a removal as checked only on exit 0 with status PREVIEW"
    for outcome in ("BLOCKED", "REFUSED", "PREVIEW_FAILED", "NOT_AVAILABLE"):
        assert outcome in sec, f"10U.4 does not say what {outcome} means"
    assert "not checked" in sec.lower(), "10U.4 has no 'not checked' outcome"
    template = _reference("console-templates.md")
    assert "not checked" in template.lower(), \
        "the Step 10U console template has no 'not checked' line"


def _check_every_removal_checked():
    """Fix round 1, Important 3: a removal an override makes is checked too."""
    text = _procedure()
    rerun = _subsection(text, "10U.6")
    assert "10U.4" in rerun, "10U.6 does not run 10U.4 again after a rerun"
    gate = _section(text, "Step 11")
    assert "every removal" in gate.lower(), \
        "Step 11's update gate does not require every removal checked"


def _check_formula_column_override():
    """Fix round 1, Minor 1: an override on a formula_column row names no row (exit 1);
    keeping one means keeping its formula."""
    needle = "override on `formula:{id}`"
    assert needle in _subsection(_procedure(), "10U.4"), \
        "10U.4 does not say a formula_column: removal is kept through formula:{id}"
    assert needle in _reference("update-mode.md"), \
        "update-mode.md does not say a formula_column: removal is kept through formula:{id}"


def _check_yaml_entry_and_tables():
    """Fix round 1, Important 4 and Minor 6: a resync from files updates in place, and
    an update reuses the Model's Tables."""
    text = _procedure()
    files = _section(text, "Starting from Metric View YAML files")
    for step in ("Step 3.5", "Step 10U", "{org}"):
        assert step in files, f"the YAML-files entry does not run {step}"
    step7 = _section(text, "Step 7")
    assert "update path" in step7.lower() and "model_tables" in step7, \
        "Step 7 does not reuse the Tables the Model already uses on the update path"


_EXPORT = 'ts tml export {guid} --fqn --associated --parse --profile {profile} > "{work}/current.json"'


def _check_fresh_current_export():
    """Fix round 2, N1 and N2: the export that feeds the merge runs every time, just
    before it, so a detour's edits or edits made during Steps 4-9 are not undone."""
    text = _procedure()
    merge = _subsection(text, "10U.1")
    assert _EXPORT in merge, "10U.1 does not export the Model again before the merge"
    assert "every run of 10U.1" in merge, "10U.1's export is not unconditional"
    assert '--current "{work}/current.json"' in merge, \
        "the merge does not read the export 10U.1 just wrote"
    assert "equals `{guid}`" in merge, "10U.1 does not check the export's guid is {guid}"
    assert "may have landed" not in _section(text, "Step 9"), \
        "Step 9 still re-exports only if edits 'may have landed'"


def _check_per_view_current():
    """Fix round 2, N3: each view's export has its own path from Step 3.5 onward."""
    text = _procedure()
    assert _EXPORT in _section(text, "Step 3.5"), \
        "Step 3.5 does not export to the view's own {work}/current.json"
    files = _section(text, "Starting from Metric View YAML files")
    # The item that runs Step 3.5 must name the per-view path itself: it runs before the
    # item that puts each view's other files in <work>/<view>/.
    item = next((chunk for chunk in files.split("\n") if "run Step 3.5" in chunk), None)
    assert item is not None, "the YAML-files entry does not run Step 3.5"
    block = files[files.index(item):].split("\n4. ", 1)[0]
    assert "<work>/<view>/current.json" in block, \
        "the YAML-files entry's Step 3.5 item does not give each view its own current.json"
    bare = [ln for ln in text.splitlines()
            if "current.json" in ln and "{work}/current.json" not in ln
            and "<work>/<view>/current.json" not in ln]
    assert not bare, f"current.json without a per-view folder: {bare[0].strip()!r}"


def _check_detour_override():
    """Fix round 3, NB1: after /ts-dependency-manager removes an item in ThoughtSpot, its
    `take: proposed` override names no row of the rerun (modes b and c exit 1), so it is
    deleted first; the formula_column rule that keeps an override is scoped apart."""
    sec = _subsection(_procedure(), "10U.4")
    stop = sec[sec.index("**Stop on dependants.**"):].split("**Keep an item**", 1)[0]
    assert "delete that item's override from `./merged-overrides.json`" in stop, \
        "'Stop on dependants' does not delete the removed item's override before the rerun"
    assert "names no row" in stop, "'Stop on dependants' does not say why the override goes"
    keep = sec[sec.index("**Keep an item**"):].split("\n\n", 1)[0]
    assert "Do not drop that `formula:{id}` override" in keep, \
        "the keep-an-item rule is not scoped to the formula:{id} override"
    assert "Never drop that override" not in sec, \
        "10U.4 still says never to drop an override, unscoped"
    mode = _reference("update-mode.md")
    assert "delete that item's override" in mode, \
        "update-mode.md does not say to delete the override of an item removed in ThoughtSpot"


def _check_work_defined_first():
    """Fix round 3, NB2: {work} is defined and created before Step 3.5's first export."""
    sec = _section(_procedure(), "Step 3.5")
    export = sec.find(_EXPORT)
    assert export >= 0, "Step 3.5 has no export to {work}/current.json"
    define = sec.find("`{work}` is this Metric View's own working folder")
    assert 0 <= define < export, "Step 3.5 uses {work} before it defines it"
    mkdir = sec.find('mkdir -p "{work}"')
    assert 0 <= mkdir < export, "Step 3.5 does not create {work} before the export"


def _check_tables_matched_by_location():
    """PR #804 review, blocker 1: a source table that moved under the same name kept its
    old Table. Step 7 matches on db, schema and db_table; the plan shows each location."""
    step7 = _section(_procedure(), "Step 7")
    for needle in ("`db`, `schema`", "`db_table`", "never by name alone",
                   "update-mode.md#a-source-table-that-moved"):
        assert needle in step7, f"Step 7's update rule does not say {needle!r}"
    # PR #804 re-review, item 3: Step 8A matched by name and could reuse the old Table
    step8a = _section(_procedure(), "Step 8A")
    for needle in ("**Update path:**", "is no match, as in Step 7", "go to Step 8B"):
        assert needle in step8a, f"Step 8A's update rule does not say {needle!r}"
    template = _reference("console-templates.md")
    assert "{TABLE_NAME} ({db}.{schema})" in template, \
        "the Step 8A plan line does not show each Table's db.schema"
    moved = _reference("update-mode.md")
    assert "## A source table that moved" in moved, \
        "update-mode.md does not say what the merge does with a moved table"
    # PR #804 re-review, item 4 (W11), and re-review 2, item 1: security stays on the old
    # Table, and the export never shows column security rules or column-level sharing, so
    # every fqn row fails closed, whatever the export shows
    section = moved.split("## A source table that moved", 1)[1].split("\n## ", 1)[0]
    # PR #804 re-review 3: CSR is read, and a failed read is unknown, never none;
    # column-level sharing has no reliable read (`ts share status --columns` lists grants,
    # and prints [] with exit 0 when it cannot read them), so it is the user's word, and
    # take proposed waits on every unknown or unsure answer; an unknown CSR read only
    # gives way to the user's confirmation, recorded as their word (PR #804 re-review 4)
    for needle in ("no mode takes the new Table by default, whatever the export shows",
                   "This holds for a SQL View too", "an override on each run",
                   "### Check the old Table before take proposed",
                   "ts security column-rules get {old Table guid} --profile {profile}",
                   "| Non-zero exit | Unknown, never \"none\"",
                   "| Exit 0, no row for the old Table | None, only when the export",
                   "`ts share status --columns` is no evidence",
                   "the user says whether the old Table uses it: Y, N or unsure",
                   "every RLS rule, column security rule and column grant",
                   "When CSR is unknown, the user may confirm instead",
                   "Record that as the user's word, never as a read",
                   "Never take it while RLS is unknown, CSR is unknown and not confirmed "
                   "by the user, or the user is unsure"):
        assert needle in section, \
            f"update-mode.md's moved-table section does not say {needle!r}"
    assert "ts share status {old Table guid}" not in section, \
        "update-mode.md still reads column-level sharing with ts share status"
    step = _procedure()
    report = step[step.find("#### 10U.3"):step.find("#### 10U.4")]
    for needle in ("Before writing `take: proposed`",
                   "update-mode.md#check-the-old-table-before-take-proposed",
                   "ts security column-rules get {old Table guid} --profile {profile}",
                   "a CSR read\n  that fails (non-zero exit) is unknown, never \"none\"",
                   "Do not use\n  `ts share status --columns` as evidence",
                   "(Y / N / unsure)",
                   "CSR unknown: the user confirms the old Table has\n    no rules or each "
                   "is recreated, recorded as their word",
                   "Never write `take: proposed` while RLS is unknown",
                   "what was read from ThoughtSpot, and\n  what is the user's word",
                   "is an error (exit 3) until an override"):
        assert needle in report, f"10U.3's moved-table bullet does not say {needle!r}"
    assert "ts share status {old Table guid}" not in report, \
        "10U.3 still reads column-level sharing with ts share status"
    # PR #804 re-review 3, item 2: take current on a SQL View keeps the old query, so the
    # row compares the two queries and says what take current keeps
    for needle in ("`take: current` keeps the old one, and with it the old query",
                   "could not be compared, never \"the same\"", "`--proposed-tables`",
                   "it is not the routine choice for a SQL View whose query changed"):
        assert needle in section, \
            f"update-mode.md's moved-table section does not say {needle!r}"
    merge_step = step[step.find("#### 10U.1"):step.find("#### 10U.2")]
    assert '--proposed-tables "{work}/proposed-tables.json"' in merge_step, \
        "10U.1 does not pass Step 5T's new SQL View to the merge"
    for needle in ("Its `why` says what `take: current` keeps",
                   "SQL View whose queries differ** keeps the old query",
                   "do not offer it as the\n  routine choice"):
        assert needle in report, f"10U.3 does not say {needle!r}"
    template = _reference("console-templates.md")
    for needle in ("Read from ThoughtSpot:", "The user's word, not read from ThoughtSpot:",
                   "UNKNOWN: could not read", "take current keeps:",
                   "take current keeps the old query"):
        assert needle in template, f"the Step 10U template does not say {needle!r}"
    assert "from ts share status" not in template, \
        "the Step 10U template still reads column grants with ts share status"
    exits = step[step.find("#### 10U.2"):step.find("#### 10U.3")]
    assert "`table:{key}` `fqn` row with no override" in exits, \
        "10U.2's exit-3 row does not list an undecided fqn row"


def run_offline_checks(r: SmokeTestResult) -> None:
    r.step("SKILL.md: Step 3.5 asks create or update, and the master mode",
           _check_step_3_5)
    r.step("SKILL.md: update path runs ts semantic merge and ts semantic record",
           _check_merge_and_record)
    r.step("SKILL.md: update import uses --no-create-new, not --existing-guid",
           _check_update_import)
    r.step("SKILL.md: the update import is re-checked and backed up first",
           _check_update_backup)
    r.step("SKILL.md + update-mode.md: an import without a record makes the next merge two-way",
           _check_stale_record_handled)
    r.step("update-mode.md: every mode keeps ThoughtSpot's Spotter instructions",
           _check_instructions_carried)
    r.step("SKILL.md + update-mode.md: mode a is described as what it keeps and removes",
           _check_mode_a_described)
    r.step("SKILL.md: a removal counts as checked only on a cascade-preview PREVIEW",
           _check_dependency_check_fails_closed)
    r.step("SKILL.md: every removal is checked, overrides included, before import",
           _check_every_removal_checked)
    r.step("SKILL.md + update-mode.md: a formula_column removal is kept via formula:{id}",
           _check_formula_column_override)
    r.step("SKILL.md: the YAML-files entry updates in place; Step 7 reuses the Model's Tables",
           _check_yaml_entry_and_tables)
    r.step("SKILL.md: 10U.1 exports the Model again before every merge",
           _check_fresh_current_export)
    r.step("SKILL.md: each view's current.json has its own folder",
           _check_per_view_current)
    r.step("SKILL.md + update-mode.md: a detour deletes the removed item's override",
           _check_detour_override)
    r.step("SKILL.md: Step 3.5 defines and creates {work} before the first export",
           _check_work_defined_first)
    r.step("SKILL.md: Step 7 matches the Model's Tables on db, schema and db_table",
           _check_tables_matched_by_location)


def _parse_mv_yaml(dbx_profile: str, mv_fqn: str) -> tuple[str, dict]:
    """Fetch and parse the Metric View YAML definition.

    Returns (raw_view_text, parsed_dict). raw_view_text is what gets written
    to mv.yaml and fed to `ts databricks parse-mv`; parsed_dict is kept only
    as a fail-fast PyYAML sanity check (unchanged from the pre-pipeline
    version of this step) — the CLI does the real structural parsing.
    """
    data = databricks_sql(dbx_profile, f"DESCRIBE TABLE EXTENDED {mv_fqn}")
    rows = data.get("result", {}).get("data_array", [])

    view_text = None
    mv_type = None
    for row in rows:
        if row[0] == "View Text":
            view_text = row[1]
        if row[0] == "Type":
            mv_type = row[1]

    if mv_type != "METRIC_VIEW":
        raise RuntimeError(f"Expected Type=METRIC_VIEW, got {mv_type}")
    if not view_text:
        raise RuntimeError("No View Text found in DESCRIBE output")

    return view_text, yaml.safe_load(view_text)


# ---------------------------------------------------------------------------
# `ts` CLI subprocess helper (BL-097: stdin is ALWAYS provided explicitly —
# `ts tml import`'s stdin-piped-content probe hangs forever on an open,
# non-TTY stdin that never receives data; every invocation here supplies
# stdin, even "" for commands with no payload, so no call can block).
# ---------------------------------------------------------------------------

def _run_ts(args: list[str], stdin_text: str | None = None) -> subprocess.CompletedProcess:
    """Run a `ts` CLI command through a login shell (so ~/.zshenv is sourced)."""
    return subprocess.run(
        ["bash", "-c", "source ~/.zshenv && " + " ".join(shlex.quote(a) for a in args)],
        input=stdin_text if stdin_text is not None else "",
        capture_output=True, text=True, timeout=120)


def _run_ts_json(args: list[str], stdin_text: str | None = None):
    """Run a `ts` CLI command and parse its stdout as JSON. Raises on non-zero exit."""
    result = _run_ts(args, stdin_text)
    if result.returncode != 0:
        raise RuntimeError(
            f"{' '.join(args)} failed (exit {result.returncode}):\n{result.stderr.strip()}"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{' '.join(args)} returned non-JSON output:\n{result.stdout[:300]}"
        ) from exc


# ---------------------------------------------------------------------------
# Pipeline steps: parse-mv -> tables.json -> translate-formulas -> build-model
# ---------------------------------------------------------------------------

def _run_offline_step(cmd: list[str], out_path: Path, label: str) -> dict:
    """Run an offline `ts databricks` transform (parse-mv / translate-formulas)
    and load its --output JSON file. Raises on non-zero exit (stderr carries
    the human-readable diagnostics, including any UNSUPPORTED/SKIPPED list)."""
    result = _run_ts(cmd)
    if result.returncode != 0:
        raise RuntimeError(f"{label} failed (exit {result.returncode}):\n{result.stderr.strip()}")
    return json.loads(out_path.read_text())


def _flatten_join_aliases(joins: list) -> list[tuple[str, dict]]:
    """Pre-order walk of the parsed joins tree -> (alias_path, join_node) pairs.

    Mirrors ts_cli.databricks.mv_build_model.flatten_join_aliases: alias_path
    is dot-joined from the root; the parent of a top-level join is "source".
    """
    out: list[tuple[str, dict]] = []

    def walk(nodes: list, parent_path: str) -> None:
        for j in nodes:
            path = j["alias"] if parent_path == "source" else f"{parent_path}.{j['alias']}"
            out.append((path, j))
            walk(j.get("joins") or [], path)

    walk(joins or [], "source")
    return out


def _build_tables_map(parsed: dict) -> dict:
    """Derive {alias: TABLE_NAME} from parsed source/joins 3-part FQNs.

    Fails loud when any source (the top-level source or any join) lacks a
    3-part `parts` list — a SQL-query source or a 1/2-part FQN can't be
    turned into a bare ThoughtSpot table name offline.
    """
    def table_name(alias_path: str, source: dict | None) -> str:
        parts = (source or {}).get("parts")
        if not parts or len(parts) != 3:
            raise RuntimeError(
                f"source for '{alias_path}' has no 3-part catalog.schema.table "
                f"FQN (parts={parts!r}) — cannot derive a ThoughtSpot table name "
                "offline; resolve manually and edit tables.json"
            )
        return parts[-1].upper()

    tables = {"source": table_name("source", parsed.get("source"))}
    for alias_path, node in _flatten_join_aliases(parsed.get("joins") or []):
        tables[alias_path] = table_name(alias_path, node.get("source"))
    return tables


def _run_build_model(cmd: list[str]) -> dict:
    """Run `ts databricks build-model` and return its summary JSON.

    The summary is printed to stdout on both success AND failure (lint/
    invariant findings, or a failed import) — so parse stdout regardless of
    exit code, then raise on any non-empty finding list.
    """
    result = _run_ts(cmd)
    try:
        summary = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"ts databricks build-model returned non-JSON stdout "
            f"(exit {result.returncode}):\n{result.stdout[:300]}\n"
            f"stderr:\n{result.stderr.strip()[-500:]}"
        ) from exc
    if summary.get("invariant_findings"):
        raise RuntimeError(f"invariant_findings non-empty: {summary['invariant_findings']}")
    if summary.get("lint_findings"):
        raise RuntimeError(f"lint_findings non-empty: {summary['lint_findings']}")
    return summary


# ---------------------------------------------------------------------------
# Optional live-import leg (--import-model)
# ---------------------------------------------------------------------------

def _resolve_table_guids(
    r: SmokeTestResult, ts_profile: str, connection: str, tables: dict,
) -> dict | None:
    """Search ThoughtSpot for each table alias's real Table object GUID.

    Connection-scoped: filters exact-name matches to those whose
    ``metadata_header.dataSourceName`` equals `connection` (live finding,
    BL-063 PR4, 2026-07-10, se-thoughtspot — DM_ORDER_DETAIL had 3 exact-name
    matches across connections (Power, APJ_BIRD, DBX_CONNECTION); an unscoped
    lookup failed "ambiguous" even though exactly one match was on the
    requested connection — same pattern as `_find_guid_by_name` in
    ts_cli/commands/tables.py; see .claude/rules/ts-cli.md). Ambiguity is
    only raised for >1 match AFTER connection scoping — a genuine duplicate
    on one connection is still an error.

    Fails naming Step 8B (`ts tables create`) as the manual precondition —
    this smoke test does NOT create tables, only verifies they already exist.
    """
    guids: dict[str, str] = {}
    for alias, table_name in tables.items():
        def _search(table_name=table_name):
            results = _run_ts_json(
                ["ts", "metadata", "search", "--profile", ts_profile,
                 "--subtype", "ONE_TO_ONE_LOGICAL", "--name", f"%{table_name}%"])
            exact = [x for x in results
                     if (x.get("metadata_name") or "").upper() == table_name.upper()]
            scoped = [x for x in exact
                      if (x.get("metadata_header") or {}).get("dataSourceName")
                      == connection]
            if not scoped:
                raise RuntimeError(
                    f"Table '{table_name}' not found on connection "
                    f"'{connection}' in ThoughtSpot (subtype ONE_TO_ONE_LOGICAL; "
                    f"{len(exact)} exact-name match(es) found on other "
                    "connection(s)). This smoke test does NOT create tables "
                    "— run Step 8B (`ts tables create`) in "
                    "ts-convert-from-databricks-mv/SKILL.md first, then re-run "
                    "with --import-model."
                )
            if len(scoped) > 1:
                raise RuntimeError(
                    f"Table '{table_name}' is ambiguous on connection "
                    f"'{connection}' — {len(scoped)} exact-name matches found. "
                    "Disambiguate manually (see Step 8A) before running "
                    "--import-model."
                )
            return scoped[0]["metadata_id"]

        ok, guid = r.step(
            f"Resolve ThoughtSpot table GUID for '{table_name}' (alias '{alias}') "
            f"on connection '{connection}'",
            _search)
        if not ok:
            return None
        guids[alias] = guid
    return guids


def _run_import_leg(
    r: SmokeTestResult, args: argparse.Namespace, tables: dict,
    parsed_path: Path, translated_path: Path, tmp_path: Path, model_name: str,
) -> None:
    """Resolve real table GUIDs, import the model, verify, and clean up.

    Cleanup always runs once a model has been imported — even if an earlier
    verification step in this leg failed — so no SMOKE_* object is ever left
    behind. A cleanup failure is itself a smoke-test failure.
    """
    guids = _resolve_table_guids(r, args.ts_profile, args.connection, tables)
    if guids is None:
        return

    enriched_tables = {alias: {"name": name, "fqn": guids[alias]}
                       for alias, name in tables.items()}
    enriched_path = tmp_path / "tables.import.json"
    enriched_path.write_text(json.dumps(enriched_tables, indent=2))

    out_import_dir = tmp_path / "out_import"

    def _import_step():
        summary = _run_build_model(
            ["ts", "databricks", "build-model",
             "--parsed", str(parsed_path), "--translated", str(translated_path),
             "--tables", str(enriched_path), "--connection", args.connection,
             "--model-name", model_name, "--output-dir", str(out_import_dir),
             "--profile", args.ts_profile])
        if summary.get("import_status") != "imported" or not summary.get("model_guid"):
            raise RuntimeError(
                f"import did not succeed: import_status="
                f"{summary.get('import_status')!r} error={summary.get('import_error')!r}"
            )
        return summary

    ok, import_summary = r.step(
        f"ts databricks build-model --profile {args.ts_profile} -> import '{model_name}'",
        _import_step)
    if not ok:
        # The import step can fail AFTER a model was actually created in
        # ThoughtSpot — e.g. a PARTIAL import that created the object but
        # whose GUID extraction failed, so we have no model_guid to target
        # a direct delete. Do a best-effort name-scoped sweep so no SMOKE_*
        # object is left behind. This must not clear the import failure
        # already recorded in r.failures above.
        if args.no_cleanup:
            r.info(f"Skipping cleanup sweep (--no-cleanup). Model name: {model_name}")
        else:
            def _cleanup_sweep():
                results = _run_ts_json(
                    ["ts", "metadata", "search", "--profile", args.ts_profile,
                     "--name", f"%{model_name}%"])
                exact = [x for x in results
                         if (x.get("metadata_name") or "").upper() == model_name.upper()]
                if not exact:
                    r.info(f"No leaked '{model_name}' object found in metadata search")
                    return
                for item in exact:
                    guid = item["metadata_id"]
                    _run_ts_json(
                        ["ts", "metadata", "delete", guid, "--profile", args.ts_profile])
                    r.info(f"Deleted leaked model '{model_name}' (GUID {guid})")

            r.step("cleanup sweep (import failed)", _cleanup_sweep)
        return

    model_guid = import_summary["model_guid"]
    r.info(f"Imported model GUID: {model_guid}")
    expected_cols = (len(import_summary["columns"]["attributes"])
                      + len(import_summary["columns"]["measures"]))

    try:
        def _verify_search():
            results = _run_ts_json(
                ["ts", "metadata", "search", "--profile", args.ts_profile,
                 "--name", f"%{model_name}%"])
            found = [x for x in results if x.get("metadata_id") == model_guid]
            if not found:
                raise RuntimeError(
                    f"Model GUID {model_guid} not found via metadata search "
                    f"for '{model_name}'"
                )

        r.step(f"Verify '{model_name}' appears in metadata search", _verify_search)

        def _verify_export():
            items = _run_ts_json(
                ["ts", "tml", "export", model_guid, "--profile", args.ts_profile, "--parse"])
            items = items if isinstance(items, list) else [items]
            model_item = next((it for it in items if it.get("type") == "model"), None)
            if model_item is None:
                raise RuntimeError(f"No model TML found in export result for {model_guid}")
            cols = model_item["tml"]["model"].get("columns", [])
            if len(cols) != expected_cols:
                raise RuntimeError(
                    f"Column count mismatch: export has {len(cols)}, "
                    f"build-model summary expects {expected_cols} "
                    f"({len(import_summary['columns']['attributes'])} attribute(s) + "
                    f"{len(import_summary['columns']['measures'])} measure(s))"
                )
            return len(cols)

        ok, col_count = r.step(
            f"Verify exported column count == summary ({expected_cols})", _verify_export)
        if ok:
            r.info(f"Exported model has {col_count} column(s)")
    finally:
        if args.no_cleanup:
            r.info(f"Skipping cleanup (--no-cleanup). Model GUID: {model_guid}")
        else:
            def _cleanup():
                _run_ts_json(
                    ["ts", "metadata", "delete", model_guid, "--profile", args.ts_profile])
                r.info(f"Deleted model GUID: {model_guid}")

            r.step(f"Cleanup: delete '{model_name}' (GUID {model_guid})", _cleanup)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dbx-profile", default=None,
                        help="Databricks profile name from ~/.claude/databricks-profiles.json "
                             "(with --mv-fqn: run the live leg)")
    parser.add_argument("--mv-fqn", default=None,
                        help="Fully qualified Metric View name (catalog.schema.view)")
    parser.add_argument("--ts-profile", default=None,
                        help="ThoughtSpot profile name — required with --import-model")
    parser.add_argument("--connection", default=None,
                        help="ThoughtSpot connection display name — required with "
                             "--import-model (the files-only pipeline leg uses a "
                             "placeholder instead)")
    parser.add_argument("--import-model", action="store_true",
                        help="Also resolve real ThoughtSpot table GUIDs, import the "
                             "model live, verify it, and clean up (requires "
                             "--ts-profile and --connection)")
    parser.add_argument("--no-cleanup", action="store_true",
                        help="Skip deleting the imported model (--import-model leg only)")
    args = parser.parse_args()

    if args.import_model and (not args.ts_profile or not args.connection):
        parser.error("--import-model requires --ts-profile and --connection")
    if (args.dbx_profile is None) != (args.mv_fqn is None):
        parser.error("--dbx-profile and --mv-fqn go together: give both, or neither")

    r = SmokeTestResult()
    print(f"\nSmoke test: ts-convert-from-databricks-mv")
    print("  -- Offline: SKILL.md update path --")
    run_offline_checks(r)
    if args.dbx_profile is None:
        print("  (live leg skipped: give --dbx-profile and --mv-fqn to run it)")
        return r.summary()
    print(f"  MV: {args.mv_fqn}")
    print()

    # Step 1: Databricks auth
    ok, profile = r.step("Load Databricks profile",
                         load_dbx_profile, args.dbx_profile)
    if not ok:
        return r.summary()

    ok, wh_id = r.step("Extract warehouse ID",
                        get_dbx_warehouse_id, profile)
    if not ok:
        return r.summary()
    r.info(f"Warehouse ID: {wh_id}")

    # Step 2: Test SQL connectivity
    ok, _ = r.step("Test SQL connectivity (SELECT 1)",
                    databricks_sql, args.dbx_profile, "SELECT 1 AS test")
    if not ok:
        return r.summary()

    # Step 3: List Metric Views
    parts = args.mv_fqn.split(".")
    catalog = parts[0] if len(parts) >= 3 else ""

    def list_mvs():
        rows = dbx_sql_rows(
            args.dbx_profile,
            f"SELECT table_catalog, table_schema, table_name "
            f"FROM system.information_schema.tables "
            f"WHERE table_type = 'METRIC_VIEW' AND table_catalog = '{catalog}'"
        )
        if not rows:
            raise RuntimeError(f"No Metric Views found in catalog '{catalog}'")
        return rows

    ok, mv_list = r.step(f"List Metric Views in '{catalog}'", list_mvs)
    if ok:
        r.info(f"Found {len(mv_list)} Metric View(s)")

    # Step 4: Fetch and parse MV definition (raw YAML text + PyYAML sanity check)
    ok, fetched = r.step("Fetch and parse MV YAML",
                         _parse_mv_yaml, args.dbx_profile, args.mv_fqn)
    if not ok:
        return r.summary()
    view_text, mv_def = fetched
    r.info(f"Version: {mv_def.get('version')}")

    # Steps 5+: the CLI pipeline (parse-mv -> tables.json -> translate-formulas
    # -> build-model), run inside a temp working directory.
    with tempfile.TemporaryDirectory(prefix="smoke_ts_from_databricks_") as tmp:
        tmp_path = Path(tmp)
        mv_yaml_path = tmp_path / "mv.yaml"
        mv_yaml_path.write_text(view_text)

        parsed_path = tmp_path / "parsed.json"

        def _parse_mv_step():
            parsed = _run_offline_step(
                ["ts", "databricks", "parse-mv", str(mv_yaml_path),
                 "--output", str(parsed_path)],
                parsed_path, "ts databricks parse-mv")
            if parsed.get("unsupported"):
                raise RuntimeError(
                    f"{len(parsed['unsupported'])} unsupported construct(s): "
                    f"{json.dumps(parsed['unsupported'])[:500]}"
                )
            return parsed

        ok, parsed = r.step("ts databricks parse-mv", _parse_mv_step)
        if not ok:
            return r.summary()
        r.info(
            f"Parsed MV v{parsed.get('version')}: {len(parsed['dimensions'])} "
            f"dimension(s), {len(parsed['measures'])} measure(s), "
            f"{len(parsed['joins'])} top-level join(s)"
        )

        tables_path = tmp_path / "tables.json"

        def _tables_step():
            tables = _build_tables_map(parsed)
            tables_path.write_text(json.dumps(tables, indent=2))
            return tables

        ok, tables = r.step("Derive tables.json from parsed source/joins", _tables_step)
        if not ok:
            return r.summary()
        r.info(f"tables.json: {json.dumps(tables)}")

        translated_path = tmp_path / "translated.json"

        def _translate_step():
            return _run_offline_step(
                ["ts", "databricks", "translate-formulas",
                 "--input", str(parsed_path), "--tables", str(tables_path),
                 "--output", str(translated_path)],
                translated_path, "ts databricks translate-formulas")

        ok, translated = r.step("ts databricks translate-formulas", _translate_step)
        if not ok:
            return r.summary()
        stats = translated.get("stats", {})
        r.info(
            f"Translated {stats.get('translated')}/{stats.get('total')} "
            f"({stats.get('skipped')} skipped)"
        )
        if translated.get("skipped"):
            r.info(f"Skipped: {json.dumps(translated['skipped'])[:300]}")

        source_table = tables["source"]
        model_name = f"SMOKE_{source_table}_MV"
        out_files_dir = tmp_path / "out_files"

        def _build_files_step():
            summary = _run_build_model(
                ["ts", "databricks", "build-model",
                 "--parsed", str(parsed_path), "--translated", str(translated_path),
                 "--tables", str(tables_path), "--connection", "SMOKE_PLACEHOLDER",
                 "--model-name", model_name, "--output-dir", str(out_files_dir)])
            model_file = Path(summary["model_file"])
            if not model_file.exists():
                raise RuntimeError(f"model file not written: {model_file}")
            return summary

        ok, files_summary = r.step(
            f"ts databricks build-model (files only) -> {model_name}", _build_files_step)
        if ok:
            n_attrs = len(files_summary["columns"]["attributes"])
            n_meas = len(files_summary["columns"]["measures"])
            r.info(
                f"Model TML: {n_attrs} attribute(s), {n_meas} measure(s), "
                f"{files_summary['formula_count']} formula(s) -> "
                f"{files_summary['model_file']}"
            )

        # Step 8 (optional): live import leg. Gated on the files-only build
        # succeeding first — it is the canary that the assembled TML is
        # structurally sound before attempting a real import.
        if ok and args.import_model:
            print()
            print("  -- Live import leg (--import-model) --")
            _run_import_leg(r, args, tables, parsed_path, translated_path,
                            tmp_path, model_name)

    return r.summary()


if __name__ == "__main__":
    sys.exit(main())
