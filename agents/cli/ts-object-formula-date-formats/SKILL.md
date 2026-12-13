---
name: ts-object-formula-date-formats
description: Find every ThoughtSpot formula whose date format breaks on BigQuery from ThoughtSpot 26.11 — Models, Worksheets, Views, saved Answers, Liveboard visualizations and reusable Sets — rate what goes wrong (wrong values with no error, or a failing query), and write corrected TML to fix them by hand. Use when someone mentions a BigQuery date format, says a 26.11 upgrade broke formulas, sees `to_string` returning the literal text 'yyyy-mm' or 'yyyymm' on every row, finds `to_date` queries failing on BigQuery, or asks to find formulas with date formats such as 'yyyy-mm' or 'mm' instead of '%Y-%m'. Also a pre-upgrade check on a cluster older than 26.10. Read-only — it changes nothing in ThoughtSpot.
metadata:
  category: Platform & Governance
  summary: "Scan a cluster for formulas whose date format breaks on BigQuery from 26.11 (`to_string` wrong values, `to_date` failures); rated findings with links and corrected TML to fix by hand (read-only)"
---

# ThoughtSpot: Formula Date Formats

Find the formulas whose date format stops working on a BigQuery connection from
ThoughtSpot 26.11, and give the user what they need to fix each one by hand. **Read-only:**
the scan lists and exports objects and checks each corrected TML with a `VALIDATE_ONLY`
import, which creates nothing. This skill never imports anything.

**What changed.** Up to 26.9, ThoughtSpot's BigQuery translation rewrote three tokens in a
date format (`yyyy`, `mm`, `dd`) into BigQuery's `%` codes, so a format such as
`'yyyy-mm'` worked by accident. From 26.11 the format reaches BigQuery exactly as written:

- `to_string ( date , 'yyyymm' )` returns the text `yyyymm` on every row, with no error.
  Months merge, joins on the value collapse, and measures sum across the whole window.
- `to_date ( text , 'yyyy-mm' )` makes BigQuery fail the query.

Which release made the change is not known: it was seen on one 26.9 → 26.11 upgrade.
The scan rates a 26.10 cluster as if it had the change, and says so in `version_note`.

The fix is the `%` form (`'%Y%m'`), which ThoughtSpot translates for every warehouse.
The scan proposes the old rewrite's own result, with `%Y` where the old rewrite emitted
`%E4Y`. For `to_string` that prints the same text as before the upgrade for years 1000 to
9999. For `to_date`, whether `%Y` and `%E4Y` parse the same input is not documented
(open item OI-1), so the replacement is expected, not proven, to parse as before.

## References

| File | Purpose |
|---|---|
| [../../../tools/ts-cli/README.md](../../../tools/ts-cli/README.md) | `ts formula date-formats`: every flag, summary key, exit code and output file |
| [../../shared/schemas/thoughtspot-formula-patterns.md](../../shared/schemas/thoughtspot-formula-patterns.md) | "Date literal warning": the functions that take a date format, `%Y` vs `%E4Y` on BigQuery |
| [references/open-items.md](references/open-items.md) | What rests on evidence and what is still open |
| [../../../docs/superpowers/specs/2026-12-12-formula-date-format-scan-design.md](../../../docs/superpowers/specs/2026-12-12-formula-date-format-scan-design.md) | Design: ratings, replacement rule, non-goals |
| [../ts-profile-thoughtspot/SKILL.md](../ts-profile-thoughtspot/SKILL.md) | Auth |

## Step 0 — Check the profile

Read `~/.claude/thoughtspot-profiles.json`; if there are several profiles, ask which. Run:

```bash
ts auth whoami --profile "{profile}"
```

On failure, send the user to `/ts-profile-thoughtspot`. Tell the user that a scan by a
user who is not an administrator covers only the objects shared with that user, so a
clean result from it is not proof. An administrator profile is the one to use for a
clean-up.

Ask whether to scan the profile's own Org or another one (`--org`, by name or id), and
whether to limit the scan to some object types (`--type`) or some objects (`--guid`).
The default, every type in the profile's Org, is the right one for a clean-up. One run
reads one Org: a clean-up needs a run in every Org that has BigQuery connections. To
list the Orgs, run `ts orgs search --status ACTIVE --profile "{profile}"`; when it is not
known which have BigQuery connections, scan each one.

## Step 1 — Ask for an output directory

The output holds object names, links and TML from the user's cluster, so it never goes
inside this repo, which is public. Ask:

    Where should the scan write its files? (outside this repo)
      default: ~/scans/date-formats-{profile}-{YYYYMMDD}

The command refuses a directory inside a working tree of this repo, or a path that exists
and is not a directory (exit 2). On a refusal, ask again.

## Step 2 — Run the scan

