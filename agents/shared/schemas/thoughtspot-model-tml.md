<!-- currency: thoughtspot — 2026-11 (2026-12-21: documented that a join `on` can hold a literal and cannot hold a function, owner-confirmed, NOT live-probed (BL-740), so the anchor date stays at 2026-11. 2026-11-22: as-of joins REMOVED as a claimed capability -- a bare `>=` FILTERS, it does not SELECT the latest of several qualifying rows, so it is sound only where the data guarantees one match (live probe on se-thoughtspot: half-open range 32 = correct, end condition dropped 88; warehouse oracle agreed on both). Confirms the 2026-09-08 fidelity study and BL-240. Range joins live-verified the same day, generated SQL captured. 2026-11-17: live-verified that joins[].cardinality REJECTS MANY_TO_MANY, in both the Model inline and Table joins_with contexts; the enum is MANY_TO_ONE/ONE_TO_MANY/ONE_TO_ONE. 2026-07-30: live-verified on se-thoughtspot — columns[].description confirmed on formula-backed entries, no data_type on formulas[]/columns[], and the single join-type vocabulary INNER/LEFT_OUTER/RIGHT_OUTER/OUTER confirmed in both Model and Table contexts; earlier 2026-07-30: added columns[] properties.calendar / index_priority / is_attribution_dimension, widened index_type + currency_type from a product-docs sweep; also 2026-07-30, from a 500-document TML property census on se-thoughtspot covering 143 Models: added action_object_associations[] and columns[].properties.value_casing, extended geo_config with the country boolean and custom-map roles, rewrote the calendar value vocabulary, recorded index_priority as a non-integral number, loosened the joins[] either/or framing for 12 observed hybrids, and raised the lesson_plans evidence to 8 Models; prior: validated in 2026-07-11 external sweep; 2026-07-31: live-verified (VALIDATE_ONLY on se-thoughtspot) that an inline model join REQUIRES type and cardinality together -- "both  type and cardinality should be defined" -- and re-confirmed LEFT_OUTER accepted on a real Model's inline joins (BL-174); 2026-09-23: documented model_instructions.data_model_instructions, which had been absent from this file while being read in production -- written up from EXISTING live evidence (confirmed in exported TML, and the ai/instructions/get twin tested on champ-staging 2026-06-18), NOT from a new product probe, so the leading anchor date is deliberately left at 2026-07) -->

# ThoughtSpot Model TML — Construction Reference

How to construct a valid ThoughtSpot Model TML for import with `ts tml import` or the
REST API. Platform-agnostic — applies to any source (Snowflake, Databricks,
Redshift, standalone model creation, etc.).

For Table TML construction, see [thoughtspot-table-tml.md](thoughtspot-table-tml.md).
For parsing exported TML, see [thoughtspot-tml.md](thoughtspot-tml.md).

> Hard rules every Model-producing conversion skill must obey: see [ts-model-conversion-invariants.md](./ts-model-conversion-invariants.md).

---

## Full Model TML Structure

```yaml
guid: "{existing_guid}"        # document root — omit on first import; required to update in-place
model:
  name: MODEL_NAME
  description: "Optional description"
  model_tables:
  - name: FACT_TABLE            # exact ThoughtSpot table object name
    fqn: "{table_guid}"         # GUID of the ThoughtSpot table object
    joins:                      # inline joins — only on the FROM (source) table entry
    - with: DIM_TABLE           # must equal the `name:` of the target entry (case-sensitive)
      'on': '[FACT_TABLE::FK_COL] = [DIM_TABLE::PK_COL]'
      type: INNER
      cardinality: MANY_TO_ONE
  - name: DIM_TABLE
    fqn: "{dim_guid}"
    referencing_join: "join_name_from_table_tml"   # Scenario A only — see below
  # Same physical table used twice: give each entry a different alias
  # - name: LOT_DRUGS
  #   alias: LOT_DRUGS_1
  #   fqn: "{guid}"
  # - name: LOT_DRUGS
  #   alias: LOT_DRUGS_2
  #   fqn: "{guid}"
  columns:
  - name: "Display Name"
    column_id: FACT_TABLE::COL_NAME   # TABLE_NAME::col_name — table name (or alias) from model_tables
    properties:
      column_type: ATTRIBUTE    # ATTRIBUTE or MEASURE
  - name: "Revenue"
    column_id: FACT_TABLE::AMOUNT
    properties:
      column_type: MEASURE
      aggregation: SUM
      format_pattern: "#,##0"   # optional display format
      currency_type:
        iso_code: USD           # optional — adds currency symbol
  - name: "FK Column"
    column_id: FACT_TABLE::CUSTOMER_ID
    properties:
      column_type: ATTRIBUTE
  - name: "Order Count"
    formula_id: formula_Order Count   # references a formulas[] entry by its id
    properties:
      column_type: MEASURE
      aggregation: COUNT
      index_type: DONT_INDEX
  formulas:
  - id: formula_Order Count         # id format: "formula_" + name (spaces preserved)
    name: "Order Count"
    expr: "count ( [FACT_TABLE::ORDER_ID] )"
  properties:
    is_bypass_rls: false
    join_progressive: true
    spotter_config:
      is_spotter_enabled: true
```

---

## Field Reference

### Top-level fields

| Field | Required | Notes |
|---|---|---|
| `guid` | On update only | Document root — NOT inside `model:`. Omit on first import. |
| `obj_id` | No | Document root — ThoughtSpot-assigned content ID (e.g. `DunderMifflinSales-0e4406c7`). Appears after export; do not set manually on import. To change it, use the "Change Object ID" option in the ThoughtSpot UI. |
| `model.name` | Yes | Display name in ThoughtSpot |
| `model.description` | No | Optional description |
| `model.model_tables` | Yes | One entry per physical ThoughtSpot table |
| `model.columns` | Yes | One entry per visible column/formula in the model |
| `model.formulas` | No | Formula definitions — each must have a matching `columns[]` entry |
| `model.parameters` | No | Runtime input parameters — referenced in formula `expr` as `[Param Name]` |
| `model.filters` | No | Model-level pre-filters applied before any query |
| `model.joins_with` | No | Data augmentation joins at the model level (e.g. joining an uploaded CSV to the model) |
| `model.properties` | No | Model-level settings |
| `model.model_instructions` | No | Model-level natural-language coaching for Spotter — see `model_instructions` below. A sibling of `properties:`, not a key inside it. |
| `model.lesson_plans` | No | In-product guided-lesson strings attached to the model — a list of `{lesson_id: <int>, lesson_plan_string: <string>}` entries, a sibling of `properties:` rather than a key inside it. **Shape confirmed 2026-07-30** against 8 real Models on `se-thoughtspot` (a 143-Model census; `lesson_id` is 0-based) (e.g. `{lesson_id: 0, lesson_plan_string: "What were [Sales] by [Store Region] in [Date].'last year' ?"}`). Pass through on round-trips; do not emit when generating a model. |

### `model_tables[]` fields

| Field | Required | Notes |
|---|---|---|
| `name` | Yes | Exact ThoughtSpot table object name — case-sensitive, copy verbatim |
| `alias` | No | When the same physical table appears more than once (e.g. self-join or two roles for one dim), assign a unique alias per entry. `column_id` then uses the alias as the table prefix: `LOT_DRUGS_1::MOLECULE`. |
| `fqn` | Yes on first import | GUID of the ThoughtSpot table object. For repoint operations, prefer `obj_id` over `fqn` when supported (avoids VERSION_CONFLICT 14009). Use one or the other on each entry, not both. |
| `obj_id` | No | ThoughtSpot-assigned content ID (format: `{NAME}-{first_8_chars_of_guid}`, e.g. `DM_ORDER-924f10e2`). Only present when exported with `export_options.include_obj_id_ref: true`. Preferred over `fqn` for repoint operations — avoids VERSION_CONFLICT (error 14009) on some builds. When importing with `obj_id`, omit `fqn` on the same entry (and vice versa). |
| `id` | No | When present, must equal `name` exactly (same case). ThoughtSpot uses `name` as the join reference target when `id` is absent. Omitting `id` is simpler. |
| `joins` | No | Joins FROM this table — lives on the source (FK) table entry only. Each entry is usually either a **referencing join** (Scenario A: `with` + `referencing_join`) or an **inline join** (Scenario B: `with` + `on` + `type` + `cardinality`) — but the two are **not strictly exclusive**: real joins carry `referencing_join` *plus* an inline attribute. See Join Scenarios below, and *Hybrid joins* under `joins[]` fields. |

### `joins[]` fields (on `model_tables` FK entry)

Each `joins[]` entry has `with` (always required) plus **one of two forms**:

**Scenario A — referencing a pre-defined Table TML join:**

| Field | Required | Notes |
|---|---|---|
| `with` | Yes | Must equal the `name:` of the target `model_tables[]` entry exactly (case-sensitive) |
| `referencing_join` | Yes | Name of a `joins_with[]` entry in the source Table TML. System-inferred joins have auto-generated names like `SYS_CONSTRAINT_<uuid>`. |

**Scenario B — inline join (no pre-defined Table TML join):**

| Field | Required | Notes |
|---|---|---|
| `with` | Yes | Must equal the `name:` of the target `model_tables[]` entry exactly (case-sensitive) |
| `on` | Yes | Quote with `'on':` — `on` is a YAML reserved word. Format: `[FROM::fk] = [TO::pk]`. Supports range/inequality operators — see Range Joins below. |
| `type` | Yes | `INNER`, `LEFT_OUTER`, `RIGHT_OUTER`, or `OUTER`. **`OUTER` *is* the full outer join** — it is ThoughtSpot's name for it, not a narrower join type (per ThoughtSpot domain review, 2026-07-30). `FULL_OUTER` is **not** a ThoughtSpot value and is rejected: "Invalid value FULL_OUTER … Allowed values are INNER, LEFT_OUTER, OUTER, RIGHT_OUTER". So mapping a source `FULL OUTER` to `OUTER` is a **rename, not a downgrade** — no semantics are lost. Table `joins_with[].type` accepts exactly the same four and rejects `FULL_OUTER` identically (both live-probed — see the note below); SQL View `joins[].type` is documented with the same four but was **not** probed, so treat it as strongly inferred rather than verified. |
| `cardinality` | Yes | `MANY_TO_ONE` for most fact-to-dimension joins. Census-observed vocabulary across 233 real inline joins: `MANY_TO_ONE` ×223, `ONE_TO_MANY` ×11, `ONE_TO_ONE` ×3 — **`MANY_TO_MANY` never**, and now known to be **rejected** rather than merely unused: live-verified 2026-11-17 (`--policy VALIDATE_ONLY`), `Invalid value MANY_TO_MANY of field worksheet->model_tables(1st)->joins(1st)->cardinality. Allowed values are MANY_TO_ONE, ONE_TO_MANY, ONE_TO_ONE`. A many-to-many is modelled with a bridge table joined many-to-one on each side. See [I20](ts-model-conversion-invariants.md), which recorded this (import error 14528) while this file said the value was valid. "Required" is **live-verified, not inferred** — see the note below. |

**`type` and `cardinality` are required *together* on an inline join — live-verified
2026-07-31 on `se-thoughtspot`.** Dropping `cardinality` from four inline joins of a real
Model and re-submitting with `import_policy: VALIDATE_ONLY` fails, one finding per join:

```
model->model_tables(3rd)->joins(2nd) both  type and cardinality should be defined.
```

(`status_code: ERROR`; the same document validates `OK` with the field present, and `OK`
again with every `type` flipped from `INNER` to `LEFT_OUTER`.) So a generator can never
"omit `cardinality` and let the platform default" — there is no default to fall back to,
and a converter whose source format has no cardinality concept must still choose one
(BL-174 defect 3, where the redundancy had to be resolved on the *emitting* side instead).

**Hybrid joins — the two scenarios are not strictly exclusive (2026-07-30 census).** Across 493
real `joins[]` entries in 143 Models:

| Key set | Count | |
|---|--:|---|
| `with` + `referencing_join` | 248 | pure Scenario A |
| `with` + `on` + `type` + `cardinality` | 233 | pure Scenario B |
| `with` + `referencing_join` + `type` | **8** | **hybrid** |
| `with` + `referencing_join` + `cardinality` | **4** | **hybrid** |

So 12 of 493 joins carry a `referencing_join` **and** an inline attribute — e.g.
`{with: Dim_Promotion, referencing_join: "Promotion_Key - Promotion_Key", type: LEFT_OUTER}`
(`Retail Sales` and two copies of it) and
`{with: CUST_PROFILING_ALL, referencing_join: "…", cardinality: MANY_TO_ONE}`
(`Demo Bank Deposits`, ×4).

**Consequence for a parser:** branching strictly on "has `referencing_join` ⇒ ignore
`type`/`cardinality`" silently drops a join attribute on those 12. Read the inline attributes
whenever they are present, regardless of `referencing_join`. When **generating**, still pick one
form — emitting both is not necessary and the precedence between them is unverified.

**Non-equality joins: zero observed.** No inline join in the 143-Model census contains `>=`, `<=`,
`>` or `<` in its `on` expression. The range support documented below is **live-verified**
(2026-11-22, see below). As-of is **not expressible at all** and the claim that it was has been
removed; a bare `>=` is still a sound condition where the data guarantees one qualifying row.

**Join-type vocabulary — re-verified 2026-07-30 on `se-thoughtspot`.** The `FULL_OUTER`
rejection recorded here from an earlier real import failure is **still current** on this
build, and the probe extended it in two ways:

| Context probed | `FULL_OUTER` | `OUTER` / `INNER` / `LEFT_OUTER` / `RIGHT_OUTER` |
|---|---|---|
| Model inline `model_tables[].joins[].type` | rejected — error 14528 | all accepted |
| Table `joins_with[].type` | **also rejected** — error 14528, identical allowed list | all accepted |

Verbatim response for the Table context (the newly-corrected half) — the whole `status`
object, so the `error_code` is on the record and not just asserted:

```json
{"status": {"error_message": "Invalid value <b> FULL_OUTER </b> of field <b> table->joins_with(1st)->type </b>. Allowed values are <b> INNER, LEFT_OUTER, OUTER, RIGHT_OUTER </b>. <br/><br/>G7PROBE_JOIN: Skipped relationship import as source_table is not populated, possible because import of source table failed. <br/>", "status_code": "ERROR", "error_code": 14528}}
```

(The trailing "Skipped relationship import" sentence is a cascade of the `type` failure — it
is absent from all five passing probes on the same document.)

So `OUTER` is the full outer join and `FULL_OUTER` is valid in **neither** probed context.
ThoughtSpot's own TML documentation extends this to Views, giving
`type: [RIGHT_OUTER | LEFT_OUTER | INNER | OUTER]` for Models, Views and Worksheets alike —
note that the **SQL View context was not probed**, so its vocabulary is documented and
inferred from these two siblings rather than directly verified.
`FULL_OUTER` was previously documented as valid for Table `joins_with[]` in
[thoughtspot-table-tml.md](thoughtspot-table-tml.md) and
[thoughtspot-sql-view-tml.md](thoughtspot-sql-view-tml.md); that was wrong and is corrected.

#### Range / Inequality Joins

The `on` expression supports `>=`, `>`, `<`, `<=` operators and `and` to combine
multiple conditions. This enables range joins (half-open interval) and other
inequality-based relationships. It does **not** enable as-of joins — see the
warning below.

**Range join** — half-open interval (`>=` start, `<` end):

```yaml
joins:
- with: DATE_TZ_BRIDGE
  'on': '[EVENTS::EVENT_TS] >= [DATE_TZ_BRIDGE::UTC_START_TS] and [EVENTS::EVENT_TS] < [DATE_TZ_BRIDGE::UTC_END_TS]'
  type: LEFT_OUTER
  cardinality: MANY_TO_ONE
```

Common use case: timezone bridge tables, SCD Type 2 effective-date ranges, rate
tables with valid-from/valid-to windows.

> **As-of joins are NOT expressible in a ThoughtSpot join.** This file previously carried a
> second example labelled "ASOF join", using `=` on a key plus a bare `>=` on a temporal
> column. That is not an as-of join. **As-of *selects* the latest qualifying row; `>=` only
> *filters*,** and matches every row at or before the probe value. Selecting one of several
> needs a top-1-per-group (`QUALIFY ROW_NUMBER() = 1`, or a native `ASOF JOIN`), which the
> `on` expression cannot express.
>
> **A bare `>=` is a sound join condition where the data guarantees one qualifying row** — a
> single effective-from row per key, say. Nothing here says otherwise. The defect is using it
> to stand in for as-of, whose whole purpose is to pick the latest when *several* qualify.
> That substitution moves the correctness burden from the query to the data: right for data
> with one match, silently wrong for data with many, with no error and a clean lint either
> way. Nothing in the join or the document declares which kind of data it is.
>
> Where several rows can qualify, model it as a **range** join by giving the dimension an end
> column, or decline the construct.
>
> Measured twice, independently:
>
> - the 2026-09-08 Snowflake SV round-trip fidelity study — 3,800 against a true 2,100,
>   silent and clean-linting (`ts-convert-from-snowflake-sv/references/coverage-matrix.md`
>   row 9; **BL-240**);
> - a direct probe on `se-thoughtspot`, 2026-11-22. One fact table of 4 rows against a
>   6-row period dimension holding **three qualifying rows per key**, with the warehouse as
>   oracle. The half-open range returned **32**, the correct figure; the same model with the
>   end condition dropped returned **88**. ThoughtSpot passes both conditions through
>   verbatim to the warehouse, so the fan-out happens in the generated SQL, not in a
>   ThoughtSpot layer that might guard it. (With one qualifying row per key both forms would
>   have returned 32 — which is the point: the operator alone does not tell you which case
>   you are in.)

**Notes:**
- Use `LEFT_OUTER` — if the range has no match, the fact row is preserved with
  NULLs for the target columns (same semantics as SQL `LEFT JOIN`)
- ThoughtSpot normalises the `on` expression on export (wraps sub-expressions in
  parentheses and uppercases `AND`)
- The same operators work in Table TML `joins_with[].on` expressions
- The range example above is live-verified (2026-11-22, `se-thoughtspot`). The generated SQL
  carries the conditions unchanged:
  `ON ("ta_2"."ENTRY_DATE" >= "ta_1"."PERIOD_START" AND "ta_2"."ENTRY_DATE" < "ta_1"."PERIOD_END")`

#### Literals and functions in `on`

An `on` expression can compare a column with a **literal**. It cannot apply a **function** to
either side. Confirmed by the repo owner on 2026-12-21; not yet probed live in this repo (BL-740).

```yaml
# Allowed: a constant narrows the join
'on': '[FACT::PARTY_ID] = [PARTY::PARTY_ID] and [PARTY::SRC_SYS_ID] = 3'

# Not allowed: a function on a join column
'on': '[CTRL::FREQ_ID] = [FREQ::FREQ_ID] and lower([CTRL::GRP_NM]) = ''monthly'''
```

- A literal keeps a left join's meaning: rows that fail the constant keep NULLs. Moving the
  constant into a Model filter instead turns the left join into an inner join.
- For a function, add a computed column in the warehouse or a SQL View, and join on that.
- Not yet verified: `!=` or `<>` against a literal, string versus numeric literals, `in`, and a
  parameter in place of a literal (BL-740).

### `columns[]` fields

| Field | One of | Notes |
|---|---|---|
| `column_id` | Physical column | Format: `TABLE_NAME::col_name` — TABLE_NAME is the `name:` (or `alias:`) from model_tables |
| `formula_id` | Formula reference | Must match a `formulas[].id` exactly (case-sensitive, spaces included) |
| `name` | Yes (always) | Display name shown in ThoughtSpot search bar |
| `description` | No | Free-text column description, a **sibling of `name`** (not under `properties:`). Valid on **both** `column_id` and `formula_id` entries — a formula-backed column's description lives here, because the `formulas[]` entry has no `description` field of its own. Live-verified 2026-07-30 on `se-thoughtspot`, and corroborated the same day at 7× the sample by a 143-Model property census: **63 of 549** formula-backed columns carry one, and **1,960 of 4,436** physical columns do (72 of 143 Models have at least one) — it is the second-most-common optional `columns[]` key on the cluster. ThoughtSpot's own Model TML syntax lists `description: <optional_column_description>` as a `columns[]` key. Pass through on round-trips. |
| `properties.column_type` | Yes | `ATTRIBUTE` or `MEASURE` |
| `properties.aggregation` | No | For MEASURE: `SUM`, `COUNT`, `AVERAGE`, `MIN`, `MAX`, `COUNT_DISTINCT`. The full documented set also includes `NONE`, `STD_DEVIATION` and `VARIANCE` — accept all nine when round-tripping an exported model, and prefer the six above when generating one. `AGGREGATE` is a tenth, for a Semantic View / Metric View measure passed to the platform's own measure function (`ts link build`'s `aggregate` mode); see I16 and I23. Valid on both `column_id` and `formula_id` entries. **Warning:** `COUNT_DISTINCT` on a non-numeric `column_id` (VARCHAR, DATE), or on a formula column whose `expr` is just such a column, causes ThoughtSpot to silently override `column_type` to `ATTRIBUTE`; on a numeric column (INT64 and DOUBLE probed) it is kept as a `MEASURE` (INT64 also searched and counted correctly) (live-probed 2026-10-29; the same type rule demotes `COUNT`/`MIN`/`MAX` on a non-numeric column — see I5). When generating, always use a `formulas[]` entry with `unique count ( [TABLE::col] )` instead (invariant I5); when round-tripping a Model you did not generate, a numeric `COUNT_DISTINCT` column works and can be passed through — `ts tml lint` still reports it under I5, because a Model file linted alone does not show the column's type, so treat that finding as advisory there. A declared `ATTRIBUTE` with `COUNT_DISTINCT` is not flagged (nothing to demote). |
| `properties.index_type` | No | `DONT_INDEX` suppresses text-search indexing. `PREFIX_ONLY` indexes only the string prefix (faster prefix search on long strings). The full documented set also includes `DEFAULT`, `PREFIX_AND_SUBSTRING` and `PREFIX_AND_WORD_SUBSTRING` — accept all five when round-tripping an exported model. Omit for full indexing (default). |
| `properties.index_priority` | No | A **number** — raises or lowers this column's priority in search indexing relative to others. **Emitted non-integrally (2026-07-30 census):** every one of the 20 observed sightings is `10.0`, `9.0`, `8.0`, `7.0` or `2.0`, confirmed verbatim in the raw `edoc` string (`"index_priority":10.0`) and not an artefact of JSON parsing. A strict *integer* validator therefore rejects real ThoughtSpot output — parse it as a number and accept a `.0` fraction. Pass through on round-trips. |
| `properties.is_attribution_dimension` | No | Boolean — marks the column as an attribution dimension. Pass through on round-trips. |
| `properties.is_hidden` | No | `true` hides the column from the search bar. **Do not set during conversion or model creation** — hidden columns cause locked visualizations and unexpected query behaviour. Leave visibility decisions to the model owner after import. |
| `properties.is_additive` | No | `true` marks a column as additive — used on semi-additive models to explicitly allow summation across time. |
| `properties.format_pattern` | No | Number display format string. Common values: `"#,##0"` (integer), `"#,##0.0%"` (percentage), `"###0"` (plain). |
| `properties.currency_type` | No | Adds currency symbol and formatting to a measure. Exactly **one** of three mutually-exclusive forms: `iso_code: USD` (a fixed ISO code — the common case), `column: <column_name>` (the code is read per row from another column), or `is_browser: true` (format in the viewer's browser locale). Only `iso_code` is used when generating new models; accept all three when round-tripping. |
| `properties.geo_config` | No | Geographic role for the column. See Geo Config below. |
| `properties.spotiq_preference` | No | `"EXCLUDE"` removes the column from SpotIQ auto-analysis (use on lat/long, internal IDs). |
| `properties.search_iq_preferred` | No | `true` flags this column as preferred in Search IQ / natural language queries. |
| `properties.ai_context` | No | Free-text description used by Spotter (AI search) to understand the column's business meaning. Appears on most columns in AI-enriched models. Pass through on round-trips; safe to omit when constructing new models. |
| `properties.custom_order` | No | Array of attribute values in custom display order. Used to control sort order in visualizations (e.g. `[USA, UK, France]`). ATTRIBUTE columns only. |
| `properties.default_date_bucket` | No | Default time granularity for date columns. Values: `DAILY`, `WEEKLY`, `MONTHLY`, `QUARTERLY`, `YEARLY`, `AUTO`. Omit for ThoughtSpot default. |
| `properties.calendar` | No | **Date columns only** — the calendar the column is bucketed by. `calendar`, `fiscal` and `default` name code-based calendars: the Gregorian default and the fiscal calendar. Any other value names a custom calendar, so quarters and years follow a fiscal or 4-4-5 retail calendar defined in a warehouse table. **Reference only:** a custom calendar is a *Connection-scoped* object created outside TML (`POST /api/rest/2.0/calendars/create`, 10.12.0.cl or later, backed by a warehouse calendar table). Its name means nothing on a target instance whose connection has no calendar of that name. **Do not emit when generating a model** — pass through on round-trips only. **Value vocabulary — settled 2026-07-30** by a 500-document census, superseding the "not settled" note this row previously carried: the value is a **calendar name**, and the literal `calendar` is the default spelling. See the sub-table below. |
| `properties.value_casing` | No | Documented as a Table-column refinement, but **present on Model columns too — 545 sightings across 18 of 143 Models** (2026-07-30 census), including 156 on *formula-backed* columns. Same vocabulary as the Table reference (`UPPER` / `LOWER` / `MIXED` / `UNKNOWN`); every observed Model value is `UNKNOWN`. Pass through on round-trips; do not emit when generating a model. |
| `properties.synonyms` | No | Array of alternative names for search. **Must live under `properties:`** — top-level `synonyms:` at the column root is silently dropped on import. |
| `properties.synonym_type` | No | `USER_DEFINED` for user-supplied synonyms; `AUTO_GENERATED` for ThoughtSpot-inferred. Set to `USER_DEFINED` whenever you populate `properties.synonyms`. |
| `data_panel_column_groups` | No | Assigns the column to one or more data panel folders. Map of `{folder_name: ''}` — values are always empty string. A column can appear in multiple folders. Folder names must match entries in `column_groups[].column_group_info[].name`. Pass through on round-trips. |

#### `properties.calendar` — observed values (census, 2026-07-30)

500 documents across all four TML types, 143 of them Models:

| Value | Occurrences | Where | Reading |
|---|--:|---|---|
| `calendar` (the literal string) | 70 | 34 unrelated Models — `TST_*`, `PUB_*`, `VER_*`, `Retail Sales - RLS`, `Transaction History`, `Inventory Planning`, `Care Provider`, `Mobile Network Analysis`, … — almost always on a column named `Full Date` or `Month Start Date` | **The default spelling.** Neither our references nor ThoughtSpot's docs previously recorded it |
| `Retail454Cal` | 1 Model + 1 **Table** | `454 Calendar Test` col `Transaction Date`; `FACT_RETAPP_SALES` col `RECORDDATE` | Stands for a real custom-calendar **object name** |
| `AcmeFiscalCal` | 1 | `Test Custom Calendars` col `Eff Start Date` | Stands for a real custom-calendar object name |
| `CALENDAR_TYPE_GREGORIAN` | **0** | — | **Not emitted by this build, on any document type.** [thoughtspot-sql-view-tml.md](thoughtspot-sql-view-tml.md) records this literal; it is now marked unverified there — including on the SQL Views where that file claims it (0 of 40) |
| `default` | **0** | — | Not emitted either, despite appearing in ThoughtSpot's published `[ default \| calendar_name ]` |

Object, calendar and user names in this table and the census that carried a person's or a
company's name were replaced with synthetic ones on 2026-11-18; counts and findings are
unchanged.

Three consequences:

1. **Emit and read a calendar *name*.** ThoughtSpot's published `calendar_name` form is right; the
   `CALENDAR_TYPE_GREGORIAN` enum spelling is wrong or at least not current.
2. **`calendar:` is honoured on a Table column**, not only a Model column — see
   [thoughtspot-table-tml.md](thoughtspot-table-tml.md). It also appears on **formula-backed**
   Model columns (5 sightings), which neither reference previously contemplated.
3. **`calendar`, `fiscal` and `default` are code-based calendars, not custom ones** (product
   owner, 2026-11-18). So is a column with no `calendar:`. Any other value names a custom
   calendar: a warehouse table registered on the connection (`calendars/search`). The audit's
   Data Cache rule P19 reads it this way, since a custom calendar stops Data Cache.
   The spelling `CALENDAR_TYPE_GREGORIAN` is not on the list: no document carries it.

### `formulas[]` fields

| Field | Required | Notes |
|---|---|---|
| `id` | Recommended | Referenced by `columns[].formula_id`. Format: `formula_` + name (spaces preserved). |
| `name` | Yes | Display name |
| `expr` | Yes | ThoughtSpot formula expression. Use `>-` block scalar if expression contains `{ }` curly braces. |
| `properties.column_type` | No | `ATTRIBUTE` or `MEASURE`. Optional in the `formulas[]` entry itself. |
| `was_auto_generated` | No | `true` when ThoughtSpot auto-generated this formula (e.g. AI-derived). `false` or absent = user-created. Pass through on round-trips; never set to `true` when constructing new formulas. |

**A `formulas[]` entry has no `description` and no declared data type** (verified 2026-07-30 on
`se-thoughtspot` against a 40-model sample and ThoughtSpot's published Model TML syntax). Put a
formula's description on the surfacing `columns[]` entry instead — that is its home. There is no
`data_type` key on either the `formulas[]` or the `columns[]` entry: ThoughtSpot derives a
formula's type from its expression, and it cannot be declared. Note that acceptance is not
evidence here — a Model import silently ignores unknown keys on a `columns[]` entry, so an
invented `data_type:` validates clean and does nothing.

**Never add `aggregation:` to a `formulas[]` entry** — formulas are self-contained through
their `expr`. Adding `aggregation:` causes `FORMULA is not a valid aggregation type`.
Add `aggregation:` to the corresponding `columns[]` entry instead.

**`aggregation:` on a formula `columns[]` entry — whether it applies depends on whether the
`expr` is scalar or already aggregated.** *Per ThoughtSpot domain review, 2026-07-30* — the
earlier blanket claim ("ignored at query time", stated universally) was wrong:

| `expr` shape | Example | Does `columns[].properties.aggregation` apply? |
|---|---|---|
| **Scalar** (row-level, no aggregate function) | `[FACT::AMOUNT] - [FACT::COST]` | **Yes.** The formula behaves like a fact column: it is evaluated per row and then rolled up by the column's declared `aggregation`. This is the same model as a physical fact column with a default aggregation (Snowflake's FACT + default aggregation is the direct analogy). |
| **Aggregate** (the `expr` already contains an aggregate) | `sum ( [FACT::AMOUNT] - [FACT::COST] )`, `sum ( group_aggregate ( ... ) )` | **No — it is a no-op**, but declare one: the product owner rules it required (2026-11-02). The importer does not enforce that: `VALIDATE_ONLY` on the SE demo cluster (2026-11-04) accepts an aggregate formula column with no `aggregation:` (it rejects an invalid value, error 14528), as a live Power BI import did on 2026-07-16 — BL-509. ThoughtSpot evaluates the aggregate in the `expr`; the column-level `aggregation` does not re-aggregate the result. |
| **Bare `group_aggregate` / `last_value` / `first_value`** (no aggregate wrapped around it; the `group_*` shorthands and the `*_in_period` spellings are the same functions) | `last_value ( sum ( [FACT::BALANCE] ) , query_groups ( ) , { [DATE::DATE] } )` | **Yes.** These are the exception among aggregate formulas: the column's `aggregation` is applied to their result. SUM is usually right for a balance (summed across accounts, last over time) and wrong for a rate. |

*Product owner, 2026-11-02:* the rows above, with the required-but-ignored declaration on
aggregate formulas and the bare `group_aggregate` / `last_value` / `first_value` exception.

Three consequences for generators:

- A **scalar** MEASURE formula needs its `aggregation:` chosen deliberately — it is load-bearing.
  `SUM` is the right default for an additive quantity, but a scalar ratio or rate must not carry
  `SUM`, because the sum of per-row ratios is not the ratio of the sums.
- An **aggregate** MEASURE formula should carry an `aggregation:` (SUM by convention) — ruled
  required, though the importer accepts it absent (`VALIDATE_ONLY`, 2026-11-04; BL-509) — but it has no query-time effect. Do not attempt to infer a "correct"
  aggregation from the expression shape in this case — there is nothing to get right.
- A **bare `group_aggregate` / `last_value` / `first_value`** formula is the exception: its
  `aggregation:` is load-bearing, chosen exactly as for a scalar formula. When the source
  names none, `spotql_ops.formula_aggregation` declares the re-aggregation the inner
  aggregate implies (`group_aggregate ( average ( … ) , … )` or `group_average` →
  `AVERAGE`; MIN, MAX; sum or count → `SUM`; a ratio, unique count or other non-additive
  aggregate → `AVERAGE`; an inner `[formula_X]` resolved first). The Power BI, Sisense and
  dbt converters use it; four others still declare their own value (BL-509, BL-519).

The scalar and aggregate patterns are both legitimate and idiomatic. The scalar form is the more reusable of the two: the
formula stays at row grain, so it can be re-aggregated differently in different searches, and it
composes into other formulas.

> **Evidence class.** Whether the aggregation is *applied* is a **query-time semantic**, so
> `VALIDATE_ONLY` import probing cannot test it — both shapes import clean with any `aggregation:` value (the aggregate form was
> confirmed to validate on `se-thoughtspot`, 2026-07-30). The scalar-versus-aggregate distinction
> above rests on ThoughtSpot domain review, not on an import probe, and closing it empirically
> would need a query-result comparison against live data.

**Formula cross-references: reference by id, not display name.** The two reference styles
behave differently on import, and only one fails:

- **Display-name ref** (`[Other Formula Name]`) **fails on first import** with "Search did not
  find 'other formula name'" — ThoughtSpot parses the bare name as search tokens, and the
  referenced formula is not resolvable as a reference during import validation.
- **Id-ref** (`[formula_<Name>]`) **resolves on first import and is order-independent** — a
  formula may be declared before the one it references. So all formulas can go in a **single
  import pass** (one model TML, formulas emitted with `formula_`-prefixed refs); no two-pass or
  phasing is required for cross-reference resolution. Verified on ps-internal 2026-07-09
  (id-refs resolved both ordered and forward; display-name refs failed identically either way).

**Workaround (only if you must keep a display-name ref, e.g. legacy):** inline the referenced
formula's full expression, or use a two-pass import (import base formulas first, export to get
GUIDs, then add dependent formulas via update).

