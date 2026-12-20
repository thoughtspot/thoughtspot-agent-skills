# Open Items — ts-convert-from-databricks-mv

Tracker for unverified assumptions, API behaviour questions, and deferred work.

---

## #1 — Merge multiple MVs into single ThoughtSpot model — DEFERRED 2026-07-10

When multiple Metric Views represent what was originally one multi-table ThoughtSpot
model (split during to-direction conversion due to MV single-source limitation),
the from-direction skill should support merging them back into a single model.

This requires:
- Detecting related MVs (naming convention, shared dimension tables, user selection)
- Generating one Table TML per unique source table across all MVs
- Generating joins between tables in the model TML
- Deduplicating shared dimension columns

Mirrors the Snowflake SV from-direction merge capability.

**Status:** Deferred — explicitly parked as a Non-Goal in
`docs/superpowers/specs/2026-07-08-dbx-conversion-substrate-design.md` §Goals & Non-Goals:
"Resolving the MV-on-MV merge case (open-items #1) — stays fail-loud, not a supported
transform." No committed target version or BL-NNN filed as of 2026-07-10; revisit if a
merge-back requirement is prioritized in a future phase.

---

## #2 — Update mode: live merge round trip — VERIFIED 2026-12-10, with divergences D1-D3

The update path (SKILL.md Steps 3.5, 10U, 11 and 11b) merges a resync into the existing
Model with `ts semantic merge`, imports `./merged/merged.model.tml` with
`--no-create-new`, and records the sync with `ts semantic record`.
The engine and both commands have offline tests in `tools/ts-cli/tests/semantic_sync/`.
The smoke file checks the SKILL.md text offline.

### The live run

Run on 2026-12-10 with profile `simba-test`, a dev cluster with no Orgs, so `{org}` was `0`.
The store was a scratch `TS_SEMANTIC_SYNC_HOME`.

- **Data, all synthetic.** Schema `agent_skills.semsync_live`:
  - `orders`, 16 rows: two with a NULL customer key, two with an unmatched one; the latest month is June 2025;
  - `customers`, 5 rows;
  - Metric View `orders_mv`, v1.1: one join, a numeric `filter:`, four dimensions and six measures,
    with a currency format, `COUNT(1)` and `ROUND(AVG(x), 2)` among them.
- **Create path.** Four Models were built from it, with Spotter on.
  Each was recorded with `ts semantic record --proposed`.
- **Edits in ThoughtSpot, on each Model:**
  - an edited description on one Metric View column;
  - an `ai_context`, a synonym and a formula, all added;
  - the Metric View filter scoped to the fact table.
- **Edits in Databricks:** another column's description changed; one `AVG` measure dropped
  (a physical Model column).
- **Update path.** Each Model took one mode: a, b, c, and b with the store moved away.

### Results

| Check | a | b | c | b, no base |
|---|---|---|---|---|
| ThoughtSpot's description edit | Replaced; Needs a decision | Replaced; Needs a decision | Kept | Replaced; Needs a decision |
| Description changed in the Metric View | Applied | Applied | Applied | Applied; Needs a decision |
| Dropped measure | Removed after the dependency check | Flagged, kept | Flagged, kept | Flagged, kept |
| Formula added in ThoughtSpot | Removed after the dependency check | Kept | Kept | Kept; Needs a decision |
| `ai_context` | Cleared after `--confirm-clear` | Kept | Kept | Kept |
| Synonym added in ThoughtSpot | Replaced; Needs a decision | Kept (union) | Kept (union) | Kept (union) |
| Filter scope (`apply_on_tables`) | Cleared after `--confirm-clear` | Kept | Kept | Kept |
| Spotter on | Still on after `--confirm-clear` (D1, since resolved) | Kept | Kept | Kept |
| Second run: rows that change the Model | 0 | 0 | 0 | 0 |
| Second run: rows listed | 1 (D1) | 1 (D2) | 2 (D2) | 1 (D2) |

Every merge exited 0.
Each merged Model linted clean and imported with `--no-create-new`, status OK, onto the same GUID.
Each export afterwards showed what the table says.
The no-base run read "unknown origin" on every row.
Its "Needs a decision" listed each ThoughtSpot value Databricks replaced, and each item only in ThoughtSpot.
Step 11c compared the four Models: 5 of 6 shapes matched; the sixth is D3.

