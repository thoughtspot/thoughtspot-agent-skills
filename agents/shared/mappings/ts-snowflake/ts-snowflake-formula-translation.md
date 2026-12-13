<!-- currency: snowflake — 2026-11 (2026-11-08 BL-450: standalone vs entity-level filters naming corrected (finding 13.12); fiscal mitigation snippet moved to module_custom_instructions.sql_generation — custom_instructions is legacy and mutually exclusive with it (live 392410); Snowflake delta 2026-07..2026-11 also swept by docs/audit/2026-11-08-external.md, its open items routed to BL-543 (LOD) and BL-458 (Cortex Agents); prior 2026-07: fiscal-calendar functions: custom_instructions mitigation documented; formula composition + TML import behaviours validated on SE cluster 2026-07-10 — cumulative reverse-translation decision table, COUNT_IF mapping; 2026-07-30: fixed-partition cumulative row marked an approximation — moving_*/cumulative_* have no PARTITION BY slot, live-confirmed by rejection on se-thoughtspot); 2026-08-26 finding 13.9 live-verified on Snowflake 10.30.101: a metric expr CAN carry a filter (SUM(CASE WHEN ...)) -- the old blanket "metrics cannot contain filter clauses" reason was false and self-contradicted by the sum_if row; query_filters() + {attr='v'} reclassified Translatable, while {} / {attr='v'} / {attr} stay untranslatable for the real reason (a metric cannot suppress an enclosing query filter); entity-level filters: is not a substitute (AI-optional) -->

# Formula Translation Reference — Snowflake

Bidirectional translation rules between ThoughtSpot formulas and **Snowflake** Semantic
View expressions. Use **TS → Snowflake** when converting ThoughtSpot models to semantic
views (Step 9) and **Snowflake → TS** when converting semantic views to ThoughtSpot
models.

> **Platform-specific:** This reference targets Snowflake SQL syntax and Snowflake
> Semantic View constructs (`PARTITION BY EXCLUDING`, `NON ADDITIVE BY`, etc.).
> For other platforms (e.g. Databricks, BigQuery), create a separate translation
> reference with platform-specific overrides.

> **ThoughtSpot formula syntax:** For complete ThoughtSpot formula syntax reference
> (column references, YAML encoding rules, LOD patterns, window functions,
> semi-additive functions, runtime parameters), see
> **[../../schemas/thoughtspot-formula-patterns.md](../../schemas/thoughtspot-formula-patterns.md)**.

---

## YAML Expression Formatting

**CRITICAL:** Snowflake Semantic View YAML does not support YAML block scalars.
Every `expr` value must be a **single-line double-quoted string**, regardless of length.

```yaml
# CORRECT
expr: "SUM(tbl.col) OVER (PARTITION BY EXCLUDING dim.attr ORDER BY dim.attr ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"

# WRONG — Snowflake rejects block scalars
expr: >-
  SUM(tbl.col) OVER (
    PARTITION BY EXCLUDING dim.attr
    ORDER BY dim.attr
    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
  )
```

This applies to all `expr` fields in `dimensions`, `time_dimensions`, and `metrics`.
All examples in this document use the correct single-line format.

---

## String literals and `a * b / c` (BL-365, ts-cli 0.165.0)

ThoughtSpot reads a doubled quote in a single-quoted literal as **two** quotes (`'it''s'` is
`it''s`), its backslash escape fails before a space, and it reads `a * b / c` as
`a * ( b / c )` — with a division of two integers fixed-point at scale 6 (live, se-thoughtspot
2026-10-07; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-literals)).
So in the from-direction a Snowflake literal is decoded (`''` and `\'` are one quote, `\\` one backslash; any other backslash escape is refused), a quote-bearing literal in a `sql_*_op` or `LIKE` template is bound as `{1}` rather than inlined (one that also holds a double quote, a brace or a backslash is still refused — unprobed as a bound value), a literal holding a quote is emitted **double-quoted** (`"O'Brien"`), a
backslash doubled, and every product under a division bracketed (`( a * b ) / c`) — the
translator's last step, `formula_text.ts_finalize_formula`. Copying `'O''Brien'` across was a silent
wrong answer.

### String literals, ThoughtSpot → Snowflake (BL-365, #579 review)

**To-direction (ThoughtSpot → Snowflake)** — read each ThoughtSpot literal as ThoughtSpot does,
then write Snowflake's own `'…'` literal with every `'` doubled:

| ThoughtSpot literal | ThoughtSpot reads | Snowflake |
|---|---|---|
| `'Active'` | `Active` | `'Active'` |
| `"O'Brien"` (double-quoted — **a string literal**, never an identifier) | `O'Brien` | `'O''Brien'` |
| `'it''s'` | `it''s` (two quotes) | `'it''''s'` |
| `'a\\b'` or `"a\\b"` | `a\b` | `'a\\b'` (Snowflake reads `\\` as one backslash) |
| `concat ( 'say ' , '"' , 'hi' , '"' )` | `say "hi"` | `CONCAT('say ', '"', 'hi', '"')` |

A double-quoted token as the **first argument of a `sql_*_op` call** is its template, not a
literal — the only other place `"…"` appears in a ThoughtSpot formula. A double-quoted **name**
in the Snowflake `expr` (`t."date"`, `ts-to-snowflake-rules.md`) is a Snowflake identifier and has
nothing to do with a ThoughtSpot `"…"` literal.

## Translation Decision Flowchart

Use this to quickly determine which section to consult for a given formula:

```
Formula contains...
├── [word] with no ::           → Parameter References (untranslatable)
├── sql_*_op(...)               → SQL Pass-Through Functions
├── cumulative_*                → Window: Cumulative Functions
├── moving_*                    → Window: Moving Functions
├── rank( or rank_percentile(   → Window: Rank Functions
├── group_* or group_aggregate  → Level of Detail (LOD) Functions
├── last_value( or first_value( → Semi-Additive Functions
├── last_value_in_period(       → Semi-Additive (same as last_value)
├── first_value_in_period(      → Semi-Additive (same as first_value)
├── [TABLE::COL] references     → Resolve via Column Reference Syntax
├── [other_formula_name]        → Resolve via Nested Column References
└── standard function(args)     → Scalar Functions
```

---

## Column Reference Syntax

ThoughtSpot formulas reference columns differently depending on TML format.

**Worksheet TML** — uses `table_path` IDs:
```
[fact_sales_1::sales_amount]
```
Resolution:
1. Look up `fact_sales_1` in the path → table map (built in Step 6)
2. Result: table alias = `fact_sales`
3. Look up `sales_amount` in Table TML columns → `db_column_name` = `SALES_AMOUNT`
4. Output: `fact_sales.SALES_AMOUNT`

**Model TML** — uses direct table names:
```
[DM_ORDER::FREIGHT]
```
Resolution:
1. `DM_ORDER` is the table alias directly
2. Look up `FREIGHT` in Table TML columns → `db_column_name` = `FREIGHT`
3. Output: `DM_ORDER.FREIGHT`

**Important:** A reference like `[Date]` in a Model TML formula is likely a **parameter**
reference (single word, no `::` separator), not a column. See Untranslatable Patterns.

---

## Nested Column References

If a formula references another model column by display name (e.g. `[Revenue]`):

1. Look up that column name in the model's column list.
2. Substitute its already-translated `expr` value inline.
3. Apply recursively up to **3 levels deep**.
4. If circular or deeper than 3 levels, **omit the column entirely** and log it in the Formula Translation Log.

---

## Scalar Functions

These functions translate 1:1 in both directions.

### Aggregate Functions

| ThoughtSpot → Snowflake | Snowflake → ThoughtSpot |
|---|---|
| `sum ( [x] )` → `SUM(x)` | `SUM(x)` → `sum ( [x] )` |
| `count ( [x] )` → `COUNT(x)` | `COUNT(x)` → `count ( [x] )` |
| `unique count ( [x] )` → `COUNT(DISTINCT x)` | `COUNT(DISTINCT x)` → `unique count ( [x] )` — note the **space**, not an underscore. `count_distinct(...)` is rejected by the TS formula parser; always use `unique count`. |
| `average ( [x] )` → `AVG(x)` | `AVG(x)` → `average ( [x] )` |
| `min ( [x] )` → `MIN(x)` | `MIN(x)` → `min ( [x] )` — **aggregate only** (see scalar trap note below) |
| `max ( [x] )` → `MAX(x)` | `MAX(x)` → `max ( [x] )` — **aggregate only** (see scalar trap note below) |
| `median ( [x] )` → `MEDIAN(x)` | `MEDIAN(x)` → `median ( [x] )` |
| `stddev ( [x] )` → `STDDEV(x)` | `STDDEV(x)` → `stddev ( [x] )` |
| `variance ( [x] )` → `VARIANCE(x)` | `VARIANCE(x)` → `variance ( [x] )` |
| `sum_if ( [cond] , [x] )` → `SUM(CASE WHEN cond THEN x END)` | `SUM(CASE WHEN cond THEN x END)` → `sum_if ( [cond] , [x] )` |
| `unique_count_if ( [cond] , [x] )` → `COUNT(DISTINCT CASE WHEN cond THEN x END)` | `COUNT(DISTINCT CASE WHEN cond THEN x END)` → `unique_count_if ( [cond] , [x] )` |

### COUNT_IF Translation (Snowflake → ThoughtSpot)

Snowflake's `COUNT_IF(condition)` has multiple ThoughtSpot equivalents depending on
the condition type:

| Snowflake | ThoughtSpot | Notes |
|---|---|---|
| `COUNT_IF(bool_col)` | `count_if ( [T::BOOL_COL] , [T::count_col] )` | 2-arg form; count_col is typically the PK or any non-null column |
| `COUNT_IF(status = 'val')` | `sum ( if ( [T::STATUS] = 'val' ) then 1 else 0 )` | Parentheses around condition mandatory |
| `COUNT_IF(bool_col AND status != 'x')` | `sum ( if ( [T::BOOL_COL] and [T::STATUS] != 'x' ) then 1 else 0 )` | Compound conditions inside `if()` |
| `SUM(CASE WHEN bool THEN measure END)` | `sum_if ( [T::BOOL_COL] , [T::MEASURE] )` | Direct mapping |

**BOOL columns in formulas:**
- `count_if` and `sum_if` accept BOOL column references without issue
- `if ( [T::BOOL_COL] ) then...` works — parentheses required
- `if [T::BOOL_COL] then...` FAILS — parser cannot resolve BOOL without parens

Verified 2026-07-10, SE cluster.

### Conditional Functions

| ThoughtSpot → Snowflake | Snowflake → ThoughtSpot |
|---|---|
| `if ( [cond] ) then [a] else [b]` → `CASE WHEN cond THEN a ELSE b END` | `CASE WHEN cond THEN a ELSE b END` → `( if ( [cond] ) then [a] else [b] )` — bracketed: ThoughtSpot's `else` is greedy, so an unbracketed conditional followed by `=`, `+` etc. takes the operator into the else branch (BL-632, live 2026-11-26). Inside a function call the brackets are dropped. Same for `IFF` and `NVL2` |
| `if ( [c1] ) then [a] else if ( [c2] ) then [b] else [c]` → `CASE WHEN c1 THEN a WHEN c2 THEN b ELSE c END` | `CASE WHEN c1 THEN a WHEN c2 THEN b ELSE c END` → `( if ( [c1] ) then [a] else if ( [c2] ) then [b] else [c] )` (bracketed once, BL-632) |
| `isnull ( [x] )` → `x IS NULL` | `x IS NULL` → `isnull ( [x] )` |
| `not ( isnull ( [x] ) )` → `NOT (x IS NULL)` | `x IS NOT NULL` → `not ( isnull ( [x] ) )` — **there is no `isnotnull`** (rejected at import, 2026-10-06, BL-339); `sv_sql` already emits this form |
| `ifnull ( [x] , [default] )` → `COALESCE(x, default)` | `COALESCE(x, default)` → `( if ( [x] != null ) then [x] else [default] )` (n-ary: a chain, bracketed once, BL-632); `IFNULL(x, default)` → `ifnull ( [x] , [default] )` |
| `ifnull ( [x] , [default] )` → `COALESCE(x, default)` | `NVL(x, default)` → `ifnull ( [x] , [default] )` — Snowflake's two-argument `NVL` is `COALESCE` with a fixed arity |
| `ifnull ( [x] , 0 )` → `COALESCE(x, 0)` | `ZEROIFNULL(x)` → `ifnull ( [x] , 0 )`. **Fixed ts-cli 0.163.0 (BL-226):** it was a rename to `zeroifnull`, which is not in the ThoughtSpot catalog; `ifnull ( x , 0 )` is accepted (probe record §7) |
| — | `COALESCE(x / NULLIF(y, 0), 0)`, `IFNULL(…, 0)`, `NVL(…, 0)`, `ZEROIFNULL(x / NULLIF(y, 0))` → `ifnull ( safe_divide ( [x] , [y] ) , 0 )` — 0 on a zero divisor **and** on a NULL operand; `COALESCE(x / NULLIF(y, 0), d)` with another `d` → `ifnull ( [x] / [y] , d )`. **Fixed ts-cli 0.163.0 (BL-357):** both were `safe_divide ( [x] , [y] )`, which is NULL on a NULL operand. See "Division and zero" below |
| `if ( [a] = [b] ) then null else [a]` → `CASE WHEN a = b THEN NULL ELSE a END` | `NULLIF(a, b)` → `( if ( [a] = [b] ) then null else [a] )` (parenthesised, so it composes) — **ThoughtSpot has no `nullif`** (rejected at import, 2026-10-06, BL-339; `then null` is accepted). `x / NULLIF(y, 0)` is the divisor idiom and translates to plain `[x] / [y]` — NULL on a zero divisor, as ThoughtSpot's own `/` (**fixed ts-cli 0.163.0, BL-357:** it was `safe_divide`, which returns 0) |
| `not ( [x] )` → `NOT x` | `NOT x` → `not ( [x] )` |