### Geo Config

Assign a geographic role so ThoughtSpot can render map charts:

```yaml
# Latitude
properties:
  geo_config:
    latitude: true
  spotiq_preference: "EXCLUDE"   # exclude raw lat/long from auto-analysis

# Longitude
properties:
  geo_config:
    longitude: true
  spotiq_preference: "EXCLUDE"

# Named region (state, zip, county, city, country)
properties:
  geo_config:
    region_name:             # a DICT, not a list — census-confirmed on Models AND Views
      country: "UNITED STATES"
      region_name: "state"   # state | zip code | county | city | country

# Country role — a BARE BOOLEAN, and distinct from region_name.country (a string)
properties:
  geo_config:
    country: true

# Custom-map role — points at an uploaded custom map file
properties:
  geo_config:
    custom_file_guid: "f3faaa74-147f-4376-ac42-eff0c3779f6f"
    geometryType: POLYGON    # POLYGON | MULTI_POLYGON
```

**Five geo roles exist, not three (2026-07-30 census).** Observed distribution across 143 Models:

| Role shape | Occ | Docs | Note |
|---|--:|--:|---|
| `region_name: {country, region_name}` | 88 | 39 | The common case. A **dict** — [thoughtspot-view-tml.md](thoughtspot-view-tml.md) and [thoughtspot-sql-view-tml.md](thoughtspot-sql-view-tml.md) previously documented a list; both corrected the same day |
| `latitude: true` | 17 | 17 | |
| `longitude: true` | 17 | 17 | |
| `custom_file_guid` + `geometryType` | 7 | 3 | **Custom maps exist in production.** `geometryType` ∈ {`POLYGON`, `MULTI_POLYGON`} |
| `country: true` | 5 | 5 | **A fifth role this reference did not document.** A bare boolean — do not confuse it with `region_name.country`, which is a *string* naming the country a region belongs to |

