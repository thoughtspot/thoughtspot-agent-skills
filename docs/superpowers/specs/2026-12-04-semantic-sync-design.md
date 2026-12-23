# Semantic sync: design

How ThoughtSpot should take in a semantic layer, and keep it in step, without losing what was built in ThoughtSpot.
The agent skills are the working proof of concept; this document is also the spec we hand to engineering.

## Summary

We will build one shared way to bring Snowflake Semantic Views, Databricks Metric Views and dbt into ThoughtSpot, and to resync them.
It has four parts:

1. **Assess:** before anything is built, report what converts exactly, approximately, not at all, or only by direct query.
2. **Link:** query the semantic layer directly (the existing `ts-link-semantic-layer`), now with updates.
3. **Merge, not overwrite:** a resync compares three versions of the TML (the Model and its Tables), so ThoughtSpot edits are kept.
4. **A declared master:** one of three modes says who wins when the source and ThoughtSpot disagree.

- **Approach:** the merge runs on ThoughtSpot TML. Each existing converter keeps its parser and translator, and hands the engine a proposed TML.
- **Scope:** inbound only (source into ThoughtSpot), for Snowflake, Databricks and dbt. Reverse sync comes later.
- **Why now:** dbt's next semantic layer is coming, and today's resyncs differ per source. Two of them overwrite ThoughtSpot edits.
- **For engineering:** sections "Master modes" and "What a source can supply" are the behaviour we propose for ThoughtSpot's native integrations.

## Why

Customers define metrics in a semantic layer, then enrich them in ThoughtSpot: synonyms, AI context, Spotter instructions, extra formulas, renamed columns.
When the source changes, they need those changes in ThoughtSpot without losing the enrichment.

Today each path behaves differently:

