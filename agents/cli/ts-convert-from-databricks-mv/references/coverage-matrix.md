# Coverage Matrix: Databricks Metric View → ThoughtSpot Model

What the `ts-convert-from-databricks-mv` skill maps and what it does not.
Use this as the canonical limitations reference.

---

## Mapped Constructs

### Source Types

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 1 | `source: catalog.schema.table` (table FQN) | Table TML (`db_table`, `db`, `schema` decomposed from FQN) | |
| 2 | `source: (SELECT ...)` (subquery) | SQL View TML (`sql_view:`) + Model on top | User chooses: create DBX VIEW, create TS SQL View, map to existing, or skip |
| 3 | `source: catalog.schema.another_mv` (MV-on-MV) | **Fail loud** | User must convert the upstream MV first or flatten in Databricks |

### Version and Metadata

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 4 | `version: 0.1` / `version: 1.1` | Drives parsing path | Not stored in ThoughtSpot |
| 5 | Top-level `comment:` (v1.1) | `model.description` | |
| 6 | `display_name` on dimensions/measures (v1.1) | Column `name` | |
| 7 | `comment` on dimensions/measures (v1.1) | Column `description` | |
| 8 | `synonyms` on dimensions/measures (v1.1) | `properties.synonyms` + `synonym_type: USER_DEFINED` | |
| 9 | `fields:` (GA alias for `dimensions:`) | Same mapping as `dimensions:` | `fields:` checked first, `dimensions:` fallback |
| 78 | `name:` on dimensions/measures — the MV's queryable identifier | Discarded whenever `display_name` is present; the column carries the display name only | ThoughtSpot columns have a single identity field, so the reverse leg regenerates the identifier from the display name (`sold_year` + `display_name: Year` → `year`). Round-trips cleanly **only** when no `display_name` is set (the title-case ↔ snake-case pair is invertible). With no `display_name`, a `name` cased by its author (upper and lower case letters, no underscore: `SKU Type`, `Is eBook`) is used as written; a snake_case, all-lower or all-upper `name` is title-cased (`order_month` → `Order Month`, `REVENUE` → `Revenue`) (ts-cli 0.227.2, BL-631). Lossless preservation needs a stash — see BL-166. |
| 79 | `format: {type: currency, currency_code: USD}` on a **measure** | `properties.currency_type.iso_code` | Written as of ts-cli v0.127.0 (BL-174). `type: percentage`, `decimal_places`, and a `format:` on a `fields:`/`dimensions:` entry are **not** mapped — `currency_type` is a measure property (`thoughtspot-model-tml.md`, *`columns[]` fields*) and percentage formatting has no ThoughtSpot equivalent; those cases are tolerated and dropped (see limitation L12). |