**`custom_file_guid` is instance-local.** It names an uploaded custom-map file by GUID, so a
portable document must not carry it — the geo role has to be dropped rather than translated. Pass
through only on a same-instance round trip. `geo_config` also appears on **formula-backed** columns
(2 sightings), which this reference did not previously contemplate.

### `properties` fields

| Field | Default | Notes |
|---|---|---|
| `is_bypass_rls` | false | Set true to bypass row-level security. **Always emitted on export** — 143 of 143 census Models carry it, every one `false` |
| `join_progressive` | — | ThoughtSpot execution hint — **always set it true.** Absent behaves as off: every table is joined into every query (live-verified 2026-08-10; see `ts-object-model-agentql-query` patterns.md, "Dimension-anchored anti-join"), so hand-authored TML must set it. Always emitted on export (143/143; `true` ×142, `false` ×1) |
| `spotter_config.is_spotter_enabled` | true | Enables Spotter (AI search) for this model. Always emitted (143/143; `true` ×128, `false` ×15) |

### `model_instructions`

Model-level natural-language coaching for Spotter — what the UI calls **Data Model
Instructions** (Settings → Coach Spotter → Instructions). It is the Model-scoped parallel to
per-column `properties.ai_context`, and a **sibling of `properties:`**, not a key inside it.

