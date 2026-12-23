---
name: ts-convert-from-databricks-mv
description: Convert or import a Databricks Metric View into ThoughtSpot as a Model. Use when Databricks is the source and the goal is a ThoughtSpot Model — whether migrating Databricks metrics and semantic definitions into ThoughtSpot or making a Metric View available for Spotter and search-based analytics. Direction is always Databricks → ThoughtSpot. Not for ThoughtSpot → Databricks, standalone DDL generation, or adding AI context to existing ThoughtSpot models.
metadata:
  category: Conversion
  platform: Databricks
  coverage: "references/coverage-matrix.md"
  summary: "Convert a Databricks Metric View into a ThoughtSpot Model (dimensions → attributes, measures → measures/formulas)"
---

# Databricks Metric View → ThoughtSpot Model

Converts a Databricks Unity Catalog Metric View into a ThoughtSpot Model. Reads the
Metric View YAML definition via `DESCRIBE TABLE EXTENDED`, maps dimensions and measures
to ThoughtSpot columns and formulas, translates SQL expressions, and imports the result
via `ts tml import`.

Two scenarios are supported:
- **Scenario A (existing tables):** ThoughtSpot Table objects already exist for the
  Databricks source table(s) the Metric View references. Reuses those existing Table objects.
- **Scenario B (new tables):** No ThoughtSpot Table objects exist yet for the Databricks
  source table(s). Creates new Table objects pointing to those objects.

Ask one question at a time for **dependent** decisions (each answer narrows the next —
target database, then schema, then table). Batch **independent** questions when possible
— e.g. connection name + target database + schema can be collected together (BL-074).

---

## References

| File | Purpose |
|---|---|
| [../../shared/mappings/ts-databricks/ts-from-databricks-rules.md](../../shared/mappings/ts-databricks/ts-from-databricks-rules.md) | Databricks MV YAML parsing, type mapping, formula translation, column classification |
| [../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md](../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md) | SQL → ThoughtSpot formula translation rules (bidirectional reference) |
| [../../shared/mappings/ts-databricks/ts-databricks-properties.md](../../shared/mappings/ts-databricks/ts-databricks-properties.md) | Property coverage — what maps, what doesn't, what is partially migrated |
| [../../shared/schemas/databricks-metric-view.md](../../shared/schemas/databricks-metric-view.md) | Databricks Metric View YAML schema (v0.1 single-source, v1.1 multi-source) |
| [../../shared/schemas/thoughtspot-tml.md](../../shared/schemas/thoughtspot-tml.md) | TML export parsing (PyYAML pitfalls, type detection) |
| [../../shared/schemas/thoughtspot-table-tml.md](../../shared/schemas/thoughtspot-table-tml.md) | Table TML structure, connection reference, data types, import patterns, common errors |
| [../../shared/schemas/thoughtspot-model-tml.md](../../shared/schemas/thoughtspot-model-tml.md) | Model TML structure, join scenarios, formula visibility, self-validation checklist |
| [../../shared/schemas/thoughtspot-sql-view-tml.md](../../shared/schemas/thoughtspot-sql-view-tml.md) | SQL View TML structure — `sql_view:` type for subquery sources |
| [../../shared/schemas/thoughtspot-formula-patterns.md](../../shared/schemas/thoughtspot-formula-patterns.md) | ThoughtSpot formula syntax, all function categories, LOD/window patterns, YAML encoding rules |
| [../ts-profile-databricks/SKILL.md](../ts-profile-databricks/SKILL.md) | Databricks auth methods, profile config, CLI usage |
| [../ts-profile-thoughtspot/SKILL.md](../ts-profile-thoughtspot/SKILL.md) | ThoughtSpot auth methods, profile config, CLI usage |
| [../../shared/worked-examples/databricks/ts-to-databricks.md](../../shared/worked-examples/databricks/ts-to-databricks.md) | End-to-end Dunder Mifflin conversion: LOD dimensions, semi-additive, cross-measure ratios, multi-fact split |
| [../../shared/worked-examples/databricks/ts-from-databricks.md](../../shared/worked-examples/databricks/ts-from-databricks.md) | End-to-end MV → Model conversion: direct + computed dimensions, simple + ratio + window + conditional measures |
| [../../shared/worked-examples/databricks/ts-from-databricks-sql-view.md](../../shared/worked-examples/databricks/ts-from-databricks-sql-view.md) | Subquery source path: SQL View TML + Model on top |
| [references/concept-mapping.md](references/concept-mapping.md) | Full Concept Mapping table — Databricks MV YAML construct → ThoughtSpot Model, row by row |
| [references/console-templates.md](references/console-templates.md) | Console/report templates for Steps 8A (table plan), 10 (review checkpoint), 10-FILE (file-only report), and 12 (summary report + test questions) |
| [references/update-mode.md](references/update-mode.md) | Update mode: the master modes a, b and c, what Databricks supplies, the merge report and its overrides |

---

## Concept Mapping

Full Databricks Metric View YAML → ThoughtSpot Model mapping table (33 rows,
covering `source:`, dimensions, measures, windows, joins, and `filter:`):
[references/concept-mapping.md](references/concept-mapping.md).

**Key structural rules:**
- `column_id` must use the **column name from the ThoughtSpot Table TML**. Export
  Table TMLs to confirm — do not assume they match the Metric View column names.
- Simple measures (`AGG(col)` — one column, one aggregate) → `MEASURE` column.
  Complex expressions → `formulas[]` entry.
- In Scenario A, the Table TML already exists — reuse its GUID and column names.
- In Scenario B, create a new Table TML from the Databricks schema introspection.
- v1.1 MVs provide `display_name`, `comment`, and `synonyms` — map `display_name` to
  column `name`, `comment` to `description`, and `synonyms` to `properties.synonyms`
  (with `properties.synonym_type: USER_DEFINED`). Synonyms at the column root level
  are silently dropped on import. v0.1 MVs only have `name` and `expr`.
- LOD dimensions (with `AGG() OVER (PARTITION BY ...)`) map to ThoughtSpot
  `group_aggregate()` formulas — always 3 arguments: `group_aggregate(expr, {query}, query_filters())`.
- Cross-measure references (`MEASURE(name)`, `ANY_VALUE(dim)`) are **inlined** as
  full expressions — `[name]` cross-references fail during import
  (invariant **I9**, `../../shared/schemas/ts-model-conversion-invariants.md`). After import, users can simplify formulas in the ThoughtSpot UI.
  `ANY_VALUE(dim)`, and `MEASURE(dim)` of a dimension, is inlined only when the dimension's
  value is constant per group: an LOD dimension, or one computed from LOD dimensions and
  literals alone. Of any other dimension it is refused, with the reason in `skipped[]`
  (coverage matrix L19). An LOD dimension is constant only within its own partition: in
  an Answer grouped more coarsely, ThoughtSpot sums the partition values where Databricks
  returns one of them (BL-712 item 2, not yet refused).
- **Duplicate column_id:** when the same physical column appears as both an ATTRIBUTE
  dimension and a MEASURE (e.g., `COUNT(col)`), convert the measure to a formula to
  avoid the "unique column_id" import error (invariant **I8**,
  `../../shared/schemas/ts-model-conversion-invariants.md`).

---

## Prerequisites

### ThoughtSpot

- ThoughtSpot Cloud instance, REST API v2 enabled
- User account with `DATAMANAGEMENT` or `DEVELOPER` privilege — **only required for import**
- Authentication configured — run `/ts-profile-thoughtspot` if you haven't already
- The `ts` CLI installed (`pip install -e /path/to/tools/ts-cli`)

**No ThoughtSpot import access?** You can still run this skill in **file-only mode** —
it generates the Table and Model TML files for you to import manually. Select **FILE**
at the Step 10 checkpoint or say "file only" at any point before Step 11.

### Databricks

- Databricks workspace with **Unity Catalog** enabled
- SQL warehouse on the **Preview channel** — Metric Views are a Preview feature;
  Current channel warehouses return `PARSE_SYNTAX_ERROR`
- Databricks CLI installed and profile configured — run `/ts-profile-databricks` if
  you haven't already
- A Databricks connection configured in ThoughtSpot (required for Scenario B table creation)

---

## Step 0 — Overview

On skill invocation, display this plan before doing any work:

---
**ts-convert-from-databricks-mv** — convert a Databricks Metric View into a ThoughtSpot Model, translating dimensions, measures, and SQL expressions.

Steps:
  1.   Authenticate (ThoughtSpot + Databricks) .............. auto
  2.   List Metric Views in the catalog ..................... auto
  3.   Select a Metric View ................................. you choose
  3.5. Create or update? (update: pick master mode a, b or c) you choose
  4.   Fetch the Metric View definition ..................... auto
  5.   Parse the YAML (dimensions, measures, filter) ........ auto
  6.   Map to ThoughtSpot columns + translate expressions .... auto
  7.   Table registration question (reuse or create) ........ you choose
  8.   Discover / create ThoughtSpot Table objects ........... auto (may ask for clarification)
  9.   Build Table + Model TML — ts databricks build-model .... auto
  9.5. Confirm Spotter enablement (create only) ............. you choose
 10.   Review checkpoint — inspect TML before import ......... you confirm
 10U.  Update: merge with ts semantic merge, review the report you decide
 11.   Import the Model (create: build-model --profile;
       update: ts tml import of the merged Model) ............ auto
 11b.  Verify the import, record the sync .................... auto
 11c.  Compare the numbers — ts databricks verify ............ auto (needs warehouse access)
 12.   Produce the summary report ............................ auto

File-only mode: at Step 10, choose FILE to write TML files for manual import.
YAML files instead of a workspace: see "Starting from Metric View YAML files" below.

Confirmation required: Steps 3, 3.5, 7, 9.5 (create), 10 (create), 10U (update)
Auto-executed: all others

Ready to start? [Y / N]
---

Do not begin Step 1 until the user confirms.

### Starting from Metric View YAML files (no workspace access)

When the user has the Metric View definitions as files (an export, a repo, a paste)
and no Databricks access, start there instead (BL-641). **Never edit the user's files:**
work on copies in a working directory.

1. Skip Steps 1-4 for Databricks. The Prerequisites' Databricks items do not apply.
   Confirm the ThoughtSpot profile (Step 1) when the result will be imported.
2. For each file, record the view name from its `CREATE ... VIEW <catalog.schema.name>`
   line, if any; it is the Model name and `--mv-fqn` in Step 9 (otherwise ask the user).
   Write the YAML between `$$ ... $$` to a new file in a working folder outside the user's
   files (the scratchpad, or a folder the user names), such as `<work>/<view>/mv.yaml`; a file
   that is YAML already is copied as is. `parse-mv` reads LF and CRLF alike and expects
   UTF-8, so re-save a UTF-16 export as UTF-8. A `.sql` file with several CREATE
   statements gives one YAML file per view.
3. For each view, run Step 3.5 before anything else:
   - Set `{work}` to that view's `<work>/<view>/` folder.
   - Its export then goes to `<work>/<view>/current.json`, so views never share one.
   - It needs only the ThoughtSpot profile and the view name from step 2.
   - It sets `{org}`, which Step 11b's record needs on both paths.
   - On **update**, the view goes through Step 10U and imports the merged Model in place.
     A resync from files then updates the Model rather than adding one.
   - With no ThoughtSpot profile there is no update: use FILE at Step 10.
4. Run Steps 5 to 12 once per view, each in its own `<work>/<view>/` directory
   (`parsed.json`, `translated.json`, `<work>/<view>/current.json`, output TML), not one
   shared `parsed.json`. On update, Step 7 reuses the Model's Tables, so Step 8B is not needed for them.
5. Tell the user what cannot be checked without the workspace, before the Step 10 or 10U review:
   - Step 5's MV-on-MV check. With all the views' files at hand, compare each `source:`
     and join source with the other views' names; that catches the chained case among
     them, not a Metric View outside the set;
   - a `sql_query` source: options (D) and (T) need Databricks, so only (M) or (S) apply;
   - column data types, which Step 8B reads with `DESCRIBE TABLE` (BL-636);
   - that the source tables exist under the names the YAML uses.
   - the numbers: Step 11c compares the Model with the Metric View on the warehouse.
