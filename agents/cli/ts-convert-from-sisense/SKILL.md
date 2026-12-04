---
name: ts-convert-from-sisense
description: Convert or import a Sisense dashboard into ThoughtSpot — parses a captured OFFLINE Sisense bundle JSON ({dashboard, widgets, datamodel}), generates Table + Model TML and Answers/tabbed Liveboard, translates JAQL (aggregations + the deterministic formula subset), validates and imports. Direction is always Sisense → ThoughtSpot. Not for ThoughtSpot → Sisense, and not a live Sisense fetch — the input is a bundle already on disk.
metadata:
  category: Conversion
  platform: Sisense
  coverage: "references/coverage-matrix.md"
  summary: "Convert a captured offline Sisense bundle (`{dashboard, widgets, datamodel}`) into ThoughtSpot Table + Model TMLs and Answers/tabbed Liveboard, translating JAQL aggregations and the deterministic formula subset"
---

# Sisense Dashboard → ThoughtSpot

Converts a captured Sisense bundle into ThoughtSpot objects through the `ts sisense` CLI:
parse the offline bundle JSON (`{dashboard, widgets, datamodel}`) → build Table + Model TML →
build Answers and one tabbed Liveboard → validate and import. Anything it cannot faithfully
translate is flagged for a human in the migration report (`mapping.json`), never silently
downgraded.

The input is an **offline bundle already on disk** — there is no live Sisense REST fetch
(that is an open item). Capture `{dashboard, widgets, datamodel}` from Sisense first, then
point the CLI at that file.

Ask one question at a time for **dependent** decisions (where the next depends on the answer);
**batch independent** questions into a single prompt to keep the migration fast.

## References

| File | Purpose |
|---|---|
| [../../shared/mappings/sisense/sisense-formula-translation.md](../../shared/mappings/sisense/sisense-formula-translation.md) | JAQL → ThoughtSpot formula and function mapping |
| [../../shared/schemas/thoughtspot-model-tml.md](../../shared/schemas/thoughtspot-model-tml.md) | Model TML structure + critical invariants |
| [../../shared/schemas/thoughtspot-table-tml.md](../../shared/schemas/thoughtspot-table-tml.md) | Table TML structure |
| [../../shared/schemas/thoughtspot-answer-tml.md](../../shared/schemas/thoughtspot-answer-tml.md) | Answer/visualization TML structure |
| [../../shared/schemas/thoughtspot-liveboard-tml.md](../../shared/schemas/thoughtspot-liveboard-tml.md) | Liveboard TML structure |
| [../../shared/schemas/thoughtspot-chart-types.md](../../shared/schemas/thoughtspot-chart-types.md) | Verified `answer.chart.type` enum |
| [../../shared/worked-examples/sisense/numeric-range-filter-to-chip.md](../../shared/worked-examples/sisense/numeric-range-filter-to-chip.md) | Dashboard numeric-range filter → Liveboard filter chip preset |
| [../../shared/worked-examples/sisense/date-bucket-granularity.md](../../shared/worked-examples/sisense/date-bucket-granularity.md) | Sisense date `level` → ThoughtSpot date bucket |
| [../ts-profile-thoughtspot/SKILL.md](../ts-profile-thoughtspot/SKILL.md) | ThoughtSpot auth setup |
| [references/coverage-matrix.md](references/coverage-matrix.md) | Mapped/unmapped JAQL + widget construct matrix |
| [references/open-items.md](references/open-items.md) | Known quirks / unverified items |

## Prerequisites