| Path | Resync behaviour today |
|---|---|
| `ts-convert-from-snowflake-sv` | Update mode diffs and asks per change, but then rebuilds from the source and overwrites every ThoughtSpot edit (BL-319, Tier 1) |
| `ts-convert-from-databricks-mv` | Rebuilds with `--existing-guid`; keeps only the Spotter setting |
| `ts-convert-from-dbt` | `generate-sync-tml` rewrites the Tables first, on both paths; no diff before import (open items #7, #12) |
| `ts-link-semantic-layer` | Creates only; no update (BL-318) |

Nothing records what the last sync wrote.
So no tool can tell a ThoughtSpot edit from a source change.
I.e. a description differs: was it edited in ThoughtSpot, or changed in the source?

## Goals

1. A user knows, before any object is created, what will convert, what won't, and whether linking serves them better.
2. A resync never loses a property the source does not define, unless the user chose mode a and confirmed the list.
3. The same rules apply to all three sources, in one ts-cli module, with one set of tests.
4. Engineering can read the rules here and see them working in the skills.

## Non-goals

- **Reverse sync** (ThoughtSpot to the source). Later; the engine is direction-neutral so it can be reused.
- **Other sources.** Honeydew, Cube and Kyvos keep today's link behaviour.
- **Replacing ThoughtSpot's native dbt integration.** It still builds Tables, and Models on path N.
- **Building on ThoughtSpot's native Semantic View / Metric View import.** It is Early Access and not verified here (BL-542). This design records how it should behave (risk 1), and builds nothing on it.
- **Converting definitions from dbt's next semantic layer** into a ThoughtSpot Model. It is linked, not converted, until it is generally available.
- **Live, scheduled sync.** A user or a job runs each sync.

## Anti-goals

The design fails, even if it works, if it:

- overwrites a ThoughtSpot edit without saying so in the report;
- removes a column that Answers or Liveboards use without a dependency check;
- changes a formula's meaning without approval (invariant R1, `agents/shared/schemas/ts-model-conversion-invariants.md`);
- imports anything the user has not seen in a change report.

## Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Merge on ThoughtSpot TML. Converters produce a proposed TML; one engine merges it with the current and last-synced TML | Fastest; reuses all three converters; maps straight onto the native integration, which also produces TML. Source-only properties (dbt `ts_*` tags) are mapped before the merge |
| B | Translate every source into a common semantic description first | Cleanest long term; rewrites all three converters; weeks slower; engineering must adopt a new format |
| C | Add merge modes to each skill's own diff | Quick per skill; three copies of the rules, which is how we got here |

A was chosen on 2026-12-04.

## How it fits together

```
source ──► converter (parse + translate, unchanged) ──► proposed bundle ─┐
                                                                         ├─► merge engine ──► merged bundle + change report ──► review ──► import
ThoughtSpot ──► export ──► current bundle ───────────────────────────────┤
last-sync store ──► base bundle (if any) ────────────────────────────────┘
                                         after import: proposed bundle ──► last-sync store
```

A **bundle** is the Model TML, its Table TMLs, and its Spotter instructions (which are set through the API, not TML).
Assessment runs before the first sync, on the converter's parse and translate output.

## Part 1: Assess

A new command, `ts semantic assess`, reads the converter's output and the platform capability matrix.
It gives each metric and attribute one verdict:

| Verdict | Meaning |
|---|---|
| Exact | Converts to a ThoughtSpot formula with the same meaning |
| Approximate | Converts, but a number can differ; the reason is given (i.e. a ratio's zero denominator) |
| Not convertible | No ThoughtSpot formula gives the same number (i.e. a dbt cumulative metric) |
| Link only | Not convertible, but correct when queried through a link |

It then recommends convert, link, or both, with counts.
I.e. "31 of 34 metrics convert exactly; 3 cumulative metrics need a link".

Each converter already reports its unmapped constructs (`translate-formulas`, `dbt_metricflow.translate_metrics`, the Databricks unmapped report).
Assessment only needs a common verdict field from each, not a new translator.

The verdicts start from the lists in apache/ossie-converters PR #427, which sorts portable expressions into translated, refused, and accepted with a known difference.
That known difference is string comparison: ThoughtSpot ignores case, so `=`, `IN` and `CONTAINS` on strings can match more rows, and the verdict is Approximate.

**The platform capability matrix** says which ThoughtSpot query patterns each platform runs through a link.
It lives in `agents/shared/mappings/semantic-capabilities.json`, with a generated Markdown view.
Each row cites a case in the semantic backings suite of the (private) SpotQL test repo, and has one of three statuses:

| Status | Evidence needed |
|---|---|
| Works | A case whose values match a reference query on plain tables |
| Runs, values unchecked | A case that returned rows, with no value check |
| Fails | A case that returns the recorded error |

I.e. "moving_average on a Snowflake Semantic View: fails, `Unsupported feature 'WINDOW FUNCTIONS'`, case F12".
Today the Databricks and Snowflake runs of cases F01 to F10 are "runs, values unchecked"; phase 2 adds value checks for them first.
Rows for dbt's pre-release semantic layer stay out of this public repo until dbt publishes it.

## Part 2: Link

`ts-link-semantic-layer` gains:

- **Update mode** (BL-318): the link build's bundle is the proposed bundle, merged like any other.
- **dbt as a platform**, once dbt's server exposes the metadata tables ThoughtSpot's connector reads. Connection and spec details stay out of this public repo until dbt publishes them.
- **The capability matrix** in its report, so the user sees which formulas will fail on the linked Model.

## Part 3: The merge engine

A new ts-cli module and command, `ts semantic merge`. It never imports; the skill imports after review, through the existing lint gate.

**Inputs:** proposed bundle, current bundle, base bundle (optional), a master mode, and the source's "supplies" list (below).
**Outputs:** merged bundle, and a change report (JSON plus a console table).

**Matching.** Items are matched by a key, never by display name, so a renamed column still matches.

| Item | Key |
|---|---|
| Table | its `db_table` (database, schema, table) |
| Physical column | its `column_id` (`TABLE::COLUMN`) |
| Formula | its source identity: the source metric or field name, recorded in the last-sync store |
| Join | its source and destination tables |

Formula ids are not stable today: every converter derives them from the display title, so a renamed label mints a new id.
We will not change the ids, because that would break existing Answers.
Instead the store records, per formula, the source name it came from and the id it was given.
Without a base, a formula is matched by id, then by its normalised expression.
Anything still unmatched is reported as an addition and a removal; the removal goes through the dependency check.
Role-played aliases from the Snowflake converter (Step 7.5) are matched the same way, by the source name recorded at the last sync.

**Three-way state.** For each property, compare base, current and proposed:

- **Source changed:** proposed differs from base.
- **ThoughtSpot changed:** current differs from base.
- **Both changed:** a conflict.

Without a base (the first resync of objects made before this design), the engine cannot tell who changed what.
It applies the mode's two-way rule (below), and the report labels each such row "unknown origin".

**Change report.** One row per changed property: item, property, base, current, proposed, result, and why.
It opens with a "Needs a decision" section:

- removals;
- formula meaning changes (R1);
- every ThoughtSpot value the mode overwrites.

The user can override any row before import; the skill passes the overrides back to the engine.

## What a source can supply

The mode only acts on a property the source can express.
Each source declares a **supplies** list in its converter: the properties it can set.
A property the source cannot express is never touched in modes b and c, whatever its value.

| Property | Snowflake SV | Databricks MV | dbt | Link (all three) |
|---|---|---|---|---|
| Physical columns, data type | Yes | Yes | Yes | Yes |
| Column type, aggregation | Yes | Yes | Yes (`ts_*` tags) | Yes |
| Formula expression | Yes | Yes | Yes | No formulas |
| Joins | Yes | Yes | Yes (relationship tests) | No joins |
| Display name, description, synonyms | Yes | Yes | Yes | Yes |
| `ai_context` | No | No | Yes (`ts_ai_context`) | Yes |
| Spotter instructions | Yes (`ai_sql_generation`) | No | No | Yes |
| Hidden, format, index type | No | Index type on formula measures only (the build writes `DONT_INDEX`) | Yes (`ts_*` tags) | No |
| Currency, on measures | No | Yes (`format: currency`) | Yes (`ts_*` tags) | No |
| RLS rules | No | No | Yes (`ts_rls_rules`) | No |
| Spotter enabled, reference questions | No | No | No | No |

The builder confirms each "Yes" against the converter's code; this table is the intent, not a survey.

## Master modes

For a property the source supplies:

| | a) Source master, replace | b) Source master, keep ThoughtSpot extras | c) ThoughtSpot master, augment |
|---|---|---|---|
| Source has a value | Source | Source; a ThoughtSpot edit it replaces is reported | ThoughtSpot, if ThoughtSpot has a value; else source |
| Source has no value | Cleared | ThoughtSpot | ThoughtSpot |
| With a base: ThoughtSpot still holds the last-synced value | Source | Source | Source (the value was never customised) |
| With a base: the source had a value last time and now has none | Cleared | Cleared, if ThoughtSpot still holds the last-synced value; else ThoughtSpot | Same as b |
| Without a base | As above | As above | ThoughtSpot wins every difference |