6. Tables and import, by what is available:
   - **A ThoughtSpot profile and existing Tables** for the sources: Step 8A as usual, then
     Steps 9 to 11. Step 8C (adding missing columns) needs `DESCRIBE TABLE`, so a missing
     column goes to the user instead.
   - **No existing Tables:** Step 8B cannot run (it needs `DESCRIBE TABLE`, and a
     `create: true` table needs a `dbx_type` per column). Either get the column types
     from the user, or build a Model preview: run Step 6's `translate-formulas` **and**
     Step 9's `build-model` both with `--tables auto`, so the table names agree (Model TML
     only, not for import), and choose **FILE** at Step 10. The same applies with existing
     Tables but no ThoughtSpot profile.

---

## Workflow

### Step 1: Authenticate

**Session continuity:** If profiles were already confirmed earlier in this conversation
(e.g. for a previous Metric View), skip this step and reuse them.

**ThoughtSpot profile:**
1. Run `ts profiles list` to show configured profiles.
2. If multiple profiles: display a numbered list and ask the user to select one.
3. If exactly one profile: display it and confirm before proceeding.
4. Verify: `ts auth whoami --profile {name}` — print display_name and base URL.

**Databricks profile:**

Load the profile from `~/.claude/databricks-profiles.json`:

```python
import json, os

profiles_path = os.path.expanduser("~/.claude/databricks-profiles.json")
with open(profiles_path) as f:
    profiles = json.load(f)

# Display profiles for selection
for i, p in enumerate(profiles, 1):
    print(f"  {i}. {p['name']}  ({p.get('host', '')})")

profile = next(p for p in profiles if p["name"] == "{profile_name}")
dbx_profile = profile["dbx_profile"]
catalog = profile.get("default_catalog", "")
warehouse_path = profile.get("sql_warehouse_http_path", "")
warehouse_id = warehouse_path.rstrip("/").split("/")[-1] if warehouse_path else ""
```

Verify connectivity:

```bash
databricks auth describe --profile {dbx_profile}
```

Store `dbx_profile`, `catalog`, and `warehouse_id` for use in subsequent steps.

---

### SQL execution pattern

All Databricks SQL in this skill uses the Statement Execution API:

```bash
databricks api post /api/2.0/sql/statements \
  --profile {dbx_profile} \
  --json '{"warehouse_id": "{warehouse_id}", "statement": "{sql}", "wait_timeout": "50s"}'
```

The response contains:
```json
{
  "status": {"state": "SUCCEEDED"},
  "manifest": {"schema": {"columns": [...]}},
  "result": {"data_array": [[...], ...]}
}
```

If `status.state` is `PENDING`, poll the statement ID:
```bash
databricks api get /api/2.0/sql/statements/{statement_id} --profile {dbx_profile}
```

---

### Step 2: List Metric Views

Query the catalog for available Metric Views:

```sql
SELECT table_catalog, table_schema, table_name
FROM system.information_schema.tables
WHERE table_type = 'METRIC_VIEW'
  AND table_catalog = '{catalog}'
```

Execute via the SQL execution pattern above. Display results as a numbered list:

```
Metric Views in {catalog}:
  1. {schema}.{view_name_1}
  2. {schema}.{view_name_2}
  ...
```

If no Metric Views are found, check:
- The catalog name is correct
- The SQL warehouse is on the Preview channel
- The user's role has `USE CATALOG` and `USE SCHEMA` grants

---

### Step 3: Select a Metric View

If the user has already named a Metric View, skip this step.

Otherwise, ask the user to select from the list displayed in Step 2 (enter a number
or type a fully qualified `catalog.schema.view_name` directly).

Store the selected `{catalog}`, `{schema}`, and `{view_name}` for subsequent steps.

---

### Step 3.5: Create or update?

Ask whether this Metric View already has a ThoughtSpot Model:

```
Does {catalog}.{schema}.{view_name} already have a ThoughtSpot Model?
  create — no, build a new Model
  update — yes: give its GUID, or a name to search for
```

**The view's folder, both paths:** `{work}` is this Metric View's own working folder,
outside the repository and the user's files: `<work>/{view_name}/` (the scratchpad, or a
folder the user names). Each view gets its own, so two views never share a
`{work}/current.json`. Step 11c writes its report there too. Create it now:

```bash
mkdir -p "{work}"
```

**Update:** take the Model's GUID from the user. Or search by name with
`ts metadata search --subtype WORKSHEET --name "%{name}%" --profile {profile}`, and let the user pick.
A Model is never matched by name automatically: the user confirms the GUID.
Store it as `{guid}`.
Then ask the master mode, one line each:

```
Who wins where the Metric View and ThoughtSpot differ?
  b — Databricks, for what it defines; every other ThoughtSpot edit is kept (default)
  a — Databricks, for all it defines; items it lacks are removed, and AI context,
      hidden, format and index type cleared after you confirm. All else stays
  c — ThoughtSpot, where it has a value; Databricks fills the rest
```

- **b** is the default.
- **a** and **c** are explicit choices.

Store it as `{mode}`. The rules per mode: [references/update-mode.md](references/update-mode.md).

**Update: export the Model as it is now**, into the view's folder:

```bash
ts tml export {guid} --fqn --associated --parse --profile {profile} > "{work}/current.json"
```

Step 7 reads the Model's Tables from this export. It does not feed the merge: 10U.1
exports again before each merge.

**The Org:** `{org}` is the Model's Org id, `current_org.id` in `ts auth whoami --profile {profile}`.
When `current_org` is absent or null (a cluster without Orgs), `{org}` is `0`.
It is part of the last-sync store's path, so use the same value on every sync of this Model.
Ask it on both paths: the create path records the sync too (Step 11b).

An update runs Steps 4 to 9 as usual, then Step 10U in place of Steps 9.5 and 10.

---

### Step 4: Fetch the Metric View definition

Retrieve the YAML definition via `DESCRIBE TABLE EXTENDED`:

```sql
DESCRIBE TABLE EXTENDED {catalog}.{schema}.{view_name}
```

Execute via the SQL execution pattern. Parse the response `result.data_array` — each
row is `[col_name, data_type, comment, metadata]`.

Extract the definition:
1. Find the row where `col_name == 'View Text'` — the `data_type` column contains
   the full YAML string.
2. Find the row where `col_name == 'Type'` — confirm `data_type == 'METRIC_VIEW'`.
3. Store the YAML string for parsing in Step 5.

If the query fails with "table or view not found", verify the fully-qualified name
and confirm the user's role has `SELECT` on the view.

---

### Step 5: Parse the YAML — `ts databricks parse-mv`

Parse the YAML string extracted in Step 4 with the deterministic parser (schema:
[../../shared/schemas/databricks-metric-view.md](../../shared/schemas/databricks-metric-view.md)):

```bash
printf '%s' "$MV_YAML" > mv.yaml
ts databricks parse-mv mv.yaml --output parsed.json
```

The command handles version routing (0.1 / 1.1), `fields:`/`dimensions:` aliasing,
dimension/measure classification (including `window:` and its 5 `range` values),
the nested `joins:` walk (`on`/`using`, `cardinality`/`rely` precedence), the
`materialization:` block, and metadata pass-through. It prints `WARNING:` lines
(e.g. BL-098 density checks) on stderr.

**Exit 1 with `unsupported[]`:** the JSON is still written; each entry names the
construct and why. Show the list to the user and ask whether to skip this MV
(log to the Unmapped Report) or handle the construct manually. Never continue
silently past a non-empty `unsupported[]`.

Read `parsed.json` and branch on `source.kind`:

- **`sql_query`** — the source is a SELECT subquery. Present the (D / T / M / S)
  options below.
- **`table_fqn` with `needs_live_check: true`** — run the MV-on-MV live check
  below before treating it as a physical table. The same check applies to every
  `joins[].source`.

Present these options to the user:

| Option | Action |
|---|---|
| **(D)** Create Databricks VIEW | Execute `CREATE VIEW catalog.schema.view_name AS {source}` in Databricks, then use the new view as a regular table FQN. Re-enter Step 5 with the new FQN. |
| **(T)** Create ThoughtSpot SQL View | Build a `sql_view:` TML that runs the source SQL against the Databricks connection, import it, then build a Model on top. See **Step 5T** below. |
| **(M)** Map to existing | User provides an existing ThoughtSpot Table/View name — skip table creation, proceed to Model. |
| **(S)** Skip | Log the MV to the Unmapped Report and continue to the next MV. |

If the user selects **(T)**, proceed to **Step 5T**. Otherwise continue with the
selected option. For **(D)**, **(M)**, and **(S)**, the rest of Step 5 proceeds as normal
(or skips).

**Step 5T — Build a ThoughtSpot SQL View from a subquery source:**

See [../../shared/schemas/thoughtspot-sql-view-tml.md](../../shared/schemas/thoughtspot-sql-view-tml.md)
for the full TML reference.

1. Read `source.raw` and `filter` from `parsed.json`, then construct the SQL query:
   ```python
   sql_query = parsed["source"]["raw"]  # the SELECT statement
   if parsed.get("filter"):
       sql_query = f"SELECT * FROM ({parsed['source']['raw']}) _mv WHERE {parsed['filter']}"
   ```

2. Introspect the query columns. Execute the query with `LIMIT 0` via the Statement
   Execution API to retrieve the column schema without returning data:
   ```sql
   SELECT * FROM ({sql_query}) _cols LIMIT 0
   ```
   Parse `manifest.schema.columns` from the response — each entry has `name` and
   `type_name`.

3. Build the `sql_view:` TML:
   ```yaml
   sql_view:
     name: "{model_name}"
     description: "SQL View for Databricks MV {mv_fqn}. Source: {source_fqn}"
     connection:
       name: "{databricks_connection_name}"
     sql_query: "{sql_query}"
     sql_view_columns:
     - name: "{col_name}"
       sql_output_column: "{col_name}"
       properties:
         column_type: ATTRIBUTE   # or MEASURE for numeric columns used in aggregation
   ```

4. Import via `ts tml import --profile {profile} --policy PARTIAL --create-new`.
   Record the returned GUID.

5. Continue to Step 6 (mapping) — treat the SQL View as the source table. Column
   references in the Model TML use `[SQL_VIEW_NAME::column]` syntax. The Model's
   `model_tables` entry references the SQL View name and GUID.

See [../../shared/worked-examples/databricks/ts-from-databricks-sql-view.md](../../shared/worked-examples/databricks/ts-from-databricks-sql-view.md)
for a complete worked example.

---

**MV-on-MV detection (when `source.kind` is `table_fqn`):** an FQN-shaped `source:`
cannot be assumed to be a physical table — it may be another metric view. Query:

```sql
SELECT table_type FROM system.information_schema.tables
WHERE table_catalog = '{src_catalog}' AND table_schema = '{src_schema}'
  AND table_name = '{src_table}'
```

If `table_type = 'METRIC_VIEW'`, **fail loud** — do not build a Table TML against it.
Report to the user:

```
The Metric View's source ('{source_fqn}') is itself a Metric View, not a physical
table. Chained (MV-on-MV) sources are not supported by this skill yet. Convert
'{source_fqn}' on its own first, or flatten the source chain in Databricks before
retrying.
```

Log the MV to the Unmapped Report and stop processing it. This same check applies
to `joins[].source` values.

---

Version routing and classification are handled by `parse-mv` — both versions
normalize into one `parsed.json` shape.

See [../../shared/mappings/ts-databricks/ts-from-databricks-rules.md](../../shared/mappings/ts-databricks/ts-from-databricks-rules.md)
(v1.1 Multi-Source Parsing section) for background reading on the join-walk
semantics `parse-mv` implements.

---

### Step 6: Translate expressions — `ts databricks translate-formulas`

**1. Author `tables.json`** — the alias-path → ThoughtSpot-table-name map:

- Key `"source"` (required) plus one key per join alias; nested joins use
  dot-joined paths from the root (`"orders.customers"`).
