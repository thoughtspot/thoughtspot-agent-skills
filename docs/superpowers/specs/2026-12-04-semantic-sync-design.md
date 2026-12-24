# Semantic sync: design

**Status:** draft for PM and engineering review, 2026-12-10; updated 2026-12-24 after phase 1 shipped (PR #804).

How ThoughtSpot should take in semantic layers, and keep them in step, without losing what was built in ThoughtSpot.
The agent skills are the working proof of concept; this document is also the spec we hand to engineering.

## Summary

We will build one layered way to bring semantic layers into ThoughtSpot, and to resync them, managed from one control panel.
It has four parts:

1. **Assess:** before anything is built, report what converts exactly, approximately, not at all, or only by direct query.
2. **Link:** query the semantic layer directly (the existing `ts-link-semantic-layer`), now with updates.
3. **Merge, not overwrite:** a resync compares three versions of the TML (the Model and its Tables). A declared master mode says who wins when the source and ThoughtSpot disagree.
4. **Control panel:** one place to connect sources, choose modes, run syncs and settle decisions.

- **Approach:** the merge runs on ThoughtSpot TML. Each existing converter keeps its parser and translator, and hands the engine a proposed TML.
- **What is kept:** the default is mode b. The source is the truth for what it defines; every other ThoughtSpot edit is kept.
- **Scope:** inbound only (source into ThoughtSpot). Snowflake, Databricks and dbt first. Reverse sync comes later.
- **Why now:** today's resyncs differ per source, and all three overwrite some ThoughtSpot edits.
- **For engineering:** "Layers", "Master modes", "What a source can supply" and "Control panel" are the behaviour we propose for ThoughtSpot's native integrations.

## Why

Customers define metrics in a semantic layer, then enrich them in ThoughtSpot: synonyms, AI context, Spotter instructions, extra formulas, renamed columns.
When the source changes, they need those changes in ThoughtSpot without losing the enrichment.

Today each path behaves differently:

| Path | Resync behaviour today |
|---|---|
| `ts-convert-from-snowflake-sv` | Update mode diffs and asks per change, but then rebuilds from the source and overwrites every ThoughtSpot edit (BL-319, Tier 1) |
| `ts-convert-from-databricks-mv` | Merges into the existing Model through the engine below, since phase 1 (PR #804). Before that it rebuilt with `--existing-guid` and kept only the Spotter setting |
| `ts-convert-from-dbt` | `generate-sync-tml` rewrites the Tables first, on both paths; the skill predicts removals but cannot preview them (open items #7, #12) |
| `ts-link-semantic-layer` | Creates only; no update (BL-318) |

Nothing records what the last sync wrote.
So no tool can tell a ThoughtSpot edit from a source change.
I.e. a description differs: was it edited in ThoughtSpot, or changed in the source?

## Goals

1. A user knows, before any object is created, what will convert, what won't, and whether linking serves them better.
2. A resync never loses a property the source does not define, unless the user chose mode a (replace) and confirmed the list.
3. One engine and one set of rules serve every source, in one ts-cli module, with one set of tests.
4. An admin sees and manages every source, run and pending decision in one place (Part 4).
5. Engineering can read the rules here and see them working in the skills.

## Non-goals

- **Reverse sync** (ThoughtSpot to the source). Later; the engine is direction-neutral so it can be reused.
- **Other semantic layers.** Honeydew, Cube and Kyvos keep today's link behaviour.
- **Replacing ThoughtSpot's native dbt integration.** It still builds Tables, and builds the Model on Path N.
- **Building on ThoughtSpot's native Semantic View / Metric View import.** It is Early Access and not verified here (BL-542). This design records how it should behave (risk 1), and builds nothing on it.
- **Converting definitions from dbt's next semantic layer** into a ThoughtSpot Model, until it is public.
- **Live, scheduled sync.** A user or a job runs each sync.
- **Context sources:** catalogs, platform ontologies, wikis and OKF bundles. Most would only add context on top of a semantic layer: descriptions, synonyms and reference questions. But an OKF bundle can also carry definitions, such as joins and metrics, which is one reason context sources need their own design. They are an optional enhancement, parked on 2026-12-23.

## Anti-goals

The design fails, even if it works, if it:

- overwrites a ThoughtSpot edit without saying so in the report;
- removes an item that anything depends on without a dependency check (joins are the known exception, see "Removal");
- changes a formula's meaning without approval (invariant R1, `agents/shared/schemas/ts-model-conversion-invariants.md`);
- imports anything the user has not seen in a change report.

Two known exceptions to the last point:

- dbt's native sync imports before the merge can run (risk 1).
- The Databricks build imports before the merge too. It imports a new SQL View for a subquery source on each run (Step 5T). After the user confirms its Table plan (Step 8A), it creates a Table for a source that moved (Step 8B) and re-imports Tables with columns added (Step 8C).

## Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Merge on ThoughtSpot TML. Converters produce a proposed TML; one engine merges it with the current and last-synced TML | Fastest; reuses all three converters; maps straight onto the native integration, which also produces TML. Source-only properties (dbt `ts_*` tags) are mapped before the merge |
| B | Translate every source into a common semantic description first | Cleanest long term; rewrites all three converters; weeks slower; engineering must adopt a new format |
| C | Add merge modes to each skill's own diff | Quick per skill; three copies of the rules, which is how we got here |

A was chosen on 2026-12-04.

## Layers

Five layers, with the control panel across all of them.
Each layer talks only to the one next to it, so a new source needs a new converter, not a new merge.

```
 Control panel: sources and profiles · mode per source · runs · decisions · history
 ──────────────────────────────────────────────────────────────────────────────────
 5 ThoughtSpot   Model and Tables · Spotter instructions · reference questions
                      ▲ import after review: lint gate, backup, rollback
 4 Merge         merge engine ◄── last-sync store (one base per Model)
                      ▲
 3 Format        proposed TML
                      ▲
 2 Adapters      converters
                      ▲
 1 Sources       Snowflake SV · Databricks MV · dbt · links
```

1. **Sources.** Each says what the Model is: Snowflake Semantic Views, Databricks Metric Views, dbt, and links.
2. **Adapters.** One converter per source kind turns the source into proposed TML.
3. **Format.** One: proposed TML.
4. **Merge.** The merge engine compares the proposal with ThoughtSpot and with that source's last sync.
5. **ThoughtSpot.** The skill imports the merged bundle after review.

A **bundle** is the Model TML, its Table TMLs (SQL Views included), its Spotter instructions and its reference questions.
A proposed bundle is everything the skill builds for the Model, not only the Model and its Tables. I.e. a Snowflake verified query becomes a proposed reference question, and a Databricks subquery source's SQL View is one of the proposed Tables. Anything a skill builds outside the bundle would go stale on a resync, with nothing in the report.
Instructions and reference questions are held one entry each, so they are compared entry by entry.
A resync reads the Spotter instructions but never writes them (see "Spotter settings"). Reference questions are written through the Model's feedback object (Feedback TML), which also holds business terms and users' own entries.

```
source ──► adapter ──► proposed bundle ─┐
                                        ├─► merge engine ──► merged bundle + change report ──► review ──► import
ThoughtSpot ──► export ──► current ─────┤
last-sync store ──► base (if any) ──────┘
                        after import: proposed bundle ──► last-sync store
```

Assessment runs before the first sync, on the converter's parse and translate output.

## Part 1: Assess

A new command, `ts semantic assess`, reads the converter's output and the platform capability matrix.
It gives each metric and attribute one verdict:

| Verdict | Meaning |
|---|---|
| Exact | Converts to a ThoughtSpot formula with the same meaning |
| Approximate | Converts, but a number can differ; the reason is given (i.e. a ratio's zero denominator) |
| Not convertible | No ThoughtSpot formula gives the same number (i.e. a dbt cumulative metric) |
| Link only | Not convertible, but the capability matrix says it works through a link |

It then recommends convert, link, or both, with counts.
I.e. "31 of 34 metrics convert exactly; 3 cumulative metrics need a link".

Each converter already reports its unmapped constructs (`translate-formulas`, `dbt_metricflow.translate_metrics`, the Databricks unmapped report).
Assessment only needs a common verdict field from each, not a new translator.

The verdicts start from the lists in apache/ossie-converters PR #427, which sorts portable expressions into translated, refused, and accepted with a known difference.
That known difference is string comparison: ThoughtSpot ignores case in every string comparison.
So `=`, `!=`, `<`, `>`, `IN`, `CONTAINS`, starts-with and the rest can match different rows, and the verdict is Approximate.

**The platform capability matrix** says which ThoughtSpot query patterns each platform runs through a link.
It lives in `agents/shared/mappings/semantic-capabilities.json`, with a generated Markdown view.
Each row cites a test case, and has one of three statuses:

| Status | Evidence needed |
|---|---|
| Works | A case whose values match a reference query on plain tables |
| Runs, values unchecked | A case that returned rows, with no value check |
| Fails | A case that returns the recorded error |

Only "Works" earns a "Link only" verdict.
I.e. "moving_average on a Snowflake Semantic View: fails, `Unsupported feature 'WINDOW FUNCTIONS'`".
Today the Databricks and Snowflake cases are "runs, values unchecked"; phase 4 adds value checks for them first.

## Part 2: Link

`ts-link-semantic-layer` gains:

- **Update mode** (BL-318): the link build's bundle is the proposed bundle, merged like any other.
- **dbt as a platform**, once dbt's next semantic layer is public.
- **The capability matrix** in its report, so the user sees which formulas will fail on the linked Model.

## Part 3: The merge engine

A new ts-cli module and command, `ts semantic merge`.
It never imports; the skill imports after review (see "Import").

### Inputs and outputs

**Inputs:** the current bundle, and one source's proposed bundle.
The proposal comes with its base (optional), its master mode and its "supplies" list (below).

**Outputs:** merged bundle, and a change report (JSON plus a console table).

### Matching

Items are matched by a key, never by display name, so a renamed item still matches.

| Item | Key |
|---|---|
| Model | its GUID |
| Table | its `db_table` (database, schema, table) |
| SQL View | the Model table it stands in for |
| Physical column | its Model table plus its `db_column_name`; for a role-played alias, the Model table is the alias's source name, recorded at the last sync |
| Formula | its source identity: the source metric or field name, recorded in the last-sync store |
| Join | its two Model tables, aliases included |
| Reference question | its source plus its question text |

Phase 1 keys more simply: a physical column by its `column_id` (`TABLE::COLUMN`), and a join by its source table and the table it joins to, in that direction.
Its store records the source name of each formula, not of aliases or columns.
The keys above, with source names for aliases, come in phase 2, with Snowflake's role-played aliases.

Formula ids are not stable today: every converter derives them from the display title, so a renamed label mints a new id.
We will not change the ids, because that would break existing Answers.
Instead the store records, per formula, the source name it came from and the id it was given.
Without a base, a formula is matched by id, then by its normalised expression.
Anything still unmatched is reported as an addition and a removal; the removal goes through the dependency check.
From phase 2, role-played aliases (Snowflake Step 7.5, and Databricks for any reused table) are matched the same way, by the source name recorded at the last sync.
A table that moved in the source, and a SQL View the build made again, keep the current Table until the user decides.
The export shows neither column security rules nor column-level sharing, which live on the Table, so swapping it could drop them unseen (phase 1, PR #804).

### Three-way state

For each property, compare base, current and proposed:

- **Source changed:** proposed differs from base.
- **ThoughtSpot changed:** current differs from base.
- **Both changed:** a conflict, unless current and proposed now agree. The mode resolves it, and the report lists it with the overwritten values.

Without a base (the first sync of a source, or of objects made before this design), the engine cannot tell who changed what.
It applies the mode's two-way rule (below), and the report labels each such row "unknown origin".

### Checks after the merge

The engine stops, and the skill imports nothing, if the merged bundle breaks any of these:

- every key is unique;
- every formula reference resolves;
- every `column_id` names a Table in the Model;
- display names stay unique, ignoring case;
- every `ai_context` is at most 400 characters (one longer value fails the whole import).

### Change report

One row per changed property: item, property, source, base, current, proposed, result, and why.
It opens with a "Needs a decision" section:

- removals;
- items deleted in ThoughtSpot that the source still has;
- without a base, items on only one side;
- formula meaning changes (R1);
- Model filter changes;
- every ThoughtSpot value the mode overwrites.

The user decides each of these rows before import, and can override any other row. The skill passes the decisions back to the engine.
The control panel remembers each decision, with both the source's and ThoughtSpot's values, and asks again when either changes (Part 4).

### Import

The skill imports after review.
Phase 1 does it this way for Databricks: `ts semantic backup` exports the Model again and stops if it changed since the merge read it. Then the merge runs again and shows a new report. Otherwise the command keeps that export as the backup and marks the last-sync record. Then the Model is imported through the lint gate. A restore puts back the Model only.

Later phases write more: Tables, SQL Views and the feedback object.
Each phase's plan sets its exact steps, and its review checks them against these requirements:

- **Nothing changes unseen.** Every object the import writes is checked, just before it is written, against what the merge read. If it changed, the sync merges again and shows the new report.
- **Everything written is backed up first.** A restore writes back only the objects the sync wrote. It never overwrites a change made since the backup without telling the user. A restore that would change the Spotter setting asks first, as phase 1's does.
- **No feedback entry is lost.** Importing Feedback TML replaces every entry on the Model, and the API has no append. So the sync writes the whole collection, as read just before the write: business terms and users' own entries unchanged, the merged reference questions in place of the source's.
- **An uncertain read writes no reference questions.** A feedback read counts only when it returns entries, or the answer for a Model with none: a 400 whose message says no accessible metadata objects were found. The code alone (10002) is not enough, since ThoughtSpot returns it for other errors too. Any other answer is unknown: the sync writes no reference questions and lists them in the report, and the rest of the sync goes ahead. `tools/ts-cli/ts_cli/dependency/cascade.py` makes this split today.
- **The feedback is never found through the Model's dependents.** A live probe saw that lookup miss a Model's feedback (`ts-dependency-manager` open items), and a missed read would delete every entry. Read it by exporting the Model's GUID as type `FEEDBACK`.
- **Private entries are proven first.** Two things are not yet known. Does one user's export include other users' private (`USER`) entries? And does re-importing an entry keep its author? Phase 2 settles both with a live probe with two users, before any sync writes feedback. If either fails, the sync reports reference questions and writes none.
- **The base moves only on success.** The record is marked "import attempted" before the first write, and a new record is written only when every write succeeds (see "Last-sync store").
- **dbt keeps the three-way merge.** Its native sync writes the Tables before the merge can run (risk 1). Phase 3 designs its backup, Tables included, and its mark so that the merge still reads an unmarked base. If a failed import restores a backup taken before the native sync, any ThoughtSpot edit made since that backup is lost, and the report says so.

### What a source can supply

The mode only acts on a property the source can express.
Each converter declares a **supplies** list: every property its build writes, per item kind.
Two exceptions are never on any list: the Spotter setting (`properties.spotter_config`) and `is_bypass_rls`. Builds write them, but a resync carries both from the export, whatever the build wrote.
The code is the list; the table below summarises it.
A property the source cannot express is never touched in modes b and c, whatever its value.

| Property | Snowflake SV | Databricks MV | dbt | Link (all three) |
|---|---|---|---|---|
| Physical columns, data type | Yes | Yes | Yes | Yes |
| Column type, aggregation | Yes | Yes | Yes (`ts_*` tags) | Yes |
| Formula expression | Yes | Yes | Yes | No formulas |
| Joins | Yes | Yes | Yes (relationship tests) | No joins |
| Model description | Yes | Yes | No | Yes |
| Model filters | No | Yes (a Metric View `filter`) | No (refused) | No |
| Model `join_progressive` | Yes | Yes | No | Yes |
| Display name, description, synonyms | Yes | Yes | Yes | Yes |
| `ai_context` | No | No | Yes (`ts_ai_context`) | Yes |
| Spotter instructions | No (parsed, not yet written: BL-030) | No | No | First build only |
| Hidden, format | No | No | Yes (`ts_*` tags) | No |
| Additive, calendar, attribution dimension, index priority, SpotIQ preference, geo | No | No | Yes (`ts_*` tags) | No |
| Index type | `DONT_INDEX` on formula measures and private columns | `DONT_INDEX` on formula measures | Yes (`ts_*` tags) | `DONT_INDEX` on measures and date, date-time and time columns |
| Pre-aggregated measure | No | No | No | Yes |
| Currency, on measures | No | Yes (`format: currency`) | Yes (`ts_*` tags) | No |
| RLS rules | No | No | Yes (`ts_rls_rules`) | No |
| Reference questions | Yes (verified queries) | No | No | No |
| Spotter enabled | First build only | First build only | No | First build only |

### Master modes

For a property the source supplies:

| | a) Source master, replace | b) Source master, keep ThoughtSpot extras | c) ThoughtSpot master, augment |
|---|---|---|---|
| Source has a value | Source | Source; a ThoughtSpot edit it replaces is reported | ThoughtSpot, if ThoughtSpot has a value; else source |
| Source has no value | Cleared | ThoughtSpot | ThoughtSpot |
| With a base: ThoughtSpot still holds the last-synced value | Source | Source | Source (the value was never customised) |
| With a base: the source had a value last time and now has none | Cleared | Cleared, if ThoughtSpot still holds the last-synced value; else ThoughtSpot | Same as b |
| Without a base | As above | As above | As above: ThoughtSpot keeps every value it has |

The two "with a base" rows take precedence over the first two.

For items and for properties the source does not supply:

| | a | b | c |
|---|---|---|---|
| Item only in ThoughtSpot (i.e. an added formula) | Removed, after the dependency check | Kept | Kept |
| Item new in the source | Added | Added | Added |
| Item deleted in ThoughtSpot, still in the source (needs a base) | Added back | Flagged, kept deleted | Flagged, kept deleted |
| Item removed from the source | Removed, after the dependency check | Flagged, kept | Flagged, kept |
| Property the source does not supply, of those the merge compares | Cleared, after the user confirms the list | Kept | Kept |
| Any other property (i.e. a column's `custom_order`, the Model's parameters, `is_bypass_rls`) | Kept, no row | Kept, no row | Kept, no row |

Each source has its own compare set: the properties its supplies list holds, plus those phase 1 compares for it.
A new source never adds to another source's set, so mode a never clears a property that only another source supplies (i.e. dbt's RLS rules or `calendar` on a Databricks Model).
Phase 1, which serves Databricks, compares:

- each item's display name, description, synonyms, column type, aggregation, index type, hidden, `ai_context`, format and currency;
- a formula's expression;
- a join's condition, type and cardinality;
- the Model's description, filters and `join_progressive`.

Snowflake's set adds its reference questions (phase 2). dbt's adds its other column properties (additive, calendar and the rest) and the Table properties it merges: data type and RLS rules (phase 3).

Reference questions follow these item rules for every source, so a reference question added in ThoughtSpot is an item only in ThoughtSpot, and modes b and c keep it.

#### Spotter settings

No sync changes the Spotter setting or the Spotter instructions, in any mode. That is the user's requirement (the setting decided 2026-12-10, the instructions 2026-12-24).

- **The setting:** no mode touches `properties.spotter_config`, so it is never on mode a's clear list. The merge carries it from the export it read. An import without it turns Spotter on, so a sync that dropped it would change it.
- **The instructions:** a first build may write the source's instructions, since there is nothing yet to change. A resync keeps ThoughtSpot's instructions as they are. When the source's instructions differ from ThoughtSpot's, the report lists the difference for the user to apply by hand, and the merge writes nothing.

#### What counts as "no value"

A value is missing when it is null, an empty or whitespace-only string, or an empty list.
Zero and `false` are values, not missing.
An absent key reads differently on each side:

- **On the source side,** an absent key is no opinion, even for a property with a platform default. I.e. a dbt column with no `ts_hidden` tag says nothing about hiding.
- **On the ThoughtSpot side,** an absent key is the platform default, because export leaves defaults out. I.e. a column with no `is_hidden` key is visible.

- **In the base,** an absent key is read like the source side when asking whether the source changed. Compared with ThoughtSpot, it reads as the platform default.

So a user who un-hides a column the source hides has changed it: mode c keeps the column visible.

"No value" is different from "not supplied".
"Not supplied" means the source cannot express the property at all, and the supplies list decides it.
"No value" means the source can express it but left it empty.

A missing source value means "no opinion" in modes b and c, never "clear it".
The one exception needs a base: the source had a value at the last sync and now has none, and ThoughtSpot still holds that value.
Then the source cleared it on purpose, and the merge clears it too.
Without a base the merge cannot tell a deliberate clear from "no opinion", so it keeps ThoughtSpot's value and lists it in the report.

Synonyms take the union in modes b and c.
With a base, a synonym the source removed is removed, unless it was added in ThoughtSpot.
A synonym removed in ThoughtSpot stays removed while the base shows that it was there, even if the source still lists it.
Reference questions are keyed by their text, so they follow the synonym rules: with a base, an entry the source rewords or drops is removed, unless it was added in ThoughtSpot. Without a base, a reworded entry sits beside the old one, and the report lists both.

**Removal** runs `ts-dependency-manager`'s impact check first.
It stops if anything depends on the item: Answers, Liveboards, Views, Sets or Spotter feedback.
If the check cannot run, the item is kept.
Joins are the exception: nothing reports what uses a join, so a removed join is listed as "not checked". The user keeps it with an override, or accepts that an Answer using its path can fail. A join check waits until ThoughtSpot can report what uses a join.

The default is mode b, decided on 2026-12-04: the source is the truth for what it defines, and every other ThoughtSpot edit is kept.
Modes a and c are explicit choices.

#### Phase 1 differs

Phase 1 (PR #804) does not yet do all of the above. Each gap closes in the phase named:

| Gap in phase 1 | Closes in |
|---|---|
| Matches columns by `column_id` and joins by direction, with no source names for aliases (see "Matching") | Phase 2 |
| Adds back a synonym removed in ThoughtSpot | Phase 2 |
| Without a base, reads an absent ThoughtSpot key as no value, not the default. So mode c can hide a column ThoughtSpot shows, or change a measure's default SUM, with no "Needs a decision" row | Phase 2 |
| Does not check `ai_context` length after the merge | Phase 2 |
| Remembers no decisions: an override is given again on each run | Phase 2, with the control panel |
| Holds one compare set for every source | Phase 2, before a second source uses the engine |


### Last-sync store

After a successful import, the proposed bundle is saved as the next base, with the formula identity map.
One source feeds a Model, so a Model has one base.
The base is what the source said at the last sync, not what ThoughtSpot holds after import.
The merge rules compare the source's value now with its value last time; a base taken from ThoughtSpot would hold ThoughtSpot's own edits, and the next sync would undo them without reporting it.

The store also keeps the user's decisions (Part 4).
For the proof of concept it is a local file per Model: `~/.claude/semantic-sync/{profile}/{org}/{model_guid}.json`.
It can hold dbt's RLS rules, so it is written readable by its owner only.
A lost file degrades the next sync to two-way; it never blocks it.
A record older than the Model is worse than none: the next merge would read the last import as ThoughtSpot's own edits.
So the sync marks the record "import attempted" before its first write (in phase 1, `ts semantic backup` does it), and the record written after a successful import carries no mark.
A marked record is never the base: the merge is two-way, and warns.
The merge itself marks nothing, so a rerun, an override or a sync stopped before its import keeps the base.
In phase 1 a restore runs `ts semantic backup` too, so the record stays marked until the next successful import.
The mark is local too, so a sync run from another machine is not detected; the server-side store recommended below would fix that.

For the product, we recommend ThoughtSpot stores the last-synced version with the object, server-side.
That makes the three-way merge work for every user and every job, not only on one machine.

### How each source uses it

dbt has two paths. On Path Y, `ts dbt build-model` builds the Model. On Path N, ThoughtSpot's native sync builds it.

| Source | Proposed bundle from | Change |
|---|---|---|
| Snowflake | `ts snowflake build-model` output | The skill's update mode moves onto the engine, which fixes BL-319 |
| Databricks | its `build-model` output | Done in phase 1: the `--existing-guid` rebuild moved onto the engine |
| dbt, Path Y | `ts dbt build-model`, with a new option to emit TML without importing | Resync moves onto the engine. The skill keeps today's removal prediction and dependency check before `generate-sync-tml`, which still rewrites the Tables first; open item #7 stays open (risk 1) |
| dbt, Path N | ThoughtSpot's `generate-sync-tml` | See risk 1 |
| Link (all three) | `link_build` output | New update mode, BL-318; default mode b |

**Snowflake behaviour changes.**
Today's update mode documents "keep" for descriptions and never touches Data Model Instructions, but its code overwrites every edit (BL-319).
Under mode b, descriptions Snowflake supplies follow Snowflake.
Mode c is closest to the documented behaviour: it keeps edited descriptions, but still applies a source change nobody edited.
No mode writes Data Model Instructions on a resync (see "Spotter settings"); the report lists any difference.

**dbt profile.** A new `ts-profile-dbt` skill, on the existing profile pattern (`profile_ops.py` already has a `dbt-cloud` platform).
It holds today's Admin API fields, plus the Semantic Layer host and environment, and points to a token kept in the OS credential store.
It replaces the profile set-up built into `ts-convert-from-dbt`.

## Part 4: Control panel

One place, per ThoughtSpot instance, to manage every sync.
For the proof of concept it is a configuration file, `ts semantic` commands and a generated HTML page.
For the product, we recommend an admin page in ThoughtSpot, beside the server-side store.

It holds:

| Area | What the admin sees and sets |
|---|---|
| Sources | Each connected source: its kind, adapter, profile and last run. Credentials stay in the OS credential store |
| Models | Per Model: the source that feeds it, and its mode |
| Runs | Run one source, several or all, for one Model or many. A dry run shows the change report and imports nothing. History keeps every report |
| Decisions | One queue of "Needs a decision" rows across all Models. Each decision is remembered with both values, and asked again when either changes |
| Health | Sources not synced recently |

## Risks

1. **Native syncs write directly.** dbt's `generate-sync-tml` rewrites Tables on both dbt paths; it silently removes physical columns added in ThoughtSpot (open item #12). So for dbt the engine runs after it: back up, let the native sync import, then merge and re-import what the mode keeps. ThoughtSpot users briefly see the unmerged objects. The product fix is a native "propose, don't import" option; the same applies to the native Semantic View / Metric View import.
2. **Formula identity without a base.** Matching by id and expression can miss a renamed and edited formula. The report shows it as an addition and a removal, and the removal is checked for dependants first.
3. **Mode b reverts edits to what the source defines.** Under the default mode b, a description or display name edited in ThoughtSpot that the source also defines goes back to the source's value, with or without a base. Without a base, the report also cannot tell those edits from source changes, so every difference is "unknown origin". The report must list each one before import, and say that mode c keeps them.
4. **dbt link depends on dbt.** The dbt link waits until dbt's next semantic layer is public.

## Phases

The sources go in this order: Databricks, then Snowflake, then dbt (decided 2026-12-04).

1. **Merge engine, supplies lists, last-sync store; a Databricks update mode on it; the control panel's configuration file and status command.** Shipped in PR #804 on 2026-12-23, except the control panel's file and command.
2. **Snowflake update mode on the engine, fixing BL-319.** With it:
   - reference questions through the feedback object, after the two-user probe;
   - the Spotter instructions read for the report;
   - the control panel's configuration file, status command and remembered decisions;
   - the gaps listed under "Phase 1 differs".
3. **dbt resync on the engine, with Table merging and the post-import step; `ts-profile-dbt`.**
4. **Assessment and the capability matrix** for all three sources, after value checks for the Databricks and Snowflake cases.
5. **Link update mode (BL-318); dbt link** once dbt's next semantic layer is public.
6. Later: reverse sync; converting definitions from dbt's next semantic layer; context sources, if taken up (see Non-goals).

Each phase is its own pull request and leaves the skills working.

## Left to the builder

- The module layout inside ts-cli and the command flags.
- The change report's and control panel's exact layout, following the existing report templates.
- How each converter emits the common verdict field and its supplies list.
- Which test cluster and profiles the live checks use.
- Reuse what exists: the Spotter instruction get (`tools/ts-cli/ts_cli/audit/context.py`), the feedback read's none-or-unknown split (`tools/ts-cli/ts_cli/dependency/cascade.py`), and `ts semantic backup`, which checks and backs up the Model only today; phase 2 extends it to the feedback object and phase 3 to the Tables. Retire `ts snowflake diff` once the engine replaces it.

## Appendix: how we know it works

- **Offline:** engine tests from small TML fixtures, one scenario per row of the two mode tables, each run in all three modes, with and without a base. I.e. a Model with a renamed column, an added synonym, an `ai_context`, and a ThoughtSpot-only formula, resynced from a source that changed one description and removed one column.
- **Missing values:** each missing form (null, empty string, empty list) on each side; an absent key on each side, read as the rules above say; zero and `false`.
- **Keys:** a role-played dimension with two aliases of one Table, whose columns must keep their own descriptions.
- **Import:** a Model filter added in the source; an edit made in ThoughtSpot during review; a failed Model import, which must restore the Model, leave the feedback object as it is and leave the record marked; a Table edited in ThoughtSpot after the merge read it, which must stop the import; for dbt, a resync that still merges three ways.
- **Feedback:** a resync that changes one reference question, after which every business term and user entry must still be there with its access and author, read as a second user too; an entry added after the merge read the feedback, which must survive both a successful import and a failed one; a 400 with code 10002 whose message is not the no-feedback one, and any other answer that is neither entries nor that, after which no reference question is written and the Model still imports.
- **Objects beside the Model:** a Snowflake verified query changed in the source; a Databricks SQL View whose query changed.
- **Spotter settings:** the setting and the instructions unchanged in every mode, with Spotter on and off, from a source whose instructions changed.
- **Store:** a record marked "import attempted", which must not be used as the base.
- **Supplies:** for each source, every property in its supplies list compared, i.e. a dbt measure whose `ts_additive` tag was removed.
- **Decisions:** a remembered decision, asked again when the source's value changes and when ThoughtSpot's does; a dry run, which imports nothing.
- **The oracle is this document's mode tables, not today's code.** Today's Snowflake update mode overwrites (BL-319); phase 2 moves it off `build-model --existing-guid`. The test `test_with_existing_guid` stays, because `build-model` still stamps the guid.
- **Live:** one resync per source on a test cluster, in each mode, checking that every property the mode keeps survived.
