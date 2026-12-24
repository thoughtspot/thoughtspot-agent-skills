# Handoff: semantic sync phase 2 (Snowflake update mode)

Written 2026-12-25. This file is a session note: delete it before this branch's PR is opened.

## Where things stand

- **Phase 1 is on main.** It shipped in #804: the merge engine, supplies lists, the last-sync store and a Databricks update mode. #805 scrubbed personal names.
- **The design spec is on main**, revised in #813 (`4e63c7c0`): `docs/superpowers/specs/2026-12-04-semantic-sync-design.md`. Phase 2 is listed under "Phases": a Snowflake update mode on the engine, fixing BL-319, with reference questions, the Spotter instructions read for the report, the control panel's file and status command, and the "Phase 1 differs" gaps.
- **This branch** is `main` plus this file. No phase 2 work has started.

## Decisions already taken

- **No sync changes the Spotter setting or the Spotter instructions** (decided 2026-12-10 and 2026-12-24). A first build may write instructions; a resync only reads and reports them.
- **Sources go Databricks, then Snowflake, then dbt** (2026-12-04). Context sources (catalogs, wikis, OKF) are parked as an optional enhancement.
- **For later phases, the spec gives the import as requirements, not steps.** Each phase's plan sets its own steps.
- **Three Blockers from the spec's third review were waived to ship the spec** (2026-12-24). They are BL-744 item 7 and must be settled before phase 2 writes any feedback.
- **BL-745 and BL-746 are Tier 2** (target 2027-01-31). They track shipped paths that can delete Spotter feedback entries: the model-coach lookup, Snowflake Step 12.5 on an in-place update, and dependency-manager REMOVE.
- **Keep PRs small and single-purpose.** The spec took three review rounds; follow-ups go to their own PRs.

## Open questions for the user

1. **BL-744 item 7, feedback writes in phase 2.** Should phase 2 settle the three waived Blockers and write reference questions? Or should reference questions be report-only, like the Spotter instructions, until a feedback-write design is reviewed? Report-only is smaller and removes the risk of losing entries.
2. **BL-744 item 4, one rule for reference questions.** When the source drops one, choose between the item rule ("Flagged, kept" in modes b and c) and the synonym rule (with a base, removed unless it was added in ThoughtSpot).
3. **Order.** Phase 2 rewrites Snowflake's update path, so it can absorb BL-746 item 1 (Step 12.5). Should BL-745 (coach) and the rest of BL-746 ship first, on their own?

## Next step

1. Ask questions 1 and 2 above.
2. Fold BL-744 items 1, 2 and 4–9 into the spec, as a small docs PR. Item 3 (the Feedback TML schema says "upserts"; it replaces) goes in its own PR.
3. Write the phase 2 implementation plan (`superpowers:writing-plans`) from the spec's phase 2 bullets and its appendix, "how we know it works".

## Not committed or not pushed

Nothing. The phase 1 and spec worktrees were removed locally after #813 merged.