- Value: the ThoughtSpot Table object name. Derive the initial name from the
  FQN's table part upper-cased (`analytics.ecommerce.transactions` →
  `TRANSACTIONS`); Step 8 confirms it against the real objects and enriches
  these values with GUIDs.

```json
{"source": "TRANSACTIONS", "orders": "DM_ORDER", "orders.customers": "DM_CUSTOMER"}
```

**2. Translate:**

```bash
ts databricks translate-formulas \
  --input parsed.json --tables tables.json --output translated.json
```

The command encodes the full mapping surface — the function map from
[../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md](../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md),
the window decision tree from
[../../shared/mappings/ts-databricks/ts-from-databricks-rules.md](../../shared/mappings/ts-databricks/ts-from-databricks-rules.md),
conditional aggregates, LOD `group_aggregate` (3-arg with `query_filters()`),
`COUNT(DISTINCT)` → `unique count`, and cross-measure inlining. Every
dimension/measure lands in `translated[]` or `skipped[]` with a reason —
review both.

> **MANDATORY (I7) — before classifying any dimension or measure expression as
> untranslatable, open
> [`../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md`](../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md)
> and check its Databricks → ThoughtSpot (Reverse Direction) tables and the
> Untranslatable Patterns list. Do not decide from syntax alone.**
> See `../../shared/schemas/ts-model-conversion-invariants.md` (I7).

**3. Review the output with the user:**

- **`skipped[]`** — each entry needs a decision: accept the omission, or build
  the formula manually per the reason text (e.g. `range: all` needs a
  partition-dimension judgment call — the reason names the manual recipe).
- **`annotations[]`** — surface every `sparse_data_risk` (BL-098: Databricks
  date-interval windows vs ThoughtSpot row-positional `moving_sum`; numbers
  match only on data dense at the window grain), `pending_verification` (C8
  grain/offset extrapolations; a measure over a whole-table LOD; a measure
  filtered on a partitioned LOD that translated only on its source-column read,
  BL-699: tell the user its numbers rest on an unprobed premise and should be
  checked against the Metric View), `one_row_per_period`,
  `lod_filter_asymmetry`, `whole_table_lod` (BL-635), `order_by_int_key`
  (BL-634) and `subquery_passthrough` note. A `subquery_passthrough` flag
  (BL-638) writes the source table's name and the MV filter into the formula as
  text: tell the user to edit both per environment, and that lineage does not
  see them. These feed the Step 10 `⚠ WINDOW` markers. Also surface
  every `week_start_assumption` — the Monday-week-start advisory (`formula_week.week_start_note`, BL-334 item 2): a formula calling `start_of_week`, `day_number_of_week`, `week_number_of_*` or `diff_weeks` is built on a Monday week, and the note says what each function rests on (on Databricks `start_of_week` compiles to `date_trunc('WEEK')`, fixed to Monday, so it is exact under a Monday-start Model calendar; whether a non-default Model calendar changes any of them is unverified). No calendar argument is emitted — the Model's calendar applies. It is advisory: the formula's status does not change. Also surface every `string_case_approximate`: the formula compares strings (`=`, `!=`, `in { }`, `<`/`>`, `contains`, `strpos`, or `STARTSWITH`/`ENDSWITH` as `strpos`/`substr`), which ThoughtSpot does ignoring case, so it can match more rows on mixed-case data (BL-333). Advisory too; a comparison of two columns is not detected.
- The `filter` entry (when present) becomes the model-level filter in Step 9. Surface its
  `annotations[]` too (a week-dependent filter carries `week_start_assumption`, a string
  comparison `string_case_approximate`; the CLI also prints it as `NOTE: MV Filter:`).

**Semantic caveats (live-verified):**

**Density caveat (E1, live-verified 2026-07-09 on gapped data — see
`docs/audit/2026-07-09-dbx-semantic-claim-matrix.md`).** Databricks'
`trailing`/`leading N day` windows are genuine date-interval windows;
ThoughtSpot's `moving_sum`/`moving_average` are row-positional — the two are
indistinguishable on dense daily data, but diverge on data with date gaps.
Treat any `translated[]` entry carrying a `sparse_data_risk` annotation as an
approximation that matches Databricks only when the order column is dense at
the window's unit grain (one row per unit, no gaps); run a density check on
any source with possible gaps before accepting the translation.

**Filter-asymmetry caveat (A1/A2/A3, live-verified 2026-07-09 — same matrix).**
The `range: all` / LOD `group_aggregate(..., query_filters())` mapping is
filter-aware for a Databricks MV's own global `filter:`, but filter-blind to
an ad hoc query-time `WHERE` on an MV with no global filter — **unless** the
third argument is `{}` instead of `query_filters()`, paired with a
model-level `filters:` block mirroring the MV's `filter:` (live-tested
2026-07-09, A3 follow-up): that combination is filter-blind to a
search-level pin and filter-aware of the model filter, reproducing both
Databricks conditions in one formula. Every entry carrying a
`lod_filter_asymmetry` annotation needs this judgment call made explicitly
with the user.

**Period comparisons are skipped by default (BL-322).** A `range: current` +
`offset:` window (prior year / prior month) lands in `skipped[]`: ThoughtSpot has no
formula that counts calendar periods the way the Metric View does, and the row-lag
approximation returns NULL or a plausible wrong number at any grain other than the
window's own. Tell the user which measures were skipped and why. Only if they will
query each one exclusively at its own grain, re-run translate-formulas with
`--allow-row-lag`, and write that restriction into the measure's description.

**Scalar-cap and date-filter caveats (2026-09-28, BL-316).** Surface every
`cap_assumption` annotation: a scalar subquery used inside a windowed measure is
emitted as `add_days ( today ( ) , -1 )` because ThoughtSpot cannot nest
`group_aggregate` in `moving_sum` — the numbers match only while the source is loaded
through yesterday. And tell the user that every LAG (`one_row_per_period`) returns
NULL when a query's date filter excludes the prior period.

**Deferred grains note (C8).** The `range: current` + `offset: -N <unit>`
row-relative `LAG(N)` mapping is live-verified at month grain (`N=1`) only;
quarter/year grain offsets remain Deferred (C8 — see
`docs/audit/2026-07-08-dbx-window-claim-matrix.md`). Entries carrying a
`pending_verification` annotation at those grains need this caveat surfaced
to the user before the translation is treated as final.

---

### Step 7: Table registration question

After mapping, display the source table(s) and ask:

**v0.1 (single source):**

```
The Metric View references 1 source table:
  {catalog}.{schema}.{table_name}

Is this table already registered in ThoughtSpot?
  Y  Yes — use existing ThoughtSpot Table object
  N  No  — create a new Table object from scratch
  ?  Not sure — search ThoughtSpot first

Enter Y / N / ?:
```

**v1.1 (multi-source with joins):**

List all source tables (fact table from `source:` + all dimension tables from `joins:`)
and ask the same question for each.

- **Y** → skip search, go to Step 8A (column verification only)
- **N** → skip search, go to Step 8B (create)
- **?** → go to Step 8A (search + verify)

