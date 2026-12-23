# Console and Report Templates — Steps 8A, 10, 10U, 10-FILE, 12

The text SKILL.md prints at these steps:

- **Step 8A:** discover and verify existing ThoughtSpot Table objects.
- **Step 10:** review checkpoint.
- **Step 10U:** update merge, the Step 10 variant for an update.
- **Step 10-FILE:** output TML files (file-only mode).
- **Step 12:** produce the summary report.

SKILL.md keeps the spine: what feeds each field, when to show it, and what each answer does.
This file is what gets printed.

---

## Step 8A — Table plan confirmation console template

```
Table Plan:
  ✓  {TABLE_NAME} ({db}.{schema})  — found (GUID: {guid}) — all {n} columns present → use as-is
  ⚠  {TABLE_NAME} ({db}.{schema})  — found (GUID: {guid}) — missing {n} columns: {COL_A}, {COL_B} → update
  ✗  {TABLE_NAME} ({catalog}.{schema})  — not found in ThoughtSpot → create new

Actions to be taken:
  • Update {TABLE_NAME}: add {n} missing columns
  • Create {TABLE_NAME}: {n} columns from Databricks schema

No changes have been made yet. Proceed? (yes/no):
```

`{db}.{schema}` is the found Table TML's own `db` and `schema`, so a Table at another
location than the Metric View's source shows before anything is built.

---

## Step 10 — Review checkpoint console template

```
Model to import: {view_name}
Source: {catalog}.{schema}.{view_name} (Databricks Metric View v{version})
Filter: {parsed.json "filter" expr if summary filter_applied else "none"}

Tables:
  ✓ {tables[].name} (fqn: {tables[].fqn}) — alias: {tables[].alias}

Columns ({n} total):
  ATTRIBUTE: {columns.attributes}
  MEASURE:   {columns.measures}
  Formulas:  {formula_count} formula(s)

Formula translations:
  ✓ {name}: {mv expr from parsed.json} → {ts_expr}     # translated[]
  ⚠ {name}: OMITTED — {reason}                          # skipped[]

Window measures (review required):
  ⚠ WINDOW {name}: {ts_expr}
    Assumption: {annotation.detail}

If any window measures exist, display this warning:

  ⚠ Window measures assume daily grain (one row per day for trailing/rolling).
    Verify that the source data matches this assumption — if the table has
    multiple rows per day, moving_sum/moving_average will over-count.

Spotter (AI search): enabled / disabled

Proceed with import?
  yes  — import to ThoughtSpot
  no   — cancel
  file — write TML files without importing (for environments where you lack
          DATAMANAGEMENT access, or to review the TML before committing)
```

---

## Step 10U — Update merge review

The Step 10 variant for the update path. The merge report's own layout is in
[update-mode.md](update-mode.md) "The merge report"; print it as `ts semantic merge`
wrote it to stderr, between the header and the prompt.

```
Update to import: {model_name} ({guid})
Source: {catalog}.{schema}.{view_name} (Databricks Metric View v{version})
Mode: {mode}   Base: {"last sync recorded" if has_base else "none: two-way merge"}
{for each warnings entry: "⚠ " + entry}
Summary: {summary.needs_decision} need a decision, {summary.changes} change(s),
         {summary.removals} removal(s), {summary.errors} error(s)

{console report from ts semantic merge}

If has_base is false and mode is b:
  ⚠ No record of the last sync, so each difference reads "unknown origin".
    Databricks' value replaces each ThoughtSpot edit listed above.
    Rerun with mode c to keep those values.

If has_base is false and an item row reads "not in ThoughtSpot":
  ⚠ It comes back in every mode, mode c included. It may be new in the Metric
    View, or deleted in ThoughtSpot on purpose. To keep it out, override it:
      {item key} item current

For each table:{key} fqn row (an error until an override decides it, Step 10U.3):
  ⚠ {name}: keeps the old Table {current}; the build names {proposed}
    What changes:        {the row's why: its opening, which compares the two Table
                          objects (for two SQL Views, their queries)}
    take current keeps:  {the row's why: its last sentence, "Take current keeps …"}
    {two SQL Views whose queries differ:
     "⚠ take current keeps the old query: the Model's numbers stay as they were,
        not as the Metric View now defines them"}
    Read from ThoughtSpot:
      RLS rules (the export):  {"yes: {rule names}" | "none in its TML" |
                                "UNKNOWN: the export lacks its TML"}
      Column security rules:   {"none" | "{column} → [{groups}]" per row |
                                "UNKNOWN: could not read ({stderr line})"}
    The user's word, not read from ThoughtSpot:
      Column security rules:   {"no rules" | "recreated on the new Table" |
                                "not confirmed"}          # only when the read is UNKNOWN
      Column-level sharing:    {"N" | "Y, recreated on the new Table" |
                                "Y, not recreated yet" | "unsure"}
    Recreate each on the new Table first, then: {item key} fqn proposed
    Or keep the old Table:                      {item key} fqn current
    Not proposed while RLS reads UNKNOWN, or a line reads not confirmed,
    unsure or not recreated yet: the row stays undecided and the merge stops (exit 3).

Formula expressions (R1, approve each):
  {item name}: current {current} → result {result}
    Difference: {one line}

Formulas skipped at translate time:
  ⚠ {name}: OMITTED — {reason}                          # translated.json skipped[]

Removals and their dependants (Step 10U.4):
  ✓ {item key}: checked, no dependants
  ✗ {item key}: {n} dependant(s): {names}. Not removed until resolved.
  ⚠ {item key}: not checked ({status or stderr line}). Kept with take: current.
  ⚠ {join key}: not checked (no check exists for a join). An Answer that used
    the join's path can fail after import. Keep it with take: current, or accept.

Mode a only, before --confirm-clear:
  ⚠ Confirming clears {len(pending_clears)} value(s) Databricks does not supply,
    including any table scope on the Metric View filter (the filter then applies
    to every query). Override a row with take: current to keep it.

Override a row:  {item key} {property} current|proposed
Confirm clears:  confirm   (mode a only)
Done:            done      — import the merged Model
Files only:      file      — import nothing; ./merged/import-steps.md says how to import later
```