### Logical and Comparison Operators

| ThoughtSpot → Snowflake | Snowflake → ThoughtSpot |
|---|---|
| `[a] and [b]` → `a AND b` | `a AND b` → `[a] and [b]` |
| `[a] or [b]` → `a OR b` | `a OR b` → `[a] or [b]` |
| `[x] in { 'a' , 'b' }` → `x IN ('a', 'b')` | `x IN ('a', 'b')` → `[x] in { 'a' , 'b' }` — **curly braces**; requires `>-` YAML |
| `not ( [x] in { 'a' , 'b' } )` → `x NOT IN ('a', 'b')` | `x NOT IN ('a', 'b')` → `not ( [x] in { 'a' , 'b' } )` — no `not in` keyword; negate the `in` |
| `[x] between [a] and [b]` → `x BETWEEN a AND b` | `x BETWEEN a AND b` → `[x] between [a] and [b]` |
| `=`, `!=`, `<>`, `>`, `<`, `>=`, `<=` | Pass through directly in both directions |

### Math Functions

| ThoughtSpot → Snowflake | Snowflake → ThoughtSpot |
|---|---|
| `safe_divide ( [a] , [b] )` → `CASE WHEN b = 0 THEN 0 ELSE a / NULLIF(b, 0) END` — what `safe_divide` compiles to, exact on every NULL / zero input; a compound `b` is bracketed, identically in both places (`CASE WHEN (b - c) = 0 THEN 0 ELSE a / NULLIF((b - c), 0) END`). **Fixed 2026-10-07 (BL-366):** it was `DIV0(a, b)`, NULL for a NULL `a` over a zero `b` where `safe_divide` is 0 | `DIV0(a, b)` → `( if ( isnull ( [a] ) ) then null else safe_divide ( [a] , [b] ) )` — `DIV0(NULL, 0)` is NULL in Snowflake and `safe_divide` returns 0 there (live 2026-10-07), hence the guard (BL-357) |
| — | `DIV0NULL(a, b)` → `( if ( isnull ( [a] ) ) then null else safe_divide ( [a] , ifnull ( [b] , 0 ) ) )` — 0 on a zero **or NULL** divisor, NULL on a NULL dividend (`DIV0NULL(1, NULL)` = 0, `DIV0NULL(NULL, 0)` = NULL, live 2026-10-07). It was `safe_divide`, NULL on a NULL divisor (BL-357) |
| — | `CASE WHEN b = 0 THEN 0 ELSE a / NULLIF(b, 0) END` → `safe_divide ( [a] , [b] )` — the form `safe_divide` compiles to (and the to-direction emits), read back as the idiom so a TS → SQL → TS round trip keeps it (**BL-374, ts-cli 0.173.0**; it was `if ( [b] = 0 ) then 0 else [a] / [b]`, the same value). Also `IFF(b = 0, 0, a / NULLIF(b, 0))` / `IF(…)`, and the ELSE written `a / b`. Keyword case, whitespace and redundant parentheses do not matter; `b` must be the same expression in both places, its column references matching exactly, case included (Snowflake quoted `"b"` and `"B"` are different columns). Any other shape — a `NULL` or non-zero THEN, `b <> 0` with the arms swapped, `0 = b`, an extra WHEN, a different divisor — keeps the literal `if … then … else` reading. See "Division and zero" |
| — | `a % b` → the `MOD(` row above, folded at `*` / `/` precedence (`a * b % c` is `(a * b) % c`). It was passed through as a bare `%` (BL-362) |
| — | `a DIV b` — **Snowflake has no `DIV` operator** (it is a syntax error there); refused, never read as a column. Any identifier that follows an operand with no operator is refused (BL-360) |
| `round ( [x] , inc )` → `ROUND(x, d)` when `inc` is a literal power of ten (`0.01` → `2`, `1` → `0`, `100` → `-2`); any other literal → `(inc * ROUND(x / inc))`; non-literal → `(inc * ROUND(x / NULLIF(inc, 0)))`; `round ( [x] , 0 )` is NULL in ThoughtSpot — flag it, never emit `ROUND(x, 0)` | `ROUND(x, d)` → `round ( [x] , 10^-d )` for a literal `d` (`2` → `0.01`, `0` → `1`, `-2` → `100`); non-literal `d` → `sql_double_op ( "ROUND({0}, {1})" , [x] , d )` (row-level only). **The 2nd arg is an increment in ThoughtSpot and a digit count in SQL — never copy it across** (BL-331; see thoughtspot-formula-patterns.md Math Functions) |
| `floor ( [x] )` → `FLOOR(x)` | `FLOOR(x)` → `floor ( [x] )` |
| `ceil ( [x] )` → `CEIL(x)` | `CEIL(x)` → `ceil ( [x] )` |
| `ceil ( [x] )` → `CEIL(x)` | `CEILING(x)` → `ceil ( [x] )` — Snowflake `CEILING` is a synonym of `CEIL`; both map to `ceil` |
| — | `FLOOR(x, s)` / `CEIL(x, s)` / `CEILING(x, s)`, a literal scale → `( floor ( [x] * 10^s ) * 10^-s )` (`s > 0`), `( floor ( [x] / 10^-s ) * 10^-s )` (`s < 0`), `floor ( [x] )` (`s = 0`); `ceil` alike. **Not snapped**, unlike the Databricks row and the Excel translator: Snowflake's own `FLOOR` of a DOUBLE is plain double arithmetic (`FLOOR(0.29::DOUBLE, 2)` = 0.28, `CEIL(1.1::DOUBLE, 2)` = 1.11, `CEIL(1230::DOUBLE, -1)` = 1230, live 2026-10-07), which the unsnapped form reproduces; a NUMBER scales exactly. Multiplied back by the increment (BL-348). A non-literal or \|s\| > 15 scale is refused. **Fixed ts-cli 0.163.0 (BL-361):** the scale was kept on the one-argument `floor` / `ceil` and rejected at import |
| `abs ( [x] )` → `ABS(x)` | `ABS(x)` → `abs ( [x] )` |
| `pow ( [x] , [n] )` → `POWER(x, n)` | `POWER(x, n)` → `pow ( [x] , [n] )` |
| `mod ( [x] , [n] )` → `MOD(x, n)` | `MOD(x, n)` and `x % n` → `sql_double_op ( "MOD({0}, {1})" , [x] , [n] )` when an operand is a row-level column not known to be an integer — native `mod` accepts INT64 only and rejects a DOUBLE at import (probe record §7; M2 `dbxn-002`), and the translator cannot see column types; over an aggregate, a metric reference, between literals, or when both operands are integral by construction (integer literals, INT64 columns, INT64-returning functions), `mod ( [x] , [n] )`. Both take the dividend's sign (BL-362, ts-cli 0.163.0) |
| `sqrt ( [x] )` → `SQRT(x)` | `SQRT(x)` → `sqrt ( [x] )` |
| `ln ( [x] )` → `LN(x)` | `LN(x)` → `ln ( [x] )` |
| `log2 ( [x] )` → `LOG(2, x)` | `LOG(2, x)` → `log2 ( [x] )` |
| `log10 ( [x] )` → `LOG(10, x)` | `LOG(10, x)` → `log10 ( [x] )` |
| `least ( [a] , [b] , ... )` → `LEAST(a, b, ...)` | `LEAST(a, b, ...)` → `least ( [a] , [b] , ... )` |
| `greatest ( [a] , [b] , ... )` → `GREATEST(a, b, ...)` | `GREATEST(a, b, ...)` → `greatest ( [a] , [b] , ... )` |
| `sin ( [x] )` → `SIN(x)` (and `cos`, `tan`, `asin`, `acos`, `atan` alike) | `SIN(x)`, `COS(x)`, `TAN(x)`, `ASIN(x)`, `ACOS(x)`, `ATAN(x)` → `sin ( [x] )`, `cos`, `tan`, `asin`, `acos`, `atan` — **ThoughtSpot trigonometry is in radians**, like Snowflake's (`sin ( 30 )` compiles to `SIN(30)` = −0.988, live 2026-10-07, probe record §7; BL-364) |
| — | `COT(x)` → `( 1 / tan ( [x] ) )` (BL-364). **`COT(0)` differs:** ThoughtSpot's `/` is NULL-safe, so `1 / tan ( 0 )` is NULL where Snowflake `COT(0)` raises division by zero — `ts formula translate` attaches a non-downgrading trap (BL-370) |
| — | `ATAN2(y, x)` → `sql_double_op ( "ATAN2({0}, {1})" , [y] , [x] )` — no catalogued native form; row-level only (BL-364) |
| — | `PI()` → `sql_double_op ( "PI()" )` — the warehouse's own double; `DEGREES(x)` → `( ( [x] * 180 ) / sql_double_op ( "PI()" ) )`, `RADIANS(x)` → `( ( [x] * sql_double_op ( "PI()" ) ) / 180 )` — native, so they work over an aggregate. The product is bracketed: ThoughtSpot reads `a * b / c` as `a * ( b / c )` (BL-365) |

### Division and zero (BL-357, corrected 2026-10-07)

**Decision (user, 2026-10-07): return zero only when the source asks for zero.**
ThoughtSpot `[a] / [b]` compiles to `a / NULLIF(b, 0)` — NULL on a zero divisor, never a
query error. `safe_divide ( a , b )` compiles to `CASE WHEN b = 0 THEN 0 ELSE a / NULLIF(b, 0)
END` — **0** on a zero divisor even when `a` is NULL, NULL on a NULL divisor (probe record §7).

**ThoughtSpot → Snowflake** emits that compiled form verbatim: `safe_divide ( [a] , [b] )` →
`CASE WHEN b = 0 THEN 0 ELSE a / NULLIF(b, 0) END` (BL-366). Not `DIV0(a, b)`, which is NULL
for a NULL `a` over a zero `b`, and not `COALESCE(a / NULLIF(b, 0), 0)`, which is 0 on any
NULL operand. The table below is the **Snowflake → ThoughtSpot** direction.

| Snowflake | ThoughtSpot | Zero divisor | NULL divisor | NULL dividend |
|---|---|---|---|---|
| `x / NULLIF(y, 0)` | `[x] / [y]` | NULL | NULL | NULL |
| `DIV0(x, y)` | `( if ( isnull ( [x] ) ) then null else safe_divide ( [x] , [y] ) )` | 0 | NULL | NULL |
| `DIV0NULL(x, y)` | `( if ( isnull ( [x] ) ) then null else safe_divide ( [x] , ifnull ( [y] , 0 ) ) )` | 0 | 0 | NULL |
| `COALESCE(x / NULLIF(y, 0), 0)` (also `IFNULL`, `NVL`, `ZEROIFNULL`) | `ifnull ( safe_divide ( [x] , [y] ) , 0 )` | 0 | 0 | 0 |
| `COALESCE(x / NULLIF(y, 0), d)` | `ifnull ( [x] / [y] , d )` | d | d | d |
| `CASE WHEN y = 0 THEN 0 ELSE x / NULLIF(y, 0) END` (also `IFF` / `IF`, or ELSE `x / y`) | `safe_divide ( [x] , [y] )` | 0 | NULL | NULL (0 if `y = 0`) |

**Reading the compiled form back (BL-374).** The last row is recognised only in exactly that
shape. The grid proof, over x ∈ {NULL, 0, 2} × y ∈ {NULL, 0, 4}: `y = 0` takes the THEN arm (0)
in both the source and `safe_divide`; `y` NULL makes `y = 0` NULL, so the ELSE arm runs and
`x / NULLIF(NULL, 0)` is NULL, as `safe_divide`; any other `y` gives `x / y` in both. The ELSE arm
is never reached with `y = 0`, so `NULLIF(y, 0)` there is always `y` — which is why the ELSE
written as plain `x / y` is the same value and is recognised too (Snowflake cannot raise its
division-by-zero error on a branch it does not take). The swapped form
`CASE WHEN y <> 0 THEN x / y ELSE 0 END` is **not** equivalent — a NULL `y` takes the 0 arm,
where `safe_divide` is NULL — and stays a literal `if`. The grid is a unit test
(`tests/test_safe_divide_readback.py`).

