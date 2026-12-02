<!-- currency: tableau — 2026-11 (2026-11-08: Spatial Functions page re-verified, UNION is the 16th spatial function -- finding 13.15; functions the converter has never seen are skipped by a generic survivor catch against the ThoughtSpot formula catalog, and the census gaps from the Aggregate/Number/String/Date and connector pages (CORR, COVAR(P), VAR(P), STDEVP, PERCENTILE, QUARTER, LOG2, SPACE, COLLECT, GET_JSON_OBJECT, PARSE_URL*, XPATH_*, GROUP_CONCAT, LTRIM/RTRIM_THIS) are recorded unsupported, mappings pending a live check -- BL-460, ts-cli 0.211.0); 2026-10 (2026-10-07: week rows live-verified on se-thoughtspot — DATETRUNC('week') / DATEPART('week') / WEEK() exact for any start day, unknown start = Sunday assumed, ISOWEEK = week_number_of_year (ISO), BL-373/BL-380); 2026-07 (v0.88.0 inverse trig + COT mapped, USERNAME/ISUSERNAME/ISMEMBEROF -> RLS variables); 2026-08-26 function census re-verified page-driven rather than list-driven: spatial corrected 13->15 (PARSE_WKT, NO_CUTOUTS -- finding 13.22, two stale code sites), MODEL_*/SCRIPT_* analytics extensions and HEXBIN* added as untranslatable (13.25/13.27), RANK_PERCENTILE mapped to its NATIVE equivalent (13.26), ATAN2 and DIV now translate (13.27), ISO date-part family documented with the week_number_of_year near-miss warning (13.28) -->

# Tableau → ThoughtSpot Formula Translation

Reference for converting Tableau calculated field expressions to ThoughtSpot TML formula expressions.

---

## Translation Pipeline — Mandatory Execution Order

Apply these transforms in sequence. Each step's output feeds the next. Skipping a step
or reordering causes the errors documented in parentheses. The `ts tableau translate-formulas`
CLI command implements this pipeline automatically.