```bash
ts formula date-formats --profile "{profile}" --out "{dir}" [--org "{org}"] [--type MODEL,ANSWER] [--guid {guid1} --guid {guid2}]
```

Progress goes to stderr; stdout is one JSON summary. Set discovery can take a while on a
large cluster: the scan reports its time per Model.

| Exit | Meaning | What to do |
|---|---|---|
| 0 | The scan ran | Step 3. `complete` says whether it read everything |
| 1 | Authentication failed (no credential, a token refused, or the token endpoint unavailable), or an `--org` name could not be resolved (`orgs/search` answered an HTTP error); nothing written | Show the stderr message. Send the user to `/ts-profile-thoughtspot` for a refused credential; retry later when it says the endpoint was unavailable; for an Org name, retry or pass the Org's numeric id |
| 2 | Refused: `--out` inside this repo or not a directory, an unknown `--type`, an unknown Org, or a session not shown to be in the `--org` asked for | Show the message and go back to the step it names. A token profile (`token_env`) cannot switch Org |

## Step 3 — Present the results

Start with the summary keys:

- `org` and `cluster_version` (with `version_note` when the version could not be read, or
  is 26.10: ratings then assume 26.11 or later). `assumed_warehouse` must be null for a
  real scan.
- `total`: the BigQuery findings. Only these count.
- `scope`: when `scope.full_run` is false (a `--guid` run, or a `--type` run that left
  out a type), say plainly that this run is not proof the clean-up is done, whatever
  `total` says (Step 4).
- `by_rating` and `by_kind`.
- `complete`, and every line of `gaps`. When `complete` is false, say plainly that a total
  of 0 would not be proof, and why, quoting the gaps.
- `not_checkable`, `information_only`, `skipped`, `system_unreadable` and
  `unknown_warehouse` counts (Step 5).
- `corrected_tml`, `rewrite_errors` and `validation_failures`.

Then show `{dir}/report.md`. Its header names what no run reads (Step 5). Its sections
run in rating order, `wrong-values` first. A rating section holds only the findings with
a replacement; a finding with none, whatever its rating, is under "Review by hand" with
its rating beside it. So "fix these first" covers the `wrong-values` rows in "Review by
hand" too.

| Rating | Meaning |
|---|---|
| `wrong-values` | `to_string` on BigQuery: returns the format's own text on every row, no error. Fix these first: nothing warns the reader |
| `query-fails` | `to_date` on BigQuery: the query errors |
| `breaks-on-upgrade-maybe-wrong-today` | Either function on BigQuery, on a cluster older than 26.10, with a `review-by-hand` format whose leftover letters may be literal text (`'FY yyyy'`, which the old rewrite made `'FY %Y'`): breaks on upgrade; wrong today too if its leftover letters were meant as date parts, or if the old rewrite cut into a word (`'Summer'` became `'Su%mer'`). The scan cannot tell which, so ask the user |
| `breaks-on-upgrade` | Either function on BigQuery, on a cluster older than 26.10, with a format that has a replacement: fine today, breaks on upgrade |
| `works-by-luck` | Not BigQuery: works only because the warehouse is forgiving (Snowflake reads `yyyy-MM-dd` case-insensitively). Information only |
| `unverified` | Not BigQuery, and not observed. Information only, never called safe |

On a cluster older than 26.10, `wrong-values` and `query-fails` go only to `review-by-hand`
formats that were wrong before the change whatever their letters mean (a run such as
`MM`, `HH` or `yy`, the `m` of `%%m`, a lone `%`, an `mm` after an hour), or that the
old rewrite left as they were.

Each row has the object's link (a Liveboard row links to its visualization when the
scan can, else to the Liveboard with the visualization named), the formula, the format as
written, the replacement, and the corrected TML path.

## Step 4 — Fix by hand, then rerun

The skill does not import anything. Give the user two ways to fix each object:

1. **Edit in the UI.** Switch to the Org the scan read (the summary's `org`) first: the
   links carry no Org. Open the link, edit the formula, and replace the old format with
   the replacement from the report.
2. **Import the corrected TML**, through the UI (Import TML) or in the user's own
   terminal. Either way, run steps a (re-check), b (back up), c (check the backup) and e
   (check the undo) below in the terminal: without them there is no backup to undo with,
   and no check that the undo would work. Only step d, the import itself, differs: in the
   UI, Import TML with the re-check's file; in the terminal, step d's command. Never
   import an older file than the re-check's.

   The object is in the Org the scan read: the summary's `org`. `ts tml export` and
   `ts tml import` have no `--org`; they use `TS_ORG`, or the profile's Org. Set
   `TS_ORG` to the Org's **numeric** `org.id`: a name in `TS_ORG` is silently ignored, and
   the command would run in the default Org. If `org` is null, ask the user which Org
   the objects are in before going on. In the UI, switch to that Org first.

   Tell the user to keep `PYTHONUTF8=1` on every `ts tml import` below, as written, until
   BL-721 is fixed: `--file` is read in the locale's encoding, so on a non-UTF-8 locale
   every non-ASCII character in the file (an accent, an emoji), in formula text, column
   names, descriptions and names alike, can be altered with no error.

   Take one object at a time: its own re-check (step a), then its steps b to e. Never
   re-check several objects first and import them later. Run the steps in order, each on
   its own, and stop at the first that fails; never chain them so one runs after another
   failed.

   **a. Re-check (required).** A corrected file is the object as exported when its scan
   ran, so an edit made since then would be lost. Just before this object's steps b to e,
   rerun the scan for this object alone (one `--guid`) into a new directory, with the
   same `--profile` and `--org` as the scan:

   ```bash
   ts formula date-formats --profile "{profile}" --guid {guid} --out "{dir}-recheck-{n}" [--org "{org}"]
   ```

   Import that run's file, `{dir}-recheck-{n}/tml/<kind>-<guid>.tml`, and only when its
   report's "Corrected TML" cell for the object ends `(validated)`. If it wrote no file
   for the object, do not import: its report says why (the object may have been fixed or
   edited since the scan).

   **b. Back up.** The backup is the raw export, kept verbatim (`--parse` would strip
   characters such as emoji from names):

   ```bash
   TS_ORG={org.id} ts tml export {guid} --fqn --profile "{profile}" > "{dir}/backup-{guid}.json"
   python3 -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8")); e=d[0].get("edoc") if len(d)==1 else None; e or sys.exit("the backup holds no TML (no access, or a broken object): do not import"); sys.stdout.buffer.write(e.encode("utf-8"))' "{dir}/backup-{guid}.json" > "{dir}/backup-{guid}.tml"
   ```

   The export exits 0 even for an object it could not read (FORBIDDEN), with an empty
   `edoc`; the second line refuses that case (exit 1) and otherwise writes the `edoc`
   verbatim to `backup-{guid}.tml`. The backup is the TML text as the export returns it:
   JSON on current builds, because `ts tml export`'s `--format` is not honoured yet
   (BL-567). The import reads either as it is.

   **c. Check the backup.** `VALIDATE_ONLY` creates and changes nothing:

   ```bash
   PYTHONUTF8=1 TS_ORG={org.id} ts tml import --file "{dir}/backup-{guid}.tml" --policy VALIDATE_ONLY --profile "{profile}"
   ```

   Exit 0 shows the file parses, maps to the object as an update in place, and matches it
   (the response says `is_import_skipped: true`: ThoughtSpot skips an import that changes
   nothing). It does not show a restore would succeed; step e does.

   **d. Import** the re-check's file, only when steps a to c succeeded and
   `backup-{guid}.tml` is not empty. In the UI, Import TML with
   `{dir}-recheck-{n}/tml/<kind>-<guid>.tml`, in the Org above. In the terminal:

   ```bash
   PYTHONUTF8=1 TS_ORG={org.id} ts tml import --file "{dir}-recheck-{n}/tml/<kind>-<guid>.tml" --policy ALL_OR_NONE --profile "{profile}"
   ```

   **e. Check the undo.** Now that the object has changed, run step c's `VALIDATE_ONLY`
   on the backup again. Exit 0, and no `is_import_skipped: true`, shows ThoughtSpot would
   take the backup as an update in place, so the undo below would succeed. If it fails,
   tell the user at once: the undo would fail too, so put the old format back by hand in
   the UI, using the `.diff` beside the corrected file.

   **To undo**, import the backup in the terminal, whichever way step d ran; `--file`
   reads the TML text as written, and it keeps `guid` at the root, so the import updates
   the object in place:

   ```bash
   PYTHONUTF8=1 TS_ORG={org.id} ts tml import --file "{dir}/backup-{guid}.tml" --policy ALL_OR_NONE --profile "{profile}"
   ```

   The corrected file keeps the object's `guid`, so the import updates the object in
   place. The `.diff` beside it shows the only lines that changed. Before importing, tell
   the user:
   - `validation_failures` and `rewrite_errors` are counts. Which objects they are is in
     report.md's "Corrected TML" cell (`validation failed: …`, `not written: …`) and in
     `findings.json` under `objects.<guid>.validation` and `objects.<guid>.rewrite_error`;
   - do not import a file whose validation failed: `VALIDATE_ONLY` rejected it, or could
     not check it;
   - an object whose rewrite was refused has no corrected TML; fix it in the UI;
   - a `review-by-hand` finding is left as it is in the corrected TML. The old rewrite
     did not map it exactly: a letter survived it (`MM`, `HH`, `yy`, the `m` of `%%m`, a
     literal `%` then `m`, or literal text such as `FY`), a lone `%` is left, or an `mm`
     follows an hour (`%H:mm`: minutes, which the rewrite made the month). The user
     decides what it should say. Its rating says whether it was wrong before the change
     too (Step 3).

**Rerun the scan until it is done.** A `--guid` rerun of the objects just fixed is a quick
check, but only a full run confirms the clean-up. Give every rerun its own `--out`
(`{dir}-recheck-1`, …): a run deletes the corrected TML files the previous run in that
directory listed, before writing its own. Done means all of:

- the run was a full one: the summary's `scope.full_run` is true (no `--guid`, and every
  type: no `--type`, or all six). A listed scan reads only the types asked for and says
  nothing about the others; `scope` records what each run was asked for, `scanned` what
  it read, and the report's header says plainly when a run is not proof;