Every row is Snowflake's own behaviour, probed 2026-10-07 and scored in formula fidelity
M0 (the "After fixes" section of `docs/reviews/2026-10-06-fidelity-m0-snowflake.md`). The
standing "`safe_divide` for ratios" rule — Excel ratios, and plain-division ratios whose
source gives no NULL intent — does **not** override a source that wrote `NULLIF`, `DIV0` or
`DIV0NULL`: each says exactly what it wants on a zero divisor.

**Scalar MIN/MAX trap:** ThoughtSpot `min`/`max` are **aggregate-only** — they reduce a
column to a single value, not compare two columns row-by-row. Snowflake's scalar
`LEAST(a, b)` / `GREATEST(a, b)` map to ThoughtSpot's `least` / `greatest`, NOT to
`min` / `max`. The reverse also applies: when converting a Snowflake Semantic View metric
whose `expr` contains `LEAST(...)` or `GREATEST(...)`, classify the result as a
**dimension** (non-aggregate), not a measure.

### String Functions

> **Each translated formula that compares strings is annotated** (`approximate:` in the
> entry's `annotations`, from `ts snowflake translate-formulas`). ThoughtSpot compares strings
> ignoring case (BL-333), so `=`, `!=`, `<`/`>`, `contains` and `strpos` (and `IN`,
> `STARTSWITH` and `ENDSWITH`, which become those) can match more rows than the source does on
> mixed-case data. The formula is not changed. Detected: a comparison with a string literal or
> a text call (`concat`, `substr`, `left`, `right`, `to_string`, `sql_string_op`), and every
> `contains` or `strpos`. Not detected: two columns compared with each other, since the
> translator does not know column types. A `LIKE` stays the warehouse's own operator and is
> not flagged.

| ThoughtSpot → Snowflake | Snowflake → ThoughtSpot |
|---|---|
| `concat ( [a] , [b] )` → `CONCAT(a, b)` | `CONCAT(a, b)` → `concat ( [a] , [b] )` |
| `concat ( [a] , ' ' , [b] )` → `CONCAT(a, ' ', b)` *(supports N args)* | `CONCAT(a, ' ', b)` → `concat ( [a] , ' ' , [b] )` |
| — | `a \|\| b \|\| c` → `concat ( [a] , [b] , [c] )` — NULL-propagating in both; a chain mixed with another operator is refused; `concat` takes Text only, so a numeric operand fails at import (BL-362; it was refused outright) |
| — | `x LIKE 'p'` / `ILIKE` / `RLIKE` / `REGEXP`, and `NOT LIKE …` → `sql_bool_op ( "{0} LIKE 'p'" , [x] )` — Snowflake's own operator, so `LIKE` stays case-sensitive (no BL-333 divergence) and `RLIKE` keeps its whole-string regex match. A non-literal pattern, `ESCAPE`, or a pattern holding a double quote, a brace or a backslash is refused; a pattern holding a quote is bound, `sql_bool_op ( "{0} LIKE {1}" , x , "O'B%" )` (BL-365) (BL-362) |
| `substr ( [x] , [start] , [len] )` → `SUBSTR(x, start + 1, len)` — fold a literal start (`substr ( x , 1 , 3 )` → `SUBSTR(x, 2, 3)`) | `SUBSTR(x, start, len)` → `substr ( [x] , start - 1 , [len] )`, folded for a literal start: `SUBSTR(x, 2, 3)` → `substr ( [x] , 1 , 3 )`; `SUBSTR(x, start)` → `substr ( [x] , start - 1 , strlen ( [x] ) )`. **Not a rename (BL-340, fixed ts-cli 0.160.0):** ThoughtSpot `substr` is **zero**-based (`substr ( s , 2 , 3 )` compiles to `SUBSTRING(s, (2 + 1), 3)`) and Snowflake's start is 1-based, so the old identity row returned every substring shifted one character (`'Apple'` → `'ple'`, not `'ppl'`). A literal start **≤ 0**, or a non-literal start, becomes `sql_string_op ( "SUBSTR({0}, -3, 2)" , [x] )` (start as `{1}` when it is a column): Snowflake counts a negative start from the end and treats 0 as 1 ([SUBSTR](https://docs.snowflake.com/en/sql-reference/functions/substr)), which `substr` does not define. Live: formula fidelity M0 after-fixes run, 2026-10-06 (`sf-str-004`, `-009`, `-010`, `-011` MATCH) |
| `substr ( [x] , [start] , [len] )` → `SUBSTRING(x, start + 1, len)` | `SUBSTRING(x, start, len)` → same as `SUBSTR` above (Snowflake `SUBSTRING` is a synonym) — `substr ( [x] , start - 1 , [len] )`, pass-through for a start ≤ 0 or a non-literal start (BL-340) |
| `strlen ( [x] )` → `LENGTH(x)` | `LENGTH(x)` → `strlen ( [x] )` |
| `left ( [x] , [n] )` → `LEFT(x, n)` | `LEFT(x, n)` → `left ( [x] , [n] )` |
| `right ( [x] , [n] )` → `RIGHT(x, n)` | `RIGHT(x, n)` → `right ( [x] , [n] )` |
| `strpos ( [x] , 'val' )` → `POSITION('val' IN x)` | `POSITION('val' IN x)` → `strpos ( [x] , 'val' )` — **Case semantics differ (BL-333):** ThoughtSpot's native form is case-insensitive — it lowercases both sides at compile time (live-verified 2026-10-06, se-thoughtspot; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-comparison-is-case-insensitive)) — while Snowflake's default collation is case-sensitive. Exact only on data of consistent case; the translator is unchanged. |
| `strpos ( [x] , 'val' )` → `POSITION('val' IN x)` | `LOCATE('val', x)` → `strpos ( [x] , 'val' )` — **argument order is REVERSED**: Snowflake takes (needle, haystack), `strpos` takes (haystack, needle). Verified against `sv_sql._ARG_SWAP` |
| `sql_string_op ( "UPPER({0})" , [x] )` → `UPPER(x)` | `UPPER(x)` → `sql_string_op ( "UPPER({0})" , [x] )` — no native `upper` in TS |
| `sql_string_op ( "LOWER({0})" , [x] )` → `LOWER(x)` | `LOWER(x)` → `sql_string_op ( "LOWER({0})" , [x] )` — no native `lower` in TS |
| `sql_string_op ( "TRIM({0})" , [x] )` → `TRIM(x)` | `TRIM(x)` → `sql_string_op ( "TRIM({0})" , [x] )` — no native `trim` in TS |
| `sql_string_op ( "LTRIM({0})" , [x] )` → `LTRIM(x)` | `LTRIM(x)` → `sql_string_op ( "LTRIM({0})" , [x] )` — no native `ltrim` in TS |
| `sql_string_op ( "RTRIM({0})" , [x] )` → `RTRIM(x)` | `RTRIM(x)` → `sql_string_op ( "RTRIM({0})" , [x] )` — no native `rtrim` in TS |
| `sql_string_op ( "REPLACE({0}, {1}, {2})" , [x] , [old] , [new] )` → `REPLACE(x, old, new)` | `REPLACE(x, old, new)` → `sql_string_op ( "REPLACE({0}, {1}, {2})" , [x] , [old] , [new] )` — no native `replace` in TS |
| `contains ( [x] , 'val' )` → `CONTAINS(x, 'val')` | `CONTAINS(x, 'val')` → `contains ( [x] , 'val' )` — **Case semantics differ (BL-333):** ThoughtSpot's native form is case-insensitive — it lowercases both sides at compile time (live-verified 2026-10-06, se-thoughtspot; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-comparison-is-case-insensitive)) — while Snowflake's default collation is case-sensitive. Exact only on data of consistent case; the translator is unchanged. |
| `( strpos ( [x] , 'val' ) = 1 )` → `STARTSWITH(x, 'val')` | `STARTSWITH(x, 'val')` → `( strpos ( [x] , 'val' ) = 1 )` — no native `starts_with` in TS; `strpos` is 1-based. **The outer parens are what the CLI emits** and are load-bearing under composition: a bare `a = 1` inside a larger expression (`NOT STARTSWITH(...)`, `... AND ...`) can re-associate **Case semantics differ (BL-333):** ThoughtSpot's native form is case-insensitive — it lowercases both sides at compile time (live-verified 2026-10-06, se-thoughtspot; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-comparison-is-case-insensitive)) — while Snowflake's default collation is case-sensitive. Exact only on data of consistent case; the translator is unchanged. |
| `( substr ( [x] , strlen ( [x] ) - strlen ( 'val' ) , strlen ( 'val' ) ) = 'val' )` → `ENDSWITH(x, 'val')` | `ENDSWITH(x, 'val')` → `( substr ( [x] , strlen ( [x] ) - strlen ( 'val' ) , strlen ( 'val' ) ) = 'val' )` — no native `ends_with` in TS. Outer parens as for `STARTSWITH` above: the CLI emits them and they are load-bearing under composition **Case semantics differ (BL-333):** ThoughtSpot's native form is case-insensitive — it lowercases both sides at compile time (live-verified 2026-10-06, se-thoughtspot; [formula reference](../../schemas/thoughtspot-formula-patterns.md#string-comparison-is-case-insensitive)) — while Snowflake's default collation is case-sensitive. Exact only on data of consistent case; the translator is unchanged. |

> **Three translations the CLI performs are UNVERIFIED — do not rely on them yet**
> (BL-226, 2026-08-28). `sv_sql.py` translates `LPAD`→`lpad`, `RPAD`→`rpad` and
> `REPEAT`→`repeat`, and none of those three TS names appears in
> [../../schemas/thoughtspot-formula-patterns.md](../../schemas/thoughtspot-formula-patterns.md)
> — neither as valid nor as struck-through. That is *unverified*, which is a weaker
> claim than wrong: they may work. They are named here rather than given rows,
> because a row asserts a mapping holds. (`ZEROIFNULL` was the fourth; since ts-cli
> 0.163.0 it is `ifnull ( x , 0 )`, a catalogued, probed form — Conditional Functions
> above.) Probe each on a live instance,
> then add a catalog row and a table row here — or route it through a `sql_string_op`
> pass-through as the six BL-170 names below are.

> **`trim` / `ltrim` / `rtrim` / `replace` / `starts_with` / `ends_with` are NOT native
> ThoughtSpot formula functions** — live-verified 2026-07-29 on se-thoughtspot (BL-170),
> each rejected by the parser with `Search did not find "<fn> ("`, the same signature
> `upper`/`lower` produce. The pass-throughs and compositions above were verified to import
> cleanly in the same pass.

### Type Conversion Functions

| ThoughtSpot → Snowflake | Snowflake → ThoughtSpot |
|---|---|
| `to_integer ( [x] )` → `CAST(x AS INTEGER)` | `CAST(x AS INTEGER)` → `to_integer ( [x] )` — also `BIGINT`: Snowflake's integer types are all `NUMBER(38,0)`, and `to_integer` compiles to Snowflake's own INT cast, which rounds half away from zero like the source (`to_integer ( 2.7 )` = 3, probe record §7). Unlike Databricks, where `to_integer` is 32-bit (BL-359) |
| `to_integer ( [x] )` → `CAST(x AS NUMBER)` | `CAST(x AS NUMBER)` / `NUMBER(p)` / `NUMBER(38,0)` / `DECIMAL` / `NUMERIC` with scale 0 → `to_integer ( [x] )`; `NUMBER(p, s)` with `s > 0` → `sql_double_op ( "CAST({0} AS NUMBER(p,s))" , [x] )` row-level (`TRY_CAST` stays `TRY_CAST` in the template), `round ( [x] , 10^-s )` over an aggregate — not exact on a DOUBLE total at a half, so `ts formula translate` marks it APPROXIMATED. **Fixed ts-cli 0.163.0 (BL-359):** these were `to_double`, but Snowflake's default scale is 0 and the cast **rounds** (`CAST(2.5 AS NUMBER)` = 3, `CAST(2.567 AS NUMBER(10,2))` = 2.57, live 2026-10-07) |
| `to_double ( [x] )` → `CAST(x AS DOUBLE)` | `CAST(x AS DOUBLE)` → `to_double ( [x] )` |
| `to_string ( [x] )` → `CAST(x AS VARCHAR)` | `CAST(x AS VARCHAR)` / `TEXT` / `STRING` / `CHAR` (any length, and `TRY_CAST`) → **refused** (`UntranslatableError`, so it lands in the unmapped report). It was `to_string ( [x] )`: ThoughtSpot rejects one-argument `to_string` on a DATE (M0 `sf-date-011`) and on Text (probe record §7), and nothing shows it renders a number as Snowflake's cast does. Probe record §7 has it matching on a `NUMBER(…,2)` column (`95000.00`) and an integer literal only, and the translator cannot see a column's type. Task 8b, trap 11 of the translator-traps audit. `TO_VARCHAR(x)` (next row) is the warehouse's own rendering and stays |
| *(no direct equivalent)* | `TO_CHAR(x, fmt)` / `TO_VARCHAR(x, fmt)` → `sql_string_op ( "TO_CHAR({0}, 'fmt')" , [x] )`; one-argument `TO_CHAR(x)` → `sql_string_op ( "TO_CHAR({0})" , [x] )` (the identity on text; Snowflake's own rendering otherwise). **Fixed ts-cli 0.160.0 (BL-343):** the format used to be dropped and one-argument `to_string ( [x] )` emitted, which ThoughtSpot rejects on a DATE (*Function to_string expects 2 arguments, found 1*, VALIDATE_ONLY 2026-10-06) and on Text (probe record §7). No ThoughtSpot function is documented as an exact equivalent of a Snowflake format model, so the format stays in the warehouse. **Exact with a format; without one, a date or timestamp renders by `DATE_OUTPUT_FORMAT` / `TIMESTAMP_OUTPUT_FORMAT` of ThoughtSpot's connection session**, which may differ from the session the source ran in. **A format with double-quoted literal text (`'YYYY"m"MM'`) is refused:** a `sql_*_op` template has no escape for `"` — `\"` was live-probed and rejected at import (M0 `sf-date-018`, 2026-10-06). A brace or backslash is refused too. Live: M0 after-fixes run, 2026-10-06 (`sf-date-011`, `-017`, `sf-str-012`, `-013` MATCH) |
| *(no direct equivalent)* | `TO_NUMBER(x)` / `TO_DECIMAL(x)` / `TO_NUMERIC(x)` → `to_integer ( [x] )`; `TO_NUMBER(x, p, s)` with `s = 0` → `to_integer ( [x] )`, with `s > 0` → `sql_double_op ( "TO_NUMBER({0}, p, s)" , [x] )` row-level, `round ( [x] , 10^-s )` over an aggregate; with a format model → `sql_double_op ( "TO_NUMBER({0}, 'fmt')" , [x] )`. **Fixed ts-cli 0.163.0 (BL-359):** all were `to_double ( [x] )`, but the default scale is 0 and the conversion rounds (`TO_NUMBER('2.5')` = 3, `TO_DECIMAL(2.567, 10, 2)` = 2.57, live 2026-10-07) |
| *(no direct equivalent)* | `TRY_CAST(x AS INTEGER)` → `to_integer ( [x] )` — TRY_ variants produce NULL on failure; ThoughtSpot `to_integer` also produces NULL on failure |
| *(no direct equivalent)* | `CAST(x AS DATE)` → `to_date ( [x] )` — drops the time of day, as the source does |
| *(no direct equivalent)* | `CAST(x AS TIMESTAMP)` / `TIMESTAMP_NTZ` / `TIMESTAMP_LTZ` / `TIMESTAMP_TZ` / `DATETIME` (and `TRY_CAST`) → **refused** (`UntranslatableError`, so it lands in the unmapped report). ThoughtSpot has no cast to a timestamp, and the old mapping, `to_date ( [x] )`, is a DATE function: the time of day was lost, or import failed over a date-valued input (BL-662 item 1). Task 8b, trap 11 of the translator-traps audit |
| *(no direct equivalent)* | `TRUNC(x[, d])` → `sql_double_op ( "TRUNC({0}, d)" , [x] )` (row-level `x`); over an aggregate (including a metric reference), the sign-split `( if ( x >= 0 ) then floor ( round ( x * 10^d , 0.000001 ) ) / 10^d else ceil ( round ( x * 10^d , 0.000001 ) ) / 10^d )` (`x / inc … * inc` when `d < 0`; plain `floor`/`ceil` when `d = 0`). The `round ( … , 0.000001 )` guard is required: `0.29 / 0.01` is `28.999999999999996` in DOUBLE, so an unguarded `floor` truncates 0.29 to 0.28. Residual: a value within 5e-7 of an increment below a boundary snaps up to it. A non-literal `d` over an aggregate is refused. ThoughtSpot has no truncate. **Revised 2026-10-06 (BL-331):** this row said `round ( [x] , 0 )`, which is wrong twice — `round` rounds rather than truncates, and `round(x, 0)` evaluates to NULL. `TRUNC(date, 'unit')` is date truncation: same as `DATE_TRUNC('unit', date)` |

### Date Functions

| ThoughtSpot → Snowflake | Snowflake → ThoughtSpot |
|---|---|
| `year ( [date] )` → `YEAR(date)` | `YEAR(date)` → `year ( [date] )` |
| `year ( [date] , fiscal )` → **Untranslatable at expr level** — see the `module_custom_instructions` mitigation below | — |
| `quarter_number ( [date] )` → `QUARTER(date)` | `QUARTER(date)` → `quarter_number ( [date] )` |
| `quarter_number ( [date] , fiscal )` → **Untranslatable at expr level** — see the `module_custom_instructions` mitigation below | — |
| `month ( [date] )` → `MONTH(date)` | `MONTH(date)` → `month ( [date] )` |
| `day ( [date] )` → `DAY(date)` | `DAY(date)` → `day ( [date] )` |
| `hour_of_day ( [date] )` → `HOUR(date)` | `HOUR(date)` → `hour_of_day ( [date] )` |
| `day_number_of_week ( [date] )` → `DAYOFWEEKISO(date)` — **never `DAYOFWEEK`** | `DAYOFWEEK(date)` → `mod ( day_number_of_week ( [date] ) , 7 )`; `DAYOFWEEKISO(date)` → `day_number_of_week ( [date] )`. **Not a rename (BL-334, fixed ts-cli 0.156.2).** `day_number_of_week` is fixed 1 = Monday … 7 = Sunday (live-verified 2026-10-06; it compiles to `(MOD((DATEDIFF(day, DATE '1970-01-01', d) + 3), 7) + 1)`, not `DAYOFWEEK`). Snowflake `DAYOFWEEK` under the default `WEEK_START = 0` "Returns 0 (Sunday) to 6 (Saturday)" ([date & time functions](https://docs.snowflake.com/en/sql-reference/functions-date-time), [WEEK_START](https://docs.snowflake.com/en/sql-reference/parameters) — default "0 (legacy Snowflake behavior)"); `DAYOFWEEKISO` is 1 (Monday) … 7 (Sunday) regardless of `WEEK_START`. `EXTRACT(<part> FROM d)` takes the same path for the documented part aliases `dayofweek`/`weekday`/`dow`/`dw` and `dayofweekiso`/`weekday_iso`/`dow_iso`/`dw_iso`. **A non-default `WEEK_START` (1–7) changes what `DAYOFWEEK` means** (1–7 from that day); the translator cannot see session parameters and assumes the default. Offset math: `formula_common.ts_weekday_number` |
| `day_number_of_year ( [date] )` → `DAYOFYEAR(date)` | `DAYOFYEAR(date)` → `day_number_of_year ( [date] )` |
| `week_number_of_year ( [date] )` → `WEEKOFYEAR(date)` | `WEEKOFYEAR(date)` → `week_number_of_year ( [date] )` — `week_number_of_year`'s compiled SQL uses ISO-style Thursday logic (2026-01-04 → 1, live 2026-10-06); Snowflake `WEEKOFYEAR` follows `WEEK_OF_YEAR_POLICY` / `WEEK_START`, so the two agree only under ISO settings (BL-334) |
| *(no direct equivalent — `diff_months` is a boundary count; see `DATEDIFF('month', …)` below)* | `MONTHS_BETWEEN(a, b)` → `sql_double_op ( "MONTHS_BETWEEN({0}, {1})" , [a] , [b] )` — **same order, no swap** (BL-336; positive when `a` is later). **Not `diff_months` (BL-342, fixed ts-cli 0.160.0):** Snowflake returns a *fractional* month count — 31-day months, integral only when both dates are the same day of the month or both month ends, 6 decimal places ([docs](https://docs.snowflake.com/en/sql-reference/functions/months_between)) — while `diff_months` counts month boundaries crossed (Jan 20 → Mar 15: 1.838710 vs 2). The rename was a silent wrong number marked TRANSLATED. The pass-through is exact by construction (M0 after-fixes, `sf-date-010` MATCH incl. the Mar 31 / Feb 28 month-end pairs); over an aggregate it is refused |
| `date ( [datetime] )` → `DATE(datetime)` | `DATE(datetime)` → `date ( [datetime] )` |
| `start_of_month ( [date] )` → `DATE_TRUNC('MONTH', date)` | `DATE_TRUNC('MONTH', date)` → `start_of_month ( [date] )` |
| `diff_days ( [end] , [start] )` → `DATEDIFF('day', start, end)` | `DATEDIFF('day', start, end)` → `diff_days ( [end] , [start] )` |
| `diff_months ( [end] , [start] )` → `DATEDIFF('month', start, end)` | `DATEDIFF('month', start, end)` → `diff_months ( [end] , [start] )` — **Exact** — both count month boundaries (Jan 31 → Feb 1 = 1; live-verified 2026-10-06, se-thoughtspot) |
| `diff_years ( [end] , [start] )` → `DATEDIFF('year', start, end)` | `DATEDIFF('year', start, end)` → `diff_years ( [end] , [start] )` — **Exact** — `diff_years` compiles to `EXTRACT(YEAR FROM end) - EXTRACT(YEAR FROM start)`, the same calendar-year difference (Dec 31 → Jan 1 = 1; live-verified 2026-10-06); **fixed in `sv_sql` ts-cli 0.160.0 (BL-341)** — it emitted `diff_days / 365` (Dec 31 → Jan 1 = 0.00274, not 1); M0 `sf-date-003` MATCH |
| `diff_time ( [end] , [start] )` → `DATEDIFF('second', start, end)` | `DATEDIFF('second', start, end)` → `diff_time ( [end] , [start] )` — **Exact** — `diff_time` compiles to `TIMESTAMPDIFF(second, start, end)` (probe record §7) |
| `diff_quarters ( [end] , [start] )` → `DATEDIFF('quarter', start, end)` | `DATEDIFF('quarter', start, end)` → `diff_quarters ( [end] , [start] )` — **Exact** — compiles to `CEIL(month-index(end) / 3) - CEIL(month-index(start) / 3)`, a quarter-boundary count (M0 `sf-date-012` MATCH, 2026-10-06) |
| `diff_weeks ( [end] , [start] )` → `DATEDIFF('week', start, end)` *(Monday-start sessions only)* | `DATEDIFF('week', start, end)` → `sql_int_op ( "DATEDIFF(week, {0}, {1})" , [start] , [end] )` — **an exact pass-through, not `diff_weeks`** (#572 review). `diff_weeks` compiles to epoch day arithmetic with a *fixed* Monday week start, while Snowflake `DATEDIFF(week)` counts week boundaries per `WEEK_START` (0 = legacy, Monday), so `diff_weeks` is right only under `WEEK_START` 0 or 1 — and the converter has no channel to show that trap. The pass-through runs under the warehouse session's `WEEK_START`. Over an aggregate it is refused. Never `diff_days / 7`, a fractional span count. M0 `sf-date-013` MATCH (Sun 2026-10-04 → Sat 2026-10-10 = 1) |
| `diff_hours ( [end] , [start] )` → `DATEDIFF('hour', start, end)` — equal except on a TIMESTAMP_TZ with a non-whole-hour offset | `DATEDIFF('hour', start, end)` → `sql_int_op ( "DATEDIFF(hour, {0}, {1})" , [start] , [end] )` — **an exact pass-through, not `diff_hours`** (#572 review). `diff_hours` compiles to `DATEDIFF('HOUR', DATE '1970-01-01', end) - DATEDIFF('HOUR', DATE '1970-01-01', start)`: a boundary count in **UTC**. On DATE and TIMESTAMP_NTZ that equals Snowflake (10:59 → 11:01 = 1, 10:00:30 → 10:59:59 = 0; M0 `sf-ts-001`), but on a TIMESTAMP_TZ at +05:30 Snowflake counts local hours and `diff_hours` UTC ones — 4 of 10 rows wrong (M0 `sf-ts-005`, [probe record](../../../docs/reviews/2026-10-06-formula-semantics-probes.md)). The translator cannot see column types, so it passes through |
| `diff_minutes ( [end] , [start] )` → `DATEDIFF('minute', start, end)` | `DATEDIFF('minute', start, end)` → `diff_minutes ( [end] , [start] )` — **Exact** — the same epoch-anchored boundary form, and every real UTC offset is whole minutes: equal on DATE, TIMESTAMP_NTZ (23:59:59 → 00:00:01 = 1) and TIMESTAMP_TZ at +05:30 (M0 `sf-date-015`, `sf-ts-002`, `sf-ts-006`, 2026-10-06). `sv_sql` also accepts Snowflake's documented part aliases (`yy`, `qtr`, `wk`, `hh`, `hh24`, `mi`, `sec`, …) |
| `today ()` → `CURRENT_DATE()` | `CURRENT_DATE()` → `today ()` |
| `now ()` → `CURRENT_TIMESTAMP()` | `CURRENT_TIMESTAMP()` → `now ()` |
| `add_days ( [date] , [n] )` → `DATEADD('day', n, date)` | `DATEADD('day', n, date)` → `add_days ( [date] , [n] )` |
| `add_weeks ( [date] , [n] )` → `DATEADD('week', n, date)` | `DATEADD('week', n, date)` → `add_weeks ( [date] , [n] )` |
| `add_months ( [date] , [n] )` → `DATEADD('month', n, date)` | `DATEADD('month', n, date)` → `add_months ( [date] , [n] )` |

Note: `DATEDIFF` argument order is reversed — ThoughtSpot uses `(end, start)`,
Snowflake uses `(part, start, end)`. `DATEADD` argument order also differs —
ThoughtSpot uses `(date, n)`, Snowflake uses `(part, n, date)`.

**Fiscal calendar functions** (`year([date], fiscal)`, `quarter_number([date], fiscal)`)
remain **untranslatable at the expression level** — there is no fiscal calendar parameter
in Snowflake SV `expr` syntax. The column's `expr` is still omitted from the YAML.

**Mitigation (do this instead of a bare OMIT):** log the formula in the Unmapped Report
*and* surface a suggested `module_custom_instructions.sql_generation` snippet so Cortex
Analyst can approximate fiscal-year grouping at the SQL-generation layer. This is the
spec's own example: its complete example puts this exact instruction under
`module_custom_instructions.sql_generation`. See
[snowflake-schema.md](../../schemas/snowflake-schema.md). Do **not** suggest the top-level
`custom_instructions` key. The spec marks it legacy, and it cannot coexist with
`module_custom_instructions`: a view that sets both fails with 392410 (live 2026-11-08,
BL-450). In DDL the same text is `AI_SQL_GENERATION '<text>'`.

```yaml
module_custom_instructions:
  sql_generation: >
    Always use fiscal year (April-March) for date grouping unless the user
    explicitly asks for calendar year.
```

This is a Cortex-Analyst-level mitigation, not an expression-level translation — it
changes how Cortex Analyst reasons about date grouping in natural-language queries, but
does not restore a fiscal `expr` for the omitted column. Adjust the month boundary in
the snippet to match the model's actual fiscal calendar before emitting it.

### A note on `ts_first_day_of_week` / `last_n_days` (not real TS function names)

Neither `ts_first_day_of_week(...)` nor `last_n_days(...)` appears in ThoughtSpot's
formula function set (see
[thoughtspot-formula-patterns.md](../../schemas/thoughtspot-formula-patterns.md)) —
they are not confirmed-untranslatable ThoughtSpot functions and must not be cited as
such. They are candidates for future translation, not hard blockers:

- **`start_of_week([date])`** is the real ThoughtSpot function in this space (see
  thoughtspot-formula-patterns.md). It is structurally identical to `start_of_month`
  above and a plausible candidate for `DATE_TRUNC('WEEK', date)` — not yet added to
  the verified table above; verify week-start-day alignment (ISO Monday-start vs.
  ThoughtSpot's configured week start) before adding it as a confirmed rule.
- A "last N days" filter has no single matching TS function name, but a boolean
  formula expressing it (e.g. `[date] >= add_days(today(), -n)`) is a plausible
  candidate for `col >= DATEADD('day', -n, CURRENT_DATE())` — not yet verified against
  a live instance.

---

## SQL Pass-Through Functions

Pass-through policy: scalar reliable, aggregate flag for review — see PT1 in ../../schemas/ts-model-conversion-invariants.md

ThoughtSpot's `sql_*` pass-through functions embed raw SQL templates with positional
`{0}`, `{1}` placeholders for column references. Since the templates contain valid
Snowflake SQL, they can be translated directly by substituting column references.

**Function variants:**

| ThoughtSpot function | Return type | Semantic view field |
|---|---|---|
| `sql_string_op(template, args...)` | VARCHAR | Dimension |
| `sql_int_op(template, args...)` | INTEGER | Dimension |
| `sql_bool_op(template, args...)` | BOOLEAN | Dimension |
| `sql_double_op(template, args...)` | DOUBLE | Dimension |
| `sql_date_op(template, args...)` | DATE | Dimension |
| `sql_string_aggregate_op(template, args...)` | VARCHAR | Metric |
| `sql_int_aggregate_op(template, args...)` | INTEGER | Metric |
| `sql_double_aggregate_op(template, args...)` | NUMBER | Metric |

**Translation rule:**

1. Extract the template string (first argument, in quotes)
2. Replace `{0}`, `{1}`, `{2}`, ... with the resolved column references
   (same `table.COLUMN` format as other expressions)
3. Use the resulting SQL as the `expr` value
4. Non-aggregate variants (`sql_string_op`, `sql_int_op`, etc.) → dimension
5. Aggregate variants (`sql_*_aggregate_op`) → metric
6. If the template contains `OVER (...)` → window function metric

**Example — `sql_string_aggregate_op("listagg({0}, ' - ') within group (order by {0} desc)", Product Name)` ⚑ flag for review (PT1):**

```yaml
metrics:
  - name: product_list
    expr: "LISTAGG(products.PRODUCT_NAME, ' - ') WITHIN GROUP (ORDER BY products.PRODUCT_NAME DESC)"
```

**Example — `sql_int_aggregate_op("rank() over (partition by {0} order by sum({1}) desc)", Category Name, Quantity)` ⚑ flag for review (PT1):**

```yaml
metrics:
  - name: category_quantity_rank
    expr: "RANK() OVER (PARTITION BY categories.CATEGORY_NAME ORDER BY SUM(order_detail.QUANTITY) DESC)"
```

**Example — `sql_string_op("get({0},{1})::text", json_col, locale)`:**

```yaml
dimensions:
  - name: locale_value
    expr: "GET(table.JSON_COL, table.LOCALE)::TEXT"
    data_type: TEXT
```

**Reverse translation (semantic view → ThoughtSpot):**

Any `expr` that uses Snowflake-specific syntax not covered by ThoughtSpot's native
functions can be wrapped in the appropriate `sql_*` pass-through:

- Scalar text expression → `sql_string_op("template", col1, col2)`
- Scalar numeric expression → `sql_int_op(...)` or `sql_double_op(...)`
- Aggregate expression → `sql_string_aggregate_op(...)` or `sql_double_aggregate_op(...)`

Replace each column reference with `{0}`, `{1}`, ... positional placeholders.

**A row-level pass-through never wraps an aggregate** (task 8b, trap 14 of the
translator-traps audit). `translate-formulas` refuses any formula in which an argument of
`sql_string_op`, `sql_int_op`, `sql_double_op`, `sql_bool_op`, `sql_date_op` or
`sql_date_time_op` holds an aggregate or a metric reference: `UPPER(MAX(s))`,
`SECOND(MAX(d))`, `DATE_TRUNC('hour', MAX(d))`, `REPLACE(MAX(s), 'a', 'b')`,
`MAX(s) LIKE 'A%'` and the rest. It was `sql_string_op ( "UPPER({0})" , max ( [T::s] ) )`;
nothing in the repo shows what ThoughtSpot does with that. The check runs once, over the
whole translated formula, so it covers every function emitted as a pass-through.
`SUBSTR`, `TO_CHAR`, `MONTHS_BETWEEN` and `DATEDIFF` refused this shape already. A native
wrapper is unaffected: `CAST(SUM(x) AS BIGINT)` is still `to_integer ( sum ( [x] ) )`, and
`MAX(UPPER(s))` is still `max ( sql_string_op ( "UPPER({0})" , [s] ) )`.

**Edge case — template references a parameter:** If any argument to the `sql_*`
function is a ThoughtSpot parameter (e.g. `[locale]`), the formula is
**untranslatable** because the parameter cannot be resolved to a static column.

### JSON / VARIANT path access — emit bracket notation

Snowflake's colon-and-dot path syntax for semi-structured access
(`PARSE_JSON(...):key.subkey`, `col:key`, `GET_PATH(...)`) is valid in a Semantic View
`expr`, but **fails ThoughtSpot's `sql_*_op` template parser**. When wrapping such an
expression in a pass-through, convert the path to `['key']['subkey']` bracket notation.
Bracket notation is equally valid Snowflake SQL, so the emitted template both imports
into ThoughtSpot and executes on Snowflake. Canonical rule:
[../../schemas/thoughtspot-formula-patterns.md](../../schemas/thoughtspot-formula-patterns.md#json--variant-path-access--bracket-notation-only).

| Snowflake SV `expr` (colon path) | ThoughtSpot formula (bracket notation) |
|---|---|
| `PARSE_JSON(t.JSON_STRING):address` | `sql_string_op ( "PARSE_JSON({0})['address']" , [T::JSON_STRING] )` |
| `PARSE_JSON(t.JSON_STRING):address.city::STRING` | `sql_string_op ( "PARSE_JSON({0})['address']['city']" , [T::JSON_STRING] )` |

The `::STRING` cast is optional — `sql_string_op` returns VARCHAR. Verified on Snowflake
2026-07-15.

---

## Window and Analytical Functions

Snowflake Semantic Views support **window function metrics** natively. These are
translatable — they produce a metric with `OVER (...)` syntax. Window function metrics
have two restrictions: they cannot be referenced by dimensions/facts, and they cannot
be used in the definition of other metrics.

### Cumulative Functions

ThoughtSpot syntax: `cumulative_{func}(measure, attr1 [, attr2, ...])`

- The **measure** argument is the column to aggregate
- The **attribute arguments** define the `ORDER BY` columns in the window
- Any additional dimensions the user adds at query time are **dynamically** added
  to `PARTITION BY` — this is achieved using `PARTITION BY EXCLUDING`

**Translation requires two metrics:**

1. A **base metric** that aggregates the measure column
2. A **window function metric** that applies the cumulative function over the base metric

**Translation rules:**

| ThoughtSpot function | Base metric | Window function metric |
|---|---|---|
| `cumulative_sum(measure, attr1, attr2)` | `SUM(measure)` | `SUM(base_metric) OVER (PARTITION BY EXCLUDING attr1, attr2 ORDER BY attr1, attr2 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)` |
| `cumulative_average(measure, attr1, attr2)` | `SUM(measure)` | `AVG(base_metric) OVER (PARTITION BY EXCLUDING attr1, attr2 ORDER BY attr1, attr2 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)` |
| `cumulative_max(measure, attr1, attr2)` | `MAX(measure)` | `MAX(base_metric) OVER (PARTITION BY EXCLUDING attr1, attr2 ORDER BY attr1, attr2 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)` |
| `cumulative_min(measure, attr1, attr2)` | `MIN(measure)` | `MIN(base_metric) OVER (PARTITION BY EXCLUDING attr1, attr2 ORDER BY attr1, attr2 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)` |

**Note on inner aggregates:**
- `cumulative_sum` and `cumulative_average` use `SUM` as the inner (base) aggregate
- `cumulative_max` and `cumulative_min` use `MAX` / `MIN` as the inner aggregate

**Example — `cumulative_sum(Amount, Customer Code, Product)`:**

```yaml
metrics:
  - name: line_total
    expr: SUM(order_detail.LINE_TOTAL)
  - name: cumulative_line_total
    expr: "SUM(order_detail.line_total) OVER (PARTITION BY EXCLUDING customers.customer_code, products.product_name ORDER BY customers.customer_code, products.product_name ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"
```

**How `PARTITION BY EXCLUDING` mimics ThoughtSpot's dynamic behavior:**

| Dimensions in query | Effective PARTITION BY | Effective ORDER BY |
|---|---|---|
| `customer_code` | *(empty)* | `customer_code` |
| `country`, `customer_code` | `country` | `customer_code` |
| `country`, `customer_code`, `product_name` | `country` | `customer_code, product_name` |

**Reverse translation (semantic view → ThoughtSpot):**

```
SUM(metric) OVER (
  PARTITION BY EXCLUDING dim1, dim2
  ORDER BY dim1, dim2
  ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
)
→ cumulative_sum(measure_column, dim1, dim2)
```

Match the outer window function to determine the ThoughtSpot function name:
`SUM` → `cumulative_sum`, `AVG` → `cumulative_average`,
`MAX` → `cumulative_max`, `MIN` → `cumulative_min`.

**Reverse translation — ORDER BY only (no PARTITION BY EXCLUDING):**

`SUM(tbl.metric) OVER (ORDER BY tbl.order_col ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT
ROW)`, or the same with no frame (SQL's default), translates to
`cumulative_sum ( [T::col] , [T::order_col] )` with a grain note (BL-323). The source runs
one window across every other dimension; ThoughtSpot's `cumulative_*` partitions by the
other dimensions the search carries. They agree when the search groups by the order column
alone. **Corrected 2026-11-28:** this section prescribed
`moving_sum ( group_aggregate ( … ) , -1 , 0 , [T::order_col] )`, which ThoughtSpot rejects at
query time (`INVALID_WINDOWING_FUNCTION_ARGUMENTS`, live), and a `group_aggregate` fixes the
measure's grain, not the window's partition.

**Decision table for cumulative reverse translation:**

| SV window clause | ThoughtSpot translation | Rationale |
|---|---|---|
| `PARTITION BY EXCLUDING dim ORDER BY dim ROWS UNBOUNDED PRECEDING` | `cumulative_sum ( [T::col] , [T::dim] )` | EXCLUDING matches TS's dynamic partition behaviour |
| `ORDER BY dim ROWS UNBOUNDED PRECEDING` (no PARTITION BY), or `ORDER BY dim` with no frame (SQL's default frame) | `cumulative_sum ( [T::col] , [T::dim] )` with a grain note (BL-323) | The source runs one window across every other dimension; ThoughtSpot partitions by the other searched dimensions, so they agree only when the search groups by the order column alone. **Corrected 2026-11-28:** this row said `moving_sum ( … , -1 , 0 , … )`, which ThoughtSpot rejects at query time |
| `PARTITION BY dim1 ORDER BY dim2 ROWS UNBOUNDED PRECEDING` (fixed partition) | **Refused** by `translate-formulas` (BL-242), with the reason | No native form: a window cannot declare its own partition — see the caveat below |

The `moving_sum ( group_aggregate ( … ) , -1 , 0 , … )` form this table used to give
imported via TML (2026-07-10) but fails at query time: `( -1 , 0 )` starts the frame after
it ends, and ThoughtSpot rejects it (`INVALID_WINDOWING_FUNCTION_ARGUMENTS`, live
2026-11-28). Import acceptance is not query validity.

**Why the fixed-partition row is refused (2026-07-30; refused in code since 2026-11-28).**
The form this row used to give was an approximation, not an equivalence: `group_aggregate` fixes the grain of the **measure** being windowed; it does not
give `moving_sum` a `PARTITION BY`. `moving_sum` has **no partition argument at all** — confirmed
by rejection on `se-thoughtspot`, 2026-07-30: a `{ [attr] }` or `query_groups ( )` argument after
the order columns is rejected at the parser, in both `moving_*` and `cumulative_*`. So the window
`moving_sum` actually evaluates over is still completed from the query's own dimensions, and the
translation reproduces the source's numbers only when the search carries `dim1`.

Two practical rules follow:

- **Flag the fixed-partition case for review** rather than emitting it silently. The formula
  compiles (verified above), which is exactly what makes the divergence dangerous — nothing
  errors.
- Where fidelity matters more than nativeness, a `sql_*_aggregate_op` carrying the whole `OVER`
  clause, wrapped in `group_aggregate ( … , query_groups ( ) + { [dim1] } , query_filters ( ) )`,
  is the faithful alternative: the wrapper forces `dim1` into the GROUP BY so the declared
  partition holds regardless of the search.

The first row of the table is unaffected — `PARTITION BY EXCLUDING` genuinely matches
ThoughtSpot's dynamic partition; the no-PARTITION-BY row carries the grain note. Full evidence and the reclassification it drove:
[thoughtspot-formula-patterns.md](../../schemas/thoughtspot-formula-patterns.md) *Window Functions*.

### Moving Functions

ThoughtSpot syntax: `moving_{func}(measure, start, end, attr1 [, attr2, ...])`

- The **measure** argument is the column to aggregate
- The **start** and **end** arguments define the window frame bounds
- The **attribute arguments** define the `ORDER BY` columns in the window
- Additional dimensions added at query time dynamically enter `PARTITION BY`
  — achieved using `PARTITION BY EXCLUDING`

**Frame bound conversion — the two arguments count in opposite directions:**

| Argument | Positive `n` | `0` | Negative `-n` |
|---|---|---|---|
| start (2nd) | `n PRECEDING` | `CURRENT ROW` | `n FOLLOWING` |
| end (3rd) | `n FOLLOWING` | `CURRENT ROW` | `n PRECEDING` |

Live-confirmed 2026-11-28 from ThoughtSpot's generated SQL: `( 2 , 0 )` is
`2 PRECEDING AND CURRENT ROW`, `( 1 , 1 )` is `1 PRECEDING AND 1 FOLLOWING`, `( 1 , -1 )` is
`1 PRECEDING AND 1 PRECEDING`, and `( -1 , 0 )` (a start after the end) is rejected with
`INVALID_WINDOWING_FUNCTION_ARGUMENTS`. This line used to say both arguments use the same
rule, which reads `( 1 , 1 )` as `1 PRECEDING AND 1 PRECEDING`.

**Verified examples:**

| TS args (start, end) | SQL frame |
|---|---|
| `1, -1` | `ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING` |
| `2, 0` | `ROWS BETWEEN 2 PRECEDING AND CURRENT ROW` |
| `3, -3` | `ROWS BETWEEN 3 PRECEDING AND 3 PRECEDING` |
| `-3, 3` | `ROWS BETWEEN 3 FOLLOWING AND 3 FOLLOWING` |

**Translation requires two metrics:**

1. A **base metric** that aggregates the measure column
2. A **window function metric** that applies the moving function over the base metric

**Translation rules:**

| ThoughtSpot function | Base metric | Window function |
|---|---|---|
| `moving_sum(measure, s, e, attrs...)` | `SUM(measure)` | `SUM(base_metric) OVER (...)` |
| `moving_average(measure, s, e, attrs...)` | `SUM(measure)` | `AVG(base_metric) OVER (...)` |
| `moving_max(measure, s, e, attrs...)` | `MAX(measure)` | `MAX(base_metric) OVER (...)` |
| `moving_min(measure, s, e, attrs...)` | `MIN(measure)` | `MIN(base_metric) OVER (...)` |

**Example — `moving_sum(Amount, 2, 0, order date)`:**

```yaml
metrics:
  - name: line_total
    expr: SUM(order_detail.LINE_TOTAL)
  - name: moving_sum_line_total
    expr: "SUM(order_detail.line_total) OVER (PARTITION BY EXCLUDING date_dim.order_date ORDER BY date_dim.order_date ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)"
```

**Example — `moving_sum(Amount, 1, -1, order date, Customer Code)`:**

```yaml
metrics:
  - name: line_total
    expr: SUM(order_detail.LINE_TOTAL)
  - name: moving_sum_line_total
    expr: "SUM(order_detail.line_total) OVER (PARTITION BY EXCLUDING date_dim.order_date, customers.customer_code ORDER BY date_dim.order_date, customers.customer_code ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING)"
```

**Dynamic PARTITION BY behavior (same as cumulative functions):**

| Dimensions in query | Effective PARTITION BY | Effective ORDER BY |
|---|---|---|
| `order_date` | *(empty)* | `order_date` |
| `country`, `order_date` | `country` | `order_date` |
| `country`, `month`, `order_date` | `country` | `month, order_date` |

Note: when the user changes date grain (e.g. monthly), ThoughtSpot wraps the date
with `DATE_TRUNC('MONTH', ...)`. This is a query-time behavior — the semantic view
translation uses the base date dimension and Cortex Analyst handles grain selection.

**Reverse translation (semantic view → ThoughtSpot):**

```
SUM(metric) OVER (
  PARTITION BY EXCLUDING dim1
  ORDER BY dim1
  ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
)
→ moving_sum(measure_column, 2, 0, dim1)
```

Convert SQL frame bounds back to TS args with the two-row table above: the start bound
`n PRECEDING` → `n`, `n FOLLOWING` → `-n`; the end bound `n FOLLOWING` → `n`,
`n PRECEDING` → `-n`; `CURRENT ROW` → `0` for either. So
`ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING` → `( 1 , 1 )`. A frame that leaves out the
current row (a LAG or LEAD) is refused: BL-323.

### Rank Functions

ThoughtSpot syntax:
- `rank(agg(measure), 'asc'|'desc')`
- `rank_percentile(agg(measure), 'asc'|'desc')`

Key behavior:
- **No PARTITION BY** — rank is always global across all rows in the result
- **No attribute arguments** — the ORDER BY is derived from the measure aggregation
- **Direction** — `'desc'` adds `DESC` to the ORDER BY; `'asc'` uses default ascending
- ThoughtSpot does not support adding partition attributes for rank functions

**Translation rules:**

| ThoughtSpot function | Semantic view metric |
|---|---|
| `rank(agg(measure), 'desc')` | `RANK() OVER (ORDER BY base_metric DESC)` |
| `rank(agg(measure), 'asc')` | `RANK() OVER (ORDER BY base_metric ASC)` |
| `rank_percentile(agg(measure), 'asc')` | `(1.0 - PERCENT_RANK() OVER (ORDER BY base_metric ASC)) * 100` |
| `rank_percentile(agg(measure), 'desc')` | `(1.0 - PERCENT_RANK() OVER (ORDER BY base_metric DESC)) * 100` |

**Example — `rank(sum(Quantity), 'desc')`:**

```yaml
metrics:
  - name: total_quantity
    expr: SUM(order_detail.QUANTITY)
  - name: quantity_rank
    expr: RANK() OVER (ORDER BY order_detail.total_quantity DESC)
```

**Example — `rank_percentile(sum(Quantity), 'asc')`:**

```yaml
metrics:
  - name: total_quantity
    expr: SUM(order_detail.QUANTITY)
  - name: quantity_rank_pct
    expr: (1.0 - PERCENT_RANK() OVER (ORDER BY order_detail.total_quantity ASC)) * 100
```

**Reverse translation (semantic view → ThoughtSpot):**

- `RANK() OVER (ORDER BY metric DESC)` → `rank(agg(measure), 'desc')`
- `(1.0 - PERCENT_RANK() OVER (...)) * 100` → `rank_percentile(agg(measure), ...)`

---

## Level of Detail (LOD) Functions

ThoughtSpot LOD functions (`group_aggregate` and the `group_*` shorthand family) compute
sub-aggregations at a fixed or dynamic granularity. In ThoughtSpot these generate SQL CTEs.

The `group_{func}` shorthands are syntactic sugar for `group_aggregate`:

| Shorthand | Equivalent |
|---|---|
| `group_sum(quantity, product)` | `group_aggregate(sum(quantity), {product}, query_filters())` |
| `group_max(quantity, category)` | `group_aggregate(max(quantity), {category}, query_filters())` |

### `group_aggregate` Grouping Syntax

The grouping argument controls the `PARTITION BY` behavior:

| ThoughtSpot grouping | Behavior | Semantic view equivalent | Status |
|---|---|---|---|
| `{}` | No dimensions — grand total | `OVER ()` | Translatable |
| `{attr1, attr2}` | Always these dimensions, ignores query | `OVER (PARTITION BY attr1, attr2)` | Translatable |
| `query_groups() - {attr1, attr2}` | All query dimensions minus attr1/attr2 | `OVER (PARTITION BY EXCLUDING attr1, attr2)` | Translatable |
| `query_groups()` | All query dimensions | Regular metric (no window function needed) | Translatable |
| `query_groups() + {}` | Same as `query_groups()` (prevents TS SQL simplification) | Regular metric (no window function needed) | Translatable |
| `query_groups() + {attr}` | All query dimensions + always include attr | No direct equivalent | **Untranslatable** |
| `query_groups(attr1, attr2)` | Only include attr1/attr2 if they are in the query | No direct equivalent | **Untranslatable** |

### Filter Argument

The third argument to `group_aggregate` controls how filters are applied:

| ThoughtSpot filter | Behavior | Status |
|---|---|---|
| `query_filters()` | Accepts all filters from the query | Translatable — no filter needed in semantic view (Cortex applies query filters) |
| `{}` | No filters — ignores all query filters | **Untranslatable** — a metric expression cannot *suppress* the query's own filters |
| `{region='east'}` | Hardcoded always-applied filter | **Untranslatable** — but see the note below: the blocker is filter *suppression*, not the hardcoded filter itself |
| `query_filters() + {region='east'}` | All query filters + always apply region='east' | **Translatable** — `SUM(CASE WHEN <cond> THEN <x> END)`; live-verified 2026-08-26 |
| `query_filters() - {region, country}` | All query filters minus filters on region/country | **Untranslatable** — cannot selectively ignore filters |
| `{region}` | Only accept filters for region, ignore others | **Untranslatable** — cannot selectively accept filters |

#### Metric expressions CAN carry a filter (corrected 2026-08-26, finding 13.9)

This section previously said *"semantic view metrics cannot contain filter clauses"* and
that only `query_filters()` was translatable. **That was false, and contradicted by line
123 of this same file**, which maps `sum_if([cond],[x])` → `SUM(CASE WHEN cond THEN x END)`
— a conditional aggregate *is* an always-applied filter inside a metric expression.

**Live-verified 2026-08-26** on Snowflake 10.30.101 (`AGENT_SKILLS.PUBLIC`, fixture
`F139_SALES` / `SV139_FILTER_PROBE`, created via `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML`):

```yaml
metrics:
  - name: total_amount
    expr: SUM(fact_sales.AMOUNT)
  - name: east_amount
    expr: SUM(CASE WHEN fact_sales.REGION = 'EAST' THEN fact_sales.AMOUNT END)
```

Both the `CASE WHEN` and `IFF(cond, x, NULL)` forms validate, create, and query correctly:
`total_amount` = 1400, `east_amount` = 250 (EAST rows only).

**The filter composes with the query; it does not override it.** Grouped by `region`,
`east_amount` is 250 on the EAST row and `NULL` on NORTH and WEST. That is precisely
`query_filters() + {region='east'}` semantics — which is why only that row flips to
Translatable. `{region='east'}` on its own means *ignore the query's filters and apply
only this one*, and no metric expression can suppress an enclosing filter — the same
limitation that keeps `{}` untranslatable. So the two rows share one real blocker
(suppression), and it is not the one previously stated.

**Standalone `filters:` is not a substitute.** A semantic view's standalone `filters:`
block is **AI-optional**: Cortex Analyst decides whether to apply it, whereas a ThoughtSpot
hardcoded filter is always applied. Corrected 2026-11-08 (BL-450; audit 2026-09-22 finding
13.12): this paragraph used to call that block "entity-level". In the spec, *entity-level*
filters are a different construct, `labels: [filter]` on a dimension or fact. Neither kind
is always-applied, so the verdict above stands. Snowflake itself recommends entity-level
filters over the standalone block. The semantic SQL compiler uses only entity-level
filters, and live the standalone block is stored only in the Cortex Analyst extension.
See [snowflake-schema.md](../../schemas/snowflake-schema.md) `filters:` and
[ts-snowflake-properties.md](ts-snowflake-properties.md) "Model-Level Filters".

### Translatable LOD Patterns

**Translation rules for standalone `group_{func}`:**

| ThoughtSpot function | Semantic view metric |
|---|---|
| `group_sum(measure, attr1, attr2)` | `SUM(base_metric) OVER (PARTITION BY attr1, attr2)` |
| `group_average(measure, attr1)` | `AVG(base_metric) OVER (PARTITION BY attr1)` |
| `group_count(measure, attr1)` | `COUNT(base_metric) OVER (PARTITION BY attr1)` |
| `group_max(measure, attr1)` | `MAX(base_metric) OVER (PARTITION BY attr1)` |
| `group_min(measure, attr1)` | `MIN(base_metric) OVER (PARTITION BY attr1)` |
| `group_stddev(measure, attr1)` | `STDDEV(base_metric) OVER (PARTITION BY attr1)` |
| `group_variance(measure, attr1)` | `VARIANCE(base_metric) OVER (PARTITION BY attr1)` |
| `group_unique_count(measure, attr1)` | `COUNT(DISTINCT base_metric) OVER (PARTITION BY attr1)` |

**Translation rules for `group_aggregate` with translatable grouping:**

| Grouping | Semantic view metric |
|---|---|
| `group_aggregate(sum(m), {}, ...)` | `SUM(base_metric) OVER ()` |
| `group_aggregate(sum(m), {attr1, attr2}, ...)` | `SUM(base_metric) OVER (PARTITION BY attr1, attr2)` |
| `group_aggregate(sum(m), query_groups()-{attr1}, ...)` | `SUM(base_metric) OVER (PARTITION BY EXCLUDING attr1)` |
| `group_aggregate(sum(m), query_groups(), ...)` | No window function — just `SUM(base_metric)` as a regular metric |

**Example — `group_sum(Quantity, Category Name)`:**

```yaml
metrics:
  - name: total_quantity
    expr: SUM(order_detail.QUANTITY)
  - name: category_total_quantity
    expr: "SUM(order_detail.total_quantity) OVER (PARTITION BY categories.category_name)"
```

**Example — `group_aggregate(sum(Quantity), {}, query_filters())` (grand total):**

```yaml
metrics:
  - name: total_quantity
    expr: SUM(order_detail.QUANTITY)
  - name: grand_total_quantity
    expr: SUM(order_detail.total_quantity) OVER ()
```

**Reverse translation (semantic view → ThoughtSpot):**

| Semantic view pattern | ThoughtSpot |
|---|---|
| `SUM(metric) OVER ()` | `group_sum(measure)` with `{}` grouping |
| `SUM(metric) OVER (PARTITION BY dim1, dim2)` | `group_sum(measure, dim1, dim2)` |
| `SUM(metric) OVER (PARTITION BY EXCLUDING dim1)` | `group_aggregate(sum(measure), query_groups()-{dim1})` — the mapping; `translate-formulas` does not emit it yet and skips the metric with the reason (BL-260) |
| `SUM(metric) OVER (PARTITION BY <expression>)` (`DATE_TRUNC('MONTH', d)`, `id + 1`) | **Refused** by `translate-formulas`, naming the key (BL-679): the documented `group_*` form partitions by columns. Keys split on top-level commas only (quote and parenthesis aware), so `DATE_TRUNC('MONTH', d)` is one key, not two |

### Common LOD Pattern: Percentage Contribution

A frequent use case is computing a ratio where the denominator is at a coarser grain
(e.g. product sales as a % of category sales).

**ThoughtSpot formula:**
```
safe_divide(sum(Quantity), group_sum(Quantity, Category Name))
```

**Semantic view translation:**

```yaml
metrics:
  - name: total_quantity
    expr: SUM(order_detail.QUANTITY)
  - name: category_total_quantity
    expr: "SUM(order_detail.total_quantity) OVER (PARTITION BY categories.category_name)"
  - name: pct_of_category
    expr: "CASE WHEN SUM(order_detail.total_quantity) OVER (PARTITION BY categories.category_name) = 0 THEN 0 ELSE order_detail.total_quantity / NULLIF(SUM(order_detail.total_quantity) OVER (PARTITION BY categories.category_name), 0) END"
```

**For dynamic exclusion (% of total excluding the current dimension):**

ThoughtSpot: `safe_divide(sum(Quantity), group_aggregate(sum(Quantity), query_groups()-{Product Name}))`

```yaml
metrics:
  - name: pct_contribution
    expr: "CASE WHEN SUM(order_detail.total_quantity) OVER (PARTITION BY EXCLUDING products.product_name) = 0 THEN 0 ELSE order_detail.total_quantity / NULLIF(SUM(order_detail.total_quantity) OVER (PARTITION BY EXCLUDING products.product_name), 0) END"
```

### `group_aggregate` and `group_sum` — Fixed vs Dynamic Grain

The translation depends entirely on the **grouping argument**, not on the presence of
an outer `sum()`. Fixed-grain grouping (`{attr}`) always requires a window function to
preserve the grain; dynamic grouping (`query_groups()`) simplifies to a plain metric.

| ThoughtSpot | Semantic view | Note |
|---|---|---|
| `group_aggregate(sum(m), {attr}, query_filters())` | `SUM(base_metric) OVER (PARTITION BY attr)` | Fixed grain — preserve as window function |
| `group_sum(m, attr)` standalone | `SUM(base_metric) OVER (PARTITION BY attr)` | Shorthand for `{attr}` grouping — same rule |
| `sum(group_aggregate(sum(m), {attr}, query_filters()))` | `SUM(base_metric) OVER (PARTITION BY attr)` | Outer `sum()` does not change fixed-grain semantics |
| `group_aggregate(sum(m), query_groups(), query_filters())` | `SUM(m)` | Dynamic grain — simplifies to plain metric |
| `sum(group_aggregate(sum(m), query_groups(), query_filters()))` | `SUM(m)` | `query_groups()` is dynamic grain — same simplification |

**Why `{attr}` needs a window function:** Fixed grouping (`{attr}`) means the
sub-aggregation is always computed at the `attr` grain regardless of what dimensions
are in the query. Plain `SUM(m)` would compute at whatever grain the current query
uses, losing the intended fixed-grain behavior.

**Why `query_groups()` simplifies:** `query_groups()` means "use whatever dimensions
are in the query" — which is exactly what `SUM(m)` does in a semantic view. Cortex
Analyst applies query filters automatically, so `query_filters()` is always redundant.

**Example — `group_sum(Quantity, Category Name)` (standalone fixed-grain LOD):**

```yaml
metrics:
  # base metric the window aggregates over — MUST be defined first
  - name: quantity
    expr: SUM(dm_order_detail.QUANTITY)
  - name: category_quantity
    expr: "SUM(dm_order_detail.quantity) OVER (PARTITION BY dm_category.product_category)"
    synonyms:
    - Category Quantity
```

> **⚠ The windowed aggregate must reference a defined metric alias, not a raw physical
> column.** Above, `SUM(dm_order_detail.quantity)` references the `quantity` *metric*
> defined immediately above it — not the `QUANTITY` column. Windowing directly over a
> raw column — `SUM(dm_order_detail.QUANTITY) OVER (...)` when no metric named
> `quantity` exists — is rejected by Snowflake (error **010256**: *"Window functions in
> a metric must operate over other metrics on the same entity…"*) in **both** the
> `CREATE SEMANTIC VIEW` DDL path and the `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` path.
> Always emit the base aggregate metric first, then window over its alias. If the base
> metric is named differently from the column (e.g. `total_quantity` to avoid a
> name-collision with the column), the window must use that alias:
> `SUM(dm_order_detail.total_quantity) OVER (...)`.
> The `PARTITION BY` may reference a dimension on a joined (coarser) entity such as
> `dm_category.product_category` — no denormalization onto the fact table is needed.
> Verified on a live instance 2026-06-02.

**Transitive dependencies:** If a second formula referenced this one as untranslatable,
it can now also be translated. When you resolve a previously-untranslatable formula,
revisit any formula that was omitted due to a transitive dependency on it.

**Two cases — do not confuse them:**

**Case A — numerator and denominator are different metrics:**

ThoughtSpot: `safe_divide(sum(Sales Amount), sum(group_aggregate(sum(Quantity), {Category Name}, query_filters())))`

The denominator is a fixed-grain LOD — translate it as a window function in the ratio:

```yaml
metrics:
  - name: sales_per_category_quantity
    expr: "CASE WHEN SUM(dm_order_detail.QUANTITY) OVER (PARTITION BY dm_category.product_category) = 0 THEN 0 ELSE SUM(dm_order_detail.AMOUNT) / NULLIF(SUM(dm_order_detail.QUANTITY) OVER (PARTITION BY dm_category.product_category), 0) END"
```

If `category_quantity` is also needed as a standalone metric, define it separately
using the window function pattern above.

**Case B — same metric at different grains (contribution ratio):**

ThoughtSpot: `safe_divide(sum(Quantity), [Category Quantity])`
where `[Category Quantity]` = `group_sum(Quantity, Category Name)`

The denominator is the category-level total of the same column used in the numerator.
Use the **Percentage Contribution** pattern — inline the window function directly:

```yaml
metrics:
  - name: product_to_category_ratio
    expr: "CASE WHEN SUM(dm_order_detail.QUANTITY) OVER (PARTITION BY categories.CATEGORY_NAME) = 0 THEN 0 ELSE SUM(dm_order_detail.QUANTITY) / NULLIF(SUM(dm_order_detail.QUANTITY) OVER (PARTITION BY categories.CATEGORY_NAME), 0) END"
```

**How to identify Case B:** The formula references `[NamedMetric]` where that metric
is `group_aggregate` of the **same underlying column** as the numerator. In that
situation, the named reference must be re-expanded as a window function, not inlined.

**This simplification applies only when the outer aggregate is `sum()`.**  
`max(group_aggregate(...))`, `count(group_aggregate(...))`, etc. are still untranslatable
— the maximum or count of category-level totals is semantically different from
`MAX(m)` or `COUNT(m)`, so the simplification does not hold.

---

### Double Aggregation (Metric-on-Metric) — Snowflake → TS

Snowflake Semantic Views support **double aggregation**: a metric whose expression
references another metric by `table_alias.metric_name`. The engine resolves the inner
metric first (grouped by the join key), then applies the outer aggregate.

**Direction:** Snowflake → ThoughtSpot only. ThoughtSpot does not emit this pattern
when converting in the TS → Snowflake direction (the reverse skill emits two separate
metrics instead).

**Translation pattern:**

| Snowflake SV | ThoughtSpot formula |
|---|---|
| `PARENT.OUTER_METRIC as OUTER_AGG(child_alias.inner_metric_name)` where inner metric = `INNER_AGG(col)` | `outer_agg ( group_inner_agg ( [CHILD_TABLE::col] , [PARENT_TABLE::pk_col] ) )` |

The grouping key is the PK column on the parent table (from the relationship that
connects child → parent). Use `group_*` shorthand when a shorthand exists for the
inner aggregation (see LOD Functions above).

**Examples:**

```
-- SV: AVG(child.COUNT(col))
AVG(payroll_locations.number_of_locations)
  where number_of_locations = COUNT(PAYROLL_LOCATION_ID)
  relationship: PAYROLL_LOCATIONS(PAYROLL_COMPANY_ID) references PAYROLL_COMPANIES(PAYROLL_COMPANY_ID)

-- TS formula:
average ( group_count ( [PAYROLL_LOCATIONS::PAYROLL_LOCATION_ID] , [PAYROLL_COMPANIES::PAYROLL_COMPANY_ID] ) )
```

```
-- SV: MAX(child.SUM(col))
MAX(order_items.total_revenue)
  where total_revenue = SUM(LINE_TOTAL)
  relationship: ORDER_ITEMS(ORDER_ID) references ORDERS(ORDER_ID)

-- TS formula:
max ( group_sum ( [ORDER_ITEMS::LINE_TOTAL] , [ORDERS::ORDER_ID] ) )
```

**Filter argument:** the `group_*` shorthands use `query_filters()` implicitly,
ensuring user-applied filters flow through to the inner aggregation. If using the
full `group_aggregate` form, always pass `query_filters()` as the third argument.

**Fact references are NOT double aggregation:** when a metric references a fact
(row-level expression, not an aggregate), only one aggregation step occurs. Use a
formula reference `[Fact Name]` instead of `group_aggregate`. See the Identifier
Resolution Algorithm in `ts-from-snowflake-rules.md`.

---

### Untranslatable LOD Patterns

| Pattern | Reason |
|---|---|
| `max/min/avg/count(group_aggregate(...))` | Max/count of category totals ≠ max/count of rows — simplification does not hold (unlike `sum`) |
| `group_aggregate(...)` with a filter that *suppresses* query filters (`{}`, `{attr='v'}`, `{attr}`, `query_filters() - {...}`) | A metric expression cannot suppress an enclosing query filter. **A filter that only *adds* to the query's filters — `query_filters() + {attr='v'}` — IS translatable** via `SUM(CASE WHEN ... THEN ... END)` (corrected 2026-08-26, finding 13.9, live-verified) |
| `group_aggregate(...)` with `query_groups() + {attr}` | No conditional include in semantic views |
| `group_aggregate(...)` with `query_groups(attr1, attr2)` | No optional include in semantic views |

Log entry for untranslatable patterns:
```
| {column_name} | `{original_expr}` | ⚠ LOD function | OMITTED — {reason} |
```

---

## Semi-Additive Functions

ThoughtSpot syntax: `last_value(agg(measure), grouping, {date_column})`
and `first_value(agg(measure), grouping, {date_column})`

These functions compute snapshot metrics — values that should not be summed across
time periods (e.g. account balances, inventory levels, headcount). The three arguments
follow the same pattern as `group_aggregate`:

1. **Aggregation** — the measure aggregate (e.g. `sum(Quantity)`)
2. **Grouping** — same syntax as `group_aggregate` (`query_groups()`, `{attr}`, etc.)
3. **Date column** — `{date_col}` — the time dimension that controls snapshot selection

**How it works in ThoughtSpot SQL:**

1. Groups by date (at query grain) + any other query dimensions
2. Applies `LAST_VALUE(agg) OVER (PARTITION BY [coarser_date, other_dims] ORDER BY date ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)` to pick the last date's value within each partition
3. Re-aggregates at the query grain

**Snowflake Semantic View equivalent — `non_additive_dimensions`:**

Semantic views support non-additive measures via the `non_additive_dimensions` field
on a metric entry. This tells Snowflake to take the last snapshot instead of summing
across the specified time dimensions.

**Do not** write `NON ADDITIVE BY` inline in the `expr` string — the YAML parser
rejects it. Always use `non_additive_dimensions` as a separate structured field.

**Correct pattern — verified from DDL:**

The DDL equivalent is:
```sql
TABLE.METRIC_NAME NON ADDITIVE BY (DATE_DIM_TABLE.DATE_COL ASC NULLS LAST) AS SUM(fact_table.measure_col)
```

**YAML requirements for `non_additive_dimensions`:**

1. **`expr` is a standard `SUM(fact_table.col)` aggregate** — same format as a regular
   metric. No `facts` section is needed unless a name collision forces it (see rule 4).

2. **`non_additive_dimensions[].table` is the joined date dimension table** (the table
   whose PK is the date column) — NOT a local FK column on the fact table. Use a
   **single shared date dimension table** when multiple fact tables join to the same
   date table — this enables cross-domain queries (e.g. "sales and inventory balance
   last quarter") through one shared time dimension.

3. **Include `null_order: last`** to match ThoughtSpot `last_value` behaviour.

4. **Metric name must not collide (case-insensitive) with the physical column name.**
   Snowflake cycle detection is case-insensitive. If the column is `FILLED_INVENTORY`,
   don't name the metric `filled_inventory` — use a distinct name like
   `inventory_balance`. If a collision is unavoidable, introduce a `facts` entry as
   an intermediary to break the cycle.

### Semi-additive — `last_value` and `first_value`

ThoughtSpot `last_value` and `first_value` map to the SV's non-additive metric clause.
The `sort_direction` (or DDL `asc`/`desc`) determines which extreme is selected:

| ThoughtSpot | DDL inline form (from `GET_DDL`) | YAML / structured form | Selects |
|---|---|---|---|
| `last_value(sum(m), query_groups(), {date_col})` | `METRIC non additive by (DATE_DIM.DATE asc nulls last) as SUM(fact.m)` | `non_additive_dimensions: [{... sort_direction: ascending, null_order: last}]` | Most-recent (max date) — closing snapshot |
| `first_value(sum(m), query_groups(), {date_col})` | `METRIC non additive by (DATE_DIM.DATE desc nulls last) as SUM(fact.m)` | `non_additive_dimensions: [{... sort_direction: descending, null_order: last}]` | Earliest (min date) — opening snapshot |

`asc` → "take the LAST value when sorted ASC" → max date → `last_value`
`desc` → "take the LAST value when sorted DESC" → min date → `first_value`

**DDL → ThoughtSpot reverse translation:** when you see `non additive by (T.COL <DIR> nulls last)`
in `GET_DDL` output, parse the direction and emit the corresponding TS function.

**Example DDL → TS:**
```
DM_INVENTORY.CLOSING_STOCK_BALANCE non additive by (DM_INVENTORY.BALANCE_DATE asc nulls last) as SUM(dm_inventory.FILLED_INVENTORY)
→ last_value ( sum ( [DM_INVENTORY::FILLED_INVENTORY] ) , query_groups ( ) , { [DM_INVENTORY::BALANCE_DATE] } )

DM_INVENTORY.OPENING_STOCK_BALANCE non additive by (DM_INVENTORY.BALANCE_DATE desc nulls last) as SUM(dm_inventory.FILLED_INVENTORY)
→ first_value ( sum ( [DM_INVENTORY::FILLED_INVENTORY] ) , query_groups ( ) , { [DM_INVENTORY::BALANCE_DATE] } )
```

The date column for the `{...}` argument may reference either the joined date
dimension (`DM_DATE_DIM.DATE`) or the local fact column (`DM_INVENTORY.BALANCE_DATE`).
Use whichever the DDL specifies.

| ThoughtSpot | Semantic view |
|---|---|
| `last_value(sum(measure), query_groups(), {date_col})` | `expr: SUM(fact_table.col)` + `non_additive_dimensions` referencing the date dimension table |

**Example — `last_value(sum(FILLED_INVENTORY), query_groups(), {balance_date})`:**

```yaml
tables:
- name: dm_date_dim                    # single shared date dimension table
  primary_key:
    columns:
    - DATE_VALUE
  time_dimensions:
  - name: date_value
    synonyms: ["Transaction Date", "Order Date", "Balance Date", "Inventory Date"]
    expr: dm_date_dim.DATE_VALUE
    data_type: DATE

- name: dm_inventory                   # fact table with the metric
  metrics:
  - name: total_filled_inventory       # distinct name from physical column FILLED_INVENTORY
    synonyms: ["Filled Inventory"]
    expr: SUM(dm_inventory.FILLED_INVENTORY)
  - name: inventory_balance            # name avoids collision with FILLED_INVENTORY
    synonyms: ["Inventory Balance"]
    expr: SUM(dm_inventory.FILLED_INVENTORY)
    non_additive_dimensions:
    - table: dm_date_dim               # joined date dimension table — not the fact table
      dimension: date_value            # time_dimension field name on that table
      sort_direction: ascending
      null_order: last             # matches ThoughtSpot last_value behaviour
```

**Reverse translation (semantic view → ThoughtSpot):**

```
expr: SUM(measure) + non_additive_dimensions: [{table: date_dim, dimension: date_field}]
→ last_value(sum(measure), query_groups(), {date_column})
```

Identify the date column from the `dimension` field in `non_additive_dimensions`.

### Untranslatable Semi-Additive Patterns

| Pattern | Reason |
|---|---|
| `agg(last_value(...))` e.g. `max(last_value(...))` | Cannot nest/re-aggregate a `NON ADDITIVE BY` metric |
| `agg(first_value(...))` e.g. `max(first_value(...))` | Cannot nest/re-aggregate a `NON ADDITIVE BY` metric |
| `last_value(...)` with non-`query_groups()` grouping | Same grouping limitations as `group_aggregate` |
| `last_value_in_period(...)` | Treat same as `last_value(...)` — map to `non_additive_dimensions` with `sort_direction: ascending` |
| `first_value_in_period(...)` | Treat same as `first_value(...)` — map to `non_additive_dimensions` with `sort_direction: descending` |

Log entry for untranslatable patterns:
```
| {column_name} | `{original_expr}` | ⚠ Semi-additive | OMITTED — {reason} |
```

---

## Untranslatable Patterns

**Do not emit these columns in the YAML output.** Omit the field entirely and add a
row to the Formula Translation Log in the Unmapped Properties Report (see Step 10).
The formats below are for the log entry — they must never appear as the `expr` value
in the generated YAML.

### Hyperlink Markup (`{caption}` / `{/caption}`)

ThoughtSpot supports a presentation markup pattern inside `concat()` formulas to create
clickable hyperlinks in search results:

```
concat ( "{caption}" , "display text" , "{/caption}" , "https://..." )
```

The `{caption}` and `{/caption}` tags are ThoughtSpot-specific display hints — they have
no SQL equivalent. These formulas are **untranslatable** to Snowflake Semantic Views.

Log entry:
```
| {column_name} | `concat("{caption}", ...)` | ⚠ Hyperlink markup | OMITTED — ThoughtSpot-specific display markup |
```

### Parameter References

A `[word]` reference with no `::` that matches a model `parameter` name cannot be
resolved to a static SQL expression.

```yaml
# Example — formula using parameter "locale":
expr: '[locale]'

# Example — formula using parameter "Date" as a conditional:
expr: if ( [Date] = 'order date' ) then [DM_ORDER::ORDER_DATE] else [DM_ORDER::SHIPPED_DATE]
```

Log entry (Unmapped Properties Report row):
```
| {column_name} | `{original_expr}` | ⚠ Parameter reference | OMITTED — `[{param_name}]` is a runtime parameter with no Snowflake equivalent. Suggestion: create concrete columns or use a session variable. |
```

---

## Formula Translation Record (for Unmapped Report)

For every formula processed, include a row in the Unmapped Properties Report:

| Column Name | Original ThoughtSpot Expression | Status | Result |
|---|---|---|---|
| Days to Ship | `diff_days([SHIPPED_DATE], [ORDER_DATE])` | Translated | `DATEDIFF('day', DM_ORDER.ORDER_DATE, DM_ORDER.SHIPPED_DATE)` |
| Employee Name | `concat([FIRST_NAME], ' ', [LAST_NAME])` | Translated | `CONCAT(DM_EMPLOYEE.FIRST_NAME, ' ', DM_EMPLOYEE.LAST_NAME)` |
| Product List | `sql_string_aggregate_op("listagg({0},...)", [PRODUCT_NAME])` | Translated ⚑ flag for review (PT1) | `LISTAGG(products.PRODUCT_NAME, ...)` |
| Language | `[locale]` | ⚠ Parameter reference | OMITTED |
| Master Date | `if ([Date] = 'order date') then ...` | ⚠ Parameter reference | OMITTED |