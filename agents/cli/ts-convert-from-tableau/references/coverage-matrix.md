<!-- currency: tableau — 2026-11 (2026-11-08: survivor catch for functions the converter has never seen, U12–U15, and UNION as the 16th spatial function, L10 -- BL-460, ts-cli 0.211.0); 2026-07 (v0.87.0 BL-067/BL-088 Set→cohort codification + audit classification) -->

# Coverage Matrix: Tableau Workbook → ThoughtSpot Model + Liveboard

What the `ts-convert-from-tableau` skill maps and what it does not.
Use this as the canonical limitations reference.

---

## Mapped Constructs

### Structure and Schema

| # | Tableau Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 1 | Physical tables (`<relation type="table">`) | Table TML | |
| 2 | Custom SQL relations (`<relation type="text">`) | SQL View TML | Full SQL preserved in `sql_query`. A relation name is unique only within a datasource, so several datasources can each emit `Custom SQL Query`; a name contested by more than one datasource — or by a physical table — is qualified `Base (Datasource)` (`Base (Datasource N)` if that is taken), on **every** owner, so it does not depend on datasource order. Uncontested names are unchanged; physical tables are never renamed; `model_tables[]`, `column_id`, joins and formula refs follow. A table and a SQL View sharing one name *within one datasource* is not fully separable (BL-284) — Tableau does not emit that shape. GENERATE mode only: `--existing-guid` defers to the names the target model already uses and reconciles neither direction (BL-313). SCAL-339750, ts-cli v0.147.0 |
| 131 | `<[Parameters].[Name]>` token embedded in Custom SQL | Parameter default value substituted into `sql_query` + `validation_warnings` note (value now static) | Unresolvable token → `NEEDS-REVIEW` `validation_warnings` entry, left in place (never silently passed through). BL-093, ts-cli v0.85.0 |
| 3 | Joins (`<relation type="join">` — inner/left/right/full) | Model `joins[]` | `full`→`OUTER`, `left`→`LEFT_OUTER`, etc. |
| 4 | Data blending (`<datasource-relationships>`) | Merged single model with `LEFT_OUTER` joins | Same connection only — blended tables must exist in the same database connection |
| 5 | Cross-datasource formula references (blend) | Resolved within merged model | Federated ID/caption prefix stripped, re-prefixed with `TABLE::` |
| 6 | Column data types (string, integer, real, boolean, date, datetime) | VARCHAR, INT64, DOUBLE, BOOL, DATE, DATETIME | |
| 7 | `db_column_name` from `remote-name` metadata | Physical column name in table TML | v0.82.0: fixed a real leak — a caption-collision column's internal Tableau name (e.g. `LineItemId (agg_booked_monthly)`) was landing in `db_column_name` verbatim instead of the clean `remote-name`; broke join XREFs on multi-table models |
| 140 | Physical column with a Tableau caption (`[CUST_NM]` captioned `Customer Name`) | Table TML column named by its physical name (`name` = `db_column_name`); the caption is the Model column's `name` | A Model `column_id` `TABLE::X` resolves `X` against the Table column's `name`, and `build-model` builds `X` from `db_column_name`. Naming the Table column by its caption made every captioned column's `column_id` fail at import ("These column_id/formula_id values are incorrect", live-verified on a Databricks-backed workbook), and merge mode then filtered every formula that referenced one. `ts tml lint --dir` indexes both `name` and `db_column_name`, so it passed; `test_captioned_column_id_resolves_against_table_column_name` asserts the `name` match directly. Fixed ts-cli 0.225.4; Tables imported by an earlier version keep caption names and must be regenerated before a scope-4 run or Phase-2 merge over them (BL-657) |
| 142 | Two published (`sqlproxy`) datasources in one workbook, each landed as its own warehouse table | `--table-name-map` keyed by datasource sends each `sqlproxy` to its own Table; a target `{"name", "db_table"}` sets the ThoughtSpot table name apart from the physical table | Both parse to one table named `sqlproxy`, so a flat map sent both to the same table. A datasource the map does not cover reports `0 of N table(s) mapped`; a nested entry under a key that names no datasource is refused (a flat key naming no table maps nothing) |
| 143 | Logical relationship whose key is wrapped in a function (`INT([ID]) = INT([ID (Custom SQL Query6)])`) | The wrapper is unwrapped before the reference is read. An `INT()`/`STR()` cast between two known tables joins on the bare columns and is reported in `join_reviews` (`validation_warnings` `kind: "join_review"`), approved at Step 7 before import; any other wrapper (`DATE`, `FLOAT`, `UPPER`, `ROUND`, …) makes no join and is reported in `join_warnings` | Reading the wrapped text as a reference made `INT` the column and `[ID]` the table, inventing a join between tables that do not exist. A relationship naming a table the datasource lacks, whose table cannot be read from its text (a bare operand, nested calls), or whose condition is not one `=` (an `AND`, `<=`) is dropped and reported in `join_warnings`; joining those is still BL-278 |
| 137 | Tableau internal pseudo-field `:Measure Names` | Excluded from Liveboard/Answer fields at parse time; `build-model` (GENERATE) additionally excludes them from Model and Table TML and drops formulas referencing them | It names no warehouse column, so it emitted a `column_id` resolving to nothing, and no gate saw it in either shape: on a single-table model the id comes out table-qualified and the same phantom is written into that table's TML, so the cross-reference check resolves it; on a genuine multi-table model no ownership resolves, so the id is bare and reaches no Table TML — and I12, which flags a bare `column_id`, is scoped to single-table models. Matched by **exact name**, never by leading-colon prefix, so a user column such as `:Custom Thing` is kept. `Multiple Values` — the other half of Tableau's Measure Values pivot — is **not** excluded as a column: it is recognised as a shelf token (so a pivot worksheet still resolves to its real measures, and neither token is emitted as a Liveboard field), but it has never been observed as a `<column>` and is a name a warehouse column could legitimately carry. Tableau's built-in `Number of Records` (see #48) is a calculated field and is skipped before this predicate runs; a warehouse column genuinely named that is not a calculated field and survives. A hand-assembled blend-merged model must apply the same exclusion itself: the parse's `columns[]` carries these, and only `build-model` filters them. SCAL-338494, ts-cli v0.148.0 |
| 138 | A string literal holding a quote (`O'Brien`) | `"O'Brien"` — ThoughtSpot's double-quoted literal; a backslash is doubled; both quote kinds → `concat` of the two forms | **Fixed ts-cli 0.165.0 (BL-365):** the literal was copied as `'O''Brien'`, which ThoughtSpot reads as two quotes — a silent wrong answer (live 2026-10-07, probe record §7). `formula_text.ts_string_literal`. Tableau has no backslash escape, so a backslash is literal text |
| 139 | `a * b / c` | `( a * b ) / c` | **Fixed ts-cli 0.165.0 (BL-365):** ThoughtSpot reads `a * b / c` as `a * ( b / c )`, and a division of two integers is fixed-point at scale 6 in Snowflake (`[n] * 4 / 3` = 3.999999). Every product under a division is bracketed (`formula_text.ts_finalize_formula`) |
| 8 | Connection binding by name | `connection.name` on every table/sql_view TML | Never GUID (invariant I6) |
| 9 | Published datasource (`sqlproxy` connection) | Resolved to `dbname` from connection | |
| 141 | `(Custom SQL Query N)`-suffixed column on a published datasource landed as one flattened table | Its own Table/Model column, formula refs kept on it | GENERATE mode with `build-model --warehouse-columns` (single-table datasources): a `(Custom SQL Query<digits>)` column present verbatim (case-insensitive) in the warehouse list stays distinct from its unsuffixed sibling, named by its full suffixed name when its caption is another column's name. Without the flag that suffix is stripped and the column collapses onto the unsuffixed one (different data). A suffixed ref the warehouse lacks is still stripped and warned. Merge mode keeps a suffixed ref the existing model has. Multi-relation datasources: see the multi-query procedure in step-5-tml-generation.md. **Model only:** a Liveboard field binds by Tableau caption, so a visual on a suffixed field that shares its sibling's caption binds the sibling (`LEVEL`), with no warning (BL-666 item 11) |
| 10 | Extract datasources | Resolved to underlying live source | Skipped if no source resolves. v0.82.0: the hyper `Extract` cache wrapper relation (schema-scoped `[Extract]`) is now excluded from table extraction entirely — was emitting a spurious duplicate Table TML per table alongside the live source |
| 11 | `.twbx` archive extraction | Unzip to access inner `.twb` | |
| 12 | Topological sort of calculated fields | Formulas emitted in dependency order | Level 0 first; `ts tableau translate-formulas` resolves cross-references via DAG + inlining |