### D1: mode a turned Spotter on — RESOLVED 2026-12-10

**Resolved by a rule, 2026-12-10.** The user decided: "Spotter settings should not be modified."
The merge now carries the Spotter setting from the export it read, unchanged, in every mode; it ignores the source's value and lists no row (ts-cli v0.232.0).
Rule: [update-mode.md](update-mode.md#the-spotter-setting). Unit tests cover it; no live rerun.

What the live run found:
`--confirm-clear` dropped `properties.spotter_config` from
the merged TML, and an import without it turns Spotter on.
The four Models had Spotter on and kept it.
The probe Model was then set off by import, and an import of its own TML without the key turned it back on.
So a mode a sync turned Spotter on for a Model the user turned off.
The pending clear also came back on every mode a sync. BL-715 item 1.

### D2: rows that change nothing recur

No second run changed the Model.
But a row whose result equals ThoughtSpot's value is listed on every sync while ThoughtSpot
holds a value that differs from Databricks:

- a synonym added in ThoughtSpot (b, c, no base);
- a description that mode c keeps;
- a Model filter added in ThoughtSpot, which mode c keeps;
- a column deleted in ThoughtSpot: in mode b, a "Needs a decision" row on every sync.

A description Databricks cleared does not recur.
On Model B, the Metric View's `comment` on one measure was set to `""`, then to blank spaces.
Databricks stored neither: the view text it returns has no comment there.
Mode b cleared the description, a row under Changes; the import removed it; the next run listed no row for it.

### D3: Step 11c and a TIMESTAMP dimension

The Metric View's `DATE_TRUNC('MONTH', d)` is a
TIMESTAMP; the Model's `start_of_month` is a date.
`ts databricks verify` puts the Databricks value in the cluster's zone and the Model's not.
On a cluster not on UTC the month rows land on one side only, in either zone.
Paired by month, the 30 cells matched on all four Models.
This predates semantic sync. BL-714.

### Further checks, 2026-12-10

1. **Second run, zero changed rows, from the real export: D2.**
   Converter formula text and join `on` text came back from the server as imported.
   Formula measures kept their aggregation, so no aggregation row recurred.
2. **Spaced formula text: VERIFIED for this converter.**
   `count ( 1 )` and `round ( average ( … ) , 0.01 )` came back as imported.
   The server rewrites compact text on import, i.e. `sum([x])` exports as `sum ( [x] )`.
   `normalise_formula_expr` reads the two as different.
   So a source that emits compact text gets an `expr` row on every sync. BL-715.
3. **`join_progressive` survives import: VERIFIED.**
   Every export after the create and update imports held `join_progressive: true`.
4. **`ts dependency cascade-preview --column` on a physical Model column: VERIFIED.**
   Exit 0, `"status": "PREVIEW"`, `objects` an empty list, `source.type` `LOGICAL_COLUMN`.
   The same held for a formula column; each call took about 3 s.
5. **Translator probes: VERIFIED.**
   The probe Metric View `orders_probe_mv` reads the same table; its Model matched Databricks
   in 160 cells over 7 shapes.
   - The BL-322 shape `DATE_ADD(DATE_TRUNC('WEEK', DATE_ADD(d, 3)), -3)` emits
     `add_days ( start_of_week ( add_days ( date ( d ) , 3 ) ) , - 3 )`; it matched over 14 weeks.
   - `dbx-date-006/007` in the `date ( )` form, over a DATE: matched.
   - `DATE_ADD` and `ADD_MONTHS` over a TIMESTAMP with a time of day: matched.
   - `CAST(ts AS TIMESTAMP)` and `UPPER(MAX(s))` were refused into `skipped[]`.
     Step 11c listed them as skipped, not failed.
   - On Databricks, `date ( d )` compiles to `DATE(d)`, on a DATE column too. The docs had stated a Snowflake result for every connection.
   - The Snowflake probes `CAST(amount AS VARCHAR)` and `GREATEST(n1, NULL)` did not run:
     there was no Snowflake profile in this run.
     `GREATEST` with a NULL argument is emitted, not refused, and is unverified. BL-717.
6. **`ANY_VALUE` text in SKILL.md:** now says it is inlined only for a dimension constant per group, and cites BL-712 item 2.
7. **Versions:** bumped with this release; `check_version_sync.py --base origin/main` passes.
8. **A formula measure removed from the Metric View: VERIFIED.**
   On Model B, `net_amount` (`SUM(amount) - SUM(discount)`, a formula in the Model) was dropped.
   The store's source identity mapped `net_amount` to the Model's `formula_Net Amount`.
   Mode b flagged it under "Needs a decision" ("removed from the source; kept") and kept it, as it did the physical column.
   The import kept it, and the next run listed no row for it.
9. **The ts-object-formula-translate live smoke: passed** on the dev cluster, against Model B.
   All 9 dialects translated at level 0, including the Databricks `date ( )` form.
   `--validate compile` and `--validate execute` passed, and no scratch object was left.
   The Excel regression set was skipped: its table is on another cluster.

### Also found

A Model filter with `oper: not_in` is refused at import.
"Invalid Filter operator", error 14519; `not in` is accepted. BL-716.

---

## #3 — Update mode: the pre-import backup and its restore — VERIFIED 2026-12-21

PR #804's review (blocker 2) found the update import had no backup, no rollback and no
re-check that the Model was unchanged since the merge read it. Step 11's update path now
re-exports the Model, runs `ts semantic backup` (offline: it compares the two exports'
Model TML and keeps the one the merge read under `{work}/backups/`), and imports the merged
Model alone with `--policy ALL_OR_NONE`. `references/update-mode.md` "Undo an update
import" gives the restore: a fresh export compared with Step 11's backup, a dependency
preview of each column it removes, a lint, a second export checked against the first with
`ts semantic backup --fresh` (which backs it up to `{work}/pre-restore/`), then
`ts tml import` of the `.model.tml` Step 11 printed, with `--no-create-new --policy
ALL_OR_NONE`. A files-only sync imports by the same checks (`import-steps.md`, written by
the merge).

What is tested: the command's compare, file names and refusals, offline
(`tools/ts-cli/tests/semantic_sync/test_backup.py`).

### The live dry-run

Run on 2026-12-21 with profile `simba-test` (no Orgs, so `{org}` was `0`), approved by the
user, on the scratch Model "Semsync Live Probe" from open item #2: one table, nine
formulas, one physical column, Spotter on. The store was a scratch `TS_SEMANTIC_SYNC_HOME`.

1. **The re-check on an unchanged Model: equal.** Each of the five Semsync Live Models was
   exported twice, 20 seconds apart. All five pairs were byte-identical, and
   `ts semantic backup --fresh` reported `"changed": false`, exit 0.
2. **`--policy ALL_OR_NONE` on the in-place update: same as `PARTIAL`.**
   - A Model with one formula column added and one description set imported with
     `--no-create-new --policy ALL_OR_NONE`: status OK, same GUID, `columns_added: 1`,
     `columns_updated: 1`, and the export showed both changes.
   - The same Model plus a formula on a column that does not exist, and a new Model
     description, was refused (error 14516). The export afterwards compared equal to the
     one before, and the description was absent.
3. **The restore: the Model comes back as the backup holds it.** With the update above on
   the cluster and one Spotter instruction set for the test, each step of "Undo an update
   import" ran as written:
   - step 1: exit 3, `differences` `model.formulas (9 entries, now 10)` and
     `model.columns (10 entries, now 11)`, nothing written; `spotter_config` equal in the
     backup and on the cluster, so the Spotter check did not fire;
   - step 2: `ts dependency cascade-preview --column "Dry Run Added"` resolved the column
     and found no dependants;
   - step 3: the backup's `.model.tml` linted clean;
   - step 4: exit 0, the pair written to `{work}/pre-restore/`;
   - step 5: status OK, same GUID, `columns_deleted: 1`, `columns_updated: 1`.

   The export afterwards compared equal to the backup's Model (`ts semantic backup --fresh`,
   exit 0): the added column and the description were gone, Spotter was still on, and the
   instruction was still set. The test instruction was then cleared.

**Not covered by this run.** The Probe Model has no join, so a join's round trip through the
restore rests on open item #2, whose merged Models imported with their join intact. Step 4's
exit 3 (a change between steps 1 and 4) was not provoked live; the offline tests cover the
compare.