```yaml
model:
  name: MODEL_NAME
  model_instructions:
    data_model_instructions: |
      "ACV" means Opportunity ACV, not Opportunity Software ACV.
      Always filter using [Customer Zipcode] before aggregating regional totals.
      Sort by the measure column descending unless the user says otherwise.
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `model_instructions` | map | No | Container only. Omit the whole key when the model has no instructions. **Absent is overwhelmingly the normal state** — the 2026-07-30 property census saw it on **0 of 143** Models on `se-thoughtspot` (it is set per-Model by a human coaching Spotter, so most Models never acquire one), and no consumer distinguishes an absent key from an empty map. |
| `model_instructions.data_model_instructions` | string | No | **Free text, one string** — the whole instruction set, newline-separated. Not a list, and not a map of rule categories. |

**It is prose, not structure.** Every reader in this repo treats the value as an opaque
string: `.strip()`-and-test for presence, or substring search. Do **not** nest typed rule
categories under `model_instructions:` — no such shape has been observed in exported TML.

**Column references are bare display names in brackets** — `[Customer Zipcode]`, **not**
`[TABLE::col]` and not a `column_id`. Because the text is free-form, nothing resolves those
references: renaming or deleting a column leaves the instruction pointing at a name that no
longer exists, silently and with no import error. This is why the dependency impact report
scans the field as an "AI surface" alongside `properties.synonyms` before a column is removed
or repointed.

**Prose about the business goes in `model.description`; rules for Spotter go here.** The two
are read together, and both are free text — the split is by audience, not by format.

**Neither path works through TML — use the API (live-verified 2026-09-28).** On
`nebula-ts-semview` a Model imported with `model_instructions.data_model_instructions` reported
`OK`, yet `POST /api/rest/2.0/ai/instructions/get` returned `{"nl_instructions_info":[]}`: the
import **persists nothing**. After `POST /api/rest/2.0/ai/instructions/set` (Beta 10.15.0.cl,
needs `CAN_USE_SPOTTER` + edit access or `SPOTTER_COACHING_PRIVILEGE`) succeeded, a TML export of
the same Model still had **no** `model_instructions` key. So TML is neither a write path nor a
read path on that build: **write with `ai/instructions/set`, read with `ai/instructions/get`**,
and treat an absent TML key as "unknown", not "none". (`ts-audit`'s open-item #5 reports the
field present in exported TML on another build — undated and un-instanced; the 2026-07-30 census
found it in 0 of 143 Models.) Readers that use only the TML field (`tml_probes.py`) under-report; the audit's A3 and
Spotter readiness coaching read (`@is_coached`, `audit/engine/fields.py`) also takes the API `get`. `ts link build` writes instructions via the API for this
reason. Whether `set` replaces or appends is not yet known. (BL-030.)

**The API twin returns a different shape.** `POST /api/rest/2.0/ai/instructions/get` (parameter
`data_source_identifier`, *not* `metadata_identifier`) returns
`nl_instructions_info[].instructions` as an **array of strings** with a `scope` (`GLOBAL`
observed). The TML surface flattens that to a single string, so a consumer that checks only one
of the two surfaces will under-report coverage — check both.

### `action_object_associations[]`

A model-level construct, **undocumented until 2026-07-30** and found by the census (1 of 143
Models — `MT Retail Sales`). It binds a **custom action** to the Model, so the action appears in
the relevant menu when a user is working with data from it.

```yaml
model:
  name: MODEL_NAME
  action_object_associations:
  - action_name: "Generate Forecast"   # display name of an existing custom action
    context: CONTEXT_MENU              # only value observed
    enabled: true