### Formula Translation — Scalar Functions

| # | Tableau Function(s) | ThoughtSpot Function | Notes |
|---|---|---|---|
| 13 | `IF/THEN/ELSE/ELSEIF/END` | `if ( cond ) then a else b` / `else if` | |
| 14 | `CASE/WHEN` | `if/else if` chain | No native CASE in TS |
| 15 | `IIF(test, a, b)` | `if ( test ) then a else b` | |
| 16 | `IFNULL(a, b)`, `ZN(a)` | `ifnull ( a , b )` | |
| 17 | `ISNULL(a)` | `isnull ( a )` | |
| 18 | `CONTAINS`, `FIND` | `contains`, `strpos` | `TRIM` moved to #135 — not a native TS function (BL-170) |
| 19 | `LEFT/MID/RIGHT/LEN` | `substr()` / `strlen()` | CLI-translated (v0.26.0); index adjustment (Tableau is 1-based) |
| 20 | `UPPER/LOWER` | `sql_string_op("UPPER/LOWER({0})")` | CLI-translated (v0.26.0) |
| 21 | `STARTSWITH/ENDSWITH` | `strpos(s,sub) = 1` / `substr` idiom | CLI-translated (v0.26.0) |
| 126 | `REGEXP_EXTRACT(s, pat)` | `sql_string_op ( "REGEXP_SUBSTR({0}, {1})" , s , pat )` | No native regex — scalar pass-through (PT1), CLI-translated (v0.81.0). Was rejected at translate time before v0.81.0 (former U4) |
| 127 | `REGEXP_MATCH(s, pat)` | `sql_bool_op ( "REGEXP_LIKE ({0}, {1})" , s , pat )` | No native regex; returns boolean — scalar pass-through (PT1), CLI-translated (v0.81.0). Was rejected at translate time before v0.81.0 (former U4) |
| 128 | `REGEXP_REPLACE(s, pat, r)` | `sql_string_op ( "REGEXP_REPLACE({0},{1},{2})" , s , pat , r )` | No native regex — scalar pass-through (PT1), CLI-translated (v0.81.0). Was rejected at translate time before v0.81.0 (former U4) |
| 129 | `FINDNTH(s, sub, n)` | `sql_int_op ( "REGEXP_INSTR({0},{1},1,{2})" , s , sub , n )` | No native nth-occurrence — scalar pass-through (PT1), CLI-translated (v0.81.0). Was rejected at translate time before v0.81.0 (former U2) |
| 130 | `REPLACE(s, old, new)` | `sql_string_op ( "REPLACE({0}, {1}, {2})" , s , old , new )` | Bare `replace(...)` is NOT a valid ThoughtSpot formula function (live-confirmed; re-confirmed 2026-07-29, BL-170) — re-mapped to this scalar pass-through (PT1) in v0.81.0. Previously (incorrectly) documented as native `replace(...)` (former #18) |
| 135 | `TRIM(s)` | `sql_string_op ( "TRIM({0})" , s )` | Bare `trim(...)` is NOT a valid ThoughtSpot formula function — live-verified 2026-07-29, se-thoughtspot (BL-170). Scalar pass-through (PT1), CLI-translated (v0.126.1 — BL-171; the emitted form was live-verified on se-thoughtspot 2026-07-30). Previously (incorrectly) documented as native `trim(...)` (former #18) |
| 136 | `LTRIM(s)` / `RTRIM(s)` | `sql_string_op ( "LTRIM({0})" / "RTRIM({0})" , s )` | No native `ltrim`/`rtrim` — live-verified 2026-07-29, se-thoughtspot (BL-170). Scalar pass-through (PT1), CLI-translated (v0.126.1 — BL-171; both emitted forms live-verified on se-thoughtspot 2026-07-30) |
| 24 | `DATEDIFF` (all units) | `diff_days`/`diff_months`/`diff_years`/`diff_time` | Args reversed vs Tableau. `day/month/year/hour/minute/week` supported; any other unit (e.g. `quarter`) rejected with reason at translate time (v0.26.0) |
| 25 | `DATETRUNC` | `start_of_month/quarter/week/year`; `day` → `date()` | `hour`/`minute`/`second` (and any other unit not in the map) rejected with reason at translate time (v0.26.0) |
| 26 | `DATEADD` | `add_days/add_months/add_years` | Only `day/month/year` supported; other units (e.g. `week`) rejected with reason at translate time (v0.26.0) |
| 27 | `DATEPART` (all units) | Per-unit functions | `month`→`month_number`, `year`→`year`, `day`→`day`, `quarter`→`quarter_number`, `week`→`week_number_of_year`, `dayofyear`→`day_number_of_year`, `weekday`→`( mod ( day_number_of_week ( d ) , 7 ) + 1 )` for a Sunday start (week start from a literal `start_of_week`, else the datasource's `<date-options start-of-week>`, else Sunday **assumed and reported** as a pre-import validation warning — BL-334, v0.156.2; previously `day_of_week`, the day NAME), `iso-weekday` (and `ISOWEEKDAY()`)→`day_number_of_week`, `hour`→`hour_of_day`. Units outside this map rejected with reason at translate time (v0.26.0) |
| 28 | `DATENAME('month', d)` | `month ( [date] )` | Returns name, not number. Only `month` supported — other units rejected with reason at translate time (v0.26.0) |
| 29 | `DATEPARSE(format, s)` | `to_date ( s , format )` | CLI-translated (v0.26.0); args flipped vs Tableau |
| 30 | `TODAY`/`NOW`/`DATE`/`YEAR`/`MONTH`/`DAY` | `today`/`now`/`date`/`year`/`month_number`/`day` | |
| 31 | `ABS`/`CEILING`/`FLOOR`/`SQRT`/`POWER`/`LOG`/`LN`/`EXP` | `abs`/`ceil`/`floor`/`sqrt`/`pow`/`log10`/`ln`/`exp` | |
| 31a | `ROUND(x, n)` | `round ( x , 10^-n )` — `2` → `0.01`, `0` → `1`, `-2` → `100`; non-literal `n` → `sql_double_op ( "ROUND({0}, {1})" , x , n )` | ThoughtSpot's 2nd arg is a rounding increment, not a digit count (BL-331, live-probed 2026-10-06) |
| 32 | `SIN/COS/TAN` | `sin ( x )` / `cos ( x )` / `tan ( x )` | CLI-translated (v0.26.0). **Radians on both sides** — the radians-to-degrees conversion was wrong for every non-zero input; removed ts-cli 0.165.0 (BL-364, live 2026-10-07) |
| 132 | `ACOS(x)/ASIN(x)/ATAN(x)` | `acos ( x )` (same for `asin`/`atan`) | CLI-translated (v0.88.0, BL-072). Radians out on both sides; the `* π / 180` conversion was removed ts-cli 0.165.0 (BL-364) |
| 133 | `COT(x)` | `( 1 / tan ( x ) )` | CLI-translated (v0.88.0, BL-072). No direct ThoughtSpot function — composites off `tan`. Radians (BL-364, ts-cli 0.165.0) |
| 33 | `PI()/RADIANS()/DEGREES()` | `sql_double_op ( "PI()" )`; `( ( x * sql_double_op ( "PI()" ) ) / 180 )`; `( ( x * 180 ) / sql_double_op ( "PI()" ) )` | CLI-translated (v0.26.0); no native equivalent. The warehouse's PI and the bracketed product are exact; the 15-digit literal under a division lost seven digits (BL-364, BL-365, ts-cli 0.165.0) |
| 34 | `INT(x)` | `( if ( x >= 0 ) then floor ( x ) else ceil ( x ) )` | Partial; truncate-toward-zero. Parenthesised since ts-cli 0.165.0: bare, `INT([x]) * 2` multiplied only the negative branch (#579 review) |
| 35 | `FLOAT(x)/STR(x)` | `to_double(x)/to_string(x)` | |
| 36 | `DATETIME(expr)` cast | `sql_date_time_op ( "TO_TIMESTAMP({0})" , [col] )` | Pass-through. CLI-translated only as of ts-cli v0.211.0 (BL-460 review): this row was documented but never wired in, so the converter emitted `DATETIME(` verbatim. Over a `[field]` or a date expression only: a number (a day serial to Tableau, seconds since 1970 to `TO_TIMESTAMP`) or a string literal is skipped for review |
| 37 | String concat (`+` on strings) | `concat ( a , b )` | TS `+` is numeric-only |
| 38 | `SIGN(x)/SQUARE(x)` | `if/then` composite / `pow(x,2)` | CLI-translated (v0.26.0) |
| 39 | `MIN/MAX` (scalar, 2-arg) | `least ( a , b )` / `greatest ( a , b )` | CLI-translated (since v0.17.0; scan-abort bug fixed v0.26.0); 2-arg form only — 1-arg is the aggregate `min()`/`max()` |
| 40 | Division by zero | `safe_divide()` or `if ( b = 0 ) then null else a/b` | |
| 108 | `ISMEMBEROF("group")` | `( ts_groups = 'group' )` | Multi-value list membership handled natively with `=`. CLI-translated as of v0.88.0 (BL-071) — previously a documented skill-level mapping only; `ISMEMBEROF(...)` passed through untranslated and was not caught by the fail-loud validator |
| 134 | `USERNAME()` / `ISUSERNAME(s)` | `ts_username` / `( ts_username = s )` | CLI-translated (v0.88.0, BL-071 subset). `USERNAME()` is a bare system-variable reference; `ISUSERNAME(s)` is the composite equality check. Formerly rejected loudly at translate time (former U7, ts-cli v0.26.0-v0.87.0). `FULLNAME()`/`ISFULLNAME(s)`/`USERDOMAIN()` remain rejected — see U7 in Unmapped Constructs below |

### Formula Translation — Aggregates

| # | Tableau Function(s) | ThoughtSpot Function | Notes |
|---|---|---|---|
| 43 | `SUM/COUNT/AVG/MIN/MAX` (aggregate) | `aggregation:` on MEASURE columns | |
| 44 | `COUNTD(x)` | `unique count ( x )` formula | Never COUNT_DISTINCT aggregation (invariant I5) |
| 45 | `STDEV/MEDIAN` | `stddev/median` | |
| 46 | `ATTR(x)` | Reference `x` directly | |
| 47 | Conditional aggregates (`SUM/COUNT/AVG(IF c THEN x END)`) | `sum_if/count_if/average_if/unique_count_if` | |
| 48 | `Number of Records` / row count (`= 1`) | `count([column])` | User-prompted column selection |
| 49 | Redundant pass-through formulas (`SUM([col])` / `[col]`) | Detected and dropped | Use physical column directly |

### Formula Translation — LOD Expressions

| # | Tableau Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 50 | `{FIXED [dim] : AGG([col])}` | `group_aggregate ( agg ( [t::col] ) , { dim } , {} )` | Grand-total `{FIXED : agg}` / `{FIXED: agg}` (no dim, with or without a space before the colon) also parses correctly — a v0.81.0 fix corrected a whitespace bug where the no-space-before-colon form silently emitted invalid `{ FIXED }` TML |
| 51 | `{INCLUDE [dim] : AGG([col])}` | `group_aggregate ( ... , query_groups() + { dim } , query_filters() )` | Same no-space-before-colon fix applies (v0.81.0) |
| 52 | `{EXCLUDE [dim] : AGG([col])}` | `group_aggregate ( ... , query_groups() - { dim } , query_filters() )` | Same no-space-before-colon fix applies (v0.81.0) |
| 53 | `TOTAL(SUM([col]))` / percent-of-total | `group_aggregate ( ... , {} , query_filters() )` | |
| 54 | `max([date])` in formula filters | `group_aggregate ( max ( [date] ) , {} , {} )` | Global max date, dynamic |
| 110 | `{FIXED [d], [boolFlag] : AGG}` where `[boolFlag]` is pinned `=true` on the Filters shelf | `group_aggregate ( agg ( [t::col] ) , { [d] } , { [boolFlag] = true } )` | Boolean predicate inside FIXED is a **filter, not a grain** — move to the filter arg; hard `{...}`, not `query_filters()`. Check the filter shelf before treating a FIXED dim as a grouping key. See formula-translation LOD section. |
| 111 | Weighted average — **pre-weighted source column** (e.g. `WEIGHTED_USAGE`) | `sum ( [t::col] )` / `group_aggregate ( sum ( [t::col] ) , { grain } , … )` | Weight already applied upstream — just sum. Do NOT apply a weighted-average formula on top (double-counts). Read the expression, not the field name. |
| 112 | Weighted average — **computed** `SUM([v]*[w]) / SUM([w])` | `sum ( group_aggregate ( sum ( [v] ) * sum ( [w] ) , { grain } , query_filters () ) ) / sum ( [w] )` | Grain choice + outer-sum re-aggregation are the hard parts. See `thoughtspot-formula-patterns.md` → "Weighted average". |

### Formula Translation — Running / Cumulative

| # | Tableau Function(s) | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 55 | `RUNNING_SUM/AVG/MAX/MIN` | `cumulative_sum/average/max/min ( [t::col] , [sort_attr] )` | |
| 56 | `RUNNING_COUNT` | `cumulative_sum ( 1 , [sort_attr] )` | Answer-level only; approximate; Not verified as of 2026-07-03. The converter excludes it (BL-460 review): there is no Model formula to emit |

### Formula Translation — Rank

| # | Tableau Function(s) | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 60 | `RANK(SUM([col]))` | `rank ( sum ( [t::col] ) , 'desc' )` | Direction arg required |
| 61 | `RANK_UNIQUE` | `rank()` | Ties possible; use #109 for guaranteed uniqueness |
| 62 | Partitioned `RANK` | `group_aggregate ( sql_int_aggregate_op("rank() over (...)") , query_groups() + {dim} , query_filters() )` | Always wrapped in group_aggregate |
| 63 | `RANK_DENSE` / `RANK_MODIFIED` | `sql_int_aggregate_op("dense_rank() over (...)")` | Pass-through |
| 109 | `RANK_UNIQUE` (unique ranks, no ties) | `sql_int_aggregate_op("ROW_NUMBER() OVER (ORDER BY ...)")` | Pass-through |

### Formula Translation — Row-Offset Table Calculations

| # | Tableau Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 70 | `SIZE()` (unpartitioned) | `sql_int_aggregate_op ( "COUNT(*) OVER ()" )` | Pass-through — context-free (no sort/partition attribute needed), so this is the one row-offset function `ts tableau build-model` actually translates (ts-cli v0.75.0). CLI-implemented in `functions.py::map_functions` |
| 71 | String-aggregation CSV technique | `sql_string_aggregate_op("LISTAGG(...)")` | |
| 72 | `<table-calc>` addressing extraction (Step 3f) | Sort/partition context recovery from TWB XML | `ordering-type`, `ordering-field`, `<order>` — extracted into `parse` output (`table_calc_addressing`) for SKILL.md's manual per-formula reasoning; NOT wired into `translate_formulas()`/`build-model`'s automated pipeline (see U10/U11). `address_offset` is `None` when Tableau writes a non-numeric `<address><value>` (`false`, `"All Pages"` — non-offset addressing modes), reported in `table_calc_addressing.warnings`; parsing continues (SCAL-338450) |

### Sets

| # | Tableau Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 73 | Static sets (`<group>` with union/member) | `GROUP_BASED` column set (`cohort_type: SIMPLE`) | CLI-implemented (BL-067, ts-cli v0.87.0): `ts tableau build-model` classifies + emits `*.cohort.tml` automatically — `ts_cli/tableau/twb.py::extract_sets` (detection/classification) + `ts_cli/tableau/sets.py::build_cohort_tml` (emission). Previously agent-guided hand-assembly |
| 74 | Static sets with `%null%` member | `{Null}` grouping value in column set | CLI-implemented (BL-067, v0.87.0) — see #73 |
| 75 | `except` member-list sets | `operator: NE` conditions with `combine_type: ALL` | CLI-implemented (BL-067, v0.87.0) — see #73 |
| 76 | Sets anchored on formula columns | Column set with `anchor_column_id` = formula display name | CLI-implemented (BL-067, v0.87.0) — `extract_sets` resolves `[Calculation_NNN]` to its caption via the datasource's own `<column>` attributes, never the raw internal id |
| 77 | Top-N / Bottom-N sets (literal count) | Query set (`ADVANCED/COLUMN_BASED`) with `top N`/`bottom N` keyword | CLI-implemented (BL-067, v0.87.0) — see #73 |
| 78 | Top-N / Bottom-N sets (parameter-driven count) | Query set with rank formula + parameter-filter formula | CLI-implemented (BL-067, v0.87.0) — see #73 |
| 79 | All-except-Top-N (`except` with `end` child) | Query set with inverted rank filter (`[rank] > N`) | CLI-implemented (BL-067, v0.87.0) — see #73 |
| 80 | Condition-based sets (`function='filter'`) | Query set with boolean condition formula | CLI-implemented (BL-067, v0.87.0) — see #73 |
| 81 | Member-list intersect | `GROUP_BASED` column set of computed common members | CLI-implemented (BL-067, v0.87.0) — see #73; an empty intersection is detected and omitted (deferred), not emitted as an empty cohort |
| 82 | Mixed computed set operations (intersect/except of mixed types) | Multi-formula query set combining filters in `search_query` | CLI-implemented (BL-067, v0.87.0), one level deep — a side that is itself a nested set-op is flagged for manual review rather than recursively decomposed, per the docs' own "flag deeply nested cases prominently" guidance |
| 83 | Set IN/OUT consumption (`IF [Set] THEN x END`) | `sum_if ( [Set] = 'in' , x )` / group by cohort | Still agent-guided (formula authoring against an already-emitted cohort) — not part of BL-067's set→cohort emission scope |

### Parameters

| # | Tableau Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 84 | Static list parameters (`param-domain-type="list"`) | `model.parameters[]` with `list_config.list_choice[]` | |
| 85 | Range parameters (`param-domain-type="range"`) | `range_config` | Numeric; values as strings in TML |
| 86 | Stepped range parameters (granularity attribute) | `list_config` (enumerate min→max by step) | NOT `range_config` |
| 87 | Free-form parameters (`param-domain-type="any"`) | Free-form parameter (no config) | |
| 88 | `[Parameters].[Name]` formula references | Strip prefix to `[Name]` | |
| 89 | Parameter on liveboard header | `ordered_chips[]` + `parameter_overrides[]` with UUID | |

### Bins and Manual Groups

| # | Tableau Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 90 | Dynamic/parameter-driven bins (`class='bin'`) | `floor([x]/[param])*[param]` formula | |
| 91 | Fixed-size bins (`class='bin'`) | `BIN_BASED` cohort TML object | |
| 92 | Manual groups (`class='categorical-bin'`) | `GROUP_BASED` cohort or `if/then/else if` formula | |

### Dashboard / Liveboard

| # | Tableau Construct | ThoughtSpot Equivalent | Notes |
|---|---|---|---|
| 93 | Dashboard zones → layout | 12-column responsive grid | Container-tree walk (horz/vert) with proportional column split (largest-remainder → sum 12) + aspect-ratio height; band-based coordinate mapping is the fallback (Step 9c) |
| 94 | Chart zones → visualization tiles | Answer TML with `search_query`, chart type, axis configs | |
| 95 | Text/title zones | Note tiles (`note_tile.html_parsed_string`) | |
| 96 | Mark types (bar/line/circle/pie/area/text) | BAR/LINE/SCATTER/PIE/AREA/TABLE | |
| 97 | Measure Names/Values KPI blocks | One KPI tile per measure with sparkline | `client_state_v2` rendering |
| 98 | Filter zones | Liveboard `filters[]` | |
| 99 | Parameter control zones | Model `parameters[]` + header chips | |
| 100 | Orphan worksheets (not on any dashboard) | Prompted to user; added as tiles or excluded | |
| 101 | Styling/themes | 6 curated themes with brand tokens + `viz_style` palettes | |
| 102 | Sections/groups | Inferred `groups[]` + `group_layouts[]` | From viz relationships |
| 103 | Formula coverage answers | Every uncovered formula gets a testable answer | |
| 104 | Migration Summary tab | Note tile tab | Documents items migrated, decisions, partial/omitted |
| 117 | Multiple dashboards → single liveboard with tabs (Step 8 option **T**) | `layout.tabs[]` — one tab per dashboard + the Migration Summary tab | Implemented v1.5.20–v1.5.24; verified against `thoughtspot-liveboard-tml.md` schema (`layout.tabs[]`: `name`, `description`, `tiles[]`) |
| 118 | Dual-axis combo (two mark classes, e.g. Bar + Line, secondary axis) | `ADVANCED_LINE_COLUMN` (Muze) with durable `custom_chart_config` (`y-axis-column` / `y-axis-line`, `type: MERGED`) | Step 10a; `client_state_v2` split decays on re-render. Legacy path: split into separate COLUMN + LINE tiles + flag |
| 119 | Color shelf (dimension) → series/color split | Muze `slice-with-color` shelf (or a 2nd `chart_columns` entry on Legacy) | Step 10b/10a; supersedes the old "color zones skipped" (L21 was legend zones only) |
| 120 | Small multiples (row/col trellis) | Muze `trellis-by` shelf | Step 10b; **not expressible** on Legacy — flag |
| 121 | Specific series color palette | Per-tile `viz_style` per-series palette | Step 10b/10.5; carries brand/fixed category colors instead of auto-assign |
| 122 | Column display format — percent | `answer_columns[].format` `category: PERCENTAGE` | Verified (Step 10b) |
| 123 | Column display format — currency / number / decimals / thousands | `answer_columns[].format` `category: CURRENCY` / `NUMBER` (parallel `*FormatConfig`) | Step 10b; exact sub-config field names unverified — open item #18 |
| 124 | Measure/dimension sort (asc/desc, non-Top-N) | `sorted by [col] descending`/`ascending` in `search_query` | Step 10b; token unverified — open item #19; manual sort has no equivalent |
| 125 | Spotter last-mile coverage tile (Step 12.6) | Coverage tile seeded from Spotter `tokens` + `visualization_type` | Human-verified number match required before adopting; opt-in |

### Operational Modes

| # | Capability | Notes |
|---|---|---|
| 105 | Audit mode (A) — parse-only, no auth | Coverage report with per-tier formula classification |
| 106 | Migrate mode (M) — full conversion + import | Full pipeline Steps 1–11 |
| 107 | Multi-file audit | Directory scanning, per-file + combined summary |
| 113 | CLI formula translation pipeline (`ts tableau translate-formulas`) | 14-step deterministic transform; cross-reference resolution via dependency DAG |
| 114 | Two-phase model import | Phase 1: base model (no formulas) → guaranteed success; Phase 2: add formulas with iterative error recovery |
| 115 | Join confirmation flow (Step 3.6) | Detected joins presented for confirmation; missing joins (sqlproxy) suggested from shared column names |
| 116 | Cross-reference depth reporting (audit) | Level 0/1/2+/circular counts; effective migration coverage vs syntax-level coverage |

---

## Unmapped Constructs (Limitations)

### Rejected at Translate Time (ts-cli v0.26.0; U8 retired v0.88.0 — see #132/#133)

These functions have no CLI implementation. `ts tableau translate-formulas` detects them
(`validate.py::_UNMAPPED_FUNCTIONS`) and skips the formula with an `unmapped Tableau
function: X` reason instead of emitting broken TML or silently passing the Tableau syntax
through untranslated. Since ts-cli v0.211.0 (BL-460) a function no list names is skipped too:
any call left in the output that is not in the ThoughtSpot formula catalog gets an
`untranslated Tableau function: X` reason (U12–U15). `RANK_*` and `RUNNING_SUM/AVG/MAX/MIN`
are exempt: their forms are documented (#55, #61, #63, #109) but not converted by the CLI,
so they reach import and the parked-formula fix cycle. `RUNNING_COUNT` (#56) is not: its
form is answer-level only (L17), so the cycle has no Model formula to apply.

| # | Tableau Function(s) | Notes |
|---|---|---|
| U1 | `SPLIT(s, delim, n)` | Rejected with reason at translate time (ts-cli v0.26.0) — manual translation required |
| U3 | `PROPER(s)` / `ASCII(s)` / `CHAR(n)` | Rejected with reason at translate time (ts-cli v0.26.0) — manual translation required |
| U4 | `REGEXP_EXTRACT_NTH(s, pat, n)` | Rejected with reason at translate time (ts-cli v0.26.0) — manual translation required. Its siblings `REGEXP_MATCH`/`REGEXP_EXTRACT`/`REGEXP_REPLACE` (and `FINDNTH`, formerly U2) were rejected here too before ts-cli v0.81.0 — now mapped to `sql_*_op` pass-throughs, see #126-129 in Mapped Constructs above |
| U5 | `MAKEDATE(y, m, d)` / `MAKETIME(h, m, s)` / `MAKEDATETIME(date, time)` | Rejected with reason at translate time (ts-cli v0.26.0) — manual translation required |
| U6 | `ISDATE(s)` | Rejected with reason at translate time (ts-cli v0.26.0) — manual translation required |
| U7 | `FULLNAME()` / `ISFULLNAME(s)` / `USERDOMAIN()` | Rejected with reason at translate time (ts-cli v0.26.0) — manual translation required. `USERNAME()`/`ISUSERNAME(s)` (formerly also U7) are no longer in this list as of v0.88.0 — see #134 in Mapped Constructs. `FULLNAME`/`ISFULLNAME` stay rejected (no confirmed ThoughtSpot display-name variable); `USERDOMAIN` stays rejected (`ts_email_domain` is a candidate but the domain-only-vs-full-email value shape is unverified). Deferred, BL-071 |
| U9 | `USERATTRIBUTE(attr)` / `USERATTRIBUTEINCLUDES(attr, val)` | Rejected with reason at translate time (ts-cli v0.28.1) — sibling of U7; ABAC `ts_var()` referencing a formula variable is a plausible native translation, but `ts_var(...)` is only accepted in RLS RULES, not in Model/Answer formulas today, so no faithful in-formula translation exists yet. Deferred, BL-071 |
| U10 | Every `WINDOW_*` function (the family, matched by prefix: `WINDOW_SUM/AVG/MAX/MIN/STDEV/STDEVP/VAR/VARP/MEDIAN/PERCENTILE/COUNT/CORR/COVAR/COVARP`) | Rejected with reason at translate time (ts-cli v0.75.0); classify tiers every member `window_ambiguous` (BL-460 review). Live-confirmed hard-fail otherwise (error 14516, "Search did not find '<FUNC> ( ... )'") — `translate_formulas()` was not actually converting these (former #57-59 rows here mistiered them `moving`/Mapped) even though `moving_sum/average/max/min` are architecturally the right ThoughtSpot equivalent (see `tableau-formula-translation.md` "Window / Moving Functions"). The blocker is the required sort attribute: Tableau encodes it as worksheet "Compute Using" addressing, which `ts tableau parse` already extracts (`table_calc_addressing` — #72) but `build-model`'s automated pipeline has no wiring to consume. Tracked as a follow-on to actually wire that context through |
| U11 | `LOOKUP(agg, N)` / `INDEX()` / `FIRST()` / `LAST()` (standalone row-offset, not as `WINDOW_*`/`RUNNING_*` offset args) | Rejected with reason at translate time (ts-cli v0.75.0). Same addressing-context gap as U10 — `first_value()`/`last_value()`/`moving_sum()`/`rank()` are the architecturally-correct native equivalents per the tiered decision tree (`tableau-formula-translation.md` "Row-Offset Table Calculations"), but `build-model` can't resolve the sort column automatically today. Formerly mistiered `row_offset_native` (Mapped, former #64-69) though never actually converted — live-confirmed hard-fail (error 14516) |
| U12 | `VAR(x)` / `VARP(x)` / `STDEVP(x)` / `CORR(a, b)` / `COVAR(a, b)` / `COVARP(a, b)` / `PERCENTILE(x, p)` | Unsupported, flagged for review: excluded at translate time by the survivor catch (ts-cli v0.211.0, BL-460); before that they reached import verbatim and were parked with ThoughtSpot's error. `VAR`/`VARP` → `variance` waits on a live check of its sample-vs-population semantics. **`STDEVP` must never map to `stddev`** (that is `STDEV`, the sample form). `CORR`/`COVAR(P)`/`PERCENTILE` have no native function; an aggregate pass-through (PT1) is unverified |
| U13 | `QUARTER(d)` / `LOG2(x)` / `SPACE(n)` | Unsupported, flagged for review: skipped by the survivor catch (BL-460). `QUARTER` → `quarter_number` and `LOG2` → `log2` wait on a live check. `SPACE` has no native function. (`DATETIME` was listed here until it was wired in: #36) |
| U14 | Connector functions: `GET_JSON_OBJECT`, `PARSE_URL`, `PARSE_URL_QUERY`, `HOST`, `DOMAIN`, `TLD`, `XPATH_*`, `GROUP_CONCAT`, `LTRIM_THIS`, `RTRIM_THIS`; spatial aggregate `COLLECT` | Unsupported, flagged for review: skipped by the survivor catch (BL-460). Warehouse-specific, so no portable ThoughtSpot form; `COLLECT` follows the Geospatial Policy |
| U16 | A field name holding `[` or a doubled `]]` (`[Sales [USD]]]`, `[Profit]] Margin]`) | Skipped: "field name contains '[' — reference it by hand" (ts-cli v0.211.0, BL-460 re-review). `scope_columns` cannot scope such a name and how ThoughtSpot escapes a bracket inside a reference is unverified; base passed it through, and a resolver could map a piece of it (`[EUR]`) to another table's column |
| U15 | Any other function the converter has no mapping for | Skipped by the survivor catch (ts-cli v0.211.0, BL-460), reason `untranslated Tableau function: X`. Whether a call is a ThoughtSpot function comes from the formula catalog (`ts_cli/formula_translate/catalog.py`, documented family members only); source call names are upper-cased first, so every spelling gets one verdict. `[field]` references, string literals, comments and `sql_*_op` template text are not calls |

### HIGH — Functionality loss, no workaround

| # | Tableau Construct | Reason | Workaround |
|---|---|---|---|
| L1 | `PREVIOUS_VALUE()` (true recursion) | Recursive table calc; no SQL equivalent | Omit + log. Enforced at translate time as of ts-cli v0.75.0 (previously passed through unrejected — a formula containing bare `PREVIOUS_VALUE(...)` was silently emitted verbatim into `model.formulas` and hard-failed import, error 14516). String-aggregation CSV technique IS handled separately (#71) |
| L2 | True statistical clustering (k-means — analytics-engine "Clusters" calc) | No ThoughtSpot equivalent | Omit + log. Note: `categorical-bin` (manual groups) IS translatable (#92) |
| L3 | `RAWSQL_*()` functions | Direct SQL passthrough; not portable | Omit + log |
| L4 | COLLECTION datasources (multiple primary data sources combined) | Not implemented | Deferred (open-items #3) |
| L5 | Row-offset table calcs with ambiguous addressing (`CellInPane`, multi-dim `Table`) | Sort/partition context unrecoverable | Omit + log. As of ts-cli v0.75.0 this is the *only* outcome `build-model` produces for LOOKUP/INDEX/FIRST/LAST/WINDOW_* (U10/U11) — the addressing recoverability distinction this row describes is not yet automated (`table_calc_addressing` is parsed but not consumed by `translate_formulas()`), so every occurrence is currently "ambiguous" from the CLI's point of view regardless of whether a human could resolve the sort column from the TWB |
| L6 | Bare `FIRST()` as filter (e.g. `IF FIRST() == 0`) | Row-position test; no TS equivalent. `FIRST()` returns offset, not value | Omit + log |
| L7 | Bare `LAST()` standalone | Returns offset-to-end; no TS equivalent | Omit + log |

### MEDIUM — Partial translation or admin enablement required

| # | Tableau Construct | Limitation | Workaround |
|---|---|---|---|
| L8 | Set actions (`<action>` on a set) | No interactive set membership changes in TS | Omit + log. See L26 for the other `<action>` types (filter/URL/parameter) |
| L28 | Dynamic Set Control (`<group>` whose groupfilter tree is `level-members` only — no fixed members, e.g. `ui-enumeration="all"`) | No cohort emitted — ThoughtSpot does interactive filtering natively, so the Set + its `IF [Set] THEN measure ELSE NULL` scaffolding calcs are Tableau's way of faking a filter | Migrate the anchor (a formula column, when the control is anchored on a calc); drop the `IF [Set]` scaffolding calcs; the interactive *filter* on that column (Step 10) is the migrated equivalent. `build-model` (BL-067, v0.87.0) detects this shape and reports it in `cohorts_deferred` with the anchor + reason, never emits a cohort for it |
| L9 | SQL pass-through functions the CLI emits (RANK partitioned, DENSE_RANK, SIZE, UPPER, LOWER, `REGEXP_EXTRACT`, `REGEXP_MATCH`, `REGEXP_REPLACE`, `FINDNTH`, `REPLACE`) | Enabled by default — admin would only need to check if explicitly turned off in Admin > Search & SpotIQ | Flagged with PT1 marker for review. `PROPER`/`ASCII`/`CHAR`/`REGEXP_EXTRACT_NTH` are a distinct case — the CLI does not emit a pass-through for them at all; see "Rejected at Translate Time" above. `TRIM`/`LTRIM`/`RTRIM` joined this list in v0.126.1 (BL-171) — `trim` was live-disproved as native on 2026-07-29 (BL-170) and the CLI emitted the bare call until then |
| L10 | Geospatial formulas — full 16-function set (`MAKEPOINT`, `MAKELINE`, `BUFFER`, `OUTLINE`, `PARSE_WKT`, `DISTANCE`, `AREA`, `LENGTH`, `INTERSECTS`, `SHAPETYPE`, `DIFFERENCE`, `INTERSECTION`, `SYMDIFFERENCE`, `UNION`, `VALIDATE`, `NO_CUTOUTS`) | No spatial data types, constructors, or set operations. All 16 rejected at translate time: 13 as of ts-cli v0.28.1 (previously only the classic 5 were enumerated and none were enforced — the other 8 passed through untranslated), `PARSE_WKT`/`NO_CUTOUTS` from 2026-08-26 (13.22), `UNION` from ts-cli v0.211.0 (13.15, BL-460). One census tuple, `SPATIAL_FUNCTIONS` in `validate.py` | Decompose `MAKEPOINT` lat/lon to individual ATTRIBUTE columns; omit spatial formula + log |
| L11 | Non-warehouse sources (`google-sheets`, `ogrdirect`, `webdata-direct`, `CustomMapbox`) | No ThoughtSpot connection possible | Skip datasource; data must be loaded into a warehouse first |
| L24 | Tableau hierarchies (`<drill-paths>` in TWB XML) | No TML construct exists to encode a curated drill order (e.g. Region → State → City). Near-universal in production workbooks | Omit + log in the migration report's Limitations section. ThoughtSpot's own ad-hoc drill-down still works without a declared hierarchy, but the authored order/structure from `<drill-paths>` is not preserved. See BL-072 |
| L25 | Dimension value aliases (`<aliases>` in TWB XML) | No TML construct for display-value remapping (e.g. source value `"US"` displayed as `"United States"`) | Omit + log. A `CASE`-style `if/else if` formula reproducing the alias mapping is conceivable but not auto-generated by the CLI today. See BL-072 |
| L26 | Dashboard filter actions / URL actions / parameter actions (`<action>`, non-set) | No interactive cross-viz filter triggering, URL navigation, or parameter-set-on-click in TS Liveboards. Only set actions were previously documented (L8) — filter/URL/parameter actions were undocumented until now | Omit + log |
| L27 | Fiscal-year start setting (`fiscal_year_start` datasource attribute) | No TML construct on the Model carries a non-calendar fiscal year start. ThoughtSpot date functions accept an optional `fiscal` parameter, but nothing populates it from this attribute today | Omit + log. `ts-object-model-coach`'s `time_defaults.fiscal_year_start` field (`model-instructions-schema.md`) is a plausible landing spot for a future coaching-pass integration, but this skill does not wire it up. See BL-072 |

### LOW — Cosmetic or edge-case

| # | Tableau Construct | Limitation | Workaround |
|---|---|---|---|
| L16 | SQL-lookup parameter values | ThoughtSpot `list_config` is static; no live-query capability | Point-in-time snapshot; document staleness |
| L17 | `RUNNING_COUNT` | No `cumulative_count` function | Approximate with `cumulative_sum(1, [sort_attr])` at answer level |
| L18 | Bitmap/image zones | Images not migratable to liveboard tiles | Skipped |
| L19 | Web/extension zones | No equivalent | Skipped |
| L20 | Flipboard/Story interaction | Flip navigation lost | Content salvaged; interaction dropped |
| L21 | Legend zones (the legend UI element) | TS draws its own legends | Skipped. NB: this is the legend *zone* only — a Color *shelf encoding* IS migrated (mapped #119/#121) |
| L22 | `DATEDIFF('week', ...)` boundary semantics | Week-start semantics differ between Tableau and TS | Flag per workbook for manual verification |
| L23 | Manual group value snapshot | `categorical-bin` values from TWB authoring time may not exist in current data | Flag as data-fidelity limitation |
| L29 | DATE_TIME parameter default/range/list values with a time component | ThoughtSpot's parameter `data_type` enum has no DATE_TIME (`_tableau_type_to_ts_param`, `twb.py`), so a `datetime`-typed parameter maps to `DATE`; `_normalize_date_params`/`_reformat_tableau_date` convert `#YYYY-MM-DD[ HH:MM:SS]#` to `MM/DD/YYYY`, silently dropping any `HH:MM:SS` present — the value imports cleanly, just date-only | Flag in the migration report when a DATE_TIME parameter's source value carries a non-midnight time component; document the loss rather than attempt a workaround (no DATE_TIME parameter type exists to migrate to) |

### Notes on limitations

**Week start (BL-334 item 2, ts-cli 0.170.0).** Every mapped row whose output calls `start_of_week`, `day_number_of_week`, `week_number_of_*` or `diff_weeks` (`DATETRUNC('week')`, `DATEPART('week' / 'weekday')`) is built on a Monday week; whether a non-default Model calendar changes these functions is unverified, and `start_of_week` follows the warehouse's `WEEK_START`. The converter emits no calendar argument (the Model's calendar is the default) and flags the assumption in `review_notes` → `validation_warnings` with the shared `formula_week.week_start_note`. Advisory only — the row stays mapped, the status unchanged. Two cases are review-class, not advisory, and set the record's `review_required`: a **known** non-Monday week start (a literal `start_of_week` argument or the datasource's Week start) on `DATETRUNC('week')` / `DATEPART('week')` — the Monday-based output is a known wrong answer (`week_start_mismatch_note`; no shifted form is emitted yet) — and a `DATEDIFF('week')` the converter turned into `diff_days ( … ) / 7`, fractional 7-day spans (`WEEK_DIFF_DAYS_NOTE`, counted at conversion — an exact `DATEDIFF('day', a, b) / 7` source is not flagged; see L22). `validate_pre_import` entries carry `review_required` too. `ISOWEEK`, `ISOYEAR`, `ISOQUARTER` and `WEEK` are skipped as unmapped (they passed through verbatim before). Whether a non-Monday Model calendar changes these functions' compiled SQL is still unprobed (BL-334 items 3–4).

**L1–L3** are truly untranslatable — the functions have no SQL or ThoughtSpot equivalent.
The skill detects them, omits them cleanly, and logs them in the audit report.

**L4** (COLLECTION datasources) is the only HIGH-severity structural gap. Data blending
(#4) handles the common multi-datasource case; COLLECTION is a separate, rarer construct.

**L6–L7** (bare FIRST/LAST) are distinct from LOOKUP(agg, FIRST/LAST) (#68–69) — see
the decision tree in `tableau-formula-translation.md` tiers 5a–6c.

**L9** (pass-through functions) — SQL Passthrough Functions are **enabled by default** in
ThoughtSpot. This is only a limitation if an admin has explicitly turned it off in
Admin > Search & SpotIQ. All pass-through formulas are flagged with `PT1` in the audit
report for visibility. Native alternatives are used wherever possible — SQL pass-through
is the last resort (see the translation priority order in `tableau-formula-translation.md`).
`REGEXP_EXTRACT`/`REGEXP_MATCH`/`REGEXP_REPLACE`/`FINDNTH`/`REPLACE` are CLI-implemented
pass-throughs as of ts-cli v0.81.0 (#126-130 above; `REPLACE` was previously mapped to an
invalid bare `replace(...)` native call — live-confirmed not a real ThoughtSpot function).
`PROPER`/`ASCII`/`CHAR`/`REGEXP_EXTRACT_NTH` are documented in `tableau-formula-translation.md`
as pass-through candidates but the CLI does not implement them (v0.26.0) — it rejects the
formula with a reason instead of emitting the pass-through, so a manual `sql_string_op`/
`sql_bool_op`/`sql_int_op` formula (per that reference) is required.

**L24–L27** are structural/metadata gaps documented here for the first time — hierarchies,
value aliases, non-set dashboard actions, and fiscal-year start were previously absent
from this matrix entirely despite being common in production Tableau workbooks. None of
them break an import; all are logged in the migration report's Limitations section and
left for manual follow-up. See BL-072.