For items and for properties the source does not supply:

| | a | b | c |
|---|---|---|---|
| Item only in ThoughtSpot (i.e. an added formula) | Removed, after the dependency check | Kept | Kept |
| Item new in the source | Added | Added | Added |
| Item removed from the source | Removed, after the dependency check | Flagged, kept | Flagged, kept |
| Property the source does not supply, of those the merge compares (`ITEM_PROPERTIES`: `ai_context`, hidden, format, index type) | Cleared, after the user confirms the list | Kept | Kept |
| Any other property (i.e. a column's `calendar`, the Model's parameters or `is_bypass_rls`) | Kept, no row | Kept, no row | Kept, no row |

Decided 2026-12-10: no mode changes the Spotter setting (`properties.spotter_config`), so it is never on mode a's clear list. The merge carries it from the export it read; an import without it turns Spotter on.

Phase 1 carries the Spotter instructions the same way, in every mode (PR #804 review): Databricks cannot supply them, and mode a cleared them. Phase 2, where Snowflake supplies them, decides how they merge.

### What counts as "no value"

A value is missing when it is null, an empty or whitespace-only string, an empty list, or the key is absent.
All four are the same on both sides, because ThoughtSpot's TML leaves out an empty key on export.
Zero and `false` are values, not missing.
A property with a platform default (i.e. aggregation, index type, hidden) is compared after filling in that default, so an absent key and the default are equal.

"No value" is different from "not supplied".
"Not supplied" means the source cannot express the property at all, and the supplies list decides it.
"No value" means the source can express it but left it empty.

A missing source value means "no opinion" in modes b and c, never "clear it".
The one exception needs a base: the source had a value at the last sync and now has none, and ThoughtSpot still holds that value.
Then the source cleared it on purpose, and the merge clears it too.
Without a base the merge cannot tell a deliberate clear from "no opinion", so it keeps ThoughtSpot's value and lists it in the report.
Synonyms take the union in modes b and c; with a base, a synonym the source removed is removed unless it was added in ThoughtSpot.
Removal always runs `ts-dependency-manager`'s impact check first, and stops if Answers or Liveboards depend on the item.
The default is mode b, decided on 2026-12-04: the source is the truth for what it defines, and every other ThoughtSpot edit is kept.
Modes a and c are explicit choices.

## Last-sync store

After a successful import, the proposed bundle is saved as the next base, with the formula identity map.
The base is what the source said at the last sync, not what ThoughtSpot holds after import.
The merge rules compare the source's value now with its value last time; a base taken from ThoughtSpot would hold ThoughtSpot's own edits, and the next sync would undo them without reporting it.
For the proof of concept it is a local file: `~/.claude/semantic-sync/{profile}/{org}/{model_guid}.json`, holding the proposed bundle, the formula identity map, the source identity and a timestamp.
A lost file degrades the next sync to two-way; it never blocks it.

A record older than the Model is worse than none: the next merge would read the last import as ThoughtSpot's own edits.
So `ts semantic backup`, run just before every update import, marks the record "import attempted" (`pending`), and the record written after a successful import carries no mark.
A marked record is never the base: the merge is two-way and warns, naming the fix (record after a successful import).
The merge itself marks nothing, so a rerun, an override or a sync stopped before its import keeps the base.
The mark is local too: a sync run from another machine is not detected (PR #804 review, blocker 3, and its re-review).

For the product, we recommend ThoughtSpot stores the last-synced version with the object, server-side.
That makes the three-way merge work for every user and every job, not only on one machine.

## How each source uses it

| Source | Proposed bundle from | Change |
|---|---|---|
| Snowflake | `ts snowflake build-model` output | Update mode C moves onto the engine, which fixes BL-319. Behaviour changes on purpose: under the default mode b, ThoughtSpot edits to properties Snowflake does not supply are kept, not overwritten |
| Databricks | its `build-model` output | The `--existing-guid` rebuild moves onto the engine |
| dbt, path Y | `ts dbt build-model`, with a new option to emit TML without importing | Resync moves onto the engine, closing open item #7. `generate-sync-tml` still rewrites the Tables first: see risk 1 |
| dbt, path N | ThoughtSpot's `generate-sync-tml` | See risk 1 |
| Link (all three) | `link_build` output | New update mode, BL-318 |

**dbt profile.** A new `ts-profile-dbt` skill, on the existing profile pattern (`profile_ops.py` already has a `dbt-cloud` platform).
It holds today's Admin API fields, plus the Semantic Layer host, environment and a token allowed to query it.
It replaces the profile set-up built into `ts-convert-from-dbt`.

## Risks

1. **Native syncs write directly.** dbt's `generate-sync-tml` rewrites Tables on both dbt paths, and on path N the Model too; it silently removes physical columns added in ThoughtSpot (open item #12). So for dbt the engine runs after it: export the bundle first, let the native sync import, then merge and re-import what the mode keeps. ThoughtSpot users briefly see the unmerged objects. The product fix is a native "propose, don't import" option; the same applies to the native Semantic View / Metric View import.
2. **Formula identity without a base.** Matching by id and expression can miss a renamed and edited formula. The report shows it as an addition and a removal, and the removal is checked for dependants first.
3. **The first resync of existing objects has no base.** Every difference is "unknown origin". Under the default mode b, every description edited in ThoughtSpot that the source also defines goes back to the source's text. The report must list each one before import, and say that mode c keeps them.
4. **dbt link depends on dbt.** The dbt link stays blocked until dbt's server exposes the metadata tables ThoughtSpot's connector reads. The private test suite flags the day it does.

## Phases

The sources go in this order: Databricks, then Snowflake, then dbt (decided 2026-12-04).

1. **Merge engine, supplies lists, last-sync store; a Databricks update mode on it.**
2. **Snowflake update mode on the engine, fixing BL-319; Spotter instructions get and set.**
3. **dbt resync on the engine, with Table merging and the post-import step; `ts-profile-dbt`.**
4. **Assessment and the capability matrix** for all three sources, after value checks for the Databricks and Snowflake runs of F01 to F10.
5. **Link update mode (BL-318); dbt link** once dbt's server is ready.
6. Later: reverse sync; converting definitions from dbt's next semantic layer.

Each phase is its own pull request and leaves the skills working.

## How we know it works

- **Offline:** engine tests from small TML fixtures, one scenario per row of the two mode tables, each run in all three modes, with and without a base. I.e. a Model with a renamed column, an added synonym, an `ai_context`, and a ThoughtSpot-only formula, resynced from a source that changed one description and removed one column.
- **Missing values:** each of the four missing forms (null, empty string, empty list, absent key) on each side, plus zero, `false` and a default-valued property, which must not count as missing.
- **The oracle is this document's mode tables, not today's code.** Today's Snowflake update mode overwrites (BL-319); phase 2 moves it off `build-model --existing-guid`. The test `test_with_existing_guid` stays, because `build-model` still stamps the guid.
- **Live:** one resync per source on a test cluster, in each mode, checking that every property the mode keeps survived.

## Left to the builder

- The module layout inside ts-cli and the command flags.
- The change report's exact console layout, following the existing report templates.
- How each converter emits the common verdict field and its supplies list.
- Which test cluster and profiles the live checks use.