```

| Field | Type | Observed values |
|---|---|---|
| `action_name` | string | `Generate Forecast` — names a custom action object that exists outside TML |
| `context` | string | `CONTEXT_MENU` (the only value seen; the product also exposes primary/menu placements, so treat the vocabulary as open) |
| `enabled` | bool | `true` |

**Treat it as a presentation binding, not semantics.** The action itself is a separate object that
this document only references by display name, so the association is meaningless on an instance
without an action of that name — the same reasoning as `properties.calendar`. **Do not emit when
generating a model**; pass through on round-trips only, and note that a round trip to an instance
lacking the action is a silent no-op rather than an error. It is a sibling of `properties:`, not a
key inside it.

### `parameters[]` fields

Runtime input parameters that users can set at query time. Referenced in `formulas[].expr` using bracket notation: `[Parameter Name]` (same syntax as a column reference but with no `TABLE::` prefix).

| Field | Notes |
|---|---|
| `id` | UUID assigned by ThoughtSpot. Omit on first import; ThoughtSpot assigns it. |
| `name` | Display name — referenced in formulas as `[Parameter Name]` |
| `data_type` | `INT64`, `DOUBLE`, `CHAR`, `DATE`, `BOOL`. **Use `CHAR` for string-typed list parameters** — `VARCHAR` is accepted by the schema but fails on import for list parameters. |
| `default_value` | Always a string in TML regardless of `data_type` |
| `description` | Optional description |
| `list_config` | Restricts values to a fixed list. Contains `list_choice[]` — **each entry must be an object** with `value` (required) and `display_name` (recommended). Bare string values are rejected. |
| `range_config` | Restricts values to a numeric range. Contains `range_min`, `range_max`, `include_min`, `include_max`. |

Only one of `list_config` or `range_config` may be present. Omit both for a free-form parameter.

```yaml
parameters:
# Free-form numeric parameter
- id: "4aa0677f-b1e6-40c2-a33e-7da656820710"
  name: FTE Hourly Rate
  data_type: INT64
  default_value: "40"
  description: ""

