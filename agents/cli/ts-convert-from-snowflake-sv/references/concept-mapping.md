This file serves the **Concept Mapping** section in
`agents/cli/ts-convert-from-snowflake-sv/SKILL.md` — the full Snowflake Semantic View
DDL construct → ThoughtSpot Model mapping table, consulted throughout Steps 4–9.

---

| Snowflake Semantic View (real DDL format) | ThoughtSpot Model |
|---|---|
| `tables ( DB.SCHEMA.TABLE [primary key (col)] )` | `model_tables[]` — one entry per **physical ThoughtSpot table** |
| `primary key (col)` on a table | Identifies join target — not written into model TML directly |
| `tables ( DB.SCHEMA.TABLE ... comment='...' )` | TS **Table** TML `table.description` — applied as a separate Table-TML update |
| `dimensions ( TABLE.COL as view.NAME [comment='...'] )` | `columns[]` with `column_type: ATTRIBUTE` |
| Dimension with date/timestamp physical column | `columns[]` with `column_type: ATTRIBUTE` (ThoughtSpot infers date type) |
| `metrics ( TABLE.COL as SUM(view.NAME) )` | `columns[]` with `column_type: MEASURE` + aggregation |
| `metrics ( TABLE.COL as complex_sql_expr )` | `formulas[]` with translated ThoughtSpot formula |
| `metrics ( NAME as m1 / m2 )` — **unqualified derived metric**, no table prefix on the left | `formulas[]` MEASURE. The only SV construct that can span two **unrelated** facts (a qualified metric may reference only metrics on directly related entities — Snowflake `010211`), so it is how attainment / growth ratios are expressed. Each reference resolves to what that metric is *emitted* as: a simple `AGG(col)` metric to its column display name `[Amount]`, anything else to `[formula_<id>]`. Note `DIV0()` is rejected inside a derived metric (`010271`) — the SV must use plain `/`. |
| `metrics ( TABLE.COL non additive by (D.col asc nulls last) as SUM(...) )` | `formulas[]` with `last_value(sum(...), query_groups(), {date})` |
| `metrics ( TABLE.COL non additive by (D.col desc nulls last) as SUM(...) )` | `formulas[]` with `first_value(sum(...), query_groups(), {date})` |
| `metrics ( ... OVER (ORDER BY col ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) )` — cumulative/running sum, no `PARTITION BY EXCLUDING` | `formulas[]` with `cumulative_sum ( [T::col] , [T::order_col] )` and a grain note (BL-323): the numbers match when the search groups by the order column alone. A fixed `PARTITION BY` is refused (BL-242). The old `moving_sum ( group_aggregate ( … ) , -1 , 0 , … )` form fails at query time (live 2026-11-28). |
| `COUNT_IF(boolean_col)` in metrics | `count_if([T::BOOL_COL], [T::PK])` or `sum ( if ( [T::BOOL_COL] ) then 1 else 0 )` — note parentheses required around BOOL in `if()`. `sum_if([T::BOOL], [T::MEASURE])` also works (L6). |
| `relationships ( REL as FROM(FK) references TO(PK) )` | `referencing_join` in model_tables (Scenario A, pre-defined joins) OR `joins[]` inline (Scenario B) |
| `with synonyms=('Display Name','Alt 1','Alt 2',...)` on a dimension/metric | First → column `name`. Rest → `properties.synonyms` (with `properties.synonym_type: USER_DEFINED`). |
| `comment='...'` on a dimension/metric | column `description` |
| Top-level `comment='...'` (after metrics block) | Model TML `model.description` |
| `with extension (CA='...')` | Not mapped to ThoughtSpot — logged in report |
