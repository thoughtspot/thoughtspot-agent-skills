# Dependency types — coverage and hierarchy

What this file is, in one paragraph: a single source of truth for **every kind of object the
ts-dependency-manager skill considers a "dependent"**, what the skill can detect about each,
and where each fits in the dependency hierarchy. Read this before adding new dep handling
or before changing how Step 4 walks the graph. When the status of a row here changes
(e.g. a "Partial" entry becomes "Implementable" because retrieval is now verified),
update both this file AND the corresponding `references/open-items.md` entry.

**Scope.** Every row below is a dependent that Audit, Remove and Repoint detect, and
rewrite or review. Mode D (Delete with dependents, SKILL.md Step 3-D) does not walk this
table: its scope for each run is the server's own cascade preview
(`ts dependency cascade-preview`) — every object that answer names, widened by the
preview of each Table, Model and View it lists. That is the best available estimate,
not a proven-complete one, so the delete step also checks afterwards which objects
actually went (open-items #26). Mode D does read rows 5 and 6's stores — reusable Sets
via the cohort listing and feedback via a `FEEDBACK` export — but only to refuse a
delete that would remove them unlisted (open-items #29).

Status legend:
- **Implementable** — retrieval verified, detection & update logic sketched
- **Partial** — TML structure known but retrieval mechanism not yet verified
- **Manual** — cannot be programmatically discovered on this build; manual-review fallback
- **GUID-stable** — no skill action needed (the underlying ID survives the rename/remove)
- **Informational** — surfaced in the impact report but never modified by the skill

---

## A. Dependency-type status — what the skill can and cannot check

| # | Dependency type | What it is | Where it lives | Discoverable? | Detection signal | RENAME action | REMOVE action | Status |
|---|---|---|---|---|---|---|---|---|
| 1 | **Model / Worksheet** | Logical model built on tables | own TML (`model:` root) | Yes — v2 dependents bucket `LOGICAL_TABLE` (subtype WORKSHEET) | source GUID in `model_tables[].fqn`; column-name in `columns[].column_id` suffix or `formulas[].expr` | rewrite `column_id` (`TBL::OLD` → `TBL::NEW`) and formula expressions | strip from `columns[]`, drop dependent formulas, drop join_with entries that reference it (open-item #4), drop model-level `filters[]` whose `column` list references it — TS rejects the import with `error_code 14518` ("Invalid filter column"), surfaced upstream as "Invalid YAML/JSON syntax in file" | Implementable |
| 2 | **View** | Aggregated/joined view over a model | own TML (`view:` root) | Yes — v2 dependents bucket `LOGICAL_TABLE` (subtype AGGR_WORKSHEET) | column-name in `view_columns[].search_output_column` (**not** `column_id` — absent from real View TML, see the note below) or `formulas[].expr` or `search_query` | update `search_output_column` **preserving its aggregation/bucket decoration** (`Total X`, `Month(X)`), formula expressions, and `search_query` tokens; leave `name` alone unless the label itself is being renamed | strip `view_columns[]` (matched on `search_output_column`, decoration-aware), drop formulas **and the `view_columns[]` entries that surface them** (matched on `formulas[].name`), sanitize `search_query` — **twice**: once for the removed columns and again for the formulas the removal cascades into, since a View names its formulas in the search string by id — drop joins | Implementable (transitive formula chains: BL-198) |
| 3 | **Answer** | Saved search result | own TML (`answer:` root) | Yes — v2 dependents bucket `QUESTION_ANSWER_BOOK` | column-name in `answer_columns[].name`, `chart.chart_columns[].column_id`, `chart.axis_configs[].{x,y,color,size,shape}`, `formulas[].expr`, `search_query`, `cohorts[].config.anchor_column_id` | rewrite all of the above | strip column from `answer_columns`, axis bindings (color/size/shape only — x/y require chart removal decision), formulas, search_query, and answer-level cohorts | Implementable |
| 4 | **Liveboard** | Pinboard composed of viz | own TML (`liveboard:` root) | Yes — v2 dependents bucket `PINBOARD_ANSWER_BOOK` | same as Answer (each viz embeds an `answer:` block); plus liveboard-level `filters[].column[]` | apply Answer-level rewrites to each affected viz; rewrite `filters[].column[]` | per-viz REMOVE_COLUMN / REMOVE_COLOR_BINDING / REMOVE_CHART decisions (skill Step 6); drop liveboard-level filters whose column list goes to zero | Implementable |
| 5 | **Set / Cohort** | Reusable filter group | own TML (`cohort:` root). **A Model's v2 dependents do not list its Sets (BL-324)** — Sets are listed per Model via the cohort listing in `tools/ts-cli/ts_cli/sets/discover.py` | Yes — per Model via the cohort listing (`ts_cli/sets/discover.py`), not the Model's dependents (BL-324). `COHORT` is NOT a valid SearchMetadataType; read a Set's consumers via its own GUID with `LOGICAL_COLUMN` | `config.anchor_column_id` (primary anchor), or column appears in `pass_thru_filter`, `groups[].conditions[].column_name`, or embedded `cohort.answer.search_query` | rewrite `anchor_column_id`, `return_column_id`, `groups[].conditions[].column_name`, `pass_thru_filter.{include,exclude}_column_ids`, embedded answer | DELETE if anchor matches (set is invalidated); FIX (strip references) if column is only in body | Implementable |
| 6 | **Spotter feedback** | NLS coaching examples on a model | model's `--associated` export, type `nls_feedback` | Partial — v2 dependents `FEEDBACK` bucket on a model returns the GUIDs (not on every build — none on the test cluster, open-item #29), but TML export of the GUID directly fails (open-item #18). Exporting the **Model** GUID with `type: FEEDBACK` and `formattype: YAML` works (open-item #29) | column-name in `feedback[].search_tokens` or `formula_info` references | update `search_tokens` (regex on `[OLD]` → `[NEW]`) | drop matching feedback entries from the list | Partial — read works via `--associated`; standalone GUID export broken |
| 7 | **Monitor alert** | Threshold/anomaly alert on a viz | Liveboard/Answer's `--associated` export, type `monitor_alert` | Yes — Liveboard `--associated` export returns `monitor_alert` doc with all alerts on that liveboard | column-name in `monitor_alert[].personalised_view_info.filters[].column[]` (format `TABLE::COL_NAME`) | rewrite filter column refs; if alert's anchor viz is being removed, prompt user to delete the alert | drop filters whose column lists go to zero; if alert ends up filterless AND its viz is being removed, delete the alert | Implementable (auto via `ts metadata report`) |
| 8 | **RLS rule** | Row-level security policy | inline in base table TML (`table.rls_rules`) | Yes — every base table TML returned by `--associated` includes its own `rls_rules` if any | column listed in `rls_rules.table_paths[].column[]` and referenced in `rules[].expr` as `[path_id::COL_NAME]` | update `table_paths[].column[]` and rewrite `rules[].expr` | **STOP CONDITION** — silently breaks access control. Block until user removes the rule via UI or explicitly accepts the security impact | Implementable (auto via `ts metadata report`) |
| 9 | **Column security rule (CSR)** | Per-group column allowlist, scoped to a base table | own TML file `<TABLE>_CSR.column_security_rules` | Yes — `ts security column-rules export` returns the TML doc when `export_options.export_column_security_rules: true` accompanies `export_associated` (Beta 10.12+; a plain `--associated` alone does not, which is what made it look UI-only), and `POST /api/rest/2.0/security/column/rules/fetch` returns the rules by table GUID | column-name in `column_security_rules.rules[].column_name` | update matching `column_name` | drop matching rule(s); **STOP CONDITION** — dropping a CSR rule changes who can see the rest of the table's data | Implementable (auto via `ts metadata report`, which fetches the rules on the source's owning table — for a column GUID, the table its header `owner` names; live-verified 2026-10-02). A Model or a Model's column reports the row unchecked, since the rules live on its base tables |
| 10 | **Column alias TML** | Per-locale, per-org, per-group display names at model scope | own TML file `<MODEL>.column_alias` | Yes — the TML export returns the `column_alias` doc alongside the model when `export_options.export_with_column_aliases: true` is set; `ts metadata report` sets it on its `--associated` export and probes the doc, and `ts alias export` retrieves it standalone | model alias in `column_alias.columns[].name`; localized strings in `locales[].orgs[].groups[].entries[].alias` | rewrite the matching `columns[].name`; localized aliases left untouched by default (independent strings) | drop the matching `columns[]` entry entirely | Implementable (auto via `ts metadata report`) |
| 11 | **Inline alias** (Model `name` vs `column_id`, Table `name` vs `db_column_name`, View `name` vs `search_output_column`) | TS-side label vs underlying ref | already in the standard Model/Table/View TML | Yes — comes back in every standard export | difference between `name` and the underlying field for the same column entry | depends on which layer the user is renaming (DB column vs label) — Step 3-N should distinguish | not applicable — alias goes away with the column | Implementable (full — CLI handles all layers) |
| 12 | **Column-level ACLs** (sharing) | Who can MODIFY/READ this specific column | ORM records keyed by column GUID; fetched via `POST /api/rest/2.0/security/metadata/fetch-permissions` with `type: LOGICAL_COLUMN` | Yes — v2 endpoint works | not needed — ACLs are GUID-keyed and column GUIDs survive renames | none — ACLs follow the column automatically | none — orphaned ACLs become inert when the column is dropped | GUID-stable — no skill action needed |
| 13 | **Schedule** (scheduled report delivery) | Cron-driven PDF/XLSX export of a Liveboard | `POST /api/rest/2.0/schedules/search` | Yes — but doesn't reference columns; it references the Liveboard as a whole | Liveboard GUID in `metadata.id` | not applicable — schedules don't reference columns | informational only — schedule still runs after column removal but the rendered output may be missing data | Informational |
| 14 | **Connection** | Source of base tables | own TML | Yes — but never affected by a column-level operation on a table or model | not applicable | none | none — column changes don't propagate up to the connection | Informational |

### A note on type #2 — a View column is bound by `search_output_column`, not `column_id`

This row said `column_id` until 2026-07-31, and so did the code behind it. **A real View
has no `column_id`.** The 2026-07-30 TML property census
([`docs/reviews/2026-07-30-tml-census.md`](../../../../docs/reviews/2026-07-30-tml-census.md))
covered all 42 `AGGR_WORKSHEET` objects on `se-thoughtspot` and found
`search_output_column` on **265 of 265** View columns, `column_id` on **zero**, and no
value containing `::`. The corrected structure reference is
[`thoughtspot-view-tml.md`](../../../shared/schemas/thoughtspot-view-tml.md).

Two consequences the REMOVE column above now reflects (fixed under **BL-191**, ts-cli
v0.127.1):

- **`search_output_column` is a search-output LABEL, so it can be decorated.** It is the
  column's name in the View's own `search_query` output *including* any aggregation or
  bucket prefix — `Total LINEAMOUNT`, `Month(YM)`, `Average num_rows`. 9 of the 265 census
  columns diverge from `name` this way, and in 4 of those the `name` is a different
  identifier entirely (`name: row_count` / `search_output_column: Average num_rows`), so
  matching `name` alone silently leaves the column behind.

  **Match it by whole-value equality against a known decoration vocabulary — never by
  searching inside it.** The value is a human label *with spaces*, so any containment rule
  — even one anchored to the end of the string — matches a trailing word-subsequence of an
  *unrelated* column: removing `Date` takes `Ship Date` (an ordinary undecorated column)
  and `Month(Order Date)`; removing `sales` takes the real census value
  `Growth of Total sales`. Over-removal emits **valid TML**, so no import gate, linter or
  review catches it — it is silent, which is worse than the under-removal this note exists
  to fix. Strip one decoration level only: `Growth of Total sales` resolves to
  `Total sales`, not to `sales`.
- **A formula-backed View column binds to `formulas[].name`, never `formulas[].id`.**
  Removing a formula must remove that entry too, or the View carries a dangling column
  reference — which the structure reference's self-validation checklist forbids and
  ThoughtSpot rejects on import.

---

## B. Dependency hierarchy

What the skill walks during Step 4. Solid arrows = standard dependencies via v2 dependents API; dotted arrows = TML-attached objects that come through `--associated` exports; dashed arrows = TMLs that exist but are not retrievable on this build.

```
                  [CONNECTION]
                       │
                       ▼
                   [TABLE]──────────────────┐
                  /  │  \                   │
                 /   │   \              (inline)
                /    │    \                 │
               /     │     \                ▼
              /      │      ╲       [table.rls_rules]
             /       │       ╲              (#8 RLS)
            /        │        ╲
           ▼         ▼         ╲- - -→ [<TABLE>_CSR.column_security_rules]
       [MODEL]    [VIEW]                   (#9 — retrieval unverified)
        / │ \      │ │
       /  │  \     │ │
      /   │   ╲    │ │
     /    │    ╲   │ │
    ▼     ▼     ▼  ▼ ▼
 [ANSWER] │  [SET]   ┊
     │    │     │    ┊  (model-attached)
     │    │     ▼    ┊
     │    │  [ANSWER consumers via Set]
     │    │
     ▼    ▼
 [LIVEBOARD]
     │   │  ............→ [<MODEL>.column_alias]
     │   │       (#10 — verified via --associated + alias flag)
     │   │
     │   └ ............→ [nls_feedback]   (#6 partial via --associated)
     │
     ├ ............→ [monitor_alert]   (#7 verified via --associated)
     ▼
[SCHEDULE]   (informational only — column-agnostic)
```

Read top-down: removing a column on a TABLE potentially affects every Model that uses it,
every Model affects every View / Answer / Set built on it, every Set affects its consuming
Answers/Liveboards, every Liveboard may have Alerts and Schedules attached. RLS lives ON
the table (inline), CSR lives next to the table (separate TML), and Column Alias TML lives
next to the model (separate TML).

### Walking order (Step 4 implementation)

For source = **TABLE**:

1. Read source table TML — collect inline RLS rules (immediate STOP-condition check). For a
   column, also collect its warehouse name (`db_column_name`) and the columns that take their
   currency from it (`currency_type.column`)
2. v2 dependents on source GUID — collect direct Models and Views. Each request asks for up to
   5000 dependents per object (ThoughtSpot returns 50 otherwise). An object that reaches that, is
   missing from the answer or has dependents withheld from the user makes the verdict
   `UNVERIFIED`; a missing Liveboard or Answer is a warning only. A Model, View, Table, SQL View
   or Set found at `--depth` and not followed makes it `UNVERIFIED` too
3. For each Model found, recurse: v2 dependents on the Model — collect Answers, Liveboards, Sets, Feedback (transitive consumers via the Model)
4. For each Set found, query its own dependents (`type: LOGICAL_COLUMN`) for the Answers/Liveboards consuming it
5. For each Liveboard, export `--associated` to retrieve attached `monitor_alert` docs (a column
   source only). A Liveboard that no longer exists is a warning; one that could not be read leaves
   the "Monitor alerts" row `checked: false`
6. Filter all of the above by whether the affected COLUMN is actually referenced (TML scan) —
   surfaced on each dependent as `matched_columns[]` in the `ts metadata report` JSON
   (2026-07: SKILL.md Step 4's scope filter keys off this field, not `risk.reason` text)
7. CSR (#9) is walked: `ts metadata report` fetches the rules on the source's owning
   table (for a column GUID, the table its header `owner` names). RLS rules (step 1)
   come from that same table's TML. For a Model source, or a column that belongs to
   a Model, neither can be checked — both rules live on base tables — so both rows
   report `checked: false` and the verdict is `UNVERIFIED`, never `SAFE`. The same holds
   for a Table whose own TML did not come back.
   Column alias TML (#10) is **not** skipped: it comes back in that same `--associated`
   export when `export_with_column_aliases: true` is set, which `ts metadata report` does,
   and is probed straight from that response — no extra call
8. SQL Views are not in any dependents list: for a column source, `ts metadata report` searches
   the text of each SQL View in the Org, hidden ones included, for the column's display name and
   warehouse name. A match is at least `MEDIUM`, and a scan that failed or was partial gives
   `UNVERIFIED`. For a whole-Table source they are not searched, so that verdict is at least `LOW`
9. A join between two Tables makes neither a dependent of the other (live 2026-12-24: 0 of 12
   Tables, 0 of 15 joined columns). Read them from the source Table's details: `metadata/search`
   with `include_details: true` gives `relationships` (joins it declares) and
   `destinationRelationships` (joins declared to it). A join on the source column is `HIGH`; a
   whole Table with a join is at least `LOW`
10. An RLS rule on another Table can reach the source through a join: a `table_paths[]` entry with
   the source's `table`, a `join_path` and the column. Export each Table joined to the source, and
   look at the Tables under its Models. A hit is STOP, and a Table that could not be read gives
   `UNVERIFIED`. A rule more than one join away, on a Table outside those, is not found

For source = **MODEL**:

1. Skip step 1 (no RLS on a model — it's on the underlying tables; the skill should also check those)
2. Skip step 2 — start at the Model directly
3. Continue from step 3 onward
4. Also walk back to the Model's `model_tables[].fqn` and check each base table for RLS rules referencing the underlying column

---

## C. Sample output — what the user sees in Step 5 impact report

For a hypothetical removal of `Customer Zipcode` (model alias for `DM_CUSTOMER_BIRD::ZIPCODE`)
on TEST_DEPENDENCY_MANAGEMENT:

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
 IMPACT REPORT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Source:   TEST_DEPENDENCY_MANAGEMENT (MODEL)
Change:   Remove column "Customer Zipcode"  (DM_CUSTOMER_BIRD::ZIPCODE)

⛔  STOP CONDITIONS — REQUIRES CONFIRMATION

   RLS RULE on DM_CUSTOMER_BIRD references this column:
     - Rule:    testRLS
     - Path:    DM_CUSTOMER_BIRD_1
     - Expr:    [DM_CUSTOMER_BIRD_1::ZIPCODE] = ts_groups_int
     Removing the column without first removing or rewriting this RLS rule
     will silently break access control. Resolve before continuing.

   CHART AXIS CONFLICTS (1 viz):
     - TEST_DEPENDENCY_LIVEBOARD / Total Amount by Daily Balance Date
       (Y axis: Customer Zipcode) — per-viz decision required at Step 6.

7 dependent object(s) found:
  3 HIGH   3 MEDIUM   1 LOW
```

### Models / Views

| Risk | Type  | Name                  | GUID         | Owner          | Action                          |
|------|-------|-----------------------|--------------|----------------|---------------------------------|
| HIGH | VIEW  | TEST_DEPENDENCY_VIEW  | 91dd9901-... | example.user   | REMOVE_COLUMN                   |

### Answers / Liveboards

| Risk   | Type      | Name                       | GUID         | Owner          | Action                          |
|--------|-----------|----------------------------|--------------|----------------|---------------------------------|
| HIGH   | LIVEBOARD | TEST_DEPENDENCY_LIVEBOARD  | 2fa59781-... | example.user   | REMOVE_CHART (1 viz)            |
| MEDIUM | ANSWER    | TEST_DEPENDENCY_ANSWER     | f16015e6-... | example.user   | REMOVE_CHART → CONVERT_TO_TABLE |

### Alerts (verified retrievable via Liveboard --associated)

| Risk   | Type   | Name                                                          | Anchor viz   | Filter refs |
|--------|--------|---------------------------------------------------------------|--------------|-------------|
| MEDIUM | ALERT  | Alert on Total Amount by Daily Balance Date                   | b5e803c6-... | TEST_DEPENDENCY_MANAGEMENT::Customer Zipcode |
| MEDIUM | ALERT  | Dependency Alert on Total Amount by Daily Balance Date        | b5e803c6-... | TEST_DEPENDENCY_MANAGEMENT::Customer Zipcode |

These alerts have filters that will become empty if Customer Zipcode is removed.
If you choose REMOVE_CHART for the anchor viz, both alerts will be deleted.
If you keep the viz (CONVERT_TO_TABLE), the alerts continue but lose this filter.

### Spotter feedback

| Risk | Name                                | GUID         | Parent model               |
|------|-------------------------------------|--------------|----------------------------|
| LOW  | by customer zipcode                 | ce706506-... | TEST_DEPENDENCY_MANAGEMENT |
| LOW  | sum of quantity by customer zipcode | f73c8416-... | TEST_DEPENDENCY_MANAGEMENT |

### Dependency tree

```
[CONNECTION] APJ_BIRD
  │
  └─ [TABLE] DM_CUSTOMER_BIRD
       │   └─ [RLS] testRLS — [ZIPCODE]  ⛔ STOP CONDITION
       │
       └─ [MODEL] TEST_DEPENDENCY_MANAGEMENT
            ├─ [VIEW] TEST_DEPENDENCY_VIEW                        REMOVE_COLUMN
            ├─ [ANSWER] TEST_DEPENDENCY_ANSWER                    CONVERT_TO_TABLE
            ├─ [LIVEBOARD] TEST_DEPENDENCY_LIVEBOARD              REMOVE_CHART (1 viz)
            │   ├─ [ALERT] Alert on Total Amount by Daily Balance Date
            │   └─ [ALERT] Dependency Alert on Total Amount by Daily Balance Date
            ├─ [FEEDBACK] by customer zipcode
            └─ [FEEDBACK] sum of quantity by customer zipcode
```

### Scan coverage

```
  CHECKED                 FOUND   NOTES
  ──────────────────────  ──────  ────────────────────────────────────────────
  Models                  1
  Views                   1
  Answers                 1
  Liveboards              1
  Sets / Cohorts          0       (none anchored on this column)
  Spotter feedback        2       (via --associated on the model)
  Monitor alerts          2       (via --associated on the liveboard)
  RLS rules               1       (inline in DM_CUSTOMER_BIRD table TML)
  Column security rules   0       (security/column/rules/fetch on DM_CUSTOMER_BIRD;
                                    none reference ZIPCODE — STOP condition would fire here
                                    if any did)
  Column alias TML        0       (via --associated on the model with the alias flag —
                                    no locale aliases on this column)

  NOT CHECKED — manual review recommended
  ──────────────────────  ──────  ────────────────────────────────────────────
  Schedules               1       informational only — Schedule "TEST_LB_Daily" delivers
                                    the liveboard as PDF; column-agnostic, no action needed
```

---

## Maintaining this file

When **any** of these change, update both this file AND the corresponding
`references/open-items.md` entry in the same commit:

- A row in section A moves between status values (e.g. Partial → Implementable when
  retrieval is verified, or a new ThoughtSpot build introduces a new dep type)
- The hierarchy in section B changes (a new dep type is added, or the walking order
  in Step 4 of SKILL.md changes)
- The sample output in section C drifts from what Step 5 actually produces

The pre-commit hook ([scripts/pre-commit.sh](../../../../scripts/pre-commit.sh)) prompts
when SKILL.md or `references/open-items.md` is staged without this file — soft nudge,
not a hard fail. The reviewer's checklist is in the repo's
[CLAUDE.md change impact map](../../../../CLAUDE.md).

### What re-renders automatically

The skill's user-facing coverage messages are **generated** from the section A status
column by [build_coverage.py](build_coverage.py):

| Surface in SKILL.md | Generator command |
|---|---|
| Step 0 — coverage at-a-glance line shown before user confirms | `python3 references/build_coverage.py --summary` |
| Step 5 — Scan Coverage block in the impact report | `python3 references/build_coverage.py --scan-coverage` |

So when a status moves here, the skill output follows on the next run — no SKILL.md
edit needed for the coverage messaging itself. If the renderer's bucketing logic needs
to change (e.g. introducing a new bucket), update `STATUS_TO_BUCKET` in
[build_coverage.py](build_coverage.py) and the unit test in [tests/](#) (when the test
file is added; currently smoke-tested via `--list`).