# List parameter (user picks from fixed choices)
- id: "7fec5e34-7d01-4ba7-ac1a-6803b57bd6dd"
  name: Date
  data_type: CHAR
  default_value: ship date
  list_config:
    list_choice:
    - value: order date
      display_name: order date
    - value: ship date
      display_name: ship date
  description: ""

# Date parameter (free-form date input)
- id: "a3a83826-7fc5-46bd-b1b6-fc2d71c26dfc"
  name: End Date
  data_type: DATE
  default_value: 12/31/2024
  description: ""

# Boolean list parameter
- id: "65ed55ca-d66f-4205-b547-bc495bb6fb9f"
  name: Master Date Filter
  data_type: BOOL
  default_value: 'false'
  list_config:
    list_choice:
    - value: 'true'
    - value: 'false'
  description: ""
```

Parameter references in formula expressions: `[FTE Hourly Rate]` — no `TABLE::` separator. ThoughtSpot resolves these at query time. Parameters with no `TABLE::` prefix are untranslatable to Snowflake Semantic View SQL (no runtime parameter equivalent).

### `filters[]` fields

Model-level pre-filters applied before any query. Column references use display name (not `column_id`).

| Field | Required | Notes |
|---|---|---|
| `column` | Yes | List of column display names the filter applies to |
| `oper` | No | Comparison operator — see values below |
| `values` | No | Filter values as strings. Date values use `MM/DD/YYYY` format. |
| `display_name` | No | Human-readable label for the filter. Pass through on round-trips. |
| `is_single_value` | No | `true` restricts the filter to a single value. Default false. |
| `apply_on_tables` | No | List of table aliases (from `model_tables[]`) this filter applies to. **Absent → filter is always applied (mandatory).** Present → filter only applies when one of the listed tables is included in the search. |

Valid `oper` values: `=`, `!=`, `>`, `>=`, `<`, `<=`, `between`, `in`, `not_in`

```yaml
filters:
# Value filter
- column:
  - "Query Stats Is System"   # display name of the column to filter on
  oper: in
  values:
  - "false"