- ThoughtSpot profile configured — run `/ts-profile-thoughtspot` if not.
- `ts` CLI installed: `pip install -e tools/ts-cli`.
- A captured **offline Sisense bundle JSON** on disk — a single `{dashboard, widgets,
  datamodel}` object. The datamodel side (`datasets[].schema.tables[]` + `relations[]`) is
  what the model path needs; `dashboard` + `widgets` drive the liveboard. There is **no live
  Sisense fetch** — assemble the bundle from a Sisense export first (open-item #3).
- The source tables already exist in a warehouse and a ThoughtSpot connection exposes them.
  This skill creates ThoughtSpot *logical* objects (Table, Model, Answers, Liveboard) over
  existing physical tables; it does not load data.

## Workflow

### Step 0 — Parse
```bash
ts sisense parse --input <bundle.json> --output /tmp/sisense_inv.json
```
Emits tables, columns, relations (from the datamodel) plus a best-effort parse of widgets
and dashboard filters. Read it; note any `warnings` (the parser flags what it could not
confidently read rather than guessing).

### Step 1 — Build the model

> **MANDATORY (I7) — before classifying any JAQL formula as untranslatable, open
> [`../../shared/mappings/sisense/sisense-formula-translation.md`](../../shared/mappings/sisense/sisense-formula-translation.md)
> and check its "Aggregations — plain JAQL `agg`" table, its `FUNCTION_MAP` function table, and the
> Approximated table. Do not decide from syntax alone.**
> See `../../shared/schemas/ts-model-conversion-invariants.md` (I7).

```bash
ts sisense build-model --input <bundle.json> --connection "<TS connection>" \
  --database <DATABASE> --schema <SCHEMA> --model-name "<Model name>" --out out/ \
  [--join-type LEFT_OUTER] [--lower-db-table] [--overrides overrides.json]
```
Emits Table TMLs + Model TML + `mapping.json`. Every join runs from the fact (MANY) side to
the dimension (ONE) side — the side carrying more distinct join keys is the fact, then fewer
shared keys, more measures, more relations, and table name — and carries the relation's
cardinality (default MANY_TO_ONE). The same bundle always yields the same join graph. Plain JAQL aggregations map via the aggregation map
(`sum`→SUM, `avg`→AVERAGE, …); calculated-column formulas translate through the deterministic
JAQL subset. Window / time-intelligence / population-stats / R are flagged NEEDS REVIEW —
never faked. `--lower-db-table` lowercases `db_table` for Databricks (folds unquoted names).
Read `mapping.json`.

#### When a Sisense table becomes a hand-written SQL view
The CLI does not emit SQL views. When you rebuild a Sisense custom table or cube as a
ThoughtSpot SQL view that `UNION`s timestamp columns from several sources, cast every
timestamp branch to one type. On Snowflake a union of `TIMESTAMP_NTZ` with `TIMESTAMP_TZ`
fails, and one of NTZ with `TIMESTAMP_LTZ` succeeds but reads the NTZ values in the session
time zone; Databricks behaves like the LTZ case. A plain `::TIMESTAMP_NTZ` cast keeps each
value's wall-clock time and drops its offset, so when the sources carry different offsets
convert first: `CONVERT_TIMEZONE('UTC', col)::TIMESTAMP_NTZ` on Snowflake (open-item #10).

### Step 2 — Validate & import the model

> **R1 — approve any change of meaning.** If a converted formula was edited by hand during this
> run to get past an import error, a lint finding or a number mismatch, and its meaning now differs
> from the source, list each one before import: the source expression, the formula, and the
> difference in one line. Wait for the user to approve each. Look for a form that keeps the source's
> meaning first. See [R1](../../shared/schemas/ts-model-conversion-invariants.md#r1--a-formula-whose-meaning-differs-from-the-source-is-approved-before-import).

Lint locally first (structural invariants the server accepts silently), then import:
```bash
ts tml lint --dir out/ --pattern '*.tml'
ts tml import --dir out/ --pattern '*.table.tml' --pattern '*.model.tml' --order tableau \
  --policy ALL_OR_NONE --profile <name>
```
`--order tableau` imports tables before the model. `--pattern` keeps `mapping.json` out:
`--dir` alone reads every `.json` file in `out/` as a document, and under `ALL_OR_NONE` one
document that is not TML would put the whole import at risk. If the engine rejects a formula, drop it
(and any column that depends on it) and re-import — what lands is guaranteed to work, and the
report records what was pruned.

### Step 3 — Build the liveboard
```bash
ts sisense build-liveboard --input <bundle.json> --model-name "<Model name>" --out out/ \
  [--model-fqn <model-guid>] [--report-name "<Liveboard name>"] \
  [--connection "<TS connection>"] [--database <DATABASE>] [--schema <SCHEMA>] \
  [--join-type LEFT_OUTER] [--lower-db-table] [--overrides overrides.json]
```
Widgets become Answers on the tabbed Liveboard: the Sisense widget type picks the chart
(`chart/column`→COLUMN, `indicator`→KPI with a y axis, `tablewidget` and
`tablewidgetagg`→GRID_TABLE, …); JAQL panels map to roles (Categories→x, Break-by→color,
Values→y); a date `level` becomes a matching date bucket (`months`→MONTHLY) so it sorts
chronologically; a per-attribute top-N is baked into the widget answer; hidden (`disabled`)
panel items are left out (`--target-model` reports them NEEDS REVIEW). The dashboard filter
bar becomes cross-viz Liveboard filter chips (member→`in`, exclude→`not in`, numeric
range→GE/GT/LE/LT/BW_INC/BW/EQ — see the worked example).

Widget measures become **Answer formulas** (rules in the mapping doc, "Widget measures →
Answer formulas"):
- a **measured value** `(count([id]), [Status])` → `group_aggregate ( unique_count_if (
  [Status] = 'HIRED' , [id] ) , … , query_filters ( ) - { [Status] } )`: its own filter
  replaces any filter on that column, as in Sisense. A measured value whose filter is missing
  from the bundle is NEEDS REVIEW, not read as "all";
- a **widget filter** goes into the search, through the same allowlist as `--target-model`
  (a date value, an aggregate filter or an unread filter key is NEEDS REVIEW). On a column
  that also has a dashboard filter, the widget's filter wins in Sisense, so it goes inside
  each measure, which drops the Liveboard filter on that column; a widget with no measure
  is NEEDS REVIEW there;
- **`metadata.ignore`** (dashboard filters the widget does not take) → `group_aggregate ( agg ,
  { } , query_filters ( ) - { [col] } )`, and `ignore.all` → `group_aggregate ( agg , { } , { } )`
  (`query_groups ( )` instead of `{ }` on a grouped chart); the widget's own filter on a
  dropped column moves inside the measure so it is not dropped with it;
- a **pivot** with no Columns panel, or whose Columns dimension has a member list, is emitted as
  a flat GRID_TABLE (one conditional measure per member): PIVOT_TABLE refuses a large unfiltered
  result. A pivot whose column values are unknown, or are date members, is kept and noted:
  flatten it by hand if its rows are high-cardinality.

Each Answer is emitted via the shared emitter's `build_answer` using the Sisense-resolved
chart type directly, so the widget-type mapping wins and the Approximated / NEEDS REVIEW
signal survives into the report (a widget that can't be mapped is flagged, never silently
downgraded). Lint, then import the emitted TML:
```bash
ts tml lint --dir out/ --pattern '*.tml'                 # now includes the liveboard
ts tml import --dir out/ --pattern '*.tml' --order tableau --policy ALL_OR_NONE --profile <name>
ts tml verify-render <liveboard-guid> --profile <name>    # post-import gate; exit 1 = broken board
```

> **Why lint again here.** Step 2's lint runs before the liveboard is emitted, so it
> cannot see the tile — the same ordering gap found in the Qlik skill (audit finding
> 17.3). This converter routes through the shared `build_answer`, which already sets
> `axis_configs`, so nothing is expected to fire; the gate is here so a future change to
> the shared emitter cannot ship blank boards unnoticed.

### Step 3 (alternative) — Bind to an EXISTING Model

Use this instead of Steps 1–3 when the Model already exists — designed by hand, or built
earlier from the same warehouse — and the dashboards must land on it. Export the Model WITH its
`obj_id` (the only exact viz binding: a Model can carry a custom obj_id no name derivation
reproduces) and its Tables (`--associated`: their `db_column_name` maps the warehouse columns a
Sisense dim names onto Table columns a designer may have renamed), then build against it:

```bash
ts tml export <model-guid> --include-obj-id --associated --profile <name> > target-model.json
ts sisense build-liveboard --input <bundle.json> --target-model target-model.json --out out/ \
  [--drill <drill-dashboard>.dash ...] [--overrides overrides.json] [--report-name "<name>"]
```

What it does, all deterministic:

| Sisense | ThoughtSpot |
|---|---|
| `[Table.column]` | The Model column exposing exactly that table instance + column. A role-playing copy (two date tables, two copies of one dimension) resolves by name, else by the **foreign-key column** the Sisense relation uses — never by bare column name |
| `count` (a DISTINCT count) | `unique count [X]`; over a key the Model hides, the Model formula `unique count ( [inst::col] )` |
| Widget-level filter | Search filter: members `[X] = 'a' [X] = 'b'` (ORed), excludes `[X] != 'a'` (ANDed), ranges `>= > <= <`. Never `in (...)` / `not in (...)` — search ignores both silently |
| WidgetsTabber (daily/weekly/… tabs) | The active tab's widget only, grain suffix dropped from its title; a hidden tab that is the same chart (type, fields, filters) at another date level is the chart's own date-bucket control, reported `Merged`. Any other tab becomes a tile of its own |
| Top / bottom N | `top N` / `bottom N` after every filter, when it ranks the widget's only dimension by its only measure (ThoughtSpot ranks the filtered rows wherever the token sits, live-verified) |
| Disabled widget or dashboard filter | Not applied (it is off in Sisense); reported |
| Value / axis titles | `custom_name` |
| Number display (full values) | Every measure column gets a full-value NUMBER format (no `K`/`M` abbreviation); `%` columns and Model columns with their own format (a percent pattern, a currency) keep theirs |
| Rich-text widget, tab-set title | Section-header note tile |
| Columnar layout | Tile grid (rows fill 12 columns; a merged tab's width goes to the kept one) |
| Jump-to-dashboard drill | A details table from the drill dashboard's first widget with fields (pass it with `--drill`), keeping that widget's own filters and the filters every source widget shares; users narrow it with right-click → Filter |
| Dashboard filter (a cascading group gives one chip per level) | Chip (`oper: in` / `not in`, top-level `values`). A chip on a column a tile filters itself lists that tile in `excluded_visualizations` (in Sisense the widget's own filter takes priority; a ThoughtSpot chip would replace it), and so does a widget set to ignore that filter. A range filter becomes a `generic_filter`. A dimension with several role copies binds to the copy reaching the most tiles, then the shortest join path |

The rule is an allowlist, at every level on both sides. On the Sisense side every key of the
dashboard, each widget (with its `options`, `style` and `metadata`, and its panel names), each
panel item, filter and data-model table is read, presentation only, or at its default; anything
else, including a widget or dashboard script, is reported. On the Model side the converter reads
the Model's `filters`, `join_progressive`, each join's `type`, its column properties and its
Tables' warehouse tables. Whatever is not read or not verified to match Sisense is **NEEDS REVIEW**
in `out/migration-report.json` with the reason, on the chip AND on every tile it affects. An
unread setting is reported, never guessed at. That includes:

- a filter it cannot carry: relative-date, unrecognised settings, any date value (no search form
  for one is verified), a null or backslash value, two filters on one column, any range chip
  (not yet verified on a live Liveboard);
- a top/bottom N that does not rank the widget's only dimension by its only measure;
- a role-played table whose copy Sisense would join differently, or cannot be decided;
- a drill dashboard's own filters, or a source filter the drill table does not carry;
- a second aggregation of one column, an aggregation differing from the Model formula it binds,
  a quick function (e.g. Contribution), a disabled plotted field, a secondary value, a percent
  display on a column with no format, a weekly bucket with a Sisense week start;
- a chip a tile receives differently than in Sisense: Highlight mode on a plotted column, a
  different role-played copy, or a tile whose facts or path cannot be determined;
- a table the widget's facts cannot reach, and an override naming a column the Model lacks;
- a widget or dashboard script (a drill dashboard's too), a pivot's grand totals, a pie's
  "Others" slice, a plugin's settings, an accumulating cube build, a data-model, dataset, relation
  or jump-to-dashboard setting, or any other key the allowlist does not list;
- Model-level `filters` or `constraints`, `join_progressive` off or unset, row-level security
  bypassed, a join the converter does not read (`joins_with`, `referencing_join`, a condition other
  than column-equals-column), and on a tile's path a join that is not `INNER` (a Sisense relation
  is INNER by default) where the tile shows the rows that join keeps;
- a column property that changes aggregation (`is_additive`, `is_attribution_dimension` off), a
  formula reading a parameter (directly or through the formulas it references), a Table setting
  not read (`rls_rules`, a pre-aggregated measure), and a Sisense table reading another warehouse
  table than the Model's Table (or custom SQL, a row filter or an unread setting on the Sisense
  table).

Each tile's plotted fields are accounted for: every one becomes a column or is named in the
tile's note. A binding the checks could not confirm stays on the tile with its row NEEDS REVIEW,
so the tile shows what the converter found.

```json
{"field_map":  {"[legacy_events.event_id]": "Event Count",
                "[fact.case_id_]": {"count": "Case Count", "countduplicates": "Case Row Count"}},
 "filter_map": {"[visits.is_started]": [{"when": {"members": ["1"]}, "search": "[Visit Started?] = true"},
                                        {"when": {"members": ["0"]}, "search": "[Visit Started?] = false"}]},
 "connections": {"<Sisense connection>": "<ThoughtSpot connection>"}}
```

`field_map` binds a Sisense dim to a Model column (a source table the connection cannot see). An
entry is one column, or a map from Sisense aggregation to column (`""` for the plain column, as
a grouped field or a filter) when one dim is plotted under several aggregations. `filter_map`
replaces a Sisense filter with a search fragment (a filter on a key the Model hides), for the condition
it states: a plain fragment is used only when every filter on that dim has one condition, and never
for an `all` filter. A filter with an aggregation, or with a setting the converter does not read,
is never replaced: it stays NEEDS REVIEW. `connections` declares that a Sisense connection reaches the same warehouse as a
ThoughtSpot one; until it does, every tile is NEEDS REVIEW. Overrides go
through the same checks as a native binding: a mapped formula measure must compute the Sisense
aggregation itself, a grouped field cannot map onto a measure, two fields sharing one column are
reported, and a `filter_map` fragment must be `[column] op value` terms (`=`, `!=`, `<`, `<=`, `>`,
`>=`) on columns that are neither a measure nor a date: no `in (...)` (search ignores it), no bare
column (it would change the grain). A Sisense formula field is not mapped: add its measure to the Model and bind it
by hand. Typical causes: a Sisense table missing from the Model, a hidden key, a filter the Model
expresses as a flag.

**Gate before import:** every NEEDS REVIEW row in `migration-report.json` is either resolved
(an override, a Model change, a rebuild) or shown to the user and explicitly accepted by them.
Do not import while any row is neither. Then lint, import and verify:

```bash
ts tml lint --dir out/
ts tml import --dir out/ --policy ALL_OR_NONE --profile <name>
ts tml verify-render <liveboard-guid> --profile <name>     # add --strict-data to gate on suspect tiles
```

`verify-render` lists `suspect_tiles`: a tile answering 0, nothing, or one all-NULL group. That is
the shape of a query that could not combine two facts — a measure filter on one fact with an
attribute from another returns no error, just a wrong 0. A real zero is possible, so read each one
against the source before accepting it.

### Step 4 — Migration report
`mapping.json` accounts for every table, measure, and widget with a status (Migrated /
Approximated / NEEDS REVIEW / Skipped), plus `warnings`. Hand it to the user as the
deliverable, calling out every NEEDS REVIEW row (window/time-intelligence formulas, unknown
widgets, unresolved fields) for manual rebuild.

On the `--target-model` path the report is `migration-report.json`. To hand it to people, also
render it as one self-contained HTML page. Run the script with the Python that has ts-cli
installed: it reads the bundle through the converter's own parser and the target Model through
its own `--target-model` reader.

```bash
python3 scripts/render_report_html.py --bundle <bundle.json> --out-dir out/ \
  [--target-model target-model.json] [--overrides overrides.json] \
  [--readback readback.json] [--dropped dropped.json] [--reconcile reconcile.json] \
  [--notes notes.json] [--title "<dashboard>"] [--board-url <url>] --html report.html
```

The page takes each data widget's outcome from its row status in `migration-report.json`: NEEDS
REVIEW is counted on its own and never shown as carried, a value on a NEEDS REVIEW widget is not
counted as bound, and every row's note is printed in full (labels only group them). A title that
two tiles or two report rows share (two widgets with one title, or two untitled widgets) is
reported as ambiguous and never matched to a tile, a value or a read-back entry. A drill-through
details table is a tile, so it counts with the widgets. The page reads only the Liveboard
`migration-report.json` names as this run's (ts-cli 0.228.5 or later), never another board left in
`--out-dir`. Without `--readback` the page is a preview and says so; with it, a tile counts as
returning data only when its read-back row count is a number above 0, and a tile with an ambiguous
title counts as not checked. `--dropped` lists tiles the user left out of the import.
Report-specific facts the converter cannot derive (a defect in the source dashboard and its
evidence, an adaptation decided with the customer, a Sisense-side reconciliation) go in `--notes`,
never in the script.

---

## Changelog

| Version | Date | Summary |
|---|---|---|
| 1.2.1 | 2026-12-09 | **SQL views that `UNION` timestamps (Step 1).** A note for a Sisense table rebuilt by hand as a ThoughtSpot SQL view: cast every timestamp branch to one type, converting to UTC first when the sources carry different offsets. Snowflake behaviour live-verified (open-item #10). Guidance only; the CLI emits no SQL view. |
| 1.2.0 | 2026-12-02 | **One-page HTML migration report (Step 4).** `agents/cli/ts-convert-from-sisense/scripts/render_report_html.py` renders a `--target-model` run's `migration-report.json` as one self-contained page: each data widget's outcome is its row status, NEEDS REVIEW is counted separately and never shown as carried (nor are its values counted as bound), every converter note is printed in full, a title two widgets or two tiles share is reported as ambiguous and never matched, a drill-through table counts with the widgets, only the Liveboard the run wrote is read (ts-cli 0.228.5 records it in the report), and the page says preview unless `--readback` shows a tile returned rows. Report-specific facts come from `--notes`. Display only: emitted TML and classifications are unchanged. |
| 1.1.1 | 2026-11-27 | **A change of meaning needs approval (R1, BL-640).** If a converted formula was edited by hand during the run to get past an import error, a lint finding or a number mismatch, and its meaning now differs from the source, the step before import lists each one (source, formula, the difference) and waits for the user to approve it. The rule is in `ts-model-conversion-invariants.md` R1. |
| 1.1.0 | 2026-11-27 | **Bind a dashboard to an existing Model (`build-liveboard --target-model`).** Fields resolve by table instance + column through role copies and relation keys; Sisense `count` is a distinct count; widget filters, tab sets, titles, rich text, layout and jump-to-dashboard drills are carried; chips use the exported-Liveboard shape (`in` / `not in`) with `excluded_visualizations`; `verify-render` lists suspect tiles. Cascading dashboard filter groups (Region > Country > City) become one chip per level instead of being dropped; measures show full values, not ThoughtSpot's abbreviated default. Viz binding uses the Model's exported `obj_id`, and a derived obj_id now drops parentheses and commas as the server does. Rebuilt live from a 31-widget dashboard (lint clean, import OK, every tile renders); the report flags what still needs a decision there. An allowlist at every level of the dashboard export and of the target Model (its filters, join types, join_progressive, column properties and warehouse tables) decides what is carried; anything not read or not verified is NEEDS REVIEW on the chip and every tile it affects, and an accounting gate names any plotted field a tile does not show. |
| 1.0.9 | 2026-11-27 | **A conditional that an operator follows is bracketed (ts-cli v0.225.2, BL-649).** ThoughtSpot's `else` is greedy: `if ( c ) then a else b + 1` adds 1 only on the else branch (BL-632, live-verified). `IF([a] > 1, 1, 0) = 1` converted to `if (…) then 1 else 0 = 1`, marked Migrated. It is now `( if (…) then 1 else 0 ) = 1`. A conditional standing alone is unchanged |
| 1.0.8 | 2026-11-08 | **The aggregation table no longer maps `count` to `COUNT_DISTINCT` (BL-447).** Sisense `count` is a distinct count; the mapping doc and coverage matrix now give the `unique count` formula, as invariant I5 requires. The uncalled `AGG_MAP` / `translate_agg` behind that row was deleted; no Model output changes |
| 1.0.7 | 2026-11-08 | **Lint and import read TML only (BL-545).** Steps 2 and 3 read `--dir out/` with no filter, which also reads `mapping.json` as a document, so the `ALL_OR_NONE` import sent it to ThoughtSpot beside the Tables and Model. Both steps now add `--pattern`: Step 2 imports `*.table.tml` and `*.model.tml`, Step 3 imports every `*.tml` (Tables, Model, Liveboard and its Answers) |
| 1.0.6 | 2026-11-04 | **Calculated-column formulas are surfaced again, and declare an aggregation.** A migrated calc column's formula was emitted with no `columns[]` entry binding it (the name-collision pass dropped the formula's own column with the physical one it replaces), so it never appeared in the Model; its column is now kept, and a MEASURE one carries `aggregation:` (BL-509). |
| 1.0.5 | 2026-10-22 | **An explicit many-to-many relation is no longer emitted as a join (BL-397).** ThoughtSpot rejects a `MANY_TO_MANY` Model join at import (error 14528), so it is left out and flagged NEEDS REVIEW, pointing at a warehouse bridge table. Sisense v2 bundles rarely carry cardinality; the default case is unchanged. |
| 1.0.4 | 2026-10-21 | **Join direction is deterministic and fact → dimension (ts-cli v0.179.0, BL-398).** The source side of each join was picked by a sort over a set, so on tied connection counts the join graph varied run to run and two facts sharing dimensions could fail `ts tml lint` I17. Tables are now ranked once (distinct join keys, shared keys, measures, connections, name). Coverage matrix updated |
| 1.0.3 | 2026-10-07 | **Quote-bearing literals and `a * b / c` are exact (ts-cli v0.165.0, BL-365).** A literal with a quote is emitted double-quoted (read SQL-standard: `''` is one quote), a backslash doubled, and every product under a division bracketed |
| 1.0.2 | 2026-10-06 | **2-arg `round` no longer imports as a wrong number (ts-cli v0.156.0, BL-331).** It was emitted verbatim and marked Approximated, but Approximated still imports: `round(x, 0)` was NULL on every row and `round(x, 2)` rounded to the nearest 2. A literal decimal count now converts to ThoughtSpot's increment (`2` → `0.01`) and is Migrated; a non-literal one is NEEDS REVIEW. Coverage matrix updated |
| 1.0.1 | 2026-09-22 | **I7 untranslatable gate added.** Step 1 flagged JAQL formulas NEEDS REVIEW with no instruction to open [sisense-formula-translation.md](../../shared/mappings/sisense/sisense-formula-translation.md) first. Now gated by `check_i7_gate.py`, which requires the literal `MANDATORY (I7)` marker in a blockquote citing this skill's own dialect mapping and the invariants doc (2026-09-22 audit finding 9.3). |
| 1.0.0 | 2026-07-17 | Initial release — `ts sisense` parse / build-model / build-liveboard |
