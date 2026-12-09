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

## #2 — Update mode: live merge round trip — OPEN [needs: live-ts]

The update path (SKILL.md Steps 3.5, 10U, 11 and 11b) merges a resync into the existing
Model with `ts semantic merge`, imports `./merged/merged.model.tml` with
`--no-create-new`, and records the sync with `ts semantic record`.
The engine and both commands have offline tests in `tools/ts-cli/tests/semantic_sync/`.
The smoke file checks the SKILL.md text offline.
No resync has run against a live cluster yet.

**What a live run should show**, on a test cluster with a synthetic Metric View:

1. Create path: the first import, then `ts semantic record --proposed` writes the store file.
2. In ThoughtSpot, edit one description, add a synonym, an `ai_context` and one formula.
   Turn Spotter on, and scope the Metric View filter to one table.
3. In Databricks, change one description and remove one dimension.
4. Resync in each mode, a, b and c, with a base. Then resync once with the store file moved away.
5. After each import, check that every property the mode keeps survived.
   Check that the removal ran the dependency check.
   Check that mode a's clears waited for `--confirm-clear`.
6. Run Step 11c after each import.

**Finding:** none yet. Record each mode's result here, with the date and the cluster profile name.