# Numeric comparison
- column:
  - Quantity
  oper: '>'
  values:
  - '100'

# Date comparison — date values as MM/DD/YYYY strings
- column:
  - ship date
  oper: '>='
  values:
  - 04/08/2026

# Range filter
- column:
  - "Order Date"
  oper: between
  values:
  - "01/06/2000"
  - "03/01/2025"

# Formula-backed boolean filter
- column:
  - "wsFilter"               # formula column name (boolean expression)
  oper: in
  values:
  - "true"

# Table-scoped filter — only applies when Lineorder or Supplier is in the search
- column:
  - Region
  oper: in
  values:
  - APAC
  apply_on_tables:
  - Lineorder
  - Supplier
```

### `column_groups[]`

Defines the data panel folder structure shown in the ThoughtSpot search bar. Each column is assigned to one or more folders via `data_panel_column_groups` on the column entry.

| Field | Notes |
|---|---|
| `type` | `DATA_PANEL` — the only observed value. Controls the search bar data panel grouping. |
| `properties.status` | `ENABLE` to show the grouped panel; `DISABLE` to hide it. |
| `properties.default_sort` | `ENABLE` sorts columns within each folder alphabetically by default. |
| `column_group_info[].name` | Folder display name. Must match keys used in `data_panel_column_groups` on columns. |
| `column_group_info[].include_ungrouped_columns` | `true` on exactly one entry (the catch-all folder) — columns with no `data_panel_column_groups` entry appear there. |

```yaml
column_groups:
- type: DATA_PANEL
  properties:
    status: ENABLE
    default_sort: ENABLE
  column_group_info:
  - name: Dates
    include_ungrouped_columns: false
  - name: Measures
    include_ungrouped_columns: false
  - name: Products
    include_ungrouped_columns: false
  - name: Customers
    include_ungrouped_columns: false
  - name: Orders
    include_ungrouped_columns: false
  - name: Ungrouped      # catch-all — columns with no data_panel_column_groups appear here
    include_ungrouped_columns: true
```

Assigning columns to folders — on each column entry:
```yaml
- name: Amount
  column_id: DM_ORDER_DETAIL::LINE_TOTAL
  properties:
    column_type: MEASURE
    aggregation: SUM
  data_panel_column_groups: {Measures: ''}   # single folder

- name: State
  column_id: DM_CUSTOMER::STATE
  properties:
    column_type: ATTRIBUTE
  data_panel_column_groups: {Products: '', Customers: ''}  # two folders — map values always ''
```

Pass through `column_groups` and `data_panel_column_groups` on round-trips. Do not construct from scratch unless the user explicitly wants folder organisation.

---

### `joins_with[]` at model level

Data augmentation joins — used to join an uploaded CSV or external dataset directly to the model. Distinct from `model_tables[].joins[]`. Includes an `is_one_to_one` flag.

```yaml
joins_with:
- name: "ModelName_to_UploadedDataset"
  destination:
    name: "Demo set - Department Budgets"
    fqn: "{table_guid}"
  'on': "[ModelName::department] = [Demo set - Department Budgets::Department]"
  type: LEFT_OUTER
  is_one_to_one: true
```

---

## `constraints`

Rolling date window constraints applied at query time. Distinct from `filters[]` — constraints define a dynamic "last N periods" window rather than a static value predicate. Used primarily for performance: they limit how far back ThoughtSpot scans on large fact tables.

The outer key is `constraints:`, which contains a single `constraint:` list (not a list at the top level).

`date_range_condition` fields:

| Field | Notes |
|---|---|
| `column` | Display name of the date column (not `TABLE::col` format) |
| `duration` | Integer number of time periods (e.g. `1` = last 1 year) |
| `bucket` | Time granularity: `DAY`, `WEEK`, `MONTH`, `QUARTER`, `YEAR` |

**Single table — one date column:**
```yaml
constraints:
  constraint:
  - table: DM_ORDER_DETAIL
    condition:
    - date_range_condition:
        column: date
        duration: 1
        bucket: YEAR
```

**Multi-fact — each fact table independently windowed:**
```yaml
constraints:
  constraint:
  - table: sales
    condition:
    - date_range_condition:
        column: date
        duration: 1
        bucket: YEAR
  - table: inventory
    condition:
    - date_range_condition:
        column: date
        duration: 1
        bucket: YEAR
```

**AND — same table, different date columns (both conditions must be met):**
```yaml
# Repeating table entries for the same table = AND logic
constraints:
  constraint:
  - table: sales
    condition:
    - date_range_condition:
        column: ship date
        duration: 1
        bucket: YEAR
  - table: sales
    condition:
    - date_range_condition:
        column: order date
        duration: 1
        bucket: YEAR
```

**OR — multiple conditions within one table entry (either condition met):**
```yaml
# Multiple date_range_condition entries within one condition: list = OR logic
constraints:
  constraint:
  - table: sales
    condition:
    - date_range_condition:
        column: ship date
        duration: 1
        bucket: YEAR
    - date_range_condition:
        column: order date
        duration: 1
        bucket: YEAR
```

Pass through `constraints` on round-trips. Do not add constraints when constructing new models unless the user explicitly requests a rolling date window.

---

## `aggregated_models`

Associates pre-aggregated "aggregate models" with this base model for query switching. ThoughtSpot evaluates these at query time — when a query matches the aggregation level of an aggregate model, it automatically routes to that model instead of the base model (a performance optimization).

```yaml
aggregated_models:
- id: "{aggregate_model_guid}"
  date_aggregation_info:
  - column_id: order date    # display name of the date column
    bucket: MONTHLY          # DAY | WEEK | MONTH | QUARTER | YEAR
```

**Always pass through `aggregated_models` on round-trips.** Stripping this field silently removes the query routing optimisation — ThoughtSpot falls back to the base model for all queries with no error.

Do not construct `aggregated_models` from scratch; aggregate model associations are managed in the ThoughtSpot UI.

---

## GUID and Updates

**`guid` at document root — never inside `model:`:**

```yaml
guid: "{existing_model_guid}"   # MUST be first key in the document
model:
  name: MODEL_NAME
  # ...
```

`guid` nested under `model:` (e.g. `model: { guid: ... }`) is **silently ignored** —
ThoughtSpot creates a new duplicate object with the same name. This is the most common
cause of "update creates a new model" failures.

**First import:** omit `guid`. After import, record the GUID from the response.

**Finding an existing GUID:**
```bash
ts metadata search --subtype WORKSHEET --name '%{model_name}%' --profile {profile}
```

**Deleting a duplicate:**
```bash
ts metadata delete {wrong_guid} --profile {profile}
```

### Import policy: `PARTIAL` for multi-model batches

When importing multiple models in a single call, use `--policy PARTIAL` instead of
`--policy ALL_OR_NONE`. With `ALL_OR_NONE`, if **any** TML in the batch fails, the
entire batch is rolled back — including models that parsed and imported successfully.
The import response still returns `status_code: OK` with GUIDs for those models, but
the objects are not persisted. This is a silent data loss: the caller sees success
GUIDs but the objects don't exist.

`PARTIAL` allows each TML to succeed or fail independently. Failed models are reported
in the response; successful models are persisted.

Use `ALL_OR_NONE` only when the batch is a single atomic unit (e.g., one table + one
model that references it) where partial success would leave broken references.

```bash
# Multi-model batch — use PARTIAL
echo '["{model1_tml}", "{model2_tml}"]' | ts tml import --policy PARTIAL --profile {profile}