**Update path:** do not ask about a table the Model already uses. Find it in
`{work}/current.json` by location, never by name alone: the Table TML whose `db`, `schema`
and `db_table` equal the source's catalog, schema and table (case ignored), with its GUID
in a `model_tables[]` entry's `fqn`. Answer **Y** and reuse that Table, under its `name`,
in Step 8A; never send it to Step 8B, which would create a second Table object. A Model
table with the source's name at another location is no match: the source moved. Route it
as a new table; the merge lists the move as a decision
([update-mode.md](references/update-mode.md#a-source-table-that-moved)).

---

### Step 8A: Discover and verify existing ThoughtSpot Table objects (Y and ? paths)

Skip this step if the user answered **N** in Step 7 — go directly to Step 8B.

**Choose the search scope first.** A whole-instance scan is the slow path — on a
large instance `--all` pulls every table. Offer the narrower option and search by
**table-name pattern** (`--name`), never `--all`-then-filter:

```
How should I search for these tables?
  C  Within a specific connection — fastest; search that one connection's tables
  I  Entire ThoughtSpot instance  — broader, slower

Enter C / I :
```

**Search by name (both scopes start here):**

```bash
ts metadata search --subtype ONE_TO_ONE_LOGICAL --name "%{table_name}%" --profile {profile}
```

- **C (within a connection)** → **first identify the connection using the
  N (name it) / F (filter by substring) / L (list all) prompt in Step 8B — present that
  prompt and let the user choose; do NOT run `ts connections list` and dump every
  connection by default.**
  Then **pass `--connection "{connection_name}"` to `ts metadata search`** rather than
  hand-filtering: the CLI scopes it in `filter_by_connection`
  (`commands/metadata.py:35`), which **casefolds** both sides. This step previously said
  to keep results whose `dataSourceName` **equals** the connection name — an executor
  following that literally drops rows the CLI keeps (`APJ_DBX` vs `apj_dbx`).
  Corrected 2026-08-26, finding 11.1. Fastest, and unambiguous when the same table name
  exists on several connections.
- **I (entire instance)** → run the name search above with no connection filter.

Filter the JSON to match the MV source table by table name (`metadata_name`).
**Connection scoping is already done** by the `--connection` flag above — do NOT re-filter on
`metadata_header.dataSourceName` here: the flag casefolds and a hand comparison does not, so
re-applying it drops every row the flag kept (finding 11.1, 2026-08-26). Use
`metadata_header.database_stripes` / `metadata_header.schema_stripes` to disambiguate
same-named tables. **Update path:** a Table whose exported `db`, `schema` or `db_table`
differs from the source's (case ignored) is no match, as in Step 7: the table is not
found, so go to Step 8B. The merge refuses a Table kept at another location (exit 3). Build a map: `physical_table_name -> {metadata_id, metadata_name}`.

> Only fall back to `--all` (fetch every table) when no usable name pattern can be
> formed (e.g. the name is too generic). Tell the user that cost before running it.

**Export TMLs for found tables to verify columns:**

```bash
ts tml export {guid1} {guid2} ... --profile {profile} --parse
```

`--parse` returns structured JSON — access columns via `item["tml"]["table"]["columns"]`
directly. Parse `table.columns[].name` from each returned item. Build a column map:
`table_name -> [col_name, ...]`. Compare against the columns referenced in the MV
dimensions and measures to identify any column gaps.

> The `column_id` in the model TML must use the column names from the ThoughtSpot
> Table TML — export the TMLs to confirm them.

**Confirm the plan before making any changes:** console template —
[references/console-templates.md](references/console-templates.md)
"Step 8A — Table plan confirmation console template".

Do not proceed until the user confirms. If any table is **not found**, follow Step 8B
for those tables. If any table has **missing columns**, follow Step 8C before building
the model.

**Enrich `tables.json`:** upgrade each value from a name string to an object
carrying the ThoughtSpot GUID, e.g.
`{"source": {"name": "TRANSACTIONS", "fqn": "<guid>"}}`. Step 9's
`build-model` stamps these GUIDs as `model_tables[].fqn`. For **file-only**
runs (Step 10-FILE) where new tables were needed but NOT created, instead set
`"create": true` with `db`/`schema`/`db_table` and a `columns` list of
`{"name", "dbx_type"}` from the `DESCRIBE TABLE` output — `build-model` then
writes a `{name}.table.tml` alongside the model.

---

### Step 8B: Create ThoughtSpot Table objects (Scenario B) — also the connection picker for the Step 8A connection-scoped search

**Get all column names and types for the source table:**

```sql
DESCRIBE TABLE {catalog}.{schema}.{table_name}
```

Execute via the SQL execution pattern. The response `data_array` contains rows
`[col_name, data_type, comment]`. Map Databricks types to ThoughtSpot types using
the data type mapping in
[../../shared/mappings/ts-databricks/ts-from-databricks-rules.md](../../shared/mappings/ts-databricks/ts-from-databricks-rules.md).

**Choose the ThoughtSpot connection** using the **N/F/L connection selection** flow in
[../../shared/references/connection-select.md](../../shared/references/connection-select.md),
with `--type DATABRICKS` on the `ts connections list` call. No E/C prompt — Databricks
connection creation is out of this skill's scope (see note below).

> **No suitable connection?** A ThoughtSpot connection only sees catalogs its Databricks
> credentials are granted. If no existing connection can see the source catalog, table
> creation fails with *"Database … does not exist in connection"*. **Creating a Databricks
> connection is out of this skill's scope** — Databricks connections authenticate with a
> Personal Access Token or OAuth (M2M), not key-pair, so there is no `ts connections create`
> path for them (that is `BL-036`). Stop and direct the user to create the connection in the
> ThoughtSpot UI (credentials per `/ts-profile-databricks`), then resume on this step and
> select it. Do **not** trial-and-error existing connections.

Create the ThoughtSpot Table object:

```bash
cat tables-spec.json | ts tables create --profile {profile}
```

Where `tables-spec.json` is a JSON array built from the column data. See
`ts tables create --help` for the spec format. This command handles JDBC retry and
GUID resolution automatically, and outputs `{name: guid}`.

> **Both `db` and `schema` must be non-empty** in every table spec entry. ThoughtSpot
> requires the fully qualified three-part path (`catalog.schema.table`) even if the
> connection has a default catalog configured. Passing an empty `db` or `schema` causes
> "Fully qualified table mapping missing".

Record the created GUID for use in the model TML.

**Enrich `tables.json`:** upgrade each value from a name string to an object
carrying the ThoughtSpot GUID, e.g.
`{"source": {"name": "TRANSACTIONS", "fqn": "<guid>"}}`. Step 9's
`build-model` stamps these GUIDs as `model_tables[].fqn`. For **file-only**
runs (Step 10-FILE) where new tables were needed but NOT created, instead set
`"create": true` with `db`/`schema`/`db_table` and a `columns` list of
`{"name", "dbx_type"}` from the `DESCRIBE TABLE` output — `build-model` then
writes a `{name}.table.tml` alongside the model.

---

### Step 8C: Update existing tables with missing columns

For each table from Step 8A with a column gap, introspect the Databricks schema
for the missing columns:

```sql
DESCRIBE TABLE {catalog}.{schema}.{table_name}
```

Filter the result to the missing column names. Map Databricks types to ThoughtSpot
types using [../../shared/mappings/ts-databricks/ts-from-databricks-rules.md](../../shared/mappings/ts-databricks/ts-from-databricks-rules.md).

Find the ThoughtSpot connection for the table:
```bash
ts connections list --type DATABRICKS --profile {profile}
```

Add the missing columns to the connection, then re-import the updated Table TML
(batch all imports in one call):
```bash
ts tml import --policy ALL_OR_NONE --profile {profile}
```

After import, re-export the updated TMLs to refresh the column map before Step 9.

---

### Step 9: Build the Model TML — `ts databricks build-model`

**Model name:** `{view_name_title_case}` — derived from the Metric View name.
Ask the user if they want a different name. Do not add a `TEST_MV_` or other
prefix — see [../../shared/schemas/ts-model-conversion-invariants.md](../../shared/schemas/ts-model-conversion-invariants.md) (N1).

```bash
ts databricks build-model \
  --parsed parsed.json --translated translated.json --tables tables.json \
  --connection "{connection_name}" --model-name "{model_name}" \
  --mv-fqn "{catalog}.{schema}.{view_name}" --output-dir ./tml_out > summary.json
```

The command assembles the Model TML (columns, formulas, joins, the model-level
`filters:` block when the MV has a `filter:`, `properties:`), assembles Table
TML for any `create: true` entries, validates the hard TML invariants
(`db_column_name` on every table column, `name:`-only connection blocks,
`guid:` at document root, formula/column `formula_id` pairing, no
`aggregation:` in `formulas[]`) and runs the `ts tml lint` checks (I1/I2/I4/
I5/I8) — exit 1 names the specific field on any finding. It prints a summary
JSON on stdout; keep it as `summary.json` for Step 10. Its `source_identity` names the
Metric View entry each formula came from; Step 10U and Step 11b read it.

An MV dimension or measure named `__filter__` stops the build (exit 1): that name is
reserved for the MV's filter formula. Ask the user to rename it in the Metric View.

**Update (Step 3.5 chose update):** run the `build-model` command above as written:
**without** `--profile` and without `--existing-guid`, so nothing is imported and no GUID
is stamped. Keep its `summary.json`. The build is the proposed Model; Step 10U merges it
into a fresh export of the live Model (10U.1).

**Filter handling** is automatic: the MV `filter:` becomes an `MV Filter`
ATTRIBUTE formula plus a model-level `filters:` block (`oper: in`,
`values: ['true']`) — the live-verified emulation of the MV's global filter
(A1, `docs/audit/2026-07-09-dbx-semantic-claim-matrix.md`). If the filter was
skipped at translate time it appears in `skipped[]` — resolve it with the user
before importing (an unfiltered model silently changes every number).

**Live-verified 2026-07-09** (see `docs/audit/2026-07-09-dbx-semantic-claim-matrix.md`,
A1) — this model-level `filters:` approach is the **CONFIRMED** correct emulation of
the MV's own global `filter:`: on ThoughtSpot, a model-level `filters:` block makes
LOD/window formulas (e.g. `group_aggregate(..., query_filters())`) filter-aware
identically to a query-level pin, matching the DBX MV's global-`filter:` condition
exactly. It does not, and cannot, reproduce a DBX consumer's ad hoc query-time
`WHERE` on an MV with no global filter — that DBX condition is filter-blind for
LOD/window dimensions, a source-side asymmetry, not a ThoughtSpot gap.

`build-model` emits these correctly; they matter when you hand-edit TML:
- **`id` must equal `name` exactly** (same case, same characters). ThoughtSpot resolves
  `with` and `on` join references against the table's actual `name` — if `id` differs
  in case, joins fail with "{table_name} does not exist in schema". Use the exact
  ThoughtSpot table object name for both `id` and `name`.
- `id` values must be **unique** across all `model_tables` entries
- `name` values must also be **unique** — ThoughtSpot rejects models where two tables
  share the same `name` value ("Multiple tables have same alias")

---

### Step 9.5: Spotter enablement

**Create path.** Ask whether Spotter (AI search) should be enabled. Default is **yes**.

```
Enable Spotter (AI search) for this model? [Y / n] (default: Y)
```

Re-run the Step 9 `build-model` command appending `--spotter-enabled` (or
`--no-spotter-enabled`) — assembly is deterministic and cheap; the flag adds
`properties.spotter_config.is_spotter_enabled` to the model TML.

**Update path: skip this step.** The merge carries the Spotter setting from the export
10U.1 reads ([update-mode.md](references/update-mode.md#the-spotter-setting)). To change
Spotter, change it in ThoughtSpot after the import, or before the 10U.1 export.

---

### Step 10: Review checkpoint

**Update path:** go to [Step 10U](#step-10u-update-merge-with-ts-semantic-merge) instead.

> **R1 — approve any change of meaning.** If a converted formula was edited by hand during this
> run to get past an import error, a lint finding or a number mismatch, and its meaning now differs
> from the source, list each one before import: the source expression, the formula, and the
> difference in one line. Wait for the user to approve each. Look for a form that keeps the source's
> meaning first. See [R1](../../shared/schemas/ts-model-conversion-invariants.md#r1--a-formula-whose-meaning-differs-from-the-source-is-approved-before-import).

Before importing, show the user a summary built from the Step 9 `build-model` summary
JSON (and `translated.json`/`parsed.json` for the formula log): tables from `tables[]`
(`alias`/`name`/`fqn`), column lists from `columns.attributes`/`columns.measures`,
formula translations from `translated.json`'s `translated[]`/`skipped[]` entries,
window markers from `window_measures[]` (`name`, `ts_expr`, each annotation's `detail`
as the assumption line), and Spotter from `spotter_enabled`. Console template:
[references/console-templates.md](references/console-templates.md)
"Step 10 — Review checkpoint console template".

Wait for user confirmation before proceeding.

If the user selects **file**, skip to [Step 10-FILE](#step-10-file-output-tml-files-file-only-mode).

---

### Step 10U: Update merge with `ts semantic merge`

Update path only. The merge keeps or replaces ThoughtSpot's edits by `{mode}`. It runs
offline and imports nothing. Rules, report layout and overrides:
[references/update-mode.md](references/update-mode.md).

#### 10U.1 Merge

Before every run of 10U.1, the first and each rerun, export the live Model again:

```bash
ts tml export {guid} --fqn --associated --parse --profile {profile} > "{work}/current.json"
```

The import starts from this export, so an older one would undo what changed since. I.e.
edits made in ThoughtSpot during Steps 4 to 9, or a column `/ts-dependency-manager`
removed in 10U.4. Check that the export's Model entry (`type: model`) has a `guid` that
equals `{guid}`; stop if not. The merge takes the Model's GUID from this file, not from
`{guid}`.

```bash
ts semantic merge --proposed ./tml_out/{model_name}.model.tml --identity summary.json \
  --current "{work}/current.json" --source databricks --mode {mode} \
  --profile {profile} --org {org} --output-dir ./merged
```

- `--profile` and `--org` find the last sync's base in the local store. The command does
  not read `TS_PROFILE`, so pass `--profile` every time.
- **A SQL View source (Step 5T):** export the SQL View Step 5T imported this run (the GUID
  it recorded), and add
  `--proposed-tables "{work}/proposed-tables.json"` to the merge. The `fqn` row then
  compares its query with the old SQL View's; without it, the row says the two queries
  could not be compared.

  ```bash
  ts tml export {sql_view_guid} --parse --profile {profile} > "{work}/proposed-tables.json"
  ```

- The report JSON goes to stdout and to `./merged/merge-report.json`. The console
  report goes to stderr.

#### 10U.2 Read the exit code

Import only after exit 0.

| Exit | Meaning | Next |
|---|---|---|
| 0 | Merged | Continue |
| 1 | Failed; nothing is written to `./merged` | Show the one-line cause on stderr; fix it and rerun |
| 2 | Usage error; the command never ran | Fix the command. An earlier run's files may still be in `./merged`: do not import them |
| 3 | Every file written, but the report's `errors` is not empty: a dangling `[formula_x]` reference, a Table at another location than the source's, or a `table:{key}` `fqn` row with no override (every such row is an error until one decides it) | Show each error. The user overrides or fixes it first (a location: Step 8, then build again; an `fqn` row: 10U.3); then rerun |

#### 10U.3 Show the report

Use the console template in
[references/console-templates.md](references/console-templates.md) "Step 10U — Update
merge review". "Needs a decision" comes first.

- **Warnings** (`warnings` is not empty): the last sync's record was ignored, so the
  merge is two-way. Usually an import ran without `ts semantic record` after it;
  show each warning first ([update-mode.md](references/update-mode.md#the-base-and-a-first-resync-without-one)).
- **No base** (`has_base` is false): the merge is two-way, and each row reads "unknown
  origin". In mode b, "Needs a decision" lists every ThoughtSpot value Databricks
  overwrites. Tell the user they can rerun with mode c to keep those values.
- **No base, an item not in ThoughtSpot:** it comes back in every mode, mode c
  included, under "Needs a decision". It may be new, or deleted in ThoughtSpot on purpose.
- To keep such an item out, override its `item` row with `take: current`, i.e.
  `{"item_key": "column:CUSTOMERS::NAME", "property": "item", "take": "current"}`.
- **A `table:{key}` `fqn` row:** the build names another Table object for the table: the
  source moved, or a SQL View source (Step 5T) got a new SQL View, which happens on every
  run. Every column on it reads the Table the row keeps
  ([update-mode.md](references/update-mode.md#a-source-table-that-moved)).
- The row keeps the old Table, in every mode, and is an error (exit 3) until an override
  decides it. Security lives on the Table object, and the export cannot show all of it.
- Its `why` says what `take: current` keeps: the old Table at the old location, or the old
  SQL View and its query. For two SQL Views it says whether the queries are the same,
  differ (both shown) or could not be compared.
- Before writing `take: proposed`, check the old Table (`current` on the row) in three
  parts, as [update-mode.md](references/update-mode.md#check-the-old-table-before-take-proposed)
  says. RLS rules and column security rules (CSR) are read from ThoughtSpot; a CSR read
  that fails (non-zero exit) is unknown, never "none":

  ```bash
  ts security column-rules get {old Table guid} --profile {profile}
  ```

  Column-level sharing is the user's word: no command reads it reliably. Do not use
  `ts share status --columns` as evidence. Ask: "Does the old Table use column-level
  sharing to hide columns from a group? (Y / N / unsure)".
- Write `take: proposed` only when all of these hold, and the user agrees:
  - each RLS rule found is recreated on the new Table;
  - each column CSR restricts is restricted alike on the new Table (`ts security
    column-rules get {new Table guid}`); CSR unknown: the user confirms the old Table has
    no rules or each is recreated, recorded as their word;
  - the user answered N, or Y and the grants are recreated on the new Table.
  `/ts-security-columns` sets up both column mechanisms.
- Never write `take: proposed` while RLS is unknown, the user is unsure, or rules or
  grants are not yet recreated. Leave the row undecided (exit 3, nothing imported), or
  the user chooses `take: current`, knowing what it keeps.
- **`take: current` on a SQL View whose queries differ** keeps the old query, so the
  Model's numbers stay as they were, not as the Metric View now defines them: i.e. a
  filter the Metric View gained is ignored. Tell the user, and do not offer it as the
  routine choice. When the queries could not be compared, show the old one from the `why`
  and the new one from Step 5T, and let the user compare them before choosing.
- Show the result in the console template's form: what was read from ThoughtSpot, and
  what is the user's word.
- **A column moved to a new item:** a `name` row plus a `properties.aggregation`
  or `properties.column_type` row on one `column:` key, listed as plain changes.
- That happens when the Metric View adds an item on a column another item uses.
  Answers on the column follow it, so their numbers change. Warn the user before
  import ([update-mode.md](references/update-mode.md#a-column-can-move-to-a-new-measure-or-dimension), BL-718).
- **R1:** each `expr` row in "Needs a decision" changes what a formula means, or keeps
  a meaning that differs from the Metric View. Show base, current and proposed, and the
  difference in one line ([R1](../../shared/schemas/ts-model-conversion-invariants.md#r1--a-formula-whose-meaning-differs-from-the-source-is-approved-before-import)).
- **Formulas skipped at translate time** (`translated.json`'s `skipped[]`) are listed too.

#### 10U.4 Check each removal for dependants

The check asks what depends on the Model column the merge removes. It runs on each
column and formula entry in `removals` not checked yet, here and after each rerun in
10U.6. Keep a list of the entries checked and their result.

- A `table:{key}` entry needs no check: mode a drops only a Table nothing in the merged
  Model uses.
- A `join:` entry is not checked: nothing reports what uses a join. Mode a removes
  joins, and so does an override in mode b or c.
- List each `join:` entry in the report as "not checked". An Answer that used the
  join's path can fail after import.
- The user keeps such a join with `take: current` on its `item` row, or accepts that
  risk.
- Find the Model column's display name in `{work}/current.json`:
  - `column:{TABLE}::{COL}`: the `columns[]` entry with that `column_id`;
  - `formula:{id}`: the `columns[]` entry with that `formula_id`;
  - `formula_column:{id}:{name}`: `{name}`, a second column showing the formula.
- Preview the delete of that Model column. Administrators only; it changes nothing.

  ```bash
  ts dependency cascade-preview {guid} --column "{column display name}" --profile {profile}
  ```

**Read the result.** A removal counts as checked only on exit 0 with `"status": "PREVIEW"`:

| Outcome | Result | Next |
|---|---|---|
| Exit 0, `"status": "PREVIEW"`, `objects` empty | Checked: no dependants | The removal may be imported |
| Exit 0, `"status": "PREVIEW"`, `objects` not empty | Checked: dependants | Stop (below) |
| `"status": "BLOCKED"` | Checked: Sets or Spotter feedback in `attached` would go too | Stop (below) |
| Anything else | Not checked | Keep the item (below), and tell the user why |

"Anything else" covers:

- `"status": "REFUSED"`, i.e. "Deleting columns linked to filters is not allowed";
- `"status": "PREVIEW_FAILED"`;
- `"status": "NOT_AVAILABLE"`: cascade delete is switched off on the cluster;
- an HTTP failure, or a display name that matches 0 or 2 columns;
- the refusal to a user who is not an administrator.

The last two lines print one line on stderr and no JSON. Show the status and its
`details`, or the stderr line.

**Stop on dependants.** Show them, and do not import the removal. The user either keeps
the item or deals with the dependants first with `/ts-dependency-manager`.

After that detour, delete that item's override from `./merged-overrides.json`, if it has
one. In modes b and c it has: the `take: proposed` that made the removal. The detour
removed the item in ThoughtSpot, so the fresh export lacks it. Left in, the override
names no row of the rerun's report, and the merge stops with exit 1. Then rerun 10U.1,
which exports the changed Model first, and check again.

**Keep an item** with an override in 10U.6: `take: current` on the entry's `item` row,
i.e. `{"item_key": "column:ORDERS::AMOUNT", "property": "item", "take": "current"}`. A
`formula_column:` entry is the exception: an override on its row stops the merge
(exit 1, "names no row"). To keep it, keep its formula with an override on `formula:{id}`,
which keeps the formula and every column showing it. Do not drop that `formula:{id}` override
and import the removal instead. (This is not the detour above, where the item is already
gone from ThoughtSpot and its override has to go.)

#### 10U.5 Mode a: confirm the clears

`pending_clears` lists the values mode a clears only
with `--confirm-clear`. Before the user confirms, tell them that confirming clears any
table scope ThoughtSpot set on the Metric View filter, so the filter applies to every
query, unless they override that row with `take: current`. Then add `--confirm-clear` to
the merge command. The Spotter setting is not on the list
([update-mode.md](references/update-mode.md#the-spotter-setting)).

#### 10U.6 Collect overrides

The user can override any row: `take: current` keeps
ThoughtSpot's value, `take: proposed` takes Databricks'. Write them to
`./merged-overrides.json`, outside `./merged`, as a JSON list:

```json
[{"item_key": "column:ORDERS::AMOUNT", "property": "description", "take": "current"}]
```

Rerun 10U.1 with `--overrides ./merged-overrides.json` (and `--confirm-clear`, if
confirmed). Show the new report. An override can add a removal: in modes b and c, every
removal comes from one (i.e. `take: proposed` on a "removed from the source" row). So after
each rerun, run 10U.4 on every `removals` entry not checked yet. Repeat until the user
types `done`, with exit 0.

Then go to [Step 11](#step-11-import-the-model). If the user wants files only, keep
`./merged/` and `{work}/current.json`, and go to Step 12 (no record: nothing was
imported). Tell the user to import it only by `./merged/import-steps.md`: re-export,
`ts semantic backup --fresh` (stop on exit 3), lint, import with `--no-create-new
--policy ALL_OR_NONE`, then `ts semantic record`.

---

### Step 10-FILE: Output TML files (file-only mode)

This path is used when the user selected **file** at the Step 10 checkpoint, explicitly
said "file only", or has no ThoughtSpot `DATAMANAGEMENT` access.

**1. Files are already on disk** — Step 9's `build-model --output-dir` wrote
`{model_name}.model.tml` (and `{table_name}.table.tml` for every
`create: true` table). Nothing to generate here.

**2. Report:** console template —
[references/console-templates.md](references/console-templates.md)
"Step 10-FILE — File-only mode report template".

**3. Proceed to Step 12** (Produce summary report) — include the formula translation log
and column summary so the user has the full picture before importing.

---

#### Pre-import validation gate

Before any `ts tml import`, run the mandatory lint gate — see
[`../../shared/schemas/ts-tml-import-gate.md`](../../shared/schemas/ts-tml-import-gate.md)
for the invariant list, the stdin command, and the
update-vs-create `guid` and import-policy rules. Do not import until
`ts tml lint` reports `"clean": true`.

---

### Step 11: Import the model

> **R1:** a fix that changes a formula's meaning needs the user's approval before this import, listed with the difference ([invariant R1](../../shared/schemas/ts-model-conversion-invariants.md#r1--a-formula-whose-meaning-differs-from-the-source-is-approved-before-import)).

**Create path.** A TML with no `guid:` creates a **new** object, even when a model
with the same name exists. That is what a first import wants.

```bash
ts databricks build-model \
  --parsed parsed.json --translated translated.json --tables tables.json \
  --connection "{connection_name}" --model-name "{model_name}" \
  --mv-fqn "{catalog}.{schema}.{view_name}" --output-dir ./tml_out \
  {--spotter-enabled|--no-spotter-enabled} --profile {profile} > summary.json
```

With `--profile`, the command imports the model TML via
`ts tml import --policy PARTIAL` after a clean lint, and reports
`import_status` and `model_guid` in the summary JSON. **Save the GUID** —
Step 11b records the sync under it, and a later update needs it. On
`import_status: "failed"` read `import_error` and consult the common error table.

**Update path.** Import the merged Model, never a rebuild. It carries the existing
Model's `guid:` at the document root, so the import updates it in place.

1. **R1 gate:** every `expr` row in the merge report's "Needs a decision" has the
   user's approval (Step 10U.3).
2. **Every removal checked:** each `column:`, `formula:` and `formula_column:` entry in
   the last report's `removals` was checked in 10U.4 with no dependants. Otherwise go back
   to 10U.4. A `join:` entry has no check; the user saw it listed as "not checked".
3. **Lint:** `ts tml lint --file ./merged/merged.model.tml`. Do not import until it
   reports `"clean": true`.
4. **Re-check and back up:** export the Model again, then compare it with the export the
   merge read and keep that one as the backup:

   ```bash
   ts tml export {guid} --fqn --associated --parse --profile {profile} > "{work}/pre-import.json"
   ts semantic backup --export "{work}/current.json" --fresh "{work}/pre-import.json" \
     --model-guid {guid} --profile {profile} --org {org} --backup-dir "{work}/backups"
   ```

   Exit 3: the Model changed in ThoughtSpot since 10U.1, and its `differences` say where.
   Import nothing; show them and run 10U again from 10U.1. Exit 1: stop and show the
   stderr line. Exit 0 also marks the sync record "import attempted", until 11b. Exit 0: show `backup.model_tml` with the Step 11 backup template in
   [references/console-templates.md](references/console-templates.md).
5. **Import:**

   ```bash
   ts tml import --file ./merged/merged.model.tml --no-create-new --policy ALL_OR_NONE \
     --profile {profile}
   ```

   Check that the response's status is OK and its GUID is `{guid}`. To undo an import, put
   back the pair step 4 printed, never a file picked from `{work}/backups` by name:
   [references/update-mode.md#undo-an-update-import](references/update-mode.md#undo-an-update-import).

**Common import errors:** see
[`ts-tml-import-gate.md` § 4](../../shared/schemas/ts-tml-import-gate.md#4-common-import-errors).

---

### Step 11b: Verify Import and record the sync

Follow [`ts-tml-import-gate.md` § 5](../../shared/schemas/ts-tml-import-gate.md#5-post-import-verification).

Then record what Databricks proposed, so the next update has a base. Run it only if the
import succeeded. It reads local files; there is no re-export.

```bash
# Update path:
ts semantic record --next-base ./merged/next-base.json --model-guid {guid} \
  --profile {profile} --org {org} --source-name {catalog}.{schema}.{view_name}

# Create path, after the first import:
ts semantic record --proposed ./tml_out/{model_name}.model.tml --identity summary.json \
  --model-guid {model_guid} --profile {profile} --org {org} \
  --source-name {catalog}.{schema}.{view_name}
```

It writes `~/.claude/semantic-sync/{profile}/{org}/{guid}.json` on this machine and
prints its path. On the create path it refuses an identity that misses a formula;
build-model's summary names each formula it writes. A missing record does not block a
sync. If the record fails, say so in the Step 12 report, and run it again once the cause
is fixed. Until then the last record keeps the mark Step 11's backup set, and the next
update merges two-way with a warning.
The record is on this machine only. Another machine's next update merges two-way; after
one, delete this machine's record before syncing from here again (update-mode.md).

---

### Step 11c: Verify the numbers — `ts databricks verify`

Lint and import both passed Models that returned wrong numbers (BL-638). This step runs
the same queries on the Metric View and on the Model, and compares every cell (BL-639).
It needs the Databricks warehouse and the imported Model. Skip it in file-only mode and
when starting from YAML files; then say in the Step 12 report that the numbers were not
compared.

**1. Check that the data can show a difference.** A match proves only what the data can
show: two results in BL-639 matched on lucky data. Query the source tables (the SQL
execution pattern above) and tell the user which of these the data lacks:

- The latest period is not the current one. Otherwise a `today()`-based flag matches by
  luck.
- Rows with a NULL or unmatched foreign key, so a join that drops or keeps them shows.
- Several periods for each semi-additive (`window:`) measure, so the total spans them.
- Values that differ only in case, where a formula compares strings (`LIKE`, `=`).
  ThoughtSpot compares strings case-insensitively (BL-333), so expect a difference there.

Never add rows to the user's tables. When the data lacks one, the match cannot show that
case; say so in the Step 12 report.

**2. Run it.**

```bash
ts databricks verify \
  --parsed parsed.json --translated translated.json \
  --model-tml "./tml_out/{model_name}.model.tml" \
  --mv-fqn "{catalog}.{schema}.{view_name}" --model-guid {model_guid} \
  --profile {profile} --dbx-profile {databricks_profile_name} \
  --cluster-tz {cluster_time_zone} --output "{work}/verify_report.json"
```

- `--translated` is Step 6's output, so a measure the converter skipped is reported, not
  failed.
- `--model-tml` is the file Step 11 imported; `--model-guid` is the Model's GUID. The
  command plans from the imported Model's export and fails if it differs from the file.
  On the update path pass `./merged/merged.model.tml` and `{guid}`. A column renamed in
  ThoughtSpot that the merge kept is reported `missing`: the check matches by display name.
- `--dbx-profile` is the profile's `name` in `~/.claude/databricks-profiles.json` (Step 1),
  not its `dbx_profile` field.
- `--cluster-tz` is the ThoughtSpot cluster's time zone; ask the user if it is not known
  (default `UTC`). AgentQL returns a DATE at midnight in that zone. A wrong zone moves each
  date by a day: monthly rows show on one side only, daily rows as value mismatches
  between neighbouring days. Run again with the right zone.
- A dimension Databricks returns as a TIMESTAMP, i.e. `DATE_TRUNC('MONTH', d)`, is
  converted to the cluster's zone, while the Model's date formula is not. On a cluster
  not on UTC, its rows then show on one side only, hours apart, in either zone (BL-714).
  Compare that shape period by period before reporting a mismatch.
- `{work}` is a working folder outside the repository and the user's files (the
  scratchpad, or a folder the user names). The report holds warehouse values.

The default shapes are the total, each dimension, each boolean flag filtered `= true` and
`= false`, and a search filter: the total filtered on one dimension value, which puts a
filter beside every measure, LOD columns included. For a case the defaults miss, run it
again with `--shapes`, which replaces them; the format is in `tools/ts-cli/README.md`.
ThoughtSpot compares a string literal case-insensitively and Databricks does not, so pick
a value with no case variant. E.g. a monthly semi-additive measure grouped by year, or one
region's rows by month:

```json
[{"label": "by year", "dims": ["order_year"], "filter": null},
 {"label": "East by month", "dims": ["order_month"], "filter": ["region", "'East'"]}]
```

**3. Read the result.** Exit 0 only for status `match`. Otherwise show the user:

- `mismatch`: each shape that did not match (key, measure, both values), and each entry
  of `problems`: an MV entry the Model lacks (`missing`), one on a column of the wrong
  type, or an imported Model that differs from the TML file.
- `error`: each shape that could not run, with its error.
- `no_data`: no shape compared a value. Say the numbers were not compared.
- `incomplete`: no search filter ran (the `search_filter` entry says why). Add a filtered
  shape with `--shapes`, or say the filter case was not compared.

Also list what was not compared: `skipped_by_converter` and `not_verifiable`.

> **R1:** a mismatch is reported, never fixed by changing what a formula means. Look first
> for a form that keeps the source's meaning. A fix that changes the meaning needs the
> user's approval before the re-import, listed with the difference ([invariant R1](../../shared/schemas/ts-model-conversion-invariants.md#r1--a-formula-whose-meaning-differs-from-the-source-is-approved-before-import)).
> On the update path a re-import is a new merge (10U from 10U.1) and Step 11's guarded
> import, never an edited `merged.model.tml`. After a re-import, run this step again.

---

### Step 12: Produce summary report

After a successful import (or file output), generate the Markdown report
(Model Import Complete header, Columns Imported, Formula Translation Log, Not
Mapped, Numbers verified). The last holds Step 11c's status, the cells compared, any
mismatches, the search filter, the measures not compared, and what the data could not show
(or why the numbers were not compared).
On the update path it names Step 11's backup, the only backup for an undo: when `{work}` is
the scratchpad, which can be cleared, tell the user to move both files somewhere durable.
Separately, give 3-5 suggested Spotter test questions based on the
dimensions and measures present. Both templates:
[references/console-templates.md](references/console-templates.md)
"Step 12 — Summary report template" / "Suggested test questions template".

---

### Step 13: Cleanup

Remove any temporary files written during the workflow:

```bash
rm -f /tmp/ts_model_build_*.yaml /tmp/ts_model_build_*.json
```

The `ts` CLI manages its own token cache — do not remove `/tmp/ts_token_*.txt`
unless the user explicitly requests a logout.

---

## Multiple Metric View conversion

After completing Step 12 for one view, ask:
"Convert another Metric View?" If yes: return to Step 2. Reuse the already-confirmed
ThoughtSpot and Databricks profiles. Do not re-authenticate between views.
Each view gets its own `{work}` folder (Step 3.5), and its own `{work}/current.json`.

---


### ThoughtSpot's Databricks queries run non-ANSI (BL-358)

A known divergence, documented 2026-10-07 (formula fidelity M2): ThoughtSpot's queries over a
Databricks connection behave as **non-ANSI**, while a Databricks SQL warehouse session defaults to
`ansi_mode = true`. Where the source raises, the converted measure returns a value: BIGINT
overflow **wraps** (`I1 + 9223372036854775800` → −9223372036854775804 — a wrong number), an
out-of-range integer cast clamps (2147483647), and a malformed cast or a zero divisor gives NULL.
No formula form avoids it — a pass-through runs in the same session. Review any measure with
BIGINT arithmetic near the limits. See `agents/shared/mappings/ts-databricks/ts-databricks-formula-translation.md`
→ "Non-ANSI semantics on a ThoughtSpot Databricks connection".

### String comparisons become case-insensitive (BL-333)

ThoughtSpot lowercases both sides of every string comparison (`=`, `!=`, `in { }`, `<`/`>`, `contains`, `strpos`; live-probed 2026-10-06/07). A source comparison that is case-sensitive (Databricks' default `UTF8_BINARY` collation) therefore matches more rows after conversion: `'abc'` now equals `'ABC'`, and ordering comparisons can change. This is an accepted, documented trade-off. Where exact case matters for a specific formula, hand-edit it to `sql_bool_op ( "{0} = {1}" , [col] , 'x' )` (or `CONTAINS({0}, {1})`). See `agents/shared/schemas/thoughtspot-formula-patterns.md` → "String comparison is case-insensitive". `ts databricks translate-formulas` annotates each formula and filter that compares a string with a literal or a text expression (`string_case_approximate`).

## Changelog

| Version | Date | Summary |
|---|---|---|
| 1.23.0 | 2026-12-10 | **Update mode merges instead of rebuilding (ts-cli v0.232.0, semantic sync phase 1).** A resync of a Model this skill built no longer replaces it. Step 3.5 asks for a master mode: b (Databricks, for what it defines; the default), a (Databricks, for all it defines: items it lacks are removed, and `ai_context`, hidden, format and index type cleared after the user confirms; it compares nothing else, so every other column and Model property stays, parameters, `is_bypass_rls` and Spotter settings included) or c (ThoughtSpot, where it has a value). Step 10U merges the new build into a fresh export with `ts semantic merge`, shows the report ("Needs a decision" first) and imports onto the same GUID with `--policy ALL_OR_NONE`, after `ts semantic backup` checks the Model is unchanged since the merge read it and keeps that export as a dated backup (restore: `references/update-mode.md`, with the same checks; verified live: open-items #3); a files-only exit gets `./merged/import-steps.md`, the same checks for a later import; the backup also marks the last record "import attempted", so until Step 11b records the sync with `ts semantic record`, the next merge is two-way, with a warning. Step 7 finds the Model's Tables by `db`, `schema` and `db_table`, and a source table that moved under the same name is a decision; Step 8A takes only a Table at the source's location, and the merge refuses one kept at another (exit 3). No mode takes the new Table of a moved table, or a SQL View source's new SQL View, until an override says so: the row keeps the old Table and is an error (exit 3), since the export never shows column security rules or column-level sharing. Before any `take: proposed`, Step 10U.3 reads the column security rules (`ts security column-rules get`; a failed read is unknown until the user confirms, as their word) and asks the user about column-level sharing, which no command reads reliably; it never takes the new Table on an unsure answer or an unknown RLS read. The row's `why` says what `take: current` keeps; for a SQL View, 10U.1 passes Step 5T's new view (`--proposed-tables`), and the row says whether the two queries are the same text, differ only in whitespace, differ or could not be compared. `ai_context`, synonyms, formulas and a filter's table scope made in ThoughtSpot survive modes b and c. The merge carries the Spotter setting and the Spotter instructions from ThoughtSpot, unchanged, in every mode; it ignores the source's values and lists no row. `{org}` is `0` on a cluster without Orgs. The translator now refuses, with the reason in `skipped[]`: a cast to a timestamp; a cast to text over an aggregate or a number literal, which gave `to_string` or the bare number (1.20.1); a row-level pass-through over an aggregate; and `ANY_VALUE` of a dimension that is not constant per group. `DATE_ADD` and `ADD_MONTHS` over a TIMESTAMP cut the time of day with `date ( )`. A comparison of a string with a literal or a text expression gets a `string_case_approximate` annotation, since ThoughtSpot compares strings ignoring case. Step 11c says how to read a TIMESTAMP dimension on a cluster not on UTC (BL-714). Run live end to end on 2026-12-10: open-items #2 |
| 1.22.2 | 2026-12-04 | **A literal counted under an LOD condition is skipped (ts-cli v0.230.3, BL-676).** A measure that counts or sums a literal under a condition on a partitioned LOD dimension, such as `COUNT(1) FILTER (WHERE region_total > 100)`, `COUNT(*)` or `SUM(5)` with that filter, or `SUM`/`COUNT`/`AVG(CASE WHEN region_total > 100 THEN 1 …)`, was translated with the LOD as its only column input, so ThoughtSpot would count groups where Databricks counts rows (inferred from the derived-table probe; not live-probed, BL-699). It is now skipped with the reason, unless the aggregate also reads a column of the source table other than that LOD's own partition keys. A joined table's column, a string literal and a running or moving aggregate's sort column do not count, so the windowed forms are skipped too. A measure that translates only on such a read carries a `pending_verification` annotation, which Step 6 surfaces. `MAX(x) FILTER (…)`, `MIN` and `COUNT(DISTINCT)` over a partitioned LOD now translate in their `FILTER` form too, as they already did without it. A measure that uses a partitioned LOD is skipped when a name it reads holds `[` or `]` (`Amount [USD]`): how ThoughtSpot escapes a bracket inside a reference is unverified (BL-699). A name holding a lone `]` followed by a quote, a parenthesis or another reference (`` `p]'x` ``, `Owner]'s flag`) is not yet caught and still passes as on main (BL-699 item 6). |
| 1.22.1 | 2026-12-02 | **A dimension named by another dimension or an aggregate (ts-cli v0.228.1, BL-629).** A direct dimension that is only another dimension's name (`status_code: status`) becomes a formula referencing that dimension, and `SUM`/`AVG`/`MIN`/`MAX`/`COUNT(DISTINCT)` over a dimension aggregates it. Both read the same-named source column before, so a measure filtered on the alias returned 0 in ThoughtSpot while Databricks counted correctly. A name matching a dimension the converter skipped is now refused rather than read as the column, and an additive aggregate over a partitioned LOD dimension is skipped (its grain differs). Re-converting into an existing Model (`--existing-guid`) turns such aliases and aggregates, which were table columns, into formulas of the same name. Still open: a window `order:` through an alias (BL-629). |
| 1.22.0 | 2026-11-27 | **Verify the numbers (BL-639, ts-cli v0.228.0).** A new Step 11c runs `ts databricks verify` after import when the warehouse is reachable. It runs the same query shapes on the Metric View (`MEASURE()`) and the imported Model (AgentQL) and compares every cell by its Databricks type: counts and integers exactly, DECIMAL at its scale, text exactly, only DOUBLE within a tolerance. Default shapes: the total, each dimension, each boolean flag filtered `= true` and `= false`, and a search filter on one dimension value (a string, else an integer, else a date), which puts a filter beside every LOD column. When no value qualifies and no flag filter compared data, the run is `incomplete`, not a match. An MV entry the Model lacks fails the run unless translate-formulas skipped it, as does one on a column of the wrong type, or an imported Model that differs from the TML file. `--cluster-tz` decodes DATE keys, which AgentQL returns at midnight in the cluster's zone. Before running, the step checks the data can show a difference: a latest period that is not the current one, NULL or unmatched keys, several periods per semi-additive measure, and values that differ only in case. A mismatch is reported, never fixed by changing a formula's meaning (R1). Step 12 reports the result in a new Numbers verified section. |
| 1.21.0 | 2026-11-27 | **Start from Metric View YAML files (BL-641), and approve any change of meaning (R1, BL-640).** (1) A new entry at Step 0 for definitions held as files with no workspace access: work on copies (the YAML from a `CREATE … AS $$ … $$` wrapper, with its view name recorded), skip Steps 1-4, run Steps 5-12 per view, say what cannot be checked (the MV-on-MV check beyond the set, a SQL source, column types, that the tables exist), and route Step 8 by what exists: existing Tables via 8A, else column types from the user or a `--tables auto` preview. (2) **A change of meaning needs approval (R1, BL-640).** If a converted formula was edited by hand during the run to get past an import error, a lint finding or a number mismatch, and its meaning now differs from the source, the step before import lists each one (source, formula, the difference) and waits for the user to approve it. The rule is in `ts-model-conversion-invariants.md` R1. |
| 1.20.1 | 2026-11-27 | **Casts and names (ts-cli v0.227.2).** (1) A cast to text (`STRING`, `VARCHAR(n)`, `TEXT`, `CHAR`) is no longer dropped (BL-633). Over a column it is the warehouse's own cast, `sql_string_op ( "CAST({0} AS STRING)" , [T::x] )`; over `SUM`/`COUNT`/`AVG` it is `to_string`. Over any other expression it is skipped with the reason, because its text depends on the warehouse type. (2) `CAST(DATE_TRUNC('MONTH', d) AS DATE)` translates to `start_of_month ( d )`: ThoughtSpot rejected the `to_date ( start_of_month ( … ) )` it produced at import. (3) With no `display_name`, a `name` cased by its author (`SKU Type`, `Is eBook`) is used as written; snake_case, all-lower and all-upper names are still title-cased (BL-631). **Re-converting into an existing Model** (`--existing-guid`) renames such columns, and their formula ids, from the old title (`Sku Type`) to the name as written (`SKU Type`); check Answers and Liveboards that use them. Titles that differ only by case now fail as duplicates. Three converted Metric Views, imported unpatched, matched Databricks in 6,549 cells. |
| 1.20.0 | 2026-11-27 | **Latest-period windows and flags convert (ts-cli v0.227.1).** (1) A window ordered by a date built from an integer key, `TO_DATE(CAST(key AS STRING), 'yyyyMMdd')` or `'yyyyMM'`, is ordered by the key, for `range: current` without an offset (BL-634); it was refused, skipping the semi-additive measures. (2) A whole-table dimension `AGG(expr) OVER ()` maps to `group_aggregate ( … , { } , { } )` (BL-635); `parse-mv` used to refuse it. (3) A dimension comparing a row to that dimension (`period = latest_period`) is emitted as a scalar subquery in `sql_bool_op`, because ThoughtSpot's SQL for the `group_aggregate` comparison gives wrong numbers (BL-638). It covers one comparison against a `MAX`/`MIN` `OVER ()` dimension over source columns of a three-part source; a computed dimension that reads it in any other form is skipped with the reason. A measure naming it is translated with a note that it is unverified. |
| 1.19.3 | 2026-11-27 | **Three emission defects (ts-cli v0.225.3).** A dimension named in a later dimension's or a measure's expression, such as `QUARTER(order_month)`, became a nonexistent fact-table column and failed import. It now resolves to that dimension's formula id or column, under Databricks' scope rules (live-probed): by `name` only, only dimensions defined earlier, and never inside `filter:`. A direct dimension or a simple aggregate naming a computed dimension is still open (BL-629). A column and a formula with one display title no longer silently lose the column; build-model fails and names the title (BL-630). `first_value`/`last_value` inside arithmetic, from inlining semi-additive measures or from a multi-aggregate semi-additive window, is wrapped in `sum ( … )`, which ThoughtSpot requires at import (BL-637, live-verified) |
| 1.19.2 | 2026-11-26 | **Conditionals are bracketed (ts-cli v0.225.1, BL-632).** ThoughtSpot's `else` is greedy: `if ( c ) then a else b = x` compiles to `CASE WHEN c THEN a ELSE (b = x) END`. A `CASE`, `IF`/`IFF` or `COALESCE` followed by an operator therefore converted to a silently wrong formula. The commonest MV filter, `COALESCE(is_deleted, false) = false`, kept only the deleted and NULL-flag rows (live-verified). Every conditional is now emitted as `( if … )`. As a whole call argument the brackets are dropped. **Re-convert any Model whose MV `filter:`, dimensions or measures have a conditional followed by an operator** |
| 1.19.1 | 2026-10-07 | **The compiled `safe_divide` form reads back as `safe_divide` (ts-cli v0.173.0, BL-374).** A measure written `CASE WHEN b = 0 THEN 0 ELSE a / NULLIF(b, 0) END` (also `IF` / `IFF`, or ELSE `a / b`) — what `ts-convert-to-databricks-mv` emits — becomes `safe_divide ( a , b )` instead of `if ( b = 0 ) then 0 else a / b`. Same value on every NULL / zero input; `b` must be the same expression in both places, and any other shape keeps the literal reading. `IFF` (Databricks' synonym for `IF`) is now read. Comment stripping honours backslash-escaped quotes (`'a\' -- b'` had lost `-- b'`, BL-382) |
| 1.19.0 | 2026-10-07 | **Week-dependent formulas are flagged (ts-cli v0.170.0, BL-334 item 2).** A translated entry whose formula calls `start_of_week`, `day_number_of_week`, `week_number_of_*` or `diff_weeks` (from `DATE_TRUNC('WEEK')`, `WEEKOFYEAR`, `DAYOFWEEK` …) carries a `week_start_assumption` annotation with the shared Monday-week-start advisory — computed after `MEASURE()` inlining, so a measure over a week-dependent measure is flagged — and so does the MV `filter` entry (new `annotations[]` field). No calendar argument is emitted and no formula text changes; nothing is skipped |
| 1.18.0 | 2026-10-07 | **Quote-bearing literals, `a * b / c`, and trigonometry (ts-cli v0.165.0, BL-364, BL-365).** A `\'` literal is decoded (it was refused) and emitted double-quoted; `'it''s'` is read as Databricks does, two adjacent literals (`its`); a quote-bearing literal in a template is bound; a product under a division is bracketed; trigonometry is mapped (radians; was refused). M2 `dbx-trig-*`, `dbx-quote-*`, `dbx-prec-*` MATCH |
| 1.17.0 | 2026-10-07 | **Formula fidelity M2 findings fixed** (BL-357, BL-359..362, ts-cli v0.163.0; live M2 re-run 0 silent wrong answers, 0 import failures, 0 declines in 114 cases). `x / NULLIF(y, 0)` is plain `x / y` (it was `safe_divide`, 0 on a zero divisor); `COALESCE(… / NULLIF(…, 0), 0)` is `ifnull ( safe_divide ( … ) , 0 )` — zero only where the source asks for zero. `CAST(… AS BIGINT/LONG)` is a 64-bit pass-through (`to_integer` is 32-bit on Databricks); `CAST(… AS DECIMAL(p,s))` rounds as the source does. `a DIV b`, `FLOOR`/`CEIL` with a scale, `%`, `\|\|`, `LIKE`/`ILIKE`/`RLIKE`, n-ary `COALESCE`, `NVL`, `NVL2`, `zeroifnull`, `nullifzero`, `try_divide`, `concat_ws`, `instr`, `bround`, `trunc`, `last_day` and `to_date(column)` now translate; an unknown keyword operator is refused instead of read as a column. Documents the non-ANSI behaviour of ThoughtSpot's Databricks queries (BL-358) |
| 1.16.1 | 2026-10-07 | Documents that string comparisons become case-insensitive in ThoughtSpot (BL-333, accepted). No behaviour change. |
| 1.16.0 | 2026-10-06 | **`SUBSTRING`/`SUBSTR`, `months_between` and 3-argument `DATEDIFF` fixed** (BL-340, BL-342, BL-345, ts-cli v0.160.0). `DATEDIFF(unit, s, e)` counts **complete** units elapsed, which no `diff_*` does: every 3-argument unit (`MONTH` was `diff_months`) is now an exact `sql_int_op ( "DATEDIFF(MONTH, {0}, {1})" , s , e )` pass-through, and `DAY` stays `diff_days` only between two columns known to be DATE — never in this converter, which has no column types; the newly accepted units (`WEEK`, `QUARTER`, `YEAR`, `HOUR`, …) used to be refused. `SUBSTRING(s, pos, len)` was a bare rename to the zero-based `substr`, shifting every substring one character; it is now `substr ( s , pos - 1 , len )` with a literal `pos` folded, and a `sql_string_op` pass-through for a `pos` ≤ 0 (negative counts from the end) or a non-literal one. `SUBSTR` is accepted too. `months_between(a, b[, roundOff])` was `diff_months`, a boundary count; it is an exact `sql_double_op` pass-through keeping a literal `roundOff`. Read from the Databricks docs and the shared Snowflake evidence, not run on a cluster |
| 1.15.4 | 2026-10-06 | **A standalone `NULLIF(x, 0)` no longer translates to `null_if_zero ( x )`**, which ThoughtSpot rejects at import (VALIDATE_ONLY, se-thoughtspot 2026-10-06, BL-344); it now emits `( if ( x = 0 ) then null else x )`. `x / NULLIF(y, 0)` → `safe_divide` is unchanged (ts-cli v0.158.0) |
| 1.15.3 | 2026-10-06 | **`DATEDIFF` and `MONTHS_BETWEEN` no longer translate with the opposite sign** (BL-336, ts-cli v0.156.3). ThoughtSpot `diff_*(end, start)` takes the later date first, but 2-arg `DATEDIFF(e, s)` became `diff_days(s, e)`, 3-arg `DATEDIFF(unit, s, e)` became `diff_<unit>(s, e)` and `MONTHS_BETWEEN(a, b)` became `diff_months(b, a)`, so every value had the wrong sign. All now emit the end date first. The mapping doc, rules and coverage matrix rows are corrected. `DATEDIFF(MONTH, …)` and `MONTHS_BETWEEN` are still flagged as approximate: complete or fractional months against month boundaries |
| 1.15.2 | 2026-10-06 | **`DAYOFWEEK` no longer translates to a silently wrong number (ts-cli v0.156.2, BL-334).** Databricks `DAYOFWEEK` is 1 = Sunday … 7 = Saturday; ThoughtSpot `day_number_of_week` is fixed 1 = Monday (live-probed 2026-10-06), so the old rename was wrong on every day. `DAYOFWEEK(d)` / `EXTRACT(DOW FROM d)` now emit `( mod ( day_number_of_week ( d ) , 7 ) + 1 )`, `WEEKDAY(d)` (0 = Monday) emits `( day_number_of_week ( d ) - 1 )`, and `EXTRACT(DAYOFWEEK_ISO FROM d)` is the clean rename. Offset math shared in `formula_common.ts_weekday_number` |
| 1.15.1 | 2026-10-06 | **`ROUND(x, d)` no longer translates to a silently wrong number (ts-cli v0.156.0, BL-331).** ThoughtSpot `round(x, n)` takes a rounding *increment*, not a digit count (live-probed 2026-10-06: `round(1234.5678, 2)` = 1234). Now `round(x, 10^-d)` (`2` → `0.01`, `0` → `1`, `-2` → `100`); a non-literal `d` passes through as `sql_double_op`, refused over an aggregate. Coverage-matrix row 44a |
| 1.15.0 | 2026-09-28 | **Period comparisons are no longer translated by default (ts-cli v0.151.0, BL-322).** `range: current` + `offset:` windows went to `moving_sum ( m , N , -N , order )`, a row-lag that is exact only when the query is grouped by the window's own order dimension with every period present. Measured against Databricks with the ts-model-parity metric matrix on a 136-measure budget/forecast MV: at a coarser grain it returns NULL, at a finer grain a plausible wrong number (`py_monthly` by date = the value 12 days back), and with a gap a silently shifted period. They now land in `skipped[]` with the reason; `--allow-row-lag` restores the approximation with a `row_lag_approximation` annotation. Coverage matrix #37/#80/#81 and new limitation L14. |
| 1.14.0 | 2026-09-28 | **Budget/forecast Metric Views convert end to end (ts-cli v0.149.0, BL-315/BL-316).** (1) **Fix — a day-grain window `offset:` was dropped silently:** `range: current` + `offset: -364 day` ordered by a raw date became `last_value(…)`, so "prior year" returned this year's value; it is now the `moving_sum` LAG. (2) **New mappings**, each number-matched against Databricks: a whole-table scalar subquery over the MV's own source (`(SELECT MAX(dt) FROM <source> WHERE …)`) → `group_aggregate(…, {}, {})`; `NOT IN`; `FILTER (WHERE …)` anywhere in an expression; `SUM(SUM(x)) OVER ()`; week-grain / date-shifted order dimensions (ordered by the dimension's formula); windows on ratio measures. (3) **Two new caveats surfaced at Step 10:** a LAG returns NULL when the query's date filter excludes the prior period (`one_row_per_period` text), and a scalar cap inside a window is emitted as `today() - 1` (`cap_assumption`). Coverage matrix rows #80–#87, L13. Refused rather than approximated (each lands in `skipped[]` with a reason): a scalar subquery on an MV with a global `filter:`, a correlated scalar subquery, `MAX` of anything but the window's order date inside a window, a nested aggregate in a window, `NOT IN` with a `NULL`, and `SUM(SUM(a)/SUM(b)) OVER ()`. |
| 1.13.2 | 2026-09-22 | **Two dangling open-item citations repointed (audit 5.3 class).** The cross-reference inlining rule cited `open-items #4` and the duplicate-`column_id` rule cited `open-items #2`; this skill's open-items.md has only `#1`, so both resolved to nothing. Both claims are in fact invariants — **I9** and **I8** — and now cite those. Caught by the new `check_open_item_citations.py`. |
| 1.13.1 | 2026-09-22 | **I7 untranslatable gate added.** Step 6 surfaced the translator's `skipped[]` list for a proceed/omit decision with no instruction to open [ts-databricks-formula-translation.md](../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md) first, so an expression with a documented ThoughtSpot equivalent could be dropped on syntax recognition alone. Now gated by `check_i7_gate.py`, which requires the literal `MANDATORY (I7)` marker in a blockquote citing this skill's own dialect mapping and the invariants doc (2026-09-22 audit finding 9.3). |
| 1.13.0 | 2026-09-02 | **BL-232 — column descriptions reached the TML at the wrong nesting level and were silently discarded on import (ts-cli v0.136.0).** An MV's `comment:` was written to `columns[].properties.description`, but ThoughtSpot expects `description` as a **sibling of `name`** and a Model import **silently ignores unknown keys inside `properties`** — so the TML linted clean, imported with `status_code OK`, and the descriptions were gone. Live-caught 2026-09-02 converting `dunder_mifflin_sales_mv`: 19 of 19 descriptions sent, 0 stored; relocating them to the column root and re-importing the same GUID restored all 19. Synonyms were unaffected because they were already placed correctly two lines away. This mattered most for Spotter, which reads column descriptions as AI context. The reverse leg (`build-mv`) had the mirror-image bug — it *read* `properties.description`, so a genuine ThoughtSpot Model's descriptions never reached an emitted MV `comment:`; the two cancelled out in a TS→MV→TS round-trip, which is how both survived. Worked examples corrected. |
| 1.12.2 | 2026-08-26 | Use `ts metadata search --connection` instead of hand-filtering `dataSourceName`; the old instruction said **equals** where the CLI casefolds (finding 11.1). |
| 1.12.1 | 2026-08-26 | Carry BL-074's prompt-batching rule — ask one question at a time for **dependent** decisions, batch **independent** ones. The rule reached 13 skills but omitted the four conversion skills, which are the most interactive in the repo by ask-count (finding 14.6). A `check_patterns` rule now enforces it above a question-count threshold. |
| 1.12.0 | 2026-07-31 | **BL-174 — generated Model joins get LEFT OUTER semantics, and a measure's `format:` currency now reaches the TML (ts-cli v0.127.0).** (1) `joins[].type` was **`INNER` on every join**, unconditionally. A Metric View has no join-type field because Databricks fixes it — *"In a star schema, the `source` is the fact table and joins with one or more dimension tables using a `LEFT OUTER JOIN`"* ([Joins in metric views](https://docs.databricks.com/aws/en/business-semantics/metric-views/joins), re-confirmed 2026-07-31) — so every fact row with a NULL or unmatched FK was kept by the MV and **dropped** by the Model, making measures read *lower* in ThoughtSpot than in Databricks with nothing in the pipeline warning. Now `LEFT_OUTER`, nested joins included (live-validated on `se-thoughtspot`, `VALIDATE_ONLY`). **This changes the numbers a converted Model returns** — re-convert any Model whose fact FKs are nullable. (2) `format: {type: currency, currency_code: USD}` on a **measure** now writes `properties.currency_type.iso_code`; the data reached `translated.json` and was discarded at assembly, though the reverse leg already implemented the pair. `type: percentage`, `decimal_places` and a `format:` on a `fields:`/`dimensions:` entry stay unmapped — declared as new limitation **L12**. (3) `joins[].cardinality` **keeps** being written: omitting it is refused by the platform ("both  type and cardinality should be defined", live-probed 2026-07-31), so BL-174's third item was resolved on the to-direction instead (see its v1.4.0). Coverage-matrix rows #13/#77/#79 corrected; `ts-from-databricks-rules.md`'s currency row also corrected — the ThoughtSpot field is `iso_code`, not `currency_code`. 13 new tests. |
| 1.11.0 | 2026-07-30 | **BL-171 — `mv_sql.py` stops emitting five non-existent string functions, and `ENDSWITH` is newly mapped (ts-cli v0.126.1).** `_RENAME` translated Databricks `TRIM`/`LTRIM`/`RTRIM`/`REPLACE`/`STARTSWITH` to bare ThoughtSpot names that **do not exist** (live-disproved 2026-07-29, BL-170; re-verified 2026-07-30), so every affected measure or dimension failed at import with `error_code 14516`. `TRIM`/`LTRIM`/`RTRIM` now use `_PASS_THROUGH_HINT` (as `UPPER`/`LOWER` already did) and `REPLACE`/`STARTSWITH` composed handlers; **`ENDSWITH` gains a mapping it never had** (it was unmapped, hence the MINOR bump) as the documented `substr`/`strlen` tail comparison. Coverage-matrix rows #75/#76 lose their "CLI still wrong" caveats. 7 new tests. **All emitted forms live-verified on se-thoughtspot 2026-07-30** (`VALIDATE_ONLY`, nothing persisted). |
| 1.10.3 | 2026-07-29 | **TPC-DS conversion-fidelity cross-validation — seven coverage-matrix corrections (docs only; the behaviour fixes are BL-174/BL-176/BL-180).** Round-tripping apache/ossie's community-reviewed TPC-DS Metric View fixture through this converter and back (`docs/reviews/2026-07-29-ossie-tpcds-fidelity.md` §2) found five defects the matrix did not declare. New row **#77** — the join **type** is not an MV field and Databricks fixes star-schema joins as `LEFT OUTER`, but `mv_build_model.py:236` emits `INNER` unconditionally, so measures read **lower** in ThoughtSpot than in Databricks whenever a fact FK is NULL or unmatched (BL-174). New row **#78** — a dimension/measure `name:` is discarded whenever `display_name` is present, so the MV's queryable identifier is unrecoverable on the reverse leg (BL-166). New row **#79** — measure `format:` is parsed and translated and then never written to `properties.currency_type`, although `ts-databricks-properties.md:109`/`:122` document the pair as mapped and the to-direction already emits it (BL-174). Row **#13** corrected — `cardinality`/`rely` *are* written to TML (`MANY_TO_ONE` on every join), which silently raises the round-tripped MV's Databricks Runtime floor from 17.3+ to 18.1+, not "informational — not written to TML" (BL-174). Rows **#23/#67** now state the semantics change they cause: `x / NULLIF(y,0)` returns NULL on a zero divisor and `safe_divide` returns 0 (BL-180). New limitation **L11** — the file-only path defaults every numeric column to `MEASURE`/`SUM`, so surrogate keys and MV-declared dimensions arrive as summable measures (BL-176). No behaviour change in this release. |
| 1.10.2 | 2026-07-29 | **BL-170 — six string functions corrected to pass-throughs/compositions (docs only; CLI fix is BL-171).** Live verification on se-thoughtspot 2026-07-29 proved `trim`, `ltrim`, `rtrim`, `replace`, `starts_with` and `ends_with` are **all** absent from the ThoughtSpot formula parser. `ts-databricks-formula-translation.md` now maps `TRIM`/`LTRIM`/`RTRIM`/`REPLACE` to `sql_string_op` pass-throughs and `STARTSWITH`/`ENDSWITH` to the `strpos ( ) = 1` / `substr`-`strlen` compositions; `references/coverage-matrix.md` #40/#41 were split, with the corrected mappings in new rows #75/#76. **Caveat: `ts_cli/databricks/mv_sql.py`'s `_RENAME` still emits the bare `trim`/`ltrim`/`rtrim`/`replace`/`starts_with`, so those formulas fail at import until BL-171 lands (`ENDSWITH` has no `_RENAME` entry and is simply unmapped).** |
| 1.10.1 | 2026-07-28 | Extract reference-heavy detail into references/ step files (BL-128) — no logic change; SKILL.md context cost ~13.7k → ~11.4k est. tokens. |
| 1.10.0 | 2026-07-24 | Duplicate `column_id` → formula promotion (ts-cli v0.92.0, BL-132): an MV that references one physical column both as a raw measure and as an aggregate metric (e.g. `F_TIME_TO_RESOLVE` + `AVG(TIMETORESOLVE__C)`) previously emitted two `columns[]` entries with an identical `TABLE::col`, failing `ts tml lint` I8 on import. `ts databricks build-model` now keeps the first occurrence as a `column_id` entry and re-expresses the rest as `fn ( [TABLE::col] )` aggregation formulas (shared `formula_common.promote_duplicate_column_ids` helper, so from-Snowflake behaves identically). A duplicate that is not a re-expressible aggregate is left in place for `ts tml lint` I8 to surface. |

**Older entries:** [references/changelog-archive.md](references/changelog-archive.md); the procedure above already reflects them.