### Joins and Multi-Source

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 10 | `joins:` (nested hierarchy) | One Table TML per source; `model.joins[]` from parent→child | |
| 11 | `joins[].on` (join expression) | `joins[].on` expression as-is | |
| 12 | `joins[].using: [COL, ...]` | `[A::COL] = [B::COL]` (AND-joined for multiple columns) | |
| 13 | `joins[].cardinality` / `joins[].rely` | `joins[].cardinality` (`MANY_TO_ONE` / `ONE_TO_MANY`) | Parsed, precedence applied, **written to TML on every join** — including one whose source declared only the runtime-agnostic `rely: {at_most_one_match: true}` hint, or neither. ThoughtSpot **requires** the field on an inline join: omitting it fails with "both  type and cardinality should be defined" (live-probed 2026-07-31, `import_policy: VALIDATE_ONLY`), so BL-174's original "omit it" remedy is not available. The round-trip cost it was filed for is closed on the **to**-direction instead: as of ts-cli v0.127.0 the reverse leg maps `MANY_TO_ONE` back to `rely:` and writes **no** MV `cardinality:` key, so a round trip keeps the MV's Databricks Runtime floor at 17.3+ rather than raising it to 18.1+. |
| 77 | Join **type** — not an MV field; Databricks fixes star-schema joins as `LEFT OUTER` | `joins[].type: LEFT_OUTER` | Emitted on every join (including nested ones) as of ts-cli v0.127.0 (BL-174). Was `INNER`, which **dropped** every fact row whose FK is NULL or matches no dimension row — the Metric View keeps those rows, so measures read *lower* in ThoughtSpot than in Databricks on the same data. Source: *"In a star schema, the `source` is the fact table and joins with one or more dimension tables using a `LEFT OUTER JOIN`"* ([Joins in metric views](https://docs.databricks.com/aws/en/business-semantics/metric-views/joins), re-confirmed 2026-07-31); `LEFT_OUTER` accepted live on a Model inline join the same day. |

### Dimensions

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 14 | Direct column reference (`expr: col_name`) | `columns[]` with `column_type: ATTRIBUTE` | |
| 15 | Computed expression (`expr: DATE_TRUNC(...)`) | `formulas[]` entry + `columns[]` with `formula_id` | |
| 16 | Window function / LOD (`AGG() OVER (PARTITION BY ...)`) | `group_aggregate(agg([col]), {[dim]}, query_filters())` | Always 3 args; live-verified 2026-07-09 |

### Measures — Simple Aggregates

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 17 | `SUM(col)` | `columns[]` with `column_type: MEASURE`, `aggregation: SUM` | |
| 18 | `AVG(col)` / `MIN(col)` / `MAX(col)` | `columns[]` with matching `aggregation` | |
| 19 | `COUNT(col)` | `columns[]` with `aggregation: COUNT` | |
| 20 | `COUNT(*)` | Formula: `count ( 1 )` | |
| 21 | `COUNT(DISTINCT col)` | Formula: `unique count ( [T::col] )` | Never `COUNT_DISTINCT` aggregation (silently overridden to ATTRIBUTE on a non-numeric column — I5) |
| 22 | `STDDEV(col)` / `VARIANCE(col)` | `columns[]` with matching `aggregation` | |

### Measures — Complex Expressions

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 23 | Ratio expressions (`SUM(x) / NULLIF(SUM(y), 0)`) | `sum ( [x] ) / sum ( [y] )` formula | **Fixed ts-cli 0.163.0 (BL-357, BL-180):** it was collapsed to `safe_divide`, which is 0 on a zero divisor where the source is NULL. ThoughtSpot's `/` compiles to `x / NULLIF(y, 0.0)`, so plain division is exact (M2 `dbx-agg-013` MATCH, 2026-10-07). `COALESCE(… / NULLIF(…, 0), 0)` → `ifnull ( safe_divide ( … ) , 0 )` — see #67 |
| 88 | Standalone `NULLIF(x, 0)` (not a divisor) | `( if ( x = 0 ) then null else x )` | ThoughtSpot has no `nullif` or `null_if_zero` (rejected at import 2026-10-06, BL-339 / BL-344); parenthesised so it composes |
| 89 | `NULLIF(a, b)`, `b` not 0 | — raises `UntranslatableError` | No mapping rowed for Databricks yet; the Snowflake translator's `( if ( a = b ) then null else a )` would apply |
| 24 | Nested NULLIF in ratios (e.g. eCPC vs budget) | Nested plain divisions | Each `NULLIF(…, 0)` divisor becomes plain `/` (BL-357) |
| 25 | `COALESCE(x, 0)` | `( if ( [x] != null ) then [x] else 0 )` | bracketed since ts-cli 0.225.1 (BL-632); n-ary since ts-cli 0.163.0 (BL-362); `NVL` / `IFNULL` / `zeroifnull` → `ifnull` (#68) |
| 26 | Cross-measure references (`MEASURE(name)` / `ANY_VALUE(dim)`) | **Inlined** — full expression substituted via dependency DAG. `ANY_VALUE(dim)` and `MEASURE(dim)` only of a dimension whose value is constant per group (an LOD dimension, or one computed from LOD dimensions and literals alone); of any other dimension refused (L19) | A **display-name** formula ref fails on first import (I9); an id ref (`[formula_<Title>]`, row 103) does not. A `first_value`/`last_value` left inside arithmetic by inlining is wrapped in `sum ( … )` (BL-637) |
| 27 | Duplicate `column_id` (same column as ATTRIBUTE + MEASURE) | Measure converted to formula | Avoids unique column_id import error |

### Measures — Conditional Aggregates

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 28 | `AGG(expr) FILTER (WHERE cond)` | `sum_if(cond, [col])` / `count_if` / `average_if` etc. | Native `*_if` conditional aggregate |
| 29 | `COUNT(DISTINCT col) FILTER (WHERE cond)` | `unique_count_if(cond, [col])` | |

### Measures — Windowed

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 30 | `window:` with `range: trailing N day` (exclusive, default) | `moving_sum([m], N, -1, [date])` | Anchor excluded; live-verified 2026-07-09 |
| 31 | `window:` with `range: trailing N day inclusive` | `moving_sum([m], N-1, 0, [date])` | Anchor included; live-verified 2026-07-09 |
| 32 | `window:` with `range: leading N day` (exclusive, default) | `moving_sum([m], -1, N, [date])` | Live-verified 2026-07-09 |
| 33 | `window:` with `range: leading N day inclusive` | `moving_sum([m], 0, N-1, [date])` | Live-verified 2026-07-09 |
| 34 | `window:` with `range: cumulative` | `cumulative_sum([m], [date])` | Also `cumulative_average`, `_min`, `_max`; live-verified 2026-07-09 |
| 35 | `window:` with `range: all` | `group_aggregate(sum([m]), {partition dims}, query_filters())` | Unbounded partition window; `column_type: ATTRIBUTE`; live-verified 2026-07-09 |
| 36 | `window:` with `range: current` (period filter, no offset) | `sum([m])` at the query grain | Flow metrics; live-verified 2026-07-09 |
| 37 | `window:` with `range: current` + `offset: -N` — **skipped by default since ts-cli v0.151.0 (BL-322); `--allow-row-lag` only** | `moving_sum([m], N, -N, [date])` | Row-relative LAG(N) idiom; live-verified at month grain N=1 and N=12 (2026-09-28) |
| 80 | `window:` `order: <raw date>` + `range: current` + `offset: -N day` (or `-N week`) — **`--allow-row-lag` only (BL-322)** | `moving_sum([m], N, -N, [date])` (7N for weeks) | **BL-315**, ts-cli v0.149.0: before, the raw-date branch returned `last_value(…)` with the offset silently dropped, so a prior-year measure returned the current value. Live-verified at N=364 (2026-09-28). A month/quarter/year offset at day grain is refused (not a fixed row count) |
| 81 | **`--allow-row-lag` only (BL-322):** `window:` `order:` a week or date-shifted truncation (e.g. Friday week `DATE_ADD(DATE_TRUNC('WEEK', DATE_ADD(dt, 3)), -3)`) + `offset:` | `moving_sum([m], N, -N, [formula_<Dim>])` | Ordered by the dimension's own formula (emitted with the same `formula_id` build-model stamps, so a renamed formula fails lint rather than importing wrong) — ordering by `[dt]` forces daily grain and returns NULL. `-364 day` at week grain = 52 rows; live-verified 2026-09-28 (BL-316). Only `range: current` is supported over a derived order dimension |
| 82 | `window:` on a ratio / multi-aggregate `expr` (`SUM(a) / NULLIF(SUM(b), 0)`) | Every aggregate wrapped: `moving_sum ( a … ) / moving_sum ( b … )` (plain division since BL-357) | Same for `cumulative_*` and trailing ranges; for `last_value`/`first_value` over two or more aggregates each call is also wrapped in `sum ( … )`, which ThoughtSpot requires for arithmetic over them (BL-637; the wrapped form was live-verified for inlined measures, `( sum ( first_value … ) + sum ( last_value … ) ) / 2`, not for this window form). Live-verified for the LAG at day/week/month grain, 2026-09-28 (BL-316) |
| 83 | `window:` on `AGG(x) FILTER (WHERE c)` | `moving_sum ( if ( c ) then [x] else null , … )` | FILTER-equivalent; live-verified 2026-09-28 (BL-316) |
| 38 | Semi-additive (`window:` with raw date order, no range) | `last_value(sum([m]), query_groups(), {[date]})` / `first_value(...)` | Live-verified 2026-07-09 |

### Measures — Budget / Forecast constructs (BL-316, ts-cli v0.149.0)

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 84 | Whole-table scalar subquery over the MV's own source: `(SELECT MAX(dt) FROM <source> WHERE c)` | `group_aggregate ( max ( if ( c ) then [dt] else null ) , { } , { } )` | Blind to the query's grouping and **search** filters, like the subquery; valid inside `sum_if` conditions. **Not** blind to model-level filters — on an MV with a global `filter:` (mirrored into the model) the value would be computed over filtered rows, where Databricks' subquery reads the unfiltered source, so that case is **refused** (skipped with the reason). A qualified/correlated reference inside the subquery is not lifted. Inside a windowed measure a `MAX` of the window's own order date column is emitted as `add_days ( today ( ) , -1 )` with a `cap_assumption` annotation (ThoughtSpot cannot nest `group_aggregate` in `moving_sum`) — exact only while the source is loaded through yesterday; `MAX` of any other column is refused. Only `SUM/COUNT/AVG/MIN/MAX` over the MV's own FQN with an optional `WHERE`; everything else stays L4. Live-verified 2026-09-28 |
| 85 | `x NOT IN (a, b)` | `( [x] != a and [x] != b )` | Live-verified 2026-09-28. A `NULL` in the list is refused (SQL: never true) |
| 86 | `AGG(x) FILTER (WHERE c)` inside a larger expression (`… / NULLIF(SUM(y), 0)`) | `sum_if ( c , [x] )` per aggregate call | Used to fail "unexpected trailing token ')'" — the whole-expression split handed the tokenizer half an expression |
| 87 | `SUM(SUM(x)) OVER ()` (share of total) | `group_aggregate ( sum ( [x] ) , { } , query_filters ( ) )` | Grand total of the result rows with filters kept. Empty `OVER ()` only, and the argument must be exactly one aggregate call: SUM of SUM/COUNT, MIN of MIN, MAX of MAX (`SUM(SUM(a)/SUM(b)) OVER ()` is refused — a sum of per-group ratios has no LOD equivalent). Live-verified 2026-09-28 |

### Global Filter

| # | Metric View Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 39 | `filter:` (any boolean expression) | Boolean formula column `[MV Filter]` — users apply `[MV Filter] = true` | Always created when present; live-verified 2026-07-09 |

### SQL Expression Translation — Functions

| # | Databricks SQL | ThoughtSpot Formula | Notes |
|---|---|---|---|
| 40 | `CONCAT`, `LENGTH`, `SUBSTRING` / `SUBSTR` | `concat`, `strlen`, `substr ( s , pos - 1 , len )` | `CONCAT`/`LENGTH` direct renames. `SUBSTRING` is **not** a rename (BL-340, ts-cli 0.160.0): 1-based `pos` folded to the zero-based `substr`; a `pos` ≤ 0 or non-literal → `sql_string_op` pass-through (negative counts from the end). `TRIM`/`LTRIM`/`RTRIM` moved to #75 — not native TS functions (BL-170) |
| 41 | `CONTAINS`, `LEFT`, `RIGHT` | `contains`, `left`, `right` | `REPLACE` moved to #75 and `STARTSWITH` to #76 — not native TS functions (BL-170) |
| 75 | `TRIM`, `LTRIM`, `RTRIM`, `REPLACE` | `sql_string_op ( "TRIM({0})" / "LTRIM({0})" / "RTRIM({0})" / "REPLACE({0}, {1}, {2})" , ... )` | **None of these is a native ThoughtSpot function** — live-verified 2026-07-29, se-thoughtspot (BL-170). Scalar pass-through, CLI-translated (v0.126.1 — BL-171; all four emitted forms live-verified on se-thoughtspot 2026-07-30). **The 2-arg `TRIM(x, chars)` / `LTRIM` / `RTRIM` raise `UntranslatableError`** — the 1-slot template cannot carry the character set — so they are flagged, not silently narrowed to a 1-arg trim. |
| 76 | `STARTSWITH`, `ENDSWITH` | `strpos(s, prefix) = 1` / `substr(s, strlen(s) - strlen(sfx), strlen(sfx)) = sfx` | No native `starts_with`/`ends_with` — live-verified 2026-07-29, se-thoughtspot (BL-170); compose from native functions. Both CLI-translated in v0.126.1 (BL-171; emitted forms live-verified on se-thoughtspot 2026-07-30) — before that `mv_sql.py` emitted a bare `starts_with` and `ENDSWITH` was unmapped entirely. |
| 42 | `LPAD`, `RPAD`, `REVERSE`, `REPEAT` | `lpad`, `rpad`, `reverse`, `repeat` | |
| 43 | `LOWER(s)` / `UPPER(s)` | `sql_string_op("LOWER({0})", [col])` / `sql_string_op("UPPER({0})", [col])` | Auto-translated pass-through (v0.50.0) |
| 44 | `ABS`, `CEIL`, `FLOOR`, `MOD`, `POWER`, `SQRT` | `abs`, `ceil`, `floor`, `pow`, `sqrt`; `MOD(x, y)` over a row-level column → `sql_double_op ( "MOD({0}, {1})" , x , y )` (native `mod` rejects a DOUBLE), native `mod` over an aggregate | `FLOOR(x, s)` / `CEIL(x, s)` with a scale: #90. MOD: BL-362, ts-cli 0.163.0 |
| 44a | `ROUND(x, d)` | `round(x, 10^-d)` — `2` → `0.01`, `0` → `1`, `-2` → `100`; non-literal `d` → `sql_double_op("ROUND({0}, {1})", x, d)` | ThoughtSpot's 2nd arg is a rounding increment, not a digit count (BL-331, live-probed 2026-10-06). Non-literal `d` over an aggregate is refused (the pass-through is row-level) |
| 45 | `LN`, `LOG2`, `LOG10` | `ln`, `log2`, `log10` | |
| 46 | `GREATEST`, `LEAST` | `greatest`, `least` | |
| 47 | `YEAR`, `MONTH`, `DAY`, `HOUR`, `QUARTER` | `year`, `month_number`, `day`, `hour_of_day`, `quarter_number` | |
| 48 | `WEEKOFYEAR`, `DAYOFYEAR` | `week_number_of_year`, `day_number_of_year` | |
| 48a | `DAYOFWEEK` / `EXTRACT(DOW)`, `WEEKDAY`, `EXTRACT(DAYOFWEEK_ISO)` | `( mod ( day_number_of_week ( d ) , 7 ) + 1 )`, `( day_number_of_week ( d ) - 1 )`, `day_number_of_week ( d )` | Databricks 1 = Sunday / 0 = Monday / 1 = Monday; ThoughtSpot fixed 1 = Monday (live-probed 2026-10-06). Was a plain rename to `day_number_of_week` — wrong on every day (BL-334, fixed v0.156.2) |
| 49 | `MINUTE(ts)` / `SECOND(ts)` | `sql_int_op("MINUTE({0})", [col])` / `sql_int_op("SECOND({0})", [col])` | Auto-translated pass-through (v0.50.0) |
| 50 | `DATE_FORMAT(d, 'fmt')` | `sql_string_op("DATE_FORMAT({0}, 'fmt')", [col])` | Format literal baked into SQL template (v0.50.0) |
| 51 | `DATE_ADD(d, n)` / `ADD_MONTHS(d, n)` | `add_days ( date ( d ) , n )`, `add_months ( date ( d ) , n )`; no `date ( )` around a date-only call (`today`, `start_of_*`, …) | Databricks returns a DATE (a TIMESTAMP is cast to DATE first); ThoughtSpot's `add_days` / `add_months` compile to `CAST(d as TIMESTAMP) + n * INTERVAL` and keep the time of day (M2 `dbx-date-006/007`), so `d` is cut to a date: the converter has no column types. **Fixed in task 8b (fix round 1):** a TIMESTAMP kept its time of day. The 3-argument `DATE_ADD(unit, n, d)` is refused (L18) |
| 52 | `DATE_TRUNC('day'/'week'/'month'/'quarter'/'year', d)` | `date`, `start_of_week`, `start_of_month`, `start_of_quarter`, `start_of_year` | |
| 53 | `DATE_TRUNC('hour'/'minute'/'second', ts)` | `sql_date_time_op("DATE_TRUNC('UNIT', {0})", [col])` | Sub-day pass-through (v0.49.0) |
| 54 | `EXTRACT(YEAR/MONTH/DAY/HOUR FROM d)` | `year`, `month_number`, `day`, `hour_of_day` | |
| 55 | `DATEDIFF(end, start)` | `diff_days(end, start)` | 2-arg form is a date-only day count and keeps its order — TS takes the later date first (BL-336) |
| 56 | `DATEDIFF(unit, s, e)` — any 3-arg unit, `DAY` included | `sql_int_op ( "DATEDIFF(MONTH, {0}, {1})" , s , e )` | Exact pass-through since ts-cli 0.160.0 (BL-345): the 3-arg form counts **complete** units (Jan 31 → Feb 1 = 0 months; on TIMESTAMPs, whole 86400 s days), every `diff_*` counts boundaries. `DAY` between two columns known to be DATE stays `diff_days(e, s)`; the converter has no column types, so in practice it always passes through. Over an aggregate: NEEDS_REVIEW. Unit-tested only — no Databricks oracle yet |
| 57 | `MONTHS_BETWEEN(a, b[, roundOff])` | `sql_double_op ( "months_between({0}, {1})" , a , b )` | Same order (BL-336). Exact pass-through since ts-cli 0.160.0 (BL-342) — it was `diff_months`, a boundary count, while `months_between` is fractional with 8-digit rounding and a month-end rule. Over an aggregate: NEEDS_REVIEW |
| 58 | `LOCATE(sub, s)` | `strpos(s, sub)` | Arg order reversed |
| 59 | `TO_DATE('literal', 'format')` | `to_date('literal', 'format')` | Raw string args — no date-literal wrapping |

### SQL Expression Translation — Constructs

| # | Databricks SQL | ThoughtSpot Formula | Notes |
|---|---|---|---|
| 60 | `CASE WHEN cond THEN val ELSE val END` | `( if (cond) then val else val )` | Multi-branch → nested `if` (v0.49.0); bracketed since ts-cli 0.225.1 (BL-632) |
| 61 | `IF(cond, then_val, else_val)` | `( if (cond) then then_val else else_val )` | (v0.49.0); bracketed since ts-cli 0.225.1 (BL-632) |
| 62 | `CAST(expr AS type)` | `INT`/`SMALLINT`/`TINYINT` → `to_integer` (32-bit, truncates); `BIGINT`/`LONG` → `sql_int_op ( "CAST({0} AS BIGINT)" , x )`, sign-split `floor`/`ceil` over an aggregate; `DECIMAL(p,s)` → `sql_double_op ( "CAST({0} AS DECIMAL(p,s))" , x )` (`s > 0`; `round ( x , 10^-s )` over an aggregate) or `sql_int_op` (`s = 0`, also bare `DECIMAL` = `DECIMAL(10,0)`); `DATE` → `to_date`, or nothing over a translated `start_of_*`/`to_date`; `TIMESTAMP`/`TIMESTAMP_NTZ` refused (L15); `STRING`/`VARCHAR(n)`/`TEXT`/`CHAR` over a column → `sql_string_op ( "CAST({0} AS <type as written>)" , [T::x] )`, over a string literal or `NULL` unchanged, over anything else refused (ts-cli 0.227.2, BL-633; aggregates and number literals since task 8b, L16); numeric widening types unwrapped | **Fixed ts-cli 0.163.0 (BL-359):** `BIGINT` was `to_integer`, 32-bit on Databricks (1e12 → 2147483647, M2 `dbx-round-009`); `DECIMAL` was unwrapped, but it rounds half up (`CAST(2.5 AS DECIMAL)` = 3). `DECIMAL(p,0)` over an aggregate is refused |
| 63 | `x IS NULL` / `x IS NOT NULL` | `isnull([x])` / `not ( isnull([x]) )` | |
| 64 | `x IN (a, b, c)` | `( [x] = a or [x] = b or [x] = c )` | |
| 65 | `x BETWEEN lo AND hi` | `[x] >= lo and [x] <= hi` | |
| 66 | `NOT expr` | `not ( expr )` or `[col] = false` for boolean columns | |
| 67 | `NULLIF(x, 0)` / `nullifzero(x)` in a denominator; `COALESCE`/`IFNULL`/`NVL`/`zeroifnull` around it | `x / y`; with a zero default `ifnull ( safe_divide ( x , y ) , 0 )`; another default `ifnull ( x / y , d )` | **Fixed ts-cli 0.163.0 (BL-357):** both shapes were `safe_divide`, wrong on the side it does not share (zero divisor: NULL vs 0; NULL operand: 0 vs NULL). M2 `dbx-arith-005`, `-012`, `dbx-fix-001..004`, `-020`, `-021` MATCH. User decision 2026-10-07: zero only when the source asks for zero |
| 102 | The compiled `safe_divide` form `CASE WHEN y = 0 THEN 0 ELSE x / NULLIF(y, 0) END` (also `IF` / `IFF`, or the ELSE written `x / y`) — what `ts-convert-to-databricks-mv` emits for `safe_divide` | `safe_divide ( x , y )` | **BL-374, ts-cli 0.173.0:** it was `if ( y = 0 ) then 0 else x / y` — the same value, but the idiom was lost on a TS → Databricks → TS round trip. Exact on the NULL / zero grid ("safe_divide Pattern" in the mapping doc). `y` must be the same expression in the condition and the divisor; any other shape keeps the literal reading. M2 `dbx-fix-032`/`033` |
| 103 | A dimension or measure expression naming another **dimension** by its `name` (`QUARTER(order_month)`, `` `Channel Group` = 'Online' ``) | `[formula_<Title>]` for a computed/LOD dimension, its column for a direct one | Databricks scope, live-probed 2026-11-27 (DBSQL 2026.35): only `name` is an identifier; a dimension sees earlier dimensions, which shadow same-named source columns; a measure sees every dimension; `filter:` reads source columns. **ts-cli 0.228.1** also covers a direct dimension that only names another (`status_code: status` → `[formula_Status]`) and a simple aggregate or `COUNT(DISTINCT)` over a dimension (`SUM(amount_usd)` → `sum ( [formula_Amount Usd] )`). A name matching a dimension the converter **skipped**, or one `parse-mv` dropped as unsupported, is refused rather than read as the column. an aggregate over a **partitioned LOD** dimension (directly or through a dimension built on it) is skipped when the nearest enclosing aggregate is `SUM`/`AVG`/`COUNT`/`MEDIAN`/`STDDEV`/`VARIANCE` or a running/moving sum or average; `MIN`, `MAX` and `COUNT(DISTINCT)`, with or without `FILTER`, translate: Databricks adds the per-row window value, ThoughtSpot one value per group. **A use in a `FILTER (WHERE …)` or `CASE WHEN` condition** is classified by the aggregate around it the same way, and an additive one translates only when that aggregate also reads a column of the MV's source table that is not one of that LOD's own partition keys, outside any LOD, scalar subquery or string literal, directly or through a dimension (`SUM(amount) FILTER (WHERE region_total > 100)`); a joined table's column does not count, and for a running or moving aggregate only its value argument is read, never the window's sort column. Such a measure carries a `pending_verification` annotation. A literal counted or summed under such a condition is skipped, windowed or not: `COUNT(1)`, `COUNT(*)` or `SUM(5)` `FILTER (WHERE region_total > 100)`, and `SUM`/`COUNT`/`AVG(CASE WHEN region_total > 100 THEN 1 …)`. Its only column input is the LOD, so ThoughtSpot would count groups where Databricks counts rows (ts-cli 0.230.3, BL-676). Both the row-level reading and the group count are the converter's inference, not a live probe (BL-699). A measure that uses a partitioned LOD is skipped when a name in its formula, or in a dimension formula it reads, holds `[` or `]` (`Amount [USD]`, `` `price [usd]` ``): how ThoughtSpot escapes a bracket inside a reference is unverified, so the check cannot read it (BL-699). A name holding a lone `]` followed by a quote, a parenthesis or another reference (`` `p]'x` ``, `Owner]'s flag`) is not yet caught and still passes as on main (BL-699 item 6). **Not yet (BL-629):** a window `order:` dimension that names (or aliases) an earlier dimension still orders by the source column; LOD and scalar-subquery argument positions keep the source-column reading. |
| 104 | A window `order:` dimension `TO_DATE(CAST(<int key> AS STRING), 'yyyyMMdd' \| 'yyyyMM')` | Ordered by the key: `first_value ( sum ( [m] ) , query_groups ( ) , { [T::KEY] } )` | **Fixed ts-cli 0.227.1 (BL-634).** `range: current` without an offset only; other ranges are refused (a date interval cannot be counted on the key). Live-verified 2026-11-26 |
| 105 | A whole-table dimension `AGG(expr) OVER ()` | `group_aggregate ( agg ( expr ) , { } , { } )` | **Fixed ts-cli 0.227.1 (BL-635):** was refused by `parse-mv`. Live-verified 2026-11-26 |
| 106 | A dimension comparing a row to an `OVER ()` dimension (`period = latest_period`) | `sql_bool_op ( "{0} = (SELECT MAX(…) FROM <source> WHERE <MV filter>)" , [period] )` | **ts-cli 0.227.1 (BL-638):** the `group_aggregate` comparison gives wrong numbers. One comparison, `MAX`/`MIN`, source columns of a three-part source; a computed dimension reading it in another form is skipped. A measure naming it gets a `pending_verification` note |
| 68 | `COALESCE(x, default)`, `NVL`, `IFNULL`, `NVL2`, `zeroifnull`, `nullifzero` | `( if ( x != null ) then x else d )` (n-ary; bracketed since ts-cli 0.225.1, BL-632); `ifnull ( x , d )`; `( if ( a != null ) then b else c )`; `ifnull ( x , 0 )`; `( if ( x = 0 ) then null else x )` | BL-362, ts-cli 0.163.0 (M2 `dbx-cond-003/004/006/007/008`, `dbx-fix-019`) |
| 90 | `FLOOR(x, s)` / `CEIL(x, s)` / `CEILING(x, s)`, literal scale | `( floor ( x * 10^s + 0.000000001 ) / 10^s )`, `( ceil ( x * 10^s - 0.000000001 ) / 10^s )`; negative `s`: `( floor ( x / 10^-s + 0.000000001 ) * 10^-s )` | **Fixed ts-cli 0.163.0 (BL-361):** the scale was kept on one-argument `floor`/`ceil` and rejected at import. Nudged because Databricks floors a DOUBLE in DECIMAL (`floor(0.29D, 2)` = 0.29); the first `round ( … , 1e-9 )` snap overshot on-step values (`CEIL(3.0, 1)` → 3.1, #578 review). Non-literal or \|s\| > 15 scale refused (M2 `dbx-round-006/007`, `dbx-fix-008/009`, grid `dbx-fix-024..030`) |
| 91 | `x DIV y` | `( if ( x / y >= 0 ) then floor ( x / y ) else ceil ( x / y ) )` | **Fixed ts-cli 0.163.0 (BL-360):** `DIV` was read as a column. Truncation toward zero, INT64, exact while \|x\| < 2^53; a zero divisor is NULL. Any identifier after an operand with no operator is now refused (M2 `dbx-arith-007`, `dbx-fix-005/006`) |
| 92 | `x % y` | as `MOD` (#44), folded at `*`/`/` precedence | BL-362 (M2 `dbx-arith-009`, `dbx-fix-007`, `dbx-fix-023`, `dbxn-002`) |
| 93 | `a \|\| b \|\| c` | `concat ( a , b , c )` | NULL-propagating in both; a chain mixed with other operators is refused; Text operands only (BL-362, M2 `dbx-str-013`, `dbx-fix-015`) |
| 94 | `x [NOT] LIKE / ILIKE / RLIKE 'p'` | `sql_bool_op ( "{0} LIKE 'p'" , x )` | The warehouse's own operator — `LIKE` stays case-sensitive (no BL-333 divergence). Literal pattern only; `ESCAPE` refused (BL-362, M2 `dbx-str-006/007/008`, `dbx-fix-014`) |
| 95 | `try_divide(x, y)` | `( x / y )` | NULL on a zero divisor, as ThoughtSpot `/` (BL-362, M2 `dbx-arith-004`, `dbx-agg-011`) |
| 96 | `INSTR`, `concat_ws`, `bround`, `to_date(column)` | `sql_int_op` / `sql_string_op` / `sql_double_op` / `sql_date_op` pass-throughs | Row-level only; `concat_ws` skips NULLs, `INSTR` is case-sensitive, `bround` is HALF_EVEN — none has a native form (BL-362, M2 `dbx-str-010/012`, `dbx-round-005`, `dbx-ts-010`, `dbx-fix-018`) |
| 97 | `trunc(d, fmt)`, `last_day(d)` | `start_of_year` / `start_of_quarter` / `start_of_month`, `sql_date_op` for `WEEK`; `add_days ( add_months ( start_of_month ( d ) , 1 ) , -1 )` | BL-362 (M2 `dbx-date-009/015`, `dbx-fix-016/017`). The `start_of_*` forms follow the Model's calendar — they assume the default Gregorian calendar; a fiscal Model calendar shifts them |
| 98 | Non-ANSI semantics of ThoughtSpot's Databricks queries | Platform behaviour, documented | **BL-358 (documented 2026-10-07):** ThoughtSpot's queries over a Databricks connection run non-ANSI — BIGINT overflow wraps, an out-of-range cast clamps, a bad string cast and a zero divisor give NULL — where an ANSI source raises. No formula form avoids it. `ts formula translate` flags it; the MV converter has no trap channel, so check measures with BIGINT arithmetic near the limits |
| 99 | A string literal holding a quote (`O'Brien`) — `'O\'Brien'` | `"O'Brien"` — ThoughtSpot's double-quoted literal; a backslash is doubled; both quote kinds → `concat` of the two forms | **Fixed ts-cli 0.165.0 (BL-365):** the literal was copied as `'O''Brien'`, which ThoughtSpot reads as two quotes — a silent wrong answer (live 2026-10-07, probe record §7). `formula_text.ts_string_literal`. Databricks reads `'O''Brien'` as two adjacent literals (`OBrien`, live 2026-10-07), and the translator now does too; `\'`, `\\`, `\"` decode, any other escape is refused. A quote-bearing literal in a `sql_*_op` or `LIKE` template is bound, not inlined (M2 `dbx-quote-001..007`) |
| 100 | `a * b / c` | `( a * b ) / c` | **Fixed ts-cli 0.165.0 (BL-365):** ThoughtSpot reads `a * b / c` as `a * ( b / c )`, and a division of two integers is fixed-point at scale 6 in Snowflake (`[n] * 4 / 3` = 3.999999). Every product under a division is bracketed (`formula_text.ts_finalize_formula`). Over Databricks the inner division is DOUBLE, so the old form lost nothing there (M2 `dbx-prec-001..003` matched before and after) |
| 101 | `SIN` / `COS` / `TAN` / `ASIN` / `ACOS` / `ATAN` / `COT` / `ATAN2` / `PI` / `DEGREES` / `RADIANS` | as the Snowflake converter's row 52 | **New ts-cli 0.165.0 (BL-364):** radians on both sides. Was refused. M2 `dbx-trig-001..007` |

### Operational Capabilities

| # | Capability | Notes |
|---|---|---|
| 69 | Scenario A — existing ThoughtSpot Table objects | Reuses GUIDs and column names from exported Table TML |
| 70 | Scenario B — new Table objects from Databricks schema | Creates Table TML from connection introspection |
| 71 | Spotter enablement | `model.properties.spotter_config.is_spotter_enabled` (user confirms, create path). An update never changes it, in any mode (row 107) |
| 72 | File-only mode | Generates TML files without importing — for manual import |
| 73 | MV version routing (v0.1 / v1.1) | Automatic — `fields:` aliasing, `display_name`/`comment`/`synonyms` extraction |
| 74 | `materialization:` block | Parsed and passed through; not mapped to TML |
| 107 | Update mode: resync into an existing Model | Merged, not rebuilt: `ts semantic merge` under master mode a, b (default) or c, then `ts tml import --no-create-new`, then `ts semantic record` (Steps 3.5, 10U, 11, 11b). ThoughtSpot edits to properties Databricks does not supply are kept in modes b and c. The Spotter setting is never changed, in any mode. Rules: [update-mode.md](update-mode.md). Offline only so far; the live round trip is open item #2 |

---

## Unmapped Constructs (Limitations)

| # | Metric View Construct | Limitation | Workaround |
|---|---|---|---|
| L1 | `source:` as another metric view (MV-on-MV chaining) | Not supported — cannot resolve the upstream MV's schema | Convert the upstream MV first, or flatten the chain in Databricks |
| L2 | Multi-MV merge into single model | Deferred (open-items #1) — when a multi-table TS model was split into multiple MVs during to-direction conversion, the from-direction does not yet support merging them back | Convert each MV individually; manually combine models in ThoughtSpot |
| L3 | `parameters:` block (GA 18.2+) | Parsed but not translated — auto-translation deferred | Manually add parameters to the ThoughtSpot model after conversion |
| L4 | Subquery in a dimension/measure `expr` (not the `source:`) — any shape other than row #84's whole-table scalar | Untranslatable — logged in Unmapped Report | Rewrite as a Databricks VIEW or pre-compute in the source table |
| L5 | `NOT BETWEEN` (`NOT IN` is mapped — row #85; `NOT LIKE` since ts-cli 0.163.0 — row #94) | No documented ThoughtSpot mapping | Rewrite using positive logic (manual range check) |
| L6 | `DISTINCT` under non-COUNT aggregates (`SUM(DISTINCT x)`) | No ThoughtSpot mapping | Pre-deduplicate in the source table or use a Databricks VIEW |
| L8 | Window measures with non-daily order dimension | Emitted with a sparse-data-risk warning (BL-098) | Valid but may diverge from Databricks on gapped data — TS uses row-positional frames, Databricks uses date-interval frames |
| L9 | `window:` `offset` with quarter/year grain, or week grain with a `-N week` offset | Deferred extrapolation of the live-verified LAG (month N=1/N=12, day N=364, week via `-364 day`; C8) | Verify results manually |
| L14 | Period comparison — `window:` `range: current` + `offset:` (prior year, prior month) | **Not translated by default (BL-322).** The MV counts calendar periods; ThoughtSpot `moving_sum` counts query rows and cannot see the query grain. Exact only at the window's own grain with no gaps; at a coarser grain it returns NULL, at a finer grain a plausible wrong number (py_monthly by date = the value N days back), with a gap a silently shifted period — measured against Databricks 2026-09-28 | Build a date-shifted join (fact role-played on `date + offset`, shared date dimension) — design pending, BL-322. Or `--allow-row-lag` and restrict the measure to its own grain in its description and Spotter instructions |
| L13 | A LAG (`range: current` + `offset:`) under a query **date filter** that excludes the prior period | Returns NULL — ThoughtSpot's `moving_sum` reads only rows that survive the filter; Databricks' window reaches outside it. Live-verified 2026-09-28 | Keep the prior period inside the query's date range |
| L10 | `AGG(DISTINCT col) FILTER (WHERE cond)` for non-COUNT aggregates | No ThoughtSpot mapping for `sum_distinct_if` etc. | Pre-aggregate in the source or split into filtered view + distinct aggregate |
| L11 | Column classification in Table TML on the **file-only** path (Steps 8A/8B, `create: true`) | `build_table_tml` defaults every numeric column to `MEASURE` + `aggregation: SUM`, so surrogate keys — and any numeric column the MV itself declares a **dimension** — arrive as summable measures. The Model TML overrides the classification correctly, so this is not a round-trip loss, but the underlying ThoughtSpot Tables offer e.g. "Sum of Ss Sold Date Sk" | `build_table_tml` already accepts per-column `column_type` / `aggregation` overrides; the SKILL's `tables.json` spec documents only `{name, dbx_type}`, so no documented run passes them. Pass the overrides by hand, or fix the columns in ThoughtSpot after import. See BL-176. |
| L12 | `format:` other than a **currency on a measure** — i.e. `type: percentage`, `decimal_places`, or any `format:` on a `fields:`/`dimensions:` entry | Tolerated and dropped, **silently** — nothing reports it in `build-model`'s diagnostics (BL-196). `properties.currency_type` is a MEASURE property taking one of `iso_code`/`column`/`is_browser` (`thoughtspot-model-tml.md`, *`columns[]` fields*) — it has no place for a decimal-place count and no percentage form, and an ATTRIBUTE's currency formatting would need `format_pattern`, which is not auto-emitted (`ts-databricks-properties.md`, *MV fields with no TS equivalent* → the `format:` row) | Set the display format on the ThoughtSpot column after import. The currency measure case (row #79) is converted automatically |
| L15 | `CAST(x AS TIMESTAMP)` / `TIMESTAMP_NTZ` | **Refused** (`UntranslatableError`, listed in `skipped[]`). ThoughtSpot has no cast to a timestamp. `TIMESTAMP` was `to_date ( x )`, a DATE function, so the time of day was lost or the import failed (task 8b, trap 11; BL-662 item 1). `CAST(x AS DATE)` is unchanged (row #62) | Drop the cast when the column is already a timestamp; otherwise cast in a Databricks view, or hand-write `sql_date_time_op ( "CAST({0} AS TIMESTAMP)" , [T::x] )` |
| L16 | `CAST(x AS STRING)` / `VARCHAR(n)` / `TEXT` / `CHAR` over an aggregate (`SUM`/`COUNT`/`AVG` of one column, `COUNT(*)`, `COUNT(DISTINCT …)`) or over a number literal | **Refused** (`UntranslatableError`, listed in `skipped[]`). It was `to_string ( x )` (the number literal was kept as the number); nothing in the repo shows `to_string` renders a number as Databricks' cast does, and it rejects a date or text value (task 8b, trap 11). A plain column still casts through the warehouse (row #62) | Cast in a Databricks view, or format the number in ThoughtSpot |
| L17 | A row-level pass-through over an aggregate, a `MEASURE()` reference, or a reference to an aggregated dimension (an LOD window, or a dimension built on one): `LOWER`/`UPPER` (row #43), `MINUTE`/`SECOND` (#49), `DATE_FORMAT` (#50), sub-day `DATE_TRUNC` (#53), `TRIM`/`REPLACE` (#75), `LIKE` (#94) | **Refused** (`UntranslatableError`, listed in `skipped[]`). It was `sql_string_op ( "UPPER({0})" , max ( x ) )`; nothing shows what ThoughtSpot does with an aggregate inside a row-level pass-through (task 8b, trap 14). Checked once over the translated formula. A dimension's formula is read with string literals, `sql_*_op` templates and `[ … ]` names blanked, so `CONCAT(REGION, ' count (all)')`, a column named `Count (Orders)` and the BL-638 latest-period flag are not aggregated dimensions (task 8b, fix round 3). Row-level use is unchanged, and a `BIGINT` or `DECIMAL(p, s>0)` cast over any of these gets the native form (row 62), as `CAST(SUM(x) AS BIGINT)` does (task 8b, fix round 1) | Apply the function to the column inside the aggregate where that means the same (`MAX(UPPER(s))`), or compute it in a Databricks view |
| L18 | `DATE_ADD(unit, n, d)` — the 3-argument (`timestampadd`) form | **Refused** (`UntranslatableError`, listed in `skipped[]`). It returns a TIMESTAMP that keeps the time of day, and the converter has no column types: only `DAY` or `MONTH` over a known DATE column has an exact form (`add_days` / `add_months`, which `ts formula translate` emits when given column types). It was `add_days ( [T::day] , 1 , [T::d] )`, the unit resolved as a column (task 8b) | Use the 2-argument `DATE_ADD(d, n)` or `ADD_MONTHS(d, n)` on a DATE column, or compute it in a Databricks view |
| L19 | `ANY_VALUE(dim)` or `MEASURE(dim)` of a dimension whose value can differ between the rows of a group: a column (`ANY_VALUE(qty)`), a computed dimension (`qty * 2`), a dimension mixing a column with an LOD dimension (`source.QTY + cat_total`, `source.AMOUNT / cat_total`, `CASE WHEN big_cat THEN source.QTY ELSE 0 END`) or the latest-period flag (`source.D = latest_d`, BL-638); alone or in an expression (`ANY_VALUE(qty) + 1`, `CAST(ANY_VALUE(qty_plus_cat) AS BIGINT)`, `SUM(x) * ANY_VALUE(amt_share)`) | **Refused** (`UntranslatableError`, listed in `skipped[]`; the reason names the function written). Databricks returns one value per group; the inlined value would be summed over the group's rows, a different number whenever a group has more than one row. Only a dimension whose value is constant per group passes: an LOD dimension (a window aggregate) or one computed from LOD dimensions and literals alone (`cat_total / 100`), so every column reference in its formula sits inside a `group_aggregate`. The formula is read with string literals, `sql_*_op` templates and `[ … ]` names blanked, so aggregate-looking text (`' count (all)'`, a column named `Count (Orders)`, the BL-638 flag's `MAX(` template) does not let a dimension through. These translated silently until task 8b, fix round 2 (a column or computed dimension) and fix round 3 (a dimension holding an LOD reference or aggregate-looking text) | Make it an LOD dimension (`MAX(x) OVER (PARTITION BY …)`), or use `MAX(x)` / `MIN(x)` if the value is the same on every row of a group |

### Notes on limitations

**String case (BL-333).** Every mapped row whose output compares a string with a literal or a text call (`=`, `!=`, `<`/`>`, and `IN`, `STARTSWITH` and `ENDSWITH`, which become those), and every `contains` or `strpos`, matches strings ignoring case in ThoughtSpot, so it can match more rows than the source does on mixed-case data. The formula is not changed; the entry carries a `string_case_approximate` annotation (the MV filter too). Advisory only. A comparison of two columns is not detected (no column types), and `LIKE` (row 94) keeps the warehouse's case-sensitive operator.

**Week start (BL-334 item 2, ts-cli 0.170.0).** Every mapped row whose output calls `start_of_week`, `day_number_of_week`, `week_number_of_*` or `diff_weeks` (`DATE_TRUNC('WEEK')`, `WEEKOFYEAR`, `DAYOFWEEK`) is built on a Monday week; Databricks `date_trunc('WEEK')` is fixed to Monday, so `start_of_week` is exact under a Monday-start Model calendar, and whether a non-default Model calendar changes these functions is unverified (the note's Databricks wording says so — no `WEEK_START` caveat). The converter emits no calendar argument (the Model's calendar is the default) and flags the assumption in a `week_start_assumption` annotation with the shared `formula_week.week_start_note`. Advisory only — the row stays mapped, the status unchanged. Whether a non-Monday Model calendar changes these functions' compiled SQL is still unprobed (BL-334 items 3–4).

**L1–L2** are structural — they reflect the single-source constraint of Metric Views
and the deferred merge capability. Not a translation gap.

**L3** is deferred automation — MV `parameters:` is a GA construct but the converter
doesn't yet generate ThoughtSpot parameters from it. Manual post-conversion step.

**L4–L7, L10** are SQL expression edge cases. Most real-world MVs don't hit these;
the two E2E exercises (B2C Outbound Fulfillment — 83 dims, 21 measures, 3 joins,
subquery source, global filter; E2E Reporting Daily — 10 dims, 82 measures, 37
ratio formulas) translated fully without hitting any of these limitations.

**L8–L9** are window-measure precision caveats — the translation is emitted but with
a warning about potential divergence on sparse or non-daily data.

**L11** is a quality gap on one documented path, not a fidelity loss — the Model TML
classifies these columns correctly, so a round trip survives it. It affects what the user
receives in the underlying Table objects. The information needed to do better is available
for free (the MV's own dimension list and every join's `on` clause name exactly which
numeric columns are keys or dimensions); see BL-176.
