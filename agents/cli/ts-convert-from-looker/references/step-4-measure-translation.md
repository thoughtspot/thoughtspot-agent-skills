# Step 4 — Measure & Dimension Translation Detail

Reference detail for **Step 4 — Resolve field references and classify**: the full
dimension/measure classification tables and the §4a SQL-pattern table for derived
measures, plus the §4b filtered-measure worked example. The step's spine (when to
classify, the §4c column-uniqueness rule, and the Invariant references) stays in
`SKILL.md` — this file is what the spine links out to for the full mapping tables.

---

## Dimensions → ThoughtSpot columns

| LookML `type:` | ThoughtSpot `column_type` | Notes |
|---|---|---|
| `string` | `ATTRIBUTE` | |
| `number` (not aggregated) | `ATTRIBUTE` | Used as an ID / key |
| `yesno` | `ATTRIBUTE` | |
| `date`, `time` | `ATTRIBUTE` | |
| `tier` | `ATTRIBUTE` → converted to `if/then/else` formula | See formula translation |
| `duration` | `ATTRIBUTE` → `diff_days/diff_months/diff_years` formula | |
| `location` | **Unsupported** — flag + omit | No TS spatial type |

## Measures → ThoughtSpot formulas

| LookML `type:` | ThoughtSpot formula | column_type | Notes |
|---|---|---|---|
| `sum` | `sum ( [T::COL] )` | MEASURE | |
| `count` | `count ( [T::PK] )` | MEASURE | `[T::PK]` is the view's primary-key column (`primary_key: yes`); no primary key → NEEDS REVIEW, since `count` skips NULLs |
| `count_distinct` | `unique count ( [T::COL] )` | MEASURE | Invariant I5: NEVER `aggregation: COUNT_DISTINCT` |
| `average` | `average ( [T::COL] )` | MEASURE | |
| `max` | `max ( [T::COL] )` | MEASURE | |
| `min` | `min ( [T::COL] )` | MEASURE | |
| `number` (derived) | Translate inlined SQL to TS formula | MEASURE | See §4a |
| `sum_distinct` | `sum ( [T::COL] )` (with user confirmation of grouping intent) | MEASURE | |
| `running_total` | `cumulative_sum ( sum ( [T::COL] ) , [date_col] )` | MEASURE | |
| `percent_of_total` | `sum([T::COL]) / group_aggregate(sum([T::COL]), {}, query_filters())` | MEASURE | |
| `list` | **Unsupported** — omit + log | — | |

## §4a — Translating `type: number` (derived measure) SQL

After inlining all `${}` references, translate the resulting SQL expression:

| SQL pattern | ThoughtSpot formula |
|---|---|
| `1.0 * A / NULLIF(B, 0)` | `safe_divide ( A_formula , B_formula )` — drop the `1.0 *` multiplier |
| `SUM(col) / SUM(other)` | `safe_divide ( sum ( [T::col] ) , sum ( [T::other] ) )` |
| `CASE WHEN ... END` | `if ( cond ) then a else b` |
| `COALESCE(a, 0)` | `ifnull ( a , 0 )` |
| `NULLIF(a, 0)` (not in denominator) | `if ( a = 0 ) then null else a` |
| SQL arithmetic | Direct TS arithmetic (`+`, `-`, `*`, `/`) |
| `SUM(CASE WHEN cond THEN col END)` | `sum_if ( cond , [T::col] )` |
| `COUNT(DISTINCT CASE WHEN cond THEN col END)` | `unique_count_if ( cond , [T::col] )` — also for `type: count_distinct` with `sql: CASE WHEN cond THEN ${id} END`. A missing `ELSE` is `else null`. **A source `ELSE` stays as written:** `COUNT(DISTINCT CASE WHEN cond THEN col ELSE 0 END)` is `unique count ( if ( cond ) then [T::col] else 0 )`, since the source counts the 0 as one more distinct value |

## §4b — Filtered measures (`filters:` on measures)

LookML:
```ruby
measure: complete_orders {
  type: count_distinct
  sql: ${TABLE}.ORDER_ID ;;
  filters: [order_status: "Complete"]
}
```

ThoughtSpot:
```
unique_count_if ( [ORDER_FACT::ORDER_STATUS] = 'Complete' , [ORDER_FACT::ORDER_ID] )
→ column_type: MEASURE, index_type: DONT_INDEX
```

The measure keeps its own aggregation; use the `*_if` variant that matches its `type:`:
`count_distinct` → `unique_count_if`, `count` → `count_if` over the view's primary-key
column, `sum` → `sum_if` (**approximate until verified**: a group with no matching row is
NULL here and may be 0 in Looker, so Step 7.5 lists it under approximate; BL-698 item 5),
`average` → `average_if`, `max` → `max_if`, `min` → `min_if`;
any other `type:` (`median`, `percentile`, `sum_distinct`, …) is NEEDS REVIEW, never the
nearest `*_if`. **A filtered `count_distinct` is never `count_if`:** that counts
matching rows, not distinct values, so on a key that repeats per row the number comes out
too high with no error (BL-553). Source and verification of `unique_count_if`:
[lookml-to-ts-formula-translation.md](../../../shared/mappings/looker/lookml-to-ts-formula-translation.md) §6.

For `filters:` with multiple conditions: AND them together:
```
sum_if ( [T::STATUS] = 'Complete' and [T::CHANNEL] = 'ONLINE' , [T::REVENUE] )
```