- there is such a run for every Org that has BigQuery connections, since one run reads
  one Org;
- `complete` is true;
- `total` is 0;
- every `not_checkable` row has been checked by hand. These rows stay listed on every
  run, since the scan cannot read them: once each is checked (Step 5), record it as
  checked, for example in a `{dir}/not-checkable-checked.md` beside the report, and
  compare the next run's list with that record.

When `complete` is false, list every line of `gaps` and say that a total of 0 is not
proof. A run by a user who is not an administrator covers only the objects shared with
that user, so it is never complete.

When `complete` stays false only because ThoughtSpot cannot export some user objects
(every reason is a `skipped` row whose reason starts `export failed`, `gaps` is empty and
`unknown_warehouse` is 0), the scan cannot prove the clean-up is done. Check those
objects in the UI: open each and look for a `to_date` or `to_string` with a format. Report
them to the user as checked by hand, outside the scan's proof, not as part of it.

## Step 5 — Say what the scan does not cover

Tell the user, with the counts from the summary:

- **`not_checkable`**: format arguments that are not one string literal (a parameter, a
  column, an expression), on any warehouse, BigQuery or not. The scan cannot read the
  format. Check each by hand: the values a parameter or column can hold must be `%`
  formats. A checked row stays listed on the next run (Step 4).
- **`information_only`**: findings on a warehouse other than BigQuery, or an unknown one.
  No replacement is proposed and none counts toward `total`: what each format token means
  differs by warehouse (Databricks reads `mm` as minutes), and only BigQuery's old rewrite
  is known. `unknown_warehouse` counts the rows whose warehouse could not be read in full.
- **`skipped`**: objects the scan could not list or export, an object whose TML is not a
  type the scan reads, an object given by `--guid` whose type was not asked for, and
  Models whose Sets could not be listed. Each has a
  reason in `findings.json`. A `SET` row marked `set_listing` (in the report, type
  "Set listing") names the Model, not a Set: none of the Sets on that Model was scanned,
  so say so. A listed run does not put the types it was not asked for here: they are
  simply not read (Step 4).
- **`system_unreadable`**: ThoughtSpot's own system objects, such as the `TS: …` Models
  (author `system`), that the scan could not export, and a refused Set listing on one
  (kind `SET`, marked `set_listing`: none of the Sets on that object was scanned; say
  so). Most are refused (FORBIDDEN) even to an administrator; each row keeps its
  reason. They do not make `complete` false. That is an accepted cost, not proof they
  hold no format: system objects run on ThoughtSpot's own data, not on a BigQuery
  connection. One exception to watch: a
  sample Model such as `(Sample) Retail - Apparel` is also author `system` and can be
  edited in an Org where it exports; if one is listed here, say so, and check it in the
  UI if users may have changed it. Any other object the scan could not export is under
  `skipped`.
- **Hidden and auto-created objects** are not listed, so not scanned. On the SE demo
  cluster's Primary Org, listing hidden objects too added 6 Models and 86 Liveboards and
  took Answers from 481 to 26,500 or more; auto-created objects added 28 Liveboards
  (SpotIQ analyses). None of those checked held a date format the scan could read, but
  not every hidden Answer was checked (open item #6).
- **Table row-level-security rule expressions** are not read (BL-724). If a Table's RLS
  rule may use `to_date` or `to_string` with a format, check it in the UI.
- **A Liveboard visualization with no `id`** in its TML is not read.
- **SQL pass-through formulas** (`sql_*_op`) are not scanned: their format strings are
  raw warehouse SQL, which ThoughtSpot never translated.

## Known limitations

- **The BigQuery ratings rest on one upgrade incident**, not on a probe of our own: no
  BigQuery connection is available to us (open item OI-1).
- **A Liveboard visualization's link** is a deep link only when its TML gives a GUID;
  otherwise the row links to the Liveboard and names the visualization (OI-2).
- **Fixes are by hand.** Updating the cluster automatically, with a backup, a dry run and
  a rollback, is BL-720, to be built if a scan finds more than hand-fixing can handle.

---

## Changelog

| Version | Date | Summary |
|---|---|---|
| 1.0.0 | 2026-12-13 | Initial release |
