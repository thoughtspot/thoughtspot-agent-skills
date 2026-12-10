<!-- currency: snowflake — 2026-11 (2026-11-22: as-of joins REMOVED as a claimed capability -- a bare `>=` FILTERS, it does not SELECT the latest of several qualifying rows, so it is sound only where the data guarantees one match (live probe on se-thoughtspot: half-open range 32 = correct, end condition dropped 88; warehouse oracle agreed on both). Confirms the 2026-09-08 fidelity study and BL-240. Range joins live-verified the same day, generated SQL captured. 2026-11-08 BL-450: READ_YAML vs GET_DDL losslessness compared live on Snowflake 10.40.103 (finding 13.8) — no construct lost either way, two silent GET_DDL parse failures found (LOD hijacks the dimensions block, WITH TAG leaks into expr); sample_values / is_enum / MAX_STALENESS / WITH TAG / PRIVATE dimension / LOD fact token shapes live-verified; ADD MATERIALIZATION in GET_DDL still unverified; Snowflake delta 2026-07..2026-11 also swept by docs/audit/2026-11-08-external.md, its open items routed to BL-543 (LOD) and BL-458 (Cortex Agents); prior 2026-07: formula composition + TML import behaviours validated on SE cluster 2026-07-10 — two-pass import requirement, if() parens mandatory, BOOL column support; correction 2026-07: SQL-query logical-table `tables()` form + "→ ThoughtSpot SQL View TML" rule added, GA 2026-06-26 — finding 13.5; ai_sql_generation/ai_question_categorization corrected to free-text instruction strings — finding 13.6; sample_values/is_enum dimension clauses documented — finding 13.7; 2026-07-29 full sweep: new PARSER PREREQUISITE for MAX_STALENESS/materialization DDL clause shape, not yet live-verified — finding 13.5; 2026-07-30: Identifier Resolution Algorithm sharpened after BL-178 — passthrough facts take step 1, the step-2 id is derived from the display name by the SAME function build-model mints with, and the facts/metrics maps are keyed on DECLARED names; all three live-verified on se-thoughtspot 2026-07-30; 2026-09-14: the `ai_sql_generation` / `ai_question_categorization` DDL spelling corrected to drop the `=` — Snowflake REJECTS the `=` form (`syntax error ... unexpected '='`) and GET_DDL emits the bare form; the clause ORDER is also load-bearing and now documented: comment -> ai_sql_generation -> ai_verified_queries, every other order rejected. Both live-verified on thoughtspot_partner.ap-southeast-2 — BL-254 / BL-268) -->

# Reverse Mapping Rules Reference

Snowflake Semantic View DDL → ThoughtSpot Model TML. Consult during Steps 4–9.

---

## Semantic View DDL Format

`GET_DDL('SEMANTIC_VIEW', 'db.schema.view')` returns a SQL DDL string. The
real format (from Snowflake) is:

```sql
create or replace semantic view DB.SCHEMA.VIEW_NAME
    -- (MAX_STALENESS is NOT in the header — live 2026-11-08 it follows `comment=` near
    -- the end; see below.)
    tables (
        -- Default alias = last segment of the table name
        DB.SCHEMA.TABLE_NAME [primary key (COL)],
        -- Explicit alias (reserved words, name conflicts)
        ALIAS as DB.SCHEMA."TABLE_NAME" [primary key (COL)],
        -- Table-level comment + synonyms
        DB.SCHEMA.TABLE comment='...' with synonyms=('Alt Name','...'),
        -- View-backed source (no primary key — Snowflake view, not physical table)
        DB.SCHEMA.VIEW_NAME,
        -- SQL-query logical table (GA 2026-06-26) — mirrors YAML base_table.definition:
        -- see "SQL-Query Logical Table → ThoughtSpot SQL View TML" below
        ALIAS as (SELECT ...) [primary key (COL)],
        -- Range constraint (for range/temporal joins — half-open interval)
        DB.SCHEMA.TABLE primary key (COL) unique (START_COL, END_COL)
            constraint CONSTRAINT_NAME distinct range between START_COL and END_COL exclusive,
        -- Object tags (GA 2026-05-05). LIVE-VERIFIED 2026-11-08 on tables, dimensions and
        -- the view itself: uppercase `WITH TAG`, after synonyms and before comment; the
        -- view-level one closes the DDL after `with extension (...)`. Fact and metric
        -- entries take the same clause per the CREATE grammar (not exercised live).
        ALIAS as DB.SCHEMA.TABLE primary key (COL) with synonyms=('...') WITH TAG (TAG_DB.TAG_SCHEMA.TAG_NAME='value') comment='...',
        ...
    )
    relationships (
        -- Standard equi-join
        REL_NAME as FROM_TABLE(FROM_COL) references TO_TABLE(TO_COL),
        -- Range join: BETWEEN references the constraint columns (half-open: >= start, < end)
        REL_NAME as FROM_TABLE(COL) references TO_TABLE(between START_COL and END_COL exclusive),
        -- ASOF join: temporal pattern-matching (FROM.COL2 >= TO.ASOF_COL)
        REL_NAME as FROM_TABLE(COL1, COL2) references TO_TABLE(COL1, ASOF COL2),
        ...
    )
    -- FACTS: row-level named expressions referenced by metrics (not all SVs have this)
    facts (
        -- Format 1: Physical column reference (aliases a table column)
        TABLE.COL as view_alias.FACT_NAME [comment='...'] [with synonyms=(...)],
        -- Format 2: Expression-based fact (computed from table columns)
        EXPR as view_alias.FACT_NAME [comment='...'] [with synonyms=(...)],
        -- Format 3: Private fact (hidden from Cortex Analyst, may be referenced by metrics)
        PRIVATE TABLE.COL as view_alias.FACT_NAME,
        PRIVATE EXPR as view_alias.FACT_NAME,
        -- Format 4: Filter-labeled fact (boolean expr, available as WHERE clause)
        TABLE.FACT_NAME labels = (filter) as BOOLEAN_EXPR [comment='...'],
        -- Format 5: root-level LOD fact (Preview). LIVE-VERIFIED 2026-11-08: unqualified
        -- name, and the `fixed|include|exclude dimensions (...)` clause sits INSIDE the
        -- facts block. Parser hazard: see "READ_YAML vs GET_DDL" below. Semantics: BL-543.
        FACT_NAME as COUNT(orders.order_id) fixed dimensions (CUSTOMERS.CUSTOMER_ID) [with synonyms=(...)] [comment='...'],
        ...
    )
    dimensions (
        -- All dimensions at view level (NOT nested per-table)
        TABLE_REF.VIEW_COL as view_alias.DIM_NAME [comment='...'] [with synonyms=(...)],
        -- Visibility modifier: PRIVATE dims are hidden from Cortex Analyst. Undocumented
        -- (CREATE SEMANTIC VIEW says dimensions cannot be private), but LIVE-VERIFIED
        -- 2026-11-08: both DDL `PRIVATE` and YAML `access_modifier: private_access`
        -- produce this shape, and a query naming the dimension fails 000904.
        PRIVATE TABLE_REF.VIEW_COL as view_alias.DIM_NAME,
        -- Cortex Search Service on a dimension
        TABLE_REF.VIEW_COL as view_alias.DIM_NAME with cortex search service SVC_NAME,
        -- Filter-labeled dimension (boolean expr, available as WHERE clause)
        TABLE_REF.DIM_NAME labels = (filter) as BOOLEAN_EXPR [comment='...'],
        -- Sample values + is_enum (GA 2026-06-25; Cortex Analyst accuracy aids).
        -- LIVE-VERIFIED 2026-11-08 (BL-450): GET_DDL emits `sample_values (...)` with an
        -- underscore and no `with`, then a bare `is_enum`, after any WITH TAG clause. Time
        -- dimensions carry sample_values the same way (they get no is_enum: on a time
        -- dimension it lives only in the CA extension). → ThoughtSpot: no equivalent; see
        -- note below.
        TABLE_REF.VIEW_COL as view_alias.DIM_NAME sample_values ('val1', 'val2', ...) is_enum,
        -- Root-level LOD dimension (Preview; BL-543) — same shape as a Format 5 fact
        DIM_NAME as COUNT(orders.order_id) fixed dimensions (CUSTOMERS.REGION),
        ...
    )
    -- Uniqueness constraints (inline on tables; range constraints defined in tables() block)
    metrics (
        -- Simple: TABLE_REF.VIEW_COL as AGG(view_alias.METRIC_NAME)
        TABLE_REF.VIEW_COL as SUM(view_alias.METRIC_NAME) [comment='...'],
        -- Semi-additive: non additive by (DATE_TABLE.COL asc|desc nulls last)
        TABLE_REF.VIEW_COL non additive by (DATE.COL desc nulls last) as SUM(view_alias.NAME),
        -- Metric referencing another metric alias (USING <relationship>)
        TABLE_REF.metric_alias USING REL_NAME as AGG(view_alias.NAME),
        -- Complex expressions appear as the right-hand side
        ...
    )
    comment='top-level view description'
    -- Materialization eligibility (Preview). LIVE-VERIFIED 2026-11-08: a quoted interval
    -- with a thousands separator, after comment= and before the ai_* clauses
    -- (`max_staleness: 7200` in YAML). → ThoughtSpot: no equivalent — parse and drop.
    MAX_STALENESS = '7,200 seconds'
    -- Cortex Analyst clauses (optional; may appear after comment)
    -- Corrected 2026-07 (finding 13.6): free-text instruction strings, NOT ON/OFF
    -- toggles (Jan 12 2026 "custom instructions" release) — see snowflake-schema.md
    -- module_custom_instructions.sql_generation / .question_categorization
    -- NO `=`. Snowflake REJECTS `ai_sql_generation = '...'` outright
    -- (syntax error ... unexpected '='); GET_DDL emits the bare form.
    -- Live-verified 2026-09-14. This spelling was wrong here and in the
    -- parser for 82 ts-cli releases — see BL-254.
    ai_sql_generation '<free-text instructions>'
    ai_question_categorization '<free-text instructions>'
    ai_verified_queries (
        QUERY_NAME AS (
            QUESTION 'natural language question'
            [VERIFIED_AT unix_epoch_seconds]
            [ONBOARDING_QUESTION TRUE|FALSE]
            [VERIFIED_BY '(PURPOSE = contact)']
            SQL 'SELECT ... using semantic view logical table/column names'
        ),
        ...
    )
    with extension (CA='{...cortex_analyst_context_json...}');
```

