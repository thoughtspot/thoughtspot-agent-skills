---
name: ts-convert-from-powerbi
description: Convert or import a Power BI report into ThoughtSpot — parses the Power BI Project (.pbip) TMDL semantic model and PBIR report, generates Table + Model TML and Answers/tabbed Liveboards, translates DAX (including CALCULATE(ALL) → group_aggregate, and time-intelligence rebuilt with parameters), validates and imports. Direction is always Power BI → ThoughtSpot. Not for ThoughtSpot → Power BI or standalone TML exports.
metadata:
  category: Conversion
  platform: Power BI
  coverage: "references/coverage-matrix.md"
  summary: "Convert a Power BI project (`.pbip`: TMDL semantic model + PBIR report) into ThoughtSpot Table + Model TMLs and Answers/tabbed Liveboard, translating DAX measures and flagging time-intelligence for Spotter"
---

# Power BI Report → ThoughtSpot

Converts a Power BI Project into ThoughtSpot objects through the `ts powerbi` CLI: parse the
`.pbip` (TMDL model + PBIR report) → build Table + Model TML → build Answers and one tabbed
Liveboard → validate and import. Anything it cannot faithfully translate is flagged for a
human in the migration report, never silently downgraded.

Ask one question at a time for **dependent** decisions (where the next depends on the answer);
**batch independent** questions into a single prompt to keep the migration fast.

## References

| File | Purpose |
|---|---|
| [../../shared/mappings/powerbi/powerbi-formula-translation.md](../../shared/mappings/powerbi/powerbi-formula-translation.md) | DAX → ThoughtSpot formula and function mapping |
| [../../shared/schemas/thoughtspot-model-tml.md](../../shared/schemas/thoughtspot-model-tml.md) | Model TML structure + critical invariants |
| [../../shared/schemas/thoughtspot-table-tml.md](../../shared/schemas/thoughtspot-table-tml.md) | Table TML structure |
| [../../shared/schemas/thoughtspot-answer-tml.md](../../shared/schemas/thoughtspot-answer-tml.md) | Answer/visualization TML structure |
| [../../shared/schemas/thoughtspot-liveboard-tml.md](../../shared/schemas/thoughtspot-liveboard-tml.md) | Liveboard TML structure |
| [../../shared/schemas/thoughtspot-chart-types.md](../../shared/schemas/thoughtspot-chart-types.md) | Verified `answer.chart.type` enum |
| [../../shared/worked-examples/powerbi/sply-parameter.md](../../shared/worked-examples/powerbi/sply-parameter.md) | Time-intelligence (SPLY/YoY) via a Reference Date parameter |
| [../../shared/worked-examples/powerbi/calculate-all-to-group-aggregate.md](../../shared/worked-examples/powerbi/calculate-all-to-group-aggregate.md) | `CALCULATE(m, ALL(col))` → `group_aggregate` |
| [../../shared/worked-examples/powerbi/combo-dual-axis-custom-chart-config.md](../../shared/worked-examples/powerbi/combo-dual-axis-custom-chart-config.md) | Combo line + column dual axis |
| [../ts-profile-thoughtspot/SKILL.md](../ts-profile-thoughtspot/SKILL.md) | ThoughtSpot auth setup |
| [references/coverage-matrix.md](references/coverage-matrix.md) | Mapped/unmapped DAX + visual construct matrix |
| [references/open-items.md](references/open-items.md) | Known quirks / unverified items |

## Prerequisites

- ThoughtSpot profile configured — run `/ts-profile-thoughtspot` if not.
- `ts` CLI installed: `pip install -e tools/ts-cli`.
- A Power BI **Project (`.pbip`)** folder on disk (TMDL + PBIR). A binary `.pbix` must be
  saved as `.pbip` in Power BI Desktop first (Windows; one-time), or extracted with
  `pbi-tools extract`.
- The source tables already exist in a warehouse and a ThoughtSpot connection exposes them.
  This skill creates ThoughtSpot *logical* objects (Table, Model, Answers, Liveboard) over
  existing physical tables; it does not load data. For a demo, synthetic tables aligned to
  the model can be provisioned from a schema-only manifest with
  `ts load databricks --source <schema.json> --profile <p> --catalog <CAT> --schema <SCH> --generate-sample`
  (or `ts load snowflake … --generate-sample`). Both loaders refuse a schema-only source
  without `--generate-sample`.