---

## Step 11 — Update import backup

Update path only, after `ts semantic backup` (Step 11, update path, step 4). On exit 0:

```
Backup before import: {model_name} ({guid})
  Checked:  unchanged in ThoughtSpot since the merge read it
  Model:    {backup.model_tml}
  Export:   {backup.export}
  Record:   {"marked import attempted, until Step 11b records the sync" if record.marked else "none to mark"}
  Keep:     these two files are the only backup for undoing this import{"; {work} is a
            session scratchpad, which can be cleared: move them somewhere durable" if {work} is the scratchpad}
  To undo the import: update-mode.md "Undo an update import" (export and compare, check
            each removal, lint, re-check and back up, then import the Model file above)
```

On exit 3:

```
⚠ {model_name} changed in ThoughtSpot after the merge read it:
    {each entry of differences}{", and {more} more" if more}
  Nothing imported. Exporting it again and merging again (10U.1).
```

---

## Step 10-FILE — File-only mode report template

```
TML files written:
  {model_name}.model.tml    — ThoughtSpot Model TML
  {table_name}.table.tml   — ThoughtSpot Table TML (if new tables were needed)

To import to ThoughtSpot when you have access:

  1. Package all .tml files into a zip:
       zip {model_name}_tml.zip *.tml

  2. In ThoughtSpot: Data → TML Import → upload the zip
     (table TMLs will import first, then the model)

  3. Or import via CLI:
       ts tml import --file {model_name}.model.tml --policy ALL_OR_NONE --profile {profile}

  Note: On first import, omit `guid` from the TML (already omitted here). ThoughtSpot
  will assign a GUID — save it from the import response if you need to update the model later.
```

---

## Step 12 — Summary report template

```
## Model Import Complete

**Model:** {view_name}
**GUID:** {created_guid}
**ThoughtSpot URL:** {base_url}/#/model/{created_guid}
**Source:** {catalog}.{schema}.{view_name} (Databricks Metric View v{version})
**Filter:** {filter_expr or "none"}
**Backup:** {Step 11's backup.model_tml and backup.export on the update path; "none" on the create path}
{update path only: "These two files are the only backup for undoing this import (update-mode.md,
 "Undo an update import")." When {work} is the scratchpad, add: "They are in a session scratchpad,
 which can be cleared: move both somewhere durable now."}

### Columns Imported ({n})
| Display Name | Type | Source |
|---|---|---|
| {name} | ATTRIBUTE | {TABLE}::{COL} |
| {name} | MEASURE ({agg}) | {TABLE}::{COL} |
| {name} | MEASURE (formula) | translated from SQL |
| ... | ... | ... |

### Formula Translation Log
| Column | Original Databricks SQL | Status | ThoughtSpot Formula |
|---|---|---|---|
| {name} | `{expr}` | ✓ Translated | `{ts_formula}` |
| {name} | `{expr}` | ⚠ Omitted | {reason} |

### Not Mapped
- Global filter: "{filter_expr}" — noted in model description, not enforced as a ThoughtSpot filter
- MV `version` field — metadata only, not stored in ThoughtSpot

### Numbers verified (Step 11c)
**Status:** {status} — {shapes} shapes, {non_null_cells} cells with a value, {mismatches} mismatches
**Search filter:** {search_filter.label} ({search_filter.status}), or why it did not run
**Not compared:** {skipped_by_converter and not_verifiable measures, or "none"}
**The data cannot show:** {each Step 11c data check the data lacks, or "none"}
(Or: "Numbers not compared: {reason}" when Step 11c was skipped.)
```

### Suggested test questions template

```
### Suggested test questions for Spotter
1. "What is the total {measure_1} by {dimension_1}?"
2. "Show me {measure_2} for each {dimension_2}"
3. "What are the top 10 {dimension_1} by {measure_1}?"
```
