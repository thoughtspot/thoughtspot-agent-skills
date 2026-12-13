# Formula date-format scan — design

**Date:** 2026-12-12 · **Status:** approved by the user 2026-12-12

**Calls made by the designer, not the user:** the skill name and category; the
`not-checkable` list; rating `breaks-on-upgrade` on clusters older than 26.11 (amended to
26.10, see step 8); `%Y` in place of the old `%E4Y`; the corrected-TML-per-object rule
with `review-by-hand` findings left in place.

## Why

ThoughtSpot 26.11 changed how a BigQuery connection translates the explicit format string
in a formula. Up to 26.9, ThoughtSpot rewrote three parts of the format before sending it
to BigQuery: `yyyy` became `%E4Y`, then `mm` became `%m`, then `dd` became `%d`, each a
plain, case-sensitive text replacement, in that order. SCAL-328128 removed that rewrite in
26.11, so a format now reaches BigQuery as written:

- `to_date ( [Month] , 'yyyy-mm' )` becomes `PARSE_DATETIME('yyyy-mm', …)`, and BigQuery
  rejects the query. This failure is loud.
- A formula that formats a date with `'yyyymm'` or `'mm'` becomes
  `FORMAT_DATETIME('yyyymm', …)`, which returns the literal text `yyyymm` with no error.
  Every row gets the same value, so months merge, joins on the value collapse and measures
  are summed across the whole window. This failure is **silent**.

A client hit both after an upgrade. They need a list of every affected formula across their
estate, with a link to each object and a corrected TML file, so they can fix them by hand
while the volume is low. The repo already records the underlying rule
(`agents/shared/schemas/thoughtspot-formula-patterns.md`, "Date literal warning"): emit the
`%` form, because ThoughtSpot translates it for each warehouse and passes anything else
through verbatim.

## Goals

- A read-only scan of one ThoughtSpot cluster (or one Org) that finds every formula whose
  date-format argument contains no `%`, in Models, Worksheets, Views, saved Answers,
  Liveboard visualizations and reusable Sets.
- For each finding: the object's type, name and link (a Liveboard finding links to its
  visualization), the formula's name and expression, the format as written, the warehouse
  type of the connection behind it, a rating of what goes wrong, and the `%` replacement.
- A corrected TML file per affected object, with only the format literals changed, that
  the client imports by hand.
- A rerun after the fixes reports zero findings, so the scan doubles as the check that the
  clean-up is complete.

## Non-goals

- Changing anything on the cluster. Updating the cluster automatically is a backlog item
  (below), to be built only if a scan shows a volume that hand-fixing cannot handle.
- SQL pass-through formulas (`sql_*_op`): their format strings are raw warehouse SQL and
  are not translated, so the 26.11 change does not touch them.
- Suggested fixes for warehouses other than BigQuery (user decision, 2026-12-12). Their
  findings are listed in an "information only" section with their rating and no
  replacement, and do not count toward the total, so a clean BigQuery estate reruns to
  zero. Fixing them needs a tested per-warehouse table of what each format code means
  (Databricks reads `mm` as minutes), which is a later piece of work.
- Fixing our own converters that still emit `'yyyy-MM-dd'` — that is BL-602, a separate PR.

## Anti-goals

- **Client data in the repo.** The repo is public. The skill, its tests and its fixtures
  stay generic and synthetic; the scan's output (names, links, TML) is written outside the
  repo, and the command refuses an output directory inside a git working tree of this repo.
- **A replacement that changes meaning silently.** The replacement must reproduce what the
  formula did before the upgrade. Where that is not knowable, the finding says "review by
  hand" rather than guessing.
- **A rating stated as fact without evidence.** A warehouse whose behaviour has not been
  observed is rated "unverified", not "safe".

## Constraints

- CLI rules (`.claude/rules/ts-cli.md`): the skill calls `ts` commands, never `requests`;
  JSON on stdout, progress on stderr; `--profile` for auth; auto-paginate.
- `ts tml export` gives the TML. Formula locations: `model.formulas[].expr`,
  `worksheet.formulas[].expr`, `view.formulas[].expr`, `answer.formulas[].expr`,
  `liveboard.visualizations[].answer.formulas[].expr`, and a Set's `cohort` TML
  `formulas[]` (`agents/shared/schemas/thoughtspot-sets-tml.md`).