## Core rule — tiles come from the tool, never by hand

Every Answer/Liveboard tile is produced by `ts powerbi build-liveboard`. **Never hand-author
answer or liveboard TML, and never hand-edit a tile's `search_query`, `answer_columns`, or
chart block.** A hand-authored tile fails in one of two silent ways: a raw column reference
(e.g. `[Month]` instead of the `Month(Date)` bucket) fails at render with *"No data source
found for the query"*; and a chart tile with **no axis config** *loads data* (the board returns
200) but draws a **blank chart**. Either way the board looks done and shows empty tiles. If a
tile needs a measure that is not in the model yet, the fix is to add that measure to the
**model** (Step 3) and re-run `build-liveboard` — not to draw the tile by hand. Linting the
liveboard TML (Step 4, before import) catches the missing-axis case, and `ts tml verify-render`
(Step 4, after import) catches both, so a board that does not truly render is never handed over.

## Workflow

### Step 0 — Parse
```bash
ts powerbi parse <path-to-.pbip> --output /tmp/pbi_model.json
```
Emits tables, columns, measures, relationships, pages, visuals. Read it; note any warnings
(the parser flags what it could not read rather than guessing).

### Step 1 — Build the model

> **MANDATORY (I7) — before classifying any DAX measure as untranslatable, open
> [`../../shared/mappings/powerbi/powerbi-formula-translation.md`](../../shared/mappings/powerbi/powerbi-formula-translation.md)
> and check its Direct, Pattern rewrites, and Rebuilt-via-a-parameter tables. Do not decide
> from syntax alone.**
> See `../../shared/schemas/ts-model-conversion-invariants.md` (I7).

```bash
ts powerbi build-model <path-to-.pbip> --connection "<TS connection>" \
  --db <DATABASE> --schema <SCHEMA> --model-name "<Model name>" --output out/ \
  [--overrides overrides.json] [--lower-db-table]
```
Emits Table TMLs + Model TML + `mapping.json`. Joins carry the file's real cardinality; DAX
measures/calc-columns become formulas (`[formula_<name>]` id-references, topologically
ordered, with a cascade that flags anything depending on an un-migrated measure). Aggregation
follows `summarizeBy` (AVG vs SUM). Time-intelligence / point-in-time / iterators are flagged
NEEDS REVIEW — never faked. Read `mapping.json`.

### Step 2 — Validate & import the model

