# Update mode: merge a resync into the existing Model

A resync of a Metric View into a Model that already exists merges the new build into the Model.
It does not rebuild it.
Edits made in ThoughtSpot are kept or replaced by the master mode the user picks at Step 3.5.
The rules are in the design spec,
[Master modes](../../../../docs/superpowers/specs/2026-12-04-semantic-sync-design.md#master-modes).
This page is the short form the skill works from.

## The three modes

| Mode | Who wins | Use it when |
|---|---|---|
| **b** (default) | Databricks, for each property it supplies. Every other ThoughtSpot edit is kept | The Metric View is the truth for what it defines |
| **a** | Databricks, for everything it defines. Items it lacks are removed; `ai_context`, hidden, format and index type are cleared after the user confirms | The Model should match the Metric View exactly |
| **c** | ThoughtSpot, where it has a value. Databricks fills the rest | ThoughtSpot edits come first |

Mode a compares only what [What Databricks supplies](#what-databricks-supplies) lists, plus `ai_context`, hidden, format and index type.
Every other column and Model property stays as ThoughtSpot has it, in every mode, and the report lists no row for it.
I.e. a column's `calendar`, `geo_config` or `custom_order`, the Model's parameters, `properties.is_bypass_rls`, the Spotter setting and the Spotter instructions.
A second column showing a Databricks formula is kept as it is.
The merge never reads reference questions, so no mode changes them.

In mode b, the source's value wins for every property it supplies, even one it did not change.
A ThoughtSpot edit it replaces is listed under "Needs a decision" with the ThoughtSpot text.
Mode c keeps that edit.

## A property Databricks supplies

| Case | a | b | c |
|---|---|---|---|
| Databricks has a value | Databricks | Databricks; a ThoughtSpot edit it replaces needs a decision | ThoughtSpot, if it has a value; else Databricks |
| Databricks has no value | Cleared | ThoughtSpot | ThoughtSpot |
| With a base: ThoughtSpot still holds the last-synced value | Databricks | Databricks | Databricks |
| With a base: Databricks had a value last time and now has none | Cleared | Cleared if ThoughtSpot still holds the last-synced value; else ThoughtSpot | As b |
| Without a base | As above | As above | ThoughtSpot wins every difference |

## Items, and properties Databricks does not supply

| Case | a | b | c |
|---|---|---|---|
| Item only in ThoughtSpot (i.e. an added formula) | Removed; a column or formula after the dependency check | Kept | Kept |
| Item new in the Metric View | Added | Added | Added |
| Item removed from the Metric View | Removed; a column or formula after the dependency check | Flagged, kept | Flagged, kept |
| `ai_context`, hidden, format, a column's index type | Cleared, after the user confirms the list | Kept | Kept |
| Any other property | Kept | Kept | Kept |

The merge compares none of the other properties, the Spotter setting and the Spotter instructions included: every mode keeps ThoughtSpot's.

## What Databricks supplies

- **Columns and formulas:** display name, description, synonyms, column type, aggregation, currency.
- **Formulas only:** the expression, and the index type on formula measures.
- **Joins:** `on`, type and cardinality.
- **The Model:** description, the Model `filters` (the Metric View's `filter:`), and `join_progressive`.

The merge also compares `ai_context`, hidden, format and a column's index type, which Databricks does not supply.
Modes b and c keep ThoughtSpot's; mode a clears them after the user confirms the list.
It compares nothing else: every other column and Model property stays as ThoughtSpot has it in every mode, with no row (`ITEM_PROPERTIES` in `semantic_sync/supplies.py` is the list).
Spotter instructions and reference questions stay ThoughtSpot's in every mode.
A table scope ThoughtSpot set on a filter (`apply_on_tables`) is kept in modes b and c.
Any change to the Model `filters` needs a decision, whoever made it.

## The Spotter setting

The merge carries the Spotter setting from the export it read, unchanged, in every mode.
It ignores the source's value and lists no row.
So the merged TML holds `properties.spotter_config` as 10U.1's export had it, or none if that export had none.

A Spotter change made in ThoughtSpot after the 10U.1 export is not undone: Step 11's re-check finds the changed Model and stops (exit 3), and the merge runs again from a new export.
A files-only sync imported later runs the same re-check (`import-steps.md`, [Step 10U.6](../SKILL.md#10u6-collect-overrides)).
To change Spotter, change it in ThoughtSpot after the import, or before the 10U.1 export.
Decided 2026-12-10: an import without `spotter_config` turns Spotter on, so the merge never clears it.

## Spotter instructions

The merge carries the Spotter instructions it is given as ThoughtSpot's (`--instructions-current`) into `merged-instructions.json`, unchanged, in every mode.
It lists no row for them, mode a included, so `--confirm-clear` does not clear them, and an override naming them names no row.
Databricks cannot supply them; `--instructions-proposed` only goes into `next-base.json`.

## What counts as no value

A value is missing when it is null, an empty or blank string, an empty list, or an absent key.
Zero and `false` are values.
A property with a platform default (aggregation, index type, hidden) is compared with the default filled in.

"No value" is not "not supplied".
"Not supplied" means Databricks cannot express the property; the list above decides it.
"No value" means Databricks can express it but left it empty.
In modes b and c, an empty Databricks value means "no opinion", not "clear it".
The one exception needs a base: see the fourth row of the first table.
Synonyms take the union in modes b and c.

## A column can move to a new measure or dimension

The Metric View can add a measure or dimension on a column another item already uses.
The new item can then take the Model column: the merge re-points it.
The column keeps its `column_id`, and takes the new item's name, aggregation or column type.
The old item usually comes back as a new formula under its old name.
Answers and Liveboards that use the column follow it, so their numbers change.

The report lists this as plain changes, with no decision.
To spot it, look for a `name` row plus a `properties.aggregation` or `properties.column_type` row on one `column:` key.
I.e. `column:SFCASE::TTR` renamed "Time To Resolve" → "Max Time To Resolve", with aggregation SUM → MAX.
Warn the user before import. BL-718 tracks the fix.

## A source table that moved

A Metric View's source can move to another catalog or schema and keep its table name.
Step 7 then finds no Table at the new location among the Model's Tables, since it matches on `db`, `schema` and `db_table`, not on the name.
On the update path Step 8A takes only a Table at the source's location, as Step 7 does; finding none, Step 8B creates one.
The build names that Table object in the table's `fqn`.
A build that kept the old Table anyway is a report error (exit 3): build-model's summary says where each source table is (`source_identity.tables`), and the merge compares it with the `db`, `schema` and `db_table` of the Table the merged Model keeps, case ignored.
Find or create the Table at the source's location (Step 8), then build and merge again.
A SQL View source (Step 5T) has no location, so nothing is compared.
Step 5T imports a new SQL View on each run, so every update lists a `fqn` row for it, which needs an override on each run (below): `take: proposed` moves the Model to the new SQL View, `take: current` keeps the old one, and with it the old query.
So the row compares the two queries as written, ends trimmed: the same (identical text), differ only in whitespace, differ, or could not be compared, with both queries shown JSON-quoted.
Whitespace counts, since inside a quoted value or a backtick name it is data, and a newline ends a `--` comment.
The merge reads the new SQL View from `--proposed-tables`, the export of the SQL View Step 5T imported (SKILL.md Step 10U.1); without it, or when either SQL View has no `sql_query`, the queries could not be compared, never "the same".
When they differ, `take: current` keeps the old query, so the Model's numbers stay as they were, not as the Metric View now defines them: i.e. a filter the Metric View gained is ignored.
Tell the user so; it is not the routine choice for a SQL View whose query changed.

The merge matches the table by its key (`id`, else `alias`, else `name`), so it sees the same table on another Table object.
It lists a `table:{key}` row with the property `fqn` under "Needs a decision", in every mode.
`current` is ThoughtSpot's Table object, with its `db.schema.db_table` in `why` when the export carries it; `proposed` is the build's.
The `why` reads both: the build's from `--proposed-tables`, or for a table, from where the source is (build-model's `source_identity.tables`).
So it tells a SQL View replaced by a Table, or the reverse, as such, and ends with what `take: current` keeps: the old Table at the old location, or the old SQL View and its query.
Every column on the table reads the Table the row keeps, so the numbers can change.

RLS rules, column security rules and column-level sharing live on the Table object, not on the Model, and Step 8B creates the new Table with none of them.
Taking it would show the rows and columns the old Table restricted to whoever can read the Model.
The export shows RLS rules at most: `ts tml export` exports no column security rules or column-level sharing, so the merge cannot tell a Table that has them from one that has none.
So no mode takes the new Table by default, whatever the export shows.
The row keeps the old Table, and the report lists an error (exit 3) until an override decides the row.
This holds for a SQL View too.
The row's `why` names the old Table's RLS rules when the export shows them, or says the export lacks its TML.

### Check the old Table before take proposed

Before any `take: proposed` on this row, check the old Table (the row's `current`), as SKILL.md Step 10U.3 says.
Two of its three parts are read from ThoughtSpot; the third is the user's word:

1. **RLS rules**, read from the export: the row's `why` names them.
   When it says the old Table is not in the export, run `ts tml export {old Table guid} --parse --profile {profile}` and read `table.rls_rules` (`sql_view.rls_rules` for a SQL View).
   If that fails too, RLS is unknown.
2. **Column security rules (CSR)**, read from ThoughtSpot:

   ```bash
   ts security column-rules get {old Table guid} --profile {profile}
   ```

   | Result | CSR on the old Table |
   |---|---|
   | Non-zero exit | Unknown, never "none". CSR is Beta and off by default, so this is the usual result. Show the stderr line |
   | Rows whose `table_guid` is the old Table | Those columns are restricted to their `group_names` |
   | Exit 0, no row for the old Table | None, only when the export (or step 1's export) has the old Table's TML. The command prints no row for a table with no rules, and none for a guid it cannot resolve either. Without that TML, unknown |

   When CSR is unknown, the user may confirm instead: that the old Table has no column security rules, or that each is recreated on the new Table (`/ts-security-columns` can find out).
   Record that as the user's word, never as a read, as ts-object-model-aggregates Step 6e does.
   Without it, CSR stays unknown.
3. **Column-level sharing**, the user's word: no command reads it reliably, so the user says whether the old Table uses it: Y, N or unsure.
   `ts share status --columns` is no evidence. It lists grants, so an unsecured Table returns a row per column for its admins and owner.
   It also prints `[]` with exit 0 when it cannot read the permissions (the ts-object-model-aggregates Step 6e finding).
   On unsure, `/ts-security-columns` can find out.

Recreate on the new Table every RLS rule, column security rule and column grant the old one has, then take it.
Never take it while RLS is unknown, CSR is unknown and not confirmed by the user, or the user is unsure.
The row then stays undecided and the merge stops (exit 3), unless the user chooses `take: current`, knowing what it keeps.

### Override the row

Override the row like any other: `take: current` keeps the old Table, `take: proposed` takes the new one.

```json
{"item_key": "table:ORDERS", "property": "fqn", "take": "proposed"}
```

A table's `item` row, a Table mode a dropped, cannot be overridden.
A build that names no Table object for a table (no `fqn`) leaves ThoughtSpot's in place, with no row.

## Undo an update import

Before the import, Step 11 checks that the Model is unchanged since 10U.1's export, and keeps that export in `{work}/backups/`.
`ts semantic backup` writes two files there, named by the Model's guid and the time in UTC:

- `{guid}-{stamp}.export.json`: the whole `--associated` export, as the merge read it.
- `{guid}-{stamp}.model.tml`: its Model alone, with the guid at the root.

The folder gets a pair on each update import of this view, so never pick one by its name, or as the newest.
Put back the pair Step 11 printed for the import being undone: `backup.model_tml`, the path on the "Backup:" line of Step 12's report, and `backup.export` beside it.
Below they are `{backup model}` and `{backup export}`; if the user moved them, use where they are now.

A restore is an update import too: it replaces the Model as it is now, edits made since the import included.
So it gets Step 11's guards, in this order:

1. **Export the Model the restore replaces, and show the user what they lose.**

   ```bash
   ts tml export {guid} --fqn --associated --parse --profile {profile} > "{work}/pre-restore.json"
   ts semantic backup --export "{backup export}" --fresh "{work}/pre-restore.json" \
     --model-guid {guid} --profile {profile} --org {org} --backup-dir "{work}/restore-compare"
   ```

   The second command compares the backup's Model with the Model now.
   Exit 3, the usual case, writes nothing. Its `differences` list where the Model now differs from the backup, i.e. what the restore undoes: the update import and every edit made since.
   It names the first 20 paths and counts the rest (`more`); a list whose length changed is named once, i.e. `model.columns (12 entries, now 14)`, and step 2 names those columns.
   Show the user the differences.
   Exit 0: the Model is as the backup holds it, so there is nothing to restore; stop. That run copied the backup into `{work}/restore-compare` and marked the sync record, so the next merge is two-way.
   Exit 1: stop and show the stderr line.

   When `properties.spotter_config` in `{backup model}` differs from the Model's in `pre-restore.json`, Spotter was changed in ThoughtSpot after the import, and the restore would put back the backup's setting.
   Tell the user, and restore only if they agree; they set Spotter again in ThoughtSpot afterwards.
2. **Check each column the restore removes.** These are the columns the update added: a `columns[]` entry in `pre-restore.json`'s Model whose `column_id` or `formula_id` `{backup model}` lacks, and a second column showing a formula `{backup model}` lacks.
   Run [10U.4](../SKILL.md#10u4-check-each-removal-for-dependants)'s `ts dependency cascade-preview` on each, and read the result with its table.
   Restore only when each is checked with no dependants, or the user accepts what depends on it.
3. **Lint:** `ts tml lint --file "{backup model}"`. Do not import until it reports `"clean": true`.
4. **Re-check and back up, just before the import.** Each preview in step 2 can take minutes, and the Model can change in ThoughtSpot meanwhile.
   Export it again, compare it with step 1's export, and keep that one as the backup of the Model the restore replaces:

   ```bash
   ts tml export {guid} --fqn --associated --parse --profile {profile} > "{work}/pre-restore-now.json"
   ts semantic backup --export "{work}/pre-restore.json" --fresh "{work}/pre-restore-now.json" \
     --model-guid {guid} --profile {profile} --org {org} --backup-dir "{work}/pre-restore"
   ```

   Exit 3: the Model changed in ThoughtSpot since step 1, and `differences` says where. Import nothing; show them and start the restore again from step 1.
   Exit 1: stop and show the stderr line.
   Exit 0 writes the pair to `{work}/pre-restore/`, apart from Step 11's backups, and marks the sync record "import attempted".
   Show the user its `backup.model_tml`: it puts back the Model the restore replaces, by these same steps.
5. **Import** `{backup model}` in place, all or nothing:

   ```bash
   ts tml import --file "{backup model}" --no-create-new --policy ALL_OR_NONE --profile {profile}
   ```

   Check that the response's status is OK and its GUID is `{guid}`.
6. **If ThoughtSpot refuses the restore, never edit the backup to make it import.** Stop and show the error.
   An edited backup is no longer the Model being put back, and a formula changed to import changes what it means ([R1](../../../shared/schemas/ts-model-conversion-invariants.md#r1--a-formula-whose-meaning-differs-from-the-source-is-approved-before-import)).

Step 4 marks the sync record "import attempted", so the next merge is two-way, even if `ts semantic record` ran after the import being undone; no record needs deleting.

An export with no `.model.tml` beside it, i.e. one taken by hand with `ts tml export {guid} --fqn --associated --parse`, holds the Model inside a JSON array.
Write it out first: `--fresh` left out, the command checks nothing, writes both files and marks the record.
Use the two paths it prints, `backup.model_tml` and `backup.export`, as `{backup model}` and `{backup export}`.

```bash
ts semantic backup --export "{that export}" --model-guid {guid} --profile {profile} --org {org} \
  --backup-dir "{work}/backups"
```

A restore puts back the Model only.
A Table Step 8 created stays, and so does a change `/ts-dependency-manager` made in 10U.4; that skill keeps its own backup.

## The base, and a first resync without one

After each import, `ts semantic record` saves what Databricks proposed as the base.
The next merge compares against it to tell a ThoughtSpot edit from a source change.
It lives at `~/.claude/semantic-sync/{profile}/{org}/{model_guid}.json`, on this machine only.

With no base the merge is two-way, and the report says "unknown origin" on each row.
This happens on the first resync of a Model built before update mode, or on another machine.
A lost base does not block a sync.

A record older than the Model would be worse than none: the next merge would read the last import as ThoughtSpot's own edits.
So `ts semantic backup`, which Step 11 runs just before every update import, marks the record "import attempted", and `ts semantic record`, after a successful import, writes a new record without the mark.
A marked record is never the base, whatever the Model looks like now: an import that changed nothing, or a Model put back to its old TML afterwards, cannot be told from no import.
The merge then ignores the record, merges two-way, and lists why under `warnings`, naming the fix: run `ts semantic record` after each successful import.
The merge marks nothing, so every path without an update import keeps the base: a rerun of 10U.1 after an override, the 10U.4 detour, Step 11's exit 3, a sync stopped after the report, and the files-only exit until its import.
An import ThoughtSpot refused leaves the mark, so the next merge is two-way.
A backup that cannot write the mark exits 1 and removes its files: do not import; fix the cause, or delete the record.

Another machine is not detected.
The record and its mark live in this machine's store, and nothing tells it that another machine synced the Model.
Machine B has no record, so its merge is two-way, but machine A's record then predates B's import, and A's next merge reads that import as ThoughtSpot's edits, with no warning.
Sync each Model from one machine. After a sync from another, delete this machine's record before syncing from here: `~/.claude/semantic-sync/{profile}/{org}/{model_guid}.json`, the path `ts semantic record` printed.
In mode b, "Needs a decision" then lists every ThoughtSpot value Databricks overwrites.
Tell the user they can rerun with mode c to keep those values.

An item in the Metric View but not in ThoughtSpot comes back in every mode, mode c included.
It may be new in the Metric View, or deleted in ThoughtSpot on purpose.
I.e. a column deleted from the Model to hide it.
So it is listed under "Needs a decision".
To keep it out, override its `item` row with `take: current`:

```json
{"item_key": "column:CUSTOMERS::NAME", "property": "item", "take": "current"}
```

## The merge report

`ts semantic merge` prints the report JSON on stdout and this layout on stderr.
It opens with "Needs a decision", then the other changes, removals and errors.
Each row shows the base, ThoughtSpot's value (current), the Databricks value (proposed) and the result.
A row about a whole item has the property `item`, with the values `present` or `absent`.

```
Semantic merge: mode b, no base: who changed what cannot be told, so differences read "unknown origin"

Needs a decision (2)
  Amount  [column:ORDERS::AMOUNT]
    description  (unknown origin)
      base:      (none)
      current:   "Order amount in USD"
      proposed:  "Order amount, USD, net of returns"
      result:    "Order amount, USD, net of returns"
      why:       b: the source has a value
  Big Orders  [formula:formula_Big Orders]
    item  (unknown origin)
      base:      (none)
      current:   present
      proposed:  absent
      result:    present
      why:       b: not in the source; it may have been removed there or added in ThoughtSpot (no base); kept

Changes (0)
  none

Removals (0)
  none

Errors (0)
  none
```

The JSON on stdout holds `mode`, `has_base`, `needs_decision`, `changes`, `removals`,
`pending_clears`, `summary`, `errors` and `warnings`.

A row whose result equals `current` changes nothing in ThoughtSpot.
Such rows come back on every sync while ThoughtSpot holds a value that differs from Databricks.
I.e. a synonym added in ThoughtSpot, a description or Model filter that mode c keeps, or a column deleted in ThoughtSpot (live 2026-12-10).

- `removals` lists the item keys the merge drops. A `table:{key}` entry is a Table mode a dropped.
- A `table:{key}` row with the property `fqn` is a table on another Table object: see [A source table that moved](#a-source-table-that-moved).
- `pending_clears` lists the values mode a clears only with `--confirm-clear`.
- `errors` lists what to fix before import: a `[formula_x]` reference to a formula the merged Model lacks, which the import would reject; a table kept on a Table at another location than the source's; or a `table:{key}` `fqn` row with no override, since each one is an error until an override decides it.
- `warnings` lists what the merge did not use and why, i.e. a last-sync record it ignored, so the merge was two-way ([The base](#the-base-and-a-first-resync-without-one)). The console shows them first.

## Overriding a row

An override takes ThoughtSpot's value (`current`) or the Databricks value (`proposed`) for one row.
Write the overrides as a JSON list and pass the file with `--overrides`:

```json
[{"item_key": "formula:formula_Big Orders", "property": "item", "take": "current"},
 {"item_key": "column:ORDERS::AMOUNT", "property": "description", "take": "current"}]
```

`item_key` and `property` are copied from the report row.
An override naming no row stops the merge (exit 1).

A `formula_column:` row is the exception: an override on it names no row, so it stops the merge.
That entry is a second column showing a formula.
To keep it, keep its formula with an override on `formula:{id}`.
I.e. `formula_column:formula_Margin:Margin Copy` is kept by `{"item_key": "formula:formula_Margin", "property": "item", "take": "current"}`.
Do not drop that `formula:{id}` override and import the removal instead.

## Removals and the dependency check

A column or formula removal is checked before import: what depends on the Model column it removes?
SKILL.md Step 10U.4 runs `ts dependency cascade-preview` on that column.
A removal counts as checked only on exit 0 with `"status": "PREVIEW"`.
Dependants, or `"status": "BLOCKED"`, stop it.
Any other outcome means "not checked", and the item is kept with `take: current`.
An override can add a removal, so the check runs again after each rerun.

A join removal (`join:`) is not checked: nothing reports what uses a join.
Mode a removes a join, and so does an override in mode b or c.
The report lists it as "not checked", since an Answer that used the join's path can fail after import.
The user keeps the join with `take: current` on its `item` row, or accepts that risk.

A Table removal (`table:`) needs no check.
Mode a drops only a Table that no column, formula or join of the merged Model uses.

The user can deal with the dependants first, i.e. with `/ts-dependency-manager`.
That removes the item in ThoughtSpot, so the next export lacks it.
Before the rerun, delete that item's override from the overrides file, if it has one.
In modes b and c it has: the `take: proposed` that made the removal.
Left in, it names no row, and the merge stops with exit 1.
This is not the `formula_column:` case above, where the item is still in ThoughtSpot.

## Exit codes

| Code | Meaning | Next |
|---|---|---|
| 0 | Merged | Review, then import |
| 1 | Failed; nothing written to `--output-dir` | Fix the cause the stderr line names |
| 2 | Usage error; the command never ran | Fix the command. Files from an earlier run may still be in the directory, so do not import them |
| 3 | Every file written, but `errors` is not empty | Override or fix each error, and merge again |

The skill imports only after exit 0.