- Sets are found per Model through `ts_cli/sets/discover.py` (`discover_sets`) and
  exported with `ts_cli/sets/export.py`, the code behind `ts sets inventory`. Reuse it;
  do not re-implement Set discovery. Set discovery is slow on large clusters, so the scan
  reports progress and its time per Model. A Set has no page of its own: its link is its
  Model's page, with the Set named beside it.
- Object links: reuse `_ROUTES` in `tools/ts-cli/ts_cli/sets/render.py`
  (`/#/data/tables/`, `/#/saved-answer/`, `/#/pinboard/`), extending it for a
  visualization inside a Liveboard.
- Formula parsing: reuse the literal-aware scanner (`formula_translate.refs.split_literals`,
  `audit.engine.tml.expr_parts`) rather than a new regex over the expression.

## Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Read-only skill backed by a new `ts formula date-formats` command: deterministic scan, findings JSON, corrected TML files, a report | A full skill to ship (naming, smoke test, changelog); reusable for the next client, rerunnable as a completion check |
| B | A rule in the `ts audit` catalog | Cheapest, but the audit reads Model formulas only; this incident's silent wrong values were in Liveboard visualization formulas |
| C | A one-off script outside the repo | Fastest, nothing reusable |

The user chose A, with corrected TML in the output and an automatic cluster update deferred
to the backlog. They also chose (2026-12-12): suggested fixes for BigQuery only, other
warehouses listed for information; and reusable Sets in scope.

## Design

### Command: `ts formula date-formats`

Lives in the existing `ts formula` group.

```
ts formula date-formats --profile <name> [--org <id>] [--type MODEL,WORKSHEET,VIEW,ANSWER,LIVEBOARD,SET]
                        [--guid <guid> ...] --out <dir>
```

1. **Enumerate** objects with `ts metadata search` (Models are subtype `WORKSHEET`), or the
   given GUIDs; Sets through each Model in scope (above).
2. **Export** each object's TML (`ts tml export`, no `--associated`), in batches.
3. **Find** every call to a ThoughtSpot function that takes a date-format argument, whose
   format is a string literal containing no `%`. A format argument that is not a literal
   (a parameter, a column, a `concat`, another formula) is listed separately as
   `not-checkable`, with no replacement; it does not count toward the findings total, so a
   clean rerun can still reach zero, but the report shows the list every run. Known members: `to_date ( text , fmt )`
   and the two-argument `to_string ( date , fmt )`. The builder confirms the full list
   (see "Left to the builder").
4. **Resolve the warehouse** of each object through its data source's connection
   (`data_warehouse_type`, as `audit/connection_facts.py` reads it). An Answer or Liveboard
   resolves through the Model it queries, and a Set through its Model.
5. **Rate** each finding, by warehouse and by the format's tokens:

   | Rating | Meaning | When |
   |---|---|---|
   | `wrong-values` | Returns wrong values with no error | Formatting direction (`to_string`) on BigQuery |
   | `query-fails` | The query errors | Parsing direction (`to_date`) on BigQuery |
   | `works-by-luck` | Works today only because the warehouse is forgiving | e.g. Snowflake's case-insensitive format elements (probe record 2026-10-06) |
   | `unverified` | Not observed on this warehouse | every other warehouse until probed |

   Only BigQuery findings get a replacement and count toward the total; every other
   warehouse's findings go to the "information only" section (see Non-goals).

   A warehouse's row in this table must cite its evidence (the incident for BigQuery, the
   2026-10-06 probe for Snowflake). Results are sorted `wrong-values` first.
6. **Propose the replacement** that reproduces the pre-26.11 BigQuery behaviour exactly:
   the same three case-sensitive substring replacements in the same order (`%Y` in place
   of `%E4Y`; see "Left to the builder"), so the result means what the formula meant
   before the upgrade, quirks included. If a letter is left after the replacement
   (`MM`, `HH`, `yy`, `YYYY`, …), the old translation passed it through too, so the formula
   was likely already wrong before the upgrade: the finding is marked `review-by-hand`
   with no replacement. *(Amended 2026-12-13, branch review: a format is read as tokens,
   `%%` being a literal `%`, so the `m` of `%%m`, the old rewrite's result for `%mm`, is a
   letter left over; a lone `%`, and an `mm` after an hour, where it means minutes but the
   rewrite made it the month, are `review-by-hand` too.)* Corrected TML is written per
   object with every replaceable finding fixed; `review-by-hand` findings in the same
   object are left as they are and listed beside the file.