| Step | Transform | Error if skipped |
|---|---|---|
| P0 | **Comment stripping** (BL-056): remove `//` line comments and `/* … */` blocks (BL-460 review) — never inside a string literal (e.g. URLs) or a `[field]` name | `//` misidentified as an operator; formulas excluded unnecessarily |
| P1 | **Custom SQL Query alias resolution** (BL-057): `[COL (Custom SQL Query N)]` → `[TABLE::COL]` using column-overlap mapping | Formulas referencing CSQ aliases excluded as untranslatable |
| P2 | **No-keyword LOD conversion** (BL-052): `{AGG([col])}` → `group_aggregate(ts_agg([col]), {}, query_filters())` — must run before keyword LOD step | No-keyword LODs excluded as "raw LOD braces" |
| P3 | **Scalar MAX/MIN detection** (BL-055): 2-arg `MAX(a, b)` → `greatest ( a , b )`; `MIN(a, b)` → `least ( a , b )`; 1-arg aggregate preserved | Scalar MAX/MIN misclassified as aggregate or untranslatable |
| P4 | **Date arithmetic rewrite** (BL-054): `DATE([col]) + N` → `add_days(date([col]), N)` | Date ± integer fails — ThoughtSpot does not support arithmetic on dates |
| 1 | **Parameter prefix strip**: `[Parameters].[X]` → `[X]` | "Search did not find 'Parameters'" |
| 2 | **Internal parameter name mapping**: `[Parameter 6]` → `[Engagement Type]` (build mapping from TWB parse: internal name → caption) | Formula references invisible internal names |
| 3 | **Cross-reference resolution**: `[Calculation_*]` → inline expression or display name (via dependency DAG — see tableau-tml-rules.md) | "Search did not find 'Calculation_...'" |
| 3b | **Parameter-name sanitisation** (BL-050 #6): strip characters ThoughtSpot forbids in parameter names (`/ \ : * ? " < > \|`) from parameter captions and rewrite formula references to match — e.g. `[Platform/Placement]` → `[Platform Placement]`. Batch-level: applied right after cross-reference resolution, before the per-formula pipeline runs | Parameter creation fails on forbidden characters; formula references to the un-sanitised name break once the parameter exists under its new name |
| 4 | **LOD conversion**: `{FIXED ...}` → `group_aggregate()` (see LOD section below) | Raw `{FIXED}` syntax fails parse |
| 5 | **TOTAL() conversion**: `TOTAL(SUM([x]))` → `group_aggregate(sum([x]), {}, query_filters())` | "Search did not find 'TOTAL'" |
| 6 | **CASE/WHEN conversion**: `CASE [f] WHEN 'a' THEN x ... END` → `if ([f] = 'a') then x else if ...` | "Search did not find case" — ThoughtSpot has NO native CASE |
| 7 | **IIF conversion**: `IIF(test,a,b)` → `if (test) then a else b` | "Search did not find 'IIF'" |
| 8 | **IF/END conversion**: strip `END` keyword; `ELSEIF` → `else if`; wrap conditions in parens | "Search did not find end" — ThoughtSpot has NO `end` keyword |
| 9 | **INT() conversion**: `INT(x)` → `( if (x >= 0) then floor(x) else ceil(x) )` — **parenthesised** (`INT([x]) * 2` bare doubled only the negative branch) | INT truncates toward zero; TS `to_integer` rounds to nearest |
| 10 | **Function mapping**: apply the full function table below (ZN→ifnull, COUNTD→unique count, etc.) | Wrong function names fail |
| 11 | **Date function mapping**: DATETRUNC→start_of_*, DATEDIFF→diff_* (reversed args), DATEADD→add_*, DATEPART→unit functions | Wrong function names + incorrect argument order |
| 12 | **String concatenation**: `[a] + [b]` (string context) → `concat([a], [b])` | TS `+` is numeric-only — "Search did not find '+ ...'" |
| 12b | **Operator-spacing normalization** (BL-046 #4): insert spaces around binary operators — `[A]-[B]` → `[A] - [B]` | ThoughtSpot's parser requires spaces around operators — "Search did not find ..." |
| 12c | **rank() argument completion** (BL-046 #3): `rank(expr)` (1 arg) → `rank ( expr , 'desc' )` — defaults to Tableau's descending order when unspecified | "Function rank expects 2 arguments, found 1" |
| 13 | **Column scoping**: `[COL]` → `[TABLE::COL]` per model's table set | "Search did not find 'col'" — unscoped refs fail |
| 13b | **ifnull(X, 0) stripping** (BL-046 #1): strip `ifnull(X, 0)` for measures — TS handles NULL aggregation automatically | Unnecessary wrapping; can change AVG semantics (zeros vs excluded NULLs) |
| 13c | **agg_if conversion** (BL-046 #2): `sum(if(cond) then expr [else 0/null])` → `sum_if(cond, expr)` — also count_if, average_if | Missing-else errors; more complex formula than needed |
| 14 | **Mandatory else clause**: every remaining `if/then` MUST have an `else` (type-matched: `else 0` for measures, `else ''` for attributes) | "Unknown data type" or "Expecting a Numeric token" |
| 14b | **`IN (...)` → `in { }`**: rewrite Tableau set-membership `IN (a, b, c)` to ThoughtSpot's curly-brace form; `NOT IN (...)` is left untouched (unsupported — flagged at validation, see below) | "Search did not find 'in ( ...'" — ThoughtSpot requires `in { a , b , c }` |

After all steps, **validate** (`validate_output`): reject any formula still containing
`END`, `CASE`, `WHEN`, `unique_count` (underscore), `date_trunc`, `ELSEIF`, or
`NOT IN (...)` (unsupported — rewrite as negated conditions), plus any surviving call to
an unmapped Tableau function (the unmapped-function list — see "CLI implementation
status" below: `SPLIT`, `REGEXP_EXTRACT_NTH`, `PROPER`, etc., and any `DATEPART`/`DATENAME`/
`DATETRUNC`/`DATEDIFF`/`DATEADD` call whose unit wasn't recognized), and **any other call that
is not a ThoughtSpot function** (the generic survivor catch, BL-460: see "Functions the
converter has never seen" under Untranslatable Patterns). There is **no**
"bare `+` on strings" validation rule — Step 12 rewrites string `+` into `concat()` before
validation runs; a residual, un-rewritten `+` (e.g. a concat operand that is itself a
function call — the operand grammar doesn't yet accept those) surfaces as an import error,
not a validator rejection. Tracked in `docs/backlog.md` (BL-069 follow-ups, "String-concat
operand grammar").

Finally, **after** a formula passes validation, batch-level **formula/column name-clash
renaming** (BL-046 #7 / BL-050 #9) runs: if the formula's display name case-insensitively
collides with a physical column name, it is renamed (`Formula {name}`) and any surviving
cross-references to renamed formulas are rewritten (`apply_name_clash_renames`). Skipping
this causes import failures or a column and formula silently shadowing each other.

### CLI implementation status (v0.26.0)

As of ts-cli **v0.26.0**, the `ts tableau translate-formulas` command implements Step 10's
function table directly (not just documents it) for: `LEFT`, `RIGHT`, `MID`, `UPPER`, `LOWER`,
`STARTSWITH`, `ENDSWITH`, `SQUARE`, `SIGN`, `SIN`, `COS`, `TAN`, `PI`, `RADIANS`, `DEGREES`,
and `DATEPARSE`. Before v0.26.0 these were silent pass-throughs — the Tableau syntax was left
untranslated in the output with no error. Nested same-function calls inside these functions'
arguments (e.g. `UPPER(LEFT(s, 3))`) are translated recursively.

As of ts-cli **v0.88.0**, `ACOS`, `ASIN`, `ATAN`, and `COT` are also implemented (see the
"Inverse trig + COT" entries in the function table below) and removed from
`_UNMAPPED_FUNCTIONS` — they no longer skip with an "unmapped Tableau function" reason.

Also as of ts-cli **v0.88.0**, `USERNAME`, `ISUSERNAME`, and `ISMEMBEROF` are implemented
(see the "User identity → RLS system variables" entry below and the `ISMEMBEROF` note
further down) and removed from `_UNMAPPED_FUNCTIONS`.

Functions with no CLI implementation are **rejected at translate time** instead of being
passed through untranslated: `SPLIT`, `PROPER`, `ASCII`, `CHAR`, `REGEXP_EXTRACT_NTH`,
`MAKEDATE`, `MAKETIME`, `MAKEDATETIME`, `ISDATE`, `FULLNAME`, `ISFULLNAME`, `USERDOMAIN`.
(`FINDNTH`, `REGEXP_MATCH`, `REGEXP_EXTRACT`, and `REGEXP_REPLACE` were rejected here too
before ts-cli v0.81.0 — see the pass-through note below; they are now mapped, not rejected.
`USERNAME`/`ISUSERNAME` were rejected here too before ts-cli v0.88.0 — see above; they are
now mapped, not rejected. `FULLNAME`/`ISFULLNAME` stay rejected — no confirmed ThoughtSpot
display-name variable exists. `USERDOMAIN` stays rejected — `ts_email_domain` is a candidate
but the domain-only-vs-full-email value shape is unverified. See BL-071.)
The same fail-loud treatment applies to all five date converters (`DATEPART`, `DATENAME`,
`DATETRUNC`, `DATEDIFF`, `DATEADD`) when the unit isn't in that function's unit map — the
call is left in place rather than mapped to a fabricated ThoughtSpot function name (e.g.
`minute()`, `diff_fortnights()`, `add_quarters()`, `start_of_hour()` do not exist). In every
case, `validate_output` flags the surviving call as `unmapped Tableau function: X` and the
formula is skipped with that reason instead of failing import with an opaque TML error.
As of ts-cli **v0.211.0** (BL-460) the contract no longer depends on these lists: any call
left in the output that is not a ThoughtSpot function is skipped as `untranslated Tableau
function: X` (see "Functions the converter has never seen" under Untranslatable Patterns).

As of ts-cli **v0.28.1**, the full 13-function Tableau spatial set (`MAKEPOINT`, `MAKELINE`,
`DISTANCE`, `BUFFER`, `AREA`, `INTERSECTS`, `LENGTH`, `SHAPETYPE`, `OUTLINE`, `DIFFERENCE`,
`INTERSECTION`, `SYMDIFFERENCE`, `VALIDATE` — see "Geospatial Policy" below) and the
embedded-RLS user-attribute family (`USERATTRIBUTE`, `USERATTRIBUTEINCLUDES`) are also
rejected at translate time. Previously only the classic 5 spatial functions were documented
here as untranslatable and none of the 13 was actually enforced in `_UNMAPPED_FUNCTIONS` —
the other 8 silently passed through untranslated and failed import opaquely. `USERATTRIBUTE`/
`USERATTRIBUTEINCLUDES` were not handled anywhere before v0.28.1. See BL-071 for the
ABAC `ts_var()` translation candidate for the user-attribute family.

As of ts-cli **v0.81.0**, a LOD keyword whitespace bug is fixed: `{FIXED: agg}` /
`{INCLUDE: agg}` / `{EXCLUDE: agg}` (no space before the colon) previously fell
through the keyword regex (which required at least one whitespace character after
the keyword) and silently emitted invalid `{ FIXED }` TML syntax; the regex now
tolerates zero-or-more whitespace before the colon.

Also as of ts-cli **v0.81.0**, `REGEXP_EXTRACT`, `REGEXP_MATCH`, `REGEXP_REPLACE`, and
`FINDNTH` are wired into `map_functions()` (see the pass-through table below — the
templates there are used verbatim) and removed from `_UNMAPPED_FUNCTIONS`; they no
longer skip with an "unmapped Tableau function" reason. `REGEXP_EXTRACT_NTH` has no
documented pass-through template and remains rejected at translate time.

Also as of ts-cli **v0.81.0**, `REPLACE` is re-mapped: it previously translated to a
bare `replace(...)` call, which is **not a valid ThoughtSpot formula function**
(live-confirmed) — it now uses the same `sql_string_op` pass-through form as its
regex siblings above.

### CLI command

```bash
ts tableau translate-formulas \
  --input classification.json \
  --output formulas_translated.json \
  --datasource prod_ds \
  --table-columns table_columns.json \
  --parameters parameters.json \
  --param-map param_map.json \
  --calc-map calc_map.json \
  --csq-map csq_to_table.json \
  --date-columns START_DATE,END_DATE,SHIP_DATE
```

See `tools/ts-cli/README.md` for full option reference.

---

## Parameter Name Conflicts

A ThoughtSpot model parameter name MUST NOT collide with any formula column name.
When a parameter and formula share the same name (e.g., both called "Metric"):

- If the formula is a **pass-through** (just returns the parameter value: `[Metric]`),
  **omit the formula entirely** — consumers can reference the parameter directly.
- If the formula is **substantive** (uses the parameter in a computation), **rename the
  formula** by appending a suffix: `Metric Selection` or `Selected Metric`. Every other
  formula's reference to it must use the new name. Rename it **before** Tableau references
  resolve: once a calc reference and a `[Parameters].[…]` reference have both become
  `[Metric]`, a reference left on the old name binds to the parameter and returns a wrong
  number with no error (BL-668). `build-model` does this.

Detect conflicts before TML generation and resolve them. An unresolved collision
causes import failure with no clear error message. The `ts tableau translate-formulas`
command detects pass-through conflicts automatically and skips them.

---

## Function Mapping

| Tableau | ThoughtSpot | Notes |
|---|---|---|
| `IF cond THEN a ELSE b END` | `if ( cond ) then a else b` | Parentheses required around condition. **Followed by an operator** (`IF … END + 1`), the whole block is grouped: `( if ( cond ) then a else b ) + 1`, because ThoughtSpot's `else` is greedy (BL-632, BL-649); a grouped block with no `ELSE` gets `else null`, Tableau's own result |
| `ELSEIF` | `else if` | Two words in ThoughtSpot |
| `CASE [f] WHEN 'a' THEN 1 ... END` | `if ( [f] = 'a' ) then 1 else if ...` | No native CASE; expand to if/else chain. Grouped when an operator follows, as `IF` (BL-649) |
| `IFNULL(a, b)` | `ifnull ( a , b )` | Direct mapping |
| `ISNULL(a)` | `isnull ( a )` | Maps to `isnull()` — NOT `= ''` (different semantics) |
| `ZN(a)` | `ifnull ( a , 0 )` | |
| `CONTAINS(a, b)` | `contains ( a , b )` | **Case semantics differ (BL-333):** ThoughtSpot's native form is case-insensitive — it lowercases both sides at compile time (live-verified 2026-10-06, se-thoughtspot; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-comparison-is-case-insensitive)) — while Tableau's own string functions are case-sensitive when the source is (e.g. a live Snowflake connection under its default collation). Exact only on data of consistent case; the translator is unchanged. |
| `LEFT(s, n)` | `substr ( s , 0 , n )` | ThoughtSpot uses 0-based indexing |
| `RIGHT(s, n)` | `substr ( s , strlen ( s ) - n , n )` | |
| `MID(s, start, len)` | `substr ( s , start - 1 , len )` | Adjust for 0-based indexing |
| `LEN(s)` | `strlen ( s )` | |
| `FIND(s, sub)` | `strpos ( s , sub )` | 1-based, returns 0 when absent — identical contract to Tableau FIND, so `FIND(...) > 0` idioms translate unchanged (live-verified 2026-06-13, se-thoughtspot: strpos('needle_haystack','needle')=1, not-found=0). NOTE: official TS docs describe strpos as 0-based/−1 — live behavior differs; trust this entry. **Case semantics differ (BL-333):** ThoughtSpot's native form is case-insensitive — it lowercases both sides at compile time (live-verified 2026-10-06, se-thoughtspot; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-comparison-is-case-insensitive)) — while Tableau's own string functions are case-sensitive when the source is (e.g. a live Snowflake connection under its default collation). Exact only on data of consistent case; the translator is unchanged. |
| `REPLACE(s, old, new)` | `sql_string_op ( "REPLACE({0}, {1}, {2})" , s , old , new )` | Bare `replace(...)` is NOT a valid ThoughtSpot formula function (live-confirmed; **re-confirmed 2026-07-29, se-thoughtspot — BL-170**) — scalar pass-through (PT1), CLI-translated (v0.81.0). See "Pass-Through Fallback" below |
| `UPPER(s)` | `sql_string_op ( "UPPER({0})" , s )` | No native upper/lower in ThoughtSpot — scalar pass-through (PT1) |
| `LOWER(s)` | `sql_string_op ( "LOWER({0})" , s )` | No native upper/lower in ThoughtSpot — scalar pass-through (PT1) |
| `TRIM(s)` | `sql_string_op ( "TRIM({0})" , s )` | Bare `trim(...)` is NOT a valid ThoughtSpot formula function — live-verified 2026-07-29, se-thoughtspot (BL-170): rejected with `Search did not find "trim ("`, the same signature as `upper`/`lower`. Scalar pass-through (PT1). |
| `LTRIM(s)` | `sql_string_op ( "LTRIM({0})" , s )` | No native `ltrim` (live-verified 2026-07-29, se-thoughtspot — BL-170) — scalar pass-through (PT1) |
| `RTRIM(s)` | `sql_string_op ( "RTRIM({0})" , s )` | No native `rtrim` (live-verified 2026-07-29, se-thoughtspot — BL-170) — scalar pass-through (PT1) |
| `SPLIT(s, delim, n)` | Use `substr`/`strpos` combination | No direct equivalent; chain: Tableau `SPLIT` → Snowflake `SPLIT_PART` → ThoughtSpot `substr`/`strpos` |
| `REGEXP_EXTRACT(s, pat)` | `sql_string_op ( "REGEXP_SUBSTR({0}, {1})" , s , pat )` | No native regex — scalar pass-through (PT1), CLI-translated (v0.81.0) |
| `REGEXP_MATCH(s, pat)` | `sql_bool_op ( "REGEXP_LIKE ({0}, {1})" , s , pat )` | No native regex; returns boolean — scalar pass-through (PT1), CLI-translated (v0.81.0) |
| `REGEXP_REPLACE(s, pat, r)` | `sql_string_op ( "REGEXP_REPLACE({0},{1},{2})" , s , pat , r )` | No native regex — scalar pass-through (PT1), CLI-translated (v0.81.0) |
| `FINDNTH(s, sub, n)` | `sql_int_op ( "REGEXP_INSTR({0},{1},1,{2})" , s , sub , n )` | No native nth-occurrence — scalar pass-through (PT1), CLI-translated (v0.81.0) |
| `DATEDIFF('day', a, b)` | `diff_days ( b , a )` | **Arg order reversed vs Tableau.** TS `diff_*` takes `(end, start)` (see formula-patterns.md "Argument order note"); Tableau `DATEDIFF(unit, start, end)` returns end−start. Same flip for `diff_months`, `diff_years`, `diff_time` (seconds). `'hour'`/`'minute'` → `diff_time ( b , a ) / 3600` / `/ 60`. `'week'` → `diff_days ( b , a ) / 7` ⚠ flag: boundary-crossing + week-start semantics differ from Tableau — verify per workbook. |
| `DATETRUNC('month', d)` | `start_of_month ( d )` | Also `start_of_quarter`, `start_of_year` |
| `DATETRUNC('week', d [, start_of_week])` | Monday: `start_of_week ( d )`; Sunday (also the **assumed** start when none is recorded): `add_days ( date ( d ) , 0 - mod ( day_number_of_week ( d ) , 7 ) )`; Saturday: `add_days ( date ( d ) , 0 - mod ( day_number_of_week ( d ) + 1 , 7 ) )`; other days via `mod` (`formula_week.ts_week_start`) | Week start, in order: a literal `start_of_week`; else the datasource's Week start; else **Sunday, assumed**, as for `DATEPART('weekday')`. Tableau writes the datasource Week start only when the author changed it, and the en-US default is Sunday. The assumption is counted in `stats.weekday_week_start_assumed` and surfaced as a review note and pre-import warning (advisory). The non-Monday form is rebuilt from the fixed `day_number_of_week`, **not** by shifting `start_of_week`: `add_days ( start_of_week ( add_days ( d , 1 ) ) , -1 )` was exact on se-thoughtspot, but `start_of_week` compiles to `DATE_TRUNC(week, d)`, and under Snowflake `WEEK_START = 7` that shift returns Saturday. `date ( … )` casts a genuine DATETIME to a date (`date ( now ( ) )` → `CAST(… AS date)`). Live-verified for all seven start days on 120 dates, 2026-10-07 (BL-373, ts-cli 0.174.0). A field/parameter start is left untranslated. The week note says "exact week start (<day>)" for these forms; only `start_of_week` keeps the Monday-assumption wording |
| `DATETRUNC('day', d)` | `date ( d )` | Truncating to day is just the date part — ThoughtSpot has no separate `start_of_day` function |
| `DATETRUNC('week', TODAY()) + 1` | `add_days ( <the DATETRUNC('week') form above, over today ()> , 1 )`, e.g. `add_days ( start_of_week ( today () ) , 1 )` for a Monday start | Do NOT use + operator on dates |
| `DATETRUNC([Grain Parameter], d)` (grain is a **parameter**, not a literal) | dispatch on the parameter's value | ThoughtSpot has no `date_trunc`-style function that takes a *variable* grain. The parameter driving it is almost always a small fixed list (Month/Quarter/Year) — dispatch with `if/else-if`: `if ( [Grain Parameter] = 'Month' ) then start_of_month ( d ) else if ( [Grain Parameter] = 'Quarter' ) then start_of_quarter ( d ) else if ( [Grain Parameter] = 'Year' ) then start_of_year ( d ) else null`. Same technique for a paired `DATENAME`-based label formula, using `month()`/`quarter_number()`/`year()` + `concat()`/`to_string()`. Don't default to omit-and-log just because the grain is dynamic — this is reconstructible (live-verified on a Tableau migration, 2026-10-14; 22 formulas in this and the `WINDOW_AVG`/`WINDOW_STDEV` family below, previously reported "untranslatable," all reconstructed this way). **Don't assume a convention — check an *already-working sibling formula*** that references the same parameter for the actual runtime value/casing this cluster uses, and dispatch on whatever that sibling formula actually compares against. **Unverified, see BL-582**: whether a CHAR list parameter's runtime value is the migrated `display_name` or Tableau's internal `list_config.value` is an open question — the translator currently compares on the internal value, which may or may not match what the cluster actually resolves at query time; don't state either as settled until BL-582's live probe confirms it, and let the sibling formula's own (already-working) comparison be the guide, not this doc's assumption. `DATEADD([Grain Parameter], n, d)` with a dynamic unit needs the identical dispatch, substituting `add_months`/`add_years` (note **`add_quarters` does not exist** — use `add_months(d, n*3)`). |
| `DATEADD('day', n, d)` | `add_days ( d , n )` | Also `add_months`, `add_years` |
| `DATEPART('month', d)` | `month_number ( d )` | Also `day()` (day of month), `year`, `quarter_number`, `day_number_of_week`, `day_number_of_quarter`, `day_number_of_year` |
| `DATENAME('month', d)` | `month ( d )` | Returns month name (e.g. "January"). Use `month_number()` if numeric value needed |
| `TODAY()` | `today ()` | |
| `NOW()` | `now ()` | |
| `DATE(d)` | `date ( d )` | Does not accept string literals |
| `YEAR(d)` | `year ( d )` | |
| `MONTH(d)` | `month_number ( d )` | |
| `DAY(d)` | `day ( d )` | **`day_number_of_month` does not exist** (verified 2026-06-13). `day()` extracts day-of-month. Related: `day_number_of_week`, `day_number_of_quarter`, `day_number_of_year` do exist. |
| `INT(x)` | `( if ( x >= 0 ) then floor ( x ) else ceil ( x ) )` — parenthesised: an `if` runs to the end of the formula, so a bare one swallows a following `* 2` (fixed ts-cli 0.165.0, #579 review) | Tableau INT truncates toward zero; `to_integer`/`round` round to nearest (live-verified 2026-06-13: to_integer(8.6)=9, to_integer(-9.7)=-10) so a composite is required. ⚠ floor/ceil names pending live verification (P11/P12) — flag on first use. |
| `FLOAT(x)` | `to_double ( x )` | See formula-patterns.md (to_double). `x * 1.0` breaks for string inputs Tableau accepts. |
| `STR(x)` | `to_string ( x )` | |
| `[a] + [b]` (string concat) | `concat ( [a] , [b] )` | ThoughtSpot uses `concat()` for strings — the `+` operator is numeric-only and **fails on strings** (*"Search did not find '+ ...'"*). Tableau overloads `+` for both; rewrite every string `+` as `concat()`. E.g. `STR(ROUND(x,2)) + '%'` → `concat ( to_string ( round ( x , 0.01 ) ) , '%' )`. |
| `ABS(x)` | `abs ( x )` | |
| `ROUND(x, n)` | `round ( x , 10^-n )` | Tableau's `n` is decimal places; ThoughtSpot's 2nd arg is a rounding **increment** — `ROUND(x, 2)` → `round ( x , 0.01 )`, `ROUND(x, 0)` → `round ( x , 1 )`, `ROUND(x, -2)` → `round ( x , 100 )`. A non-literal `n` → `sql_double_op ( "ROUND({0}, {1})" , x , n )`. Copying `n` across rounds to the nearest multiple of `n` (`round(1234.5678, 2)` = 1234); `round(x, 0)` is NULL (BL-331, live-probed 2026-10-06) |
| `CEILING(x)` | `ceil ( x )` | |
| `FLOOR(x)` | `floor ( x )` | |
| `LOG(x)` | `log10 ( x )` | |
| `LN(x)` | `ln ( x )` | |
| `POWER(x, n)` | `pow ( x , n )` | |
| `SQRT(x)` | `sqrt ( x )` | |
| `MIN(a, b)` (scalar, 2-arg) | `least ( a , b )` | ThoughtSpot `min` is aggregate-only; `least()` is the direct scalar two-value equivalent. See "Scalar MAX/MIN detection" below |
| `MAX(a, b)` (scalar, 2-arg) | `greatest ( a , b )` | ThoughtSpot `max` is aggregate-only; `greatest()` is the direct scalar two-value equivalent. See "Scalar MAX/MIN detection" below |
| `MAX(expr, 0)` (clamp to zero) | `greatest ( expr , 0 )` | Common shorthand — defensive null/negative guard. `greatest()` handles this directly; no `if/then/else` rewrite needed, even when `expr` is a CASE/IF (the pipeline translates `expr` in place, inside the `greatest(...)` call) |
| `COUNTD(x)` | `unique count ( x )` | Aggregate only |
| `AVG(x)` | `average ( x )` | Aggregate only |
| `ATTR(x)` | `x` | No equivalent; just reference the column |
| `IIF(test, a, b)` | `if ( test ) then a else b` | Tableau's inline if; chain: Tableau `IIF` → Snowflake `IFF` → ThoughtSpot `if/then/else`. Grouped when an operator follows (`IIF(…) + 1` → `( if … ) + 1`, BL-649) |
| `SIGN(x)` | `if ( x > 0 ) then 1 else if ( x < 0 ) then -1 else 0` | No direct `sign()` in ThoughtSpot |
| `SQUARE(x)` | `pow ( x , 2 )` | |
| `STDEV(x)` | `stddev ( x )` | Aggregate only |
| `MEDIAN(x)` | `median ( x )` | Aggregate only |
| `DATEPART('dayofyear', d)` | `day_number_of_year ( d )` | |
| `DATEPART('weekday', d [, start_of_week])` | `( mod ( day_number_of_week ( d ) , 7 ) + 1 )` for a Sunday week start; `day_number_of_week ( d )` for Monday; other days via `mod` | **Not `day_of_week`** — that returns the day NAME, and Tableau returns an integer "1-7" from the week start ([date functions](https://help.tableau.com/current/pro/desktop/en-us/functions_functions_date.htm)). ThoughtSpot `day_number_of_week` is fixed 1 = Monday (live-verified 2026-10-06). Week start, in order: a literal `start_of_week` argument; else the datasource's Date Properties **Week start**, which `parse_twb` reads from `<date-options start-of-week='…'/>` (written only when the author changed it — attribute name from field workbooks, no repo fixture carries it); else **Sunday, assumed** — Tableau would use the author's locale ("Sunday … in the US, … Monday … in the EU", [Date Properties](https://help.tableau.com/current/pro/desktop/en-us/date_properties.htm)), which the file does not record. An assumed start is surfaced on the formula (`review_notes`), counted in `stats.weekday_week_start_assumed`, and reported by build-model as a pre-import validation warning on that formula. The same rule applies to `DATETRUNC('week')`, `DATEPART('week')` and `WEEK()` since ts-cli 0.174.0. A field/parameter start day is left untranslated and flagged. BL-334, ts-cli 0.156.2 (`formula_common.ts_weekday_number`) |
| `DATEPART('iso-weekday', d)` / `ISOWEEKDAY(d)` | `day_number_of_week ( d )` | Clean rename: Tableau ISO weekday is "1-7, start of week is always Monday" ([date functions](https://help.tableau.com/current/pro/desktop/en-us/functions_functions_date.htm)), ThoughtSpot fixed 1 = Monday (live-verified 2026-10-06). BL-334, ts-cli 0.156.2 |
| `DATEPART('hour', d)` | `hour_of_day ( d )` | |
| `DATEPART('quarter', d)` | `quarter_number ( d )` | |
| `DATEPART('week', d [, start_of_week])` / `WEEK(d)` | Sunday start: `( floor ( ( day_number_of_year ( d ) - 1 + mod ( day_number_of_week ( start_of_year ( d ) ) , 7 ) ) / 7 ) + 1 )`; Monday: the same with `( day_number_of_week ( start_of_year ( d ) ) - 1 )`; other days via `mod` (`formula_week.ts_week_of_year_jan1`) | **Not `week_number_of_year`** — that is the ISO-8601 week (Thursday rule), while Tableau's week 1 is the week containing January 1 (its `ww` runs 1-54). Under a Monday start they disagree for **whole years**, not just boundary days: every date of 2021, 2022, 2023 and 2027 was one lower in `week_number_of_year` (Jan 1 on a Friday, Saturday or Sunday), and Dec 30 2019 was 1 against Tableau's 53 (live-verified on 120 dates 2026-10-07, [probe record §8](../../../docs/reviews/2026-10-06-formula-semantics-probes.md#8-week-truncation-week-numbering-week_start-and-custom-calendars-bl-373-bl-380-bl-334-items-34)). Week start, in order: a literal `start_of_week`; else the datasource's Week start; else **Sunday, assumed**, as for `DATEPART('weekday')` and `DATETRUNC('week')`, with the same advisory note. A field/parameter start is left untranslated. BL-380, ts-cli 0.174.0 |
| `DATEPART('iso-week', d)` / `ISOWEEK(d)` | `week_number_of_year ( d )` | Exact: `week_number_of_year` compiles to the ISO-8601 Thursday rule and matched Python `isocalendar()` on all 120 probed dates around six year boundaries (2026-10-07). BL-380, ts-cli 0.174.0 |
| `EXP(n)` | `exp ( n )` | |
| `SIN(n)` / `COS(n)` / `TAN(n)` | `sin ( n )` / `cos ( n )` / `tan ( n )` | **Radians on both sides** — ThoughtSpot trigonometry is in radians, like Tableau's (`sin ( 30 )` compiles to `SIN(30)` = −0.988, live se-thoughtspot 2026-10-07, [probe record §7](../../../docs/reviews/2026-10-06-formula-semantics-probes.md#7-division-null-and-concat-safe_divide-nullif-concat)). **Corrected ts-cli 0.165.0 (BL-364):** this row said ThoughtSpot trig was in degrees and converted by `* 180 / π` — an unprobed assumption, wrong for every non-zero input |
| `ACOS(n)` / `ASIN(n)` / `ATAN(n)` | `acos ( n )` / `asin ( n )` / `atan ( n )` | Return radians on both sides (`asin ( 0.5 )` = 0.5236, live 2026-10-07). Was `* π / 180` until ts-cli 0.165.0 (BL-364). CLI-translated (v0.88.0, BL-072) |
| `COT(n)` | `( 1 / tan ( n ) )` | No native `cot()` — composites off `tan`, matching Tableau's own `COT(n) = 1/tan(n)`. Radians (BL-364). At `n = 0` ThoughtSpot's NULL-safe `/` gives NULL; Tableau returns NULL or infinity by data source (BL-370). CLI-translated (v0.88.0, BL-072) |
| `DATEPARSE(format, s)` | `to_date ( s , format )` | **Args flipped.** ThoughtSpot `to_date` accepts both `yyyy-MM-dd`-style and strptime `%Y-%m-%d` tokens (both validate live; `%`-codes are the documented canonical form). For common date patterns pass the Tableau format string through unchanged; for time components use strptime. Date-only (drops time). |
| `DATETIME(expr)` | `sql_date_time_op ( "TO_TIMESTAMP({0})" , expr )` | Cast to a timestamp: scalar pass-through (PT1), verified on se-thoughtspot 2026-06-15. CLI-translated as of ts-cli **v0.211.0** (BL-460 review); before that the call passed through verbatim. **Only over a `[field]` or a date expression** (`DATE(…)`, `DATEADD(…)`, `TODAY()`, …): Tableau reads a **number** as days since 1899-12-30, but `TO_TIMESTAMP` reads it as seconds since 1970, and a **string** is parsed by the warehouse's own format rules — so a number, a string literal or arithmetic is skipped for review (BL-460 re-review). Over a numeric column the same mismatch applies: check the column's type. On a column that is already a datetime, a hand edit can reference it directly |
| `STARTSWITH(s, sub)` | `strpos ( s , sub ) = 1` | No native `starts_with`. strpos is 1-based so a true prefix is position 1 (live-verified 2026-06-13, **re-confirmed 2026-07-29 — BL-170**, se-thoughtspot; the composition itself also imports clean). **Case semantics differ (BL-333):** ThoughtSpot's native form is case-insensitive — it lowercases both sides at compile time (live-verified 2026-10-06, se-thoughtspot; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-comparison-is-case-insensitive)) — while Tableau's own string functions are case-sensitive when the source is (e.g. a live Snowflake connection under its default collation). Exact only on data of consistent case; the translator is unchanged. |
| `ENDSWITH(s, sub)` | `substr ( s , strlen ( s ) - strlen ( sub ) , strlen ( sub ) ) = sub` | No native `ends_with` (**re-confirmed 2026-07-29, se-thoughtspot — BL-170**; the composition itself also imports clean); mirrors the `RIGHT(s, n)` idiom above |
| `PI()` | `sql_double_op ( "PI()" )` | No native `pi()` — the warehouse's own double (a zero-argument template is accepted, live 2026-10-07). **Changed ts-cli 0.165.0 (BL-364):** the 15-digit literal lost precision, and a literal-over-literal division of it is fixed-point at scale 6 (BL-365) |
| `RADIANS(n)` | `( ( n * sql_double_op ( "PI()" ) ) / 180 )` | No native `radians()`. Native arithmetic, so it works over an aggregate. **The product is bracketed:** ThoughtSpot reads `a * b / c` as `a * ( b / c )` (BL-365, live 2026-10-07) |
| `DEGREES(n)` | `( ( n * 180 ) / sql_double_op ( "PI()" ) )` | No native `degrees()`; bracketed, as `RADIANS`. `n * 180 / 3.14159…` was read as `n * ( 180 / 3.14159… )` and lost seven digits (BL-364, BL-365) |

### Scalar MAX/MIN detection

Tableau's `MAX()` and `MIN()` are **overloaded** — one-arg is aggregate (`MAX([col])`),
two-arg is scalar (`MAX(a, b)` — returns the greater of two values). ThoughtSpot's `max()`
and `min()` are aggregate-only, but ThoughtSpot has direct scalar equivalents —
`greatest()` and `least()`. The pipeline must distinguish the two forms:

**Detection:** count the top-level arguments (commas not inside nested parentheses). If
exactly 2 arguments → scalar → rewrite `MAX(a, b)` to `greatest ( a , b )` and `MIN(a, b)`
to `least ( a , b )`. If 1 argument → aggregate → translate to `max()` / `min()` as normal.

**Common shorthand — `MAX(expr, 0)` / `MIN(expr, 0)`** (clamp to zero) needs **no special
case** — `greatest ( expr , 0 )` / `least ( expr , 0 )` handles it directly. `expr` is
translated in place by the rest of the pipeline (CASE/WHEN → if/else-if, mandatory `else`
clause, etc.) exactly as it would be on its own — no manual rewrite or duplicated
expression tree is needed:

```
# Tableau — defensive guard: never return negative / null
MAX(CASE [Param] WHEN 'Sales' THEN [SALES_FORECAST]
                 WHEN 'Revenue' THEN [REVENUE_FORECAST] END, 0)

# ThoughtSpot — greatest() wraps the CASE→if/else-if chain; the mandatory
# else-clause step (Step 14) supplies "else 0" on the inner chain automatically
greatest ( if ( [Param] = 'Sales' ) then [t::SALES_FORECAST]
           else if ( [Param] = 'Revenue' ) then [t::REVENUE_FORECAST]
           else 0 , 0 )
```

⚠ live-verify: `greatest()`/`least()` are documented ThoughtSpot functions (see
`thoughtspot-formula-patterns.md`) and the CLI has emitted this rewrite since ts-cli
v0.17.0 with unit-test coverage (`test_tableau_translate.py::TestConvertScalarMaxMin`),
but no `open-items.md` or backlog entry records a **live-instance** import/query check of
this specific Tableau-scalar-MAX/MIN-to-`greatest`/`least` rewrite — verify on the next
live Tableau migration run.

### Year-over-year / period comparisons — make them dynamic, don't copy hardcoded years

Tableau workbooks routinely **hardcode** the comparison years because the author froze them to
the data they had — e.g. `IF YEAR([Order Date]) = 2019 THEN [Sales] END` ("previous year") and
`= 2020` ("current year"). A literal translation bakes in 2019/2020 forever. Prefer the
**dynamic, relative-to-today** form so the calc keeps working as data rolls forward:

| Intent | Hardcoded (as authored) | Dynamic ThoughtSpot |
|---|---|---|
| Current-year measure | `if ( year([d]) = 2020 ) then [m] else 0` | `sum ( if ( year ( [t::d] ) = year ( today ( ) ) ) then [t::m] else 0 )` |
| Prior-year measure | `if ( year([d]) = 2019 ) then [m] else 0` | `sum ( if ( year ( [t::d] ) = year ( add_years ( today ( ) , -1 ) ) ) then [t::m] else 0 )` |

**Surface the data-fidelity tradeoff (don't switch silently).** Dynamic-to-`today()` is correct
for a live/refreshing source, but returns **0 / N/A on a frozen demo dataset** whose latest year
is in the past (e.g. 2019–2020 data when `today()` is 2026). When the workbook's data doesn't
reach the current year, tell the user and offer: (a) keep dynamic (correct for production, empty
on this demo), or (b) anchor to the dataset's actual latest year so it demos now. Note that
`max([date])` is **not** allowed inside a formula filter, so "latest year in data" can't be
expressed as `year(max([d]))` in the conditional — anchoring means a literal year.

### NULL in IF/THEN/ELSE conditions — matches Tableau, don't auto-guard

ThoughtSpot compiles `if ( cond ) then a else b` to a SQL `CASE WHEN cond THEN a ELSE b END`
pushed down to the warehouse. When the condition references a NULL (e.g. `[x] >= 5000` where
`[x]` is NULL), the comparison is unknown — not TRUE — so the row falls into the **ELSE**
branch. This is standard SQL `CASE` semantics, consistent across warehouses (Snowflake,
BigQuery, Databricks, Redshift). *(Confirmed live 2026-06-12: the generated SQL is
`CASE WHEN NULL >= 5E3 THEN 'High' ELSE 'Low' END` → returns the ELSE value.)*

**Tableau behaves identically** — `IF [x] >= 5000 THEN a ELSE b END` also routes NULL rows to
ELSE. So a **literal translation is faithful** and preserves the workbook's original behavior.
**Do not auto-insert a NULL guard** — adding `if ( isnull([x]) ) then ... else ...` would
*change* the result relative to the source workbook.

Treat NULL-guarding as an **opt-in correction**: only add it when the user explicitly wants to
fix latent NULL mis-classification in the original (e.g. keep NULLs as NULL rather than 'Bronze').
This is warehouse-`CASE` behavior, so the same reasoning applies to the SV/MV converters.

---

## Division-by-zero (MANDATORY for every translated ratio)

Tableau returns NULL on division by zero; raw `/` pushed to the warehouse errors the whole
answer (Snowflake: "Division by zero"). Every translated division gets one of:

| Fidelity | Form | Caveat |
|---|---|---|
| Closest to Tableau | `if ( [b] = 0 ) then null else [a] / [b]` | Exact NULL semantics |
| Shorter | `safe_divide ( [a] , [b] )` | Function live-verified 2026-06-13 (se-thoughtspot). Returns **0**, not NULL, on zero divisor (formula-patterns.md) — flag if downstream logic distinguishes 0 from NULL. |

---

## ThoughtSpot Formula Syntax Rules

1. **Spaces around operators and parentheses** — `if ( a = b ) then c else d` (not `if(a=b)`)
2. **String literals** — `'value'`; a value holding a quote is **double-quoted**, `"it's"`. ThoughtSpot reads `'it''s'` as two quotes, and `'it\'s'` fails to parse before a space (BL-365, live 2026-10-07; [formula reference, String Literals](../../schemas/thoughtspot-formula-patterns.md#string-literals)). A backslash is doubled. The translator prints every literal this way (`formula_text.ts_string_literal`)
8. **Bracket a product under a division** — `( [a] * [b] ) / [c]`: ThoughtSpot reads `[a] * [b] / [c]` as `[a] * ( [b] / [c] )`, and a division of two integers is fixed-point at scale 6 (BL-365). The translator does it in its last step
3. **Square brackets for column references** — `[table::column]` or `[formula_id]`
4. **Boolean literals** — lowercase `true` / `false`
5. **Boolean operators** — `and`, `or`, `not` (lowercase)
6. **No semicolons or statement terminators**
7. **`to_date()` requires exactly 2 arguments** — `to_date ( '2019-07-31' , 'yyyy-MM-dd' )`
9. **Every branch of an if/else-if chain must return the same type.** Mixing a boolean
   branch with a string `else ''` (or a numeric `else 0` tacked onto an otherwise-string
   chain) fails with an unrelated-looking error (*"Expecting a Text token"*). When
   Tableau's source `CASE` had no `ELSE` at all (implicit `NULL`), pick an else value
   matching the **other branches'** type — don't default to an arbitrary placeholder.
   Synthetic example: an `if [tier] = 'A' then true else if [tier] = 'B' then true else ''`
   chain breaks because the first two branches are boolean and the trailing `else ''` is a
   string; it should be `else false` instead.

### Don't create redundant pass-through formulas

A Tableau workbook often has calculated fields that **just restate a physical column** —
`Total sales = SUM([Sales])`, `Monthly sales = [Sales]` (or a tautological `IF` that reduces to
`[Sales]`). In ThoughtSpot the physical `Sales` column is already a measure that aggregates as
`sum` by default, so these formulas add a duplicate that means the same thing. **Detect and
drop them:**
- A formula whose expression is exactly `SUM([col])` / `AVG([col])` / `[col]` of an existing
  physical column (no other transformation) → **don't create it; use the physical column**
  (e.g. reference `[Sales]` directly). Repoint anything that referenced the formula at the
  physical column.
- Two formulas that reduce to the **same expression** → keep **one**, drop the rest.
- **Note each collapse in the migration report** (status ⊘ "redundant — use physical `[col]`")
  so the reviewer sees the field wasn't lost, just deduplicated.

Keep the formula only when it adds something the physical column can't express (a different
aggregation surfaced as its own column, a rename the rest of the model depends on, etc.).

---

## LOD Expressions → `group_aggregate()`

Tableau Level of Detail (LOD) expressions map to ThoughtSpot's `group_aggregate()`
function. Chain: Tableau LOD → Snowflake `OVER (PARTITION BY ...)` → ThoughtSpot
`group_aggregate()`. See `ts-snowflake-formula-translation.md` "Level of Detail (LOD)
Functions" for the full `group_aggregate` reference.

| Tableau LOD | ThoughtSpot | Notes |
|---|---|---|
| `{FIXED [dim] : SUM([col])}` | `group_aggregate ( sum ( [table::col] ) , { dim } , {} )` | Fixed grain — partitions by the listed dimension(s) |
| `{FIXED [d1], [d2] : AVG([col])}` | `group_aggregate ( average ( [table::col] ) , { d1 , d2 } , {} )` | Multiple dimensions in partition |
| `{INCLUDE [dim] : SUM([col])}` | `group_aggregate ( sum ( [table::col] ) , query_groups () + { dim } , query_filters () )` | Adds dimension to whatever the query already groups by |
| `{EXCLUDE [dim] : SUM([col])}` | `group_aggregate ( sum ( [table::col] ) , query_groups () - { dim } , query_filters () )` | Removes dimension from the query's grouping |
| `{FIXED : MAX([col])}` (no dims) | `group_aggregate ( max ( [table::col] ) , { } , { } )` | Grand FIXED — single scalar across entire dataset (e.g. global max date). Same as no-keyword form below. |
| `{SUM([col])}` (no LOD keyword) | `group_aggregate ( sum ( [table::col] ) , {} , query_filters () )` | Grand total — no partitioning. **Default to `query_filters()`** so the result respects the user's search filters (see "No-keyword LOD filter context" below). Use `{}` only when the formula must ignore filters (rare). ⚑ **Flag for user review in migration report.** |
| `{COUNTD([col])}` (no LOD keyword) | `group_aggregate ( unique count ( [table::col] ) , {} , query_filters () )` | Grand distinct count. Same `query_filters()` default. Common pattern: `{COUNTD([ID])} = 1` to detect single-record context (e.g. one promotion selected). ⚑ **Flag for user review.** |
| `{MEDIAN([col])}` (no LOD keyword) | `group_aggregate ( median ( [table::col] ) , {} , query_filters () )` | Grand median. Same `query_filters()` default as the other no-keyword LODs. |
| `{ATTR([col])}` (no LOD keyword) | `group_aggregate ( max ( [table::col] ) , {} , query_filters () )` | ATTR has no ThoughtSpot equivalent inside a no-keyword LOD; the pipeline approximates it with `max` (consistent with the bare `ATTR(x)` → `x` mapping above, which is only correct when the value is already constant within scope). ⚑ **Flag for user review** — verify the column is actually constant within the implied grand-total grain. |
| `TOTAL(SUM([col]))` | `group_aggregate ( sum ( [table::col] ) , {} , query_filters () )` | Table-calc grand total that **respects filters** — `{}` grouping (whole table) + `query_filters()`. Use this as the denominator for percent-of-total. |
| `SUM([x]) / TOTAL(SUM([x]))` (percent of total) | `sum ( [table::x] ) / group_aggregate ( sum ( [table::x] ) , {} , query_filters () )` | Common idiom: row/group value ÷ filtered grand total |

`TOTAL(agg)` is a Tableau table calculation, but the common `TOTAL(SUM(...))` / percent-of-total
case has a clean LOD translation (above) — same `group_aggregate` family Snowflake/Databricks
use. Other `TOTAL()` partitionings (e.g. along a specific pane direction) may still need
pass-through.

### No-keyword LOD filter context — `query_filters()` vs `{}`

A no-keyword LOD like `{COUNTD([PROMOTION_ID])}` computes a grand scalar in Tableau.
Crucially, Tableau's no-keyword LODs are computed **after** dimension filters — so when
the user filters a dashboard to a single promotion, `{COUNTD([PROMOTION_ID])}` returns 1,
not the total count across all data.

In ThoughtSpot, the **filter argument** of `group_aggregate` controls this:
- `query_filters()` — respects the user's search filters (matches Tableau's no-keyword LOD behaviour)
- `{}` — ignores all filters (true grand total, always returns the same value)

**Default to `query_filters()`** for no-keyword LODs, but **the behaviour may not be
identical to Tableau**. Tableau computes no-keyword LODs after dimension filters but
before table-calc filters — a specific point in Tableau's order of operations that has
no exact ThoughtSpot equivalent. `query_filters()` respects all active search filters,
which is the closest match but not guaranteed to produce the same results in all cases.

The common pattern `IF {COUNTD([ID])} = 1 THEN ... ELSE ...` is a context-detection
formula that checks whether the user is looking at one record or many. With
`query_filters()` it responds to the user's search filters (likely correct). With `{}`
it always sees the full dataset (likely wrong for this use case). But edge cases exist —
particularly when the Tableau workbook relies on the specific filter ordering.

**⚑ Always flag for user review — audit AND migration report.** These formulas are
translatable but the semantic equivalence is not guaranteed. The user must verify that:
1. The formula produces the expected values when filters are applied
2. The formula produces the expected values when no filters are applied
3. The context-detection behaviour (e.g. single vs multi promotion) works correctly

Do NOT silently translate and move on. The audit (Step A4) should call out no-keyword LOD
formulas as a separate "Needs Review" category alongside the translation tiers. The
migration report (Step 12) should list each one with the original Tableau expression and
the ThoughtSpot translation so the user can compare.

**Syntax rules for `group_aggregate`:**
- Dimensions use curly braces: `{ dim1 , dim2 }`
- `query_groups()` and `query_filters()` are ThoughtSpot keywords, not column references
- The inner aggregate (`sum`, `average`, `max`, `min`, `unique count`) follows standard ThoughtSpot formula syntax
- Column references inside `group_aggregate` use `[table::column]` format

### Platform limitation: nested `group_aggregate` not supported

Tableau supports nested LOD expressions — e.g. `{FIXED [A] : SUM({FIXED [B] : MAX([col])})}`.
ThoughtSpot does **not** support nesting `group_aggregate()` inside another `group_aggregate()`
— specifically, a `group_aggregate` call's own 1st argument (the aggregate expression) cannot
itself contain another `group_aggregate` call, whether written inline or as a reference to a
`group_aggregate`-valued sibling formula. This is a platform limitation, not a translation gap,
and it is enforced by the **query planner at execution time**, not the import validator — a
formula built the wrong way can pass `VALIDATE_ONLY` import cleanly and only fail the moment
something actually queries it (`"Nesting group-aggregate formulas is not supported"` in the
UI; `NESTED_GROUP_AGGREGATE_NOT_SUPPORTED` via `ts agentql fetch-data`). **Always confirm a new
`group_aggregate` formula with a real query, not just a clean import, before treating it as
done.**

**What actually works, by the shape of the outer wrapper** (all three confirmed by live
query, not import alone, on a Tableau migration, 2026-10-14):

- **Grand-total wrapper** (`group_aggregate(ref, {}, query_filters())`, e.g. Tableau's
  `TOTAL(SUM(...))` applied to an already-LOD value) — drop the outer `group_aggregate`
  entirely. A bare `sum([formula_inner])` gives the same result **only in an ungrouped
  query** — confirm this holds for the actual usage before relying on it, since a grouped
  query can behave differently depending on the inner formula's own dims shape.
- **`EXCLUDE`-shaped wrapper** (`group_aggregate(ref, query_groups() - {dims}, filters)`,
  e.g. `{EXCLUDE [x]: SUM({FIXED [a,b]: MAX([col])})}`) — there is no bare-aggregate escape
  hatch here; relative `query_groups() - {...}` dims genuinely require `group_aggregate`
  syntax. Inline the raw aggregate directly in the one remaining `group_aggregate` call
  instead of referencing the inner FIXED-LOD formula: `group_aggregate(max([raw_col]),
  query_groups() - {dims}, query_filters())`, dropping the inner FIXED's own grouping dims.
  **This is a simplification, not a proven exact equivalent** — the only verification
  available is that the result is *constant across the excluded dimension's groups* (the
  defining behavioral test for "exclude"), not that it numerically matches what the true
  two-level Tableau computation would have produced. State that plainly in the migration
  report rather than presenting it as faithful.
- Referencing a `group_aggregate`-valued sibling in a **filter clause** (3rd arg) of another
  `group_aggregate`, or combining two such siblings with plain **arithmetic** (no outer
  `group_aggregate` at all — `[formula_A] + [formula_B]`, or a ratio of two independent
  FIXED-LOD siblings like `{FIXED [Region]: SUM([Profit])} / {FIXED [Region]: SUM([Sales])}`),
  both genuinely work and are **not** flagged as nested — the restriction is specifically
  about the 1st-argument (aggregate-expression) position, not merely "two or more
  `group_aggregate` calls appear in the expression."

**Detection:** the translation engine's validator flags only a *real* nesting (one call's own
argument span containing another call's start), not every expression with two or more
`group_aggregate(` occurrences — the sibling-arithmetic shape above must not be flagged. In
audit mode, classify a genuine nesting as **Platform Limitation**, not Untranslatable — the
formula may be expressible via one of the shapes above, but confirm with a live query.

### A `group_aggregate(agg, {}, {})` numerator can explode a ratio built on it

**Live-verified on a Tableau migration, 2026-10-14** (e.g. a ratio reading 50,000 instead
of ~100; a related formula reading in the billions). Wrapping a bare aggregate in
`group_aggregate(agg, {}, {})` (literal empty dims) is one way
to satisfy the "needs `group_aggregate` to be re-aggregated by `average()`/`stddev()`" case
documented above, but the **literal empty `{}` dims** forces a permanent grand-total that
does not adapt to query context — genuinely different from "no `group_aggregate` wrapper at
all" (a bare aggregate adapts normally, like a plain SQL aggregate). If that same formula is
also used as the numerator of a ratio (`100 * (wrapped / other_measure)`) where
`other_measure` genuinely varies per group, the ratio can explode to an absurd magnitude once
the query groups by anything, because the frozen numerator value gets implicitly re-summed
across every underlying row. **A ratio that looks plausible at one grouping grain proves
nothing about another** — sanity-check both the bare/ungrouped value and at least one
grouped value before trusting a formula built this way.

**Fix: use `query_groups ( )` (bare, no `{}`, no `+`/`-`) as the dims argument instead of
`{ }`.** It still satisfies "wrapped in `group_aggregate`" for the average()/stddev()-nesting
case, but is context-adaptive.

### Explicitly dropping a `SUM()`/`COUNTD()` wrapper the Tableau source had

**Live-verified on a Tableau migration, 2026-10-14** (e.g. 50,000 instead of ~100 once
the wrapper was restored). Tableau formulas sometimes read `(COUNTD(x) / SUM([FixedLODCalc])) * 100` — an explicit
aggregate wrapper around a FIXED-LOD reference used as a ratio denominator. A translation
that drops that wrapper — emitting `(unique count(x) / [formula_FixedLODCalc]) * 100` with
no `sum()` at all — can produce a far larger value than expected, because ThoughtSpot does
not dedupe-then-sum a `group_aggregate(agg, {absolute dims}, {})` reference the way Tableau's
own LOD engine does; without the wrapper, the per-row-repeated fixed value gets
re-aggregated across every underlying row. **Diff the ThoughtSpot formula against the
original Tableau `<calculation formula='...'>` for any ratio whose denominator is a
FIXED-LOD reference** — a missing wrapper is easy to miss, since the formula still imports
and computes *a* number, just not necessarily the right one; confirm the magnitude is
plausible with a live query rather than assuming the import succeeding proves it's correct.

If restoring the wrapper, note it has the same nested-aggregate interaction as the rest of
this section: a bare `sum([formula_FixedLODRef])` can break the import of any
`average()`/`stddev()`-dependent sibling formula with a cryptic `Search did not find`
error (the import-time validator appears to text-scan the referenced formula for a visible
aggregate-function token). `group_aggregate(sum(...), query_groups(), {})` avoids that —
**but using a literal `{}` filter argument there disables incorporation of query-level
filters** (live-verified: see `thoughtspot-formula-patterns.md`'s "Filter argument" table —
`{}` means no *query-level* filters, not "no filters at all"). If the formula needs to stay
responsive to active search filters, use `query_filters()` as the 3rd argument instead of
`{}` and re-verify the result with a filter applied before relying on it.

### A dims-shape mismatch between sibling LODs can also explode a ratio — open, not yet solved

Two sibling LOD measures built as `query_groups() + {dimsA}` and `query_groups() + {dimsB}`
where `dimsA != dimsB` (one includes an extra dimension the other doesn't) can explode when
divided, even bare — a different shape from the grand-total-numerator case above, and not
yet root-caused. Don't assume the same fix applies without re-investigating from scratch.

### Common pattern: relative time via grand FIXED

Tableau authors use `{FIXED : MAX([date])}` (grand FIXED, no dimensions) to get a
global scalar — typically the latest date in the dataset. This appears in relative-time
calculations like "weeks from latest date":

```
# Tableau
DATEDIFF('week', {FIXED : MAX([WEEK_ENDING])}, [WEEK_ENDING])

# ThoughtSpot — group_aggregate with empty grouping = grand scalar
diff_days ( group_aggregate ( max ( [TABLE::WEEK_ENDING] ) , { } , { } ) , [TABLE::WEEK_ENDING] ) / 7
```

**Do not substitute `today()` for `{FIXED : MAX([date])}`** — the Tableau author chose
the dataset's max date deliberately (it may lag behind today, or the data may be
historical). `today()` changes the semantics and produces different filter ranges.

### A predicate inside a FIXED partition is a filter, not a grain

**Do not translate every FIXED dimension as a grouping key.** A common Tableau idiom
puts a **boolean calc** into a `{FIXED ...}` partition *and* pins that boolean to a
single member (`=true`) on the worksheet **Filters shelf**. This is a workaround for
Tableau's order of operations — FIXED LODs are computed *before* categorical filters, so
the author bakes the scoping predicate into the partition to make it bite. The boolean is
doing the job of a **filter**, not defining a real grain: the `false`/`null` rows are
discarded, never shown as their own bucket.

**Detection** — both must be true:
1. A member of a `{FIXED ...}` partition is a calculated field that acts as a filter
   predicate — either boolean-valued (`true`/`false`) or string-valued with a small
   set of states where only one is used (e.g. `'in range'`/`'out of range'`).
2. That same field appears on the worksheet `<filter class='categorical'>` shelf with a
   `<groupfilter function='member' member='true' ...>` (or any single pinned member),
   **OR** is filtered to a single value in the dashboard's search query / filter bar.

**Translation** — move the predicate from the grouping set into the **filter argument**
(the 3rd `group_aggregate` argument), and keep only the real dimensions in the grouping:

| Tableau LOD | ThoughtSpot | Notes |
|---|---|---|
| `{FIXED [acct], [boolFlag] : SUM([col])}` where `[boolFlag]` is filtered `=true` | `group_aggregate ( sum ( [t::col] ) , { [acct] } , { [boolFlag] = true } )` | Predicate → filter arg; only `[acct]` is the grain |

The filter is a **hard literal `{ predicate = true }`, not `query_filters()`** — because
FIXED deliberately ignores the viz's other filters. (Use `query_filters() + { predicate
= true }` only when the LOD should additionally respect viz filters, which diverges from
FIXED semantics — surface the choice rather than assuming.)

Equivalent inline form when you'd rather not emit a separate flag column:
`group_aggregate ( sum ( if ( <predicate> ) then [t::col] else 0 ) , { [acct] } , {} )`.

**Worked illustration (from `Weighted Usage.twb`, live-verified 2026-06-19):**

```
# Tableau — lookback filter is a parameter-driven date-window predicate,
# filtered ='in range' on worksheets. Returns 'in range' / 'out of range' (string, not boolean).
tot_weighted_usage = {FIXED [MBX_ACCT_ID], [lookback filter] : SUM([WEIGHTED_USAGE])}

# WRONG (mechanical) — predicate as grain → emits separate in-range/out-of-range totals per account
group_aggregate ( sum ( [t::WEIGHTED_USAGE] ) , { [MBX_ACCT_ID] , [lookback filter] } , {} )

# WRONG (I9) — formula cross-ref in grouping fails during TML import
# ("Search did not find 'lookback filter'")
group_aggregate ( sum ( [t::WEIGHTED_USAGE] ) , { [MBX_ACCT_ID] , [lookback filter] } , {} )

# RIGHT — predicate as filter via query_filters() → respects the search-level
# [lookback filter].'in range' constraint. Use query_filters() when the predicate
# is already applied as a search/dashboard filter (common for FIXED + filter-shelf pattern).
group_aggregate ( sum ( [t::WEIGHTED_USAGE] ) , { [MBX_ACCT_ID] } , query_filters ( ) )

# ALSO RIGHT — hard literal filter when you want to enforce the value regardless
# of whether the user has it in their search query:
group_aggregate ( sum ( [t::WEIGHTED_USAGE] ) , { [MBX_ACCT_ID] } , { [lookback filter] = 'in range' } )
# (Note: this form requires the formula column to already exist on the model — it will fail
# during first import due to I9. Use query_filters() or the inline-if workaround instead.)
```

> Note: a column literally named `WEIGHTED_USAGE` is **pre-weighted at source** — this LOD
> just sums it. It is *not* a weighted-average computation. See "Weighted average" below
> for the fork between pre-weighted columns and weights computed in ThoughtSpot.

### Weighted average

A field or workbook named "weighted …" is **not** evidence of a weighted-average
*calculation* — read the actual expression. There are two distinct situations, and they
translate completely differently:

| Situation | How to recognize it | Translation |
|---|---|---|
| **Pre-weighted at source** | The weighting is already baked into a physical column (e.g. `WEIGHTED_USAGE`); the workbook only `SUM()`s / LOD-aggregates it | Plain `sum ( [t::col] )` or `group_aggregate ( sum ( [t::col] ) , { grain } , … )`. **Do not** wrap a weighted-average template around it — that double-counts the weight. |
| **Computed in-tool** | The workbook divides a weighted sum by a weight sum, e.g. `SUM([value]*[weight]) / SUM([weight])` (viz-level or inside an LOD) | See the computed weighted-average pattern in `thoughtspot-formula-patterns.md` → "Weighted average" |

The headline rule: **establish which situation you are in before emitting anything.** The
pre-weighted case is the more common one in the wild and needs no special handling beyond
getting the grain right.

---

## Tableau Bins → bucketing formula

A Tableau **bin** field (a `<column>` whose `<calculation class='bin'>` discretizes a
continuous field) is translatable — it floors the source field to multiples of the bin
size, anchored at `peg`. The `<calculation>` attributes give everything needed:

```
<calculation class='bin' formula='[Age]' size-parameter='[Parameters].[Age (bin) Parameter]' peg='0' .../>
```

| Attribute | Meaning |
|---|---|
| `formula` | the source field being binned (`[Age]`) |
| `size-parameter` | the bin width — a Tableau **parameter** (migrate it per the Parameters section); resolve to its ThoughtSpot parameter **caption** |
| `peg` | the bin anchor/offset (usually `0`) |

Translation (peg = 0):

```
floor ( [table::field] / [Bin Size Param] ) * [Bin Size Param]
```

General form (peg ≠ 0):

```
floor ( ( [table::field] - peg ) / [Bin Size Param] ) * [Bin Size Param] + peg
```

**Row-level by default.** A bare column reference inside a formula (`[BALANCE]`) is
**scalar / row-level** — the column's default aggregation does **not** apply unless you write
it explicitly (`sum([BALANCE])`). So `floor([BALANCE]/size)*size` bins each row correctly
**even when the source column is modelled as a `SUM` measure** — no need to add a separate
"scalar" attribute. (Aggregation in formulas is always explicit: `sum()`, `average()`, etc.)

The result is an **attribute** (it groups rows into buckets). Examples (dynamic, parameter-driven size):

| Tableau bin | ThoughtSpot formula |
|---|---|
| `Age (bin)` size = param `Age Groups`, peg 0 | `floor ( [Age] / [Age Groups] ) * [Age Groups]` |
| `Balance (bin)` size = param `Balance (bin) Parameter`, peg 0 | `floor ( [Balance] / [Balance (bin) Parameter] ) * [Balance (bin) Parameter]` |

### Two ways to translate a bin — pick by whether the size is dynamic

| Bin size | Approach | Why |
|---|---|---|
| **Dynamic** (driven by a Tableau parameter) | `floor()` **formula** referencing the parameter (above) | The bucket width must change when the user changes the parameter — only a formula can do that. |
| **Fixed** (a literal bin size, no parameter) | a **cohort (column set) TML object** — `cohort_grouping_type: BIN_BASED` | Native ThoughtSpot binning; cleaner than a formula, and shows as a proper set on the column. |

A fixed-size bin becomes a separate **`cohort:` TML object** bound to the model (worksheet)
by `obj_id`. See [../../schemas/thoughtspot-sets-tml.md](../../schemas/thoughtspot-sets-tml.md)
for the full schema. Shape:

```yaml
cohort:
  name: Age Bins
  worksheet:
    id: P1-UK-Bank-Customers
    name: P1-UK-Bank-Customers
    obj_id: P1-UK-Bank-Customers-5235898b   # the model's obj_id ({NameNoSpaces}-{guid8})
  config:
    cohort_type: SIMPLE
    anchor_column_id: Age                    # the model column being binned
    cohort_grouping_type: BIN_BASED
    bins:
      minimum_value: 0.0
      maximum_value: 90.0
      bin_size: 10.0
```

**Prompt the user** for `minimum_value`, `maximum_value`, and `bin_size` (suggest the Tableau
bin parameter's default as the `bin_size`). If the user can't supply the range, **a warehouse
lookup is an acceptable fallback** (e.g. `SELECT MIN(col), MAX(col) …` — with the user's
authorization, since it's a live read). Prefer prompting; fall back to the DB lookup. Import
the cohort **after** the model.

**The model must have a set `obj_id` for the cohort to bind.** A freshly created model has
**no** `obj_id` (export shows `obj_id: None`), and a cohort that references it by `fqn`
(GUID) alone fails with *"Worksheet not found"*. Fix: set the model's `obj_id` explicitly
(root `obj_id: {ModelNameNoSpaces-or-hyphenated}-{guid8}`, e.g. `P1-UK-Bank-Customers-5235898b`),
re-import the model in place (root `guid` + `--no-create-new`), then have the cohort's
`worksheet.obj_id` point at that same value. (This is also the `obj_id` a liveboard viz uses
to bind to the model — set it once, reuse everywhere.)

> **Under review (BL-605).** `thoughtspot-sets-tml.md` records `{id, name}` and
> `{id, name, fqn}` cohort bindings importing (live 2026-11-18), and `ts tableau` already
> emits `{id, name}` with no `obj_id` on a fresh build. The failure above may need `fqn` with no `id`/`name`,
> or a Model in the same batch; BL-605 settles it.

### `Number of Records` / row counts → `count([column])`

Tableau's auto-generated **`Number of Records`** field (`formula = 1`) is a row count. Don't
translate it to `sum ( 1 )` — that's opaque. Translate it to a real **`count()` of a chosen
column**, and **prompt the user for which column** (default to the table's primary key / a
non-null id):

```
Number of Records → count ( [TABLE::CUSTOMER_ID] )      # user picks the column
SUM([Number of Records]) → count ( [TABLE::CUSTOMER_ID] )
```

Carry the same choice into any formula that builds on it (e.g. percent-of-total):

```
Calculation1 → count ( [TABLE::CUSTOMER_ID] )
             / group_aggregate ( count ( [TABLE::CUSTOMER_ID] ) , {} , query_filters () )
```

If the user has no preference, count the primary-key column (counts every row, non-null).

### Manual groups → `GROUP_BASED` cohort (classify by `class`, NOT the field name)

A `<calculation class='categorical-bin'>` is a **manual group** — it assigns explicit source
values to named groups (e.g. specific `[Date Joined]` dates → "Cluster 1/2/3", with a
`default` label for the rest). **Despite a field name like "… (clusters)", this is NOT
statistical clustering — it is translatable** to a `GROUP_BASED` cohort:

```yaml
cohort:
  name: Date Joined (clusters)
  worksheet: { id: ..., name: ..., obj_id: P1-UK-Bank-Customers-5235898b }   # model obj_id, set it first
  config:
    cohort_type: SIMPLE
    anchor_column_id: Date Joined
    cohort_grouping_type: GROUP_BASED
    null_output_value: "Not Clustered"        # the categorical-bin `default`
    combine_non_group_values: true            # bucket everything else under null_output_value
    groups:
    - name: Cluster 1
      combine_type: ALL
      conditions:
      - operator: EQ
        column_name: Date Joined
        filter_value_type: STRING             # REQUIRED on each condition (STRING/DOUBLE/…)
        value: ["2015-04-01", "2015-08-01", ...]   # stored values, NOT Tableau's display format
    - name: Cluster 2
      combine_type: ALL
      conditions:
      - { operator: EQ, column_name: Date Joined, filter_value_type: STRING, value: [ ... ] }
```

Map: `categorical-bin` `<bin value='Cluster 1'>` → a `groups[]` entry; its `<value>` list →
the condition `value[]`; the calc's `default` → `null_output_value` (+ `combine_non_group_values: true`).

**Two things that bite (both confirmed against a working set):**
- Each condition needs **`filter_value_type`** matching the **anchor column's type**, and a
  `combine_type` (use **`ANY`** for set membership — `ALL` ANDs the conditions and matches
  nothing). The condition shape depends on the type:
  - **String/number column** → `filter_value_type: STRING` (or `DOUBLE`/…), `operator: EQ`,
    `value: [...]` (a multi-value list = "in this set").
  - **DATE column** → `filter_value_type: DATE_FILTER`, one condition per value with
    `date_filter_values: [{ type: EXACT_DATE, date: MM/DD/YYYY, oper: "=" }]`, combined with
    `combine_type: ANY`. Dates use **`MM/DD/YYYY`**. (So if you retype the anchor column
    VARCHAR→DATE, the cohort conditions must switch from `STRING`/`value[]` to
    `DATE_FILTER`/`date_filter_values`.)
- **Convert the values to the column's STORED format, not Tableau's display format.** A
  `categorical-bin`'s `<value>` strings are Tableau *display* values (`01.Apr.15`); the
  warehouse column holds something else (`2015-04-01`). Transform every value to match
  what's stored, or the groups match nothing. **If the stored format is unknown, ask the user;
  if they don't know, look it up** (`SELECT <col> … LIMIT 5`, with authorization). (Date
  display `DD.Mon.YY` → ISO `YYYY-MM-DD`.)
- **The group values are a snapshot of the TWB's data and may not exist in the target.** A
  `categorical-bin` enumerates the exact values present when the workbook was authored. If the
  warehouse now holds *different* data (regenerated, refreshed, or a different load), those
  values won't match and every row falls to `null_output_value` — a silently empty grouping.
  Don't just assume — **confirm membership**: prompt the user ("do these values still exist in
  the data?"), or, failing that, do a quick warehouse lookup (with authorization) before
  shipping the cohort. If they genuinely don't match, flag it as a **data-fidelity** limitation
  (not a translation error) and note the cohort is only meaningful once the data contains those
  values. (Also: if the anchor
  column is later retyped — e.g. VARCHAR→DATE — the condition `filter_value_type` and values
  must change to match the new type.)

**Cohort vs. `if/then` formula — decide by group shape.** A manual group can also be an
`if … then … else if … then … else …` formula (ThoughtSpot has **no `CASE`** — always use
the if/then/else-if chain). When each group is a **contiguous, non-overlapping range** of the
source value, that's the *cleanest* translation:

```
if      [x] >= a1 and [x] <= b1 then "Group 1"
else if [x] >= a2 and [x] <= b2 then "Group 2"
else "Other"
```

But this only works for ranges. Check the membership first: parse the `<value>` lists and
see whether each group is a contiguous block. If the groups are **arbitrary / interleaved
value sets** (e.g. dates from a clustering-by-volume that span the whole range), a range
formula misclassifies almost everything — use the **`GROUP_BASED` cohort** (or, if a formula
is required, an explicit membership chain `if [x] = v1 or [x] = v2 or … then "Group 1" …`,
which is faithful but verbose). For a range test on a date stored as a **string**, parse it
first (`to_date(...)`).

**Genuinely untranslatable:** true **statistical clustering** (Tableau's k-means "Clusters",
a different calculation produced by the analytics engine, not `categorical-bin`) — no
ThoughtSpot equivalent; omit + log. **Always classify by the calculation `class`, not the
field's display name.**

**A `categorical-bin` field can be dropped at *extraction*, before any of the above ever
runs — found on a Tableau migration, 2026-10-14.** The parser can find no `formula=` attribute to extract for a particular bin field
and silently skip it, so it never appears in `skipped`/`filtered` output with a reason — it
and its dependents just vanish. If a formula's dependency resolves to nothing in the parsed
spec (not "untranslatable", not "filtered as a dependent" — genuinely absent), check whether
the root is a `categorical-bin` the parser dropped before concluding it's a translation
problem at all — the bin definition itself is usually still readable directly from the TWB
XML even when the calculated-field wrapper around it was dropped.

---

## Running / Cumulative Functions

Tableau running table calculations map to ThoughtSpot cumulative functions. Chain:
Tableau `RUNNING_*` → Snowflake `SUM/AVG/etc OVER (... ROWS BETWEEN UNBOUNDED PRECEDING
AND CURRENT ROW)` → ThoughtSpot `cumulative_*()`.

> ⚠️ **`cumulative_*` (and `moving_*`) ARE valid as model formulas when the first arg is an
> unaggregated `[table::col]` reference** — verified 2026-06-13 on se-thoughtspot (see EXC1 in
> `ts-model-conversion-invariants.md`). They fail ONLY when the first arg is already aggregated
> (`sum([col])`) or a display-name ref (`[Sales]`). For Tableau conversion: strip the Tableau
> `SUM()`/`AVG()` wrapper and use the raw column ref → valid model formula. Fall back to
> answer-level only when the sort dimension cannot be determined from the workbook.

| Tableau | ThoughtSpot | Notes |
|---|---|---|
| `RUNNING_SUM(SUM([col]))` | `cumulative_sum ( [table::col] , [sort attr] )` | **Model formula valid** with unaggregated `[table::col]` ref (verified 2026-06-13, EXC1). Strip Tableau's `SUM()` wrapper. Fall back to answer-level (`[Measure]` display name) only when sort dimension is undetermined. |
| `RUNNING_AVG(AVG([col]))` | `cumulative_average ( [table::col] , [sort attr] )` | Same — strip `AVG()` wrapper, use unaggregated ref. |
| `RUNNING_MAX(MAX([col]))` | `cumulative_max ( [table::col] , [sort attr] )` | Same — strip `MAX()` wrapper. |
| `RUNNING_MIN(MIN([col]))` | `cumulative_min ( [table::col] , [sort attr] )` | Same — strip `MIN()` wrapper. |

**Aggregate-inside-cumulative pattern:** When the Tableau source nests an aggregate
that can't simply be stripped (e.g. `RUNNING_SUM(MAX([col]))` where you need the MAX
semantics, not a raw SUM), wrap it in `group_aggregate()`:
```
cumulative_sum ( group_aggregate ( max ( [table::col] ) , query_groups ( ) , query_filters ( ) ) )
```
Direct nesting like `cumulative_sum ( max ( [col] ) , [date] )` is rejected — the first
arg must be unaggregated OR wrapped in `group_aggregate()`.

**Limitations:**
- ThoughtSpot cumulative functions use the query's natural sort order — there is no
  explicit `ORDER BY` parameter like Snowflake window functions
- Partition dimensions are optional trailing arguments, not a separate `PARTITION BY`
- `RUNNING_COUNT(expr)` — no `cumulative_count`. Approximate with `cumulative_sum ( 1 , [sort_attr] )` at answer level, or omit + log if the sort attribute can't be determined.

---

## Window / Moving Functions

Tableau's `WINDOW_*` functions map to ThoughtSpot's `moving_*` functions. Chain:
Tableau `WINDOW_SUM` → Snowflake `SUM() OVER (... ROWS BETWEEN ...)` → ThoughtSpot
`moving_sum()`. See `ts-snowflake-formula-translation.md` "Moving / Sliding Window
Functions" for the full reference.

> ⚠️ Like `cumulative_*`, `moving_*` **are valid as model formulas when the first arg is an
> unaggregated `[table::col]` reference** (see EXC1 in `ts-model-conversion-invariants.md`).
> Strip the Tableau `SUM()`/`AVG()` wrapper and use the raw column ref. A composite like
> `EXP(WINDOW_AVG(LOG([m]), -2, 0))` (a geometric moving average) should be built as an
> answer-level formula if the nesting (`exp`/`log10` around `moving_average`) is rejected
> at model level.

> 🔑 **First arg must be unaggregated. For model formulas use `[table::col]`; for answer-level
> use the measure display name `[Sales]`.** Strip Tableau's outer `SUM()`/`AVG()` wrapper — 
> `cumulative_*`/`moving_*` reject an already-aggregated arg (*"expects 1st argument to be not
> aggregated"*). Pass the worksheet's shelf attribute(s) as trailing sort args. Verified
> 2026-06-13: `cumulative_sum ( [DM_ORDER_DETAIL::QUANTITY] , [DM_ORDER::ORDER_DATE] )` imports
> as a model formula (GUID `889a704f`, model `TEST_SV_DMSI_AI_CONTEXT`). So:
> `RUNNING_SUM(SUM([Sales]))` along `[Month]` → model: `cumulative_sum ( [t::Sales] , [t::Month] )`;
> answer: `cumulative_sum ( [Sales] , [Month of order date] )`.
> `EXP(WINDOW_AVG(LOG([Sales]),-2,0))` along `[Order Date]` → `exp ( moving_average ( log10 ( [t::Sales] ) , 2 , 0 , [t::Order Date] ) )`.

| Tableau | ThoughtSpot | Notes |
|---|---|---|
| `WINDOW_SUM(SUM([col]), -3, 0)` | `moving_sum ( [table::col] , 3 , 0 , [sort attr] )` | 3-row lookback. **Model formula valid** with unaggregated `[table::col]` ref (verified 2026-06-13, EXC1). Strip Tableau's `SUM()` wrapper. |
| `WINDOW_AVG(SUM([col]), -3, 0)` | `moving_average ( [table::col] , 3 , 0 , [sort attr] )` | Same — strip `SUM()` wrapper, use unaggregated ref. |
| `WINDOW_MAX(SUM([col]), -3, 0)` | `moving_max ( [table::col] , 3 , 0 , [sort attr] )` | Same — strip `SUM()` wrapper. |
| `WINDOW_MIN(SUM([col]), -3, 0)` | `moving_min ( [table::col] , 3 , 0 , [sort attr] )` | Same — strip `SUM()` wrapper. |

### Syntax

```
moving_sum ( measure , start_offset , end_offset , sort_attr1 [, sort_attr2 ...] )
```

- `start_offset` = rows before current row (positive integer; Tableau uses negative → negate)
- `end_offset` = rows after current row (0 = current row; Tableau's end offset already counts
  forward, so it keeps its sign — live 2026-11-28: ThoughtSpot `( 1 , 1 )` generates
  `ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING`)
- `sort_attr` = the attribute(s) that define the row ordering

### Offset conversion (Tableau → ThoughtSpot)

| Tableau offset pair | ThoughtSpot (start, end) | Meaning |
|---|---|---|
| `-3, 0` | `3, 0` | 3 rows before through current row |
| `-3, 3` | `3, 3` | 3 rows before through 3 rows after (`3, -3` would be a lag of 3) |
| `0, 0` | `0, 0` | Current row only |
| `FIRST(), 0` | Use `cumulative_*` instead | From first row to current |

### Key difference: sort attribute is required

Tableau's `WINDOW_*` functions inherit their sort order from the visualization context
(the dimension on the Rows/Columns shelf). ThoughtSpot's `moving_*` functions require
explicit sort attribute arguments — there is no implicit context.

When translating:
1. Identify the sort dimension from the Tableau worksheet's shelf configuration
   (typically a date column on the Columns shelf)
2. Pass it as the trailing attribute argument(s) to `moving_*`
3. If the sort dimension cannot be determined, fall back to a pass-through function
   or omit-and-log

**Limitation:** Tableau WINDOW_* functions can partition implicitly via the Tableau
Compute Using / Addressing setting. ThoughtSpot `moving_*` functions do not have
partition arguments — partitioning is determined dynamically by which attributes
appear in the search query. If explicit partitioning is required, use a pass-through
function with `PARTITION BY` in the SQL string instead.

**Extended windowed variants with no model-formula equivalent:**
- `WINDOW_STDEV`, `WINDOW_PERCENTILE`, `WINDOW_COUNT`, `WINDOW_MEDIAN` — no windowed model-formula equivalent (table calculations, answer-level per EXC1). If the viz uses them as a plain aggregate over the whole partition (not a sliding window), use `stddev()`, `percentile(measure, p)`, `count()`, `median()` respectively. Otherwise realize answer-level or omit + log.

### `WINDOW_AVG(m, FIRST(), FIRST()+N)` / `WINDOW_STDEV(...)` as a "reference period" baseline

A common Tableau pattern computes a reference-period average/std-dev band (e.g. "average of
the first N date-bins of data ± 2 std dev") for a trend-chart overlay:
`WINDOW_AVG(measure, FIRST(), FIRST()+N)`. This is **not** a sliding window (the `moving_*`
family above) and **not** a whole-partition aggregate (`average()`/`stddev()` alone) — it's a
bounded window anchored to the start of the data. Reconstructible:

1. A grand-min helper for the period start: `group_aggregate ( min ( [binned_date] ) , {} , {} )`.
2. The period end, N bins later — dispatch on whatever parameter drives the date grain (see
   the `DATETRUNC`-dynamic-parameter row above for the same dispatch pattern): `add_months`/
   `add_years` off the start helper (**`add_quarters` does not exist** — use
   `add_months(d, n*3)`).
3. The windowed aggregate itself, filtered to that range: `group_aggregate ( average (
   [measure] ) , {} , query_filters () + { [binned_date] >= [formula_<start>] and
   [binned_date] < [formula_<end>] } )`. `stddev()` the same way for the std-dev band, then
   combine with ordinary arithmetic: `[formula_<avg>] + group_aggregate ( stddev ( [measure] ) ,
   {} , {same filter} ) * 2`.
4. See "Platform limitation: nested `group_aggregate` not supported" above for the restriction
   that bites here — a branch can't reference a `group_aggregate`-valued sibling as its own
   1st argument.

**Two real blockers found doing this on a Tableau migration, 2026-10-14/15 — check for both
before concluding a measure can't be re-aggregated:**

- **A branch with a bare (non-`group_aggregate`-wrapped) aggregate call cannot be
  re-aggregated by an outer `average()`/`stddev()`**, even though it imports and computes
  fine standalone. E.g. `if (tier='All') then unique count(x) else sum_if(cond, 1)` fails
  `average([that formula])` outright with a misleading "not found" error — not because the
  branches use different aggregate functions, but because neither branch is wrapped in
  `group_aggregate`. Fix: wrap every branch in `group_aggregate(agg(...), {}, {})` (see the
  grand-total-numerator caveat above for the side effect this has elsewhere — prefer
  `query_groups()` over `{}` if the same formula is also used in a ratio).
- **Two sibling ratio formulas combined by arithmetic (`A - B`, e.g. a before/after
  period-over-period comparison) must use the *same* aggregate-wrapper shape on their own
  numerator.** `count(lod_measure) / other` minus a bare `lod_measure / other` fails even
  though each side imports and computes correctly alone. Match the working sibling's exact
  shape (don't drop a `count(...)`/`sum(...)` wrapper that looks redundant — the Tableau
  source likely had it for a reason).

**Diagnostic method:** isolate with a real-query test of the *exact* claim (`average
([formula_X])` alone, unchanged) before and after each candidate fix, and diff the failing
formula's shape against a working sibling's line by line — not just "both are if/else on a
parameter." Don't accept the first plausible theory.

### CHAR-typed parameters need an explicit cast or comparison before use

Found on a Tableau migration, 2026-10-12. Per the type-mapping table above, a Tableau `list`-type parameter migrates to ThoughtSpot
`data_type: CHAR` — including when every value is a number string (`"0.05"`, `"true"`/
`"false"`). **`CHAR` is never implicitly numeric or boolean**, however the values look; a
formula that treats the bare parameter reference as one fails with an error that reads like
a missing reference, not a type error:

| Formula shape | Fails with | Fix |
|---|---|---|
| `[Numeric-looking Param] <= [some column]` (or `>=`, `<`, `>`) | `Search did not find "<param name>" in your data or metadata` | Cast explicitly: `to_double ( [Param] ) <= [some column]` |
| `if ( [Yes/No Param] ) then ... else ...` | `(If / else if) expects condition to be Boolean` | Compare explicitly: `if ( [Param] = 'true' ) then ... else ...` |

Apply this whenever a translated formula references a parameter directly in a numeric
comparison or as a bare boolean condition — don't conclude the formula is unfixable from
either error message alone.

### Expression complexity ceiling — a hypothesis, not a confirmed limit

A formula built entirely from translatable constructs (plain `if`/`else if` branches over
physical columns, no unmapped function) can still be rejected by ThoughtSpot's formula
parser with a cryptic tokenization error once it has many branches — e.g. a ~30-branch
parameter-dispatch `CASE`/if-else chain. **This is a hypothesis about a branch-count or
expression-size ceiling, not a confirmed platform limit** — only one such failure has been
observed, with no isolated minimal reproduction narrowing down the actual threshold or
whether branch count is really the operative variable (versus total expression length, or
something else about that specific formula).

**How to tell the difference before reaching for this explanation:** confirm (a) every
bracket reference resolves to a real column/formula, (b) any `(copy)`-style alias is
resolved via the real alias/calc map rather than guessed, and (c) every branch returns a
consistent type (see "ThoughtSpot Formula Syntax Rules" above) — and the error is a
generic/cryptic parse failure rather than naming a specific missing reference. If all of
that checks out and the formula still fails, record it as a hypothesis in
`MIGRATION_LIMITATIONS.md` (not an established fact), and flag it for anyone touching this
area to narrow down with a minimal repro if they have time.

---

## Rank Functions

| Tableau | ThoughtSpot | Notes |
|---|---|---|
| `RANK(SUM([col]))` | `rank ( sum ( [table::col] ) , 'desc' )` | **Direction arg is required** — `rank(measure)` with one arg fails validation (*"Function rank expects 2 arguments, found 1"*). Pass `'desc'` explicitly for Tableau's default. |
| `RANK(SUM([col]), 'asc')` | `rank ( sum ( [table::col] ) , 'asc' )` | |
| `ATAN2(y, x)` | `sql_double_op ( "ATAN2({0}, {1})" , [y] , [x] )` | **Added 2026-08-26 (finding 13.27)** — appeared in no mapped, unmapped or pass-through table, so it passed through untranslated. Same pass-through treatment as `PI`/`RADIANS`/`DEGREES`; argument order is (y, x) in both Tableau and SQL, so no swap. That the trig block handled the radian/degree mismatch but stopped short of `ATAN2` is the tell that the census was function-list-driven. |
| `DIV(a, b)` | `floor ( safe_divide ( [a] , [b] ) )` | **Added 2026-08-26 (finding 13.27)** — Tableau `DIV` is integer division. `floor` is native; the divisor guard is mandatory here (a raw `/` pushed to the warehouse errors the whole query on a zero divisor, where Tableau returns NULL), so it goes through `safe_divide` — which returns **0, not NULL** on a zero divisor. Flag if downstream logic distinguishes the two. |
| `RANK_PERCENTILE(SUM([col]))` | `rank_percentile ( sum ( [table::col] ) , 'desc' )` | **Native, not a gap** (added 2026-08-26, finding 13.26 — it was absent from this section while the other four rank variants were covered). `rank_percentile` is documented native and live-verified in `thoughtspot-formula-patterns.md:474`, with the **same fixed two-arg arity as `rank`** (verified se-thoughtspot 2026-07-30), so the direction argument is required. Tableau's default is descending. |
| `RANK_UNIQUE(SUM([col]), 'desc')` | `rank ( sum ( [table::col] ) , 'desc' )` | ThoughtSpot `rank` uses **competition ranking** (ties share a rank, next rank is skipped: 1,1,3 — verified 2026-06-13, generates `RANK() OVER (ORDER BY ...)`). No RANK_UNIQUE equivalent — document the tie-handling difference. |

**Partitioned rank** — ThoughtSpot's native `rank()` has no partition support. For
partitioned rank, use a pass-through function **wrapped in `group_aggregate()`** — the
wrap is mandatory (see "Pass-Through Fallback" → "Wrap pass-through window functions in
`group_aggregate()`" below):
```
group_aggregate ( sql_int_aggregate_op ( "rank() over (partition by {0} order by sum({1}) desc)" , [table::region] , [table::revenue] ) , query_groups () + { [table::region] } , query_filters () )
```
⚑ flag for review — aggregate pass-through (PT1)

**Limitations:**
- `RANK_MODIFIED` has no native equivalent; `RANK_DENSE` → use `sql_int_aggregate_op ( "dense_rank() over (...)" )` pass-through (native `rank()` is competition, not dense — verified 2026-06-13)

---

## Row-Offset Table Calculations

Tableau's row-offset table calculations (`INDEX`, `LOOKUP`, `FIRST`, `LAST`, `SIZE`) were
previously classified as Untranslatable because they derive their `ORDER BY`/`PARTITION BY`
from the visualization layout. With the `<table-calc>` addressing extraction (SKILL.md
Step 3f), the sort/partition context is now recoverable for most cases.

### Decision tree (per detected table-calc formula)

Apply in order — stop at the first match:

| # | Condition | Action | Tier |
|---|---|---|---|
| 1 | `INDEX() <= N` or `INDEX() = N` used as a **filter** (inside an IF/CASE that gates row visibility, or a set filter) | Route to existing Top-N / query-set machinery (SKILL.md Step 5b). Use `rank ( [measure] , 'desc' )` + filter `[rank] <= N`. | **Native** |
| 2 | `INDEX()` used for **display row numbering** (standalone on a shelf, not filtering) AND `ordering_type` is `Rows` or `Field` with a known sort column | Emit answer-level: `rank ( sum ( [measure] ) , 'asc' )`. Note: ranks by measure value, not row position — acceptable for display numbering. | **Native** |
| 3 | `LOOKUP(agg, N)` where N > 0 (forward offset = LEAD) AND sort column is known | Emit answer-level: `moving_sum ( [measure] , -N , N , [sort_col] )` | **Native** |
| 4 | `LOOKUP(agg, N)` where N < 0 (backward offset = LAG) AND sort column is known | Emit answer-level: `moving_sum ( [measure] , abs(N) , -abs(N) , [sort_col] )` | **Native** |
| 5a | `LOOKUP(agg, FIRST())` — "get value at first row" AND sort column is known | Emit answer-level: `first_value ( sum ( [measure] ) , query_groups ( ) , { [sort_col] } )` | **Native** |
| 5b | `LOOKUP(agg, LAST())` — "get value at last row" AND sort column is known | Emit answer-level: `last_value ( sum ( [measure] ) , query_groups ( ) , { [sort_col] } )` | **Native** |
| 6a | Bare `FIRST()` used as a **filter condition** (e.g. `IF FIRST() == 0 THEN`) — "am I the first row?" | No direct equivalent. Omit + log: `"FIRST() as row-position filter — no TS equivalent; consider rank()-based alternative."` | **Omit** |
| 6b | Bare `FIRST()` used for **row numbering** or arithmetic (e.g. `FIRST() + 1`) | Route to tier 2 (rank-based numbering). `rank ( sum ( [measure] ) , 'asc' )` approximates position. | **Native (approx)** |
| 6c | Bare `LAST()` standalone (e.g. `LAST() == 0`, `LAST()` on a shelf) | No direct equivalent. Omit + log: `"LAST() returns offset-to-end — no TS equivalent."` | **Omit** |
| 7 | `SIZE()` (unpartitioned) | Emit answer-level: `sql_int_aggregate_op ( "COUNT(*) OVER ()" )` ⚑ flag PT1 | **Pass-through (SIZE only)** |
| 8 | Any of the above but sort/partition is **not** recoverable (`ordering_type='CellInPane'`, or `ordering_type='Rows'`/`'Columns'` with no deterministic shelf sort, or `ordering_type='Table'` spanning multiple dims) | **Omit + log** (current behavior). Log message: `"[func]() — addressing context is ambiguous (ordering_type={type}); omit + log."` | **Omit** |

### Resolving the sort column from `<table-calc>` addressing

Given the `table_calc_addressing` entry (from Step 3f) and the worksheet shelf data
(from Step 9b), resolve the sort column:

| `ordering_type` | Sort column resolution |
|---|---|
| `Field` (with `ordering_field`) | The named field — resolve through the calc_id → display_name map |
| `Field` (with `<order>` children) | The first `<order field='...'>` child — resolve through the map. Additional `<order>` fields become `PARTITION BY` dimensions. |
| `Rows` | The first date/continuous dimension on the Rows shelf (from Step 9b). If no date on Rows, fall through to Tier 8 (ambiguous). |
| `Columns` | The first date/continuous dimension on the Columns shelf (from Step 9b). If none, Tier 8. |
| `Table` | Both Rows + Columns shelf dims in sequence. Only unambiguous for simple layouts (one dim on each); for complex multi-dim, Tier 8. |
| `CellInPane` | Always ambiguous → Tier 8. |

### Native ThoughtSpot formula templates

These are answer-level formulas. Use display-name column references (`[Sales]`), not
`[TABLE::col]` model references.

The `moving_sum` offset convention: positive start = preceding (backward), negative
start = following (forward). The end offset uses opposite sign to select a single row:
`(N, -N)` = exactly the row N positions back, `(-N, N)` = exactly N positions forward.

```
# INDEX() → rank (ranks by measure value — approximates row numbering)
rank ( sum ( [Sales] ) , 'asc' )

# LOOKUP(SUM([Sales]), -1) → LAG(1)
moving_sum ( [Sales] , 1 , -1 , [Order Date] )

# LOOKUP(SUM([Sales]), -3) → LAG(3)
moving_sum ( [Sales] , 3 , -3 , [Order Date] )

# LOOKUP(SUM([Sales]), 1) → LEAD(1)
moving_sum ( [Sales] , -1 , 1 , [Order Date] )

# LOOKUP(SUM([Sales]), 2) → LEAD(2)
moving_sum ( [Sales] , -2 , 2 , [Order Date] )

# LOOKUP(SUM([Sales]), FIRST()) → "get value at first row" → first_value
first_value ( sum ( [Sales] ) , query_groups ( ) , { [Order Date] } )

# LOOKUP(SUM([Sales]), LAST()) → "get value at last row" → last_value
last_value ( sum ( [Sales] ) , query_groups ( ) , { [Order Date] } )

# Bare FIRST() / LAST() — these return OFFSETS in Tableau, not values:
#   FIRST() = rows-back-to-first (0 at row 1, -1 at row 2, -2 at row 3, ...)
#   LAST()  = rows-forward-to-last (4 at row 1, 3 at row 2, ..., 0 at last row)
# Common composed patterns:
#   LOOKUP(agg, FIRST()) → first_value  (tiers 5a)
#   LOOKUP(agg, LAST())  → last_value   (tier 5b)
#   IF FIRST() == 0      → omit + log   (tier 6a — row-position filter)
#   FIRST() + 1           → rank approx  (tier 6b — row numbering)
#   Bare LAST()           → omit + log   (tier 6c — no TS equivalent)

# SIZE() → COUNT(*) OVER (pass-through — only row-offset that still uses sql_*_aggregate_op)
sql_int_aggregate_op ( "COUNT(*) OVER ()" )
```

### Why native functions over SQL pass-through (default)

Native ThoughtSpot functions (`moving_sum`, `first_value`, `last_value`, `rank`) handle
all column types correctly, require no admin enablement, and are validated at import
time — verified with DATE, VARCHAR, and INT64 columns (se-thoughtspot, 2026-06-15).

For `moving_sum` offset semantics (LAG/LEAD single-row patterns) and SQL pass-through
window function rules (ORDER BY must match GROUP BY, all search dimensions in PARTITION
BY), see `thoughtspot-formula-patterns.md` — "Moving Functions" and "Window functions
inside `sql_*_aggregate_op`" sections. Those rules are platform-agnostic and apply to
all converters, not just Tableau.

### Caveats for row-offset formulas

1. **`rank()` is not `ROW_NUMBER()`** — ties share a rank and the next rank is skipped
   (1,1,3 not 1,2,3). Acceptable for display numbering; document the difference.
2. **Answer-level only** — these are viz-scoped formulas, not model formulas; they
   don't participate in search/Spotter discovery.
3. **SIZE() only** uses `sql_int_aggregate_op` — requires admin enablement for SQL
   pass-through functions. All other native row-offset formulas are fully native.
4. **SQL pass-through** (when used) requires admin enablement, is dialect-specific
   (Snowflake), and is not validated at import time — verify values post-import.

---

## Conditional aggregates (Tableau `AGG(IF cond THEN x END)`)

ThoughtSpot model formulas MAY be aggregate (see invariants I5 and ts-model-conversion-invariants.md:33). Do NOT convert to row-level with `else ''` — empty string becomes a countable distinct value (COUNTD off by one) and changes SUM/AVG denominators. Use the `*_if` family; the bare `IF` with no ELSE is NULL in Tableau, which aggregates ignore — `else null` preserves that exactly.

| Tableau | ThoughtSpot |
|---|---|
| `COUNTD(IF c THEN x END)` | `unique_count_if ( c , [x] )` |
| `SUM(IF c THEN x END)` | `sum_if ( c , [x] )` |
| `COUNT(IF c THEN x END)` | `count_if ( c , [x] )` |
| `AVG(IF c THEN x END)` | `average_if ( c , [x] )` |
| other agg / complex | `agg ( if ( c ) then [x] else null )` — `else null` is live-verified (static-set-to-column-set.md:107) |

---

## Pass-Through Fallback (Last Resort)

When a Tableau formula has a valid Snowflake SQL equivalent but no native ThoughtSpot
function, use a **pass-through function** to embed the raw SQL. Pass-through functions
are a last resort — always prefer native ThoughtSpot functions first.

Pass-through policy: scalar reliable, aggregate flag for review — see PT1 in ../../schemas/ts-model-conversion-invariants.md

See `ts-snowflake-formula-translation.md` "Pass-Through Functions" for the full
reference. Summary below.

### Variants

Choose by return type and whether the SQL contains aggregation/windowing:

| Non-aggregate (scalar) | Aggregate / window | Returns |
|---|---|---|
| `sql_bool_op` | `sql_bool_aggregate_op` | BOOL |
| `sql_int_op` | `sql_int_aggregate_op` | INT |
| `sql_double_op` | `sql_double_aggregate_op` | DOUBLE |
| `sql_string_op` | `sql_string_aggregate_op` | VARCHAR |
| `sql_date_op` | `sql_date_aggregate_op` | DATE |

### Syntax

```
sql_<type>_aggregate_op ( "SQL expression with {0}, {1} placeholders" , column_0 , column_1 )
```

- `{0}`, `{1}`, etc. are positional column references (zero-indexed)
- The SQL expression must be valid for the target warehouse (Snowflake, Databricks, etc.)
- Aggregation must be **inside** the SQL string — ThoughtSpot adds referenced columns to
  GROUP BY, so `sum({0})` works but bare `{0}` causes SQL errors

### Tableau patterns rescued by pass-through

| Tableau | Pass-through ThoughtSpot formula | Notes |
|---|---|---|
| `RANK(SUM([col]))` partitioned | `group_aggregate ( sql_int_aggregate_op ( "rank() over (partition by {0} order by sum({1}) desc)" , [table::dim] , [table::measure] ) , query_groups ( ) + { [table::dim] } , query_filters ( ) )` | Native `rank()` has no partition support. Always wrap in `group_aggregate` — see `thoughtspot-formula-patterns.md` "`group_aggregate` wrapping" section. ⚑ flag for review (PT1) |
| `DENSE_RANK(SUM([col]))` | `sql_int_aggregate_op ( "dense_rank() over (order by sum({0}) desc)" , [table::col] )` | ⚑ flag for review (PT1) |

### Functions with no native ThoughtSpot equivalent — pass-through

| Tableau | Pass-through ThoughtSpot formula | Notes |
|---|---|---|
| `PROPER(s)` | `sql_string_op ( "INITCAP({0})" , s )` | No native title-case. Dialect: Snowflake/most use `INITCAP`. |
| `ASCII(s)` | `sql_int_op ( "ASCII({0})" , s )` | No native `ascii()`. Dialect-specific. |
| `CHAR(n)` | `sql_string_op ( "CHR({0})" , n )` | Snowflake uses `CHR`; SQL Server uses `CHAR`. |
| `REGEXP_EXTRACT(s, pat)` | `sql_string_op ( "REGEXP_SUBSTR({0}, {1})" , s , pat )` | No native regex. Snowflake `REGEXP_SUBSTR`. |
| `REGEXP_MATCH(s, pat)` | `sql_bool_op ( "REGEXP_LIKE ({0}, {1})" , s , pat )` | No native regex; returns boolean. |
| `REGEXP_REPLACE(s, pat, r)` | `sql_string_op ( "REGEXP_REPLACE({0},{1},{2})" , s , pat , r )` | No native regex. |
| `FINDNTH(s, sub, n)` | `sql_int_op ( "REGEXP_INSTR({0},{1},1,{2})" , s , sub , n )` | No native nth-occurrence; else omit + log. |
| `REPLACE(s, sub, r)` | `sql_string_op ( "REPLACE({0}, {1}, {2})" , s , sub , r )` | Bare `replace(...)` is NOT a valid ThoughtSpot formula function (live-confirmed; re-confirmed 2026-07-29 — BL-170) — must use this pass-through form, not a native call. |
| `TRIM(s)` | `sql_string_op ( "TRIM({0})" , s )` | Bare `trim(...)` is NOT a valid ThoughtSpot formula function — live-verified 2026-07-29, se-thoughtspot (BL-170). Must use this pass-through form, not a native call. |
| `LTRIM(s)` | `sql_string_op ( "LTRIM({0})" , s )` | No native `ltrim()` (live-verified 2026-07-29 — BL-170). |
| `RTRIM(s)` | `sql_string_op ( "RTRIM({0})" , s )` | No native `rtrim()` (live-verified 2026-07-29 — BL-170). |

### Rules

1. **Last resort only** — use native ThoughtSpot functions (LOD → `group_aggregate`,
   running → `cumulative_*`, rank → `rank()`) before falling back to pass-through
2. **Aggregation inside the SQL string** — ThoughtSpot adds columns to GROUP BY; bare
   column references without aggregation cause errors
3. **Wrap pass-through window functions in `group_aggregate()`** — resolves partition
   column conflicts, aggregate function errors, HAVING clause issues, and drill-down
   support. See `thoughtspot-formula-patterns.md` → "`group_aggregate` wrapping for
   pass-through window functions" for the full pattern and benefits. Always use this
   wrapping for partitioned pass-through functions (rank, dense_rank, row_number, etc.).
   ⚑ flag for review — aggregate pass-through (PT1)
4. **No validation** — ThoughtSpot does not validate the SQL string; errors surface at
   query time from the warehouse
5. **Pass-through is enabled by default** — only a limitation if an admin has explicitly
   turned it off via Admin > Search & SpotIQ > SQL Passthrough Functions. Document
   usage in `MIGRATION_LIMITATIONS.md`
6. **JSON / VARIANT path access — bracket notation only** — if a pass-through carries a
   warehouse JSON path (e.g. via `RAWSQL_*` using Snowflake `PARSE_JSON(...):key.subkey`),
   ThoughtSpot's parser rejects the colon-and-dot syntax. Convert each segment to
   `['key']` bracket notation. See `thoughtspot-formula-patterns.md` →
   "JSON / VARIANT path access — bracket notation only".

### Translation priority order

When converting a Tableau formula, try in this order:

1. **Native ThoughtSpot function** — direct mapping from the Function Mapping table
2. **LOD / cumulative / rank** — sections above
3. **Row-offset table calcs** — tiered decision tree (native Top-N, native rank, or gated pass-through)
4. **Pass-through function** — this section (embed valid Snowflake SQL)
5. **Omit and log** — truly untranslatable (next section)

---

## Untranslatable Patterns

These Tableau features have no ThoughtSpot equivalent. When encountered during
conversion, apply the **omit-and-log** convention:

1. **Omit** the formula from the model TML `formulas[]` section entirely
2. **Omit** the corresponding `columns[]` entry that would reference it
3. **Log** the omission as a row in `MIGRATION_LIMITATIONS.md`

Never generate a placeholder or stub formula — incorrect syntax fails the entire
model import. A missing formula produces a functional model with reduced coverage.

| Tableau Feature | Reason |
|---|---|
| `PREVIOUS_VALUE()` | Recursive table calculation — no SQL equivalent (but see the string-aggregation note below, and the **Row-Offset Table Calculations** section for `FIRST()`/`LAST()` as standalone window-bound functions). |
| `RAWSQL_*()` | Direct SQL passthrough — not portable across warehouses |
| True **statistical clustering** (k-means; the analytics-engine "Clusters" calc — **not** `categorical-bin`) | No ThoughtSpot equivalent. NB: `categorical-bin` (manual groups, even when named "… clusters") **is** translatable → `GROUP_BASED` cohort |
| `MAKEPOINT(lat, lon)` | Geospatial point constructor — no ThoughtSpot formula equivalent. **Do not silently drop.** If the underlying lat/lon columns exist, migrate them as individual `ATTRIBUTE` columns (latitude + longitude are useful filter/display dimensions); omit the `MAKEPOINT` formula + log. See "Geospatial policy" below. |
| `MAKELINE(point1, point2)` | Geospatial line constructor — no ThoughtSpot equivalent. Omit + log. The endpoint lat/lon columns are migrated individually if present. |
| `DISTANCE(point1, point2, unit)` | Geospatial distance — no ThoughtSpot equivalent. Omit + log. |
| `BUFFER(geom, distance, unit)` | Geospatial buffer — no ThoughtSpot equivalent. Omit + log. |
| `AREA(geom, unit)` | Geospatial area — no ThoughtSpot equivalent. Omit + log. |
| `INTERSECTS(geom1, geom2)` | Geospatial overlap test (boolean) — no ThoughtSpot equivalent. Omit + log. |
| `LENGTH(geom, unit)` | Geospatial line length — no ThoughtSpot equivalent. Distinct from the string function `LEN(s)` (see Function Mapping table), which IS translatable → `strlen(s)`. Omit + log. |
| `SHAPETYPE(geom)` | Geospatial geometry-type introspection (returns Point/LineString/Polygon/etc.) — no ThoughtSpot equivalent. Omit + log. |
| `OUTLINE(geom)` | Geospatial polygon → linestring constructor — no ThoughtSpot equivalent. Omit + log. |
| `PARSE_WKT(string)` | Geospatial constructor from Well-Known Text — no ThoughtSpot equivalent. Omit + log. **Added 2026-08-26 (finding 13.22)**: absent from this table and from both code sites, so it was emitted verbatim and failed import opaquely. The likeliest of the two additions to appear in a real workbook. |
| `NO_CUTOUTS(spatial)` | Geospatial geometry cleanup (removes interior rings) — no ThoughtSpot equivalent. Omit + log. Added 2026-08-26 (finding 13.22). |
| `HEXBINX(x, y)` / `HEXBINY(x, y)` | Hexagonal spatial binning — no ThoughtSpot equivalent, and not decomposable the way `MAKEPOINT` is. Omit + log. Added 2026-08-26 (finding 13.27). |
| `MODEL_PERCENTILE(...)` / `MODEL_QUANTILE(...)` / `MODEL_EXTENSION_REAL\|STR\|INT\|BOOL(...)` | Tableau **analytics extensions** — the calculation runs in an external R/Python service, so there is nothing to translate. Omit + log. **Added 2026-08-26 (finding 13.25)**: these ten appeared in *no* mapping table and in neither `_UNMAPPED_FUNCTIONS` nor `_TABLE_CALC_NO_EQUIVALENT`, so they violated this file's own fail-loud contract while the migration-report format already *anticipated* the case (`MODEL_QUANTILE(…)` → "⊘ Not migrated") that the classifier could not detect. |
| `SCRIPT_REAL(...)` / `SCRIPT_STR(...)` / `SCRIPT_INT(...)` / `SCRIPT_BOOL(...)` | Same analytics-extension mechanism as `MODEL_*`. Omit + log. Added 2026-08-26 (finding 13.25). |
| `ISOYEAR(date)` / `ISOQUARTER(date)` | **ISO-8601 week-based** year and quarter. No ThoughtSpot function returns the ISO year: `year ( d )` is the calendar year, so Dec 29 2025 is ISO 2026 but `year()` 2025. Omit + log (the converter skips both), or use a `sql_int_op ( "YEAROFWEEKISO({0})" , [date] )` pass-through where the warehouse has one. Added 2026-08-26 (finding 13.28). **Corrected 2026-10-07 (BL-380):** this row also listed `ISOWEEK` and `WEEK` and said `week_number_of_year` "is not ISO-8601". The live probe showed the opposite — `week_number_of_year` IS the ISO week (120/120 dates) — so `ISOWEEK` now maps to it, and `WEEK(d)` is `DATEPART('week', d)` (see those rows) |

> **On the ISO *units*** (`iso-week`, `iso-quarter`, … as the first argument to
> `DATEPART`/`DATENAME`/`DATETRUNC`/`DATEADD`/`DATEDIFF`): these are already handled
> correctly **by construction** — they appear in none of the four unit maps, so the call
> is left in place and `validate_output` rejects the formula via the
> `DATEPART`/`DATETRUNC`/… entries in `_UNMAPPED_FUNCTIONS` ("survivors = unknown unit").
> Recorded here because the previous silence made it impossible to tell whether the case
> had been considered or missed (finding 13.28).

> **A generic catch, not just a list.** `MODEL_*`, `SCRIPT_*` and unknown `RANK_*`
> members are now matched by **family regexes** in `tableau/validate.py`
> (`_MODEL_EXT_RE`, `_RANK_UNKNOWN_RE`), mirroring the existing `_WINDOW_TABLECALC_RE`.
> A named list goes stale the moment the vendor adds a member — which is precisely how
> the spatial census drifted (13.22). Prefer a family regex whenever the family has a
> stable prefix. Since BL-460 (ts-cli 0.211.0) a function no list or family names is
> caught too: see "Functions the converter has never seen" below.
| `DIFFERENCE(geom1, geom2)` | Geospatial set difference — no ThoughtSpot equivalent. Omit + log. |
| `INTERSECTION(geom1, geom2)` | Geospatial set intersection — no ThoughtSpot equivalent. Omit + log. |
| `SYMDIFFERENCE(geom1, geom2)` | Geospatial symmetric difference — no ThoughtSpot equivalent. Omit + log. |
| `VALIDATE(geom)` | Geospatial geometry validation (boolean) — no ThoughtSpot equivalent. Omit + log. |
| `UNION(spatial [, spatial])` | Geospatial union: dissolves adjacent or overlapping boundaries into one geometry; with one argument it aggregates across rows. No ThoughtSpot equivalent. Omit + log. **Added 2026-11-08 (finding 13.15, BL-460):** Tableau now documents it as the 16th spatial function. |
| `FULLNAME()` / `ISFULLNAME(s)` | Tableau's display-name identity function — no confirmed ThoughtSpot system variable exists for a user's display name (distinct from `ts_username`, which is the login/user name). Stays rejected rather than ship an unverified semantic. See BL-071. |
| `USERDOMAIN()` | `ts_email_domain` (`thoughtspot-formula-patterns.md`) is a candidate, but whether it returns the domain only or the full email address (Tableau's `USERDOMAIN()` semantics) is unverified. Stays rejected rather than ship an unverified semantic. See BL-071. |
| `USERATTRIBUTE(attr)` | Embedded-RLS custom user attribute — no CLI translation yet. **Plausible native translation:** ABAC `ts_var(attr_var)` referencing an admin-created formula variable (same JWT user-attribute mechanism as `ISMEMBEROF`→`ts_groups`, reclassified 2026-06-28) — but `ts_var(...)` is only accepted in RLS RULES, not in Model/Answer formulas today, so no faithful in-formula translation exists. See BL-071. |
| `USERATTRIBUTEINCLUDES(attr, val)` | Embedded-RLS multi-value attribute membership test — same disposition as `USERATTRIBUTE` above. See BL-071. |

**Formerly untranslatable, now mapped:**
- `ISMEMBEROF("group")` → `( ts_groups = 'group' )` — multi-value list membership handled natively with `=` (reclassified 2026-06-28; CLI-translated v0.88.0, BL-071)
- `USERNAME()` → `ts_username` / `ISUSERNAME(s)` → `( ts_username = s )` — direct system-variable reference + composite equality check (CLI-translated v0.88.0, BL-071). `FULLNAME()`/`ISFULLNAME(s)`/`USERDOMAIN()` remain untranslatable — see rows above
- `DATETIME(expr)` → `sql_date_time_op ( "TO_TIMESTAMP({0})" , [col] )` — pass-through cast to timestamp; if the column is already datetime, reference directly. Verified on se-thoughtspot 2026-06-15 (reclassified 2026-06-28). CLI-translated as of ts-cli v0.211.0 (BL-460 review): until then the converter emitted the call verbatim
- SQL-lookup Tableau Parameters → query the warehouse at migration time and populate `list_choice[]` with a point-in-time snapshot. See "SQL-lookup parameters (query at migration time)" section below (reclassified 2026-06-28)
- `{FIXED ...}`, `{INCLUDE ...}`, `{EXCLUDE ...}` → `group_aggregate()` (see LOD section)
- `TOTAL(SUM(...))` / percent-of-total → `group_aggregate(..., {}, query_filters())` (see LOD section)
- Tableau **bins** (`class='bin'`) → `floor([x]/size)*size` bucketing formula (see Tableau Bins section)
- `Number of Records` (`= 1`) → `count([column])` — a user-prompted column choice, **not** `sum(1)` (see "`Number of Records` / row counts" section above)
- `RUNNING_SUM`, `RUNNING_AVG`, etc. → `cumulative_sum()`, `cumulative_average()`, etc. (see Running/Cumulative section)
- `RANK()` → `rank()` (see Rank section)
- `WINDOW_SUM`, `WINDOW_AVG`, etc. → `moving_sum()`, `moving_average()`, etc. (see Window / Moving section); fall back to pass-through when sort dimension cannot be determined (⚑ flag for review if using `sql_*_aggregate_op` — PT1)
- `RANK_MODIFIED`, `RANK_DENSE` → `sql_int_aggregate_op()` pass-through ⚑ flag for review (PT1)
- Partitioned `RANK` → `group_aggregate`-wrapped `sql_int_aggregate_op()` with `partition by` (see Rank Functions section) ⚑ flag for review (PT1)
- **Comma-separated list of values** (Tableau's `FIRST`/`LAST`/`LOOKUP`/`PREVIOUS_VALUE` CSV technique) →
  string aggregation, see below
- `INDEX()` → `rank()` (Top-N filter intent) or `sql_int_aggregate_op("ROW_NUMBER() OVER (...)")` (display row number, answer-level, gated) — see Row-Offset Table Calculations section
- `LOOKUP(agg, ±n)` → `sql_*_aggregate_op("LAG/LEAD(...) OVER (...)")` (answer-level, gated) — see Row-Offset Table Calculations section
- `FIRST()`, `LAST()` (standalone) → `sql_*_aggregate_op("FIRST_VALUE/LAST_VALUE(...) OVER (...)")` (answer-level, gated) — see Row-Offset Table Calculations section
- `SIZE()` → `sql_int_aggregate_op("COUNT(*) OVER (PARTITION BY ...)")` (answer-level, gated) — see Row-Offset Table Calculations section
- `REGEXP_EXTRACT`, `REGEXP_MATCH`, `REGEXP_REPLACE`, `FINDNTH` → `sql_*_op()` pass-through (see "Pass-Through Fallback" section); CLI-translated as of ts-cli v0.81.0. `REGEXP_EXTRACT_NTH` remains untranslated (no documented template)
- `REPLACE(s, old, new)` → `sql_string_op ( "REPLACE({0}, {1}, {2})" , s , old , new )` — re-mapped off the invalid bare `replace(...)` native call (ts-cli v0.81.0; see "Pass-Through Fallback" section)
- `TRIM(s)` / `LTRIM(s)` / `RTRIM(s)` → `sql_string_op ( "TRIM({0})" / "LTRIM({0})" / "RTRIM({0})" , s )` — CLI-translated as of ts-cli v0.126.1 (BL-171). `trim` was live-disproved as a native function on 2026-07-29 (BL-170); until v0.126.1 `ts_cli/tableau/functions.py` still rewrote `TRIM(` → `trim ( `, which failed at import. The three emitted forms were live-verified on se-thoughtspot 2026-07-30.

### Functions the converter has never seen — unsupported, flagged for review (BL-460)

As of ts-cli **v0.211.0**, a call to a function the converter has no mapping for is not
passed through. `validate_output` checks every call still in the translated formula against
the ThoughtSpot formula catalog (`ts_cli/formula_translate/catalog.py`, vendored from
[`thoughtspot-formula-patterns.md`](../../schemas/thoughtspot-formula-patterns.md) and
drift-tested against it, the same check `ts formula translate` applies). A call that is not
a ThoughtSpot function skips the formula with the reason `untranslated Tableau function: X`,
and the formula is omitted and logged like every row in this table. Before this, about 20
current Tableau functions came out verbatim, failed at import and were parked with
ThoughtSpot's error; now they are excluded at translate time with a reason (audit
2026-10-29 13.13, 2026-11-08 13.16/13.17).

- **One spelling.** Tableau names are case-insensitive, so call names in the source are
  upper-cased before mapping, and the converter emits lower case: a call left in any other
  spelling is untranslated even when its lower-case form is a ThoughtSpot function. `LOG2(x)`
  and `log2(x)` are both flagged although `log2` exists. A `group_*` / `cumulative_*` /
  `moving_*` name counts only as a documented member (`cumulative_count`, `moving_stddev`
  were disproved live; `group_concat` is not ThoughtSpot's).
- **Not a call:** a `[field]` reference (`[Area (sq ft)]`), a string literal, a comment, a
  `sql_*_op` template's SQL text, and the operators `AND` / `OR` / `NOT` / `IN` in any case.
  No keyword or comment scan reads inside a `[field]` name either (`[Open Case Count]`,
  `[http://site]`).
- **A field name holding a bracket** (`[Revenue (net) [EUR]]]`, `[Profit]] Margin]`) is
  skipped with "field name contains '[' — reference it by hand": it cannot be scoped, and
  how ThoughtSpot escapes a bracket inside a reference is unverified (coverage matrix U16).
- **Not caught:** `RANK_*` and `RUNNING_SUM` / `AVG` / `MAX` / `MIN`. Their ThoughtSpot
  forms are documented in the Rank and Running sections, but the CLI does not convert them:
  they reach import, and the parked-formula fix cycle applies the documented form.
  `RUNNING_COUNT` is caught: its form is answer-level only (coverage matrix #56, L17).

| Tableau function(s) | Status | Notes |
|---|---|---|
| `VAR(x)` / `VARP(x)` | Unsupported, skipped, flagged for review | Candidate `variance ( x )`. Whether ThoughtSpot's `variance` is the sample (`VAR`) or population (`VARP`) form is unverified: map only after a live check |
| `STDEVP(x)` | Unsupported, skipped, flagged for review | **Never map to `stddev`**: that is the target of `STDEV`, the sample form, and `STDEVP` is the population form. A population pass-through needs a live check |
| `CORR(a, b)` / `COVAR(a, b)` / `COVARP(a, b)` | Unsupported, skipped, flagged for review | No native ThoughtSpot function. An aggregate pass-through (PT1) is the likely route; unverified |
| `PERCENTILE(x, p)` | Unsupported, skipped, flagged for review | No native ThoughtSpot percentile. An aggregate pass-through (PT1) is the likely route; unverified |
| `QUARTER(d)` | Unsupported, skipped, flagged for review | Candidate `quarter_number ( d )` (the `DATEPART('quarter')` target). Map only after a live check |
| `LOG2(x)` | Unsupported, skipped, flagged for review | Candidate `log2 ( x )` (in the catalog). Map only after a live check |
| `SPACE(n)` | Unsupported, skipped, flagged for review | No native ThoughtSpot function |
| `COLLECT(spatial)` | Unsupported, skipped, flagged for review | Spatial aggregate: no ThoughtSpot spatial type, see Geospatial Policy. Tiered `geospatial` |
| Connector functions: `GET_JSON_OBJECT`, `PARSE_URL`, `PARSE_URL_QUERY`, `HOST`, `DOMAIN`, `TLD`, `XPATH_*`, `GROUP_CONCAT`, `LTRIM_THIS`, `RTRIM_THIS` | Unsupported, skipped, flagged for review | Specific to a Tableau connector's warehouse; no portable ThoughtSpot form. Translate by hand against the target warehouse |
| Any other function with no converter mapping | Skipped by the catch | The reason names the function |

---

## String aggregation — comma-separated list of values

Tableau workbooks concatenate a column's values into one string via a row-walking **table-calc
technique** (`FIRST()`/`LAST()`/`LOOKUP()`/`PREVIOUS_VALUE()` building up a string — e.g. Jonathan
Drummey's "comma-separated list" / set-member-list dashboards). The *implementation* is untranslatable,
but the *intent* (one delimited string of the values) maps to **`LISTAGG` via a string-aggregate
pass-through** (live-verified 2026-06-12 as an answer-level formula):

```
sql_string_aggregate_op ( "LISTAGG({0}, ', ') WITHIN GROUP (ORDER BY {0})" , [Category] )
```

- It is an **aggregate pass-through** → **⚑ flag for review** (PT1).
- Make it an **answer-level** formula (`answer.formulas[]`) on the viz that needs it (it's viz-specific,
  not a reusable model column), rendered `display_mode: TABLE_MODE`. The Tableau feeder/`Last`
  scaffolding calcs collapse into this single formula — do **not** migrate them individually.
- **Scope to a set's in/out members** by applying the migrated column set / a filter on the answer
  (LISTAGG over the in-set rows = the "in list"; over the out-set rows = the "out list").
- **Often a plain table of the values is the better ThoughtSpot UX** than a pre-concatenated string —
  offer both.

---

## Geospatial Policy

Tableau's spatial function set is **16 functions** (help.tableau.com Spatial Functions,
re-verified 2026-11-08): `MAKEPOINT`, `MAKELINE`, `BUFFER`, `OUTLINE`, `PARSE_WKT`
(construct spatial objects); `DISTANCE`, `AREA`, `LENGTH`, `INTERSECTS`, `SHAPETYPE`
(derive information from spatial objects); `DIFFERENCE`, `INTERSECTION`, `SYMDIFFERENCE`,
`UNION`, `VALIDATE`, `NO_CUTOUTS` (set operations / geometry cleanup). ThoughtSpot has no
spatial data type, constructors, or set operations — all 16 are untranslatable.

> **Corrected 2026-11-08 (finding 13.15, BL-460): this said 15.** The page now gives
> `UNION(spatial 1, [spatial 2])` its own entry ("combines spatial geometries by dissolving
> adjacent or overlapping boundaries"; with one argument it aggregates across rows). The
> 2026-08-26 note below declined to add it because it then appeared only in a `VALIDATE`
> example. The census is now one tuple, `SPATIAL_FUNCTIONS` in `tableau/validate.py`;
> `_UNMAPPED_FUNCTIONS` and classify.py's `_GEO_RE` are both built from it, so the two
> code sites the 13.22 note describes can no longer disagree.

> **Corrected 2026-08-26 (finding 13.22): this said 13, and the census was
> function-list-driven rather than page-driven.** `PARSE_WKT` and `NO_CUTOUTS` were
> therefore absent from **two** code sites — `_UNMAPPED_FUNCTIONS` in
> `tableau/validate.py` and `_GEO_RE` in `tableau/classify.py` (the finding named only
> the first). A calc using either matched no pattern, was never mapped, and was emitted
> verbatim into model TML: a silent pass-through that fails import opaquely instead of
> being skipped with a reason — exactly the failure the policy below exists to prevent,
> for 2 of 15 functions. `PARSE_WKT` is the likelier of the two in real workbooks.
> (`DISTANCE` additionally requires a live connection in Tableau; noted for completeness,
> it changes nothing here.) `UNION` appears only in a `VALIDATE` example on that page and
> is **not** added on that evidence.

**Policy — detect, decompose, log (never silent):**

1. **Detect** all 16 function calls in calculated fields (use the same `FUNCTION\s*\(`
   pattern as other untranslatable functions — see the classifier patterns below).
2. **Decompose `MAKEPOINT(lat, lon)`:** if the two arguments resolve to physical columns (latitude
   and longitude), ensure those columns are migrated as individual `ATTRIBUTE` columns on the model.
   They are useful as filter and display dimensions even without a map visualization. Omit the
   `MAKEPOINT` wrapper formula.
3. **Omit the geospatial formula** from the model TML — do not generate a stub or placeholder.
4. **Log** each omission:
   `"Geospatial: '<calc name>' uses <function> — no ThoughtSpot equivalent. Underlying lat/lon columns migrated as individual attributes where applicable. Omitted the spatial formula."`
5. **Surface in the audit report** under a dedicated "Geospatial" row (see Tier table note below).

**Calcs that ONLY wrap `MAKEPOINT`** (e.g. `MAKEPOINT([Latitude], [Longitude])`) are pure spatial
constructors — their underlying columns carry all the analytical value. Calcs that use `DISTANCE`,
`BUFFER`, `AREA`, `LENGTH`, `INTERSECTS`, `DIFFERENCE`, `INTERSECTION`, or `SYMDIFFERENCE` lose the
spatial computation entirely; flag these more prominently:
`"Geospatial: '<calc name>' computes <function> — spatial calculation lost; lat/lon columns available for filtering but the computation needs manual recreation."`

**Classifier detection patterns** (all 16; the code builds them from `SPATIAL_FUNCTIONS` in
`tools/ts-cli/ts_cli/tableau/validate.py`, and `TestSpatialCensus` pins the count). This
block said "all 13" and omitted `PARSE_WKT` and `NO_CUTOUTS` until 2026-11-08: 13.22 fixed
the prose and the code but not this block.
```
MAKEPOINT\s*\(   MAKELINE\s*\(   BUFFER\s*\(     OUTLINE\s*\(    PARSE_WKT\s*\(
DISTANCE\s*\(    AREA\s*\(       LENGTH\s*\(     INTERSECTS\s*\( SHAPETYPE\s*\(
DIFFERENCE\s*\(  INTERSECTION\s*\(  SYMDIFFERENCE\s*\(  UNION\s*\(  VALIDATE\s*\(
NO_CUTOUTS\s*\(
```

---

## Parameter References

Tableau formulas can reference parameters via `[Parameters].[Parameter Name]`. This is
Tableau's cross-datasource parameter reference syntax — the formula evaluates to a
user-selected value at runtime.

**Detection pattern:** `[Parameters].[` in the formula text.

**Common patterns in production workbooks:**

| Pattern | Tableau | Purpose |
|---|---|---|
| Dimension selector | `CASE [Parameters].[Dimension Picker] WHEN 'Revenue' THEN [Revenue] WHEN 'Units' THEN [Units] END` | User picks which metric to display |
| Threshold filter | `IF [Metric] > [Parameters].[Threshold] THEN 'Above' ELSE 'Below' END` | User sets a numeric cutoff |
| Date granularity | `CASE [Parameters].[Date Grain] WHEN 'day' THEN DATEPART('day', [Date]) WHEN 'month' THEN DATEPART('month', [Date]) END` | User picks date roll-up |

### Auto-migratable parameters (static list or range)

ThoughtSpot supports `model.parameters[]` with `list_config` (fixed choice list) and
`range_config` (numeric range). Tableau parameters with static `<member>` values or
`<range>` bounds map directly:

| Tableau | ThoughtSpot TML |
|---|---|
| `param-domain-type="list"` + `<member>` values | `list_config.list_choice[]` |
| `param-domain-type="range"` + `<range min max>` | `range_config` (numeric types only) |
| `param-domain-type="any"` | Free-form (no config) |

**Formula translation:** `[Parameters].[Currency]` → `[Currency]` (strip prefix).
ThoughtSpot parameter references use bare `[Name]` syntax with no table qualifier.

**Value cleanup:**
- Strip wrapping double quotes from member values: `'"USD"'` → `USD`
- Strip `#` delimiters from date defaults: `#2026-05-10#` → format as `MM/DD/YYYY`
- `default_value` is always a string in ThoughtSpot TML regardless of `data_type`

### SQL-lookup parameters (query at migration time)

Tableau parameters whose list values come from a database query (no static `<member>`
elements in the TWB) can still be auto-migrated — query the warehouse at migration
time to populate `list_config.list_choice[]` with a snapshot of the current values.

**Migration-time approach:**
1. Extract the SQL query or column reference that populates the parameter in Tableau
2. Execute the query against the connected warehouse (Snowflake/Databricks) via the
   connection established in Step 4
3. Use the distinct values from the result set as `list_choice[]` values
4. Document in `MIGRATION_LIMITATIONS.md` that these values are a point-in-time snapshot
   — if the underlying data changes, the parameter list goes stale

**Ongoing sync:** ThoughtSpot's `list_config` is static — it has no live-query
capability. A future `/ts-recipe-parameter-sync` skill could periodically re-query the
warehouse and update the parameter's `list_choice[]` values via TML export/modify/import.
This is not part of the migration skill but is a natural follow-up.

**Audit mode note:** In audit mode (no auth, no connection), SQL-lookup parameters
are classified as **Parameter ref (query)** — auto-migratable at migration time but
requires a live connection. The audit report flags them separately from static params.

**Scale note:** In production workbooks, parameter references can account for 10–50%
of all calculated fields (observed up to 131 in a single datasource). With auto-migration
of both static and query-based parameters, all parameter-referencing formulas are
translatable during migration.

---

## Data Type Mapping (Tableau → ThoughtSpot)

| Tableau `datatype` | ThoughtSpot `data_type` |
|---|---|
| `string` | `VARCHAR` |
| `integer` | `INT64` — **never `INT`** (ThoughtSpot rejects `INT`) |
| `real` | `DOUBLE` |
| `boolean` | `BOOL` |
| `date` | `DATE` |
| `datetime` | `DATETIME` |

---

## HTML Entity Decoding

Tableau formulas in TWB XML are HTML-encoded. Decode before translating:

| HTML entity | Character |
|---|---|
| `&quot;` | `"` |
| `&amp;` | `&` |
| `&lt;` | `<` |
| `&gt;` | `>` |
| `&#39;` | `'` |