**BIRD Financial example (abbreviated):**

```sql
create or replace semantic view BIRD_FINANCIAL_SV
    tables (
        BIRD.FINANCIAL_SV.TRANS,
        ORDER_TBL as BIRD.FINANCIAL_SV."ORDER",
        BIRD.FINANCIAL_SV.ACCOUNT primary key (ACCOUNT_ID),
        BIRD.FINANCIAL_SV.CLIENT_DISTRICT primary key (CLIENT_DISTRICT_PK_ID)
    )
    relationships (
        TRANS_TO_ACCOUNT as TRANS(TRANS_ACCOUNT_ID) references ACCOUNT(ACCOUNT_ID),
        ORDER_TO_ACCOUNT as ORDER_TBL(ORDER_ACCOUNT_ID) references ACCOUNT(ACCOUNT_ID)
    )
    dimensions (
        TRANS.TRANS_ID as trans.TRANS_ID comment='transaction id',
        TRANS.TRANS_ACCOUNT_ID as trans.TRANS_ACCOUNT_ID,
        TRANS.TRANS_DATE as trans.TRANS_DATE comment='date of transaction'
    )
    metrics (
        TRANS.TRANS_AMOUNT as SUM(trans.TRANS_AMOUNT) comment='amount in USD'
    )
    with extension (CA='...');
```

**Key differences from hypothetical "nested" DDL:**
- No `base table` keyword — table references are fully-qualified directly
- Dimensions and metrics are **flat at view level**, not nested under tables
- Table alias: `ALIAS as DB.SCHEMA.TABLE` (not `TABLE_NAME as ALIAS`)
- Relationship: `REL_NAME as FROM(COL) references TO(COL)` (not `from ... key ... to ... key ...`)
- Extension: `with extension (CA='...')` (not `extension = '...'`)

**DDL parsing notes:**
- The table alias defaults to the last part of the table name (e.g., `BIRD.FINANCIAL_SV.TRANS` → alias `TRANS`).
  When an explicit alias is given (`ORDER_TBL as BIRD.FINANCIAL_SV."ORDER"`), use that alias.
- Each dimension entry format: `TABLE_ALIAS.VIEW_COLUMN as view_alias.DIM_NAME`
  - Left side: column name IN THE VIEW/TABLE referenced by TABLE_ALIAS
  - Right side: how it appears inside the semantic view
- Each metric entry format: `TABLE_ALIAS.VIEW_COLUMN as AGG(view_alias.METRIC_NAME)`
  - The `AGG(...)` expression defines the aggregation