7. **Write corrected TML**: for each object whose findings all have a replacement, the
   exported TML text with each affected format literal replaced **in the text**, not by
   parsing and re-dumping YAML (so key order, quoting and everything else is unchanged).
   The `guid` stays, so a manual import updates the object in place. A unified diff sits
   beside each file. Each corrected formula is checked with the validate-only path in
   `formula_translate/validate.py` (changes nothing on the cluster; `ts tml import` has no
   validate-only policy); a failure is reported on the finding. *(Amended 2026-12-13,
   re-review: as step 6 says, corrected TML is written for each object with at least one
   replaceable finding, its `review-by-hand` findings left as they are, not only for an
   object whose findings all have a replacement. The check is a `VALIDATE_ONLY` import of
   the corrected file, and `ts tml import --policy VALIDATE_ONLY` exists: the skill's
   Step 4 uses it.)*
8. **Output** to `--out` (refused if inside this repo's working tree):
   - `findings.json` — one row per formula, as in Goals;
   - `tml/<type>-<guid>.tml` and `tml/<type>-<guid>.diff`;
   - JSON summary on stdout: the cluster version, and counts per rating and per object
     type.

   Ratings describe 26.11 and later. On an older cluster, a BigQuery finding is rated
   `breaks-on-upgrade` instead, so the scan also works as a pre-upgrade check. The rating
   is chosen by the version the cluster reports. *(Amended 2026-12-13, branch review: the
   only evidence is a 26.9 → 26.11 upgrade, so a 26.10 cluster is rated as 26.11, the
   worse case, with a `version_note` saying so; `breaks-on-upgrade` means older than
   26.10, and only for a format with a replacement: a `review-by-hand` format was wrong
   before the change too, so it keeps `wrong-values` or `query-fails` on any release.)*
   *(Amended again 2026-12-13, re-review: that holds only for a `review-by-hand` format
   that was wrong before the change whatever its letters mean (a run such as `MM`, `HH` or
   `yy`, the `m` of `%%m`, a lone `%`, an `mm` after an hour), or that the old rewrite left
   as it was. One whose leftover letters may be literal text (`'FY yyyy'` became
   `'FY %Y'`, correct if `FY` is text) is rated `breaks-on-upgrade-maybe-wrong-today` on
   a cluster older than 26.10: breaks on upgrade; wrong today too only if its leftover
   letters were meant as date parts.)*

### Skill

A thin skill over the command:

1. Check the profile and ask the user for the output directory (outside the repo).
2. Run the command and render `findings.json` as a report: a table per rating,
   `wrong-values` first, with each object's link, the formula, the old and new format, and
   the path to its corrected TML.
3. Give the manual steps: open the link, edit the formula (or import the corrected TML via
   the UI or `ts tml import`), and rerun the scan to confirm zero findings.

**Name (my call):** `ts-object-formula-date-formats`, in the `ts-object-*` family beside
`ts-object-formula-translate`: the object type is the formula, and the operation is
per-formula even though it sweeps the estate. Category: Platform & Governance.

### Tests

- Unit tests on synthetic TML for each object type: detection (including a `%` format, a
  pass-through formula and a format-like string that is not a format argument, none of
  which may be flagged), rating, replacement, the `review-by-hand` case, and text-only
  TML rewriting (the diff touches only the format literals).
- The output-directory guard.
- A smoke test `tools/smoke-tests/smoke_ts-object-formula-date-formats.py`. *(Amended
  2026-12-13, re-review: the file is `smoke_ts_object_formula_date_formats.py`, with
  underscores.)*

### Backlog item (filed with the PR)

Automatic cluster update: apply the corrected TML with a backup, a dry-run preview and a
rollback, following `ts-dependency-manager`'s pattern. Build only if a scan shows a volume
that hand-fixing cannot handle.

## Left to the builder

- The full set of ThoughtSpot functions that take a date-format argument, established
  from the formula docs and a validate-only probe, and recorded in
  `thoughtspot-formula-patterns.md` (the second argument of `to_string` on a date is listed
  there as unverified today).
- Whether `%Y` and `%E4Y` differ in any case that matters on BigQuery (they agree on
  four-digit years). Record the finding, since the client asked.
- The link form for a visualization inside a Liveboard.
- Batching and rate-limit handling for the export.