> **R1 — approve any change of meaning.** If a converted formula was edited by hand during this
> run to get past an import error, a lint finding or a number mismatch, and its meaning now differs
> from the source, list each one before import: the source expression, the formula, and the
> difference in one line. Wait for the user to approve each. Look for a form that keeps the source's
> meaning first. See [R1](../../shared/schemas/ts-model-conversion-invariants.md#r1--a-formula-whose-meaning-differs-from-the-source-is-approved-before-import).

Lint and import the tables + model, VALIDATE_ONLY first, then real:
```bash
ts tml lint --dir out/ --pattern '*.tml'
ts tml import --dir out/ --pattern '*.table.tml' --pattern '*.model.tml' --order tableau \
  --profile <name> --policy VALIDATE_ONLY
ts tml import --dir out/ --pattern '*.table.tml' --pattern '*.model.tml' --order tableau \
  --profile <name>
```
`ts tml lint` and `ts tml import` take files only through `--file` / `--dir`, never as
bare arguments. `--pattern` keeps `mapping.json` out (`--dir` alone reads every `.json`
file as a document) and any liveboard from an earlier run; `--order tableau` sends the
Tables before the Model.
If the engine rejects a formula, drop it (and any column that depends on it) and re-import —
what lands is guaranteed to work, and the report records what was pruned.

### Step 3 — Resolve the hard tail INTO the model (before the liveboard)
The liveboard tiles reference these measures, so they must exist in the model **first**.
Building the liveboard against a model still missing them is exactly what produces blank,
non-rendering tiles — resolve them here, re-import (Step 2), and only then build the liveboard.

- **`CALCULATE(m, ALL(dims))`** → `group_aggregate` (worked example) — already emitted by Step 1.
- **SAMEPERIODLASTYEAR / YoY** are flagged NEEDS REVIEW, never faked. Rebuild them
  deterministically with `ts powerbi build-timeintel` — it emits a `Reference Date` parameter
  plus `sum_if` reference-year / SPLY / YoY / YoY% measures (the pattern verified live; it is
  **measure-based**, so the tiles that reference them render — a hand-authored period-comparison
  tile does not) and merges them into the model TML:
  ```bash
  ts powerbi build-timeintel --specs timeintel.json --date-column "<Date column>" \
    --model out/*.model.tml
  ```
  `timeintel.json` is `[{"base_name": "New Hires", "base_expr": "[formula_isNewHire]"}, ...]`,
  where `base_expr` is the base measure's row-level body (from `mapping.json`); add
  `sply_name` / `yoy_name` / `yoy_pct_name` to match the source measure names so the author's own
  `YoY % Change` measures cascade through the id-references. **Verify the per-period numbers
  against the Power BI source before adopting** — the helper never invents numbers. For a
  one-off exploratory answer, `ts spotter answer` drafts the native `vs` period comparison.
- Re-import the model (Step 2). Do **not** proceed to the liveboard until every measure a tile
  will reference exists in the model.

### Step 4 — Build, import & VERIFY the liveboard
```bash
ts powerbi build-liveboard <path-to-.pbip> --model-name "<Model name>" --output out/
ts tml lint --dir out/ --pattern '*.liveboard.tml'      # pre-import: flags any blank chart tile
ts tml import --dir out/ --pattern '*.liveboard.tml' --profile <name>
ts tml verify-render <liveboard-guid> --profile <name>   # REQUIRED gate; exit 1 = broken board
```
`build-liveboard` emits renderable tiles: report pages become tabs (PBI `pageOrder`; a Tooltip
page is dropped), role-aware axes (Category → x, Series/Legend → color, matrix Rows/Columns →
pivot, measures → y), a month column becomes a monthly date bucket (`Month(Date)`), and every
chart carries its axis config. **`ts tml verify-render` is a required gate, not optional.** It
also fails on a chart tile with no axis config (`blank_chart_tiles`) — a board can return data
yet draw blank. If
it reports `ok:false` it names the failing tile(s); the cause is almost always a tile
referencing a measure not in the model (return to Step 3) or a hand-edited tile. Fix the model
or re-run `build-liveboard` — never hand-edit the tile TML to silence the error.

### Step 5 — Migration report
`mapping.json` accounts for every table, measure, and visual with a status (Migrated /
Approximated / NEEDS REVIEW / Skipped). Note whether `verify-render` passed. Hand it to the
user as the deliverable.

---

## Changelog

| Version | Date | Summary |
|---|---|---|
| 1.2.2 | 2026-12-02 | **DAX rewrites skip string literals and names, and a measure with a comment is refused (ts-cli v0.228.4, BL-611, BL-675).** In a measure without comments the rewrites skip a string and a `[name]`, so a filter on `"a && b"`, `"a  b"` or `"[Amount]"` compares against that value and `T[NOT]` names its column. A measure carrying a `//`, `--` or `/* */` comment is NEEDS REVIEW: remove the comment and convert again. A multi-member IN set inside `IF` and a comma inside a string now translate where they were NEEDS REVIEW. A `CALCULATE` in a measure holding an IN set or a comma-bearing string, and a name holding `[` or `]`, stay NEEDS REVIEW. A `[name]` holding `CALCULATE(` can still reach the `CALCULATE` rewrites (BL-675). |
| 1.2.1 | 2026-11-27 | **A change of meaning needs approval (R1, BL-640).** If a converted formula was edited by hand during the run to get past an import error, a lint finding or a number mismatch, and its meaning now differs from the source, the step before import lists each one (source, formula, the difference) and waits for the user to approve it. The rule is in `ts-model-conversion-invariants.md` R1. |
| 1.2.0 | 2026-11-27 | **Gated distinct-count measures convert instead of being flagged.** `CALCULATE(DISTINCTCOUNT(t[k]), <filters>)` and the `VAR`/`VAR`/`RETURN a/b` ratio over two of them now emit `unique_count_if`, via `ts_cli/powerbi/gated.py`, which `translate_dax` consults only where it would otherwise give up. **Approximated, never Migrated:** CALCULATE replaces an existing filter on the filtered column while `unique_count_if` ANDs with it, so the two differ whenever the query filters that column (grouping, a slicer, a page or Liveboard filter), and `DISTINCTCOUNT` counts a blank key that `unique_count_if` ignores. Measures only; a calculated column stays NEEDS REVIEW. Each filter must be exactly `t[c] = <literal>`, `t[c] IN {<literals>}`, `NOT ISBLANK(t[c])` or `USERELATIONSHIP(t[a], u[b])`; any other filter, a wrapped CALCULATE, a nested CALCULATE on the same column, a column off the home table, a DAX comment, a VAR defined twice, a filter on `0` or `""`, or a mixed set holding a non-integer number keeps its NEEDS REVIEW. On the main path, text the earlier splitter read differently at a call the translator splits (a multi-member IN set as an argument of `IF`/`AND`/`OR`/`DIVIDE`/`ROUND`/`CALCULATE`, a string or name whose comma, paren or bracket throws it off) stays NEEDS REVIEW as before (BL-611); a gated measure whose string literal an earlier rewrite changed is refused. These stay NEEDS REVIEW too: an IN set whose result is negated or compared (under NOT, a comparison or `ISBLANK`, directly or through IF's then/else; BL-610); an `IN` not followed directly by `{`; an IN set beside a comment; a mixed string-and-number set; a set member that is not a literal (a row constructor); and a `CALCULATE(<agg>, …)` holding an IN set, a `,` `(` `)` `[` `]` inside a string, a `[column]` whose parens do not nest, or a stray `]` (BL-609). ts-cli v0.227.0. |
| 1.1.13 | 2026-11-08 | **Distinct counts are formulas, and `DISTINCTCOUNT` counts a blank key (ts-cli v0.212.0, BL-447, BL-540).** A column summarised by `distinctCount` was a `COUNT_DISTINCT` column, which ThoughtSpot stores as an attribute on a text key; the column now stays an attribute under its own name, so a visual grouping by it still groups, and the Model gains a separate formula column `<column> (Distinct Count)`, which a visual summarising the column binds to. DAX `DISTINCTCOUNT` counts a BLANK key as one value while `unique count` ignores NULL (live-probed), so both emit `(unique count(x) + max(if (isnull(x)) then 1 else 0))`, marked **Approximated** with a note: a dimension row with no matching facts is blank in Power BI and 1 here. `DISTINCTCOUNTNOBLANK` → `unique count(x)` (was unmapped) |
| 1.1.12 | 2026-11-08 | The demo-provisioning note names `--generate-sample`: `ts load databricks` now refuses a schema-only source without it, as `ts load snowflake` already did (ts-cli 0.210.0, BL-550). Version may be renumbered at merge (another open branch takes 1.1.11) |
| 1.1.10 | 2026-11-08 | **The lint gate runs (BL-545).** Steps 2 and 4 passed TML files to `ts tml lint` and `ts tml import` as bare arguments, which neither command accepts (exit 2, "Got unexpected extra argument(s)"), so no model invariant was ever linted on this path. Both now read `--dir out/` filtered by `--pattern`, which also keeps `mapping.json` out of the import, and the model import uses `--order tableau` so the Tables go before the Model. VALIDATE_ONLY still runs first |
| 1.1.9 | 2026-11-04 | **Measure formulas declare an aggregation.** Every MEASURE formula column, time-intelligence measures included, now carries `aggregation:` (`spotql_ops.formula_aggregation`): SUM for an aggregate DAX measure, where ThoughtSpot ignores it, and for a bare `group_aggregate` the re-aggregation its inner aggregate implies (AVERAGE for an average, an inner `[formula_X]` measure resolved first). Ruled required by the product owner; the importer accepted it absent, so earlier Models still import (BL-509). |
| 1.1.8 | 2026-10-22 | **Many-to-many relationships are no longer emitted as joins (BL-397).** ThoughtSpot rejects a `MANY_TO_MANY` Model join at import (error 14528), so a Power BI many-to-many relationship made the whole Model fail. It is now left out and flagged NEEDS REVIEW, pointing at a warehouse bridge table; emitting it as `MANY_TO_ONE` instead would have fanned out and inflated totals silently. `ts tml lint` gains I20 to catch the shape anywhere. |
| 1.1.7 | 2026-10-07 | **DAX keywords are never table names (ts-cli v0.171.0, BL-375).** `NOT [Measure]` kept its `NOT` — it had become the bare measure, flipping the boolean — and `VAR … RETURN` is NEEDS REVIEW again |
| 1.1.6 | 2026-10-07 | **A quoted table name with an apostrophe is read whole (ts-cli v0.169.0, BL-369).** DAX `SUM('Bob''s Sales'[x])` translated to `sum('Bob'[s Sales::x])`; it is now `sum([Bob's Sales::x])`. Table qualifiers are read by a linear scanner that skips `"…"` literals |
| 1.1.5 | 2026-10-07 | **Quote-bearing literals and `a * b / c` are exact (ts-cli v0.165.0, BL-365).** A DAX literal with a quote is emitted double-quoted (it was `'it''s'`, read as two quotes), a DAX `""` is one double quote, and every product under a division is bracketed (`a * b / c` is read as `a * ( b / c )`) |
| 1.1.4 | 2026-10-06 | **`ROUND` uses the shared increment conversion (ts-cli v0.156.0, BL-331).** Behaviour is unchanged except that 11+ decimal places no longer emit a malformed increment (`0.`) |
| 1.1.3 | 2026-09-22 | **I7 untranslatable gate added.** Step 1 flagged DAX measures NEEDS REVIEW / Skipped with no instruction to open [powerbi-formula-translation.md](../../shared/mappings/powerbi/powerbi-formula-translation.md) first. Now gated by `check_i7_gate.py`, which requires the literal `MANDATORY (I7)` marker in a blockquote citing this skill's own dialect mapping and the invariants doc (2026-09-22 audit finding 9.3). |
| 1.1.2 | 2026-08-03 | Render-robustness follow-up: lint the liveboard TML **before** import (Step 4) and let `ts tml verify-render` fail on the blank-chart case. A chart tile emitted with a type but no `chart.axis_configs` (or `custom_chart_config`) imports cleanly and **returns data (HTTP 200) yet draws blank** — the exact hole a hand-authored board fell through (a real board came back with 3 of 4 tiles blank). `ts tml lint` now flags such a tile pre-import and `verify-render` reports it under a new `blank_chart_tiles` field and exits non-zero, so a board that loads data but does not truly render can no longer pass the gate. Core rule reworded to name both failure modes (raw column → "No data source found"; no axis config → 200-but-blank). ts-cli v0.131.0. |
| 1.1.1 | 2026-07-30 | **BL-171 — `_DAX_FUNC` stops emitting seven non-existent or wrong-meaning ThoughtSpot names (ts-cli v0.126.1).** `TRIM`/`UPPER`/`LOWER` mapped to bare `trim`/`upper`/`lower`, `HOUR`/`MINUTE`/`SECOND` to bare `hour`/`minute`/`second`, and `DISTINCTCOUNT` to `unique_count` — **none of those seven names exists in the ThoughtSpot formula parser** (live-disproved on se-thoughtspot: `upper`/`lower` 2026-06-13, the rest 2026-07-30), so every affected measure failed at import with `error_code 14516`. Now: `TRIM`/`UPPER`/`LOWER` → `sql_string_op("TRIM({0})", …)` pass-throughs (via the shared `wrap_passthrough_calls`), `HOUR` → `hour_of_day`, `DISTINCTCOUNT` → `unique count` (with a space), and `MINUTE`/`SECOND` are **flagged NEEDS REVIEW** rather than faked — ThoughtSpot has no minute/second extractor and the warehouse dialect isn't known at this layer. Separately, `MONTH` mapped to `month`, which exists but returns the month **name**; DAX `MONTH()` is numeric, so the target is `month_number` — a wrong *number*, not a failed import. Coverage matrix updated; 9 new tests; existing `test_distinctcount_maps_to_unique_count` had asserted the wrong expectation and is corrected. **All emitted forms live-verified on se-thoughtspot 2026-07-30** (`VALIDATE_ONLY`, nothing persisted). |
| 1.1.0 | 2026-07-27 | Render-robustness: require `ts tml verify-render` as a gate after import; resolve the time-intelligence hard tail INTO the model before building the liveboard, via the new deterministic `ts powerbi build-timeintel` (Reference-Date SPLY/YoY measures, the live-verified measure-based pattern); add the "tiles come from the tool, never by hand" core rule (a hand-authored tile imports but fails to render with "No data source found") |
| 1.0.0 | 2026-07-16 | Initial release — `ts powerbi` parse / build-model / build-liveboard |