# Single model or atomic table+model pair — ALL_OR_NONE is safe
echo '["{table_tml}", "{model_tml}"]' | ts tml import --policy ALL_OR_NONE --profile {profile}
```

Verified 2026-05-28: 12-model batch with 6 failures silently rolled back all 12
despite 6 returning success GUIDs.

---

## Join Scenarios

### Scenario A — Pre-defined joins (Table TML has `joins_with`)

Use when the ThoughtSpot Table objects already have `joins_with` entries defined.
The model references these joins by name via `referencing_join` inside a `joins:`
array on the **FK (FROM) table entry** — not as a standalone field on the dim entry:

```yaml
model_tables:
- name: FACT_TABLE        # FK side — joins array goes here
  fqn: "{fact_guid}"
  joins:
  - with: DIM_TABLE       # target table's name:
    referencing_join: "FACT_TABLE_to_DIM_TABLE"  # name from Table TML's joins_with[]
- name: DIM_TABLE         # PK side — no joins array
  fqn: "{dim_guid}"
```

To find the join name: export the FROM table's TML → find `joins_with[]` → match entry
where `destination.name` equals the TO table name → use that entry's `name` value.

### Scenario B — Inline joins (no pre-defined joins, or new table objects)

Use when Table objects have no `joins_with`, or when tables were just created and
have no pre-defined joins. The `joins:` array lives on the source (FK) table entry:

```yaml
model_tables:
- name: FACT_TABLE        # FK side — joins array goes here
  fqn: "{fact_guid}"
  joins:
  - with: DIM_TABLE       # target table's name:
    'on': '[FACT_TABLE::FK_COL] = [DIM_TABLE::PK_COL]'
    type: INNER
    cardinality: MANY_TO_ONE
- name: DIM_TABLE         # PK side — no joins array
  fqn: "{dim_guid}"
```

**`joins:` at model top level causes "destination is missing" error.** Always nest
inside the source table's `model_tables[]` entry.

---

## Formula Visibility

**Every formula must appear in `columns[]`** via `formula_id:` — formulas defined in
`formulas[]` but not referenced in `columns[]` are not surfaced in the model.

```yaml
formulas:
- id: formula_Revenue            # step 1: define the formula
  name: "Revenue"
  expr: "sum ( [DM_ORDER_DETAIL::LINE_TOTAL] )"

- id: formula_Inventory Balance
  name: "Inventory Balance"
  expr: >-                        # >- required when expr contains { } curly braces
    last_value ( sum ( [DM_INVENTORY::FILLED_INVENTORY] ) , query_groups ( ) , { [DM_DATE_DIM::DATE_VALUE] } )

columns:
- name: "Revenue"                 # step 2: surface it as a column
  formula_id: formula_Revenue
  properties:
    column_type: MEASURE
    aggregation: SUM
    index_type: DONT_INDEX

- name: "Inventory Balance"
  formula_id: formula_Inventory Balance
  properties:
    column_type: MEASURE
    aggregation: SUM
    index_type: DONT_INDEX
```

`formula_id` must match the formula's `id` exactly — case-sensitive, spaces included.

---

## `column_id` Construction

Format: `TABLE_NAME::col_name`

- `TABLE_NAME` is the `name:` value from the corresponding `model_tables[]` entry
- `col_name` is the column's `name` from the **ThoughtSpot Table TML** (which may differ
  from the physical warehouse column name if the table was created with a display name)

Always export and read the Table TML to get authoritative column names — never guess
from the warehouse schema alone.

---

## Self-Validation Checklist

Run before every import. Fix all issues silently before showing the user.

| # | Check | What to verify |
|---|---|---|
| 1 | YAML validity | Parse the TML string; no syntax errors |
| 2 | `model_tables[].name` | Every name is the exact ThoughtSpot table object name (case-sensitive) |
| 3 | `referencing_join` values | Every value matches a join name from the exported Table TML |
| 4 | `column_id` table prefix | Each prefix (before `::`) matches a `name:` or `alias:` in `model_tables[]` |
| 5 | `column_id` column suffix | Each suffix (after `::`) matches a column name in the ThoughtSpot Table TML |
| 6 | No duplicate `column_id` | No two `columns[]` entries share the same `column_id` |
| 7 | No `aggregation:` on formulas | No `formulas[]` entry has an `aggregation:` field |
| 8 | No duplicate display names | Every `name` across `columns[]` and `formulas[]` is unique |
| 9 | `column_type` placement | Where present on columns, `column_type` is under `properties:` — not bare |
| 10 | Every formula in `columns[]` | Every `formulas[].id` has a matching `formula_id:` in `columns[]` |
| 11 | `last_value` YAML encoding | Any formula `expr` containing `{ }` uses `>-` block scalar |
| 12 | `guid` placement | If updating, `guid` is at document root — not inside `model:` |

---

## Common Import Errors

| Error | Cause | Fix |
|---|---|---|
| `duplicate column_id` | Same `column_id` in two `columns[]` entries | Convert the COUNT_DISTINCT duplicate to a formula: `unique count ( [TABLE::col] )` |
| MEASURE silently becomes ATTRIBUTE | Any `aggregation` (`COUNT_DISTINCT`, `COUNT`, `MIN`, `MAX` probed) on a non-numeric `column_id` (VARCHAR, DATE) | TS types a physical measure by its column's data type; numeric columns (INT64, DOUBLE probed) are unaffected (live 2026-10-29). Use an aggregate formula: `unique count ( [TABLE::col] )`, `max ( [TABLE::col] )`, … (BL-265) |
| `referencing_join not found` | Join name wrong or join doesn't exist at the Table object level | Re-export the Table TML and verify the join name |
| `column_id not found` | Wrong column name suffix | Export Table TML and use the exact `name` from `table.columns[]` |
| `destination is missing` | `joins:` placed at model top level instead of inside a `model_tables[]` entry | Move joins inside the FROM table's entry |
| `{table_name} does not exist in schema` | `with:` value doesn't match any `name:` in `model_tables[]` | Copy the target table's `name:` verbatim |
| `Compulsory Field … joins(N)->with is not populated` | Missing `with:` field on a join | Add `with: {target_name}` to every join |
| `No enum constant ColumnTypeEnum` | `column_type:` is bare (not under `properties:`) | Nest: `properties: column_type: ATTRIBUTE` |
| `FORMULA is not a valid aggregation type` | `aggregation:` set on a `formulas[]` entry | Remove `aggregation:` from formulas — put it on the `columns[]` entry instead |
| `duplicate column name {name}` | Two columns/formulas share the same display `name` | FK columns often duplicate PK column names — prefix: "Order Customer Id" vs "Customer Id" |
| `Multiple tables have same alias` | Two `model_tables[]` entries share the same `name` with no `alias` | Add distinct `alias:` values when the same table appears more than once |
| `fqn resolution failed` | GUID is stale or from a different instance | Re-retrieve the GUID for the table |
| YAML mapping error on formula | Formula `expr` with `{ }` written as inline string | Use `>-` block scalar for the `expr` value |
| YAML parse error | Non-printable characters in strings | Strip non-printable chars before serialising |
