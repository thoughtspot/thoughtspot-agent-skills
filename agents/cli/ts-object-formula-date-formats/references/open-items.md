# Open Items — ts-object-formula-date-formats

What the skill's ratings and links rest on, and what is still open.

Status legend: **VERIFIED** (tested live or read from the vendor's reference) | **OPEN**
(not yet verified) | **DEFERRED** (cannot be verified until something outside this repo
exists; the item says what) | **RESOLVED** (a decision closed it; the item records the
rule) | **FIXED** (a scan defect, fixed and re-run live)

Probe clusters. OI-3: `simba-test` (an internal test cluster; `GET /api/rest/2.0/system` gives no
`release_version`). Probes used `ts formula translate --from thoughtspot --validate compile`
against the *TPCH Model*, which imports a scratch copy named
`ZZ_FORMULA_PROBE_<timestamp>_DELETE_ME` with `VALIDATE_ONLY` and creates nothing. A name
search for `ZZ_FORMULA_PROBE_%` (LOGICAL_TABLE, ANSWER, LIVEBOARD) returned `[]` afterwards.

OI-2 and #4 to #10: the SE demo cluster (profile `se-thoughtspot`, 26.11.0.cl). OI-2, #4
and #5 ran on scratch objects named `ZZ_FORMULA_PROBE_DATEFMT_*` that were deleted
afterwards (#4); #6 to #10 read the cluster's own objects, read-only.

---

## #1 — OI-1: The BigQuery ratings rest on one incident, not on a probe — DEFERRED

BigQuery ratings rest on a customer incident; the first run on a BigQuery cluster is the
evidence. (Deferred 2026-12-13: no BigQuery connection is available to us.)

`wrong-values` (`to_string`) and `query-fails` (`to_date`) describe what one 26.9 → 26.11
upgrade on a BigQuery connection produced: `to_string ( date , 'yyyymm' )` returned the
text `yyyymm` on every row, and `to_date ( text , 'yyyy-mm' )` failed the query. The cause
is the change to ThoughtSpot's BigQuery translation that 26.11 carries (SCAL-328128):
the three replacements `yyyy` → `%E4Y`, `mm` → `%m`, `dd` → `%d` were removed, so a
format reaches BigQuery as written.

No BigQuery connection is available to us, so neither rating was reproduced here, and the
`%` replacement the scan proposes was not run on BigQuery. What would close it: on a 26.11
or later cluster with a BigQuery connection, run one formula of each direction with a
`yyyy`/`mm` format and with its proposed replacement, and compare the values. The same
run settles the parsing question OI-3 leaves open: whether `PARSE_DATETIME` reads the same
input with `%Y` (the scan's replacement) as with `%E4Y` (what the old rewrite emitted), so
a `to_date` replacement parses as it did before 26.11.

**Which release made the change is not known.** The incident is the only evidence, and it
was an upgrade from 26.9 straight to 26.11: 26.9 rewrote the format, 26.11 passed it
through, and no 26.10 cluster was seen either way. So the scan rates a 26.10 cluster as if
it had the change (`rules.PASS_THROUGH_FROM` is 26.10: `wrong-values` / `query-fails`,
never `breaks-on-upgrade` or `breaks-on-upgrade-maybe-wrong-today`), the worse case, and its `version_note` says the change was
seen between 26.9 and 26.11 and 26.10 is assumed affected (`rules.boundary_note`). If
26.10 still rewrites, a 26.10 scan overstates: its findings work today and break on the
upgrade. What would close it: the same before-and-after check on a 26.10 cluster with a
BigQuery connection, or SCAL-328128's fix version.

`works-by-luck` rests on the Snowflake probe of 2026-10-06
(`docs/reviews/2026-10-06-formula-semantics-probes.md`): `to_date ( '2001-03-31' ,
'yyyy-MM-dd' )` passed through verbatim and parsed. Every other warehouse is `unverified`.

## #2 — OI-2: The deep link to a Liveboard visualization — VERIFIED 2026-12-13

The link form is right, and the GUID it needs is in the export. Evidence, on the SE demo
cluster (`se-thoughtspot`, 26.11.0.cl), with a scratch Liveboard holding one
visualization formula:

- **The export carries `viz_guid`.** `ts tml export <liveboard> --fqn` gave
  `visualizations[0].viz_guid` as a GUID beside `id: Viz_1`. The scan linked the finding
  to `…/#/pinboard/<liveboard-guid>/<viz_guid>`.
- **That GUID is the visualization's id.** `metadata/search` on the Liveboard with
  `include_visualization_headers: true` listed one visualization whose `id` equals the
  exported `viz_guid`.
- **The route is ThoughtSpot's own visualization link.** The developer docs ("Customize
  links", `customize-links#_customize_link_format`, read via the SpotterCode MCP
  2026-12-13) give the default Liveboard visualization URL as
  `https://{ThoughtSpot-Host}/#/pinboard/{object-id}/{sub-object-id}`, and say a
  visualization's GUID is the one its "Copy link" shows.

Not confirmed: the link was not opened in a browser. An HTTP fetch cannot show it: the
part after `#` never reaches the server, so any `/#/…` URL returns the same application
page. When a Liveboard's export has no `viz_guid`, the scan falls back to the Liveboard
link with the visualization named; that fallback was not seen live.

## #3 — OI-3: Which functions take a date format — VERIFIED 2026-12-13

**`to_date` and `to_string` only**, the two in `FORMAT_FUNCTIONS`
(`tools/ts-cli/ts_cli/date_formats/detect.py`). Nothing was added.

- **Formula reference** (docs.thoughtspot.com, `cloud/latest/formula-reference`, read
  2026-12-13; the SpotterCode `get-developer-docs-reference` search covers the developer
  docs and returned no formula reference). Its Conversion functions are `to_bool`,
  `to_date`, `to_double`, `to_integer`, `to_string`; none of its Date functions takes a
  format. `to_date ( value , dateFormat )`, value text or an integer
  (`to_date ( 20261029 , '%Y%m%d' )`), takes strftime codes (`%Y %y %m %d %b %a %H %I
  %M %S`), says other codes (`%B`, `%j`, `%p`) are not supported, and that warehouse-native
  patterns such as `'yyyymmdd'` or `'YYYY-MM-DD'` are not supported. `to_string`: "To
  convert a date data type to a string data type, specify the date format you want to use
  in the second argument … Use strftime for the date format."
- **Does `to_string` take a format on a number?** No (INT64 probed), so the scan cannot
  mistake a numeric `to_string` for a date format. DATETIME and TIME were not probed. `VALIDATE_ONLY` on simba-test, 2026-12-13:

  | Formula | Result |
  |---|---|
  | `to_string ( [LINEORDER::Quantity] , 'x' )` (INT64) | rejected, 14516: `Function to_string expects only 2 arguments.` |
  | `to_string ( [LINEORDER::Quantity] , '%Y' )` | rejected, same message |
  | `to_string ( [LINEORDER::Quantity] )` | OK |
  | `to_string ( [LINEORDER::Order Date] , '%Y-%m' )` (DATE) | OK |
  | `to_string ( [LINEORDER::Order Date] , 'yyyymm' )` | OK: the parser does not read the format, so a saved formula can hold one that breaks on BigQuery |
  | `to_string ( [CUSTOMER::Customer Name] )` (VARCHAR) | rejected, 14516: `expects 1st argument to be Boolean or Date or DateTime or Numeric or Time` (control: the check bites) |

  The message for the numeric case says "only 2 arguments" for a two-argument call; it is
  recorded as returned.

**`%Y` vs `%E4Y` on BigQuery** (the old rewrite emitted `%E4Y`, the scan proposes `%Y`).
BigQuery's format-elements reference ("Format elements for date and time parts", read
2026-12-13): `%Y` is "The year with century as a decimal number. When formatting, this
element removes leading zeros"; `%E4Y` is "Four-character years (0001 ... 9999) that
include leading zeros". So for `FORMAT_DATETIME` they print the same text for years 1000
to 9999 and differ only below 1000 (`%Y` drops the leading zero, `%E4Y` keeps it). The
reference says nothing about how either element parses (`PARSE_DATETIME`), so whether they
read the same input is unverified; it needs a BigQuery connection (OI-1).
Recorded in `agents/shared/schemas/thoughtspot-formula-patterns.md`, "Date literal warning".

## #4 — The scan on a live cluster — VERIFIED 2026-12-13

On the SE demo cluster (`se-thoughtspot`, 26.11.0.cl, Primary Org, administrator), over
scratch objects named `ZZ_FORMULA_PROBE_DATEFMT_*`, deleted afterwards: a Model over an
existing Table on a Snowflake connection with `to_date ( … , 'yyyy-MM-dd' )`,
`to_string ( … , 'yyyymm' )` and `to_string ( … , '%Y-%m' )`; a Liveboard whose one
visualization holds `to_string ( [PODATE] , 'yyyy-mm' )`; a Set on the Model holding
`to_string ( … , 'mm' )`.

**The real scan** (`--guid` of the three, no `--assume-warehouse`): exit 0, `complete`
true, `total` 0, `information_only` 4, `scanned` `{MODEL: 1, LIVEBOARD: 1, SET: 1}`,
`skipped` 0. The four rows are the three `%`-less formats and the Set's: `yyyy-MM-dd`
`works-by-luck`, the other three `unverified`, each with warehouse `SNOWFLAKE`; the `%Y-%m`
formula is not a finding. The Set was also found from its Model ("Sets on
ZZ_FORMULA_PROBE_DATEFMT_MODEL: 1") and scanned once. Links: the Model's is
`/#/data/tables/<model>`, the Set's is its Model's page, and the Liveboard's is the
visualization deep link (OI-2).

**With the warehouse forced** (`--assume-warehouse GOOGLE_BIGQUERY`, the value the
command takes; the hidden flag passes any text through): `total` 4 (`wrong-values` 3,
`query-fails` 1), `review_by_hand` 1 (`yyyy-MM-dd`: `MM` survives the old rewrite),
`corrected_tml` 3 with replacements `%Y%m`, `%Y-%m` and `%m`, `rewrite_errors` 0,
`validation_failures` 0 once #5's fix was in. Before and after the scan, the three
objects' `modified` times were the same, and a name search for
`ZZ_FORMULA_PROBE_DATEFMT_%` found nothing new.

**The smoke test** (`tools/smoke-tests/smoke_ts_object_formula_date_formats.py` on the
scratch Model) passed every step, none skipped: the corrected TML parses, its `.diff`
changes only `expr` values, `VALIDATE_ONLY` accepted it, and the Model's `modified` time
and the count of objects with its name did not change. Given a Table's GUID instead, its
summary step fails (`scanned {}`), as it should.

**Clean-up.** `ts metadata delete --type LIVEBOARD` removed the Liveboard. A Set cannot be
deleted with `--type LOGICAL_TABLE` (HTTP 500, "Failed to delete LOGICAL_TABLE
entries"); deleting the Model removed the Set and the hidden Answer the Set's import had
created (#6). A name search for `ZZ_FORMULA_PROBE_DATEFMT_%` over LOGICAL_TABLE, ANSWER,
LIVEBOARD and LOGICAL_COLUMN, hidden and auto-created objects included, then returned
nothing.

## #5 — `VALIDATE_ONLY` of the corrected text checks an update in place — VERIFIED 2026-12-13

The scan first sent `create_new: true`. That checks a *new copy* of the object, and a Set
refuses a copy for its own name: the scratch Set's correct file was rejected with error
14500 ("A column or set with given name … already exists"). The same file with
`create_new: false` was accepted, and the response named the Set's own GUID; the Model
and the Liveboard were accepted either way (with `true`, the response named a new GUID
that was never created). The scan now sends `create_new: false`, which checks the import
the user runs (`Validator.validate_only_text`).

Neither form created or changed anything: afterwards the three objects' `modified` times
were unchanged, a GUID search for each GUID the `create_new: true` responses named found
nothing, and a name search for `ZZ_FORMULA_PROBE_DATEFMT_%` found only the scratch
objects.

**What the backup check shows.** The SKILL's backup lines on the scratch Model wrote a
`backup-<guid>.tml` that is JSON (`{"guid": …, "model": …}`), and
`ts tml import --file backup-<guid>.tml --policy VALIDATE_ONLY` accepted it: exit 0,
`action: UPDATE`, `is_import_skipped: true`, the Model's `modified` time unchanged. So the
file parses, maps to the object as an update in place, and matches it. It does not show
that a re-import would succeed: ThoughtSpot skips an import that changes nothing, and
`is_import_skipped: true` says it skipped this one.

**The corrected file's check is not skipped.** On a second scratch Model
(`ZZ_FORMULA_PROBE_DATEFMT_MODEL2`, deleted afterwards), the scan's own `VALIDATE_ONLY` of
its corrected (changed) file, sent as the scan sends it (`create_new: false`), returned
`status_code: OK` with `diff: {"columns_updated": 1}` and no `is_import_skipped`; the
same call on that Model's unchanged backup returned `is_import_skipped: true` and no
`diff`. So a corrected file is checked as the update it is.

## #6 — What the listing leaves out: hidden and auto-created objects — VERIFIED 2026-12-13

The scan lists with `include_incomplete_objects` and without `include_hidden_objects` or
`include_auto_created_objects`. Counts in the SE demo cluster's Primary Org, one probe
each (`metadata/search`, the scan's filters):

| Type | Scan's listing | + hidden | + auto-created | + both |
|---|---|---|---|---|
| LOGICAL_TABLE (WORKSHEET, PRIVATE_WORKSHEET, AGGR_WORKSHEET) | 2,680 | 2,686 | 2,680 | 2,686 |
| ANSWER | 481 | 26,500 or more (stopped after 2 minutes) | 481 | 26,500 or more |
| LIVEBOARD | 3,674 | 3,760 | 3,702 | 3,788 |

Of the extra objects checked, none holds a date format the scan could read:

- **The 6 hidden Models** (system monitoring Models and two named ones) answer
  `tml/export` with HTTP 404.
- **The 86 hidden Liveboards** (`TS Stats: …`, `Falcon_…` and copies of system
  Liveboards) answer 404 too. **The 28 auto-created Liveboards** are SpotIQ analyses: 24
  answer `INVALID_INPUT`, and the 4 that export hold no `to_date` or `to_string` format.
- **The hidden Answers** are, by their number, mostly Liveboard visualizations' own
  Answers, which the scan reads through their Liveboards. One seen here is a Set's own
  Answer: creating the scratch Set created a hidden Answer of the same name, holding the
  Set's formula, which the scan reads through the Set. Not every hidden Answer was
  checked.

## #7 — Administrator status from the session user, per Org — VERIFIED 2026-12-13

`GET /api/rest/2.0/auth/session/user` for the administrator profile returned a
`privileges` list holding `ADMINISTRATION` in the Primary Org and, through the scan's own
Org-scoped client (`--org` by name and by numeric id), in two tenant Orgs, with
`current_org` naming the Org asked for each time. A `--org <tenant> --type MODEL` scan
recorded no administrator gap.

## #8 — ThoughtSpot's system Models cannot be exported — VERIFIED 2026-12-13

The cluster's system Models (`TS: BI Server`, `TS: Usage Productivity`,
`TS: Spotter Analytics`, and the rest of the `TS: …` set, plus a few without the prefix
such as `Credits Purchased`) answer `tml/export` with `FORBIDDEN`, even for an
administrator, in the Primary Org and in tenant Orgs. Until this fix the scan put each in
`skipped`, so `complete` was false on every full run.

**The marker.** Their `metadata/search` header has `authorName: "system"` (author
"System User", one GUID for all of them). Of the Primary Org's 2,679 listed Models,
Worksheets and Views, 32 carry it, all with that author; 26 of those answer
`FORBIDDEN`, 1 `SAGE_INVALID_QUESTION` (#9), and 5 export (three deprecated `TS:` Views,
`Discover Monitoring Data`, `(Sample) Retail - Apparel`), so they are scanned like any
other object. `belongToAllOrgs: true` is on only 18 of the 32 and on none outside them,
so it is not the marker; no `isSystem` key and no tag exist; the `TS: ` name prefix
misses `Credits Purchased`, `Provisioned Users` and others, and is not used.

**The rule** (`scan.py`, `SYSTEM_AUTHOR`; widened by #9): an object whose header author is
`system` and whose export fails, for any reason, goes to `system_unreadable` (a summary
count, rows in `findings.json` with the reason, a report section) and does not make
`complete` false. Any other object's export failure, `FORBIDDEN` included, stays in
`skipped`. A GUID given with `--guid` is looked up for its author (and name) when its
export fails.

**Live runs of the Models, Worksheets and Views only** (`--type MODEL,WORKSHEET,VIEW
--no-validate`; not Answers, Liveboards or Sets), under the first, `FORBIDDEN`-only rule.
#9 and #10 record the reruns, and the run of every type is below the table:

| Org | `system_unreadable` | `skipped` | `complete` |
|---|---|---|---|
| Primary (2,679 listed; 2,643 scanned) | 26 | 10: `TS: Insights Created` (#9), 4 Models whose TML the scan cannot parse (#10), 3 `WORKSHEET_FORMULA_GENERATION_ERROR`, 2 `OBJECT_INVALID_STATE` | false |
| tenant Org 1 (18 Models listed) | 16 | 2: `TS: Insights Created` (#9), a sample Model (`INTERNAL ERROR`) | false |
| tenant Org 2 (37 listed) | 16 | 3: `TS: Insights Created` (#9), the sample Model (`INTERNAL ERROR`), a user Model (`WORKSHEET_SCHEMA_DISCONNECTED`) | false |

**Live, a full run of every type** (Primary Org, no `--type`, `--no-validate`, read-only,
2026-12-13, after #9 and #10): scanned 2,610 Models, 6 Worksheets, 31 Views, 479 Answers,
3,623 Liveboards and 396 Sets. `system_unreadable` 29 (27 Models and Views, 2 system
Answers). The cohort listing answered for every listed object, system objects included,
so no Set listing was refused and none landed in `skipped` or `system_unreadable` (the
routing of a refused listing on a system object is unit-tested only). `skipped` 57, all
export failures of user objects: the 5 user Models #10 ends on, which ThoughtSpot itself
cannot export (3 `WORKSHEET_FORMULA_GENERATION_ERROR`, 2 `OBJECT_INVALID_STATE`), 1 Answer
and 51 Liveboards. Of the
Liveboards, 47 answered HTTP 500 one at a time (after their batch failed), 3 named a
formula id missing from a visualization or another server error, and 1 was a user's copy
of a system Liveboard answering `FORBIDDEN`. One gap: a Table's connection was not among
those the connection search returned. So `complete` is false on this Org; every reason
is an object ThoughtSpot itself cannot export, or that one connection.

## #9 — `TS: Insights Created` cannot be exported either — RESOLVED 2026-12-13

The system Model `TS: Insights Created` (author `system`) answers `tml/export` with
`SAGE_INVALID_QUESTION`, not `FORBIDDEN`, in every Org probed. #8's first rule
(`FORBIDDEN` only) kept it in `skipped`, so a full run could never be `complete` on this
cluster until the decision below. A sample Model, `(Sample) Retail - Apparel`, is also
author `system`: it exports in the Primary Org (so a user can edit it there) and fails
with `INTERNAL ERROR` in both tenant Orgs.

**Decision (2026-12-13):** a system-authored object whose export fails for any reason is
`system_unreadable`, with its reason kept in `findings.json` and the report, and does not
make `complete` false. `TS: Insights Created` is now listed there. So is the sample Model
in a tenant Org where it fails: it is listed by name with its reason (`INTERNAL ERROR`)
rather than counted as a gap, which is the accepted cost of the rule, since a user may
have edited a sample Model. The skill's Step 5 tells the reader to point such a row out.
Where the sample Model exports (the Primary Org), it is scanned like any other object.

## #10 — Four Models' exported TML did not parse in the scan — FIXED and VERIFIED 2026-12-13

In the Primary Org's first full run, 4 Models were skipped with "the exported TML does not
parse: could not determine a constructor for the tag 'tag:yaml.org,2002:value'". PyYAML's
safe loader resolves a plain `=` scalar (`key: =`) to YAML 1.1's `value` tag, which it has
no constructor for (`yaml.safe_load("a: =")` raises the same error). The export was fine;
the scan's parser was not.

**The fix** (`date_formats/yaml_text.py`): a `SafeLoader` subclass without that implicit
resolver, so a plain `=` reads as the text `=`; nothing else differs. Every YAML read in
`date_formats` uses it: the export parse in `resolve.py` (with `parse_edoc`'s
`strip_nonprintable` cleanup kept), the node-mark loader in `rewrite.py`, and the rewrite's
plain-scalar read-back check. The corrected file is the exported text with only the format
literals spliced in, so a `=` value stays as written, and the rewrite verifier reads both
texts with the same loader. Tests: a Model holding `oper: =` and a date formula is scanned,
corrected, and keeps `oper: =`; the verifier still refuses a rewrite that changes more than
the formula. The shared `ts tml` `parse_edoc` still uses the stock loader (not part of this
change).

**Live rerun** (Primary Org, `--type MODEL,WORKSHEET,VIEW --no-validate`, read-only): the 4
Models are read (scanned Models 2,606 → 2,610; none holds a date-format call), and none is
skipped or unreadable. Totals: 2,679 listed = 2,647 scanned + 27 `system_unreadable` (26
`FORBIDDEN` + `TS: Insights Created`, #9) + 5 `skipped`. `complete` is still false: the 5
skipped are user Models that ThoughtSpot itself cannot export (3
`WORKSHEET_FORMULA_GENERATION_ERROR`, 2 `OBJECT_INVALID_STATE`). These are real gaps in the
scan, and the scan reports them as such.