- `comment='...'` is optional metadata — use as a ThoughtSpot column description
- `ai_sql_generation '<text>'` / `ai_question_categorization '<text>'` (**no `=`** — Snowflake
  rejects the `=` form; live-verified 2026-09-14, BL-254) are free-text
  instruction strings (not ON/OFF toggles) that parse as
  `module_custom_instructions.sql_generation` / `.question_categorization` in Snowflake's
  own YAML (see snowflake-schema.md). → ThoughtSpot: treat the text as candidate content
  for Model **Data Model Instructions** — surface it to the user rather than silently
  dropping it. The exact ThoughtSpot TML field for Data Model Instructions is still TBD
  (see `ts-object-model-coach` references/open-items.md #4), so this is currently a
  reporting/handoff step, not a structural TML mapping — see coverage-matrix.md L1 for
  the tracked limitation and the `/ts-object-model-coach` workaround.
- `sample_values (...)` and an `is_enum` indicator (GA 2026-06-25) may appear on a
  dimension entry — Cortex-Analyst-only NL-parsing aids with no ThoughtSpot equivalent.
  → ThoughtSpot: parse but do not attempt to emit; `sample_values` improves NL parsing,
  `is_enum` marks the dimension as enumerable — both are informational only.
  **Verification status: VERIFIED live 2026-11-08 (BL-450)** on Snowflake 10.40.103. A
  view created from YAML with both keys reads back from `GET_DDL` as
  `... as C_MKTSEGMENT sample_values ('BUILDING', 'MACHINERY') is_enum`. That is an
  underscore, no `with`, and a bare `is_enum`, exactly the forms `sv_parse.py`'s
  `_SAMPLE_VALUES_RE` and `_IS_ENUM_RE` accept. BL-197 had already found the underscore
  form. A time dimension carries `sample_values` the same way. The parser still warns
  "DDL clause shape unverified" on both, and that warning is now stale. Retiring it is a
  code change, left for a follow-up.
- `MAX_STALENESS = '<n> seconds'` appears on a materialization-eligible semantic view
  (Preview). It mirrors YAML top-level `max_staleness:` (see snowflake-schema.md).
  → ThoughtSpot: no equivalent — parse and drop.
  **Verification status: shape VERIFIED live 2026-11-08 (BL-450).** `max_staleness: 7200`
  reads back as `MAX_STALENESS = '7,200 seconds'`. That is a quoted string with a
  thousands separator, not a bare integer. It sits after the top-level `comment='...'` and
  before `ai_sql_generation`. Fed the live DDL offline, `parse_sv_ddl` still reads the
  top-level comment correctly and drops the clause, which is the intended handling. **Still
  unverified:** whether a materialization added later with `ALTER SEMANTIC VIEW ... ADD
  MATERIALIZATION` shows up in `GET_DDL` at all. The test added none, because that needs a
  warehouse grant and the ADD SEMANTIC VIEW MATERIALIZATION privilege. Keep that half
  open for BL-100.

### READ_YAML vs GET_DDL (audit 2026-09-22 finding 13.8)

`SYSTEM$READ_YAML_FROM_SEMANTIC_VIEW('<db>.<schema>.<view>')` returns a semantic view as
YAML. It is a function, so call it with `SELECT`
([reference](https://docs.snowflake.com/en/sql-reference/functions/system_read_yaml_from_semantic_view),
read 2026-11-08). It has existed since the 9.x releases, and the from-direction has never
used it. Everything above regex-parses `GET_DDL`.

**Losslessness comparison, live 2026-11-08 (Snowflake 10.40.103).** One view was built to
carry every clause this parser depends on, then read back both ways. The view had tables
with PK, UK, synonyms, comment and tags; a relationship; facts; dimensions with synonyms,
tags, `sample_values` and `is_enum`; a time dimension; private dimensions; table metrics; a
derived metric; a root-level LOD fact and an LOD dimension; verified queries; both AI
instruction modules; `max_staleness`; standalone filters; and legacy keys. **Neither output
lost a construct.** They differ in how they carry it:

| Construct | `GET_DDL` | `READ_YAML` |
|---|---|---|
| Time vs. plain dimension | Both inside `dimensions (...)`. The split exists only in the CA extension JSON | Separate `time_dimensions:` |
| Data types | Absent | Resolved type per field (`VARCHAR(25)`, `NUMBER(12,2)`) |
| LOD facts / dimensions | `NAME as AGG(...) fixed dimensions (...)` inside the facts / dimensions blocks | `lod_dimension_type` + `lod_dimensions` |
| Tags | Inline `WITH TAG (db.schema.tag='v')` | Structured list |
| Non-native keys (standalone `filters:`, legacy keys) | One escaped JSON string in `with extension (CA='...')` | Merged back into the YAML |
| `max_staleness` | `MAX_STALENESS = '7,200 seconds'` | `max_staleness: 7200 seconds` |

**The comparison found two silent `GET_DDL` parse failures.** Both affect clauses this repo
already meets, and neither can happen with `READ_YAML`'s structured keys. Both are code
defects and were not fixed here; they are recorded as follow-ups:

1. **An LOD entry hijacks the dimensions block.** A root-level LOD fact carries
   `... fixed dimensions (T.D)` inside the facts block, so it comes before the real
   `dimensions (` keyword. `parse_sv_ddl` then extracts the LOD's dimension list *as the
   dimensions block*. Every real dimension disappears, one phantom dimension with
   `expr: None` takes their place, and the parser emits no warning or unsupported entry.
   Remove the LOD fact, and the same DDL yields all four dimensions. This is worse than
   the loud LOD failure BL-543 records.
2. **`WITH TAG (...)` is not stripped from a dimension entry.** It is read as part of
   `expr` (`"C_NAME WITH TAG (DB.SCH.TAG='probe')"`).

**Verdict.** For the clauses this parser depends on, `READ_YAML` is at least as complete as
`GET_DDL` and is structurally safer. Whether to move the parser onto it is a code decision
with its own tests, and it is not made here. The two failures above should be fixed (or
avoided by switching) before an SV with LOD metrics or tags reaches the from-direction.

---

## Column Name Resolution

The `column_id` in the model TML must use the column name as it appears in the
**ThoughtSpot Table object's TML** — not the left-hand side of the semantic view
dimension entry.

**The correct approach:** Build ThoughtSpot Table objects that point directly to the
same Snowflake objects (tables or views) that the semantic view references. When the
ThoughtSpot table and the semantic view reference the same object, column names match
and no translation is needed.

Example (straightforward case):
```
Semantic view tables block:  BIRD.SUPERHERO_SV.SUPERHERO
ThoughtSpot table points to: BIRD.SUPERHERO_SV.SUPERHERO  ← same object
Semantic view dimension:     SUPERHERO.SUPERHERO_NAME as superhero.SUPERHERO_NAME
ThoughtSpot column name:     SUPERHERO_NAME
Correct column_id:           superhero::SUPERHERO_NAME
```

**Always export ThoughtSpot Table TMLs and use their column names** — do not assume
they match the semantic view left-hand side. Some Snowflake views rename columns
internally (e.g., a view may expose `EYE_COLOUR` as `COLOUR`), so the ThoughtSpot
TML is the authoritative source:

```bash
ts tml export {guid1} {guid2} ... --profile {profile}
```

Use `table.columns[].name` from each returned TML as the `column_id` value.

---

## CA Extension JSON

The `with extension (CA='...')` block contains a JSON object with Cortex Analyst
configuration. Parse it to quickly determine column types per table.

Structure:
```json
{
  "tables": [
    {
      "name": "trans",
      "dimensions": [{"name": "trans_id"}, {"name": "trans_account_id"}, ...],
      "metrics": [{"name": "trans_amount", "default_aggregation": "sum"}, ...],
      "facts": [{"name": "line_cost", "default_aggregation": "avg"}, ...],
      "time_dimensions": [{"name": "trans_date"}]
    },
    ...
  ],
  "relationships": [{"name": "trans_to_account"}, ...]
}
```

Use this for column type classification:
- `dimensions` → `ATTRIBUTE`
- `time_dimensions` → `ATTRIBUTE` (ThoughtSpot infers date type from the Snowflake column)
- `metrics` → `MEASURE` (use `default_aggregation` as the aggregation type)

The CA extension `name` values are aliases of the semantic view construct names — seen in
**both** lower and upper case (a view created from YAML stores `"S"` / `"GROSS_PROFIT"`), so
match them case-insensitively. They confirm which columns are metrics vs attributes, but do
NOT give you the authoritative `column_id` names.

**A fact's `default_aggregation` lives only here.** It is not in the `facts()` block, in
`DESCRIBE SEMANTIC VIEW` or in `SHOW SEMANTIC FACTS`, and Snowflake's SQL ignores it — it is
what Cortex Analyst uses to answer a bare fact. Carry it onto the fact's Model column so
ThoughtSpot's default answer matches (verified 2026-10-05):

| `default_aggregation` | Model column `aggregation` |
|---|---|
| `sum` | `SUM` |
| `avg` / `average` | `AVERAGE` |
| `min` / `max` | `MIN` / `MAX` |
| `count` | `COUNT` |
| `count_distinct` | **not a column aggregation** — the fact becomes a formula, `unique count ( <row value> )`, with the column `aggregation: SUM` (invariant I5; see below) |
| `stddev` / `variance` | `STD_DEVIATION` / `VARIANCE` |
| anything else (e.g. `median`) | keep `SUM` and **flag it** — ThoughtSpot has no column aggregation for it, so Cortex Analyst will answer that fact differently |
| *(absent)* | `SUM` |

Only a MEASURE fact takes it; an ATTRIBUTE fact (non-numeric expression) ignores it.

**`count_distinct` is a formula in every fact form (BL-447).** `aggregation: COUNT_DISTINCT`
is never emitted: ThoughtSpot stores a COUNT_DISTINCT measure over a text or date column as
an `ATTRIBUTE`, and does the same to a formula column that only wraps one (`[T::col]`), so
search lists the keys instead of counting them, with no error (live-probed 2026-10-29).
Until 2026-11-08 this row instructed the column form, and the `T.COL as col` and computed
forms emitted it on a formula column, the silent case. Each form now becomes:

| Fact form | Emitted formula |
|---|---|
| pass-through `T.NAME as t.col` | `unique count ( [T::col] )` |
| rename `T.NAME as col` | `unique count ( [T::col] )` |
| computed `T.NAME as a - b` | `unique count ( [T::a] - [T::b] )` (an expression argument compiles to `count(DISTINCT (…))`, live 2026-11-08) |

Another construct that references such a fact reads its **row value**, never
`[formula_<id>]`, which is now an aggregate. A pass-through or a rename reads its bare column
(`COUNT(DISTINCT t.name)` → `unique count ( [T::col] )`; so does a window's `PARTITION BY` /
`ORDER BY`, as `group_sum ( … , [T::col] )`); a computed fact is inlined in parentheses
(`unique count ( ( [T::a] - [T::b] ) )`). A simple `COUNT` / `MIN` / `MAX` metric over the
fact's column is **never** emitted as a physical measure on that column, whether it names the
fact, its declared name or the bare column unqualified: it becomes a formula,
`count ( [T::col] )`. The fact no longer holds the column, so a physical `COUNT`/`MIN`/`MAX`
there is a measure on the key, which ThoughtSpot demotes on a text or date column (BL-265);
before BL-447 the fact held the column and such a metric was promoted to a formula (I8). A
metric that re-aggregates one of these across the relationship whose key it counts (grouping
a measure by itself) is skipped with a ⚑ note, as before. If the count was the only column its table had, build-model also
selects that physical column as an `ATTRIBUTE` (reported as `reselected_columns`), because
ThoughtSpot refuses a Model that selects no column of a table. The CA extension names a fact
by its **declared** name (`T.NAME`), never the physical column a pass-through aliases (BL-448).

---

## Column Type Classification

Apply this decision tree:

```
Is the column listed in the CA extension metrics block (or has an AGG(…) expression)?
  YES → Is the expr a simple AGG(view.col) pattern?
          YES → MEASURE column with aggregation from AGG function
          NO  → formula column (translate SQL → ThoughtSpot formula)
  NO  → Is it in time_dimensions (or data type DATE/TIMESTAMP)?
          YES → ATTRIBUTE column (ThoughtSpot infers date type from the Snowflake column)
          NO  → ATTRIBUTE column
```

---

## Aggregation Mapping

For simple metric EXPR patterns (`AGG(view_alias.col)`):

| Snowflake SQL aggregate | ThoughtSpot `aggregation` | Column type |
|---|---|---|
| `SUM(view.col)` | `SUM` | MEASURE |
| `COUNT(view.col)` | `COUNT` | MEASURE |
| `COUNT(DISTINCT view.col)` | none — a formula, `unique count ( [T::col] )` (below) | MEASURE |
| `AVG(view.col)` | `AVERAGE` | MEASURE |
| `MIN(view.col)` | `MIN` | MEASURE |
| `MAX(view.col)` | `MAX` | MEASURE |

A distinct count is **always a formula column**, never a MEASURE with `COUNT_DISTINCT`
(invariant I5 — on a text or date column that is stored as an ATTRIBUTE):
```
unique count ( [TABLE_ID::col_name] )
```
This is required (not just preferred) when the same column is also used as an
ATTRIBUTE dimension in `columns[]`. ThoughtSpot rejects models where the same
`column_id` appears more than once — the duplicate `column_id` error fires even when
the two entries have different `column_type` values. Moving COUNT_DISTINCT to
`formulas[]` avoids this entirely.

---

## Computed Dimensions (ATTRIBUTE-type Formulas)

Some semantic view dimensions are derived from SQL expressions rather than a single
physical column. These are identified by a non-`view_alias.NAME` right-hand side:

```sql
-- Simple dimension (physical column):
DM_ORDER.ORDER_DATE as dm_order.ORDER_DATE

-- Computed dimension (SQL expression):
DM_ORDER.DAYS_TO_SHIP as DATEDIFF('day', dm_order.ORDER_DATE, dm_order.SHIPPED_DATE)
DM_EMPLOYEE.EMPLOYEE_NAME as CONCAT(dm_employee.FIRST_NAME, ' ', dm_employee.LAST_NAME)
```

Computed dimensions translate to `formulas[]` entries with `column_type: ATTRIBUTE`:

```yaml
formulas:
- name: "Days To Ship"
  expr: "diff_days ( [dm_order::SHIPPED_DATE] , [dm_order::ORDER_DATE] )"
  properties:
    column_type: ATTRIBUTE
- name: "Employee Name"
  expr: "concat ( [dm_employee::FIRST_NAME] , ' ' , [dm_employee::LAST_NAME] )"
  properties:
    column_type: ATTRIBUTE
```

Like MEASURE formulas, computed ATTRIBUTE dimensions **do appear in `columns[]`** — add a
`columns[]` entry with `formula_id:` for each one (no `aggregation` needed for ATTRIBUTE
entries). The formula translation rules (column references, function names) are identical
to MEASURE formulas.

```yaml
columns:
- name: "Employee Name"
  formula_id: formula_Employee Name
  properties:
    column_type: ATTRIBUTE
formulas:
- id: formula_Employee Name
  name: "Employee Name"
  expr: "concat ( [dm_employee::FIRST_NAME] , ' ' , [dm_employee::LAST_NAME] )"
  properties:
    column_type: ATTRIBUTE
```

**`diff_days` argument order:** ThoughtSpot uses `(end, start)` — the opposite of
Snowflake's `DATEDIFF('day', start, end)`. Always check the arg order:
```
DATEDIFF('day', ORDER_DATE, SHIPPED_DATE)  →  diff_days ( [SHIPPED_DATE] , [ORDER_DATE] )
```

---

## SQL → ThoughtSpot Formula Translation

> See **[ts-snowflake-formula-translation.md](ts-snowflake-formula-translation.md)** for the full bidirectional
> translation reference (Snowflake SQL ↔ ThoughtSpot formulas), including window functions,
> LOD expressions, and semi-additive patterns.

Apply these rules when a metric EXPR is **not** a simple `AGG(view.col)`.
The quick-reference tables below cover the most common cases; consult ts-snowflake-formula-translation.md
for edge cases and complex expressions.

**Column reference conversion:**
```
SQL:            TABLE_ALIAS.VIEW_COLUMN_NAME
ThoughtSpot:    [TABLE_ID::col_name]
```
`TABLE_ID` is the `id` value from the model_tables entry.
`col_name` is the column name from the ThoughtSpot Table TML.

**Aggregate functions:**

| Snowflake SQL | ThoughtSpot formula |
|---|---|
| `SUM(x)` | `sum ( [x] )` |
| `COUNT(x)` | `count ( [x] )` |
| `COUNT(DISTINCT x)` | `unique count ( [x] )` |
| `AVG(x)` | `average ( [x] )` |
| `MIN(x)` | `min ( [x] )` |
| `MAX(x)` | `max ( [x] )` |

**Arithmetic and conditional:**

| Snowflake SQL | ThoughtSpot formula |
|---|---|
| `a * b` | `[a] * [b]` |
| `a + b` | `[a] + [b]` |
| `a - b` | `[a] - [b]` |
| `DIV0(a, b)` | `safe_divide ( [a] , [b] )` |
| `a / b` | `[a] / [b]` *(warn: no divide-by-zero guard)* |
| `CASE WHEN c THEN a ELSE b END` | `if ( [c] ) then [a] else [b]` |
| `x IS NULL` | `isnull ( [x] )` |
| `x IS NOT NULL` | `not ( isnull ( [x] ) )` — no `isnotnull` in ThoughtSpot (BL-339) |

**Date functions:**

| Snowflake SQL | ThoughtSpot formula | Note |
|---|---|---|
| `DATEDIFF('day', a, b)` | `diff_days ( [b] , [a] )` | **Args reversed** — ThoughtSpot (end, start) |
| `DATEDIFF('month', a, b)` | `diff_months ( [b] , [a] )` | Args reversed |
| `DATEDIFF('year', a, b)` | `diff_years ( [b] , [a] )` | Args reversed |
| `DATEDIFF('quarter' / 'minute', a, b)` | `diff_quarters` / `diff_minutes ( [b] , [a] )` | Boundary counts, as Snowflake's (compiled SQL and TIMESTAMP values, 2026-10-06; BL-341) |
| `DATEDIFF('week', a, b)` | `sql_int_op ( "DATEDIFF(week, {0}, {1})" , [a] , [b] )` | **Not `diff_weeks`**, which fixes a Monday week start; Snowflake follows `WEEK_START` |
| `DATEDIFF('hour', a, b)` | `sql_int_op ( "DATEDIFF(hour, {0}, {1})" , [a] , [b] )` | **Not `diff_hours`**, which counts UTC hours — wrong on a TIMESTAMP_TZ with a half-hour offset |
| `MONTHS_BETWEEN(a, b)` | `sql_double_op ( "MONTHS_BETWEEN({0}, {1})" , [a] , [b] )` | **Never `diff_months`** — fractional months, month-end rule (BL-342) |
| `TO_CHAR(x, 'fmt')` / `TO_VARCHAR(x, 'fmt')` | `sql_string_op ( "TO_CHAR({0}, 'fmt')" , [x] )` | Format kept; one-argument `to_string` is rejected on DATE and Text (BL-343) |
| `YEAR(col)` | `year ( [col] )` | |
| `MONTH(col)` | `month ( [col] )` | |
| `DAY(col)` | `day ( [col] )` | |
| `CURRENT_DATE()` | `today ()` | |
| `CURRENT_TIMESTAMP()` | `now ()` | |

**String functions:**

| Snowflake SQL | ThoughtSpot formula |
|---|---|
| `CONCAT(a, b)` | `concat ( [a] , [b] )` |
| `SUBSTR(x, start, len)` | `substr ( [x] , start - 1 , len )` — **zero-based** in ThoughtSpot; fold a literal start (`SUBSTR(x, 2, 3)` → `substr ( [x] , 1 , 3 )`). A start ≤ 0 or a column start → `sql_string_op ( "SUBSTR({0}, …)" , [x] )` (BL-340) |
| `LENGTH(x)` | `strlen ( [x] )` |
| `UPPER(x)` | `sql_string_op ( "UPPER({0})" , [x] )` — no native `upper` in TS |
| `LOWER(x)` | `sql_string_op ( "LOWER({0})" , [x] )` — no native `lower` in TS |

**Numeric functions:**

| Snowflake SQL | ThoughtSpot formula |
|---|---|
| `CAST(x AS INTEGER)` | `to_integer ( [x] )` |
| `CAST(x AS DOUBLE)` | `to_double ( [x] )` |
| `CAST(x AS VARCHAR)` | **Refused** — `to_string` rejects a DATE or text value, and its rendering of a number is unverified (task 8b); `TO_VARCHAR(x)` is the exact pass-through |
| `CAST(x AS TIMESTAMP)` | **Refused** — ThoughtSpot has no cast to a timestamp, and `to_date` drops the time of day (task 8b) |
| `ROUND(x, d)` | `round ( [x] , 10^-d )` — `d` digits become an increment: `2` → `0.01`, `0` → `1`, `-2` → `100`. Non-literal `d` → `sql_double_op ( "ROUND({0}, {1})" , [x] , d )`. **Never `round ( [x] , d )`** — that rounds to the nearest multiple of `d` (BL-331) |
| `TRUNC(x[, d])` | `sql_double_op ( "TRUNC({0}, d)" , [x] )`; over an aggregate, sign-split `floor`/`ceil` — see ts-snowflake-formula-translation.md. Never `round` (BL-331) |
| `FLOOR(x)` | `floor ( [x] )` |
| `CEIL(x)` | `ceil ( [x] )` |
| `ABS(x)` | `abs ( [x] )` |

---

## Translatable Window Function Patterns

`SUM/COUNT/AVG(x) OVER (PARTITION BY dims)` is **translatable** to ThoughtSpot LOD
functions. Do NOT omit these as untranslatable.

| Snowflake SQL pattern | ThoughtSpot formula | Notes |
|---|---|---|
| `SUM(x) OVER (PARTITION BY dim)` | `group_sum([table::x], [dim_table::dim])` | Use `[table::col]` references |
| `SUM(x) OVER (PARTITION BY dim1, dim2)` | `group_sum([table::x], [t1::dim1], [t2::dim2])` | Multiple partition dims |
| `DIV0(x, SUM(y) OVER (PARTITION BY dim))` | `safe_divide([table::x], group_sum([table::y], [dim_table::dim]))` | Contribution ratio |
| `COUNT(DISTINCT x) OVER (PARTITION BY dim)` | `group_aggregate(unique count([table::x]), {[dim_table::dim]}, query_filters())` | No group_count_distinct shorthand |
| `SUM(x) OVER (PARTITION BY <expression>)`, e.g. `DATE_TRUNC('MONTH', d)`, `id + 1` | **Refused** by `translate-formulas` (BL-679), naming the expression key | The documented `group_*` form partitions by columns. The keys are split on top-level commas only, so a comma inside a call, a literal or a quoted name stays in its key; until BL-679 the key was cut at every comma and each half emitted as a column, reported translated |
| `SUM(x) OVER (PARTITION BY t."Ship, Mode")`, or a quoted `ORDER BY` / `EXCLUDING` key | `group_sum([table::x], [t::Ship, Mode])`: the key is unquoted, segment by segment, before it resolves | As the expression path unquotes (BL-212). A quoted segment is one key, commas and spaces included; `"DATE"` resolves to the dimension that declares `DATE`. `EXCLUDING` keys are compared with the `ORDER BY` keys unquoted. **A dot inside the quotes is refused** (BL-679): `"regions.REGION"` names one column called `regions.REGION`, and unquoted it would read as table `regions`, column `REGION`. `"regions"."REGION"` (two quoted segments) resolves normally |
| `SUM(x) OVER (PARTITION BY EXCLUDING dim)` with no `ORDER BY` | **Refused** (BL-260), with the reason | Maps to `group_aggregate` with `query_groups()` minus the excluded columns, not yet translated. An unqualified `EXCLUDING dim` was emitted as the column `[T::EXCLUDING dim]` until BL-679 |

See [ts-snowflake-formula-translation.md](ts-snowflake-formula-translation.md) (LOD section) for full `group_aggregate` rules, `query_filters()` vs `{}` grouping, and the `sum(group_aggregate(...))` simplification.

---

## NON ADDITIVE BY → ThoughtSpot

The Snowflake semantic view `NON ADDITIVE BY (date_col ASC NULLS LAST) SUM(table.col)`
syntax translates to a ThoughtSpot formula using `last_value`:

```
last_value ( sum ( [fact_table::col] ) , query_groups ( ) , { [date_dim_table::date_col] } )
```

- `fact_table::col` = the measure column in the fact table
- `date_dim_table::date_col` = the date column from the **joined date dimension table**
  (NOT the fact table FK — look up which dimension table is in the `NON ADDITIVE BY` clause)
- The sort argument uses `{ [col] }` syntax — square brackets **inside** curly braces

Example — `NON ADDITIVE BY (DM_DATE_DIM.DATE_VALUE ASC NULLS LAST) SUM(DM_INVENTORY.FILLED_INVENTORY)`:
```
last_value ( sum ( [DM_INVENTORY::FILLED_INVENTORY] ) , query_groups ( ) , { [DM_DATE_DIM::DATE_VALUE] } )
```

Add this as a `formulas[]` entry with `column_type: MEASURE`.

**YAML representation — block scalar required:**

The `{ [col] }` syntax contains a `{` character which YAML interprets as a flow mapping
start. In ThoughtSpot TML YAML, use a `>-` block scalar for the `expr` value to avoid
this parsing issue:

```yaml
formulas:
- name: "Inventory Balance"
  expr: >-
    last_value ( sum ( [DM_INVENTORY::FILLED_INVENTORY] ) , query_groups ( ) , { [DM_DATE_DIM::DATE_VALUE] } )
  properties:
    column_type: MEASURE
```

`>-` strips the trailing newline (folded block scalar, chomping strip). The formula is
passed as a single-line string to ThoughtSpot. Do NOT quote the `expr:` value inline
(e.g. `expr: "last_value(...)"`) when it contains curly braces — YAML may still
misparse the `{` as a flow sequence start even inside double quotes in some parsers.

**Note for Snowflake context:** `>-` block scalars are NOT allowed in Snowflake
Semantic View YAML (`CREATE SEMANTIC VIEW` DDL), but ARE valid in ThoughtSpot TML YAML.
Do not confuse the two contexts.

---

## Untranslatable vs pass-through (PT1)

**AUTHORITY:** `ts-snowflake-formula-translation.md` is the single mapping authority.
This file does not maintain a separate untranslatable list. Under PT1
(`ts-model-conversion-invariants.md`):

- Scalar SQL with no native TS mapping → `sql_*_op` pass-through (reliable)
- Aggregate/window SQL with no native mapping → `sql_*_aggregate_op` pass-through, ALWAYS flagged for review
- `TRY_CAST` has a native mapping (see formula translation reference)
- `RANK() OVER` has a native mapping via `rank()` (see formula translation reference)
- Omit-and-log is reserved for constructs PT1 explicitly excludes: CTEs/subqueries and
  genuinely un-representable structures (not just unfamiliar functions)

**Truly untranslatable (omit and log):**

| Pattern | Example | Reason |
|---|---|---|
| CTEs / subqueries | `(SELECT ... FROM ...)` | Cannot be embedded in a ThoughtSpot formula |
| Self-referential metrics | Metric A → Metric B → Metric A | Circular dependency; no formula representation |

---

## Facts Block → ThoughtSpot

Facts are **row-level computed expressions** — NOT aggregates. They define named
calculations at the grain of the underlying table, which metrics then aggregate.
A fact never contains `SUM`, `COUNT`, `AVG`, or any aggregate function; if it did,
the semantic view DDL would reject it.

**Parsing format:** identical to dimensions —
```
TABLE.FACT_NAME as EXPR [comment='...'] [with synonyms=(...)]
```

Where `EXPR` is either a physical column reference (`view_alias.COL`) or a SQL
expression over one or more columns (`DATEDIFF(month, view_alias.COL_A, CURRENT_DATE())`).

**ThoughtSpot mapping:** each public (non-PRIVATE) fact translates to a `formulas[]`
entry with a paired `columns[]` entry, following the same pattern as computed
dimensions:

- Numeric expressions (arithmetic, date-diff, cast-to-number) → `column_type: MEASURE`
- String expressions (concat, substr, upper) → `column_type: ATTRIBUTE`
- Date expressions (dateadd, date_trunc) → `column_type: ATTRIBUTE`

**Worked example:**

Semantic view fact:
```sql
PAYROLL_COMPANIES.COMPANY_AGE_MONTHS as DATEDIFF(month, payroll.PAYROLL_COMPANY_CREATED_AT, CURRENT_DATE())
```

ThoughtSpot TML:
```yaml
formulas:
- id: formula_Company Age Months
  name: "Company Age Months"
  expr: "diff_months ( today () , [PAYROLL_COMPANIES::PAYROLL_COMPANY_CREATED_AT] )"
  properties:
    column_type: MEASURE

columns:
- name: "Company Age Months"
  formula_id: formula_Company Age Months
  properties:
    column_type: MEASURE
```

**Private facts:** a `PRIVATE` fact is hidden from Cortex Analyst but may be
referenced by a metric expression. Apply this rule:
- If the private fact is referenced by any metric → create with `index_type: DONT_INDEX`
- If the private fact is unreferenced by any metric → skip entirely (do not emit)

**Synonyms and description:** map identically to dimensions — first synonym becomes
the display `name`, remaining synonyms → `properties.synonyms`, and `comment='...'` →
`description`. See "Display Name, Synonyms, and Description Resolution" below.

---

## Identifier Resolution Algorithm

When translating metric expressions from Snowflake SQL to ThoughtSpot formulas,
every `table_alias.name` reference in the expression must be resolved to the
correct ThoughtSpot construct. This decision tree defines the resolution order.

**Resolution inputs:**

| Input | Source |
|---|---|
| Table columns | Physical columns from the ThoughtSpot Table TML exports |
| Facts map | `{FACT_NAME: {expr, table_alias, visibility}}` parsed from the `facts()` block |
| Metrics map | `{METRIC_NAME: {expr, agg, table_alias}}` parsed from the `metrics()` block |
| Relationships | `{REL_NAME: {from_table, from_col, to_table, to_col}}` parsed from `relationships()` |

**`FACT_NAME` / `METRIC_NAME` are the DECLARED names** — the left-hand side of the
`ALIAS.NAME as <expr>` entry — because that is the only name another expression can
reference the construct by. Two failure modes follow from keying either map on anything
else:

- Keying off the **expression** (its first qualified token, say) indexes a computed
  construct under a physical column of its own table, producing a reference to the wrong
  column and, for `AGG(alias.name)` forms, a metric that resolves its own inner reference
  to itself (BL-178 defect 3).
- Keying **only** on the physical column a passthrough aliases makes a *renamed*
  passthrough unreachable by its declared name: `STORE_SALES.revenue as
  store_sales.ss_ext_sales_price` referenced as `store_sales.revenue` misses the map,
  falls through to step 1's assumed-physical branch, and emits `column_id:
  STORE_SALES::revenue` — a column that does not exist. `ts tml lint` cannot catch it
  (I13 only gates `[formula_*]` references, and this is a `TABLE::col` one), so it fails
  at import. Index a passthrough under **both** its declared name and the physical column
  it aliases, with the declared name winning on collision.

**Ambiguity a converter cannot settle.** When a renamed passthrough is referenced by its
declared name, and a physical column of that same declared name also exists on the table,
the SV namespace and step 1's literal reading disagree — and the resolution inputs above
are not all available to the translator (it receives no Table TML, so it has no column
inventory). Resolve to the semantic view's construct and **flag the reference for review**
rather than choosing silently.

**Decision tree — resolve `table_alias.name` in this order:**

```
1. Is `name` a physical column on the table identified by `table_alias`?
   YES → emit [TABLE_ID::col_name]  (standard column reference)
   NO  → step 2

   A fact or metric declared under `name` whose right-hand side IS a bare
   physical-column reference (a PASSTHROUGH — `parse-sv` reports `expr: null`)
   takes this step too: the SV name merely aliases that column, and `build-model`
   emits it as a plain `columns[]` entry with a `column_id`, so a formula
   reference to it could never resolve. This is the shape a Cortex-Analyst
   semantic model produces for every field without a `dimension` block, so it is
   the common case, not an edge case.
       Example: fact `STORE_SALES.ss_ext_sales_price as store_sales.ss_ext_sales_price`
                metric `SUM(store_sales.ss_ext_sales_price)`
                → `sum ( [STORE_SALES::ss_ext_sales_price] )`

2. Is `name` a FACT_NAME in the facts map where the fact's table_alias matches?
   YES → emit [formula_<id>]  (formula reference using the fact's `id` field)
         The reference uses the formula's `id` value (e.g. `formula_Tenure Months`),
         NOT the display name. `[Tenure Months]` fails during TML import;
         `[formula_Tenure Months]` succeeds. The `formula_` prefix + name is the
         `id:` value from the fact's `formulas[]` entry. No TABLE:: prefix.
         Example: fact id `formula_Tenure Months`
                  metric `AVG(employees.tenure_months)`
                  → `average ( [formula_Tenure Months] )`

         The id is derived from the fact's DISPLAY NAME (first synonym, else the
         title-cased declared name — see "Display Name, Synonyms, and Description
         Resolution" below), because that is what `build-model` mints as
         `formulas[].id`. Deriving it any other way — from the SQL token, say —
         produces a reference matching no declared id, which fails at import
         (`error_code 14516`, "Search did not find ..."; invariant I13, gated by
         `ts tml lint`). One function must own this derivation and the resolver
         must call it, not restate it.
   NO  → step 3

3. Is `name` a METRIC_NAME in the metrics map?
   YES → Double aggregation — see "Double Aggregation (Metric-on-Metric)" below.
         The referenced metric becomes an inner formula; the current metric wraps it.
         Two cases have NO grouping key, so the reference falls back to the inner
         metric's `[formula_<id>]` (same id derivation as step 2):
           (a) the two metrics' tables are not connected by a relationship — most
               commonly because they are the SAME table;
           (b) the inner metric aggregates the very column the relationship implies
               as the grouping key, which would emit `group_count([X], [X])` — one
               row per group, a plausible-looking formula with wrong numbers. Skip
               it and flag, never emit it.

         *** LIMITATION — the fallback does not always resolve. *** It is a valid
         reference only when the inner metric becomes a `formulas[]` entry. A
         SAME-TABLE reference to a metric that is a simple aggregate
         (`SUM(col)`, `COUNT(col)`) resolves to a `columns[]` entry with an
         `aggregation:`, which has no formula id — so the reference dangles, I13
         fires, and `ts snowflake build-model` exits 1. The common shape that hits
         this is a same-table ratio of two simple-aggregate metrics
         (`ORDERS.aov as orders.total_rev / orders.order_count`). The correct
         resolution is to INLINE the inner metric's translated aggregation
         (`sum ( [ORDERS::AMOUNT] ) / count ( [ORDERS::ID] )`) — the translator
         already holds everything needed. Tracked as **BL-194**; until it lands the
         conversion fails loudly at build-model rather than emitting a broken
         Model.
   NO  → step 4

4. FAIL — the identifier cannot be resolved. Omit and log: skip the formula
   entirely (do not emit a partial or placeholder formula) and record it in the
   Formula Translation Log's skipped/omitted output with the reason
   `UNRESOLVED: table_alias.name`. This matches the SKILL.md and both
   to-/from-direction untranslatable policies (PT1) — never emit a placeholder
   comment in generated TML.
```

**Cross-table resolution:** when `table_alias` in the metric expression differs
from the metric's own table, the reference crosses a relationship. The column
reference still uses the standard `[TABLE_ID::col_name]` format — ThoughtSpot
resolves cross-table references through the model's join graph. No special syntax
is needed, but the join between the two tables must exist in `model_tables[].joins[]`.

---

## Double Aggregation (Metric-on-Metric)

When a metric's expression references another metric (resolved at step 3 of the
Identifier Resolution Algorithm), the outer metric aggregates an already-aggregated
value. ThoughtSpot requires the inner metric to be wrapped in `group_aggregate`
(or a `group_*` shorthand) to produce a per-group value that the outer metric
can then aggregate.

**Step 1 — Find the relationship:** identify the relationship connecting the inner
metric's table to the outer metric's table. The grouping key is the primary key
column on the parent (TO) side of that relationship.

**Step 2 — Build the formula:** use a `group_*` shorthand function when one exists
for the inner metric's aggregation:

| Inner metric aggregation | Shorthand function |
|---|---|
| `COUNT(col)` | `group_count` |
| `SUM(col)` | `group_sum` |
| `AVG(col)` | `group_average` |
| `COUNT(DISTINCT col)` | `group_unique_count` |
| `MIN(col)` | `group_min` |
| `MAX(col)` | `group_max` |

Shorthand syntax: `group_<agg>([inner_table::measure_col], [outer_table::group_key])`

When no shorthand exists (complex inner expression), use the full form:
```
group_aggregate(<inner_agg_formula>, {[outer_table::group_key]}, query_filters())
```

The filter argument is always `query_filters()` — this ensures user-applied runtime
filters propagate into the inner aggregation. Do NOT use `{}` (empty filter).

**Worked example:**

Semantic view metrics:
```sql
-- Inner: count of locations per company
PAYROLL_LOCATIONS.PAYROLL_LOCATION_ID as COUNT(payroll.NUMBER_OF_LOCATIONS)
-- Outer: average locations across companies (references inner metric)
PAYROLL_LOCATIONS.NUMBER_OF_LOCATIONS USING LOCATIONS_TO_COMPANIES as AVG(payroll.AVERAGE_LOCATIONS_PER_COMPANY)
```

Relationship: `LOCATIONS_TO_COMPANIES as PAYROLL_LOCATIONS(PAYROLL_COMPANY_ID) references PAYROLL_COMPANIES(PAYROLL_COMPANY_ID)`

Resolution:
- Outer metric `AVERAGE_LOCATIONS_PER_COMPANY` references `NUMBER_OF_LOCATIONS`
- `NUMBER_OF_LOCATIONS` resolves to a metric (step 3) → double aggregation
- Inner aggregation is `COUNT` → use `group_count` shorthand
- Grouping key = `PAYROLL_COMPANIES.PAYROLL_COMPANY_ID` (PK on the TO side)

ThoughtSpot formula:
```yaml
formulas:
- id: formula_Average Locations Per Company
  name: "Average Locations Per Company"
  expr: "average ( group_count ( [PAYROLL_LOCATIONS::PAYROLL_LOCATION_ID] , [PAYROLL_COMPANIES::PAYROLL_COMPANY_ID] ) )"
  properties:
    column_type: MEASURE
```

**Window metrics referencing metrics (GAP-13):** when a cumulative or moving-window
metric references another metric, the same resolution applies — resolve the inner
metric reference, wrap it in the appropriate `group_*` function, then apply the
window function (`cumulative_sum`, `moving_average`, etc.) on top. The inner
`group_*` call is inlined as the argument to the window function rather than
being split into a separate formula.

**Report line requirement:** every double-aggregation formula must appear in the
Formula Translation Log with a 🔄 marker prefix to flag it for review. Double
aggregations are semantically fragile — the grouping key and relationship
direction must be verified against the semantic view's intent.

---

## Display Name, Synonyms, and Description Resolution

The Snowflake Semantic View DDL has three optional metadata clauses on each dimension
and metric. Map them to ThoughtSpot as follows:

| SV DDL | ThoughtSpot field |
|---|---|
| `with synonyms=('Display Name','Alt 1','Alt 2',...)` | First value → column `name`. Remaining values → `properties.synonyms` (with `properties.synonym_type: USER_DEFINED`). |
| `comment='...'` (on a dimension or metric) | column `description` |
| `comment='...'` (on a table in the `tables (...)` block) | TS Table TML `table.description` |
| Top-level `comment='...'` (after the metrics block) | Model TML `model.description` |

**Display-name precedence:**
1. **First synonym** in `with synonyms=(...)` if present
2. Else: title-cased DIM_NAME / METRIC_NAME (e.g., `STOCK_ON_HAND` → `Stock On Hand`)

**Synonyms placement — CRITICAL:** synonyms in TS Model and Table TML go under
**`properties.synonyms`**, NOT at the column root. Top-level `synonyms:` is silently
dropped on import. Always emit `properties.synonym_type: USER_DEFINED` alongside.

```yaml
# CORRECT
- name: "Customer Name"
  column_id: "DM_CUSTOMER::COMPANY_NAME"
  description: "Full company name of the customer"
  properties:
    column_type: ATTRIBUTE
    synonyms:
    - "Client"
    - "Account"
    - "Company Name"
    synonym_type: USER_DEFINED

# WRONG — synonyms at root are silently dropped
- name: "Customer Name"
  column_id: "DM_CUSTOMER::COMPANY_NAME"
  synonyms: ["Client", "Account"]   # ← lost on import
  properties:
    column_type: ATTRIBUTE
```

**Table-level `comment='...'` mapping:** when the SV `tables (...)` block has a comment
on a base table, push it onto the corresponding ThoughtSpot Table TML as
`table.description`. This is a separate import (Table TML, with `--no-create-new` to
update in place) — do this before importing the model.

**Per-column `comment='...'`** maps to model column `description`. ThoughtSpot model
TML allows `description` at column root.

---

## Snowflake Type → ThoughtSpot Type

Used in Scenario B when creating Table TML objects.

The `data_type` field in ThoughtSpot TML `db_column_properties` uses these values
(**not** SQL type names — the API rejects `BIGINT`, `INTEGER`, etc.):

| Snowflake type | ThoughtSpot `data_type` in TML |
|---|---|
| `TEXT`, `VARCHAR`, `CHAR`, `STRING` | `VARCHAR` |
| `NUMBER`, `DECIMAL`, `INT`, `INTEGER`, `BIGINT` (scale=0) | `INT64` |
| `FLOAT`, `DOUBLE`, `REAL`, `NUMBER` (scale>0) | `DOUBLE` |
| `BOOLEAN` | `BOOL`  *(Snowflake connections — `ts tables create` rejects `BOOLEAN`)* |
| `DATE` | `DATE` |
| `DATETIME`, `TIMESTAMP_NTZ`, `TIMESTAMP_LTZ`, `TIMESTAMP_TZ` | `DATE_TIME` |
| `VARIANT`, `OBJECT`, `ARRAY` | `VARCHAR` *(flag for review)* |

**Important:** Use `INT64` not `BIGINT` — ThoughtSpot will return
`DataType BIGINT does not match CDW DataType` if you use SQL type names.
When in doubt about NUMBER scale, use `INT64`; ThoughtSpot validates against
the actual CDW column type and will report a mismatch if wrong.

> **Snowflake connection note:** `ts tables create` validates `data_type` against the
> live CDW column type. For Snowflake `BOOLEAN` columns, use `BOOL` — not `BOOLEAN`,
> `INT64`, or `VARCHAR`. Any other value returns:
> `Data type BOOLEAN is not valid for column having name {col} and db_column_name {col}.`

---

## ThoughtSpot TML Construction

For Table TML and Model TML field references, templates, self-validation checklists,
and common import errors, see the platform-agnostic schema references:

- **[../../schemas/thoughtspot-table-tml.md](../../schemas/thoughtspot-table-tml.md)** — Table TML structure, connection reference, data types, GUID patterns, import errors
- **[../../schemas/thoughtspot-model-tml.md](../../schemas/thoughtspot-model-tml.md)** — Model TML structure, join scenarios, formula visibility, self-validation checklist
- **[../../schemas/thoughtspot-formula-patterns.md](../../schemas/thoughtspot-formula-patterns.md)** — ThoughtSpot formula syntax, function categories, LOD/window/semi-additive patterns, YAML encoding

**Snowflake-specific note:** do NOT search for a connection GUID — use the connection
name the user provides. `ts` commands take the connection's display name, never a GUID
(`.claude/rules/ts-cli.md`, "ts-cli output conventions").

---

## Fact Table Identification

The fact table is the table that never appears on the `TO` side of any relationship.

Algorithm:
1. Collect all `TO_TABLE` values from the relationships block.
2. The table alias(es) not in that set are the fact-side tables.
3. If multiple fact-side tables exist (bridge/junction pattern), include each without
   a `referencing_join` and note that cross-table joins must be defined manually.

---

## Join Direction

Joins flow FROM the table with the foreign key TO the table with the primary key.
This matches the semantic view relationship direction:
`REL_NAME as FROM_TABLE(FK) references TO_TABLE(PK)`.

For Scenario A:
- `referencing_join` is a field inside a `joins[]` entry on the FROM/FK table's
  `model_tables` entry. It names the join defined in the FROM table's ThoughtSpot
  Table TML (`joins_with[].name` where `destination.name` = TO table name).

For Scenario B / inline joins:
- The `joins[]` array lives on the FROM table's `model_tables` entry.
- Each entry has `with`, `on`, `type`, `cardinality` (no `referencing_join`).
- `with` points to the TO table's `id`.
- **`on` uses ThoughtSpot formula syntax** (`[TABLE_NAME::COLUMN_NAME] = [TABLE_NAME::COLUMN_NAME]`),
  NOT SQL-style double-quoted identifiers (`"TABLE"."COL"`). The TML lexer rejects `"` as
  an invalid character in this context.

---

## Range Joins → ThoughtSpot

### Detection

In Step 4, detect range joins by two tokens in the DDL:

1. **Table constraint:** `constraint <NAME> distinct range between <START> and <END> exclusive`
   on a table entry in `tables()`, after `unique()`. Extract: constraint name, start column, end column.

2. **Relationship BETWEEN reference:** `references TABLE(between <START> and <END> exclusive)`
   instead of the normal `references TABLE(COL)`. The BETWEEN clause references the
   constraint columns on the target table.

### Translation

Map to a ThoughtSpot Model inline join with a range predicate in the `on` expression.
The `exclusive` keyword means half-open interval: `>=` on start, `<` on end.

| SV DDL | TS Model TML |
|---|---|
| `REL as FROM(COL) references TO(between START and END exclusive)` | `joins: [{with: TO, 'on': '[FROM::COL] >= [TO::START] and [FROM::COL] < [TO::END]', type: LEFT_OUTER, cardinality: MANY_TO_ONE}]` |

### ASOF Joins

ASOF joins use `ASOF COL` instead of `between ... exclusive`:

| SV DDL | TS Model TML |
|---|---|
| `REL as FROM(COL1, COL2) references TO(COL1, ASOF COL2)` | `joins: [{with: TO, 'on': '[FROM::COL1] = [TO::COL1] and [FROM::COL2] >= [TO::COL2]', type: LEFT_OUTER, cardinality: MANY_TO_ONE}]` |

The ASOF keyword means "the most recent value where FROM.COL2 >= TO.COL2".

> **The TML on the right does NOT reproduce that meaning, and this mapping is a known
> defect.** `ASOF` *selects* the most recent qualifying row; a bare `>=` only *filters*, and
> matches every row at or before the probe value. The two agree **only when the right table
> holds a single qualifying row per key** — which is exactly the case `ASOF` does not need to
> exist for. So the mapping silently moves the correctness burden from the query to the
> source data, and nothing downstream can tell which kind of data it got. Measured at 3,800
> against a true 2,100 in the 2026-09-08 round-trip fidelity study, and re-confirmed by
> direct probe on 2026-11-22 (32 correct vs 88 inflated, on a dimension with three qualifying
> rows per key). ThoughtSpot cannot express as-of semantics in a join at all. See **BL-240**:
> declining the construct loudly is preferable to emitting this. Where the SV's right table
> carries an end column, emit the **range** form above instead.

---

## Filter Labels → ThoughtSpot

### Detection

In Step 4, detect filter labels by the token `labels = (filter)` on a fact or dimension
entry. The token appears BEFORE the `as` keyword:

```sql
TABLE.NAME labels = (filter) as BOOLEAN_EXPR [comment='...']
```

### Extraction

Parse the fact/dimension as normal (name, expression, comment, synonyms) but additionally
store `is_filter: true` in the parsed output.

### Translation

Filter-labeled facts/dimensions are BOOLEAN expressions. Default: create as a boolean
formula column (matches SV semantics — available for ad-hoc use, not auto-applied).

```yaml
formulas:
- id: formula_Is Senior
  name: Is Senior
  expr: "if ( [EMPLOYEES::SALARY] >= 90000 ) then true else false"

columns:
- name: Is Senior
  formula_id: formula_Is Senior
  description: "Boolean filter: true when salary at or above senior threshold"
  properties:
    column_type: ATTRIBUTE
```

> `description` is a **sibling of `name`**, never a `properties` key — a Model import
> silently ignores unknown keys inside `properties`, so a description placed there
> imports with status OK and is then lost. Contrast `synonyms`, which **must** live
> under `properties`. See `thoughtspot-model-tml.md`, the `columns[]` field table.

At the Step 10 review checkpoint, offer the user the option to also add as a model filter:

- **Column only (default)** — matches SV semantics (available for filtering, not auto-applied)
- **Model filter** — auto-applied; without `apply_on_tables` = always applied,
  with `apply_on_tables` = only when listed tables are in the search

---

## Verified Queries → NLS Feedback TML

### Detection

In Step 4, detect the `ai_verified_queries (...)` block after the `comment=` clause.
Each verified query has this format in GET_DDL output:

```sql
QUERY_NAME AS (
    QUESTION 'natural language question'
    [VERIFIED_AT unix_epoch_seconds]
    [ONBOARDING_QUESTION TRUE|FALSE]
    [VERIFIED_BY '(PURPOSE = contact)']
    SQL 'SELECT ... using semantic view logical table/column names'
)
```

### Extraction

Parse each verified query into:
- `name`: the QUERY_NAME identifier
- `question`: the QUESTION string
- `sql`: the SQL string (uses SV logical names, not physical)
- `verified_at`: optional Unix timestamp
- `onboarding`: optional boolean

### SQL-to-Search-Token Translation

The SQL in verified queries uses SV logical names. Map each element to ThoughtSpot
search tokens using the column name mapping from Steps 8/9:

```sql
-- SV SQL:
SELECT COMPANIES.COMPANY_NAME, COUNT(EMPLOYEES.EMPLOYEE_ID) AS HEADCOUNT
FROM EMPLOYEES JOIN COMPANIES ON ... GROUP BY COMPANIES.COMPANY_NAME

-- TS search_tokens:
"count [Employee Id] [Company Name]"
```

Rules:
1. `COUNT(col)` → `count [Col Display Name]`; `SUM(col)` → `sum [Col]`; `AVG(col)` → `avg [Col]`
2. Non-aggregate SELECT columns → dimension tokens: `[Col Display Name]`
3. `WHERE col = 'val'` → `[Col] = 'val'`
4. Column names use the TS Model display names (from column mapping in Steps 8/9)

### Emission

After successful Model import (Step 12), generate NLS Feedback TML:

```yaml
guid: "{model_guid}"
nls_feedback:
  feedback:
  - id: "1"
    type: REFERENCE_QUESTION
    access: GLOBAL
    feedback_phrase: "How many employees does each company have?"
    search_tokens: "count [Employee Id] [Company Name]"
    rating: UPVOTE
    display_mode: UNDEFINED
    chart_type: KPI
```

Import with: `ts tml import --policy ALL_OR_NONE --profile {profile}`

### Limitations

- Complex SQL (subqueries, CTEs, CASE, window functions) cannot be faithfully converted
  to search tokens. Log these as "manual review needed" in the report.
- Column name resolution depends on the Model import succeeding first.

---

## SQL-Query Logical Table → ThoughtSpot SQL View TML

### Detection

GA 2026-06-26 ("SQL queries as logical tables"): a `tables (...)` entry may define a
logical table by a SQL query instead of a physical `database.schema.table` reference:

```sql
ALIAS as (SELECT ... FROM ...) [primary key (COL)],
```

(YAML equivalent on the to-direction: `base_table.definition: "SELECT ..."` — see
snowflake-schema.md "Complete Schema".) Detect this form when a `tables()` entry's
right-hand side, after `as`, begins with `(SELECT` or `(WITH` instead of a
`DB.SCHEMA.TABLE` / `DB.SCHEMA."TABLE"` reference.

### Translation

Unlike the ambiguous Databricks `source:` SELECT-subquery case (which offers a D/T/M/S
choice because the Metric View YAML doesn't declare intent — see
`ts-databricks/ts-from-databricks-rules.md`), a Snowflake SQL-query logical table
declares its SQL-backed nature explicitly in the semantic view definition — **no user
decision is needed**. Map directly to a ThoughtSpot **SQL View TML** (`sql_view:` — see
[thoughtspot-sql-view-tml.md](../../schemas/thoughtspot-sql-view-tml.md)):

- Create a `sql_view` TML with `sql_query:` set to the `SELECT ...` text verbatim
  (referencing the same connection as the rest of the model) and `sql_view_columns:`
  derived from the query's output columns.
- The Model's `model_tables[]` entry for `ALIAS` then points at this SQL View instead
  of a physical Table TML — same join/column-reference handling as any other
  `model_tables[]` entry.

This rule is distinct from "View-Backed Sources" below, which covers **named**
Snowflake views (`DB.SCHEMA.VIEW_NAME` with no `primary key`) — those map straight to a
physical Table TML pointing at the view. This rule covers **inline** SQL-query tables
with no named database object at all.

**Note:** this is the from-direction parse only. The to-snowflake-sv converter emitting
a ThoughtSpot `sql_view` back out as `base_table.definition:` is a separate, deferred
concern — see BL-031 and ts-snowflake-properties.md "Partial Migrations — SQL Views".

---

## View-Backed Sources

Snowflake views referenced in the `tables()` block (entries with no `primary key`
declaration) are handled identically to physical tables. ThoughtSpot Table objects can
point to views — the connection's table browser shows both. No special handling needed.

Flag in the report: "Source: Snowflake view (no primary key declared)".

---

## Column ID Construction

The `column_id` format is: `{TABLE_NAME}::{col_name}`

- `TABLE_NAME` = the `name:` from the corresponding `model_tables[]` entry (exact case — copy verbatim)
- `col_name` = the column name from the **ThoughtSpot Table TML** — export and read the Table TML; do not assume it matches the semantic view left-hand side

**Do not use** the semantic view dimension aliases (left side of `TABLE_REF.VIEW_COL`) as the `col_name`. Some Snowflake views rename columns internally.

Example:
```
Semantic view dimension:    SUPERHERO.SUPERHERO_NAME as superhero.SUPERHERO_NAME
ThoughtSpot Table TML col:  SUPERHERO_NAME
model_tables name:          SUPERHERO
Correct column_id:          SUPERHERO::SUPERHERO_NAME
```

---

## TML Import Behaviours (Verified 2026-07-10, SE cluster)

Runtime behaviours observed during `ts tml import` that affect formula translation
and model creation. These are ThoughtSpot platform behaviours, not Snowflake-specific.

### Two-pass import required

Formulas that reference `[TABLE::COL]` notation fail during **initial model creation**
(`ts tml import` without `--no-create-new`) with "Search did not find ... in your data
or metadata."

The same formulas succeed when **updating an existing model** (`--no-create-new` with
`guid:` at the document root).

**Required workflow:**
1. First import: model structure only (model_tables, columns, joins) — NO formulas
2. Record the returned GUID from the import response
3. Second import: full model TML including formulas, with `guid: "<GUID>"` at root
   and `--no-create-new` flag

**Cause:** The formula parser validates column references against committed table
bindings. On initial CREATE, the bindings don't exist yet at validation time.

### `if()` parentheses mandatory

All conditions in `if ... then ... else` must be wrapped in parentheses for TML import:

| Syntax | Result |
|---|---|
| `if ( [T::COL] = 'x' ) then 1 else 0` | ✓ PASS |
| `if [T::COL] = 'x' then 1 else 0` | ✗ FAIL |
| `if ( [T::BOOL] ) then 1 else 0` | ✓ PASS |
| `if [T::BOOL] then 1 else 0` | ✗ FAIL |
| `if ( [T::BOOL] and [T::COL] != 'x' ) then 1 else 0` | ✓ PASS |
| `if ( [T::BOOL] ) and [T::COL] != 'x' then 1 else 0` | ✗ FAIL (and must be inside parens) |
| `if ( [T::DATE_COL] != null ) then 1 else 0` | ✓ PASS |

This applies regardless of column data type (BOOL, VARCHAR, DATE, INT).

### BOOL columns in formula functions

BOOL-typed columns are fully supported in formula functions:

| Function | Example | Result |
|---|---|---|
| `count_if` | `count_if ( [T::BOOL_COL] , [T::PK] )` | ✓ PASS |
| `sum_if` | `sum_if ( [T::BOOL_COL] , [T::MEASURE] )` | ✓ PASS |
| `if()` with parens | `sum ( if ( [T::BOOL_COL] ) then 1 else 0 )` | ✓ PASS |
| `if` without parens | `sum ( if [T::BOOL_COL] then 1 else 0 )` | ✗ FAIL |

### Validated formula patterns (TML import compilation)

All of the following compile successfully via `ts tml import --no-create-new`:

```
# Simple aggregates
count ( [T::COL] )
sum ( [T::COL] )

# Conditional aggregates
count_if ( [T::BOOL_COL] , [T::PK] )
sum_if ( [T::BOOL_COL] , [T::MEASURE] )
sum ( if ( [T::VARCHAR] = 'value' ) then 1 else 0 )
average ( if ( [T::VARCHAR] = 'value' ) then 1 else 0 )
average ( if ( [T::BOOL] and [T::VARCHAR] != 'value' ) then 1 else 0 )
sum ( if ( [T::DATE] != null ) then 1 else 0 )

# Math
safe_divide ( sum ( [T::COL1] ) , count ( [T::COL2] ) )

# Distinct
unique count ( [T::COL] )

# LOD / Group
group_sum ( [T::COL] , [T::DIM] )
group_aggregate ( sum ( [T::COL] ) , query_groups ( ) - { [T::DIM] } , query_filters ( ) )

# Window — simple column
cumulative_sum ( [T::COL] , [T::ORDER_COL] )

# Window — with group_aggregate bridge
moving_sum ( group_aggregate ( sum ( [T::COL] ) , { [T::PK] } , query_filters ( ) ) , 2 , 0 , [T::ORDER_COL] )
moving_sum ( group_aggregate ( count_if ( [T::BOOL] , [T::PK] ) , { [T::PK] } , query_filters ( ) ) , 2 , 0 , [T::ORDER_COL] )
# offsets: start = rows preceding, end = rows following; ( -1 , 0 ) is rejected at query time
```
