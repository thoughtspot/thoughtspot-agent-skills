# Coverage Matrix: ThoughtSpot Model → Databricks Metric View

What the `ts-convert-to-databricks-mv` skill maps and what it does not.
Use this as the canonical limitations reference.

**Implemented by `ts databricks build-mv`** (`tools/ts-cli/ts_cli/databricks/mv_emit.py`,
`mv_emit_sql.py`, `mv_emit_window.py`, `mv_build_view.py`). This is a deterministic
CLI emitter, not an agentic pipeline — every row below is a rule the code applies,
not a step the model works through by hand. Cross-check against
[ts-databricks-formula-translation.md](../../../shared/mappings/ts-databricks/ts-databricks-formula-translation.md)
for the full bidirectional translation reference.

---

## Mapped Constructs

### Structure, Joins, and Multi-Fact Splitting

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 1 | Model `description` | Top-level `comment:` | |
| 2 | `model_tables[]` fact + dimension structure | Nested `joins:` (v1.1 star schema) | `build_joins` walks breadth-first from the source table |
| 3 | Join `on:` (inline equality or comparison, `AND`-joined conjuncts) | Dot-path condition in the nested join's `on:` | `_translate_join_on` routes through the general `emit_sql` expression emitter, so `=`/`!=`/`<`/`<=`/`>`/`>=` conjuncts joined with `AND` all translate — not just equality |
| 4 | Join `using:` (column list) | Dot-path equality generated from the shared column names | |
| 5 | `referencing_join` | Resolved via the source table's `joins_with[]` `on:` clause | Falls back to `joins[]` defensively; raises if not found |
| 6 | Join `cardinality:` | `MANY_TO_ONE` / `ONE_TO_ONE` / unset → `rely: { at_most_one_match: true }`; `ONE_TO_MANY` / `MANY_TO_MANY` → `cardinality: one_to_many` | Never both keys on one join (BL-174). `rely:` works on every Runtime while `cardinality:` is 18.1+ only, and `many_to_one` is the MV's own default — so emitting `cardinality: many_to_one` beside `rely:` (the behaviour until v1.4.0) raised the DDL's Runtime floor for nothing. `ONE_TO_MANY` conversely must **not** carry `rely:`, which asserts the opposite of what the model declares |
| 7 | Multi-fact models | One independent MV per detected fact table | `detect_fact_tables` — join-root tables carrying ≥1 MEASURE column |
| 66 | Join `type:` (`INNER` / `LEFT_OUTER` / `RIGHT_OUTER` / `OUTER`) | Dropped — no MV join-type field | Databricks fixes star-schema joins as `LEFT OUTER` ([Joins in metric views](https://docs.databricks.com/aws/en/business-semantics/metric-views/joins)), so a `LEFT_OUTER` model join is lossless; an `INNER`/`RIGHT_OUTER`/`OUTER` one is **not** reproducible and its row-retention semantics change in the MV |

### Columns and Column Metadata

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 8 | `ATTRIBUTE` column, physical (non-date) | `dimensions[]` — bare dot-path `expr` | |
| 9 | `ATTRIBUTE` column, physical (date/timestamp) | `dimensions[]` — same as non-date | No separate `time_dimensions` in the MV schema |
| 10 | `MEASURE` column with `properties.aggregation` | `measures[]` — `expr: AGG(dot-path)` | Default aggregation `SUM` when unset |
| 11 | `MEASURE` column, `aggregation: COUNT_DISTINCT` | `measures[]` — `expr: COUNT(DISTINCT dot-path)` | |
| 12 | `column.description` | `comment:` | Column ROOT, not `properties.description` — a Model import silently ignores unknown keys under `properties:` (I15/BL-232). The sibling to-Snowflake matrix row 14 says the same. |
| 13 | `properties.synonyms[]` | `synonyms:` list | |
| 14 | `properties.currency_type.iso_code` | `format: {type: currency, currency_code: ...}` | |
| 15 | `ai_context` | **NOT MAPPED** | See Unmapped L2 |
| 16 | Data type `VARCHAR` | `string` | `ts_type_to_dbx` (`mv_tml.py`) |
| 17 | Data type `INT64` | `bigint` | |
| 18 | Data type `DOUBLE` | `double` | |
| 19 | Data type `BOOL` | `boolean` | |
| 20 | Data type `DATE` | `date` | |
| 21 | Data type `DATETIME` | `timestamp` | |

### Aggregate Functions

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 22 | `sum(x)` | `SUM(x)` | |
| 23 | `count(x)` | `COUNT(x)` | |
| 24 | `count(1)` | `COUNT(*)` | Recognized as the `count(1)`-shaped call, not a generic literal count |
| 25 | `unique count(x)` | `COUNT(DISTINCT x)` | Tokenized as a two-word identifier (space, not underscore) |
| 26 | `average(x)` / `avg(x)` | `AVG(x)` | |
| 27 | `min(x)` / `max(x)` | `MIN(x)` / `MAX(x)` | |
| 28 | `stddev(x)` | `STDDEV(x)` | |
| 29 | `variance(x)` | `VARIANCE(x)` | |

### Conditional Aggregates (`*_if` family)

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 30 | `sum_if(cond, x)` / `count_if` / `average_if` / `min_if` / `max_if` / `stddev_if` / `variance_if` | `AGG(x) FILTER (WHERE cond)` | |
| 31 | `unique_count_if(cond, x)` | `COUNT(DISTINCT x) FILTER (WHERE cond)` | |

### Scalar and Logic Functions

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 32 | `safe_divide(a, b)` | `CASE WHEN b = 0 THEN 0 ELSE a / NULLIF(b, 0) END` | ThoughtSpot's own compiled form, exact on every NULL / zero input (BL-366, ts-cli 0.167.0; was `COALESCE(a / NULLIF(b, 0), 0)`, 0 on a NULL operand). Numerator and divisor each re-parenthesized when not self-delimiting — a binop, a `sql_*_op` pass-through (raw SQL), or an `isnull`/`in`/`between` predicate (the pass-through case was a silent wrong answer before 2026-10-07: `x + y / NULLIF(b, 0)`); the divisor's text is reused verbatim in both places. The same bracketing now applies to every operand an emitter places beside an operator (binop children, unary minus, `round`'s value and non-literal increment, `IS NULL`/`IN`/`BETWEEN` operands) |
| 33 | `if_null(x, d)` / `ifnull(x, d)` | `COALESCE(x, d)` | |
| 34 | `zero_if_null(x)` | `COALESCE(x, 0)` | |
| 35 | `null_if_zero(x)` | `NULLIF(x, 0)` | not a ThoughtSpot function (rejected at import 2026-10-06, BL-344) — only reachable from hand-written TML; the from-Databricks direction now emits `if ( x = 0 ) then null else x` |
| 36 | `isnull(x)` | `x IS NULL` | |
| 37 | `[x] = null` / `[x] != null` | `x IS NULL` / `x IS NOT NULL` | Binop null-comparison special case, not the `isnull()` call form |
| 38 | `if (cond) then a else b` | `CASE WHEN cond THEN a ELSE b END` | |
| 39 | `if(cond, a, b)` (function form) | `CASE WHEN cond THEN a ELSE b END` | |
| 40 | `in(x, a, b, c)` | `x IN (a, b, c)` | |
| 41 | `between(x, lo, hi)` | `x BETWEEN lo AND hi` | |
| 42 | `concat` / `greatest` / `least` / `abs` / `length` / `strlen` | `CONCAT` / `GREATEST` / `LEAST` / `ABS` / `LENGTH` / `LENGTH` | Direct rename, same arg order |
| 42b | `round(x, inc)` | `ROUND(x, d)` for a literal power-of-ten `inc` (`0.01` → `2`, `1` → `0`, `100` → `-2`); other literal → `(inc * ROUND(x / inc))`; non-literal → `(inc * ROUND(x / NULLIF(inc, 0)))` | ThoughtSpot's 2nd arg is a rounding increment, not a digit count (BL-331, live-probed 2026-10-06). `round(x, 0)` is NULL in ThoughtSpot and is refused as untranslatable |
| 42a | `sql_string_op ( "UPPER({0})" / "LOWER({0})" / "TRIM({0})" , x )` | `UPPER` / `LOWER` / `TRIM` | Pass-through unwrap — **this is the only path these three arrive by.** None of `upper`, `lower` or `trim` is a native ThoughtSpot function (`upper`/`lower` verified 2026-06-13; `trim` verified 2026-07-29 on se-thoughtspot, BL-170), so no valid TS model can present them as bare calls. The bare-name entries still in `mv_emit_sql.py`'s `SCALAR_FN_MAP` are unreachable dead code, not a mapping. |

### Level of Detail (LOD)

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 43 | `group_aggregate(agg(x), {dims}, query_filters())` | Dimension — `expr: AGG(x) OVER (PARTITION BY dims)` | LOD results are always dimensions, never measures |
| 44 | `group_sum` / `group_count` / `group_average` / `group_max` / `group_min` `(x, dim)` | Dimension — `expr: AGG(x) OVER (PARTITION BY dim)` | Two-arg shorthand forms |
| 45 | `group_unique_count(x, dim)` | Dimension — `expr: COUNT(DISTINCT x) OVER (PARTITION BY dim)` | |
| 46 | `group_aggregate(..., query_groups())` (query-group modifier) | **Unmapped** — raises | See Unmapped L6 |

### Window Measures — Moving / Rolling

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 47 | `moving_sum`/`moving_average(m, N, -1, d)` | `window: [{order: d, range: trailing N day, semiadditive: last}]` | Default/exclusive anchor |
| 48 | `moving_sum`/`moving_average(m, N-1, 0, d)` | `window: [{order: d, range: trailing N day inclusive, semiadditive: last}]` | Anchor row included |
| 49 | `moving_sum`/`moving_average(m, -1, N, d)` | `window: [{order: d, range: leading N day, semiadditive: last}]` | Default/exclusive anchor |
| 50 | `moving_sum`/`moving_average(m, 0, N-1, d)` | `window: [{order: d, range: leading N day inclusive, semiadditive: last}]` | Anchor row included |
| 51 | Any other `(start, end)` pair | **Unmapped — manual review** | `_moving_range` raises `UntranslatableError` rather than guess; a non-positive derived N is also rejected |

### Window Measures — Cumulative and Semi-Additive

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 52 | `cumulative_sum`/`cumulative_average(m, d)` | `window: [{order: d, range: cumulative, semiadditive: last}]` | |
| 53 | `last_value(agg(m), query_groups(), {d})` | `window: [{order: d, semiadditive: last, range: current}]` | True semi-additive (snapshot metric) |
| 54 | `first_value(agg(m), query_groups(), {d})` | `window: [{order: d, semiadditive: first, range: current}]` | |
| 55 | `sum_if`/other `*_if(diff_months([d], today()) = N, [m])` | `window: [{order: month_dim, range: current, offset: N month, semiadditive: last}]` | **Lossy approximation** — see Unmapped L3 |
| 56 | `*_if(diff_quarters([d], today()) = N, [m])` | Same, offset in 3-month units | Same lossy-approximation caveat |
| 57 | `*_if(diff_years(...) = N, [m])` | **Unmapped** — raises | `diff_years` is not in `_PERIOD_OFFSET_GRAIN`; only `diff_months`/`diff_quarters` are recognized |

### Cross-Measure / Cross-Dimension References

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 58 | `[measure_name]` referenced inside another measure's formula | `MEASURE(measure_name)` | Resolved from this MV's own column classification (`make_ref_resolver`). If the *outer* formula (e.g. a ratio of two such refs) is itself already an aggregate expression (as when both operands resolve to `MEASURE()`/`ANY_VALUE()`), left as-is; otherwise wrapped in the column's own declared aggregation — see row 65 (fixed 2026-07-18, Task 18 Finding 1; previously an unmapped limitation, L10) |
| 59 | `[lod_dimension]` referenced inside a measure's formula | `ANY_VALUE(lod_dimension)` | |
| 60 | A sibling formula's `MEASURE()`/`ANY_VALUE()` ref where the referenced column itself failed emission | Cascade-removed from `dimensions[]`/`measures[]`, logged in `skipped[]` | Runs to a fixed point (transitive chain); does **not** scan the top-level `filter:` string — see Unmapped L4 |

### Row Filters

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 61 | Boolean-shaped formula (`ATTRIBUTE`, top-level comparison/`and`/`or`/`not`/`in`/`between`) | MV top-level `filter:` (multiple filters `AND`-joined, each parenthesized) | Emits a warning asking the user to confirm the routing |
| 62 | `ATTRIBUTE` formula whose *name* contains "filter" but is not boolean-shaped | Routed to `dimensions[]` instead of `filter:` | Never silently dropped — always logged as a warning |

### SQL Pass-Through

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 63 | `sql_string_op`/`sql_int_op`/`sql_double_op`/`sql_bool_op`/`sql_date_op`/`sql_date_time_op` with no bound arguments (`sql_double_op ( "PI()" )`) | The template SQL, emitted as written | The names are thoughtspot-formula-patterns.md's, pinned by a test (`sql_str_op`, `sql_number_op`, `sql_datetime_op` were accepted before ts-cli 0.230.1; none is in the documented catalogue, and `sql_number_op` was rejected live, BL-335). Raises if the first argument is not a string literal |
| 64 | `{n}`-template form (`sql_string_op ( "UPPER({0})" , [T::region] )`, any number of bound arguments), the form the from-converters write (PT2) | The template with each `{n}` replaced by argument `n`'s SQL (a column as its MV path, a literal as Databricks reads it, any non-atomic argument bracketed, a unary one included — build-mv's own rule) | ts-cli 0.230.1 (audit 2026-12-03, 9.1; was "not implemented — raises"). Raises on a brace inside a quoted SQL literal in the template (unverified in ThoughtSpot), a non-placeholder brace, a `{01}`-style placeholder, a placeholder with no argument, or an unused argument. A pass-through in a join `on` clause is refused, naming the join. **Every emitted pass-through column also gets a `warnings[]` entry:** the template is copied verbatim, so it is exact only when the source Model's connection is Databricks (a Snowflake `DATEDIFF(hour, …)` template counts differently here) |
| 64a | `sql_*_aggregate_op(...)` | **Not translated** — raises, the measure lands in `skipped[]` | Deliberate: PT1, a from-direction rule, translates and flags these, and the Snowflake to-direction translates them as metrics; build-mv refuses them. Write the measure by hand |

### Formula Measure Aggregation Wrapping

| # | ThoughtSpot Construct | Databricks Metric View Equivalent | Notes |
|---|---|---|---|
| 65 | A formula-backed `MEASURE` column whose translated SQL contains **no aggregate anywhere** (e.g. `safe_divide([Amount], [Qty])` over two RAW physical-measure column refs, or `[Amount] * 1.1`) | Wrapped in the column's declared `aggregation` (default `SUM`) — `mv_emit_sql.wrap_measure_if_needed`, via `is_aggregate_present` (presence check: `SUM(`/`COUNT(`/`AVG(`/`MIN(`/`MAX(`/`STDDEV(`/`VARIANCE(`/`MEDIAN(`/`MEASURE(`/`ANY_VALUE(`/window `OVER` anywhere in the emitted SQL) + `wrap_in_aggregation` | **Fixed 2026-07-18** (Task 18 Finding 1, previously limitation L10) — matches ThoughtSpot's own live-confirmed `raw_measure` + SUM-at-query-time semantics. Presence-based, not "outermost AST node is a call": a cross-measure ratio whose operands resolve to `MEASURE()`/`ANY_VALUE()` (row 58) already contains an aggregate and is left unwrapped, matching the Dunder golden test's `Category Contribution Ratio`. An already-aggregated formula (e.g. `sum([Amount])`, emits `SUM(source.amount)`) is also left as-is — never double-wrapped |

---

## Unmapped Constructs (Limitations)

| # | ThoughtSpot / Input Construct | Limitation | Workaround |
|---|---|---|---|
| L1 | `sql_view`-backed table referenced by the model | `ts databricks build-mv` reads raw Table TML only — a `sql_view` entry in `--tables` crashes with a `KeyError`-shaped failure | Classify the `sql_view` at Step 4 (Simple/Complex) and choose **S (Skip)** for the deterministic path; omit it from `tables_export.json` before Step 5 |
| L2 | `ai_context` | No Metric View field carries free-text AI context | Fold relevant context into the MV's top-level `comment:` manually if needed |
| L3 | Period-offset `*_if(diff_months/diff_quarters(...) = N, [m])` | Mapped to Databricks window `offset:`, which is **row-relative** (LAG-style, shifts by N rows in the `order:` dimension), not wall-clock `today()`-anchored like the ThoughtSpot source. Exact only for a query returning one row per period at a single current-period snapshot; diverges on a multi-period trend query (e.g. a MoM/YoY growth-% column spanning several months) | None at the automated layer — review any period-over-period measure manually against a multi-period query before relying on it; the "moving_sum LAG idiom" is the closer-fidelity from-direction reference form |
| L4 | A dangling `MEASURE()`/`ANY_VALUE()` reference inside the MV's `filter:` string | The dangling-reference cascade (row 60 above) only scans `dimensions[]`/`measures[]` expressions, not the combined `filter:` string | Rare in practice — an MV `filter:` is a row-level `WHERE`, where `MEASURE()`/`ANY_VALUE()` are not valid anyway, so a boolean filter formula referencing a cross-measure/LOD ref would already be a modeling error upstream |
| L5 | *(retired — the `{n}`-template pass-through form is implemented since ts-cli 0.230.1; see row 64)* | — | — |
| L6 | `group_aggregate(...)` with a `query_groups()` third argument | Cannot be expressed as a dimension window function — no Databricks analogue for the query-group-aware LOD variant | Omit or rewrite as `query_filters()`-based `group_aggregate` if the query-group semantics aren't load-bearing |
| L7 | Worksheet input | `ts databricks build-mv` reads Model TML (`model_tables[]`/`columns[]`) only — a Worksheet's `worksheet_columns[]` shape is not understood | Convert/promote the Worksheet to a Model in ThoughtSpot first, then re-run against the Model GUID |
| L8 | A fact table whose *only* measures are condition-first formulas (e.g. a lone `sum_if(diff_months(...), [FACT::v])` with no physical `MEASURE` column) | `detect_fact_tables`'s attribution walk can resolve such a formula to the *condition's* table rather than the fact, under-detecting the fact | Pass `--source-table` explicitly to `build-mv` rather than relying on auto-detection |
| L9 | An LOD `{}` partition column, or a window measure's sort/order `[date]` argument, that is itself an expression rather than a direct `[TABLE::COLUMN]` reference (e.g. `group_aggregate(sum(x), {upper([Region])}, query_filters())`, or `moving_sum([m], 7, -1, [Some Derived Date Formula])`) | `_lod_partition_cols` (LOD) and `_raw_date_dim` (moving/cumulative/semi-additive windows) both require a direct column node in that argument position — an expression raises `UntranslatableError` | Reference the underlying physical/model date or dimension column directly in the LOD set or window sort argument, rather than a derived formula |
| L11 | `rank(...)` | `_WINDOW_MEASURE_FNS` classifies it as a window-measure formula, but `emit_window_measure` has no dispatch branch for `rank` — falls through to `raise UntranslatableError(f"{fn!r} is not a supported window measure function")` | Fails loud — lands in `skipped[]`, not silently dropped or mis-mapped; rewrite as a supported window/LOD shape (or a plain aggregate), or omit the column |

### Notes on limitations

**L1, L2, L6, L9, L11** are structural — no automated fallback exists today. They
are logged in `skipped[]`/the Unmapped Report at build time rather than silently
dropped.

**L3** is the most consequential limitation in the codified emit path — it produces
a plausible-looking but numerically wrong Metric View for any period-over-period
measure queried across more than one period. See
`references/open-items.md` #3 for the full write-up and the Task 18 live-fidelity
gate that exercises it.

**L7** is a scope boundary, not a defect — the skill's frontmatter and Step 0
plan both document that Model TML (not Worksheet TML) is the supported input shape.
(L5, the `{n}`-template pass-through form, was implemented in ts-cli 0.230.1.)

**L4 and L8** are edge cases with a documented, fail-loud workaround (`--source-table`
for L8; L4 is benign because a `filter:` string can never validly contain a
`MEASURE()`/`ANY_VALUE()` reference in the first place).

**Former L10** (formula-backed `MEASURE` with no aggregate anywhere in its translated
SQL, e.g. `safe_divide([Amount], [Qty])` over two RAW physical measures) was a
live-verified emitter bug (Task 18, `docs/audit/2026-07-18-dbx-to-fidelity-matrix.md`
Finding 1) that produced a hard `CREATE VIEW` failure (`MISSING_AGGREGATION`) for the
whole MV. **Fixed 2026-07-18** — see Mapped row 65 and `references/open-items.md` #9;
no longer a limitation.
