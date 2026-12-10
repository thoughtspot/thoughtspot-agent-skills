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

**Live run, 2026-12-10.** Profile `simba-test`, a dev cluster with no Orgs, so `{org}` was `0`.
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

| Check | a | b | c | b, no base |
|---|---|---|---|---|
| ThoughtSpot's description edit | Replaced; Needs a decision | Replaced; Needs a decision | Kept | Replaced; Needs a decision |
| Description changed in the Metric View | Applied | Applied | Applied | Applied; Needs a decision |
| Dropped measure | Removed after the dependency check | Flagged, kept | Flagged, kept | Flagged, kept |
| Formula added in ThoughtSpot | Removed after the dependency check | Kept | Kept | Kept; Needs a decision |
| `ai_context` | Cleared after `--confirm-clear` | Kept | Kept | Kept |
| Synonym added in ThoughtSpot | Replaced; Needs a decision | Kept (union) | Kept (union) | Kept (union) |
| Filter scope (`apply_on_tables`) | Cleared after `--confirm-clear` | Kept | Kept | Kept |
| Spotter on | Kept after `--confirm-clear` (D1) | Kept | Kept | Kept |
| Second run: rows that change the Model | 0 | 0 | 0 | 0 |
| Second run: rows listed | 1 (D1) | 1 (D2) | 2 (D2) | 1 (D2) |

Every merge exited 0.
Each merged Model linted clean and imported with `--no-create-new`, status OK, onto the same GUID.
Each export afterwards showed what the table says.
The no-base run read "unknown origin" on every row.
Its "Needs a decision" listed each ThoughtSpot value Databricks replaced, and each item only in ThoughtSpot.
Step 11c compared the four Models: 5 of 6 shapes matched; the sixth is D3.

**D1, mode a cannot turn Spotter off.** `--confirm-clear` drops `properties.spotter_config` from
the merged TML, but an import without it keeps the Model's setting.
So the pending clear comes back on every mode a sync.
SKILL.md 10U.5 said confirming turns Spotter off; corrected. BL-715.

**D2, rows that change nothing recur.** No second run changed the Model.
But a row whose result equals ThoughtSpot's value is listed on every sync while ThoughtSpot
holds a value that differs from Databricks:

- a synonym added in ThoughtSpot (b, c, no base);
- a description that mode c keeps;
- a Model filter added in ThoughtSpot, which mode c keeps;
- a column deleted in ThoughtSpot: in mode b, a "Needs a decision" row on every sync.

A blank value from Databricks was not run live. BL-715.

**D3, Step 11c and a TIMESTAMP dimension.** The Metric View's `DATE_TRUNC('MONTH', d)` is a
TIMESTAMP; the Model's `start_of_month` is a date.
`ts databricks verify` puts the Databricks value in the cluster's zone and the Model's not.
On a cluster not on UTC the month rows land on one side only, in either zone.
Paired by month, the 30 cells matched on all four Models.
This predates semantic sync. BL-714.

### Carries from the earlier tasks, each settled 2026-12-10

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
   - Deferred Minor C is settled: on Databricks, `date ( d )` compiles to `DATE(d)`, on a DATE column too.
   - The Snowflake probes `CAST(amount AS VARCHAR)` and `GREATEST(n1, NULL)` were NOT RUN:
     there was no Snowflake profile in this run.
6. **`ANY_VALUE` text in SKILL.md:** corrected to the task 8b rule.
7. **Versions:** bumped with this release; `check_version_sync.py --base origin/main` passes.

Also found: a Model filter with `oper: not_in` is refused at import.
"Invalid Filter operator", error 14519; `not in` is accepted. BL-716.
