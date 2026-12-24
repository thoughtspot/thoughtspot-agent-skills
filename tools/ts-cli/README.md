# ThoughtSpot CLI (`ts`)

A lightweight Python CLI wrapping the ThoughtSpot REST API. Used at runtime by
Claude Code and Cortex Code CLI skills to authenticate, search metadata, and
export/import TML.

---

## Installation

```bash
pip install -e /path/to/thoughtspot-agent-skills/tools/ts-cli
```

After install, the `ts` command is available on your PATH.

---

## Authentication & profiles

The CLI resolves which profile to use in this order:

1. `--profile <name>` flag on the command
2. `TS_PROFILE` environment variable
3. First profile in `~/.claude/thoughtspot-profiles.json`

Profiles are created and managed by the `ts-profile-thoughtspot` skill (available
in both Claude Code and Cortex Code CLI). Credentials are stored in the OS
credential store (macOS Keychain, Windows Credential Manager, Linux Secret Service)
— never in the profile file itself.

Tokens are cached in `/tmp/ts_token_<slug>.txt` (permissions: `0600`) and reused
until they expire or `ts auth logout` is called.

**Network retries.** A dropped connection, read timeout or 502/503/504 is retried up to 3
times with backoff — except on a call that **creates** something (any `…/create`, and
`metadata/tml/import` / `tml/async/import`). Those are retried only when the request
provably never reached the server (connect timeout, refused connection). After an
ambiguous failure the server may already have done the work, so the command stops with
*"not retried … Check for what it created before re-running"* instead of risking a
duplicate (a retried `tml import --create-new` once left four identical Tables).

---

## Commands

### `ts profiles list`

List all configured ThoughtSpot profiles. Credentials are never shown.

```bash
ts profiles list
ts profiles list --snowflake
ts profiles list --tableau
ts profiles list --databricks
ts profiles list --dbt-cloud
ts profiles list --json
ts profiles list --snowflake --json
```

**Output (table):**

```
  my-staging            token         https://{your-instance}.thoughtspot.cloud
```

**Output (`--json`):** JSON array with credential fields stripped.

---

### `ts profiles add`

Add or replace a profile. Derives slug, env var name, and keychain commands.
The credential value is NEVER passed through this command.

```bash
ts profiles add \
  --platform thoughtspot \
  --name "My Staging" \
  --auth-type token \
  --field base_url=https://my.thoughtspot.cloud \
  --field username=admin@example.com
```

**Output:** JSON with `profile`, `slug`, `env_var`, `keychain_store_commands`, `zshenv_line`.

**Platforms:** `thoughtspot`, `snowflake`, `databricks`, `tableau`, `dbt-cloud`.
`dbt-cloud` profiles (`--auth-type token`) persist `dbt_url`/`account_id`/
`project_id`/`dbt_env_id`/`project_name` as plain fields — unlike the other
platforms, these aren't consumed by a `ts` command's own auth resolution;
`ts-convert-from-dbt` reads them directly so its Discovery API calls (Step 5,
Step 10.3) don't need these coordinates re-entered every session (ThoughtSpot's
own `dbt/search` response never echoes them back after connection creation):

```bash
ts profiles add \
  --platform dbt-cloud \
  --name "Sales" \
  --auth-type token \
  --field dbt_url=https://cloud.getdbt.com \
  --field account_id=12345 \
  --field project_id=67890
```

---

### `ts profiles update`

Update fields on an existing profile.

```bash
ts profiles update \
  --platform thoughtspot \
  --name "My Staging" \
  --field base_url=https://new.thoughtspot.cloud
```

---

### `ts profiles remove`

Remove a profile and report cleanup info.

```bash
ts profiles remove --platform snowflake --name "Partner AP"
```

**Output:** JSON with `removed` profile, `keychain_service`, `env_var_to_remove`.

---

### `ts profiles sync-env`

Report the `~/.zshenv` export line every configured profile needs. **Writes nothing** —
applying the lines to `~/.zshenv` is the caller's job (the profile skills read the file,
upsert each line and write it back). The summary previously read "Regenerate", which
invited callers to believe the file had been updated when it had not.

```bash
ts profiles sync-env
ts profiles sync-env --platform snowflake
```

**Output:** JSON with `lines` array — each entry has `platform`, `name`, `env_var`, `line`.

---

### `ts auth whoami`

Verify authentication and print the current user's details.

```bash
ts auth whoami
ts auth whoami --profile champ-staging
```

**Output:** JSON from `GET /api/rest/2.0/auth/session/user`

```json
{
  "id": "f6336c00-1b9f-4119-a2be-79747234e19d",
  "name": "user@example.com",
  "display_name": "example.user",
  "account_status": "ACTIVE",
  "privileges": ["ADMINISTRATION", "AUTHORING", "DEVELOPER", ...],
  ...
}
```

---

### `ts auth token`

Print the current bearer token. Useful for debugging or passing to other tools.

```bash
ts auth token
ts auth token --profile champ-staging
```

**Output:** The raw bearer token string (base64-encoded).

---

### `ts auth logout`

Clear the cached token so the next command triggers a fresh authentication.

```bash
ts auth logout
ts auth logout --profile champ-staging
```

**Output:**

```
Token cache cleared for profile 'champ-staging'.
```

---

### `ts metadata search`

Search ThoughtSpot metadata objects (auto-paginated by default).

```bash
ts metadata search [OPTIONS]
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--type`, `-t` | `LOGICAL_TABLE` | Object type: `LOGICAL_TABLE`, `LIVEBOARD`, `ANSWER` |
| `--subtype`, `-s` | (none) | Subtype filter within `LOGICAL_TABLE` (repeatable): `WORKSHEET`, `MODEL`, `ONE_TO_ONE_LOGICAL`, `USER_DEFINED`, `AGGR_WORKSHEET` |
| `--connection`, `-c` | (none) | Scope results to one connection by display name (client-side, case-insensitive match on `metadata_header.dataSourceName`). Objects not scoped to a connection (worksheets/models) are excluded when set. |
| `--name`, `-n` | (none) | Name filter using SQL LIKE syntax: `%` = any chars, `_` = one char |
| `--guid`, `-g` | (none) | Filter by GUID (exact match) |
| `--tag` | (none) | Filter by tag name or GUID (repeatable) |
| `--include-hidden` | false | Include hidden objects |
| `--include-incomplete` | false | Include incomplete objects |
| `--limit`, `-l` | (none — auto-paginate) | When set, returns a single page of at most this many results starting at `--offset` (legacy behavior). Omit to fetch the full result set. |
| `--offset` | 0 | Pagination offset (only meaningful together with `--limit`) |
| `--all` | false | Deprecated no-op — auto-pagination to the full result set is now the default whenever `--limit` is omitted. Kept only so existing callers don't break. |

**Examples:**

```bash
# All tables/worksheets/models (default type = LOGICAL_TABLE), full result set
ts metadata search

# Worksheets and models only
ts metadata search --subtype WORKSHEET

# Search by name
ts metadata search --subtype WORKSHEET --name "%sales%"

# Scope to a single connection (client-side dataSourceName filter)
ts metadata search --connection "Snowflake Prod"
ts metadata search --connection "Snowflake Prod" --name "%DIM%"

# Search liveboards, full result set (--all is accepted but no longer needed)
ts metadata search --type LIVEBOARD --all

# Find by GUID
ts metadata search --guid e61c7c4c-68a4-4174-b393-a0104ae3bd00

# Single page only (legacy behavior)
ts metadata search --type LIVEBOARD --limit 10
```

**Output:** JSON array from `POST /api/rest/2.0/metadata/search` — the full result set
unless `--limit` is given.

```json
[
  {
    "metadata_id": "e61c7c4c-68a4-4174-b393-a0104ae3bd00",
    "metadata_name": "Retail Sales WS",
    "metadata_type": "LOGICAL_TABLE",
    "metadata_header": {
      "id": "e61c7c4c-68a4-4174-b393-a0104ae3bd00",
      "name": "Retail Sales WS",
      "type": "WORKSHEET",
      "author": "64a0ea53-097d-4682-a34e-e7ad39c35506",
      "authorName": "user@example.com",
      "created": 1717202157272,
      "modified": 1717202210581,
      ...
    }
  }
]
```

---

### `ts metadata get <guid>`

Get details of a single metadata object by GUID.

```bash
ts metadata get e61c7c4c-68a4-4174-b393-a0104ae3bd00
ts metadata get e61c7c4c-68a4-4174-b393-a0104ae3bd00 --profile champ-staging
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--type`, `-t` | `LOGICAL_TABLE` | Object type to search within |

**Output:** Single metadata object (same structure as one element of `metadata search`).

---

### `ts metadata dependents <guid> [<guid> ...]`

List all objects that depend on the given source GUID(s). Wraps the v2
`metadata/search` endpoint with `include_dependent_objects=true,
dependent_object_version=V2`.

```bash
# Models / Liveboards / Answers / Sets / Feedback that reference this table
ts metadata dependents 32c062cb-9586-43ff-bc66-bceed7529caf

# Same shape, but for a Set/Cohort GUID — must use --type LOGICAL_COLUMN
ts metadata dependents 7f9179af-0a13-4d6f-9a87-2c8099a5c73d --type LOGICAL_COLUMN

# Get the unmodified v2 response (e.g. to read hasInaccessibleDependents)
ts metadata dependents abc-123 --raw
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--type`, `-t` | `LOGICAL_TABLE` | Source type: `LOGICAL_TABLE` (table/model/view) or `LOGICAL_COLUMN` (column or set/cohort GUID) |
| `--raw` | off | Emit the v2 response untouched instead of the flat normalized list |

**Output (default — flat, one row per dependent):**

```json
[
  {
    "source_guid": "32c062cb-9586-43ff-bc66-bceed7529caf",
    "guid": "e5c84be6-ebbc-4ef0-9522-e124f0d29827",
    "name": "TEST_DEPENDENCY_MANAGEMENT",
    "type": "LOGICAL_TABLE",
    "raw_bucket": "LOGICAL_TABLE",
    "author_id": "f6336c00-1b9f-4119-a2be-79747234e19d",
    "author_display_name": "example.user"
  },
  {
    "source_guid": "32c062cb-...",
    "guid": "62d8c5ef-9c92-4755-a691-9741322d8e2c",
    "name": "ADDRESS set, ZIPCODE, COMPANY_NAME, CITY",
    "type": "ANSWER",
    "raw_bucket": "QUESTION_ANSWER_BOOK",
    ...
  }
]
```

**Type mapping:**

| v2 bucket | Output type |
|---|---|
| `QUESTION_ANSWER_BOOK` | `ANSWER` |
| `PINBOARD_ANSWER_BOOK` | `LIVEBOARD` |
| `LOGICAL_TABLE` | `LOGICAL_TABLE` (caller distinguishes Model/View/Table via subtype) |
| `COHORT` | `SET` |
| `FEEDBACK` | `FEEDBACK` |

**Not covered by v2 dependents:** RLS rules (in source table TML), Alerts (via
Liveboard `--associated`), column aliases, column security TML. See the
`ts-dependency-manager` skill's `references/open-items.md` for the workarounds.

---

### `ts metadata report`

Audit one or more sources: walks dependents, probes TML for RLS rules, alerts, joins, column aliases, and Spotter AI surface area, classifies risk, and renders the result as JSON / text / markdown.

```bash
ts metadata report <source>... --profile <name> [--format json|text|md] [--fast] [--out FILE] [--depth N]
```

`<source>` accepts a 36-char GUID, `DB.SCHEMA.TABLE`, or `DB.SCHEMA.TABLE.COLUMN`. `--fast` skips TML probes (dependents walk only). Default format is `json`.

RLS rules and column security rules (CSR) are read from the source's **owning table** — for a column GUID, the table its metadata header's `owner` names. A whole-table source counts every rule on the table. A Model, or a column that belongs to a Model, cannot be checked this way (its rules live on base tables), so both rows report `checked: false`.

#### Verdict

`classification.aggregate` holds the verdict. The first row that fits wins:

| Tag | Recommendation | When |
|---|---|---|
| `STOP` | `BLOCKED_RESOLVE_RLS_FIRST` | An RLS rule or CSR covers the source |
| `UNVERIFIED` | `BLOCKED_VERIFY_SECURITY_FIRST` | The RLS or CSR check did not complete (below) |
| `UNVERIFIED` | `BLOCKED_VERIFY_DEPENDENTS_FIRST` | The dependents list is incomplete (below) |
| `UNVERIFIED` | `BLOCKED_VERIFY_DEPENDENTS_FIRST` | Another check of a column did not complete, and nothing found is `MEDIUM` or `HIGH` |
| `HIGH`, `MEDIUM`, `LOW` | `PLAN_REQUIRED_WITH_PER_VIZ_DECISIONS`, `PLAN_REQUIRED`, `REVIEW_RECOMMENDED` | The highest risk among the dependents and the finds (below) |
| `SAFE` | `SAFE_TO_DROP` | A column, with those checks complete, nothing found, a user shown to be an administrator, and a Table that no other Org has |

A user who is not shown to be an administrator gets `LOW` instead of `SAFE`. ThoughtSpot does not say what it hides from them. The report reads the user's privileges from ThoughtSpot, and a failed read counts as "not shown".

#### When a security check did not complete

One of these is enough:

- `--fast` was given.
- The source is a Model or a column of a Model. Its rules live on the base Tables.
- The TML of the source's Table did not come back, or the column security rules could not be read.
- The Table's joins could not be read, so the Tables to check are unknown.
- The TML of a Table joined to the source's Table, or of a Table under one of its Models, did not come back.

#### When the dependents list is incomplete

One of these is enough:

- ThoughtSpot's answer is not a list, or leaves out the source or a Model, View, Table or Set it was asked about. A Liveboard or Answer it leaves out is a warning only, since it may have been deleted.
- An object has 5000 dependents or more, feedback not counted. That is the most the report asks for.
- ThoughtSpot says it withheld dependents from this user.
- The walk ended at `--depth` (3 levels by default) with a Model, View, Table, SQL View or Set still to follow. Liveboards and Answers have no dependents, so they do not count.
- A request for dependents failed. It asks for up to 100 objects, and only those are missing. If ThoughtSpot does not answer at all, the walk stops there. A refused credential ends the command.
- The TML of a Model or View did not come back, or came back in the older Worksheet format.
- The dependents of a formula column or a SQL View could not be read.
- The SQL View scan failed or was partial. The hits it did find are kept.
- The column's name in the warehouse could not be read, so SQL Views were searched for its display name only.

#### Finds that are not dependents

These raise the verdict too:

- A join between Tables on the column is `HIGH`. The report reads the source Table's own joins, and those other Tables declare to it.
- A column of the same Table that takes its currency from the source column makes it at least `MEDIUM`.
- A SQL View whose text names the column is at least `MEDIUM`. The scan looks for the display name and the warehouse name (`db_column_name`), and ignores case. It is a text match, so check each one: `warnings[]` names up to 20, and the "SQL views" row's `matches` holds them all.
- Any other row with `found` above 0 is at least `LOW`. A custom action shown on every visualization counts only when it is also tied to a dependent.
- A whole Table is at least `LOW`, because SQL Views are not searched for it. Its joins with other Tables are listed as a reason.

#### What the report does not read

Check these by hand. A warning says so with a `LOW`, `MEDIUM` or `HIGH` verdict on a column:

- The formulas, filters and joins inside a View.
- Uses of a Model column that has another name than the source column. Aliases, filters, alerts, business terms and the like are matched on the source column's own name.
- Alerts that show the column without filtering on it.
- What is built on a matching SQL View, past its direct dependents.

A View, or a Model that renames the column, is itself a dependent, so none of these leads to `SAFE_TO_DROP`.

#### Other limits

- RLS on other Tables is read on the Tables joined to the source's Table, and on the Tables under its Models. A rule that reaches the column through more than one join, on a Table outside those, is not found. The "RLS rules" row says so in its `note`.
- "Sets / Cohorts" is `checked: false` unless the source is a Set, because ThoughtSpot does not list the Sets built on a Model. `ts sets inventory` lists them.
- "Sets / Cohorts", "Column-level sharing (ACLs)" and "Scheduled reports" are informational. They do not change the verdict.
- The report covers the Org the profile signs in to. When the source's Table is published, other Orgs can use it unseen, so nothing found is `LOW` instead of `SAFE`. A warning gives the number of those Orgs with any verdict, once the Table's details were read.
- One object that ThoughtSpot refuses makes it refuse the whole request (HTTP 400 or 404). When the refusal says which object does not exist, the report leaves that one out and asks for the rest. That takes at most one more request for each such object.
- When the refusal does not say which object it is about, the report asks again in halves, with up to 200 further requests. That is the limit for the Model export, the neighbouring Tables, the SQL Views and the schedules. The alert check can run twice, so its limit is 400. What is still unread after that counts as not checked.
- A Liveboard is taken as deleted, which is a warning only, when ThoughtSpot says so in one of two ways. Either code 10002 with a text that says it does not exist, or code 13003 with "Unable to find object corresponding to the guid" and its GUID. Code 10002 alone also covers other refusals.
- Alerts are read for 10 Liveboards at a time, one request after the other, because ThoughtSpot exports the objects under them too. On one cluster 10 Liveboards took 7.6 seconds.

Output schema: defined in code at `tools/ts-cli/ts_cli/report/schema.py` (the `DependentEntry` / `RiskTag` dataclasses).

---

### `ts metadata delete <guid> [<guid> ...]`

Delete one or more ThoughtSpot objects by GUID.

```bash
ts metadata delete abc-123
ts metadata delete abc-123 def-456 --type LIVEBOARD
ts metadata delete abc-123 stale-guid --ignore-missing
ts metadata delete abc-123 --profile se-thoughtspot
```

A batch delete is atomic — if any one GUID is already gone the whole call
fails and nothing is deleted. This command tries the batch first (one fast
call when every GUID is present) and, on failure, falls back to per-GUID
deletes so present objects are still removed, reporting a per-object outcome
map. Useful for teardown/cleanup where some GUIDs may already be gone.

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--type`, `-t` | `LOGICAL_TABLE` | Object type: `LOGICAL_TABLE`, `LIVEBOARD`, `ANSWER` |
| `--ignore-missing` | off | Treat already-gone GUIDs (`not_found`) as success instead of exiting non-zero. Genuine errors still exit non-zero. |

**Output:** `{"deleted": [...], "not_found": [...], "errors": {guid: msg}, "outcomes": {guid: "deleted"|"not_found"|"error: ..."}}`.
Exits non-zero if any GUID could not be deleted, unless the only failures are
`not_found` and `--ignore-missing` is set.

---

### `ts model dictionary`

A data dictionary for one or more Models: one row per column, with its role,
aggregation, data type, source table and column, formula, description, synonyms, AI
context, and whether it is indexed or hidden. The data type and warehouse column come
from the Table TMLs, because a Model column has no data type of its own: `--model`
exports the Tables with the Model, and with `--file`/`--dir` you include the Table
TMLs alongside it (a Model read alone gives every row with the type left blank).
A column on a SQL View is sourced from its `sql_output_column`, and its data type is
blank: SQL View TML carries none.

```bash
# Live: export the Model and its Tables, print JSON rows
ts model dictionary --model <model-guid> --profile myprofile

# Offline, from TML kept in git: one CSV for every Model in the directory
ts model dictionary --dir ./tml --format csv --out dictionary.csv

# One worksheet per Model (needs: pip install 'thoughtspot-cli[xlsx]')
ts model dictionary --model <g1> --model <g2> --format xlsx --out dictionary.xlsx
```

| Flag | Default | Description |
|---|---|---|
| `--model`, `-m` | none | Model GUID to export live with its Tables (repeatable). Needs a profile |
| `--file` / `--dir` | none | Model and Table TML files, offline. Not combined with `--model` |
| `--format`, `-f` | `json` | `json` (to stdout), `csv` (stdout or `--out`; a `Model` column lets several Models share one file), `xlsx` (needs `--out`) |
| `--out`, `-o` | none | Output file. Required for `xlsx` |

XLSX sheet titles are made valid and unique: Excel refuses a title longer than 31
characters or containing `[]:*?/\`, so `Sales: EU/UK` becomes `Sales_ EU_UK`, and a
repeated name gets ` (2)`.

### `ts model promote-formula`

Promote formulas from an Answer into a Model. Exports both TMLs, detects
duplicate formula names, maps column references, infers column_type
(MEASURE/ATTRIBUTE), and emits the merged Model TML ready for import.

```bash
ts model promote-formula --answer <answer-guid> --model <model-guid> --profile <name>

# Promote specific formulas only
ts model promote-formula -a <answer-guid> -m <model-guid> --formula "Profit Margin" --formula "YoY Growth"

# Overwrite duplicates instead of skipping
ts model promote-formula -a <answer-guid> -m <model-guid> --duplicates overwrite

# Include auto-generated formulas (excluded by default)
ts model promote-formula -a <answer-guid> -m <model-guid> --all --include-auto
```

**Output:** JSON with `added`, `skipped`, `overwritten`, `unresolved_refs`, `params_added`,
`deps_added`, and `merged_tml_yaml` (the full merged Model TML string ready for `ts tml import`).

| Flag | Default | Description |
|---|---|---|
| `--answer`, `-a` | required | Answer GUID — source of the formulas |
| `--model`, `-m` | required | Model GUID — target to merge formulas into |
| `--profile`, `-p` | first profile | Profile to use |
| `--formula` | all non-auto | Formula names to promote (repeatable). Omit for all. |
| `--all` | false | Promote all formulas (equivalent to omitting `--formula`) |
| `--duplicates`, `-d` | `skip` | `skip` or `overwrite` — what to do when a formula name already exists |
| `--include-auto` | false | Include auto-generated formulas (`was_auto_generated=true`) |
| `--include-params/--no-params` | true | Auto-include referenced parameters |
| `--include-deps/--no-deps` | true | Auto-include unselected formula dependencies |

---

### `ts tml export <guid> [<guid> ...]`

Export TML for one or more objects.

```bash
# Export a single object
ts tml export e61c7c4c-68a4-4174-b393-a0104ae3bd00

# Export with fully-qualified names (required for Snowflake Semantic View conversion)
ts tml export e61c7c4c-68a4-4174-b393-a0104ae3bd00 --fqn

# Export with associated objects (e.g. tables referenced by a worksheet)
ts tml export e61c7c4c-68a4-4174-b393-a0104ae3bd00 --fqn --associated

# Export multiple objects
ts tml export abc-123 def-456 --format JSON

# Export coaching feedback TML (nls_feedback) for a Model
ts tml export abc-123 --type FEEDBACK --parse

# Export with obj_id references (for repoint operations)
ts tml export abc-123 --include-obj-id --include-obj-id-ref --no-guid --parse

# Split the export into per-object files (the shape ts dbt-export /
# ts snowflake build-sv read with --model and --tables-dir)
ts tml export abc-123 --associated --split-dir ./export
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--fqn` | false | Include fully-qualified names in output |
| `--associated` | false | Export associated objects (e.g. tables for a model) |
| `--format`, `-f` | `YAML` | Output format: `YAML` or `JSON` |
| `--parse` | false | Parse each `edoc` string into a structured JSON object (see below) |
| `--type` | (none) | Metadata type for each export entry. Use `FEEDBACK` to export a Model's coaching feedback TML (nls_feedback). |
| `--include-obj-id` | false | Include `obj_id` on the exported object itself. |
| `--include-obj-id-ref` | false | Include `obj_id` on referenced objects (e.g. `model_tables` entries). |
| `--include-guid` / `--no-guid` | true | Include `guid` at document root. Use `--no-guid` to omit. |
| `--split-dir` | (none) | Write each parsed item to its own JSON file in this directory instead of returning one array. Implies `--parse`. |

**`--split-dir`** writes `model.json`, `table_<NAME>.json` per Table, and
`<type>_<guid>.json` for anything else — the layout `ts dbt-export
build`/`diff`/`sync` and `ts snowflake build-sv` read via `--model` and
`--tables-dir`. stdout becomes a small manifest (`{split_dir, written[]}`), so
a 40-table export no longer passes through a caller's context purely to be
re-emitted as files. Two Tables sharing a name (an Org can hold a raw source
table beside the dbt view) get distinct filenames rather than one silently
overwriting the other. An inaccessible item is skipped and the exit code is 1,
exactly as with `--parse`.

**Output (default):** JSON array from `POST /api/rest/2.0/metadata/tml/export`. Each element
contains `info` (metadata) and `edoc` (the raw TML string).

```json
[
  {
    "info": {
      "name": "Retail Sales WS",
      "id": "e61c7c4c-68a4-4174-b393-a0104ae3bd00",
      "type": "worksheet"
    },
    "edoc": "worksheet:\n  name: Retail Sales WS\n  ..."
  }
]
```

**Output (with `--parse`):** Each `edoc` is parsed from YAML into a structured object.
Non-printable characters are stripped automatically. The `edoc` field is replaced by
`type`, `guid`, and `tml`.

```json
[
  {
    "type": "model",
    "guid": "3b0de9da-8753-4def-b5a4-1be6b7f66991",
    "tml": {
      "guid": "3b0de9da-8753-4def-b5a4-1be6b7f66991",
      "model": {
        "name": "Retail Sales WS",
        "formulas": [...],
        "columns": [...]
      }
    },
    "info": {
      "name": "Retail Sales WS",
      "id": "3b0de9da-8753-4def-b5a4-1be6b7f66991",
      "type": "model"
    }
  }
]
```

Skills that use `--parse` replace the standard three-step parse boilerplate
(`json.loads` → strip non-printable → `yaml.safe_load`) with a single `json.loads`
on the CLI output.

**Note:** Using `--associated` on a model exports the model plus all referenced tables.
For example, `--fqn --associated` on a model with 3 tables returns 4 objects total.

**Note:** With `--parse`, an item with no `edoc` content — a FORBIDDEN (no view access) or
OBJECT_INVALID_STATE (broken object) export — is skipped rather than aborting the batch. A
warning naming the object and the reason (read from `info.status`, when present) is printed
to stderr; the item is omitted from the JSON array on stdout. Exit code is `1` if any item
was skipped, `0` otherwise — stdout always carries the successfully parsed items regardless.

---

### `ts tml import`

Import TML objects. An import that times out is **not** retried (it may have
succeeded server-side — see "Network retries" above); check for the objects before
re-running. Two input modes — mutually exclusive:

1. **`--file`/`--dir`** — reads raw TML text directly from one or more files.
   `--file` is repeatable; `--dir` imports every `.tml`/`.yaml`/`.yml`/`.json`
   file in a directory (non-recursive), in sorted-name order, after any
   explicit `--file` entries.
2. **stdin** (default when neither `--file` nor `--dir` is given) — a JSON
   array of TML strings (or a single JSON string). Unchanged from prior
   versions.

```bash
# Import a model from a file (ALL_OR_NONE — atomic, all succeed or nothing is created)
ts tml import --file model.tml --policy ALL_OR_NONE --profile champ-staging

# Import multiple files
ts tml import --file table1.tml --file table2.tml --policy PARTIAL

# Import every TML file in a directory
ts tml import --dir ./tml_out --policy PARTIAL

# Tableau-order directory import, base model only, then filtered by pattern
ts tml import --dir ./tml_out --order tableau --model-phase base --policy ALL_OR_NONE
ts tml import --dir ./tml_out --pattern '*.liveboard.tml' --policy PARTIAL --create-new

# Original stdin interface (unchanged)
echo '["table:\n  name: ..."]' | ts tml import --policy PARTIAL
cat tmls.json | ts tml import --policy ALL_OR_NONE --profile champ-staging
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--policy` | `PARTIAL` | Import policy, passed through to the API: `PARTIAL`, `ALL_OR_NONE`, `PARTIAL_OBJECT`, or `VALIDATE_ONLY` (dry-run server-side validation) |
| `--create-new / --no-create-new` | `--no-create-new` | Create new objects. Default updates existing objects only; pass `--create-new` for brand-new TML with no existing GUID |
| `--file` | none | Path to a raw TML file (repeatable). Mutually exclusive with piped stdin content |
| `--dir` | none | Import every `.tml`/`.yaml`/`.yml`/`.json` file in this directory (non-recursive). Mutually exclusive with piped stdin content |
| `--order` | `name` | File order for `--dir` (and `--file`) input: `name` (sorted-name order, unchanged) or `tableau` (type order table → sql_view → model → cohort → liveboard, by filename suffix; ties broken by name) |
| `--model-phase` | `all` | `all` (unchanged) or `base` — drops phased model files `*.phaseN.model.tml` for N ≥ 1, keeping bare `*.model.tml` and `*.phase0.model.tml` |
| `--pattern` | none | Glob(s) to filter `--dir` matches (repeatable), e.g. `--pattern '*.liveboard.tml'`. Only restricts files picked up by `--dir` — has no effect on explicit `--file` entries |

`--order`/`--model-phase`/`--pattern` apply only to the `--file`/`--dir` input mode — they have no effect on the stdin JSON-array interface.

**Input:** either `--file`/`--dir` (raw TML text per file) or, when neither is given, stdin as a JSON array of TML strings, e.g.:

```json
["table:\n  name: MY_TABLE\n  db: MY_DB\n  ..."]
```

Combining `--file`/`--dir` with piped stdin content is rejected as an ambiguous invocation — pick one input mode.

**Output:** JSON from `POST /api/rest/2.0/metadata/tml/import` containing
per-object status and GUIDs of created/updated objects.

**Exit status follows the per-item `status_code`, not the HTTP code** (the endpoint
answers 200 even when an item failed):

| Per-item `status_code` | Meaning | Exit |
|---|---|---|
| `OK` | created/updated | 0 |
| `WARNING` | created/updated, with a platform notice — printed on stderr as `Imported TML: N item(s) imported with status WARNING …` | 0 |
| anything else | not imported — printed on stderr as `Could not import TML: …` | 1 |

The routine `WARNING` is "columns with misconfigured suggestion settings" on a Model
whose columns carry no explicit index type; the object has landed (live-verified
2026-09-09 by re-export). Before that fix the CLI reported such an import as
"did not import" and exited 1.

---

### `ts tml lint`

Lint TML **locally** for the model invariants that ThoughtSpot's `VALIDATE_ONLY`
import policy does **not** catch — the ones it accepts silently and then mis-behaves on
(drops a formula, flips a measure to an attribute, breaks a join at query time) — plus a
few the server does reject but explains badly, so lint names the offending joins. No
ThoughtSpot connection needed; pure structural check. Run it before `ts tml import` to
fail loud.

Checks (mirrors `agents/shared/schemas/ts-model-conversion-invariants.md`):

| Rule | What it catches |
|---|---|
| guid placement | `guid:` nested inside `table:`/`model:` instead of at the document root |
| I1 | a `formulas[]` entry with no paired `columns[]` entry (`formula_id` == `id`) — silently dropped |
| I2 | an `aggregation:` under a `formulas[]` entry (only `columns[]` may carry it) |
| I4 | `model_tables[].id` != `name` — joins silently fail at query time |
| I5 | `aggregation: COUNT_DISTINCT` on a physical column, or on a formula column whose `expr` only wraps one (`[T::c]`, directly or through `[formula_X]` references that each only wrap the next) — silently flips MEASURE → ATTRIBUTE on a non-numeric column. A declared `ATTRIBUTE`, and an aggregate formula, are not flagged. `tools/validate/check_tml.py` runs the same check |
| I8 | a duplicate `column_id` across `columns[]` — hard import rejection ("columns should have unique column_id values") |
| I12 | a bare (unqualified) `column_id` on a single-table model — rejected at import |
| I13 | a `[formula_*]` reference (in `formulas[].expr`) or a `columns[].formula_id` matching no declared `formulas[].id` — hard import rejection (`error_code 14516`, `Search did not find "formula_X"`). Distinct from I9: I9 says use the id form, I13 says the id must exist |
| I14 | an ordered table pair joined more than once — the join path is ambiguous and the Model will not load; a role-played dimension needs its own aliased `model_tables` entry |
| I15 | a column-root key (`description`, `name`, `column_id`, `formula_id`, `data_panel_column_groups`) inside a `columns[]` entry's `properties:` — a Model import SILENTLY ignores unknown keys there, so the TML imports with status OK and the value is lost (BL-232). Contrast `synonyms`, which must stay under `properties:` |
| I16 | *(only when the Table TMLs are linted in the same batch)* a Model column `MEASURE`/`AGGREGATE` over a Table column that is not `AGGREGATE` — UI search works but AgentQL/SpotQL reads the Table's aggregation, so every aggregate query on a Metric View / Semantic View measure fails |
| I17 | a cycle that follows the join arrows (A → B → A; server error 13123), two arrow-following routes from one table to another (a diamond; 13124), or two joins on the same arrow declared from different tables (13124). Arrows run MANY → ONE, so `cardinality` sets them — a `ONE_TO_MANY` join points from `with:` back to the declaring table. The server's message ("Schema validation failed") names no join; lint names them. Two facts sharing a dimension loop only if direction is ignored, and are **not** flagged |
| I18 | a self-join — a table joined to itself, directly or through aliases (13125 / 14565). Unsupported in Models; flatten the hierarchy in the warehouse |
| I19 | a join `on:` naming a table that is neither of the join's two tables, or an alias name instead of the physical one — "Invalid srcTable or destTable in join expression" |
| I20 | a Model join with `cardinality: MANY_TO_MANY` — rejected at import (14528). Model a bridge table, joined `MANY_TO_ONE` from each side |
| I21 | *(only when the Table TMLs are linted in the same batch)* a `referencing_join` under an entry whose Table TML does not declare that join — it belongs under the table that does (14504, "Relationships do not exist") |
| I22 | *(only when the secured Table's TML is linted in the same batch)* an RLS rule whose join closes a directed cycle with the Model's joins — the Model imports, then queries under the rule fail with "Guid Mismatch" (one table, two roots). Drop one of the two joins, or point the Model at a copy of the table without the rule. Paths I22 cannot walk are printed to stderr as `I22 note:` lines, never findings |
| I23 | a Table column `MEASURE`/`AGGREGATE` without `is_pre_aggregated_measure: true` — on newer builds AgentQL plans it as an attribute and rejects `AGG()` with `COLUMNS_NOT_GROUPED_OR_AGGREGATED`. Checked on the Table alone |
| JOIN-KEY | *(opt-in, `--require-join-key`)* a join that does not equate the given column on both tables — e.g. a tenant key in a shared-schema warehouse, where a join without it can match rows across tenants. Not an invariant: ThoughtSpot imports such a Model |
| XREF | a model `model_tables`/`column_id`/join reference to a table or column that no batch TML generates — surfaces only when a table/sql_view TML is linted **alongside** the model (e.g. `--dir`); a lone model file skips it (no ground truth for what tables exist) |

```bash
# Lint a single file (model invariants only)
ts tml lint --file model.tml

# Lint every TML file in a directory — also runs the XREF cross-reference
# check, since tables + model are present together
ts tml lint --dir ./tml_out

# Tableau-order directory lint, base model only
ts tml lint --dir ./tml_out --order tableau --model-phase base

# Lint the same payload you would import (original stdin interface)
cat tmls.json | ts tml lint

# Gate an import on a clean lint
ts tml lint --file model.tml && ts tml import --file model.tml --policy ALL_OR_NONE
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--file` | none | Path to a raw TML file (repeatable). Mutually exclusive with piped stdin content |
| `--dir` | none | Lint every `.tml`/`.yaml`/`.yml`/`.json` file in this directory (non-recursive). Mutually exclusive with piped stdin content |
| `--order` | `name` | Same as `ts tml import --order`: `name` (default) or `tableau` (table → sql_view → model → cohort → liveboard) |
| `--model-phase` | `all` | Same as `ts tml import --model-phase`: `all` (default) or `base` (drop `*.phaseN.model.tml` for N ≥ 1) |
| `--pattern` | none | Same as `ts tml import --pattern`: glob(s) to filter `--dir` matches (repeatable) |
| `--require-join-key` | none | Opt-in JOIN-KEY rule: every Model join must carry `[A::KEY] = [B::KEY]` for this column (repeatable). A join that only references a Table TML join is checked against that Table TML when it is in the batch |
| `--exempt` | none | With `--require-join-key`: skip joins touching this table, by physical or alias name (repeatable) — shared reference tables that carry no tenant key. Alone it is a usage error (exit 2) |

`--order`/`--model-phase`/`--pattern` apply only to the `--file`/`--dir` input mode, matching `ts tml import`.

```bash
# Every join in a multi-tenant Model must also match on customer_id,
# except joins to the shared calendar and country tables
ts tml lint --dir ./tml --require-join-key customer_id --exempt CALENDAR --exempt COUNTRY
```

**Input:** the SAME input as `ts tml import` — either `--file`/`--dir` (raw TML text per file) or, when neither is given, stdin as a JSON string or array of TML strings.

For **answer / liveboard** TML, lint also flags a **chart tile with no axis encoding** — a
LINE/COLUMN/BAR/combo whose `chart.type` is set but which carries neither `chart.axis_configs`
nor a `custom_chart_config`. Such a tile imports cleanly yet renders blank (the
hand-authored-off-skill failure), flagged before it ever reaches ThoughtSpot. The converters'
`build-liveboard` emits the encoding for the cartesian, pie, pivot and KPI types, but not
yet for `SCATTER`, `BUBBLE`, `WATERFALL`, `PARETO`, `CANDLESTICK` or `WHISKER_SCATTER`: a
converted tile of one of those is flagged too (a Tableau circle mark becomes `SCATTER`). Of the new charts
library's types (`ADVANCED_*`), only the phase-1 cartesian ones are checked. The types added
since (`ADVANCED_SCATTER`, `ADVANCED_WATERFALL`, …) are not: none has been rendered, and an
`ADVANCED_*` tile with neither block is recorded as auto-resolving
(`agents/shared/schemas/thoughtspot-chart-types.md`, BL-449).

**Output:** JSON `{"clean": bool, "results": [{index, type, name, findings: [...]}]}`.
**Exit code** is `1` if any document has findings, else `0` — so it composes with `&&`.

---

### `ts tml verify-render <liveboard>`

Verify an imported Liveboard actually **renders**, not merely that it imported. A
hand-authored or subtly mis-bound answer can import cleanly (valid TML, resolvable column
names) yet fail at query time with `No data source found for the query` — the tile shows
blank/broken in the UI while `ts tml import` reported success. This calls
`metadata/liveboard/data` for the board; on failure it re-probes each tile so the
offending visualization is named, not just a board-level 500.

It also catches a **second** blank-board failure the data check alone misses: a chart tile
with **no axis encoding** (a LINE/COLUMN/BAR/combo with neither `chart.axis_configs` nor a
`custom_chart_config`) *loads data* — the board returns 200 — but draws blank. Those tiles
are reported in `blank_chart_tiles` and fail the gate too.

```bash
ts tml verify-render <liveboard-guid> --profile myprofile
ts tml verify-render <liveboard-guid> --profile myprofile --org 1417628299
```

| Flag | Default | Description |
|---|---|---|
| `liveboard` (arg) | required | GUID or name of the imported Liveboard |
| `--profile`, `-p` | first profile | Profile to use |
| `--org` | profile/env org | Org id or name the Liveboard lives in |
| `--strict-data` | off | Also fail when a tile is suspect (see below) |

It also lists **suspect tiles**: a tile that returns no rows, a single row of zeros, or one
all-NULL group. That is the shape of a query that could not combine two facts — a measure filter
on one fact with an attribute from another answers 0 with no error. A real zero is possible, so
this is advisory unless `--strict-data` is passed.

**Output:** JSON `{"ok", "board", "tiles_rendered", "error", "failing_tiles": [{visual, error}],
"blank_chart_tiles": [{visual, chart_type}], "suspect_tiles": [{visual, reason}]}`.
**Exit code** is `0` only if the board returns data **and** has no blank chart tiles, `1`
otherwise — so a conversion skill can gate its import step on it
(`ts tml import ... && ts tml verify-render <guid>`).

---

### `ts dependency mutate` / `backup` / `rollback` / `apply-change`

BL-083: codifies the `ts-dependency-manager` skill's safety-critical REMOVE/REPOINT
engine — TML backup (Step 7), the mutation transforms (Step 9), rollback (Step 11),
and the destructive drift→delete→fix→source→set orchestrator (Step 9,
`apply-change`) — out of inline SKILL.md pseudocode into deterministic, tested Python.
Pure logic lives in `ts_cli/dependency/mutate.py` (`apply_remove`/`apply_repoint` +
`remove_columns_from_*`/`repoint_*`), `ts_cli/dependency/backup.py`
(filename/ordering/manifest), and `ts_cli/dependency/apply.py`
(drift/obj_id/outcome-matrix/verify/ordering/set-guard/chart-role decisions); this
command group is the I/O shell.

#### `ts dependency mutate`

PURE transform — no network. Applies a REMOVE or REPOINT mutation to one parsed TML
document.

```bash
ts dependency mutate --operation remove --file answer.json --remove-columns "Revenue,Cost"

ts tml export abc-123 --fqn --parse | jq '.[0]' \
  | ts dependency mutate --operation repoint \
      --source-guid abc-123 --target-guid def-456 --target-name "New Model" \
      --column-gap "Legacy Col"
```

**Input:** one TML doc from `--file` or stdin — either a bare TML body (`{"answer":
{...}}`, `{"model": {...}}`, ...) or a `ts tml export --parse` item
(`{"type": ..., "guid": ..., "tml": {...}, "info": {...}}`, auto-unwrapped).

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--operation` | — | `remove` or `repoint` (required) |
| `--file` | stdin | Path to a JSON TML doc |
| `--remove-columns` | — | Comma-separated column names (required for `remove`) |
| `--source-guid` | — | Source object GUID (fqn match / liveboard viz scoping) |
| `--target-guid` | — | Target object GUID (required for `repoint`) |
| `--target-name` | — | Target object display name (required for `repoint`) |
| `--column-gap` | — | Comma-separated columns present on the source but absent on the target — stripped from the repointed object same as `remove` |
| `--source-obj-id` / `--target-obj-id` | — | obj_id references, preferred over guid/fqn matching when present (avoids VERSION_CONFLICT / error 14009) |
| `--viz-decision` | — | Repeatable `viz_id=convert\|remove` — per-visualization decision for a liveboard `remove` where the viz's chart uses the removed column. Default for any viz not listed: `convert` |

**Output:** the mutated TML doc as JSON to stdout; brief diagnostics to stderr. The
result still needs to be serialized to YAML and imported via `ts tml import` — that
wiring is the calling skill's job.

#### `ts dependency backup`

Back up TML for a source object and its fix/delete dependents before a mutation run
(SKILL.md Step 7). Reads a plan JSON on stdin:

```bash
echo '{
  "operation": "REMOVE",
  "source": {"guid": "abc-123", "type": "MODEL", "name": "Orders Model"},
  "fix":    [{"guid": "def-456", "type": "ANSWER", "name": "Revenue by Region"}],
  "delete": [{"guid": "ghi-789", "type": "LIVEBOARD", "name": "Old LB"}],
  "out_dir": "/tmp"
}' | ts dependency backup --profile prod
```

Exports every object's TML the same way `ts tml export --parse` does. **All exports
are collected in memory first** — files are written only if every export succeeds.
If ANY export fails, the command aborts non-zero with a clear message and writes
NOTHING (no partial backup directory).

Add `"source_deleted": true` when the operation deletes the source itself rather than
modifying it (a cascade delete of a Table, Model or View). Its manifest entry then
carries `intent: "DELETE"`, so `rollback` re-creates it under a new GUID instead of
updating it in place at a GUID that no longer exists. Defaults to `false`.

**Output:** the `manifest.json` contents as JSON to stdout (also written to
`{out_dir}/ts_dep_backup_<timestamp>/manifest.json`, alongside one
`{type}_{guid}_{name}.json` file per backed-up object). Backup dir path + counts go
to stderr. The manifest records `base_url` and `org` (the profile's configured Org, "" for
the default), and each object entry its server `modified` time read **before** it was
exported (null when that lookup failed) — `cascade-delete` compares it to detect a stale
backup.

#### `ts dependency rollback`

Restore from a `ts dependency backup` directory (SKILL.md Step 11).

```bash
ts dependency rollback --backup-dir /tmp/ts_dep_backup_20260704_120000 --profile prod
ts dependency rollback --backup-dir /tmp/ts_dep_backup_20260704_120000 --only deletes
```

Restores roots first: each entry after every entry its TML references, then by type
(Tables and SQL Views, Models, Views, Sets, Answers, Liveboards). Refuses a backup
taken on another cluster or Org, or one that does not record its cluster. A DELETE entry
whose original object still exists (a partial delete's survivor) is skipped, never
re-created; it is listed under `skipped` with a `restore_later` command (and flagged
if it changed since the backup), because a delete still running may yet remove it. If
that check cannot run, nothing is restored. A manifest from before the Org was recorded
is checked on its cluster only. Do not re-run it after a partial restore: it would create a
second copy of every deleted object it already restored. An entry with
`intent == "DELETE"` is re-imported with `create_new=True` and its `guid:` stripped
(the object no longer exists at that GUID, so ThoughtSpot assigns a new one); every
other entry is updated in place at its original GUID. Each restored delete's new GUID
is substituted into the TML of every entry restored after it, so a restored Answer
binds to the restored Model rather than to the deleted original.

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--backup-dir` | — | Backup directory containing `manifest.json` (required) |
| `--guid` | all | Restrict rollback to these GUID(s) (repeatable) |
| `--only` | `all` | `updates` \| `deletes` \| `all` |

**Output:** `{"succeeded": [...], "failed": [...], "new_guids": {old_guid: new_guid},
"skipped": [...]}` to stdout. `new_guids` lets the caller surface a GUID-remap table for any restored
delete — objects outside the backup that referenced the ORIGINAL guid remain broken
and need manual reattachment. Per-object progress goes to stderr. **Exits 1 when any
entry is in `failed`** (the JSON is still printed), so a partial restore never reads as
success.

#### `ts dependency apply-change`

The destructive orchestrator (SKILL.md Step 9). Reads a plan JSON on stdin and runs
the whole change end-to-end: **deletes → dependent fixes → source → set deletes**,
with a per-object drift check, obj_id-first repointing, and post-import verification
(open-item #15: TS can return `ERROR` while the change actually applied). A prior
`ts dependency backup` is **required** — pass its directory as `backup_dir`.

```bash
echo '{
  "operation": "REMOVE",
  "backup_dir": "/tmp/ts_dep_backup_20260708_120000",
  "source": {"guid": "abc-123", "type": "MODEL", "name": "Orders Model", "modified_at": 1714123456000},
  "columns_to_remove": ["Legacy Region"],
  "fix":    [{"guid": "def-456", "type": "ANSWER", "name": "Rev by Region", "modified_at": 1714100000000}],
  "delete": [{"guid": "ghi-789", "type": "ANSWER", "name": "Old Answer", "modified_at": 1714000000000}],
  "sets":   []
}' | ts dependency apply-change --profile prod
```

**Execution order — source LAST.** TS error 14544 ("Deleted columns have dependents")
rejects the source column removal while any dependent still references it, so
dependents are fixed first and the source last (SKILL.md overview). This corrects the
order the SKILL's Step 9 *section bodies* previously used (source-first).

**Per-object drift check.** Each object's `metadata_header.modified` is re-queried and
compared to the plan's `modified_at` snapshot; a moved (or unqueryable) object is
skipped — except the **source**, whose drift is a hard stop that aborts the whole run
(exit 1) before anything is changed.

**Plan fields:** `operation` (`REMOVE`/`REPOINT`), `backup_dir` (required),
`source`, `columns_to_remove` (REMOVE), `target`+`column_gap`+`source_obj_id`
(REPOINT), `fix[]` (each may carry `action`=`REMOVE_CHART`, per-viz `viz_decisions`,
or inline `tml` — required for FEEDBACK, which can't be exported standalone), `delete[]`,
`sets[]` (deleted only if every consumer fix succeeded).

**Output:** a results JSON to stdout
(`{"operation","source","succeeded","failed","deleted","skipped"}` — the data behind
the Step 10 Change Report). Per-object progress goes to stderr. Exits non-zero only on
source drift.

#### `ts dependency cascade-preview` / `cascade-delete`

Delete one object **and everything that depends on it** in a single server-side cascade
(ts-dependency-manager mode D). Wraps ThoughtSpot's own
`POST /callosum/v1/dependency/delete-with-dependents`, which has no v2 equivalent; it
takes the normal `ts` login, a form body, and is **administrators only** — the server
refuses even the dry run to anyone without the `ADMINISTRATION` privilege, and both
commands check that first.

```bash
# Dry run — changes nothing. REF is a GUID or a name.
ts dependency cascade-preview "Orders Model" --profile prod                 # whole object
ts dependency cascade-preview "Orders Model" --column "Region" --profile prod   # one column
ts dependency cascade-preview <column-guid> --type LOGICAL_COLUMN --profile prod

# Back up everything the preview lists (plan built from the preview JSON:
# source = backup_source, source_deleted = source_deleted, delete = objects), then
# pass this plan on stdin — build it with json.dumps, not by pasting names into a shell string:
#   {"guid": <source.guid>, "type": <source.type>, "backup_dir": "...", "confirm": "DELETE"}
ts dependency cascade-delete --profile prod < plan.json
```

**`cascade-preview` output:** `{"status": "PREVIEW" | "BLOCKED", "source": {guid, type},
"objects": [{guid, name, type, author, org, ...}], "counts", "total", "owned_by_others",
"author_unknown", "source_deleted", "backup_source", "attached", "csv"}`. `objects` is
every object the server's answer names besides the source — each `dependents` key's list
and every CSV row — unioned with the preview of every Table, Model and View it lists,
because whether one preview holds the full closure is unproven. An answer entry with no
GUID is refused, not dropped. Each preview waits up to 900 s (large objects took
250–300 s live) and is never retried. `attached` lists the reusable Sets on every Table, Model
and View the delete removes, and the Spotter feedback on every Model among them (only
Models carry it; a Table's or View's 14531 and a SQL View's 13006 answer read as none): the server deletes them
without listing them in the preview or the delete's answer, so any entry (or a lookup
that failed) makes the status `BLOCKED`, exit 1. `source_deleted`
is true for a Table/Model/View and false for a column (its owner is modified).
`backup_source` is the object to use as the backup's `source`. The GUID's type is
checked first (the server itself previews a Table's GUID sent as `LOGICAL_COLUMN`). A
ThoughtSpot rule that blocks the delete gives `{"status": "REFUSED", "details"}`, exit 1;
a cluster with the API switched off (`404 API_NOT_ALLOWED`) gives `NOT_AVAILABLE`. A
cascade that reaches an object type this command does not handle (a Set listed by a
column delete, an uploaded table) exits 1 with a message.

**`cascade-delete` sends nothing** unless: the caller is an administrator; the plan
names ONE GUID and `confirm` is exactly `"DELETE"`; the backup came from this cluster and
Org, its source is `backup_source`, and every backup file is readable (else `BAD_BACKUP`);
no Set or feedback would be removed unlisted, and nothing in scope is published into
other Orgs, whose Sets the check cannot see (else `BLOCKED`); every object is visible to
v2 search (else `NOT_VISIBLE`); each backed-up object's server `modified` time still
equals the one `ts dependency backup` recorded before exporting it (else `STALE_BACKUP`);
and a fresh preview, widened the same way, lists exactly the objects backed up for
deletion (else `RECHECK_MISMATCH`). The delete is sent **once and never retried** after
it may have reached the server (a 401 is re-sent once with a fresh token — the server
rejected it before doing any work). What it did is decided by checking which
objects still exist (v2 `metadata/search`) — the preview cannot tell, because it answers
the same for a deleted object as for a live one with no dependents.

**Output `status`:** `APPLIED`, `PARTIAL` (with `deleted` and `still_present`),
`NOT_APPLIED` (with `server_response`; only for a definite error — a 4xx other than 408,
or ThoughtSpot's own JSON 500), `UNKNOWN` (a timeout, a 408, a gateway or proxy error, or
a 200, with nothing gone yet — the server may still be working; do not re-send),
`REFUSED` (only once existence checks confirm nothing went), or one of the refusals
above. A failed preview of an object the source's preview listed reports `REFUSED` or
`PREVIEW_FAILED` with `while_previewing` naming it. `deleted_without_backup` names any object the server's answer
lists that the backup does not hold; `rollback` is the command to undo it. Exit 0 only
for `APPLIED` on an HTTP 200 whose answer was readable and with every deleted object
backed up. `dependency/purge` is deliberately not wrapped (unbounded scope).

---

### `ts connections list`

List all available data connections. Results are auto-paginated — all connections
are returned regardless of how many exist on the instance. **Lists every warehouse type
by default** (Snowflake, Databricks, BigQuery, …); pass `--type` to filter to one.

```bash
ts connections list                      # ALL types
ts connections list --type DATABRICKS    # filter to one type
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--type`, `-t` | _(none — all types)_ | Optional data warehouse type filter (e.g. `SNOWFLAKE`, `DATABRICKS`) |

> **Org scope:** connections (and metadata) are org-scoped. To operate in a non-default
> org, set `TS_ORG=<org_id>` (integer org id) — the CLI mints an org-scoped token
> (`org_id` on `auth/token/full`) with an org-keyed token cache. Without it, calls run in
> your default org.

**Output:** JSON array of connection objects.

```json
[
  {
    "id": "1f428ed0-c672-435d-a7e1-b4781e5f492c",
    "name": "thoughtspot_partner",
    "description": "",
    "data_warehouse_type": "SNOWFLAKE"
  }
]
```

---

### `ts connections create`

Create a Snowflake data connection using **key-pair** authentication (no tables).
Register tables afterwards with `ts tables create`, referencing the connection by name.

```bash
ts connections create \
  --name APJ_SKILLS \
  --account myorg-myaccount \
  --user SVC_USER \
  --role SE_ROLE \
  --warehouse DEMO_WH \
  --database AGENT_SKILLS \
  --private-key-path ~/.ssh/snowflake_private_key.p8
```

**Options:**

| Flag | Required | Description |
|---|---|---|
| `--name` | yes | Unique name for the new connection |
| `--account` | yes | Snowflake account identifier (e.g. `myorg-myaccount` or `account.region`) |
| `--user` | yes | Snowflake username |
| `--role` | yes | Snowflake role (must see the target database/schema) |
| `--warehouse` | yes | Snowflake warehouse |
| `--private-key-path` | yes | Path to the unencrypted PKCS#8 private key (`.p8`) |
| `--database` | no | Default database |
| `--description` | no | Connection description |
| `--profile`, `-p` | no | Profile to use |

Sends `POST /api/rest/2.0/connection/create` with `authenticationType=KEY_PAIR`,
`validate=false`, and an empty `externalDatabases`. The private key is read from
the file path and placed under the `private_key` configuration attribute — its
value is never printed or logged. The matching public key must be registered on
the Snowflake user (`DESC USER` shows `RSA_PUBLIC_KEY`). Requires `DATAMANAGEMENT`
or `ADMINISTRATION` (`CAN_CREATE_OR_EDIT_CONNECTIONS` under RBAC).

**Output:** JSON `{id, name, data_warehouse_type}` of the created connection.

> **Key-pair only.** This command creates Snowflake connections via key-pair auth.
> Password/OAuth and other warehouse types (e.g. Databricks) are not supported here.

---

### `ts connections get <connection-id>`

Fetch full connection details including the database/schema/table/column hierarchy.

```bash
ts connections get 1f428ed0-c672-435d-a7e1-b4781e5f492c
```

**Output:** JSON in the legacy `dataWarehouseInfo.databases` shape, adapted from
`POST /api/rest/2.0/connection/search` (the v2 endpoint).

> **Note:** This command now uses the v2 `connection/search` endpoint — the v1
> `/tspublic/v1/connection/fetchConnection` endpoint was removed on newer
> ThoughtSpot Cloud builds (returns 404). Requires the
> `CAN_CREATE_OR_EDIT_CONNECTIONS` privilege. The database/table/column hierarchy
> is only populated for connections that authenticate with a stored
> `SERVICE_ACCOUNT`; OAuth/PKCE/per-user connections return an empty hierarchy
> (use `ts metadata search` to find already-registered tables instead).

---

### `ts connections add-tables <connection-id>`

Add or update tables in a connection without removing existing tables.

```bash
echo '[{"db":"MY_DB","schema":"MY_SCHEMA","table":"MY_TABLE","type":"TABLE","columns":[{"name":"ID","type":"NUMBER"},{"name":"NAME","type":"VARCHAR"}]}]' \
  | ts connections add-tables 1f428ed0-c672-435d-a7e1-b4781e5f492c
```

**Input (stdin):** JSON array of table descriptors:

```json
[
  {
    "db": "MY_DATABASE",
    "schema": "MY_SCHEMA",
    "table": "MY_TABLE",
    "type": "TABLE",
    "columns": [
      {"name": "COL1", "type": "VARCHAR"},
      {"name": "COL2", "type": "NUMBER"}
    ]
  }
]
```

**Options:**

| Flag | Description |
|---|---|
| `--auth-type` | Connection authentication type (e.g. `SERVICE_ACCOUNT`, `KEY_PAIR`, `OAUTH`). Auto-detected from the connection when possible; use this flag to override or when auto-detection fails. |

**How it works:**

1. Fetches the current connection state via v2 `connection/search`
2. Merges the new tables in — existing tables and columns are preserved
3. New columns are appended to existing tables; existing columns are left unchanged
4. Includes `authenticationType` in the update payload (auto-detected or via `--auth-type`)
5. Posts the merged result to `POST /api/rest/2.0/connections/{id}/update`

**Output:** JSON response from the update call.

> **Note:** The v2 update endpoint defaults to `SERVICE_ACCOUNT` if
> `authenticationType` is omitted — silently breaking non-SERVICE_ACCOUNT
> connections (e.g. KEY_PAIR, OAUTH). Pass `--auth-type` explicitly if
> auto-detection does not work for your connection. Requires
> `CAN_CREATE_OR_EDIT_CONNECTIONS` privilege.

---

### `ts tables create`

Create ThoughtSpot logical table objects from a JSON spec.

```bash
cat tables.json | ts tables create --profile my-profile
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Profile to use |
| `--retries`, `-r` | 3 | Max retries per table on transient JDBC errors |
| `--retry-delay` | 5.0 | Seconds between retries |

**Input (stdin):** JSON array of table descriptors:

```json
[
  {
    "name": "FACT_SALES",
    "db": "ANALYTICS",
    "schema": "PUBLIC",
    "db_table": "FACT_SALES",
    "connection_name": "APJ_BIRD",
    "columns": [
      {"name": "SALE_ID",   "data_type": "INT64",   "column_type": "ATTRIBUTE"},
      {"name": "AMOUNT",    "data_type": "DOUBLE",  "column_type": "MEASURE"},
      {"name": "SALE_DATE", "data_type": "DATE",    "column_type": "ATTRIBUTE"},
      {"name": "REGION",    "data_type": "VARCHAR", "column_type": "ATTRIBUTE"}
    ]
  }
]
```

**Field notes:**
- `connection_name` — the ThoughtSpot connection display name (string), not a GUID
- `data_type` — one of: `INT64`, `DOUBLE`, `VARCHAR`, `DATE`, `DATE_TIME`, `BOOL`.
  `BOOLEAN` is accepted too and normalized to `BOOL` — the live import API rejects
  `BOOLEAN` with `"Data type BOOLEAN is not valid for column ..."` (verified 2026-07-10)
- `column_type` — `ATTRIBUTE` (default) or `MEASURE` (adds `aggregation: SUM`)

**Output:** JSON object mapping table name → GUID for all successfully created tables.
Tables that failed after all retries are included with `null` as the GUID.

```json
{"FACT_SALES": "b1e360c4-d571-490f-bae2-e8dc7443c9fa"}
```

**How it works:**
1. Tables are imported in batches of up to 50 per API call (`PARTIAL` policy)
2. Tables that fail with transient JDBC errors are retried individually
3. GUIDs are resolved from the import response, falling back to a connection-scoped
   metadata search (`metadata_header.dataSourceName == connection_name`) when absent
4. Specs with `rls_rules` are handled in two passes: pass 1 creates the table without
   RLS; pass 2 re-imports with RLS rules + GUID (self-referencing rules can't resolve
   before the table exists)

---

### `ts agentql generate-sql` / `ts agentql fetch-data`

Run AgentQL (Semantic SQL) against a ThoughtSpot Model. The caller supplies the AgentQL
statement and the Model's GUID — these commands do **not** do natural-language → AgentQL.

- `generate-sql` validates the statement and returns the warehouse SQL it compiles to
  (does not execute).
- `fetch-data` executes the statement and returns result rows.

```bash
ts agentql generate-sql '<AgentQL>' --model <model-guid> --profile <name>
ts agentql fetch-data   '<AgentQL>' --model <model-guid> --profile <name>
```

**Example:**

```bash
ts agentql fetch-data \
  'SELECT "Product Category", SUM("Amount") AS total_amount
   FROM "Dunder Mifflin Sales & Inventory" AS "t1" GROUP BY "Product Category"' \
  --model 4da3a07f-fe29-4d20-8758-260eb1315071 --profile champ-staging
```

**Output (JSON to stdout):**

- `generate-sql` → `{status, executable_sql, errors}`
- `fetch-data` → `{status, columns, rows, errors}`

`columns` are `{index, type}` — AgentQL returns per-query column GUIDs (not stable names),
so the SELECT ordinal is the usable identifier. A query that is rejected or fails to
execute returns a non-`SUCCESS` `status` with a populated `errors[]` (and exit code 0) —
these are structured query errors, not transport failures.

> **AgentQL requires an external cloud data warehouse.** The endpoints only support Models
> backed by an external CDW (Snowflake, Databricks, BigQuery, …). A Model over Falcon /
> imported / system data (`DEFAULT` datasource) returns
> `"This API only supports external cloud data warehouses"`.

---

### `ts agentql classify-columns`

Classify ThoughtSpot columns/formula expressions as attribute vs. measure vs.
aggregate-formula-measure — the decision that drives `SUM`-vs-`AGG` in AgentQL and the
MEASURE/ATTRIBUTE + aggregation inference when promoting Answer formulas to a Model.
Codifies BL-087: this was previously two DIFFERENT, drifted keyword lists duplicated
between `ts-object-model-agentql-query` and `ts-object-answer-promote`; both skills now
call through this one command.

Two mutually-exclusive input modes:

| Mode | Flag | What it does | ThoughtSpot connection |
|---|---|---|---|
| Model | `--model <guid>` | Exports the Model's TML and classifies every `model.columns[]` entry | Yes — uses `--profile` |
| Expressions | `--exprs-file <path>` (or stdin) | Classifies a bare JSON array of `{"name", "expr"}` objects not yet attached to a Model column (e.g. Answer formulas being promoted) | No |

```bash
ts agentql classify-columns --model <model-guid> --profile <name>
ts agentql classify-columns --exprs-file formulas_to_add.json
echo '[{"name": "Profit Margin", "expr": "[Revenue] - [Cost]"}]' | ts agentql classify-columns
```

**Output (JSON to stdout):**

- `--model` mode → array of `{name, column_type, kind, needs_agg, aggregation, wrapper}`
  — one entry per `model.columns[]` entry. `wrapper` is the directly-actionable output —
  the AgentQL function to wrap the column reference in (`None` for attributes). `kind` is
  `"attribute"`, `"raw_measure"`, `"aggregate_measure"`, or `"semiadditive_measure"`:
  - `"aggregate_measure"` (equivalently `needs_agg: true`, `wrapper: "AGG"`) — wrap in
    `AGG(...)`; a real aggregate errors `NESTED_AGGREGATE_NOT_SUPPORTED`.
  - `"semiadditive_measure"` (`wrapper: "SUM"`) — an aggregate-formula whose **outermost**
    call is `last_value`/`first_value` (the `last_value(sum(col), query_groups(), {date})`
    snapshot form). Inverts the rule: wrap in `SUM(...)`; `AGG(...)` errors
    `NON_CONVERTIBLE_FUNCTION`. `sum(last_value(...))` (additive outer op) is NOT this — it
    stays `aggregate_measure`.
  - `"raw_measure"` (`wrapper: "SUM"`) — a real aggregate (`aggregation` names which —
    `SUM`/`AVG`/…).
  - `"attribute"` — group by it.
- `--exprs-file`/stdin mode → array of `{name, column_type, aggregation, is_aggregate}` —
  `column_type` is `MEASURE` iff the expression contains a call to an aggregate function
  (`sum`, `count`, `group_aggregate`, `last_value`, …), else `ATTRIBUTE`; `aggregation` is
  what a MEASURE formula column should declare (`spotql_ops.formula_aggregation`), `null`
  for an ATTRIBUTE. ThoughtSpot applies a formula column's `aggregation` to a per-row
  formula and to a bare `group_aggregate` / `group_*` / `last_value` / `first_value` (and
  their `*_in_period` spellings), and ignores it on any other aggregate formula: so `SUM`
  for those, and for a bare window the re-aggregation its inner aggregate implies
  (`group_aggregate ( average ( … ) , … )` → `AVERAGE`; MIN, MAX; sum or count → `SUM`; a
  non-additive inner aggregate → `AVERAGE`).

Diagnostic counts go to stderr. The canonical aggregate-function list lives in
`ts_cli.spotql_ops.AGGREGATE_FUNCS` — a single source of truth, not duplicated in either
skill's SKILL.md.

---

### `ts spotter answer`

Ask Spotter (ThoughtSpot AI) a single natural-language question over a Model and return
its answer — crucially the **search tokens** Spotter chose. Wraps the V2 endpoint
`POST /api/rest/2.0/ai/answer/create` (`singleAnswer`, Beta / 10.4.0.cl+). This is the
"Spotter last-mile" the conversion skills use: after a model is built, a measure that
could not be translated deterministically is phrased in plain English, handed to Spotter,
and the returned tokens are shown to a human to verify against the source numbers before
being flagged or adopted.

```bash
ts spotter answer "total sales by region last quarter" --model <model-guid> --profile <name>
ts spotter answer "count of distinct customers this year" -m <model-guid>
```

**Output (JSON to stdout):** `{status, message_type, visualization_type,
session_identifier, generation_number, tokens, display_tokens, errors}`.

- `tokens` / `display_tokens` — the ThoughtSpot Search expression Spotter produced (the
  field the last-mile workflow inspects). `display_tokens` is the human-friendly form.
- `status` is `SUCCESS` when an answer was returned, else an error code with a populated
  `errors[]`: `FORBIDDEN` (missing `CAN_USE_SPOTTER` privilege or no view access to the
  Model), `UNAUTHORIZED` (bad/expired token), or `SPOTTER_ERROR` (Spotter could not answer,
  or is not enabled on the cluster).

Requires `CAN_USE_SPOTTER` and view access to the target Model, and Spotter enabled on the
cluster. Diagnostics go to stderr; the JSON goes to stdout.

---

### `ts orgs search`

List/search orgs (auto-paginated by default).

```bash
ts orgs search --profile <name> [--status ACTIVE] [--name "%pattern%"] [--limit <n>]
```

Omit `--limit` to fetch the full result set (default). Pass `--limit` for the legacy
single-page behavior (starting at offset 0).

---

### `ts users search`

List/search users (by name or email; auto-paginated by default).

```bash
ts users search --profile <name> [--name "%pattern%"] [--org <org> ...] [--account-status ACTIVE] [--limit <n>]
```

Omit `--limit` to fetch the full result set (default). Pass `--limit` for the legacy
single-page behavior.

---

### `ts users groups`

List/search user groups (auto-paginated by default).

```bash
ts users groups --profile <name> [--name "%pattern%"] [--org <org> ...] [--include-users] [--limit <n>]
```

Omit `--limit` to fetch the full result set (default). Pass `--limit` for the legacy
single-page behavior.

---

### `ts variables search`

Show template variables and their assigned values (e.g. `ts_user_timezone`; auto-paginated).

```bash
ts variables search [<variable>] --profile <name>      # omit <variable> for all
```

Always returns the full result set across all pages (same pattern as `ts connections list`).

---

### `ts variables set`

Assign a variable value at org and/or user scope (used by `ts-variable-timezone`).

```bash
ts variables set <variable> <value> --profile <name> --org <org> [--org ...] [--user <username> ...]
# e.g. ts variables set ts_user_timezone "Australia/Sydney" --profile prod --org Primary
```

Uses the per-identifier endpoint `POST /api/rest/2.0/template/variables/{identifier}/update-values`
(`<variable>` — name or GUID — goes directly in the URL path). This replaced the deprecated
batch endpoint `POST /api/rest/2.0/template/variables/update-values` (2026-07 audit finding
13.1) — semantics (REPLACE/ADD/REMOVE/RESET) are unchanged.

---

### `ts variables remove`

Remove a variable value at org and/or user scope (value must match the current assignment).

```bash
ts variables remove <variable> <value> --profile <name> --org <org> [--org ...] [--user <username> ...]
```

Uses the same per-identifier endpoint as `ts variables set` (see above).

---

### `ts variables create`

Create a template variable for parameterizing metadata objects.

```bash
ts variables create <name> --type <TYPE> --profile <name> [--sensitive] [--data-type <TYPE>]
# e.g. ts variables create apj_schema --type TABLE_MAPPING --profile prod
#      ts variables create sf_password --type CONNECTION_PROPERTY --sensitive --profile prod
#      ts variables create region_var --type FORMULA_VARIABLE --data-type VARCHAR --profile prod
```

Types: `TABLE_MAPPING` (databaseName / schemaName / tableName), `CONNECTION_PROPERTY`,
`CONNECTION_PROPERTY_PER_PRINCIPAL` (support-gated), `FORMULA_VARIABLE`.

Names are unique **instance-wide**, not per-org, so a duplicate fails. `--data-type` is
required for `FORMULA_VARIABLE` and rejected for every other type; its value is passed
through unvalidated because the published docs give two conflicting lists.

A `TABLE_MAPPING` variable holds exactly **one** value per scope. Assign values per org with
`ts variables set` before publishing anything that uses it.

---

### `ts variables delete`

Delete one or more template variables.

```bash
ts variables delete <variable> [<variable> ...] --profile <name>
```

Uses the batch endpoint `POST /api/rest/2.0/template/variables/delete` (`identifiers[]`);
the per-identifier `.../{identifier}/delete` path is deprecated. Fails while the variable is
still bound to an object, so run `ts metadata unparameterize` first.

---

### `ts metadata parameterize`

Bind a template variable to one or more fields of a Table or Connection, replacing the
static value with a `${variable}` token.

```bash
ts metadata parameterize <guid|name> --variable <var> --field <field> [--field ...] \
  [--type LOGICAL_TABLE|CONNECTION|CONNECTION_CONFIG] --profile <name>
# e.g. ts metadata parameterize T1_PUBLISH --variable apj_schema --field schemaName --profile prod
```

`field_type` is derived from `--type`, so the type-mismatch error (`code 10002`) is
unreachable. Logical Table fields are limited to `databaseName`, `schemaName`, `tableName`;
Connection property names pass through unvalidated.

Passing several `--field` values binds the **same** token to each of them, which is rarely
intended — the command warns on stderr. Use one variable per distinct value.

---

### `ts metadata unparameterize`

Remove a variable from a field, restoring a static value.

```bash
ts metadata unparameterize <guid|name> --field <field> --value <static> \
  [--type LOGICAL_TABLE|CONNECTION|CONNECTION_CONFIG] --profile <name>
```

One field per call. `--value` is mandatory: the endpoint substitutes a static value rather
than clearing the field, so the caller must know the original.

---

### `ts publish export`

Discover an object's dependency closure and cluster its parameterizable fields.

```bash
ts publish export <guid> [<guid> ...] [--with-dependents] --profile <name>
```

Takes **any anchor type** and as many as you like. Cascade only travels downward, so
the two directions are asymmetric and the command handles both:

| Anchor | Down (always) | Up (`--with-dependents`) |
|---|---|---|
| Liveboard / Answer | the Model and Tables needing variables; publishing cascades back to them | siblings sharing that Model |
| Model / Table | the Tables directly | every Answer and Liveboard riding on it |

Tables reached by more than one root are de-duplicated, so nothing is parameterized
twice, and clustering runs once across the union so two roots sharing a schema need
one variable rather than two.

Walks Model → Tables → Connection and groups each table's `db` / `schema` /
`db_table` by **distinct value**. Each cluster is one variable to create: a
variable holds one value per scope, so twenty tables sharing a schema need one
variable, not twenty. On a real 4-table model this collapses 6 fields into 2
recommended variables.

Per cluster: `field`, `current_value`, `tables`, `spans_tables`,
`already_parameterized` (+ `variable`), `parameterizable`, `recommended`,
`suggested_variable`.

- `recommended` marks `databaseName` and `schemaName`, the conventional per-tenant
  discriminators. `tableName` is left off because tenant tables normally share a name.
- `parameterizable` is false for Falcon-backed tables (no connection block) — the
  "default system tables" the docs exclude. The command also warns on stderr.
- Suggested names are `{connection}_{db|schema|table}`, with the value folded in
  when a field carries several values (`apj_sales_schema` vs `apj_shared_ref_schema`),
  and are collision-checked against variables already on the instance.

Safe to re-run on a partly configured Model: already-parameterized clusters are
reported rather than re-suggested. That is the add-a-tenant path.

Also reports `cohort_columns`. A cohort column anywhere in the closure blocks
publishing the Model and everything on it, used or not, so this turns a last-step
refusal into a warning before any work is done. The check covers intermediate
Models, not just the roots, because that is where the column is owned.

---

### `ts publish resolve`

Build the per-org value matrix for an exported closure.

```bash
ts publish export <guid> -p prod | ts publish resolve --org ORG1 --org ORG2 --source uniform -p prod
ts publish resolve -i export.json --org ORG1 --source pattern --pattern "schemaName={ORG_UPPER}" -p prod
ts publish resolve -i export.json --org ORG1 --source file --csv values.csv -p prod
```

Reads a `ts publish export` envelope from `--input` or stdin. Sources:

| Source | Behaviour |
|---|---|
| `uniform` (default) | The current value, replicated to every org. The shared-table case: still a real variable, so publish validation stays on and a later divergence is one `ts variables set` rather than a structural change. |
| `pattern` | A per-field template expanded per org. Placeholders: `{ORG}`, `{ORG_UPPER}`, `{ORG_LOWER}`, `{ORG_ID}`, `{VALUE}`. A field with no pattern keeps its current value. An unknown placeholder is rejected rather than passed through. |
| `file` | A CSV of `org_name,variable_name,value`. |
| `existing` | Values already assigned on the instance. The re-publish / add-a-tenant path. |

Selects the recommended fields (`databaseName`, `schemaName`) by default; `--field`
widens or narrows that. Fields on Falcon-backed tables are never selectable.

**The owner (Primary) org is always included, and always keeps its current value**,
whatever source is chosen. Parameterizing swaps the static db/schema for tokens, so
without a value there the FQN collapses and the *source* object breaks — Snowflake
returns `Object 'T1_PUBLISH' does not exist`. ThoughtSpot's publish validation only
checks target orgs, so nothing else catches it. Expanding a pattern for the owner org
is also refused, since publishing must not silently repoint what Primary reads.

Always emits a **coverage check**. Publishing fails closed on a gap and reports the
variable by GUID and the org by numeric id, so catching it here names both instead:

```
Coverage gap: variable 'apj_schema' has no value for org 'ORG3'.
Publishing will be refused until it does.
```

Output: `{"orgs", "variables", "assignments", "coverage": {"complete", "missing"}}`.

---

### `ts publish apply`

Create the variables, assign their values, parameterize the fields, and optionally publish.

```bash
ts publish apply -c export.json -m matrix.json --dry-run
ts publish apply -c export.json -m matrix.json --rollback-out rb.json -p prod
ts publish apply -c export.json -m matrix.json --publish-to ORG1 --rollback-out rb.json -p prod
```

Fixed order, because the platform requires it: create before assign, assign before
publish. Refuses to start if the matrix has coverage gaps, since publishing would be
refused anyway and a partial apply is worse than none.

Re-running is safe: an existing variable is reused, a field already bound to a token
is left alone.

**Pass `--rollback-out`.** `unparameterize` substitutes a static value rather than
clearing the field, so the original values must be recorded somewhere or there is no
way back. Nothing else records them.

Omit `--publish-to` to wire everything up and stop short of publishing.

---

### `ts publish rollback`

Undo an apply.

```bash
ts publish rollback -i rb.json --dry-run
ts publish rollback -i rb.json -p prod
```

Reverse order: unpublish (with `include_dependencies`, so the Connection grant is
retracted too), restore each field's static value, then delete the variables that run
created. A variable that already existed is never deleted, so one shared with another
Model is safe. A field with no recorded original is skipped and reported.

---

### `ts publish run`

Run a whole publication end to end, unattended. The scheduled counterpart to the
interactive `export | resolve | apply` pipeline: same engine, no prompts, one exit code.

```bash
ts publish run --org ORG1 --org ORG2 \
  --objects-table DB.SCH.TS_PUBLISH_OBJECTS \
  --values-table  DB.SCH.TS_PUBLISH_VARIABLES \
  --sf-profile sf --rollback-out rb.json -p prod

ts publish run --org ORG1 --objects-file objects.csv --values-file values.csv \
  --rollback-out rb.json -p prod --dry-run
```

Refuses, before touching the instance, if a variable has no value in a target org or
if a cohort column makes the selection unpublishable. Exits `1` with the reason on
stderr; `0` on success. Suitable for cron or any Python scheduler.

Manifest tables (`--init-table` on `ts publish resolve` prints the DDL):

```sql
TS_PUBLISH_OBJECTS   (identifier, type, with_dependents)
TS_PUBLISH_VARIABLES (org_name, variable_name, value)
```

Both are readable as CSV instead, with the same columns. Secrets never belong in
either: a variable marked sensitive is populated out of band by an admin.

---

### `ts publish push`

Publish objects from the Primary Org to target Orgs. No copies are made and GUIDs are
unchanged; per-org variation comes from the bound variables.

```bash
ts publish push <guid> [<guid> ...] --org <org> [--org ...] \
  [--type LOGICAL_TABLE|LIVEBOARD|ANSWER] --profile <name>
```

`LOGICAL_TABLE` covers both Tables and Models. `--org` accepts an org name or its numeric id.
Requires ADMINISTRATION with all-Orgs access, run from the Primary Org.

Publishing **fails closed** when a referenced variable has no value in a target org, and when
the object has no variable bound at all. Both errors are translated into an actionable
message naming the variable, org and object (the raw API error reports only GUIDs and numeric
ids). `--skip-validation` exists but is discouraged: it disables every check and lets an
unparameterized object publish so the target org silently reads the Primary Org's database.

The Connection is granted to target orgs automatically as a dependency; connections cannot be
published directly.

---

### `ts publish unpush`

Retract published objects from target Orgs.

```bash
ts publish unpush <guid> [<guid> ...] --org <org> [--org ...] \
  [--keep-dependencies] [--force] --profile <name>
```

Dependencies are retracted by default, which is what actually removes the Connection grant
from the target orgs. `--keep-dependencies` leaves them in place.

---

### `ts publish status`

Report which objects are published to which Orgs.

```bash
ts publish status [<guid> ...] [--type LOGICAL_TABLE|LIVEBOARD|ANSWER] [--published-only] --profile <name>
```

Reads `metadata_header.orgIds` from the Primary Org, so no per-org authentication is needed.
Output: `[{"guid", "name", "subtype", "owner_org", "published_to": [...], "is_published"}]`,
where `published_to` excludes the owning org.

---

### `ts share` — object and column grants

Grants over `POST /api/rest/2.0/security/metadata/share`. The sharing capability of the
single-model multi-tenancy pattern: it makes objects visible to end users, and the same
mechanism carries column-level security. Publishing an object to a tenant Org makes it
*present* there; sharing is what makes it *visible* to that tenant's users.

Sharing is deliberately **not** part of `ts publish`: it is needed whether or not anything
was published, and folding it in would put a security operation inside a deployment one.

Three behaviours the implementation rests on, all verified live on 2026-07-26:

| Finding | Consequence |
|---|---|
| `message` is **top-level** in the payload, beside `notify_on_share` — not inside `notification`, despite every published example | The nested form fails with `Variable "$message" of required type "String!" was not provided`. Nothing works until this is right |
| `LOGICAL_COLUMN` **is** accepted by the endpoint, despite being absent from the documented supported-types list | Column-level security is expressible through the same command |
| Sharing a **table grants every column** in it | Table and column grants are mutually exclusive per (org, table, group) — see the exclusivity rule below |
| A table-level `NO_ACCESS` does **not** clear existing column grants (live-verified 2026-07-27, ACL level) | The exclusivity rule is about ordering ambiguity, not about `NO_ACCESS` being destructive |

**`export` resolves across every named Org, not just the default one.** `metadata/search`
is Org-scoped, so an object *native* to a tenant Org is invisible to a default-Org
client. `export` therefore tries the default Org first (so the common case — a
Primary-owned object shared into tenants — costs no extra round-trip) and then each
`--org` in turn, listing the object's columns through whichever Org could see it.
Without this, `ts share export <guid> --org ORG1` failed outright on anything ORG1 owns,
which is exactly the case tenant-Org column security is about.

The pipeline mirrors `ts publish` and the `ts alias` source conventions:

```bash
# 1. Resolve the objects, list their columns, read who can already see them
ts share export <guid> [<guid> ...] [--org ORG1 --org ORG2] -p prod

# 2. Build the grant manifest, resolve names to GUIDs, refuse an unsafe plan
ts share export <guid> -p prod | ts share resolve --org ORG1 --org ORG2 \
  --source uniform --group Analyst --share-mode READ_ONLY -p prod > grants.json

# ...or grant at COLUMN level instead of object level
ts share export <guid> -p prod | ts share resolve --org ORG1 --source uniform \
  --group Analyst --share-mode READ_ONLY --column PROD_NM --column AMOUNT -p prod

# ...or take per-Org variation from a CSV or a governed Snowflake table
ts share resolve -i export.json --source file --csv grants.csv -p prod
ts share resolve -i export.json --source db --sf-profile sf \
  --table DB.SCH.TS_SHARE_GRANTS -p prod
ts share resolve --init-table                    # CREATE TABLE DDL, then exit

# 3. Apply
ts share apply -i grants.json --dry-run
ts share apply -i grants.json -p prod

# Read back who can see what
ts share status <guid> --org ORG1 --org ORG2 --columns -p prod
```

**The exclusivity rule.** Sharing a table grants access to *every* column in it, so a
table grant silently defeats any column grants beside it and column security stops
applying. A manifest containing both for the same (org, table, group) is **refused** — by
`resolve`, and again by `apply`, because the manifest is a file a human can edit in
between. The check ignores `share_mode`, `NO_ACCESS` included: whether a table-level
`NO_ACCESS` clears existing column grants is unverified, so a revoke-then-grant sequence
cannot be safely ordered inside one manifest and belongs in two applies.

| Table | Grant at |
|---|---|
| No secured columns | table level |
| Has secured columns | column level only, never both |

The `ALL` group is the usual default for a published model and the most dangerous one on a
secured table. The same rule applies to it: column grants, never a table grant.

**Groups are per-Org.** A group in the Primary Org is a different principal from a
same-named group in a tenant Org, so each `--org` runs through its own org-scoped token.
`resolve` checks every group in its own Org and names all the missing pairs at plan time,
rather than letting the run hit `code 13003` mid-apply. `--skip-group-check` opts out.

**The audience is never inferred.** `--group` and `--share-mode` are required for
`--source uniform` and have no defaults — sharing decides who sees tenant data.

Grant manifest (`TS_SHARE_GRANTS`), readable as CSV with the same columns:

```sql
TS_SHARE_GRANTS (org_name, object_identifier, object_type, column_name,
                 group_name, share_mode)
-- object_type: LOGICAL_TABLE | LIVEBOARD | ANSWER
-- column_name: blank = object grant; set = column grant
-- share_mode:  READ_ONLY | MODIFY | NO_ACCESS
-- PRIMARY KEY (org_name, object_identifier, column_name, group_name)
```

Two rows with the same key and the same `share_mode` de-duplicate; the same key with
*different* modes is refused rather than resolved by a coin-flip.

`apply` batches into the fewest safe calls: one per (Org, metadata type, audience).
Objects share a call only when their principal and share-mode set is identical, so no
object is ever exposed to another's audience. Everything is sorted, so the same grants
always produce the same plan and a `--dry-run` is diffable between runs.

`--notify` is off by default, against the API's own default of `true`: a bulk tenant-wide
grant should not email every member of every group.

**Org names are resolved to numeric ids before the token is minted.** `auth/token/full`
honours `org_id` (an int) and **silently ignores** `org_identifier` (a name), falling back
to the caller's default Org — verified live: `TS_ORG=ORG1` produced a session whose
`current_org` was `{id: 0, name: Primary}`. Passing a name through would apply a tenant's
grants in the Primary Org while reporting success, so `ts share` resolves the name itself
and refuses an unknown one. Before any grant, and before the group-existence check, it also
reads the session's actual Org back and stops on a mismatch — a silent wrong-Org write is
the one failure here with no louder symptom.

`status` output is one row per (object, principal):
`[{"org", "guid", "name", "type", "principal_type", "principal_id", "principal_name",
"permission", "shared_permission"}]`.

**Read `permission`, not `shared_permission`.** The names suggest the opposite and they
mislead: verified live, a successful `READ_ONLY` share put `READ_ONLY` in `permission` and
left `shared_permission` at `NO_ACCESS` — which it was for every principal both before and
after. The signal that a share landed is a principal **appearing** against an object it was
absent from, with a non-`NO_ACCESS` `permission`, so diff a before-and-after run rather
than reading one in isolation (an object's admins and owner always appear). Sharing to a
group also adds a row per member user, so one group grant shows up as several rows.

---

### `ts security column-rules` -- Column Security Rules (CSR)

Restricts named columns on a Table to named groups, over
`POST /api/rest/2.0/security/column/rules/update` (read via the sibling `.../fetch`).
**Beta**, requires **10.12.0.cl or later**, and is **feature-flagged off by default**:
until ThoughtSpot enables it on a cluster, every call returns 403 with code 10023,
which the CLI detects and explains rather than surfacing a bare "Forbidden".

CSR is **not** column-level sharing. `ts share` carries that mechanism (CLS), and the
two must not be modelled the same way -- they are different mechanisms on different
axes:

- **CSR is two steps over two orthogonal mechanisms.** The object must first be
  shared (the Model, and optionally the Table) or the user cannot open it at all; CSR
  then filters columns *within* that access. Access and column visibility are separate
  decisions, which is why CSR composes cleanly with a table-level share.
- **CLS is one step.** The grant IS the security: sharing specific columns is the one
  act that decides both whether the user reaches the object and which columns they
  see. That is also why CLS refuses to mix a table grant and a column grant for the
  same (Org, table, group) -- under CLS they are the same mechanism at different
  granularities, so the broader defeats the narrower. CSR has no equivalent rule,
  because it is never the mechanism deciding access in the first place.

| | CLS (`ts share`) | CSR (here) |
|---|---|---|
| Works on published objects | yes | refused BY DEFAULT at plan time AND by `set` (the platform itself accepts an owning-Org CSR update on a published table and enforces it there -- but the rule does not travel with publication, so every tenant Org keeps the column visible; see below) |
| Usable by a TENANT Org | yes, on an object published into it (live-verified 2026-07-27) | **no.** The tenant cannot define it either: `HTTP 500`, code `10038`, `FORBIDDEN`, even holding `ADMINISTRATION` in that Org. CSR is for objects an Org OWNS |
| Declares | every VISIBLE column per group | only the RESTRICTED columns |
| Liveboard filter on a secured column | locks | stays interactive |
| Availability | GA | Beta, 10.12+, feature-flagged off by default |

Two routes over one plan, mirroring `ts alias` and `ts share`:

```bash
# 1. Plan
ts security column-rules resolve --source uniform --org ORG1 --org ORG2 \
  --table T2_PUBLISH --rule "COST=Finance" --rule "SALARY=" -p prod > plan.json

# 2a. Route A: apply the plan over the API
ts security column-rules apply --input plan.json --dry-run -p prod
ts security column-rules apply --input plan.json -p prod

# 2b. Route B: apply the plan over TML instead
ts security column-rules build --input plan.json --out ./plan/csr
ts security column-rules import \
  --file ./plan/csr/ORG1/T2_PUBLISH_CSR.column_security_rules.tml --org ORG1 -p prod
```

`build --out` writes one file per (Org, table), into a subdirectory per Org, because a
plan step is per (Org, table) while the platform's filename is derived from the table
alone. Without the subdirectory, two Orgs' documents for one table would resolve to the
same path and the first Org's rules would be lost silently. The filename inside it is
exactly what the platform exports, so `import` consumes either.

The two routes agree on everything but one thing: `is_unsecured` (pruning a column) has
no TML equivalent, so a plan carrying `unsecure` entries can only be fully carried out
by `apply` -- `build` reports the gap on stderr and simply omits those columns from the
document.

**`update` takes one table per call.** Its documented "all or none" rollback covers a
single call, not a whole `apply` run: a failure part-way through leaves the tables
already processed changed, and the command stops rather than continuing, so the plan
and reality diverge at a known point. Re-running a REPLACE plan is safe -- it converges.

**Only the columns named are touched.** A column already secured and not mentioned in a
manifest, or in a `set` call, is left exactly as it was. **Live-verified** (2026-07-27,
cluster `dev-cluster`): securing one column for one group, then a separate column
for a different group in a second `set` call, left both rules in place side by side -- a
per-column `REPLACE` is genuinely scoped to that column, not a whole-table replace.
Verified for REPLACE on a single table; `set` itself is unchanged.

`resolve --prune` is the only way to unsecure columns that are secured today but absent
from the manifest, and it is opt-in: the alternative default would silently unsecure
columns whenever a manifest was incomplete, which leaks data, whereas leaving stale
protection in place is visible and recoverable.

**Published tables are refused by default** -- at plan time as `CSR_BLOCKED` (`resolve`
/`build`/`apply`), and by `set` directly -- but this is not a platform restriction. It is
a scoping trap. **Live-verified 2026-07-27, conclusively** (data-plane, real non-admin
users, both Orgs): with a table genuinely published to a tenant Org, a CSR update issued
from the OWNING Org returned HTTP 204, took effect, and stayed enforced there -- a
restricted column stayed hidden in the owning Org. But the SAME table, opened in the
tenant Org it was published to, showed the restricted column in full: no error, no
warning, either way. **A CSR rule is scoped to the Org that defined it and does not
travel with publication.** Setting one on a published table protects the owning Org and
silently leaves every tenant Org exposed, which is exactly the false belief refusing by
default exists to prevent. `resolve` marks the affected step in the plan rather than
failing outright; `build` and `apply` both then refuse any plan containing one, before
anything is rendered or sent; `set` refuses directly, with no separate plan stage.
`--allow-published` overrides the refusal (`apply --allow-published`, `set
--allow-published`) for the case where owning-Org-only scope is genuinely what is
wanted -- `build` has no equivalent flag. See the live-verification doc (§Q6) for the
full evidence.

A table whose publication state could not be READ is blocked the same way, with its own
reason. Only a successful read supports the claim that a table is unpublished, so a failed
`metadata/search` (a 403 where the CSR flag is off, a 500, no hit) warns on stderr and
blocks the step rather than passing it as unpublished. `resolve` writes nothing, so a
false block costs a re-run while a false pass applies CSR to a published object.

Manifest table (`TS_COLUMN_SECURITY_RULES`), readable as CSV with the same columns:

```sql
TS_COLUMN_SECURITY_RULES (org_name, table_name, column_name, group_name)
-- group_name: blank = secured, no group can see it
-- PRIMARY KEY (org_name, table_name, column_name, group_name)
```

#### The eight commands

`get` reads current CSR, one row per (table, column), for one or more tables and Orgs:

```bash
ts security column-rules get T1 T2 T3_PUBLISH --org ORG1 --org ORG2 -p prod
```

`export` pulls each table's `column_security_rules` TML document (needs
`export_options.export_column_security_rules: true`, itself Beta):

```bash
ts security column-rules export T2_PUBLISH --out ./plan/csr --org ORG1 -p prod
```

`resolve` turns a rule manifest into a reviewable plan, from `--source uniform`
(explicit `--table`/`--org`/`--rule` flags), `file` (`--csv`), or `db`
(`--sf-profile`/`--table-name`); `--init-table` prints the manifest table's
`CREATE TABLE` DDL and exits:

```bash
ts security column-rules resolve --init-table                    # CREATE TABLE DDL, then exit
ts security column-rules resolve --source uniform --org ORG1 --org ORG2 \
  --table T2_PUBLISH --rule "COST=Finance" --rule "SALARY=" -p prod
```

`apply` sends a plan over the API, one `rules/update` call per (Org, table):

```bash
ts security column-rules apply --input plan.json -p prod
```

`build` renders a plan into `column_security_rules` TML documents, emit-only (no
profile, no connection, nothing sent), one file per (Org, table) under `<out>/<org>/`:

```bash
ts security column-rules build --input plan.json --out ./plan/csr
# -> ./plan/csr/ORG1/T2_PUBLISH_CSR.column_security_rules.tml
# -> ./plan/csr/ORG2/T2_PUBLISH_CSR.column_security_rules.tml
```

`import` uploads a `column_security_rules` TML document (`create_new: false`, so a
`guid:` at the document root updates in place rather than creating a new one):

```bash
ts security column-rules import --file T2_CSR.column_security_rules.tml -p prod
```

`set` is a one-shot imperative that needs no manifest. It is declarative (REPLACE) by
default, so it is idempotent: running it twice converges, and a `get` before and after
diffs cleanly. `--add` / `--remove` reach the incremental operations instead. `set`
refuses a published table by default, the same as the manifest route -- `--allow-published`
overrides it:

```bash
ts security column-rules set --table T2 --rule "COST=Finance,Audit" --rule "SALARY=" \
  --org ORG1 -p prod
```

`clear` unsecures one column (`--column`) or every column on a table (omit it). Unlike
`set`, `clear` is **not** blocked on a published table -- deliberately: `set` guards
against creating a false belief that a column is protected everywhere, while `clear`
only ever removes protection the operator explicitly asked to remove, including the
legitimate case of cleaning stale CSR off a table that turned out to be published:

```bash
ts security column-rules clear --table T2_PUBLISH --column COST -p prod
```

---

### `ts tableau signin`

Sign in to Tableau Server/Cloud and verify credentials.

```bash
ts tableau signin
ts tableau signin --profile "Tableau Cloud Prod"
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Tableau profile name (default: first profile in `~/.claude/tableau-profiles.json`) |

**Output:** JSON `{site_id, api_version, user_id}` on success.

---

### `ts tableau datasources`

List published datasources on the Tableau site.

```bash
ts tableau datasources
ts tableau datasources --name "Sales Data"
ts tableau datasources --profile "Tableau Cloud Prod"
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Tableau profile name |
| `--name`, `-n` | (none) | Exact datasource name filter |

**Output:** JSON array of datasource objects from the Tableau REST API. Auto-paginates — all
results are returned. When `--name` is given, uses a server-side exact-match filter.

---

### `ts tableau datasource <ID>`

Get details of a single datasource by UUID, optionally with field metadata.

```bash
ts tableau datasource abc-123-def
ts tableau datasource abc-123-def --fields
ts tableau datasource abc-123-def --profile "Tableau Cloud Prod"
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Tableau profile name |
| `--fields`, `-f` | false | Include VizQL field metadata via `POST /api/v1/vizql-data-service/read-metadata` |

**Output:** JSON datasource object. When `--fields` is given, a `fields` key is added to the
response containing the VizQL field list.

---

### `ts tableau download <ID>`

Download a published datasource's content (TDSX archive) and extract data files.
Validates CSV files for row integrity (column count consistency, corrupt lines).

```bash
ts tableau download abc-123-def
ts tableau download abc-123-def --output-dir ./data
ts tableau download abc-123-def --profile "Tableau Cloud Prod"
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--profile`, `-p` | first profile | Tableau profile name |
| `--output-dir`, `-o` | `.` | Directory to save downloaded content |

**Output:** JSON object with keys:

| Key | Description |
|---|---|
| `tdsx_path` | Path to the downloaded TDSX file |
| `extracted_dir` | Path to the extracted archive directory |
| `files` | List of all files in the archive |
| `data_files` | List of data files (CSV, Hyper) with validation results |

Each CSV in `data_files` includes a `validation` object:

```json
{
  "total_lines": 201,
  "data_rows": 200,
  "header_columns": 10,
  "corrupt_lines": [{"line": 40, "expected_columns": 10, "actual_columns": 1, "content": "1tou"}],
  "is_valid": false
}
```

---

### `ts tableau parse`

Parse a `.twb`/`.twbx` file into structured JSON — tables, columns, joins,
calculated fields, parameters, the data-blend graph, a derived blend model-grouping
plan, table-calc addressing, and per-datasource orphan-calc detection. This is the
Step 3 entry point for the `ts-convert-from-tableau` skill: read this JSON instead
of hand-parsing the TWB XML.

```bash
ts tableau parse "workbook.twbx" --output parsed.json
```

**Options:**

| Flag | Required | Description |
|---|---|---|
| `twb_file` (arg) | yes | Path to a `.twb`/`.twbx` workbook, or a `.tds`/`.tdsx` published datasource |
| `--output`, `-o` | yes | Output path for the parsed JSON |

**Output file:**

```json
{
  "datasources": [
    {
      "name": "...", "tables": [...], "columns": [...], "joins": [...],
      "calculated_fields": [...], "calc_map": {...}, "col_table_map": {...},
      "orphan_calcs": ["Caption1", "..."]
    }
  ],
  "parameters": [...],
  "param_map": {...},
  "blends": {"source_ds_caption": [{"target_ds": "...", "column_mappings": [...]}]},
  "blend_plan": {
    "components": [{"primary": "...", "members": ["...", "..."]}],
    "ds_table_map": {"datasource_caption": "TABLE_NAME"},
    "joins": [{"with": "...", "table": "...", "on": "...", "type": "LEFT_OUTER",
               "cardinality": "MANY_TO_ONE"}]
  },
  "table_calc_addressing": {"column_level": {...}, "ws_overrides": {...},
                            "warnings": ["..."]},
  "dashboards": [{"name": "...", "visuals": [{"title": "...", "mark": "...",
                  "fields": [...], "bucket_tokens": {...}, "tile": {...}}]}],
  "sets_detected": 0,
  "skipped_datasources": [{"reason": "...", "detail": "..."}]
}
```

`orphan_calcs` (captions of calculated fields that reference a table missing from
their own datasource, direct + transitive), `blends` (the data-blend graph keyed by
datasource caption), and `table_calc_addressing` (column-level + worksheet-override
`<table-calc>` sort context) are computed by the pure extractors in
`ts_cli/tableau/twb.py` (`detect_orphan_calcs`, `extract_blends`,
`extract_table_calc_addressing`). `table_calc_addressing.warnings` lists
non-fatal degradations — today, `<address><value>` tokens that are not numeric
(Tableau writes e.g. `false` or `"All Pages"` for non-offset addressing modes):
that entry's `address_offset` degrades to `null` (the raw token is kept in
`address_value`, so a non-offset mode stays distinguishable from an absent
`<address>` element) and the warning is echoed to
stderr, rather than aborting the parse of the whole workbook (SCAL-338450).
`dashboards` carries one entry per `<dashboard>` with its visuals (title, mark class,
fields, bucket tokens, grid tile). `sets_detected` counts native Tableau Sets so the
caller can nudge rather than skip them silently (BL-131). `skipped_datasources` lists
datasources that were found but not migrated, each with a `reason` and a `detail`
naming which one — a datasource with no usable name, or one with nothing migratable
inside; the duplicate-name skip is deliberately absent, since Tableau writes one
`<datasource>` stub per worksheet and reporting correct dedupe would bury the rest
(SCAL-331323). `blend_plan` is derived from `blends` +
`datasources` by `build_blend_plan` (`ts_cli/tableau/build_model.py`) — connected
components, a datasource→table map, and the flattened join list for every blend
edge, ready for SKILL.md Step 5b to consume directly instead of re-deriving them by
hand. An all-empty shape (`{"components": [], "ds_table_map": {}, "joins": []}`) is
emitted when the workbook has no blends. Stdout is silent; a one-line summary goes
to stderr.

---

### `ts tableau translate-formulas`

Translate Tableau calculated fields to ThoughtSpot formula syntax. Reads the
classification JSON from the TWB parse, applies an ordered translation pipeline,
resolves cross-references via dependency DAG, and outputs formulas ready for TML
generation.

```bash
ts tableau translate-formulas \
  --input classification.json \
  --output formulas_translated.json \
  --datasource cpg_merch_promotion_prod \
  --table-columns table_columns.json \
  --parameters parameters.json \
  --param-map param_map.json \
  --calc-map calc_map.json \
  --csq-map csq_to_table.json \
  --date-columns START_DATE,END_DATE,SHIP_DATE
```

**Options:**

| Flag | Required | Description |
|---|---|---|
| `--input`, `-i` | yes | classification.json from TWB parse (Step 3 output) |
| `--output`, `-o` | yes | Output file for translated formulas JSON |
| `--datasource`, `-d` | no | Filter to a single datasource name |
| `--tables`, `-t` | no | Comma-separated table names for this model |
| `--table-columns` | no | JSON file mapping column name → table name (for scoping) |
| `--parameters` | no | JSON file with parameter definitions |
| `--param-map` | no | JSON file mapping internal param names → captions |
| `--calc-map` | no | JSON file mapping `[Calculation_NNN]` → caption |
| `--csq-map` | no | JSON file mapping Custom SQL Query aliases → table names |
| `--date-columns` | no | Comma-separated date column names for arithmetic rewrite |

**Input file formats:**

- `classification.json`: `[{caption, formula, datatype, role, datasource, tier, detail}]`
- `table_columns.json`: `{"COLUMN_NAME": "TABLE_NAME", ...}`
- `parameters.json`: `[{caption, name, ...}]`
- `param_map.json`: `{"Parameter 3 1": "Metric", ...}`
- `calc_map.json`: `{"[Calculation_123]": "Sales Total", ...}`
- `csq_to_table.json`: `{"Custom SQL Query8": "FORECAST", ...}`

**Output:** JSON file with:

```json
{
  "translated": [{"name": "...", "expr": "...", "column_type": "MEASURE", "level": 0}],
  "skipped": [{"name": "...", "reason": "...", "level": 1}],
  "stats": {"total": 163, "translated": 107, "skipped": 56, "levels": {"0": 107, "1": 56}}
}
```

**Translation pipeline (5 pre-transforms + 14 ordered steps):**

Pre-transforms (run first, in order):
- P0. Strip `//` line comments (preserve `//` inside string literals)
- P1. Rewrite Custom SQL Query aliases → `[TABLE::COL]`
- P2. No-keyword LOD `{AGG([col])}` → `group_aggregate(..., {}, query_filters())`
- P3. Scalar `MAX(a,b)` / `MIN(a,b)` → `if(a > b) then a else b`
- P4. Date arithmetic `DATE([col])+N` → `add_days(date([col]), N)`

Main pipeline:
1. Strip `[Parameters].[X]` → `[X]`
2. Map internal parameter names to captions
3. Resolve `[Calculation_*]` cross-references (dependency DAG, topological sort)
4. LOD expressions → `group_aggregate()`
5. `TOTAL()` → `group_aggregate(..., {}, query_filters())`
6. `CASE/WHEN` → `if/else if` chain
7. `IIF(test,a,b)` → `if(test) then a else b`
8. `IF/THEN/END` → `if()/then/else` (strip END, wrap conditions)
9. `INT()` → floor/ceil composite
10. Function mapping (ZN→ifnull, COUNTD→unique count, etc.)
11. Date functions (DATETRUNC→start_of_*, DATEDIFF→diff_*, etc.)
12. String concatenation (`+` → `concat()`)
13. Column scoping (`[COL]` → `[TABLE::COL]`)
14. Mandatory else clause (type-matched)

Stdout prints the stats summary JSON; the full result goes to `--output`.

---

### `ts tableau classify-formulas`

Classify Tableau calculated fields into translation tiers for the `ts-convert-from-tableau`
audit mode. The translatable/untranslatable verdict is delegated internally to
`translate_formulas` (the same pipeline `ts tableau translate-formulas` runs), so audit-mode
tier counts and migrate-mode translation results can never diverge — a formula tagged
translatable is guaranteed to appear in a `translate-formulas` run's `translated[]`, and vice
versa.

```bash
ts tableau classify-formulas --input parsed.json --output classification.json
ts tableau classify-formulas --input parsed.json --output classification.json --datasource "Orders"
```

**Options:**

| Flag | Required | Description |
|---|---|---|
| `--input`, `-i` | yes | `parsed.json` from `ts tableau parse`, or a bare JSON list of calc-field dicts |
| `--output`, `-o` | yes | Output path for the classification JSON |
| `--datasource`, `-d` | no | Limit to one datasource name (only applies when `--input` is a `parsed.json`) |

**Input:** when given a `parsed.json` (a dict with a `datasources` key), classifies **per
datasource** — each datasource becomes its own model in migration, and a calc *name* shared
across datasources can carry a *different* expression, so it is tiered against its own (no
cross-datasource name dedup). When given a bare JSON list, classifies it directly.

**Output** — per-datasource for a `parsed.json` input:

```json
{
  "datasources": [
    {
      "name": "Orders",
      "formulas": [
        {"name": "Revenue Growth %", "tier": "native", "reason": "", "level": 0, "complexity": 3}
      ],
      "tier_counts": {"native": 42, "lod": 5, "untranslatable": 2},
      "translate_stats": {"total": 49, "translated": 47, "skipped": 2, "levels": {"0": 47}}
    }
  ],
  "tier_counts": {"native": 42, "lod": 5, "untranslatable": 2}
}
```

Each datasource's `translate_stats` reconciles (`total == translated + skipped`); the
top-level `tier_counts` sums per-datasource counts (a shared name is counted once per
model). A **bare-list** input instead yields a flat `{formulas, tier_counts, translate_stats}`.

Translatable tiers: `native`, `lod`, `cumulative`, `moving`, `pass_through`,
`row_offset_native`, `parameter_ref`. Untranslatable tiers: `untranslatable`,
`row_offset_ambiguous`, `geospatial`, `circular`, `orphan`, `parameter_query`. Stdout prints
the `tier_counts` summary JSON; the full result goes to `--output`.

---

### `ts tableau build-model`

Parse a Tableau workbook and build import-ready ThoughtSpot model TML. Combines
TWB parsing, formula translation, name collision resolution, formula-prefix
application, double-aggregation detection, and phased import splitting into a
single deterministic pipeline.

```bash
ts tableau build-model "workbook.twbx" \
  --connection "MY_CONNECTION" \
  --output-dir ./output \
  --model-name "My Model" \
  --datasource "DS Name"
```

**Options:**

| Flag | Required | Description |
|---|---|---|
| `twb_file` (arg) | yes | Path to a `.twb`/`.twbx` workbook, or a `.tds`/`.tdsx` published datasource |
| `--connection`, `-c` | yes | ThoughtSpot connection name |
| `--output-dir`, `-o` | no | Output directory (default: `.`) |
| `--model-name`, `-m` | no | Model name (default: derived from datasource name) |
| `--datasource`, `-d` | no | Filter to a single datasource |
| `--dry-run` | no | Report stats only — don't write files |
| `--table-name-map` | no | GENERATE mode only (no `--existing-guid`). Path to a JSON file mapping TWB physical table name → ThoughtSpot table, for when they differ (warehouse-normalized names, sqlproxy/published-datasource scoping). Entries can be keyed by datasource, and a target can set the table `name` and `db_table` separately; see "Table name remapping" below. Ignored (with a stderr note) when `--existing-guid` is set. |
| `--database`, `-D` | no | GENERATE mode only. Warehouse database for the emitted Table TML(s) `db` field. Empty is fine for offline emission + local `ts tml lint`. (Short flag is `-D`, not `-d` — `-d` is already `--datasource`.) |
| `--schema`, `-s` | no | GENERATE mode only. Warehouse schema for the emitted Table TML(s) `schema` field. Empty is fine for offline emission + local `ts tml lint`. |
| `--reconcile-table` | no | GUID of an existing ThoughtSpot table to reconcile emitted columns against (consultant/stand-in-view case). Requires `--profile`. |
| `--reconcile-plan` | no | With `--reconcile-table`: print the reconcile plan (suggested mappings + drops) as JSON and exit without writing TML. |
| `--warehouse-columns` | no | GENERATE mode only. JSON file listing the target warehouse table's real column names: a list, a `{"columns": [...]}` table-metadata response (Unity Catalog `tables/get` shape), or `{"<table name>": [...]}` keyed by the ThoughtSpot table name after `--table-name-map` or by its `db_table`. On a single-table datasource, a `(Custom SQL Query N)` column that exists there verbatim (case-insensitive) is kept as its own column and formula refs keep pointing at it; without this flag a `(Custom SQL Query<digits>)` suffix is stripped and the column collapses onto its unsuffixed sibling (an unnumbered `(Custom SQL Query)` suffix is not stripped either way). When its caption is also another column's name, the kept column is named by its full suffixed name. Ignored with `--existing-guid`, where merge mode keeps a suffixed ref when the existing model has that column. |
| `--column-name-map` | no | JSON file mapping datasource column → target column name (from the confirmed reconcile plan). Applies in GENERATE mode (with `--reconcile-table`, apply mode) and in MERGE mode (`--existing-guid`), where it rewrites re-derived formula refs so renamed columns resolve against the existing model. |

Column-id qualification and suffix/junk stripping (Tier-1 cleanup) run automatically on
every `build-model` call, except that `--warehouse-columns` keeps the suffix on a
`(Custom SQL Query<digits>)` column the warehouse table really has. `--table-name-map`,
`--reconcile-table` and `--column-name-map` add opt-in Tier-2 reconciliation against a
real target schema.

**Pipeline steps:**

1. Parse TWB XML — extract tables, columns, joins, calculated fields, parameters, **and Custom SQL relations** (`<relation type='text'>`)
2. Build dependency levels from raw calculated fields (before reference resolution)
3. Resolve all internal references (`[Calculation_NNN]` and copy-style `[Field (copy)_NNN]`)
4. Translate formulas to ThoughtSpot syntax (via `tableau_translate.py`, an orchestrator facade over the `ts_cli/tableau/` package — entry point unchanged)
5. Resolve name collisions (formula/param clashes → rename; column/formula clashes → drop column)
6. Build model TML with `formula_` prefix for cross-references and double-aggregation fix; **emit a `.sql_view.tml` per Custom SQL relation and reference it by name in `model_tables[]`** (physical/SQL-View column dedup applied; colliding SQL View names disambiguated first — see "SQL View emission" below)
7. Split into phased import files — **SQL Views first** (they must exist before the model), then phase 0 = base, then per dependency level
8. **GENERATE mode only** — emit one `.table.tml` per physical table (see "Table TML emission" below)

**Merge mode** (`--existing-guid`): merge translated formulas into an already-imported
model. This is the Phase 2 flow used by the Tableau migration skill:

```bash
ts tableau build-model "workbook.twbx" \
  --connection "MY_CONNECTION" \
  --existing-guid "d561cee7-ed26-4f79-b353-6a2dc26879d6" \
  --datasource "DS Name" \
  --profile se-thoughtspot \
  --max-retries 25
```

| Flag | Description |
|---|---|
| `--existing-guid`, `-g` | GUID of an already-imported model — exports it, merges formulas in, and re-imports |
| `--max-retries` | Max import retry iterations for formula errors (default: 25) |
| `--profile`, `-p` | ThoughtSpot profile for API calls |

**Exit code (merge mode):** the command always prints its JSON report, then exits 1 if any
datasource's `import_status` is `ERROR`, exit 0 otherwise — `OK`, `WARNING`, `SKIPPED`, and
`import_status` absent (nothing new to import) are all non-failure outcomes. **This is a
behaviour change**: previously the command exited 0 even on `ERROR`, so a caller relying on
the exit code alone to detect an import failure must check it now, not just parse the
report.

**Sqlproxy remapping:** when the TWB uses published datasources (Tableau Server
`sqlproxy` tables), the parser sees synthetic table names like `"Custom SQL Query"`.
`build-model` automatically remaps these columns to the target ThoughtSpot table:

- **Single-table models**: all sqlproxy columns are force-mapped to the one table
- **Multi-table models**: columns are matched by name against all model tables

Unresolvable sqlproxy references and `Custom SQL Query` aliases are stripped from
formulas before import via `filter_unresolvable_formulas()`.

**Bare-reference resolution:** after sqlproxy remapping, a post-pass (`fix_bare_refs`)
table-qualifies bare `[Column]` references and prefixes `[FormulaName]` cross-references
with `formula_` to match ThoughtSpot's naming convention.

**Table name remapping (GENERATE mode only):** when generating a model from scratch
(no `--existing-guid`), there is no existing model to introspect for the real table
names — unlike the merge-flow sqlproxy remapping above. If the ThoughtSpot table was
created under a different name than the TWB relation (warehouse-normalized names, or a
published-datasource TWB where the relation is literally named `sqlproxy`), pass
`--table-name-map` with a JSON file `{"twb_table_name": "THOUGHTSPOT_TABLE_NAME"}`:

```bash
ts tableau build-model "workbook.twbx" \
  --connection "MY_CONNECTION" \
  --output-dir ./output \
  --datasource "DS Name" \
  --table-name-map ./table-name-map.json
```

```json
{"sqlproxy": "ORDERS_FACT_TS"}
```

The mapped name replaces the TWB table name everywhere it feeds the generated model
TML: `model.tables[].name` and `.fqn`, `model_tables[].name` and join `with`/`on`
endpoints, `columns[].column_id` table prefixes, and any `[TABLE::COL]` refs formula
translation embeds via column scoping. Tables absent from the map pass through
unchanged. Implemented by `apply_table_name_map()` in `ts_cli/tableau/build_model.py`.

**Per datasource.** Two published datasources both parse to a table named `sqlproxy`,
so a flat map sends both to the same table. Key entries by datasource name (as
`ts tableau parse` reports it) to send each to its own table; flat entries still apply
to every datasource, and a datasource's own entry overrides them:

```json
{
  "orders | Project : Data Sources": {"sqlproxy": "ORDERS"},
  "returns | Project : Data Sources": {"sqlproxy": "RETURNS"}
}
```

A datasource the map does not cover logs `Table name map: 0 of N table(s) mapped`; a
nested entry under a key that names no datasource is refused, listing the names.

**Display name.** A string target sets both the Table TML `name` and its `db_table`.
To give the ThoughtSpot table a readable name over the physical table, use an object:
`{"sqlproxy": {"name": "Orders", "db_table": "ORDERS"}}`. Joins, `column_id`s and
formula scopes take the `name`; `fqn` and the Table's `db_table` take the `db_table`. A
target with only `name` keeps the parsed `db_table`. A `db_table` (or a string target) is
the bare table name: a dotted `SCHEMA.TABLE` is refused, since the Table takes its schema
from `--schema`, and so is one the Table TML would rewrite (characters outside
`[0-9A-Za-z_]`, or a leading or trailing `_`: `Order Details` would become
`Order_Details`, `_airbyte_raw_orders` `airbyte_raw_orders`, a non-Latin name `col`),
since two stated tables could then land on one. build-model writes one Table per
name, so a map that would put two physical tables under one name (or two names that
make the same `<slug>.table.tml`) is refused before anything is written, checked over
every datasource even with `--datasource`. Tables are compared by the `db_table` the
Table TML gets (last segment, case kept): a map's `ORDERS` and a parsed
`ANALYTICS.PUBLIC.ORDERS` are one table, `orders` and `ORDERS` two. A name with non-ASCII characters gets a hash suffix
in its file name and `obj_id`, so two such names stay apart. Pass the same
map to `ts tableau verify`, or a mapped table reads as dropped. Implemented by
`resolve_table_name_maps()` / `table_name_map_for()` in the same module.

**SQL View emission and name disambiguation:** each Custom SQL relation
(`<relation type='text'>`) becomes one `.sql_view.tml`, which the model references by
name in `model_tables[]`. Tableau names an unnamed Custom SQL relation
`Custom SQL Query` and numbers later ones *within the same datasource*
(`Custom SQL Query1`, …) — so that name is unique per datasource and nothing more.
A workbook whose datasources each contain one therefore yields several SQL Views all
called `Custom SQL Query`, and since `build-model` writes every datasource into one
output directory — and ThoughtSpot resolves `model_tables[].name` against a single
Table/SQL-View namespace — each model would point at an ambiguous object.

`build-model` resolves this before generating anything. A SQL View name is *contested*
when more than one datasource declares it, or when a physical table anywhere in the
workbook carries it; a contested name is rewritten as `Base (Datasource)`, falling back
to `Base (Datasource N)` only if that exact string is already taken. Uncontested names
are left exactly as written, so a workbook with no collision is unaffected.

- **Every owner of a contested name is qualified**, not just the second and later ones,
  so adding, removing or reordering an unrelated datasource cannot rename a view. (A
  name that goes from uncontested to contested does change, since uncontested names are
  deliberately left alone.) The guarantee is cross-datasource: two views in *one*
  datasource whose names differ only in case share a qualifier, and which receives the
  ordinal follows their declaration order — deterministic per workbook, and consistent
  either way, but not fixed across a re-save that reorders them.
- **Physical table names are never renamed** — they must match the warehouse object. A
  SQL View colliding with one is the side that gets qualified.
- **Comparison is case-insensitive**, because ThoughtSpot is case-insensitive on object
  names.
- **Every reference follows the new name**: `model_tables[].name`, `columns[].column_id`
  prefixes, join `with`/`on` endpoints, and the `[View::Column]` refs formula translation
  embeds. The SQL body and `sql_output_column` are never rewritten.
- **GENERATE mode only.** `--existing-guid` (MERGE) adds formulas to a model that already
  exists, so the names that model already uses are authoritative and no renaming is
  applied. Nothing reconciles the two: merging into a model a *previous* GENERATE run
  qualified will emit the bare name where the target holds the qualified one. Tracked as
  BL-313.

Names are chosen from the full datasource list before any `--datasource` filter, so a
filtered run emits the same name as an unfiltered one. Implemented by
`disambiguate_sql_view_names()` in `ts_cli/tableau/naming.py`. A physical table and
a SQL View sharing one relation name *inside a single datasource* cannot be fully
separated from the parsed representation — Tableau does not produce that shape; see
BL-284.

**Table TML emission (GENERATE mode only):** alongside the phased model TML,
`build-model` also writes a `.table.tml` per physical table, so the output directory
is import-ready and `ts tml lint --dir` can check model↔table cross-references — no
hand-assembly needed. `--database`/`-D` and `--schema`/`-s` set the emitted table(s)'
`db`/`schema` fields (empty is fine for offline emission + local lint; a later live
import supplies the real values).

- **Single-table datasources** (the common case): one `.table.tml` carrying every
  physical column.
- **Multi-table datasources**: one `.table.tml` per table, with columns assigned to
  their owning table. A column whose table ownership can't be resolved from the parse
  is left off every table and reported in the result JSON's `table_columns_unassigned`
  (plus a stderr warning) rather than guessed onto an arbitrary table — reconcile these
  manually before import.

Not emitted in `--dry-run` (stats only, no files written) or `--existing-guid` merge mode.

**Output:** One set of phased TML files per datasource, plus one `.table.tml` per
physical table (GENERATE mode):

```
output/
  my_model.phase_0.model.tml    # Base: tables, columns, joins, params — no formulas
  my_model.phase_1.model.tml    # Level 0 formulas (no cross-refs)
  my_model.phase_2.model.tml    # + Level 1 formulas (reference level 0)
  ...
  orders.table.tml              # GENERATE mode: one per physical table
  customers.table.tml
```

Stdout: JSON array with per-datasource stats (tables, columns, translated/skipped
formulas, rename map, phase count) plus, in GENERATE mode, `table_files` (paths
written), `tables_written` (count), and — for multi-table datasources only —
`table_columns_unassigned` (columns whose owning table couldn't be resolved).

---

### `ts aggregate signatures` / `recommend` / `profile` / `history` / `generate`

The aggregate-model advisor for the `ts-object-model-aggregates` skill (planned):
mines a Model's dependent Answers/Liveboards into query "signatures", generates and
ranks candidate aggregate grains, optionally profiles/reweights them against a live
Snowflake warehouse, and emits the DDL + TML to create one approved aggregate. Each
step writes to a shared working directory so the pipeline can be resumed or re-run
independently. Pure logic lives in `ts_cli/aggregate/` (`signatures.py`,
`measures.py`, `lattice.py`, `scoring.py`, `sqlgen.py`, `generate.py`, `history.py`);
this command group is the I/O shell.

#### `ts aggregate signatures`

Export the primary Model and its Answer/Liveboard dependents, and extract query
signatures (grouping columns, filters, date bucket) from each.

```bash
ts aggregate signatures --model abc-123 --out /tmp/agg --profile prod
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--model` | — | Primary Model GUID (required) |
| `--profile` / `-p` | `TS_PROFILE` env var | ThoughtSpot profile |
| `--out` | — | Output directory (required) |

**Output:** writes `<out>/model.tml.yaml` and `<out>/signatures.jsonl`. Stdout JSON:
`{"model_guid", "signatures", "full", "partial", "dependents", "export_failures"}` —
`partial` counts signatures whose source query couldn't be fully parsed;
`export_failures` counts dependents that failed to export (skipped, not fatal).

#### `ts aggregate recommend`

Generate candidate aggregate grains from the signatures and rank them with a
greedy marginal-gain selection.

```bash
ts aggregate recommend --dir /tmp/agg --max-select 10
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--dir` | — | Directory from `signatures` (required) |
| `--weights` | — | `weights.json` produced by `history`, to reweight signatures by observed query volume |
| `--base-rows` | — | Base (unaggregated) row count, enables cost-mode selection once at least one candidate is profiled |
| `--max-select` | `10` | Maximum number of candidates to select |
| `--tables-dir` | `<dir>/tables` | Directory of exported Table TMLs (Step 3's `<NAME>.tml.yaml` per `model_tables` entry) — read to detect base-table row-level security and surface per-candidate conflicts. A missing/empty directory is a no-op. |

**Output:** writes/updates `<dir>/candidates.json`. Stdout JSON: `{"mode",
"selected", "curve", "candidates", "excluded_unprofiled", "rls_conflicts"}` — `mode` is
`"cost"` once profiling data exists, else `"coverage"`; `excluded_unprofiled` lists
candidate ids skipped from cost-mode ranking because they have no `agg_rows` yet;
`rls_conflicts` (Task 23) lists candidate ids whose grain omits a base-table RLS filter
column — each also carries `rls: {required, missing}` + `rls_conflict: true` in
`candidates.json`; empty when no base table carries RLS at all.

#### `ts aggregate profile`

Measure base and per-candidate row counts, in connected or manual mode.

```bash
ts aggregate profile --dir /tmp/agg --tables-dir /tmp/agg/tables \
  --snowflake-profile my-sf --top-k 10

ts aggregate profile --dir /tmp/agg --tables-dir /tmp/agg/tables \
  --emit-sql /tmp/agg/profile.sql
ts aggregate profile --dir /tmp/agg --tables-dir /tmp/agg/tables \
  --results /tmp/agg/manual_counts.json
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--dir` | — | Directory from `signatures`/`recommend` (required) |
| `--tables-dir` | — | Directory of exported Table TMLs, one `<NAME>.tml.yaml` per `model_tables` entry (required) |
| `--snowflake-profile` | — | Connected mode: profile directly via a `ts-profile-snowflake` profile |
| `--emit-sql` | — | Manual mode: write a numbered profiling SQL script here instead of connecting |
| `--results` | — | Manual mode: ingest `{"base_rows": N, "candidates": {"cand_1": rows, ...}}` from a manual profiling run |
| `--top-k` | `10` | Profile only the top-K candidates by coverage |
| `--dialect` | `snowflake` | SQL dialect for generated statements |
| `--warehouse` | profile's `default_warehouse` | Connected mode: Snowflake warehouse |
| `--role` | profile's `default_role` | Connected mode: Snowflake role |
| `--model-guid` | — | Primary Model GUID — enables AgentQL-based profiling SQL per candidate (ThoughtSpot resolves joins correctly on role-playing/ambiguous-path dimensions; the built-in join walker can be wrong there). Omit to always use the built-in walker (pre-Task-18 default; no ThoughtSpot connection needed). |
| `--profile` / `-p` | `TS_PROFILE` env var | ThoughtSpot profile — used with `--model-guid` to call `ts agentql generate-sql`. Ignored if `--model-guid` is omitted. |
| `--no-spotql` | `false` | Even with `--model-guid`, use the built-in join walker directly |

The three modes are mutually exclusive: `--results` ingests, `--emit-sql` writes a
script (no connection), otherwise `--snowflake-profile` connects and profiles
directly. Each candidate's profiling SQL prefers AgentQL when `--model-guid` is
given (falling back to the built-in join walker on any failure); the base-row
count is always a plain single-table count either way. Candidates whose SELECT
can't be built deterministically by either path are skipped (reported, not
fatal) — the skill falls back to manual SQL for those.

**Output:** writes `agg_rows`/`base_rows` back into `<dir>/candidates.json`. Stdout
JSON varies by mode (`emitted`/`skipped`, `ingested`, or `base_rows`/`profiled`/`skipped`).

#### `ts aggregate history`

Mine Snowflake `QUERY_HISTORY` for the physical tables behind a Model into
signature weights, reflecting actual query volume rather than assuming every
dependent is queried equally.

```bash
ts aggregate history --dir /tmp/agg --snowflake-profile my-sf \
  --tables "SALES_FACT,DIM_CUSTOMER" --days 30
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--dir` | — | Directory from `signatures` (required) |
| `--snowflake-profile` | — | `ts-profile-snowflake` profile (required) |
| `--tables` | — | Comma-separated physical table names to match in query history (required) |
| `--days` | `30` | Lookback window in days |
| `--warehouse` | profile's `default_warehouse` | Snowflake warehouse |
| `--role` | profile's `default_role` | Snowflake role |

**Output:** writes `<dir>/weights.json`. Stdout: `{"history_rows",
"weighted_signatures"}`.

#### `ts aggregate generate`

Emit the DDL and TML for one approved candidate — never imports; the calling skill
gates each import separately.

**DDL SELECT source (default: AgentQL):** builds an AgentQL statement for the
candidate's grain and asks ThoughtSpot to compile it against the primary Model
(`--model-guid`/`--profile`) — this resolves joins against the full semantic
model, so it's correct on role-playing/ambiguous-path dimensions where the
built-in join walker (`sqlgen.build_select`) can silently be wrong. Falls back
to that walker automatically if AgentQL generation is unavailable or errors, or
always with `--no-spotql`; a fallback prints a stderr note that the result may
be wrong on such dimensions.

**RLS propagation (Task 23):** before anything is written, extracts row-level
security from the `--tables-dir` Table TMLs. It **fails closed** (`exit 1`, nothing
written) in two cases: (1) the `--tables-dir` didn't load a Table TML for every
`model_tables` entry, so RLS can't even be assessed (an empty/incomplete dir would
otherwise read as "no RLS" and emit an unsecured aggregate — a fail-open); or (2) any
base table carries `rls_rules` and the candidate's grain still omits a required filter
column. Otherwise the base rule(s) are remapped onto the aggregate's own grain columns
and attached to `table.tml.yaml`'s `table.rls_rules` (and `table_spec.json`'s
`rls_rules` key); a no-op only when the tables-dir fully covers the model and no covered
base table carries RLS. No dedicated flag for the force-add path — the calling skill
applies `ts_cli.aggregate.rls.add_rls_columns_to_candidate` directly to
`candidates.json` before calling `generate`, so `generate` just reads the
already-widened candidate.

```bash
ts aggregate generate --dir /tmp/agg --candidate cand_3 \
  --model-guid abc-123 --tables-dir /tmp/agg/tables \
  --db ANALYTICS --schema PUBLIC --connection-name "Snowflake Prod" \
  --profile prod --materialization auto
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--dir` | — | Directory from `recommend`/`profile` (required) |
| `--candidate` | — | Candidate id, e.g. `cand_3` (required) |
| `--model-guid` | — | Primary Model GUID, re-exported fresh to patch `aggregated_models` (required) |
| `--tables-dir` | — | Directory of exported Table TMLs (required) |
| `--db` | — | Target database for the aggregate table (required) |
| `--schema` | — | Target schema for the aggregate table (required) |
| `--connection-name` | — | ThoughtSpot connection display name (required) |
| `--profile` / `-p` | `TS_PROFILE` env var | ThoughtSpot profile (used to re-export the primary Model) |
| `--dialect` | `snowflake` | SQL dialect |
| `--materialization` | `auto` | `auto` \| `ctas` \| `dynamic` — a Snowflake dynamic table requires `--warehouse` |
| `--warehouse` | — | Warehouse for a dynamic table materialization |
| `--agg-name` | derived from root table + grain | Override the aggregate table/model base name |
| `--out-dir` | `<dir>/<candidate>` | Output directory |
| `--agg-model-guid` | — | Aggregate Model's GUID, once known (import `agg_model.tml.yaml` first, then pass its returned GUID here). Used as the `aggregated_models` association `id` — the aggregate Model and its backing Table share a name, so a name-based id is ambiguous (`DUPLICATE_OBJECT_FOUND` on a live cluster). Omit on the first, pre-import pass; a stderr warning flags the name-based fallback. |
| `--no-spotql` | `false` | Skip AgentQL SQL generation and use the built-in join walker directly — see the DDL SELECT source note above |

**Output:** writes `ddl.sql`, `table_spec.json`, `table.tml.yaml`,
`agg_model.tml.yaml`, and `primary_patched.tml.yaml` (the primary Model TML with the
new `aggregated_models` entry patched in) to `--out-dir`. Stdout: `{"candidate",
"aggregate_name", "files"}`.
### `ts tableau build-liveboard`

Emit Answer + tabbed-Liveboard TML deterministically from a parsed Tableau dashboard
spec — the codified replacement for the LLM-executed chart/liveboard prose templates
(SKILL.md Step 10). Role-aware axis layout (Columns→x, Color→series/color, Rows→pivot
rows, measures→y), a chart-type requirement floor (flags a chart that lacks the measures
it needs — never silently downgrades it), and overrides capture-and-replay (per-column
`format`, `client_state_v2`, the authoritative `custom_chart_config` for combos, and
`viz_style`). The ThoughtSpot-side emission is ported from the verified standalone Power BI
converter (`_answer_tml`/`_answer_tml_explicit`/`_liveboard_tml`).

```bash
ts tableau build-liveboard --input dashboard_spec.json --output-dir ./out
```

**Input** (`--input`): a JSON dashboard spec — see `build_from_spec` in
`ts_cli/tableau/liveboard.py` for the full shape:

```json
{
  "report_name": "Sales Report", "model_name": "Sales Model", "model_fqn": null,
  "measure_names": ["Total Sales"],
  "dashboards": [
    {"name": "Overview", "visuals": [
      {"title": "Sales by Region", "mark": "bar",
       "fields": [{"name": "Region", "shelf": "columns", "measure": false},
                  {"name": "Total Sales", "measure": true},
                  {"name": "Segment", "role": "Series"}],
       "tile": {"x": 0, "y": 0, "width": 6, "height": 8}}
    ]}
  ]
}
```

- Each field carries a Tableau `shelf` (`columns`/`rows`/`color`) — mapped to a
  canonical role — or an explicit `role` that wins over the shelf. `measure: true`
  columns always land on y.
- A visual may carry an `override` (verbatim answer spec) for anything the auto-builder
  can't express. `tile` is the Step 9c grid placement; omit it for a two-per-row layout.
- `extra_visuals[]` (top level) adds tiles that have no Tableau source visual.

**Two live-verified emission rules (v0.55.0):**
- **Bucketed dates** — a `bucket_tokens` entry like `{"Order Date": "[Order Date].monthly"}`
  puts the token in `search_query` but references the **resolved** output column
  (`Month(Order Date)`) in chart/axis/table — the raw name won't match the search output and
  errors `Invalid GUID string` on import. Bare (unbucketed) dates are fine by their raw name.
- **Combos** — emit `ADVANCED_LINE_COLUMN` + both measures on `axis`; ThoughtSpot auto-resolves
  line vs column. **Do not hand-author `custom_chart_config`** — its column refs are GUIDs
  (assigned after an answer exists), so a display-name config fails a fresh import. The command
  **drops** a display-name `custom_chart_config` and replays only a genuine captured
  (GUID-based) one. To pin an exact split: import → tune in UI → export → replay the exported
  config via the visual's `override`.

**Output:** writes `{report}.liveboard.tml` (with every answer embedded) to `--output-dir`.
Stdout: JSON `{report_name, n_answers, n_tabs, liveboard_file, visual_rows, page_rows}` —
`visual_rows`/`page_rows` feed the Step 12 migration report.

### `ts tableau verify`

Source↔output migration-fidelity gate: diffs the *parsed* Tableau workbook against the
*generated* Model TML to catch silent drops (a table/join/translatable formula the
workbook had but the TML doesn't) and mistranslations (a TML formula that barely
resembles its Tableau source) — the two failure classes a coverage count computed from
the TWB alone, or a server-side `VALIDATE_ONLY` import, cannot see (an import gate only
sees what was emitted; it has no idea what the source contained).

```bash
ts tableau verify --parse parsed.json --model out/orders.model.tml
```

| Flag | Required | Notes |
|---|---|---|
| `--parse`, `--input`, `-i` | yes | `ts tableau parse` output JSON (`--input` accepted as an alias, matching `build-liveboard`'s convention) |
| `--model`, `-m` | yes | The generated `*.model.tml` file to verify |
| `--table-name-map` | no | The map `build-model` was given: the parse's tables are renamed as build-model renamed them, so a mapped table is not read as dropped (and still is when the Model lacks its new name) |

Runs four checks (implemented in `ts_cli/tableau/verify.py::verify_conversion`, pure —
no Tableau/ThoughtSpot connection):

1. **structural** — datasources→model, physical tables/custom-SQL→`model_tables`, join
   counts, and a translatable/untranslatable formula split via
   `ts_cli/tableau/classify.py::classify_formulas` (so this can never disagree with
   `classify-formulas`/`build-model`). ERROR when a translatable formula, physical
   table, or custom-SQL relation is missing from the generated TML.
2. **formula_equivalence** — for each translatable formula, token-normalizes both the
   raw Tableau expression and its TML translation and scores an LCS-based similarity
   (MATCH ≥85%, PARTIAL 50–84%, LOW <50%, MISSING). PARTIAL/LOW are candidate
   mistranslations flagged for manual review.
3. **validity** — reuses `ts_cli/tml_lint.py::lint_tml` (the model invariants) — no invariant
   logic is re-implemented here. Model↔table-TML dangling-reference checking (a
   `columns[].column_id` that no longer resolves on its table TML) is a separate concern,
   covered by `ts tml lint --dir`.
4. **limitation_coverage** — reports how many untranslatable formulas were detected.
   Advisory only (`ts tableau verify` has no `--limitations`/report-list input today).

A formula tiered `UNTRANSLATABLE` by `classify_formulas` (geospatial, circular, orphan,
parameter-query, or genuinely untranslatable) is *expected* to be absent from
`model.formulas` and is never counted as a drop.

**Output:** the full report as JSON to stdout (`{"ok", "checks": [{"name", "severity",
"findings"}], "summary"}`); a human-readable summary to stderr. Exit code is non-zero if
any check carries an ERROR-severity finding.

---

## `ts qlik` — Qlik Sense → ThoughtSpot converter

Converts a Qlik Sense app into ThoughtSpot Table + Model TML and a tabbed
Liveboard. Mirrors the `ts tableau` converter's conventions: structured JSON to
stdout, diagnostics to stderr, pure conversion logic in `ts_cli.qlik`. Four
extraction modes, all producing the same IR that `build-model` / `build-liveboard`
consume:

| `--mode` | `<source>` | Live? | Options |
|---|---|---|---|
| `offline` (default) | a `.qvf` file (SQLite layout when present, else best-effort byte-scan) | no | — |
| `engine-artifacts` | a directory of JSON dumped by the headless-engine extractor | no | — |
| `qlik-cloud` | *(omit)* | yes | `--tenant <url>` + `--app-id <guid|name>` + `--api-key` (or `QLIK_API_KEY`) |
| `engine` | *(omit)* | yes | `--engine <ws-url>` + `--app-id <guid>` + optional repeatable `--header k=v` |

Offline extraction degrades gracefully — an opaque `.qvf` yields warnings,
never a crash. The two **live** modes (`qlik-cloud` REST + QIX, `engine`
JSON-RPC over websocket) require the optional extra:

```bash
pip install 'thoughtspot-cli[qlik]'    # adds websocket-client
pip install 'thoughtspot-cli[xlsx]'    # adds openpyxl, for `ts model dictionary --format xlsx`
```

Invoking a live mode without it fails with that exact remediation message. The
Qlik Cloud API key is read from `--api-key` or `QLIK_API_KEY` only — it is never
printed, echoed, or written to a file. For the live modes the positional
`<source>` is omitted; `qlik-cloud` requires `--tenant` + `--app-id`, `engine`
requires `--engine` + `--app-id`.

### `ts qlik parse`

Parse a Qlik app into a structured inventory JSON.

```bash
ts qlik parse App.qvf -o app.inventory.json
ts qlik parse ./engine-output -o app.inventory.json --mode engine-artifacts
ts qlik parse -o app.inventory.json --mode qlik-cloud \
  --tenant https://acme.us.qlikcloud.com --app-id <guid>   # QLIK_API_KEY in env
ts qlik parse -o app.inventory.json --mode engine \
  --engine wss://host/app --app-id <guid> --header "Authorization=Bearer <t>"
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--output`, `-o` | — | Output inventory JSON path (required) |
| `--mode` | `offline` | `offline` \| `engine-artifacts` \| `qlik-cloud` \| `engine` |
| `--tenant` | — | Qlik Cloud tenant URL (`qlik-cloud` mode) |
| `--app-id` | — | Qlik app GUID (`qlik-cloud`/`engine`); `qlik-cloud` also accepts an app name |
| `--api-key` | env `QLIK_API_KEY` | Qlik Cloud API key (`qlik-cloud` mode); never printed |
| `--engine` | — | Qlik Engine websocket URL, e.g. `wss://host/app` (`engine` mode) |
| `--header` | — | Extra websocket header `k=v` (`engine` mode); repeatable |

The `--mode` / `--tenant` / `--app-id` / `--api-key` / `--engine` / `--header`
flags apply identically to `build-model` and `build-liveboard` below.

**Output:** writes `{app_name, extraction_mode, connections, tables, columns,
measures, dimensions, variables, sheets, charts, counts, warnings}` to the
output file; prints the `counts` object to stdout, warnings to stderr.

### `ts qlik build-model`

Build import-ready Table TML(s) + Model TML + `mapping.json` from a Qlik app.
Translates Qlik master-measure expressions to ThoughtSpot formulas
(`[formula_<name>]` id-refs), honours the TML invariants (`db_column_name` on
every column, connection `name:` only, `formula_id` linkage, `aggregation:` in
`columns[]` only). Anything not faithfully translatable is flagged
`NEEDS REVIEW` in `mapping.json` with the original Qlik expression retained —
never silently downgraded.

```bash
ts qlik build-model App.qvf -c "Snowflake_Sales" --db SALES_DB --schema PUBLIC -o ./tml_out
ts qlik build-model App.qvf -c "Snowflake_Sales" --db DB --schema SCH -o ./tml_out \
  --model-name "Sales" --types wh_types.json
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--connection`, `-c` | — | ThoughtSpot connection display NAME, never a GUID (required) |
| `--db` | — | Warehouse database for the table TML(s) (required) |
| `--schema` | — | Warehouse schema for the table TML(s) (required) |
| `--output`, `-o` | — | Output directory for TML + `mapping.json` (required) |
| `--model-name` | Qlik app name | Model name |
| `--overrides` | — | JSON file whose top-level keys replace parsed IR values (hand-edited IR) |
| `--types` | — | JSON `{TABLE:{COLUMN:ts_type}}` of real warehouse types to avoid type guessing |
| `--mode` | `offline` | `offline` \| `engine-artifacts` \| `qlik-cloud` \| `engine` (+ the live-mode flags above) |

**Output:** writes `table.<name>.tml` (one per table), `model.<name>.tml`, and
`mapping.json` to the output directory; prints a counts summary JSON to stdout.

### `ts qlik build-liveboard`

Build an Answer + tabbed Liveboard from a Qlik app's sheets/charts — one tab per
Qlik sheet, each chart an embedded Answer whose search query is assembled from
its dimensions + measures. A Qlik viz type with no ThoughtSpot equivalent
defaults to a table and is flagged `NEEDS REVIEW`.

```bash
ts qlik build-liveboard App.qvf -o ./tml_out --model-name "Sales"
ts qlik build-liveboard App.qvf -o ./tml_out --model-name "Sales" \
  --model-fqn <model-guid> --report-name "Exec Dashboard"
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--output`, `-o` | — | Output directory for the Liveboard TML + `liveboard_mapping.json` (required) |
| `--model-name` | — | Name of the ThoughtSpot model the Answers query (required) |
| `--model-fqn` | — | GUID of the model (added as `fqn` on the Answer table refs) |
| `--report-name` | model name | Liveboard name |
| `--overrides` | — | JSON file whose top-level keys replace parsed IR values (hand-edited IR) |
| `--mode` | `offline` | `offline` \| `engine-artifacts` \| `qlik-cloud` \| `engine` (+ the live-mode flags above) |

**Output:** writes `liveboard.<name>.tml` and `liveboard_mapping.json` to the
output directory; prints a counts summary JSON to stdout.

---


## `ts sisense` — Sisense → ThoughtSpot converter

Offline: every subcommand reads a Sisense bundle JSON (`{dashboard, widgets, datamodel}`) from
disk. `parse` prints the inventory; `build-model` emits Table + Model TML and `mapping.json`;
`build-liveboard` emits the Liveboard. Skill: `agents/cli/ts-convert-from-sisense`.

### `ts sisense build-liveboard`

Two binding modes. Default: bind to the Model `build-model` generates (`--model-name`, the same
connection/database/schema options). `--target-model`: bind to an EXISTING Model through its
exported TML — fields resolve by table instance + column (role copies by name or by the
relation's foreign-key column), Sisense `count` becomes `unique count`, widget filters become
search filters, tab sets keep their active tab, titles become `custom_name`, rich text and
tab-set titles become note tiles, the layout becomes the tile grid, `--drill` dashboards become
details tables, and dashboard filters become chips with `excluded_visualizations`. Exported with
`--associated`, the Tables map warehouse column names onto renamed Table columns and give the
warehouse tables the binding is checked against. What is carried is decided by an allowlist on
both sides: every dashboard, widget, panel, filter and data-model setting it does not read, and
the Model's own filters, `join_progressive`, join types and column properties, are NEEDS REVIEW
in `migration-report.json` on every tile they affect.

```bash
ts tml export <model-guid> --include-obj-id --associated --profile myprofile > target-model.json
ts sisense build-liveboard --input bundle.json --target-model target-model.json --out out/ \
  --drill _drill_case_list.dash --overrides overrides.json
```

| Flag | Default | Description |
|---|---|---|
| `--input`, `-i` | required | Sisense bundle JSON |
| `--out`, `-o` | required | Output dir: `<name>.liveboard.tml` (+ `.answer.tml` per widget in default mode, `migration-report.json` in `--target-model` mode, whose `liveboard` names the board file this run wrote, or is null when it wrote none) |
| `--model-name` | — | Model the answers bind to; required without `--target-model` |
| `--target-model` | — | Model TML file — raw YAML/JSON, or the JSON `ts tml export` prints. Its root `obj_id` (`--include-obj-id`) is used for the viz binding |
| `--drill` | — | A jump-to-dashboard target's `.dash` or bundle JSON; repeatable |
| `--model-fqn` | — | Model GUID. In `--target-model` mode it is used when given, else the TML's `guid` |
| `--report-name` | dashboard title | Liveboard name |
| `--overrides` | — | JSON: `report_name`, and in `--target-model` mode `field_map` (`{"[Table.col]": "Model Column"}`, or `{"[Table.col]": {"<agg>": "Model Column", "": "Model Column"}}` keyed by Sisense aggregation, `""` for the plain column) `filter_map` (`{"[Table.col]": "<search fragment>"}` when every filter on that dim has one condition, else `{"[Table.col]": [{"when": <Sisense filter>, "search": "<fragment>"}]}`; `[column] op value` terms only, on a column that is neither a measure nor a date) and `connections` (`{"<Sisense connection>": "<ThoughtSpot connection>"}`). Overrides go through the same checks as a native binding |

**Output:** JSON summary on stdout (`answers`, `visuals_migrated`, `approximated`,
`merged_tabs`, `needs_review`, `filter_chips`, `liveboard`); each NEEDS REVIEW row is echoed to
stderr with its reason.

## Piping and scripting

All commands write JSON to stdout, making them easy to pipe into `jq` or Python:

```bash
# Get the GUID of a specific worksheet
ts metadata search --subtype WORKSHEET --name "%Retail%" \
  | jq -r '.[0].metadata_id'

# Export TML and extract the edoc string
ts tml export e61c7c4c-68a4-4174-b393-a0104ae3bd00 \
  | jq -r '.[0].edoc'

# Export and parse — get the model's formula list directly
ts tml export e61c7c4c-68a4-4174-b393-a0104ae3bd00 --fqn --parse \
  | jq '.[0].tml.model.formulas'

# Get all worksheet names
ts metadata search --subtype WORKSHEET --all \
  | jq -r '.[].metadata_name'
```

---

## `ts load` — Source data loading

### `ts load infer`

Infer table schemas from source data (CSV directory, Tableau download JSON, or manifest).

```
ts load infer --source <path>
```

**Options:**

| Flag | Description |
|---|---|
| `--source`, `-s` | Path to CSV directory, Tableau download JSON, or manifest JSON (required) |
| `--encoding` | CSV text encoding, decoded strictly (default `utf-8`; e.g. `cp1252`). An undecodable byte is refused, naming the file, line and byte, so a column name is never mangled |

Inference types an all-`0`/`1` column as `INTEGER`; only `true`/`false` text is `BOOLEAN`.
A data file named by a relative path in a source JSON is looked for next to the JSON and in
the working directory; if exactly one exists it is used, and if both exist and are
different files the source is refused as ambiguous.

**Output:** JSON with `source_type` and `tables[]` array containing `table_name`, `row_count`, `has_data`, `file` and `data_file` (the CSV's name and absolute path, for a table with data), and `columns[]` with `name`, `db_column_name`, `inferred_type`. The output is itself a valid `--source` for `ts load snowflake` and `ts load databricks`: edit the types, save it, and pass it back to load the CSVs with the reviewed schema.

### `ts load generate`

Generate synthetic sample data from a schema definition.

```
ts load generate --source schema.json --rows 500 --output ./generated/
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--source`, `-s` | — | Path to schema JSON or `ts load infer` output (required) |
| `--rows`, `-r` | `100` | Number of rows per table |
| `--output`, `-o` | `.` | Directory to write generated CSV files |

**Output:** JSON array of `{table_name, rows, file}` per generated table.

### `ts load snowflake`

Load CSV data into Snowflake tables. Auth via Snowflake profile (`~/.claude/snowflake-profiles.json`).

```
ts load snowflake --source ./csvs/ --profile Production \
    --database AGENT_SKILLS --schema SALES
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--source`, `-s` | — | Path to CSV directory, download JSON, or manifest (required) |
| `--profile`, `-p` | — | Snowflake profile name (required) |
| `--database`, `-d` | — | Target database (required) |
| `--schema` | — | Target schema (required) |
| `--if-exists` | `error` | Action when table exists: `error`, `skip`, `replace` |
| `--warehouse`, `-w` | from profile | Snowflake warehouse override |
| `--role`, `-r` | from profile | Snowflake role override |
| `--generate-sample` | `false` | Insert synthetic rows for every table (required for a schema-only source); the data files need not exist |
| `--rows` | `100` | Rows to generate per table (with `--generate-sample`; a table's own `rows` overrides it) |

Each table's CSV is its resolved `data_file` — the same file `ts load databricks` reads for the
same `--source` (see `ts load infer`). CSVs are decoded strictly as UTF-8 at inference. A table
with data whose CSV cannot be read is refused rather than created empty. `--generate-sample`
replaces every table's rows with synthetic ones and names each table on stderr. Where it
differs from `ts load databricks` is listed under that command.

**Output:** JSON with `database`, `schema`, `profile`, and `tables[]` array containing `table_name`, `status`, `rows_loaded`, `columns`, `source_file`, and `data` (`source` or `synthetic`).

### `ts load databricks`

Provision table(s) in a Databricks `catalog.schema` (Unity Catalog) and load their rows, so a
ThoughtSpot Databricks connection can bind a model over them. Auth via a Databricks profile in
`~/.claude/databricks-profiles.json` (`dbx_profile`, `sql_warehouse_http_path`, `catalog`,
`schema`); the token lives in `~/.databrickscfg` (`databricks auth login`), never in the
profile file. Execution goes through the `databricks` CLI's SQL Statement Execution API.

```
ts load databricks --source ./csvs/ --profile Production --catalog main --schema sales
ts load databricks --source ./schema.json --profile Production --catalog main --schema sales
ts load databricks --source ./schema_only.json --profile Production --catalog main \
    --schema sales --generate-sample --rows 200
```

Infers the schema from `--source`, then `CREATE TABLE` (Delta **column mapping** enabled —
preserves column names with spaces/special chars like `Order Date` 1:1) + batched `INSERT`.
`--source` may also be `ts load infer` output, edited in a schema review: each table in it
carries `data_file`, the absolute path of the CSV it was inferred from, and that CSV's rows
are loaded with the reviewed types (see `ts load infer` for how a relative path resolves).

- **A table with a data file** gets **that file's own rows**. The file is decoded strictly
  (UTF-8 by default, a byte-order mark dropped; `--encoding cp1252` for another encoding), and
  a byte that does not decode is refused, naming the file, line and byte. CSV columns are
  matched to the schema by header name in three passes — exact, then case-insensitive, then
  with both sides sanitised (`Order  Date` = `Order Date`) — each over headers no earlier pass
  took. When names still do not match, columns are taken by position, unless a name that did
  match sits at a different position, which is refused.
- **A table without a data file** is refused, as `ts load snowflake` refuses a schema-only
  source, unless `--generate-sample` is passed. `--generate-sample` inserts **synthetic rows
  for every table** (both loaders), a table's own `rows` overriding `--rows`, and each gets
  a `NOTICE: … SYNTHETIC rows` line on stderr. It reads no source rows, so the data files
  need not exist.
- **Values** are typed per column: an empty cell is `NULL`; strings are backslash-escaped
  (Databricks reads a doubled quote `''` as two concatenated literals, dropping the quote).
  An integer column is BIGINT, or **DECIMAL(38,0)** when any value is outside BIGINT
  (Databricks would silently wrap it); a value with more than 38 digits, or a decimal in an
  integer column (inference samples only the first 1000 rows), is refused. A DOUBLE must be
  finite, a DATE a real day, a TIMESTAMP one of the ISO forms Databricks accepts with an
  offset within ±18:00. Backticks inside catalog, schema, table and column names are doubled.
- **Planning, before anything is created,** checks that each CSV decodes; that its header
  matches the schema; that every value fits its column type (above); that no two tables load
  as one table name, no two columns as one column name, and every table name has a letter
  or digit; and, with the default `--if-exists error`, that no target table exists. It does
  **not** check permissions, warehouse errors, or that an existing table's column types
  match the CSV (with `--if-exists append`): Databricks silently converts numeric→numeric
  and TIMESTAMP→DATE on insert, so a decimal appended into a `BIGINT` column is stored
  truncated. Append only into a table this loader created from the same schema. A
  permissions or warehouse failure stops the load part-way, and the
  command prints, per table, what was written and how to recover: re-run with
  `--if-exists replace` for a table this run created; for a table that existed before an
  append, `RESTORE TABLE … TO VERSION AS OF <version>` (the version recorded before the
  load; `DESCRIBE HISTORY` lists them) or a manual `DELETE` — never `--if-exists replace`,
  which would drop the rows that were there before. A table nothing was appended to is
  reported unchanged.
- **An existing table** is refused by default (`--if-exists error`), appended to with
  `--if-exists append`, or recreated with `--if-exists replace` (`--replace` is an alias).

Each `INSERT` holds at most `--batch` rows and about 1 MiB of SQL.

**Where it differs from `ts load snowflake`.** Snowflake loads with `COPY INTO` and its
defaults, so these behave differently (both loaders give `--generate-sample` and a table's
own `rows` the same meaning):

| Case | `ts load databricks` | `ts load snowflake` |
|---|---|---|
| A manifest table with no data file, others with one | refused unless `--generate-sample` | refused unless `--generate-sample` |
| Integer column | `BIGINT`, or `DECIMAL(38,0)` when a value exceeds BIGINT | `INTEGER` (`NUMBER(38,0)`) |
| `NUMBER(p,s)` with `s > 0`, `FLOAT` | `DOUBLE` | as declared |
| TIMESTAMP with an offset | converted to a UTC instant | `TIMESTAMP` is `TIMESTAMP_NTZ` by default, which drops the offset (verified) |
| `--if-exists` | `error`, `append`, `replace` | `error`, `skip`, `replace` |
| A short row (fewer cells than the header) | missing cells are `NULL` | the load fails (column-count mismatch) |
| A blank line | skipped; in a one-column CSV, a `NULL` value | not skipped |
| `\N` | the two characters `\N` | `NULL` (`NULL_IF` default) |
| A quoted empty field `""` | `NULL`, the same as an empty one | an empty string |
| Header order | matched by name, then by position | by position |
| Encoding | `--encoding`, decoded strictly | UTF-8 only, decoded strictly at inference |
| An invalid value | refused at planning, before anything is created | the file's `COPY INTO` fails after the table is created |

| Flag | Default | Description |
|---|---|---|
| `--source`, `-s` | — | CSV directory, Tableau download JSON, manifest JSON, or `ts load infer` output (required) |
| `--profile`, `-p` | — | Databricks profile name (required) |
| `--catalog` / `--schema` | from profile | Override target catalog/schema |
| `--generate-sample` | `false` | Insert synthetic rows for every table (required for a table with no data file) |
| `--rows`, `-r` | `100` | Synthetic rows per table (with `--generate-sample`) |
| `--seed` | `42` | Deterministic synthetic-data seed |
| `--batch` | `200` | Max rows per `INSERT` statement |
| `--if-exists` | `error` | When a table exists: `error`, `append` or `replace` |
| `--replace` | `false` | Alias for `--if-exists replace` |
| `--encoding` | `utf-8` | CSV text encoding, decoded strictly (e.g. `cp1252`) |

**Output:** JSON with `loaded[]` (`table`, `rows` — the rows actually inserted, `data` —
`source` or `synthetic`, `source_file`), `catalog`, `schema`, `warehouse_id`.

> **Connection caveat (live-verified):** for a ThoughtSpot model to bind to the new table, the
> connection must expose it. A **SERVICE_ACCOUNT** Databricks connection introspects it
> automatically; an **OAuth/PKCE** connection returns an empty API hierarchy (a ThoughtSpot
> limitation), so the new table must be **selected in the ThoughtSpot connection editor (UI)**
> before `ts tables create` / model build can reference it.

### `ts powerbi parse` / `build-model` / `build-liveboard` / `build-timeintel`

The Power BI (`.pbip`) to ThoughtSpot converter for the `ts-convert-from-powerbi` skill.
Mirrors the Tableau converter: `parse` reads the project into structured JSON, `build-model`
emits import-ready Table + Model TML (DAX translated to ThoughtSpot formulas), and
`build-liveboard` emits Answer + tabbed-Liveboard TML from the report pages. The
ThoughtSpot-side emission reuses the shared `dump_tml_yaml` and `tableau.liveboard.build_from_spec`,
so both BI converters produce identical TML shapes. Pure conversion logic lives in
`ts_cli/powerbi/*`; only I/O and typer wiring live in `commands/powerbi.py`.

#### `ts powerbi parse`

Parse a `.pbip` project (TMDL semantic model + PBIR report) into structured JSON:
tables/columns/measures/relationships and pages/visuals. Anything the parser cannot
confidently read is listed under `warnings` rather than guessed.

```bash
ts powerbi parse ./MyReport.pbip --output parsed.json
```

| Flag | Required | Description |
|---|---|---|
| `pbip_dir` (arg) | yes | Path to the `.pbip` project folder |
| `--output`, `-o` | yes | Output parsed JSON path |

Stdout: JSON `counts` object (pipeable). Warnings go to stderr.

#### `ts powerbi build-model`

Build Table + Model TML (and `mapping.json`) from a `.pbip`. Parses the project, translates
DAX to ThoughtSpot formulas (`[formula_<name>]` id-refs, topo-sorted), emits joins with the
real relationship cardinality, honours `summarizeBy` for AVG-vs-SUM, and enables Spotter.
The connection block carries `name:` only (never `fqn:`).

```bash
ts powerbi build-model ./MyReport.pbip \
  --connection "MY_CONNECTION" \
  --db WAREHOUSE_DB --schema WAREHOUSE_SCHEMA \
  --output ./tml_out \
  --model-name "My Model"
```

| Flag | Required | Description |
|---|---|---|
| `pbip_dir` (arg) | yes | Path to the `.pbip` project folder |
| `--connection`, `-c` | yes | ThoughtSpot connection display name the tables bind to |
| `--db` | yes | Warehouse database |
| `--schema` | yes | Warehouse schema |
| `--output`, `-o` | yes | Output dir for `.tml` + `mapping.json` |
| `--model-name` | no | Name for the generated Model (default: derived) |
| `--join-type` | no | Join type for relationships (default: `LEFT_OUTER`, keeps fact rows) |
| `--overrides` | no | `overrides.json` (hand-authored `ts_formula` / connection / `table_map` / parameters) |
| `--lower-db-table` | no | Lowercase `db_table` (Databricks folds unquoted names) |

Stdout: JSON counts (`tables`, `model`, `measures`, `migrated`, `approximated`,
`needs_review`). A measure whose DAX cannot be translated is flagged `NEEDS REVIEW`
(never silently downgraded). `mapping.json` records per-object status + notes.

#### `ts powerbi build-liveboard`

Emit Answer + tabbed-Liveboard TML from a `.pbip`'s report pages, reusing the shared
`build_from_spec` (role-aware axes: Category to x, Series to color, Rows/Columns to pivot,
measures to y; chart-needs floor; override capture-and-replay). Report pages become tabs in
PBI `pageOrder`; a Tooltip page is dropped, not a tab.

```bash
ts powerbi build-liveboard ./MyReport.pbip \
  --output ./tml_out \
  --model-name "My Model" \
  --model-fqn <model-guid>
```

| Flag | Required | Description |
|---|---|---|
| `pbip_dir` (arg) | yes | Path to the `.pbip` project folder |
| `--output`, `-o` | yes | Directory for the emitted `.liveboard.tml` |
| `--model-name` | yes | Model name the answers bind to (must match `build-model`) |
| `--model-fqn` | no | Model GUID to bind to (optional; more robust than name) |
| `--report-name` | no | Liveboard name (default: derived from model) |
| `--connection`, `-c` | no | Connection name (for the in-memory model build) |
| `--db` / `--schema` | no | Warehouse db/schema (for the in-memory model build) |
| `--overrides` | no | `overrides.json` (explicit answers / extra_visuals) |

Stdout: JSON counts (`report_name`, `answers`, `tabs`, `visuals_migrated`,
`approximated`, `needs_review`, `liveboard`). A chart type with no faithful ThoughtSpot
equivalent is emitted as its nearest approximation and flagged `Approximated` or
`NEEDS REVIEW`, matching the Tableau path's "flag, never downgrade" contract.

#### `ts powerbi build-timeintel`

Rebuild flagged SAMEPERIODLASTYEAR / YoY measures as **Reference-Date `sum_if` measures** — the
one time-intelligence pattern verified live (`worked-examples/powerbi/sply-parameter.md`). Power
BI time-intelligence has no 1:1 ThoughtSpot formula, so `build-model` flags those measures NEEDS
REVIEW; this emits a `Reference Date` parameter plus, per base measure, a reference-year / SPLY /
YoY / YoY% formula. It is **measure-based**, so the liveboard tiles that reference them render —
unlike a hand-authored period-comparison tile, whose resolved column structure fails at render
with "No data source found". Run it in Step 3 (before the liveboard), re-import, then verify the
numbers against the source. It never invents numbers.

```bash
ts powerbi build-timeintel --specs timeintel.json --date-column "Date" --model out/my.model.tml
```

`timeintel.json`:
```json
[{"base_name": "New Hires", "base_expr": "[formula_isNewHire]",
  "sply_name": "New Hires SPLY", "yoy_name": "New Hires YoY", "yoy_pct_name": "New Hires YoY %"}]
```

| Flag | Required | Description |
|---|---|---|
| `--specs` | yes | JSON list of `{base_name, base_expr, [sply_name, yoy_name, yoy_pct_name]}`. `base_expr` is the base measure's row-level body (from `mapping.json`) |
| `--date-column` | yes | Model date column the year-offset compares against |
| `--model` | no | Model TML to merge the parameter + measures into (writes back). Omit to print the fragment for manual merge |
| `--ref-date` | no | `Reference Date` parameter default, `MM/DD/YYYY` (default `12/31/2024`) |

Stdout: JSON `{measures_emitted, parameter, formulas, columns, model_updated, review}`. `review`
lists one human-verify note per emitted comparison set (and any spec skipped for a missing
`base_expr`, never guessed).

---

### `ts snowflake diff`

Diff two Semantic-View-adjacent column maps and print a change set. Codifies the
Mode-C diff helper that both `ts-convert-to-snowflake-sv` and
`ts-convert-from-snowflake-sv` previously duplicated as inline Python (BL-063
codification quick win). No Snowflake or ThoughtSpot connection needed — pure local
comparison.

```bash
ts snowflake diff --current existing_sv_cols.json --new generated_sv_cols.json
```

`--current`/`--new` are JSON files shaped:

```json
{
  "COLUMN_NAME": {
    "expr": "SQL or ThoughtSpot formula text",
    "description": "optional",
    "synonyms": ["optional", "list"]
  }
}
```

`expr` is compared with a stash-then-normalise algorithm (`normalise_expr` /
`exprs_differ` in `ts_cli/snowflake_ops.py`) that survives whitespace/case
differences while preserving double-quoted SQL identifiers and ThoughtSpot
`[bracket]`/`{brace}` references verbatim — the same function works whether both
sides are SQL (to-side) or already-translated ThoughtSpot formula text (from-side).
Any SV-SQL-to-ThoughtSpot-formula translation must happen in the skill **before**
the column maps are written to these files — this command only compares whatever
expression text it is given, it never translates.

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--current` | — | Path to a JSON file describing the CURRENT column map (required) |
| `--new` | — | Path to a JSON file describing the NEW column map (required) |
| `--ignore-empty-new-description` | `false` | Only flag a description change when the NEW description is non-empty (from-side behaviour). Default flags any difference, including the new description going blank (to-side behaviour) |

**Output:** the change_set JSON to stdout —
`{new_columns, removed_columns, modified_expressions, modified_descriptions, modified_synonyms}`.
`modified_synonyms` is only populated for a column when BOTH sides supply a
`"synonyms"` key — a column map that never tracks synonyms naturally produces an
empty list. Diagnostic counts go to stderr.

```bash
ts snowflake diff --current model_cols.json --new sv_cols_translated.json \
  --ignore-empty-new-description
```

---

### `ts snowflake lint-ddl`

Lint a `CREATE SEMANTIC VIEW` DDL string for the deterministic subset of the
`ts-convert-to-snowflake-sv` Step 11 checklist — the structural checks with no
semantic judgment involved. No Snowflake or ThoughtSpot connection needed; pure
local structural check (parses `tables()`/`relationships()`/`dimensions()`/`metrics()`
via balanced-parenthesis scanning).

```bash
ts snowflake lint-ddl generated_sv.sql
cat generated_sv.sql | ts snowflake lint-ddl
```

Checks (see `agents/cli/ts-convert-to-snowflake-sv/SKILL.md` Step 11 for the full
15-item checklist — everything not in this table is intentionally left as a manual
review step, since it requires semantic judgment or a reserved-word list broad
enough to risk false positives):

| Check | Severity | What it catches |
|---|---|---|
| `identifier-format` | error | View name or a dimension/metric/table alias doesn't match `^[A-Za-z_][A-Za-z0-9_]*$` |
| `duplicate-alias` | error | The same dimension/metric alias declared more than once (aliases must be globally unique across the view) |
| `undeclared-table` | error | A table referenced in `relationships()`, `dimensions()`, or `metrics()` isn't declared in `tables()` |
| `metric-forward-reference` | error | A metric expression references another metric alias that isn't defined *earlier* in the `metrics()` clause |
| `untranslatable-placeholder` | error | Leftover `-- TODO` or `CAST(NULL AS TEXT)` placeholder text |
| `unescaped-comment-quote` | warning | A `comment='...'` value that looks like it has an unescaped embedded apostrophe (moderate-confidence heuristic) |

**Options:**

| Argument | Default | Description |
|---|---|---|
| `FILE` | stdin | Path to a `.sql` file containing the DDL. Reads stdin if omitted |

**Output:** a JSON array of findings to stdout —
`[{"severity": "error"|"warning", "check": "<slug>", "message": str, "detail": str}, ...]`.
A human-readable summary goes to stderr.

**Exit code** is `1` if any `error`-severity finding is present, else `0` — so it
composes with `&&` to gate on a clean lint before creating the view:

```bash
ts snowflake lint-ddl generated_sv.sql && echo "clean, proceeding"
```

### `ts snowflake exec`

Execute a `.sql` template (or inline query) against a Snowflake profile. Backs
the `ts-recipe-formula-*-snowflake` skills, which keep their UDF DDL in
`references/*.sql` files instead of markdown fences the agent retypes each run.
Works with both `python` and `cli` profile methods and reuses the same connector
as `ts load` (so credentials never drift).

```bash
ts snowflake exec -f references/business-day-udfs.sql --sf-profile PROD \
  --var target_db=ANALYTICS --var target_schema=PUBLIC
ts snowflake exec -q "SELECT ANALYTICS.PUBLIC.get_business_days_clamped(
  '2026-01-05'::TIMESTAMP, '2026-01-09'::TIMESTAMP, FALSE)" --sf-profile PROD
```

| Option | Default | Description |
|---|---|---|
| `--file` / `-f` | — | Path to a `.sql` file to execute |
| `--query` / `-q` | — | Inline SQL (mutually exclusive with `--file`); reads stdin if neither is given |
| `--sf-profile` | *(required)* | Snowflake profile name from `~/.claude/snowflake-profiles.json` |
| `--var` | — | Placeholder substitution as `name=value` (repeatable); fills `{name}` tokens in the SQL |
| `--warehouse` / `-w` | profile `default_warehouse` | Warehouse override |
| `--role` / `-r` | profile `default_role` | Role override |

`{name}` placeholders are filled from `--var` before execution; any placeholder
left without a value aborts the run rather than shipping a literal
`{target_schema}` to Snowflake. Statements run in file order and stop at the
first error (so a dependent UDF is not created after the function it references
failed).

**Output:** JSON to stdout — `{"profile", "method", "statement_count",
"results": [{"rows": [...]}, ...], "rows": <last result set's rows>}`. The
top-level `rows` is a convenience for single-query verifies. Diagnostics go to
stderr.

### `ts snowflake parse-sv`

Parse a Snowflake Semantic View DDL string (from `GET_DDL('SEMANTIC_VIEW', ...)`)
into structured JSON for the `ts-convert-from-snowflake-sv` skill. Codifies
Step 4: tables (aliases, PKs, range constraints, subquery sources), relationships
(equi/range/asof), dimensions, metrics (semi-additive, window, USING), facts,
custom instructions, verified queries, and extension JSON.

```bash
ts snowflake parse-sv sv.sql --output parsed.json
cat sv.sql | ts snowflake parse-sv - --output parsed.json
```

| Option | Default | Description |
|---|---|---|
| `ddl_file` | *(required)* | Path to a DDL file, or `-` for stdin |
| `--output` / `-o` | *(required)* | Output JSON path |

Exits 1 when `unsupported[]` is non-empty (list on stderr; JSON still written).
Emits BL-100 prerequisite warnings for `sample_values`/`is_enum` (DDL clause
shape unverified against live `GET_DDL`).

**Output:** JSON to the `--output` file — `{"view_name", "database", "schema",
"name", "comment", "tables", "relationships", "dimensions", "metrics", "facts",
"custom_instructions", "verified_queries", "extension", "warnings",
"unsupported"}`. Summary line to stderr.

---

### `ts snowflake translate-formulas`

Translate Snowflake SQL formulas from a parsed Semantic View (output of
`ts snowflake parse-sv`) into ThoughtSpot formula syntax. Codifies
ts-convert-from-snowflake-sv SKILL.md Step 9: identifier resolution,
function mapping (DATEDIFF/DATEADD/CASE/CAST/DIV0/COUNT_IF/window functions),
column classification (ATTRIBUTE/MEASURE, column/formula), semi-additive
wrapping (last_value/first_value), and USING relationship group_aggregate.

```bash
ts snowflake translate-formulas --input parsed.json --output translated.json
```

| Option | Default | Description |
|---|---|---|
| `--input` / `-i` | *(required)* | Path to parsed SV JSON from `parse-sv` |
| `--output` / `-o` | *(required)* | Output translated JSON path |

**Output:** JSON to the `--output` file — `{"translated": [...],
"skipped": [...], "stats": {"total", "translated", "skipped"}}`.
Each translated entry: `{name, role, output_kind, column_type, table,
column, ts_expr, aggregation, comment, synonyms, is_private, annotations}`.
A formula calling a week-dependent function carries the shared Monday-week-start
advisory (`formula_week.week_start_note`, BL-334 item 2) in `annotations`.
Stats JSON to stdout; skipped entries and diagnostics to stderr.

---

### `ts snowflake introspect`

Query Snowflake INFORMATION_SCHEMA for the source tables referenced by a parsed
Semantic View and build the artifacts the downstream pipeline needs. Codifies
ts-convert-from-snowflake-sv Steps 6A–6C: Snowflake type → ThoughtSpot type
mapping, tables-spec assembly for `ts tables create`, and a tables map for
`ts snowflake build-model`.

```bash
ts snowflake introspect --parsed parsed.json --sf-profile PROD \
  --connection-name "My Snowflake" --output-dir ./output
cat output/tables-spec.json | ts tables create --profile my-ts
ts snowflake build-model --tables output/tables.json ...
```

| Option | Default | Description |
|---|---|---|
| `--parsed` | *(required)* | Path to parsed SV JSON from `parse-sv` |
| `--sf-profile` | *(required)* | Snowflake profile name |
| `--connection-name` | *(required)* | ThoughtSpot connection display name (stamped on every table spec) |
| `--output-dir` | *(required)* | Directory for `tables-spec.json` and `tables.json` |
| `--warehouse` | profile default | Warehouse override |
| `--role` | profile default | Role override |

**Outputs:**
- `tables-spec.json` — JSON array for `ts tables create` stdin
- `tables.json` — `{alias: {name}}` map for `ts snowflake build-model --tables`
  (enrich with GUIDs from `ts tables create` output before calling build-model)

**Output (stdout):** JSON summary — `{tables, total_columns, warnings,
tables_spec_file, tables_map_file, connection_name}`.

---

### `ts snowflake build-model`

Assemble a ThoughtSpot Model TML from the outputs of `ts snowflake parse-sv` and
`ts snowflake translate-formulas`, then import it via two-pass import. Codifies
ts-convert-from-snowflake-sv SKILL.md Steps 10–11: inline Scenario B joins
(equi/range/ASOF), SV synonym→display name, private column handling, fact table
detection, and the two-pass import flow (structure-only → GUID capture → full
model with formulas + `--no-create-new`).

```bash
ts snowflake build-model \
  --parsed parsed.json --translated translated.json \
  --tables tables.json --model-name "Sales Model" \
  --sv-fqn DB.SCHEMA.SALES_SV --profile my-ts \
  --output-dir ./output
```

| Option | Default | Description |
|---|---|---|
| `--parsed` | *(required)* | Path to parsed SV JSON from `parse-sv` |
| `--translated` | *(required)* | Path to translated JSON from `translate-formulas` |
| `--tables` | *(required)* | Path to tables JSON map (`{alias: {name, fqn}}` or `{alias: name}`), or the literal `auto` — see below |
| `--model-name` | *(required)* | Display name for the ThoughtSpot model |
| `--output-dir` | *(required)* | Directory to write the model TML YAML file |
| `--sv-fqn` | — | Fully-qualified SV name for the model description |
| `--spotter-enabled` / `--no-spotter-enabled` | enabled | Enable/disable Spotter (AI search) on the model |
| `--existing-guid` | — | GUID of an existing model to update (skips phase 1 create) |
| `--profile` | — | ThoughtSpot profile for import |
| `--dry-run` | `false` | Write TML files only, skip import |

**Output:** JSON summary to stdout — `{model_name, model_guid, formula_count,
attribute_count, measure_count, phase1, phase2, tml_path, build_info}`, plus
`reselected_columns: {columns, reason}` when a table's only column became a distinct-count
formula and its key was selected again as an attribute (BL-447).
Phase 1 is skipped when `--existing-guid` is supplied or when the model has no
formulas.

**`--tables auto`** (BL-205) derives the map from `--parsed` instead of reading a file,
using the alias and physical name the parse already carries. It exists so a Semantic View
can be turned into a Model TML — and from there an ERD, via `/ts-object-model-erd` Step
1.5 — with no warehouse round-trip and no ThoughtSpot profile. The derived map carries no
GUIDs, so `--profile` is **refused** with it; supply a real map to import. Only the exact
string `auto` opts in, so a mistyped path stays an error rather than silently becoming a
derived map.

---

### `ts snowflake build-sv`

Build a Snowflake Semantic View DDL from exported ThoughtSpot Model + Table TMLs.
Codifies ts-convert-to-snowflake-sv Steps 5–8: column_id resolution to physical
column names, classification (dimension/metric/time_dimension), `to_snake`
aliasing, relationship naming with collision avoidance, metric topological
ordering, DDL assembly with tables/relationships/dimensions/metrics clauses, and
Cortex Analyst extension JSON.

```bash
ts tml export {model_guid} --associated --split-dir ./export
ts snowflake build-sv --model export/model.json \
  --tables-dir export/ --sv-name DB.SCHEMA.MY_SV \
  --output my_sv.sql
```

| Option | Default | Description |
|---|---|---|
| `--model` | *(required)* | Path to Model TML JSON (from `ts tml export --parse`) |
| `--tables-dir` | *(required)* | Directory with Table TML JSON files |
| `--sv-name` | *(required)* | Fully-qualified SV name (e.g. `DB.SCHEMA.MY_SV`) |
| `--output` | *(required)* | Output `.sql` file path |
| `--formulas` | — | Pre-translated formulas JSON (`{formula_id: {expr, kind}}`) |

Formulas without a matching entry in `--formulas` are omitted from the DDL
and logged as skipped. Join type/cardinality attributes are dropped (logged as
unmapped). Pipe the output to `ts snowflake lint-ddl` for validation, then
`ts snowflake exec` to create the view.

**Output (stdout):** JSON summary — `{sv_name, ddl_file, dimensions,
time_dimensions, metrics, relationship_count, skipped_formulas,
dropped_join_attrs, unmapped_properties}`.

---

### `ts databricks parse-mv`

Parse a Databricks Metric View YAML definition (v0.1 or v1.1) into structured
JSON for the `ts-convert-from-databricks-mv` skill. Offline — the YAML is
fetched beforehand via the external `databricks` CLI (`DESCRIBE TABLE
EXTENDED`, `View Text` row).

```bash
ts databricks parse-mv mv.yaml --output parsed.json
cat mv.yaml | ts databricks parse-mv - --output parsed.json
```

Covers: version routing (`0.1`/`1.1` normalized to one shape), source-form
classification (table FQN / parenthesized SQL / bare SQL — FQNs carry
`needs_live_check: true` because MV-on-MV cannot be ruled out offline),
`fields:`/`dimensions:` alias, dimension classification
(direct/computed/LOD-window), measure classification (simple / COUNT
DISTINCT / COUNT(*) / conditional FILTER / cross-measure / complex /
windowed with all five `range` values + `inclusive|exclusive` anchor +
`offset`), nested `joins:` walk (`on`/`using` XOR, `cardinality:`/`rely:`
precedence), `materialization:` pass-through, global `filter:`.

Exit codes: `0` = parsed clean (warnings, if any, on stderr); `1` = one or
more `unsupported[]` constructs (listed on stderr; JSON still written), or
the input file is missing or unreadable (no JSON written).
Every `trailing`/`leading` window measure gets `density_check_required:
true` plus a stderr WARNING — Databricks date-interval frames vs
ThoughtSpot row-positional `moving_sum` diverge on gapped data (BL-098).

### `ts databricks translate-formulas`

Translate a `parse-mv` result into ThoughtSpot formula text for the
`ts-convert-from-databricks-mv` skill. Deterministic — no LLM in the loop:
dot-path column resolution, the `ts-databricks-formula-translation.md`
function map, conditional (`FILTER (WHERE …)`) aggregates, LOD `group_aggregate`
windows, the full window decision tree (trailing/leading/cumulative/current,
post-PR-1 corrected forms), cross-measure (`MEASURE()`/`ANY_VALUE()`)
inlining in dependency order (Databricks needs no phased import), and
JSON colon-path access (`col:a.b`, `parse_json(col):a.b`) rewritten to a
`get_json_object` pass-through (ThoughtSpot rejects the colon syntax).

```bash
ts databricks translate-formulas \
  --input parsed.json \
  --output translated.json \
  --tables '{"source": "TRANSACTIONS", "orders": "DM_ORDER"}'
```

| Option | Required | Meaning |
|---|---|---|
| `--input` / `-i` | yes | `parsed.json` produced by `ts databricks parse-mv` |
| `--output` / `-o` | yes | Output path for the translated formulas JSON |
| `--tables` / `-t` | yes | JSON object mapping MV alias paths to ThoughtSpot table names — a `"source"` key is required (the MV's base table alias); nested join aliases (e.g. `"orders.customers"`) map to their joined ThoughtSpot table. Or the literal `auto` to derive the whole map from `--input` (BL-205) |
| `--allow-row-lag` | no | Emit period-comparison windows (`range: current` + `offset:`) as the `moving_sum` row-lag **approximation** instead of skipping them (BL-322). Off by default: the approximation is correct only when the query is grouped by exactly the window's order dimension with every period present — at any other grain it returns NULL or a plausible wrong number with no warning. Each emitted measure carries a `row_lag_approximation` annotation |

**Output:** `{"translated": [...], "skipped": [...], "filter": {...}|null,
"dependency_dag": {...}, "window_measures": [...], "stats": {"total":
n, "translated": n, "skipped": n}}`. Every dimension/measure lands in
`translated[]` (with `ts_expr`/`table`+`column`, `aggregation`, and any
`annotations`) or `skipped[]` (with a `reason` string) — nothing is silently
dropped.
A formula calling a week-dependent function carries an annotation of kind
`week_start_assumption` (the shared Monday-week-start advisory, BL-334 item 2), computed
after cross-measure inlining; the `filter` entry has the same `annotations` field.
Other annotation kinds: `whole_table_lod` on an `AGG(expr) OVER ()` dimension
(BL-635); `order_by_int_key` on a window ordered by a date built from an integer key
(BL-634); `subquery_passthrough` on a dimension comparing a row to a whole-table
dimension, emitted as a `sql_bool_op` scalar subquery that names the source table and
repeats the MV filter (BL-638; also printed to stderr as a NOTE); and
`pending_verification` on a measure that reads a whole-table dimension.

Exit codes: `0` — every dimension/measure was processed, whether translated
or skipped (skips are a reported outcome via `skipped[]`, not a failure);
`1` — the `--input`/`--tables` file is missing or unreadable, or `--tables`
is not a valid JSON object with a `"source"` key.

Every `trailing`/`leading` window translation emits a `sparse_data_risk`
annotation plus a stderr WARNING (BL-098): a Databricks date-interval frame
maps to ThoughtSpot's row-positional `moving_sum`/`moving_average`/etc., so
the numbers only match when the order column is dense at the window's grain
(no gaps) — verify density before trusting the translation.

### `ts databricks build-model`

Assemble ThoughtSpot Model (+ Table) TML from a `parse-mv` + `translate-formulas`
pair for the `ts-convert-from-databricks-mv` skill, validate it, and optionally
import it. Deterministic assembly only — no LLM in the loop.

```bash
ts databricks build-model \
  --parsed parsed.json --translated translated.json --tables tables.json \
  --connection "Databricks Analytics" --model-name "Transactions_MV_Model" \
  --output-dir out/
```

| Option | Required | Meaning |
|---|---|---|
| `--parsed` / `-p` | yes | `parsed.json` from `ts databricks parse-mv` |
| `--translated` / `-t` | yes | `translated.json` from `ts databricks translate-formulas` |
| `--tables` | yes | Same `tables.json` used for `translate-formulas` — values may be plain strings or v2 objects (`{"name", "fqn", "create", "db", "schema", "db_table", "columns"}`), or the literal `auto` — see below |
| `--connection` / `-c` | unless `--tables auto` | ThoughtSpot connection display name (used only for `create: true` table TML) |
| `--model-name` / `-n` | yes | Model TML `name:` |
| `--output-dir` / `-o` | yes | Directory for the generated `.model.tml` / `.table.tml` files |
| `--mv-fqn` | no | Source MV FQN, appended to the model description |
| `--spotter-enabled` / `--no-spotter-enabled` | no | Tri-state; omitted means no `spotter_config` block at all |
| `--existing-guid` | no | Stamps `guid:` at the document root (update-in-place, not a MERGE) |
| `--profile` | no | Import the model TML after a clean lint (`ts tml import --policy PARTIAL`) |
| `--dry-run` | no | With `--profile`: assemble + lint but skip the import |

A `create: true` table whose columns[] end up empty after Databricks-type
omissions (e.g. every column is `binary`/`array`/`map`/`struct`) is a hard
error naming the table and the omitted columns — this is caught before any
file is written.

**`--tables auto`** (BL-205) derives the map from the parse output — `"source"` plus every
join dot-path — instead of reading a file, so a Metric View becomes a Model TML (and from
there an ERD, via `/ts-object-model-erd` Step 1.5) with no warehouse round-trip and no
ThoughtSpot profile. Pass it to **both** `translate-formulas` and `build-model`: the
Databricks pipeline resolves dot-path expressions through the map, so it is needed a step
earlier than the Snowflake equivalent. Derived values are plain strings, so no entry
carries `create: true`, no table TML is written and `--connection` becomes unnecessary. A
`sql_query` source has no table to name and degrades to its alias with a stderr WARNING
(a real conversion builds a SQL View there). The map carries no GUIDs, so `--profile` is
**refused** with it.

**Output:** a summary JSON on stdout (the only stdout output — diagnostics are
on stderr): `model_name`, `model_file`, `table_files`, `connection`, `tables[]`,
`columns` (`attributes`/`measures`), `formula_count`, `window_measures[]`,
`skipped[]`, `name_renames`, `filter_applied`, `source_identity`, `spotter_enabled`,
`existing_guid`, `invariant_findings[]`, `lint_findings[]`, `import_status`
(`not_requested`|`dry_run`|`imported`|`failed`), `model_guid`, and
`import_error` (only when `import_status` is `failed`).

`source_identity` is `{"source": "databricks", "formulas": {formula id: MV name},
"columns": {column name: MV name}, "tables": {table key: [catalog, schema, table]}}`: the
Metric View dimension or measure `name` each emitted formula and physical column came
from, whatever its display title, and where each `model_tables` entry's source is, by its
key (`id`, else `alias`, else `name`). A SQL source (a SQL View) or a name of fewer than
three parts has no `tables` entry. Every formula
in the Model TML is listed once; the MV `filter:` formula is listed as `__filter__`, and a
duplicate measure promoted to a formula under its own MV name. `ts semantic merge
--identity` reads it, so a formula renamed in the Metric View keeps its ThoughtSpot id,
once the previous sync was recorded with `ts semantic record`. An MV dimension or measure
named `__filter__` is refused: rename it in the Metric View.

TML files are always written to `--output-dir` even when invariant/lint
findings are non-empty, so the user can inspect what was generated.

Exit codes: `0` — clean lint (and, if `--profile` was given, a successful or
skipped import); `1` — a builder `ValueError` (bad alias, duplicate formula
title, unsupported join), the zero-column-table guard, non-empty
`invariant_findings`/`lint_findings`, an unreadable/invalid input file, or an
import failure.

### `ts databricks verify`

Check that a Model converted from a Databricks Metric View returns the Metric View's
numbers (BL-639). Each query shape runs on both sides: `MEASURE()` on the Metric View,
AgentQL on the imported Model. Then every cell is compared. Lint and import can both pass
a Model that returns wrong numbers; this check catches it. It only reads, on both sides.

```bash
ts databricks verify \
  --parsed parsed.json --translated translated.json \
  --model-tml "tml_out/Sales MV.model.tml" \
  --mv-fqn main.analytics.sales_mv --model-guid <model-guid> \
  --profile my-ts-profile --dbx-profile my-dbx-profile \
  --cluster-tz America/Los_Angeles --output ~/verify/sales_mv_report.json
```

| Option | Required | Meaning |
|---|---|---|
| `--parsed` / `-p` | yes | `parsed.json` from `ts databricks parse-mv` |
| `--model-tml` | yes | The `.model.tml` that `build-model` wrote (YAML; exported JSON also reads) |
| `--mv-fqn` | yes | The Metric View, `catalog.schema.view`. Each part is backtick-quoted, unless the value already holds a backtick |
| `--translated` / `-t` | no | `translated.json` from `translate-formulas`. An MV entry it skipped is reported, not failed. Without it, every MV entry the Model lacks fails the run |
| `--model-guid` | unless `--dry-run` | GUID of the imported Model |
| `--profile` | no | ThoughtSpot profile (default: `TS_PROFILE` or the first profile) |
| `--dbx-profile` | unless `--dry-run` | Databricks profile name in `~/.claude/databricks-profiles.json`, as `ts load databricks` uses. Its `sql_warehouse_http_path` picks the warehouse |
| `--cluster-tz` | no, default `UTC` | IANA time zone of the ThoughtSpot cluster. AgentQL returns a DATE as epoch seconds at midnight in that zone, so a wrong zone moves each date a day. On monthly data that shows as rows on one side only; on daily data, as values compared against the next day's |
| `--shapes` | no | A JSON list that replaces the default shapes: `{"label": str, "dims": [MV dimension names], "filter": [MV dimension name, SQL literal] or null}`. The literal is used as written on both sides. ThoughtSpot compares string literals case-insensitively and Databricks does not, so a string filter can differ for that reason alone |
| `--output` / `-o` | no | Write the report here; stdout then gets `{status, summary, report}`. The report holds warehouse values, so keep it out of a repository |
| `--dry-run` | no | Print the plan (from `--model-tml`) and both queries for every shape. Run nothing |

**The plan.** Outside `--dry-run`, the command exports the imported Model's TML and plans
from that, because AgentQL queries it. A column whose name, type or aggregation differs
from `--model-tml` fails the run. Each MV measure and dimension is looked up by its
display title (the name `build-model` gives it), ignoring case:

- a measure on a MEASURE column, or a dimension on another column, is compared
- one the converter skipped (from `--translated`) is listed under `skipped_by_converter`
- one with no column, not skipped, is `missing` and fails the run
- one on a column of the wrong type is `wrong_column_type` and fails the run

The AgentQL wrapper for a formula column follows `ts agentql classify-columns`: `AGG`
for an aggregate formula, `SUM` for a semi-additive `first_value`/`last_value` one. A raw
column is wrapped in its own aggregation: `SUM`, `AVG`, `MIN`, `MAX`, `COUNT` or
`COUNT(DISTINCT …)`. Only the `SUM` form has been checked live. A raw `STD_DEVIATION`
or `VARIANCE` column cannot be queried in AgentQL; it is listed under `not_verifiable`.

**Default shapes.**

- the total
- each MV dimension the Model carries, on its own (a window's `order:` dimension among them)
- for each boolean flag, the total filtered `= true`, and again `= false`
- the search filter: the total filtered on one dimension value, which puts a filter
  beside every measure, LOD columns included

A flag is a dimension whose Model formula is a `sql_bool_op`, or one named `is_…` or
`has_…` (any case). A dimension Databricks reports as BOOLEAN, when grouped, is a flag
too. A flag whose Databricks type is not BOOLEAN has its filtered shapes skipped,
whichever way it was found.

The search filter takes the first dimension, in this order, with two or more usable
values, and its first value in sorted order:

- a string; never an empty value, one with spaces at either end, one holding a quote or
  a backslash, or one equal to another in all but case
- an integer
- a date, written `DATE 'yyyy-mm-dd'` (`TO_DATE(…)` failed in AgentQL on Databricks)

When none qualifies, a skipped `search filter` entry says why. The run is then
`incomplete`, unless a flag filter compared data. Shapes that need the data are added at
run time, so `--dry-run` does not show them and `--shapes` turns them off. No default
shape supplies what the data must contain; see the skill's Step 11c.

**How cells are compared.** Rows are matched on their grouping values:

- a NULL group matches a NULL group
- a DATE is decoded in `--cluster-tz`; a TIMESTAMP too, to the second (AgentQL's
  precision is not live-verified, so fractional seconds are not compared)
- booleans compare in any case, and numbers by value

A measure cell is compared by its Databricks type. NULL matches only NULL, never 0.

| Databricks type | Match when |
|---|---|
| `BYTE`, `SHORT`, `INT`, `LONG` (a `COUNT` is `LONG`) | exactly equal |
| `DECIMAL` | equal at its scale, rounded half up (relative 1e-12 if the scale is unknown) |
| `DOUBLE`, `FLOAT` | within a relative or absolute 1e-9 |
| `DATE`, `TIMESTAMP`, `BOOLEAN` | equal after decoding, as grouping values are |
| anything else, `STRING` among them | the exact same text |

A cell accepted within a tolerance but not equal is counted in `tolerance_accepted`.

A shape is an error when its Databricks result is split into chunks or truncated. So is
an AgentQL result at the 100,000-row cap, a row of the wrong width, or a missing result
schema. When the AgentQL query with every measure fails with a query error, each measure
runs on its own. So one measure that AgentQL cannot combine with others does not hide
the rest. A shape where both sides return no rows, or every compared cell is NULL on
both, is `no_data`.

**Output:** the report JSON. It holds `status` and `summary` (shape counts by status,
`cells`, `non_null_cells`, `tolerance_accepted`, `mismatches`, `problems`). Then
`mv_fqn`, `model_name`, `model_guid`, `cluster_tz`, `problems[]`, `model_differences[]`,
`measures[]`, `dimensions[]`, `order_dimensions[]`, `skipped_by_converter`, `missing`,
`wrong_column_type[]`, `not_verifiable[]` and `search_filter`. Each entry of `shapes[]`
has:

- `status`, and the queries run: `databricks_sql` and `agentql`
- row counts, `cells`, `non_null_cells`, `tolerance_accepted` and `mismatch_count`
- the first 50 `mismatches`: `{key, measure, databricks, thoughtspot}`, or `{key, issue}` for a row on one side only
- `errors[]`, `notes[]` or `skipped`, where they apply

One progress line per shape goes to stderr, and one per problem.

**Status and exit code.** The run's `status` is the first of these that applies; exit 0
only for `match`, else 1:

- `error`: a shape could not be run
- `mismatch`: a cell disagrees, or a problem in the plan
- `no_data`: no shape compared a non-NULL cell
- `incomplete`: default shapes, and no filtered shape compared data
- `match`

Bad input, or no measure to compare, also exits 1.

### `ts databricks build-mv`

Emit Databricks Metric View `.sql` file(s) (`CREATE OR REPLACE VIEW ... WITH
METRICS`) from an exported ThoughtSpot Model, for the `ts-convert-to-databricks-mv`
skill. Emit-only — no ThoughtSpot or Databricks profile is used or needed, and
no DDL is ever executed; it reads local Model/Table TML JSON and writes local
`.sql` files.

```bash
ts databricks build-mv \
  --model model.json --tables tables.json \
  --catalog analytics --schema sales \
  --output-dir out/
```

| Option | Required | Meaning |
|---|---|---|
| `--model` / `-m` | yes | Exported Model TML JSON (`{"model": {...}}`, or a bare model dict) |
| `--tables` | yes | Associated Table TML JSON list (`[{"table": {...}}, ...]`) |
| `--catalog` | yes | Databricks catalog for the MV's source table and the view itself |
| `--schema` | yes | Databricks schema for the MV's source table and the view itself |
| `--output-dir` / `-o` | yes | Directory for the generated `.sql` file(s) |
| `--source-table` | no | Fact table to build the MV for; omit to emit one MV per fact table `mv_emit.detect_fact_tables` finds (a table carrying ≥1 MEASURE column that is not itself the join target of another table) |
| `--view-name` | no | Override the generated view name — only honoured when exactly one MV is being emitted (a single `--source-table`, or a model with exactly one detected fact) |

Each fact produces one `{view_name}.sql` file in `--output-dir` (default name
`{model}_{fact}_mv`, via `mv_build_view.default_view_name`). A fact table this
model has no MEASURE column for, or that a formula fails to translate for,
naturally lands in that MV's `skipped[]` rather than aborting the whole run.

**Output:** a summary JSON on stdout (the only stdout output — diagnostics are
on stderr): `model_name`, `metric_views[]` (`view_name`, `source`, `dimensions`,
`measures`, `filter_applied`, `file`), `skipped[]`, `warnings[]` — the
`mv_build_view.build_summary` shape.

Exit codes: `0` — every produced MV has at least one measure; `1` — no fact
table could be found (no `--source-table` and no MEASURE column anywhere in
the model), an unreadable/invalid `--model`/`--tables` file, a structural
`ValueError` while building an MV (e.g. a duplicate emitted column name, or
the `build_view_ddl` `$$`-collision guard), or any produced MV ends up with
zero measures.

---

## `ts semantic` — merge a re-conversion with ThoughtSpot's edits

A re-conversion rebuilds a Model from its source. `ts semantic merge` keeps the edits
made in ThoughtSpot, under a master mode you choose. `ts semantic backup` checks, just
before the import, that the Model is unchanged since the merge read it, keeps a copy
of what the import overwrites, and marks the last-sync record as "import attempted".
`ts semantic record`, after a successful import, saves what the source said at this sync.
The next merge compares against it to tell who changed what.

The three commands run offline. None calls ThoughtSpot, and none imports anything: the
skill imports the merged Model after review. This release accepts one source,
`databricks`. The rules are in `docs/superpowers/specs/2026-12-04-semantic-sync-design.md`
("Master modes", "Last-sync store").

### `ts semantic merge`

```bash
ts tml export {guid} --fqn --associated --parse > current.json
ts semantic merge \
  --proposed ./tml_out/ACME_SALES.model.tml --identity summary.json \
  --current current.json --source databricks --mode b \
  --profile {profile} --org {org} --output-dir ./merged
```

| Option | Required | Meaning |
|---|---|---|
| `--proposed` | yes | The source's Model TML, as `ts databricks build-model` writes it without `--profile` |
| `--identity` | yes | The build-model summary JSON; its `source_identity` is read. The object alone works too: `{"source", "formulas": {formula id: source name}, "columns"}`, with an optional `"tables": {table key: [catalog, schema, table]}`. It must name every formula in `--proposed`, or the merge exits 1 naming the ones it misses |
| `--current` | yes | ThoughtSpot's Model now: the `ts tml export {guid} --fqn --associated --parse` output |
| `--proposed-tables` | no | Table objects the build names that `--current` lacks, i.e. a SQL View the build imported: the `ts tml export {guid} --parse` output. A table's `fqn` row reads them to compare two SQL Views' queries |
| `--source` | yes | The source platform, `databricks`. Any other value exits 1 |
| `--mode` | no | `a`, `b` (the default) or `c`, below |
| `--profile`, `--org` | no | Read the base from the last-sync store for this profile, Org and the current Model's guid. Give both or neither |
| `--base` | no | Read the base from this store file instead. Not with `--profile`/`--org` |
| `--instructions-current`, `--instructions-proposed` | no | Spotter instructions, each a JSON list of strings. The merge carries `--instructions-current` unchanged in every mode; `--instructions-proposed` only goes into `next-base.json` |
| `--overrides` | no | A JSON list of `{"item_key", "property", "take"}`: `item_key` and `property` strings, `take` being `current` or `proposed`; one per report row decided |
| `--confirm-clear` | no | Mode a: clear the values listed in `pending_clears`. Without it they are kept |
| `--output-dir` | yes | Where the six output files go |

#### Master modes

For what the source supplies:

- **a**: the source is master for everything it defines. Columns, formulas and joins it lacks are removed. Of the values the source cannot supply, the merge compares `properties.ai_context`, `properties.is_hidden`, `properties.format_pattern` and a column's `properties.index_type` (`ITEM_PROPERTIES` in `semantic_sync/supplies.py`); mode a clears them after `--confirm-clear`. It compares nothing else, so every other column and Model property stays as ThoughtSpot has it, with no row: i.e. a column's `calendar`, `geo_config` or `custom_order`, the Model's parameters, `properties.is_bypass_rls`, the Spotter setting and instructions, and a second column showing a source formula. Nothing in the merge reads reference questions. A clear removes the key from `merged.model.tml`, and the import removes the value: it cleared `ai_context` (live 2026-12-10).
- **b**: the source is master. ThoughtSpot's extras are kept. An edit the source's value replaces needs a decision.
- **c**: ThoughtSpot is master. Its value wins where it has one; the source fills the rest. With a base, a value ThoughtSpot never changed still takes the source's update.

The merge carries the Spotter setting (`properties.spotter_config`) from the `--current` export, unchanged, in every mode. It ignores the source's value and lists no row. It is never a pending clear, because an import without the key turns Spotter on. The Spotter instructions (`--instructions-current`) are carried the same way: no mode changes them, and an override naming them names no row.

#### The base

The base is the record `ts semantic record` saved at the last sync. With no base the
merge is two-way, so who changed what cannot be told. A record whose Model guid differs
from the current Model's is ignored, with a warning.

`ts semantic backup`, run just before every update import, marks the Model's record
(`pending`). A marked record is never the base, whatever the Model looks like now: the
import may have changed the Model, and the record would read that import as
ThoughtSpot's edits. So the merge is two-way, and the report's `warnings` says why and
names the fix: run `ts semantic record` after each successful import. Its new record
carries no mark. The merge itself marks nothing, so a rerun, an override, or a sync
stopped before the import keeps the base. An import ThoughtSpot refused leaves the mark,
and the next merge is two-way. A `--base` file is never marked.

The mark is in this machine's store, so it cannot see a sync run on another machine:
sync a Model from one machine, or delete the record after a sync from another. When the
current export has no Model guid, there is nothing to check a record against:
`--profile`/`--org` look nothing up, and `--base` is ignored with a warning.

#### Output files

In `--output-dir`:

| File | Holds |
|---|---|
| `merged.model.tml` | The merged Model, to lint and import with `--no-create-new` |
| `merged-instructions.json` | `--instructions-current` as given, a list or `null`: no mode changes the Spotter instructions |
| `merge-report.json` | The report, as printed on stdout |
| `merged-identity.json` | `{source name: formula id}`, the identity `next-base.json` carries. An entry can name a formula the merged Model lacks, such as one deleted in ThoughtSpot that mode b did not add back |
| `next-base.json` | The base `ts semantic record --next-base` saves once the import succeeds |
| `import-steps.md` | For whoever imports this folder later: export again, `ts semantic backup --fresh` against `--current` (stop on exit 3), lint, `ts tml import --no-create-new --policy ALL_OR_NONE`, then `ts semantic record`. Paths are absolute; a value the merge was not given, such as `--profile`, `--org` or the source's name, stays a `{placeholder}`. With report errors it opens with "Do not import" |

Before it reads any input, the merge removes these six files if an earlier merge left
them in `--output-dir`. It writes each to a temporary name, then renames them into place.
If writing fails part-way, it removes what it wrote. So exit 1 leaves none of the six
files, unless one cannot be removed: then the merge still exits 1, and that file stays.
Never import from `--output-dir` after exit 1.

#### The report

On stdout: `mode`, `has_base`, `needs_decision` and `changes` (rows with
`base`, `current`, `proposed`, `result`, `origin` and `why`), `removals`, `errors`,
`warnings` (why a record asked for was ignored, such as one `ts semantic backup` marked;
the console report lists them first), `summary` and `pending_clears`. A removal is an item key, or `table:{key}` for a Table
mode a dropped. `pending_clears` lists the `{"item_key", "property"}` mode a keeps until
`--confirm-clear`. The console report goes to stderr.

A table is matched by its key (`id`, else `alias`, else `name`). When the build names
another Table object (`fqn`) for a table ThoughtSpot holds, i.e. the source table moved to
another db or schema under the same name, or a SQL View source got a new SQL View, a
`table:{key}` row with the property `fqn` lists both under "Needs a decision", in every
mode; an override on it picks the Table. Security lives on the Table object, and
`ts tml export` carries no column security rules or column-level sharing, so the merge
cannot tell whether the old Table has them. So no mode takes the new Table: the row
keeps the old one and the report lists an error until an override decides the row. Its
`why` names the old Table's RLS rules when the export shows them (`rls_rules`), or says
the export lacks its Table TML. It names `ts security column-rules get` for the column
security rules, where a failed read counts as unknown, never none. No command reads
column-level sharing reliably: `ts share status --columns` lists grants, and prints `[]`
when it cannot read them. So the `why` says the user must confirm that half. The `why`
reads both Table objects: the build's from `--proposed-tables`, or for a table, from the
identity's `tables`. It ends with what `take: current` keeps: the old Table at the old
location, or the old SQL View and its query. For two SQL Views it compares their
`sql_query` as written, ends trimmed: the same (identical text), differ only in
whitespace (inside a quoted value or a backtick name, or after a `--` comment, it changes
what runs), differ, or could not be compared, when either one is missing. Both queries
show JSON-quoted. A build that names no `fqn` for a
table, or the same one, leaves ThoughtSpot's, with no row.
Then, when `--identity` says where the table's source is (`tables`) and the export's Table
TML puts ThoughtSpot's Table elsewhere (`db`, `schema`, `db_table`, case ignored), the
report lists an error: the build kept the old Table of a moved source. A Table the
export does not carry is not checked.

#### Exit codes

- `0`: merged.
- `1`: none of the six files written. The cause is told in one line on stderr:
  - an unreadable input, or an unknown `--source` or `--mode`;
  - an identity that does not name every formula;
  - a malformed `--overrides`, or an override naming no row or a table's `item` row;
  - two columns sharing a display name;
  - a filter naming no column;
  - a join from a table the merged Model does not have;
  - a merged Model that is not valid.
- `2`: a usage error, such as a missing option. Nothing is printed on stdout.
- `3`: every file written and the report printed, but `errors` is not empty: a formula references a formula id the merged Model lacks, a table stays on a Table object at another location than the source's, or a table's `fqn` row has no override. Override or fix it before importing.

### `ts semantic backup`

Run it just before every update import, the restore included. It reads exports the skill
took and writes local files; it calls nothing.

```bash
ts tml export {guid} --fqn --associated --parse > pre-import.json
ts semantic backup --export current.json --fresh pre-import.json \
  --model-guid {guid} --profile {profile} --org {org} --backup-dir ./backups
```

| Option | Required | Meaning |
|---|---|---|
| `--export` | yes | The export the merge read (`--current`). It is the backup |
| `--fresh` | no | An export taken just before the import. Without it nothing is compared |
| `--model-guid` | yes | The Model's guid. Each export's one Model must carry it |
| `--profile`, `--org` | yes | With `--model-guid`, the last-sync record to mark, as `ts semantic merge` and `record` name it |
| `--backup-dir` | yes | Where the backup goes; created if missing |

It compares the Model's TML in the two exports, ignoring key order. It does not compare
the export's `info` envelope or the Tables `--associated` adds, since the import replaces
the Model alone. When they match, or with no `--fresh`, it writes two files, marks the
record, and prints `{"model_guid", "checked", "changed": false, "backup": {"export",
"model_tml"}, "record": {"path", "marked"}}`. `marked` is false when there is no usable
record, or it was already marked. The two files:

- `{guid}-{stamp}.export.json`: the `--export` file, byte for byte;
- `{guid}-{stamp}.model.tml`: its Model, guid at the root: what a restore imports with
  `--no-create-new --policy ALL_OR_NONE`. A `--backup-dir` gets a pair on each run, so a
  restore names the pair by the paths this run printed, never by its name. A restore is an
  update import too: it re-checks the Model it replaces with `--fresh` just before its
  import and backs it up to a folder of its own (ts-convert-from-databricks-mv,
  `update-mode.md`, "Undo an update import").

`{stamp}` is the time in UTC, `YYYYMMDDTHHMMSSZ`; a second backup in the same second
takes `-1`, then `-2`. It never overwrites a file.

Exit codes:

- `0`: the backup is written and the record marked.
- `1`: nothing written, nothing marked. An unreadable export; one that does not hold
  exactly one Model, or holds another Model than `--model-guid`; a `--backup-dir` that
  cannot be created, or a backup that cannot be written; or a record that cannot be marked (the backup is removed: do not import; fix
  the store, or delete the record, and the next merge is two-way).
- `2`: a usage error.
- `3`: nothing written, nothing marked. The `--fresh` Model differs from the `--export` one. stdout names
  where: `"changed": true`, `differences` (the first 20 dotted paths, i.e.
  `model.columns[1].description`) and `more` (how many it left out). Export again and
  merge again before importing.

### `ts semantic record`

Run it only after a successful import. It saves the source's proposed bundle as the base,
never a ThoughtSpot export. A base taken from ThoughtSpot would hold ThoughtSpot's edits,
and the next merge would undo them without reporting it.

#### Update and create paths

```bash
# update path: after importing merged.model.tml
ts semantic record --next-base ./merged/next-base.json --model-guid {guid} \
  --profile {profile} --org {org} --source-name {catalog}.{schema}.{view}

# create path: after the first import of a new Model
ts semantic record --proposed ./tml_out/ACME_SALES.model.tml --identity summary.json \
  --model-guid {new guid} --profile {profile} --org {org} --source-name {catalog}.{schema}.{view}
```

| Option | Required | Meaning |
|---|---|---|
| `--next-base` | one of the two | The update path: the `next-base.json` the merge wrote |
| `--proposed` | one of the two | The create path: the imported `.model.tml`, whose formula ids ThoughtSpot now holds |
| `--identity` | with `--proposed` | The build-model summary JSON, or its `source_identity` |
| `--instructions` | no | With `--proposed`: the source's Spotter instructions, a JSON list of strings |
| `--model-guid` | yes | The imported Model's guid |
| `--profile`, `--org` | yes | The profile and Org the Model was imported with |
| `--source-name` | yes | The source object's name, i.e. `catalog.schema.view` for a Metric View |

#### The store file

It writes `~/.claude/semantic-sync/{profile}/{org}/{model guid}.json`, mode 0600, and
prints `{"store": "<path>"}`. The new record carries no `pending` mark, so it clears the
one `ts semantic backup` set before the import. Each directory it creates on that path is mode 0700; one
that already exists keeps its mode. An absolute `$TS_SEMANTIC_SYNC_HOME` replaces the root. It
exits 1 and saves nothing in these cases:

- an unreadable input;
- a blank `--model-guid`;
- on the create path, an identity that does not name every formula;
- a `next-base.json` for another Model;
- a record the store would discard.

---

## `ts columns` — column-level impact analysis

### `ts columns impact`

Run a 13-pass dependency analysis to find every ThoughtSpot object that would break
if a physical column were deleted from the database.

**Passes:**
1. Model column direct dependents (Answers, Liveboards, dependent Worksheets/Views)
2. Model TML formula scan — formulas whose expression references the physical column
3. Dependents of broken formula columns
4. Table-level column dependents
5. Column security rules (beta endpoint, 10.12.0.cl+)
6. RLS rules and table paths in the table TML that reference the column
7. Formula variables scoped to the model (26.4.0.cl+)
8. NLS feedback entries and AI memory rules that reference the column or its formulas
9. SQL views whose `sql_query` or output columns reference the column
10. Custom actions scoped to affected objects
11. Cohort columns anchored to the model column
12. Scheduled reports on affected Liveboards
13. Monitor alerts on affected Liveboards / Answers

Diagnostic output goes to **stderr**. A JSON impact summary is written to **stdout**.

```bash
ts columns impact \
  --column "Franchise Id" \
  --physical-col "franchiseID" \
  --model 252de95b-xxxx-xxxx-xxxx-xxxxxxxxxxxx \
  --table  6eb11eb8-xxxx-xxxx-xxxx-xxxxxxxxxxxx \
  --profile my-ts-profile

# Capture the JSON summary while watching stderr progress
ts columns impact \
  --column "Revenue" --physical-col "REVENUE" \
  --model <model-guid> --table <table-guid> \
  --profile prod > impact.json
```

| Flag | Description |
|---|---|
| `--column` | Column display name in the Model |
| `--physical-col` | Physical DB column name (`db_column_name`) |
| `--model` | Model GUID |
| `--table` | ThoughtSpot Table GUID |
| `--profile` / `-p` | ThoughtSpot profile name |

---

## `ts dbt` — dbt connection management and TML generation

Wraps ThoughtSpot's native dbt integration (`POST /api/rest/2.0/dbt/*`,
9.9.0.cl+) for the `ts-convert-from-dbt` skill: create/update a dbt
connection object, list/delete connections, and generate TML from dbt models
(first import or resync). All requests are `multipart/form-data` — every
scalar field is sent as a `(None, value)` tuple in `files=` so `requests`
always multipart-encodes the body, even when no file is attached.

Two import types, mirroring dbt Cloud vs dbt Core:

| `--import-type` | Use when | Required fields |
|---|---|---|
| `DBT_CLOUD` (default) | Source is a dbt Cloud project | `--dbt-url`, `--account-id`, `--project-id`, `--access-token-env` |
| `ZIP_FILE` | Source is a local dbt Core project | `--file` (a ZIP of the `manifest.json` + `catalog.json` artifacts) |

**Credential handling:** The dbt Cloud API token is never passed as a literal
flag value (it would be captured verbatim into `permissions.allow`; see
`.claude/rules/security.md`). Two ways to supply it:

- **`--dbt-cloud-profile <name>`** (preferred): reads the token from the OS
  credential store (macOS Keychain / Windows Credential Manager / Linux Secret
  Service) using the `keychain_service` and `keychain_account` stored when the
  profile was created. Falls back to the profile's `token_env` env var if the
  credential store is unavailable. Use this when the profile was created with
  `ts profiles add --platform dbt-cloud`.
- **`--access-token-env <VAR>`**: reads the token from the named env var
  (`os.environ[VAR]`). The env var must be exported in the shell before running
  the command.

### `ts dbt create`

```bash
# With a dbt-cloud profile (reads token from Keychain — no env var needed)
ts dbt create \
  --connection-name "Snowflake Prod" --database-name ANALYTICS \
  --import-type DBT_CLOUD --dbt-cloud-profile my-test-proj
```

```bash
# With an explicit env var (legacy / when no profile is set up)
export MY_DBT_TOKEN=...  # set in your own shell, never echoed
ts dbt create \
  --connection-name "Snowflake Prod" --database-name ANALYTICS \
  --import-type DBT_CLOUD --dbt-url https://cloud.getdbt.com \
  --account-id 12345 --project-id 67890 --access-token-env MY_DBT_TOKEN
```

```bash
# dbt Core / Fusion: point --file at the target/ dir dbt wrote (`dbt docs generate`
# on Core, `dbt compile --write-catalog` on Fusion). manifest.json + catalog.json
# are zipped for you. --project-name is required for ZIP_FILE.
ts dbt create \
  --connection-name "Snowflake Prod" --database-name ANALYTICS \
  --import-type ZIP_FILE --project-name my_dbt_project --file ./my_dbt_project/target

# a ready-made archive still works verbatim
ts dbt create \
  --connection-name "Snowflake Prod" --database-name ANALYTICS \
  --import-type ZIP_FILE --project-name my_dbt_project --file dbt_artifacts.zip
```

| Option | Required | Meaning |
|---|---|---|
| `--connection-name` | yes | Display name of the EXISTING ThoughtSpot warehouse connection the dbt project builds into (e.g. `My Snowflake`) — not a label for the dbt connection object. The response's `connection_id` is that connection's GUID. `ts connections list` shows the candidates. |
| `--database-name` | yes | Database on that connection that the dbt models are materialised in |
| `--import-type` | no (default `DBT_CLOUD`) | `DBT_CLOUD` or `ZIP_FILE` |
| `--dbt-url` / `--account-id` / `--project-id` / `--dbt-env-id` | `DBT_CLOUD` only | dbt Cloud project coordinates |
| `--project-name` | **required** for `ZIP_FILE`; optional for `DBT_CLOUD` | Name of the dbt project. The CLI refuses a `ZIP_FILE` create without it, because ThoughtSpot rejected one with `Project Name should not be empty` (seen on one cluster; the spec marks it optional) |
| `--dbt-cloud-profile` | `DBT_CLOUD` only (preferred) | Profile name — reads token from OS credential store |
| `--access-token-env` | `DBT_CLOUD` only (alternative) | Env var holding the dbt Cloud API token |
| `--file` | `ZIP_FILE` only | The dbt Core artifacts (see **`--file` accepts a directory** below) |

**Output:** the raw JSON response from `POST /api/rest/2.0/dbt/dbt-connection`.

#### `--file` accepts a directory (v0.133.0)

Every `--file` flag in this group — `create`, `update`, `generate-tml`,
`generate-sync-tml` — takes any of:

| Passed | Behaviour |
|---|---|
| `./project/target` | `manifest.json` + `catalog.json` are zipped into an upload-ready archive |
| `./project` | same, found via `./target/` |
| `./project/target/manifest.json` | same, the sibling `catalog.json` is picked up |
| `artifacts.zip` | used verbatim — the escape hatch for any other layout |

Zipping the two files was previously a documented **user** prerequisite. It is a
mechanical step over paths dbt already fixes, so the CLI does it.

**A missing `catalog.json` is refused**, naming the command that writes it for
the engine that wrote the manifest (`dbt docs generate` on dbt Core,
`dbt compile --write-catalog` on dbt Fusion) rather than uploading the manifest alone: ThoughtSpot types the
generated Table columns from the catalog, so a manifest-only archive imports
*successfully*, with no column types. `dbt compile` writes only the manifest,
which is the usual reason it is absent. To upload without one anyway, zip it
yourself and pass the `.zip`.

Archive entries are flat at the root (`manifest.json`, `catalog.json`).
The generated archive goes to the OS temp dir under a name keyed on the source
directory, so the three uploads of one session rewrite one file rather than
leaving three copies of a manifest that can run to hundreds of MB.

### `ts dbt update`

Same fields as `create`, plus `--connection-id` (the
`dbt_connection_identifier` to update). Accepts `--dbt-cloud-profile` or
`--access-token-env` to supply the token. Only the fields passed are sent —
omitted fields are left unchanged server-side.

### `ts dbt list`

`POST /api/rest/2.0/dbt/search` — lists dbt connection objects for the
current user/org. Output: JSON array of
`{dbt_connection_identifier, project_name, connection_id, connection_name,
cdw_database, import_type, author_name}`.

### `ts dbt delete`

```bash
ts dbt delete --connection-id <dbt_connection_identifier>
```

`POST /api/rest/2.0/dbt/{dbt_connection_identifier}/delete`.

### `ts dbt generate-tml`

First-import TML generation — generates and imports Table/Worksheet TML for
the dbt models and tables named in `--model-tables`.

```bash
ts dbt generate-tml --connection-id <dbt_connection_identifier> \
  --model-tables '[{"model_name": "orders", "model_path": "models/orders.sql", "tables": ["orders"]}]'

# ZIP_FILE connections need the archive on EVERY generate call: pass --file each time.
# The command that writes target/manifest.json + target/catalog.json depends on
# the engine: `dbt docs generate` (dbt Core), `dbt compile --write-catalog`
# (dbt Fusion — there `dbt docs generate` leaves catalog.json stale).
ts dbt generate-tml --connection-id <id> --file ./target \
  --model-tables '[...]'

# Select specific worksheets instead of all/none:
ts dbt generate-tml --connection-id <id> --model-tables '[...]' \
  --import-worksheets SELECTED --worksheets '["orders_worksheet"]'
```

| Option | Required | Meaning |
|---|---|---|
| `--connection-id` | yes | `dbt_connection_identifier` to generate TML for |
| `--model-tables` | yes | JSON array of `{model_name, model_path, tables[]}` — the dbt models (and their tables) to import |
| `--import-worksheets` | no (default `ALL`) | `ALL`, `NONE`, or `SELECTED` |
| `--worksheets` | `SELECTED` only | JSON array of worksheet names |
| `--file` | **required** for `ZIP_FILE` connections, on every call | The `target/` directory (or project root, either artifact, or a ready-made ZIP). Without it ThoughtSpot answers a misleading `400 "Error with the uploaded ZIP file."`; the CLI prints that error, then explains that the archive is missing. Leave it off for `DBT_CLOUD` |
| `--include-semantic-report` / `--no-include-semantic-report` | no | Per-model import/skip breakdown — Snowflake and Databricks connections only |

### `ts dbt generate-sync-tml`

Resync TML generation — resynchronizes the existing Table/Model/Worksheet
TML for the connection against the current state of the dbt project. Same
options as `generate-tml` (including `--file`, required for `ZIP_FILE`
connections); it takes no `--model-tables` or `--import-worksheets`.

---

### `ts dbt list-models` — `--model-tables` JSON for a dbt project's directories

Groups every model node in a compiled manifest by parent directory and prints
the array `ts dbt generate-tml --model-tables` expects.

```bash
# dbt Cloud: the latest SUCCESSFUL run's manifest, token from the keychain
ts dbt list-models --dbt-cloud-profile barbershop

# ZIP_FILE / offline: a local manifest, a target/ dir, or a project ZIP.
# No profile, no token, no network.
ts dbt list-models --manifest ./target/manifest.json
ts dbt list-models --manifest ./my_project.zip
```

| Option | Default | Meaning |
|---|---|---|
| `--dbt-cloud-profile` | — | Profile supplying account/project/environment ids and the token |
| `--manifest` | — | Read a LOCAL `manifest.json`, `target/` dir, or project ZIP instead of downloading |
| `--alias` / `--no-alias` | `--alias` | Emit each model's `alias` rather than its file name |
| `--access-token-env` | — | Env var holding the token (alternative to a profile) |
| `--account-id` / `--project-id` / `--dbt-env-id` / `--dbt-url` | from profile | Overrides |
| `--no-cache` | false | Re-download even if this run's manifest is already cached |

**Use the alias.** A model that sets `alias:` (or a project-level `+alias` /
`generate_alias_name` macro) is materialised under that alias, and that is the
only name ThoughtSpot matches. Emitting the file name instead fails the whole
`generate-tml` call with a 400 naming tables that "do not exist".
`--no-alias` exists only for a project whose manifest aliases are wrong.

**Artifact caching.** A run's artifacts are immutable once it finishes, so
downloads are cached per `(profile, account, host, run id, artifact)` and shared
with `ts dbt inspect` and `ts dbt build-model`. The cache is a private per-user
directory, `<tmp>/ts_dbt_cache_<uid>` (mode 0700): it is refused — and the
download done uncached, with a warning — if that path is a symlink, owned by
another user, or group/other-accessible. Files are created atomically at 0600,
and a cached file that is a symlink or not owned by you is ignored and
re-downloaded. Every dbt Cloud request times out (10s connect, 120s read) with
a message naming the call. A new dbt
job has a new run id and therefore a new key — there is no TTL to tune and no
way to serve a stale artifact. `--no-cache` forces a re-download.

---

### `ts dbt inspect` — what is in a model directory, and Path N or Path Y

Read-only. Reads one directory of a compiled manifest and reports what it
holds, plus a recommendation on whether ThoughtSpot's own `generate-tml` can
handle it (Path N) or the Model must be assembled client-side by
`ts dbt build-model` (Path Y). Calls no ThoughtSpot API and needs no
ThoughtSpot profile.

```bash
ts dbt inspect --dbt-cloud-profile barbershop \
  --model-path models/staging/barbershop

# offline, from a local manifest
ts dbt inspect --manifest ./target/manifest.json \
  --model-path models/staging/barbershop
```

| Option | Default | Meaning |
|---|---|---|
| `--model-path` | *(required)* | Directory in the manifest, e.g. `models/staging/barbershop` |
| `--dbt-cloud-profile` | — | Profile supplying coordinates and the token |
| `--manifest` | — | Read a LOCAL manifest / `target/` dir / project ZIP instead |
| `--access-token-env` | — | Env var holding the token |
| `--no-cache` | false | Re-download even if this run's manifest is cached |

**Output (stdout):** `{models[], ts_join_tests[], constraint_joins[], rls_models[],
metricflow_metrics[], recommended_path, reasons[]}`. `recommended_path` is
`"Y"` whenever the directory holds something only the client-side assembly
preserves:

| Signal | Why Path N loses it |
|---|---|
| `ts_join_*` relationship tests | `generate-tml` emits one Model per FK-source (fact) table, each with its direct targets and shared dimensions duplicated — `path_n_model_count` predicts how many |
| dbt `foreign_key` constraints (`constraint_joins[]`) | the native import ignores constraints, so these joins — every composite-key join among them — would be dropped |
| model-level `ts_rls_rules` | ThoughtSpot's server-side sync does not read the tag — RLS is dropped silently |
| MetricFlow metrics | only `build-model` translates them into Model formulas |

`reasons[]` names each signal that decided the verdict, so the recommendation
is auditable rather than a bare letter.

These are read from the **compiled** manifest, not from `schema.yml` — a
`schema.yml` edit needs a dbt job run (`ts dbt trigger-job`) before it appears.

---

### `ts dbt build-model` — build and import a unified Model TML from dbt artifacts

Reads `manifest.json` + `catalog.json` from the latest successful dbt Cloud run
(`--dbt-cloud-profile`) or from local dbt Core artifacts (`--manifest`),
reads `ts_join_*` relationship tests — then dbt `foreign_key` constraints (composite keys
included; type/cardinality from `ts_join_options`), then MetricFlow entities — to assemble a
unified ThoughtSpot Model TML, translates
MetricFlow metrics (dbt Semantic Layer) into Model formulas, and imports it via the
ThoughtSpot API.

Use after `ts dbt generate-tml --import-worksheets NONE` has created the Table objects.
This is Path Y in `ts-convert-from-dbt`: needed when `ts dbt generate-tml` splits a
multi-fact directory into multiple Models (one per FK-source (fact) table, each with its
direct join targets and shared dimensions duplicated).

Works with either connection type: DBT_CLOUD reads the token from the OS keychain via
`--dbt-cloud-profile` (same profile used by `ts dbt list-models`); a ZIP_FILE (dbt Core)
project passes `--manifest` with the same `target/` directory, ZIP or `manifest.json`
it uploaded — no dbt Cloud call. Before `--manifest` (2026-10-06) a dbt Core user had no
client-side metric translation, and ThoughtSpot's own importer translates metrics only
on clusters where its MetricFlow import is enabled.

```bash
# Step 1: import Tables only
ts dbt generate-tml \
  --connection-id <dbt_connection_identifier> \
  --model-tables '[{"model_name":"barbershop","model_path":"models/staging/barbershop","tables":["STG_APPOINTMENTS","STG_BARBERS","STG_BS_CUSTOMERS","STG_PRODUCTS","STG_PRODUCT_SALES","STG_SERVICES","STG_TRANSACTIONS"]}]' \
  --import-worksheets NONE \
  --profile Embed-1-Prod

# Step 2: build and import unified Model from job artifacts
ts dbt build-model \
  --dbt-cloud-profile my-test-proj \
  --model-path models/staging/barbershop \
  --model-name BARBERSHOP_OPERATIONS \
  --profile Embed-1-Prod
```

| Flag | Required | Description |
|---|---|---|
| `--dbt-cloud-profile` | one of these two | dbt Cloud profile name — reads account-id, project-id, dbt-env-id, dbt-url, and token from keychain |
| `--manifest` | one of these two | Local dbt Core artifacts: a `target/` dir, a project ZIP, or `manifest.json` (`catalog.json` read from beside it; refused if absent — the message names `dbt docs generate` on Core or `dbt compile --write-catalog` on Fusion) |
| `--model-path` | yes | Directory path in the manifest (e.g. `models/staging/barbershop`) |
| `--model-name` | yes | Name for the ThoughtSpot Model (e.g. `BARBERSHOP_OPERATIONS`) |
| `--pretty-names` | no | Title-case Model column display names and replace `_` with spaces (`APPOINTMENT_DATETIME` → `Appointment Datetime`; `ID`, `URL`, `SKU`, `ZIP` … stay upper-case). `column_id` keeps the physical `TABLE::COLUMN`; formula names are untouched |
| `--model-guid` | no | Update this existing Model in place — writes `guid:` at the TML root and imports with `create_new: false` — instead of creating a new Model. **Refused** if that Model already holds metric formulas from ThoughtSpot's native dbt import (`Formula_<name>`): build-model names formulas by metric label, so every metric would exist twice |
| `--allow-native-metric-formulas` | no | With `--model-guid`: update anyway, accepting the duplicate `Formula_…` copies (remove them yourself) |
| `--metrics` / `--no-metrics` | no (default on) | Translate the manifest's MetricFlow `semantic_models`/`metrics` (dbt v2 nested spec, dbt Core 1.12+ / Fusion) into Model formulas. `--no-metrics` builds from `ts_*` column meta only |
| `--profile` / `-p` | no | ThoughtSpot profile name |

**MetricFlow metrics → formulas.** ThoughtSpot cannot query the dbt Semantic Layer, so
MetricFlow's compiled SQL never runs — what carries over is the *definition*. `build-model`
(module `ts_cli/dbt_metricflow.py`) reads every metric whose semantic model is backed by a dbt
model in `--model-path` and emits one Model formula per metric:

| MetricFlow | ThoughtSpot formula |
|---|---|
| `type: simple`, `agg` sum / average / min / max / count / median on a bare column | `sum ( [TABLE::COL] )` etc.; `median ( [TABLE::COL] )` |
| `type: simple`, `agg: sum_boolean` | `sum ( if ( [TABLE::COL] ) then 1 else 0 )` — rows where it is true |
| `type: simple`, `agg: count_distinct` | `unique count ( [TABLE::COL] )` |
| `type: ratio` | `[formula_num] / [formula_den]` — formula-id refs, single-pass import; NULL on a zero denominator, as MetricFlow defines it |
| `type: derived`, `expr` over `input_metrics` aliases | aliases replaced by `[formula_id]` refs (`revenue - discounts` → `[formula_Total_Service_Revenue] - [formula_Total_Discounts_Given]`) |
| cumulative, conversion, any `filter`, `offset_window`/`offset_to_grain`, SQL-expression `expr`, `percentile` | **reported on stderr as NOT translated** — never dropped silently |

The formula's display name is the metric `label` (falling back to `name`); `description` and
any `config.meta.ts_synonym` / `ts_format_pattern` / `ts_index_type` / `ts_ai_context` on the
metric carry onto the formula column. **Precedence:** a metric whose label matches an existing
`ts_formula` column (case-insensitive) supersedes it — the `ts_formula` entry is dropped and
the metric-derived formula takes its place, so a project can migrate from `ts_formula` strings
to real metrics one metric at a time. Derived metrics over ratios resolve in a second pass.
**Joins from entities.** `relationships` tests + `ts_join_*` stay authoritative (the only
place join type / name live). Only for a table pair *no* such test covers does `build-model`
derive a join from MetricFlow entities — a `foreign` entity on one semantic model matching a
`primary`/`unique` entity on another becomes `LEFT_OUTER` / `MANY_TO_ONE` (the one join shape
MetricFlow itself can express), named `<src>_to_<tgt>`, reported on stderr. Entities whose
`expr` is a SQL expression, or whose primary is ambiguous, are skipped. The time spine model
MetricFlow requires is never imported (it sits outside `--model-path`).

**Untagged columns.** A column with no `ts_*` meta at all is still included in the Model: its
type is inferred from `catalog.json` (numeric warehouse types → `MEASURE` / `SUM`, everything
else → `ATTRIBUTE`), except that a MetricFlow entity or dimension column, or a column whose
name ends in `_ID` / `_KEY` / `_CODE` / `_NUMBER` / `_NUM` / `_NO`, is always an `ATTRIBUTE`
(an ID key is numeric but not a measure). The inferred columns are listed on stderr;
a `ts_column_type` tag always wins. If an inferred column's display name collides with a
metric-derived formula (the docs' own `TRANSACTION_TOTAL` column vs `transaction_total` metric),
the column is renamed with the table prefix (`Fact Barbershop Transactions Transaction Total`)
and reported — declare the column with a `ts_display_name` to pick the name yourself. Declared
columns still fail fast on collisions. Fully-tagged projects (every column carries `ts_*` meta)
are unaffected.

**Excluding columns.** `ts_column_exclude: yes` on a column's `config.meta` leaves it out of
the Model's `columns[]` altogether (the Table still has it — Tables are generated server-side).
Works for physical and `ts_formula` columns; excluded columns are listed on stderr. Unlike
ThoughtSpot's `ts_hidden` (column stays in the Model, hidden in the UI) an excluded column
cannot be searched or charted from the Model at all. `ts dbt-export diff/sync` treat such
columns as intentionally absent — never "removed", never auto-deleted.

**Display names.** By default a Model column's display name is the warehouse column name
verbatim. Two ways to change that: a `ts_display_name` column meta tag in schema.yml (always
wins, per column — `ts_display_name: "Appt. Date/Time"`), or `--pretty-names` for everything
else. Re-running with `--model-guid <existing>` swaps the names on the Model already in use
without changing its GUID.

**Same-named Tables / `fqn` pinning.** Before importing, `build-model` resolves every
`model_tables[]` name to a GUID (`metadata/search`, type `LOGICAL_TABLE`) and writes it as
`fqn`. A name-only reference imports fine in a clean Org but fails with error 14502
*"Found multiple data sources with same name"* as soon as the Org holds a second Table with
that name — typical when the raw warehouse tables were registered in ThoughtSpot before the
dbt views. When several Tables share a name, the candidates' TML is exported and the one whose
`db` / `schema` / `db_table` match the manifest's `database` / `schema` / `alias` for that model
is picked (reported on stderr); if none or several match, the command exits listing the
candidate GUIDs and their locations so you can delete or rename the stale ones. The same GUID
is used for the `ts_rls_rules` Table export, which otherwise 409s (`DUPLICATE_OBJECT_FOUND`)
on a name identifier.

**Column properties read from the manifest** (from model node `columns[].config.meta` or `columns[].meta`):
`ts_column_type` → `column_type`, `ts_aggregation` → `aggregation`, `ts_synonym` → `synonyms`,
`ts_format_pattern` → `format_pattern`, `ts_index_type` → `index_type`, `ts_ai_context` → `ai_context`.

**Gates before the Model import.** The Model TML is linted (the single-document model invariants
`ts tml lint` checks on a Model file alone; `ts dbt-export build-model --import` runs the same gate,
after writing any `--output`/`--rls-out` files). I5 (`COUNT_DISTINCT` on a physical measure) is
reported as advisory, not blocking. `ts_rls_rules` are applied to their Tables **before** the Model
import, for every Table the Model joins, including join targets outside `--model-path`; a lint
finding, or a Table whose rules did not apply, stops `ts dbt build-model` with a non-zero exit
before the Model is imported. (`ts dbt-export build-model --import` does not apply rules yet: it
warns, as before.)

**Note:** `description` and `ts_ai_context` are populated from the compiled manifest. If absent in
the imported Model, trigger a new dbt Cloud job run to compile the latest schema.yml changes, then
re-run `ts dbt build-model`.

A `WARNING` status about "misconfigured suggestion settings" in the response is expected for columns
without explicit `ts_index_type` — the Model imports correctly.

### `ts dbt trigger-job`

Trigger a dbt Cloud job run and wait for it to complete. Use before `ts dbt generate-tml` or
`ts dbt build-model` to ensure the latest `schema.yml` changes (`description`, `ts_ai_context`,
and other `meta:` fields) are compiled into the manifest and catalog artifacts.

**List available jobs** (no `--job-id` — prints JSON with `id`, `name`, `description`, `last_successful_run` and exits):

```bash
ts dbt trigger-job --dbt-cloud-profile {profile_name}
```

**Trigger a specific job and wait for completion:**

```bash
ts dbt trigger-job --dbt-cloud-profile {profile_name} --job-id {job_id}
```

Returns JSON with `run_id`, `job_id`, `status`, and `finished_at` on success. Exits non-zero
if the run ends in `Error` or `Cancelled` — and first prints, on stderr, the name of the first
failed run step plus the last 40 non-empty lines of its log (ANSI codes and `Sending event:`
tracking noise stripped), so a parse-time failure such as MetricFlow's `Invalid name …` /
`Semantic Manifest validation failed` is readable without opening dbt Cloud.

| Flag | Default | Description |
|---|---|---|
| `--dbt-cloud-profile` | required | Profile name (reads account-id, project-id, dbt-url, token from keychain) |
| `--job-id` | — | Job ID to trigger; omit to list available jobs |
| `--wait` / `--no-wait` | `--wait` | Wait for the run to finish before returning |
| `--poll-interval` | `15` | Seconds between status polls |
| `--timeout` | `3600` | With `--wait`: give up after this many seconds, exit non-zero with the run id and last status. The run is **not** cancelled — check it in dbt Cloud |
| `--cause` | `triggered by ts-cli` | Human-readable cause string attached to the run |

---

## `ts dbt-export` — ThoughtSpot Model → dbt project scaffold

The REVERSE direction from `ts dbt` above: generates dbt project files from an
exported ThoughtSpot Model, for `ts-convert-to-dbt`. Emit-only offline file
transform (the `ts snowflake build-sv` precedent) — no ThoughtSpot or dbt
connection is used or needed. `build` scaffolds a brand-new project (Case A);
`diff`/`sync` update an existing dbt project in place (Case B, see below).

### `ts dbt-export build`

Emits, per ThoughtSpot `model_table`: one staging dbt model
(`select * from {{ source(...) }}`) per distinct physical table, a thin
passthrough model for each role-play alias of that table, plus TWO
complementary YAML artifacts:

- **`models/schema.yml`** (primary) — plain dbt `columns:`/`data_tests:` with
  ThoughtSpot's own `ts_*` metadata tags under `meta:` (`ts_column_type`,
  `ts_aggregation`, `ts_synonym`, `ts_format_pattern`, and others on columns;
  `ts_join_cardinality`/`ts_join_type`/`ts_join_name` on a `relationships:`
  test). This is what a `dbt run`/`dbt compile` + `dbt docs generate` (Core) or
  `dbt compile --write-catalog` (Fusion) step
  compiles into `manifest.json`/`catalog.json` — the actual artifact
  ThoughtSpot's `ZIP_FILE` import reads (`file_content` on `dbtGenerateTml`).
  Uses current dbt config syntax (`config: {meta: ...}`, `data_tests:` +
  `arguments: {to, field}`) rather than the older bare `meta:`/`tests:`
  shape — live-verified against `dbt-fusion parse` and a compiled
  `manifest.json` inspection (2026-08-27), and against **dbt-core 1.12.4**
  (2026-09-10): a generated project parses clean and its manifest carries the
  `alias`, every `ts_*` column tag and every `ts_join_*` test.
- **`models/semantic_models.yml`** (secondary) — the legacy top-level
  `semantic_models:`/`metrics:` MetricFlow spec (entities from the Model's
  joins, dimensions, measures), for ThoughtSpot's separate MetricFlow-import
  feature (documented only through "dbt 1.7 and earlier"). **Opt in with
  `--semantic-models`.** Off by default: with a time dimension present,
  dbt-core fails to parse the project unless a `metricflow_time_spine` model
  exists and none is generated. The file itself now satisfies dbt-core
  otherwise (primary entity and `agg_time_dimension` are emitted; measures
  with no MetricFlow `agg` — `STD_DEVIATION`/`VARIANCE`/`NONE` — are left out
  and reported as UNMAPPED). ThoughtSpot reads the file but, as of 2026-10-06,
  imports none of its measures (ts-convert-to-dbt open-items #2).

Formula (calculated) columns are not translated in either artifact — dbt's
metric taxonomy (simple/ratio/cumulative/derived) is a different problem —
see `agents/shared/mappings/ts-dbt/ts-dbt-formula-translation.md`. Every formula column is reported in
`skipped_formulas`. Full details and open questions:
`agents/cli/ts-convert-to-dbt/references/open-items.md`.

This command generates a dbt **project** only — it does not run `dbt build`,
zip anything, or call the dbt Cloud API. Getting the result back into
ThoughtSpot is a separate, connection-type-specific hand-off (see
open-items.md #7): `ZIP_FILE` connections need a local `dbt run`/`dbt
compile` + `dbt docs generate` (Core) / `dbt compile --write-catalog` (Fusion), then `ts dbt create --import-type
ZIP_FILE --project-name <name> --file <target dir>` (the CLI builds the archive); `DBT_CLOUD` connections need the generated files committed into
the dbt-Cloud-connected repo and a dbt Cloud job run, with no local artifact
file at all.

`ts tml export` has no `--output-dir` — it always prints its `--parse` array
to stdout (per the output convention above). Split that array into the
per-file shape this command reads before calling it:

```bash
ts tml export {model_guid} --parse --associated > export.json
python3 -c "
import json, pathlib
items = json.load(open('export.json'))
out = pathlib.Path('export'); out.mkdir(exist_ok=True)
for it in items:
    name = 'model.json' if it['type'] == 'model' else f\"table_{it['tml']['table']['name']}.json\"
    (out / name).write_text(json.dumps(it['tml']))
"
ts dbt-export build --model export/model.json --tables-dir export/ \
  --project-name sales --source-name warehouse --output-dir ./sales_dbt
```

| Option | Default | Description |
|---|---|---|
| `--model` | *(required)* | Path to Model TML JSON (from `ts tml export --parse`) |
| `--tables-dir` | *(required)* | Directory with Table TML JSON files |
| `--project-name` | *(required)* | dbt project name (`dbt_project.yml` `name:`) |
| `--source-name` | *(required)* | dbt source name for the generated `sources.yml` |
| `--output-dir` | *(required)* | Directory for the generated dbt project files. **Refused if it already holds a dbt project** (or any file `build` would write) — nothing is written; use `diff`/`sync` for an existing project. Writes are all-or-nothing |
| `--target-schema` | no | A **check, not a setting**: the schema your dbt profile builds into. Refuses if it equals a source Table's schema (the aliased models would overwrite their own sources). Where dbt builds is decided by `profiles.yml` `schema:` |
| `--semantic-models` | no | Also write `models/semantic_models.yml` (see above) |

A Model spanning more than one (database, schema) pair gets one `sources:`
entry per pair (`<source-name>_1`, `<source-name>_2`, ...) — dbt puts
`database:`/`schema:` at the source level, not per table.

**Output (stdout):** JSON summary — `{project_name, output_dir,
files_written, tables, dimensions, time_dimensions, metrics,
skipped_formulas, skipped_composite_joins, constraint_joins, renamed_models,
unmapped_properties}`.
- A table that appears in the Model **only** through role-play aliases still gets
  its base staging model, so every alias's `ref()` resolves.
- Two tables whose dbt model names collide (`Sales Data` / `SALES_DATA`) are
  disambiguated with `_2`, `_3` … in `model_tables` order — listed in
  `renamed_models` and printed as `RENAMED` lines. Two tables adopting one
  existing model (Case B) are refused.
- `unmapped_properties` also reports a second Model column on the same physical
  column (`duplicate_db_column` — the first column's tags are kept, not blended)
  and the Model's own `description` / `parameters` / `filters`, which have no dbt
  equivalent.
**Composite-key joins** are written as dbt `foreign_key` constraints (`columns` / `to` /
`to_columns`) on the FK-side model, with type/cardinality in a `ts_join_options` meta tag;
`constraint_joins` counts them. `skipped_composite_joins` is now non-zero only when
`semantic_models.yml` is written (MetricFlow entities are single-column).
Diagnostics (skipped formulas/joins, unmapped properties) on stderr.

### `ts dbt-export diff` / `ts dbt-export sync` — Case B (update an existing project)

Mirrors `ts snowflake diff`'s "Mode C" pattern rather than a general YAML
merge tool: regenerate the project in memory from the current Model +
Table TML, then compare it against what's already on disk at
`--project-dir`. Diffing is scoped to the PRIMARY artifact only
(`models/schema.yml` — `ts_*` meta tags + `relationships` tests);
`models/semantic_models.yml` is not diffed (see
`agents/cli/ts-convert-to-dbt/references/open-items.md` #4).

- **`diff`** — read-only. NEVER writes anything, anywhere. Prints a
  change-set to stdout: `new_tables`/`removed_tables` (dbt models the Model
  would/wouldn't produce vs. what's on disk, detected from `.sql` file
  presence — a table can have zero classified columns/joins and so have no
  `schema.yml` entry at all), `changed_tables` (per-column `ts_*` meta tag /
  `description` / relationships-test differences, for models that exist on
  both sides — keys `new_columns`, `removed_columns`, `modified_meta`,
  `modified_description`, `new_relationship`, `removed_relationship`,
  `modified_relationship`), and `new_source_tables`/`removed_source_tables`
  (the same comparison for `models/staging/sources.yml`'s table entries).
  `modified_description` lists exactly what `sync --update-metadata` would
  write: a non-empty description that differs from the one on disk. A
  description cleared in ThoughtSpot is neither reported nor applied — the
  dbt text is kept.
- **Existing names are adopted, not overwritten.** Case A names staging
  models `stg_<table>` by dbt convention, but an existing project may have
  renamed them. `diff`/`sync` therefore pair each Model table with the on-disk
  model that selects from its warehouse table — `{{ source('<src>', 'APPOINTMENTS') }}`
  → `appointments.sql` — and reuse that model's name for the regenerated
  `.sql`, `schema.yml` block and `ref()` targets. The pairing is reported as
  `adopted_names` (`{"APPOINTMENTS": "appointments", ...}`) in the change-set.
  A table selected by two different models is ambiguous and falls back to the
  default name; role-play aliases (`dim_<alias>`) are never renamed.
  When the ThoughtSpot Tables were themselves created **from** dbt
  (`ts-convert-from-dbt`), they point at the models' *output* relations
  (`ANALYTICS_DB.DBT_ANALYTICS.BARBERS`), not at any source — those are matched to
  the model of the same name as the Table's `db_table` (`barbers`), listed
  under `dbt_output_tables`, and excluded from the `sources.yml` comparison
  (the project's same-named source entry is the model's input, not the Table).
  `removed_tables` is scoped to the directories the adopted models live in
  (`scoped_to`) so unrelated marts/sources in a shared project aren't reported.
- **`sync`** — writes ONLY what's purely additive: new tables' `.sql`
  files, their `models/schema.yml` model blocks (appended — creates
  schema.yml if missing), and their `models/staging/sources.yml` table
  entries (merged into the matching database/schema source block, or a new
  source block if none matches). Anything touching a table that already
  exists (`changed_tables`, `removed_tables`, `removed_source_tables`) is
  **never** auto-applied — it's printed in the same change-set shape for
  manual review, exactly like `diff`'s output.
- **`sync --update-metadata`** — additionally applies `changed_tables` to models
  that already exist: the `ts_*` keys this generator OWNS in column and model
  `config.meta`, column `description` (when the fresh one is non-empty),
  new columns appended, relationship tests added/replaced, and `removed_columns`
  deleted only when the entry is entirely `ts_*`-originated (a description,
  non-`ts_*` meta key or custom test keeps it for manual review). Run
  `ts columns impact` before committing any auto-deleted column.
  `removed_tables`/`removed_source_tables` are still never applied.

**Tag coverage.** `build` emits, and both `build-model` paths read
back, **all 13 column tags ThoughtSpot documents**
(docs.thoughtspot.com/cloud/26.9.0.cl/dbt-integration-metadata-tags):
`ts_column_type`, `ts_aggregation`, `ts_synonym`, `ts_format_pattern`,
`ts_index_type`, `ts_index_priority`, `ts_attr_dim`, `ts_additive`,
`ts_spotiq_pref`, `ts_hidden`, `ts_calendar_type`, `ts_currency_type`,
`ts_geo_config` — plus the three join tags and the ts-cli extensions
`ts_ai_context`, `ts_display_name`, `ts_formula` and model-level
`ts_rls_rules`. `ts_currency_type` and `ts_geo_config` are **nested blocks**
with a `type:` discriminator, not flat values. `tml_properties_from_ts_meta`
is the single inverse used by every read path, and
`TestFullPropertyRoundTrip` asserts TS → schema.yml → TS equality
property-for-property, including all four geo roles and all three currency
forms.

Properties with no `ts_*` tag at all (`value_casing`, `custom_order`,
`default_date_bucket`, `search_iq_preferred`) and the instance-local
custom-map geo role are **reported** in `unmapped_properties`, never dropped
in silence.

**`--update-metadata` never deletes a tag.** It writes every `ts_*` value the
fresh generation carries over the existing one and keeps everything else as
written — non-`ts_*` keys, and any `ts_*` tag the ThoughtSpot Model does not set.
A missing setting cannot tell "never set in ThoughtSpot" from "removed there", and
clearing on that guess deleted hand-authored `ts_hidden` / `ts_calendar_type` /
`ts_currency_type` / `ts_geo_config` values with no report. Kept `ts_*` tags are
listed in `preserved_meta` and on stderr, and `diff`'s `modified_meta` reports
only what `sync` writes, so a kept tag is never shown as a pending removal.

A column that left the Model is deleted only when its entry holds nothing but
what `build` generates (`ts_column_type` present, only `ts_*` meta, no
description, no other dbt settings, no tests beyond the managed relationship
test); every other removed column is reported for review.

```bash
ts dbt-export diff --model export/model.json --tables-dir export/ \
  --project-name sales --source-name warehouse --project-dir ./sales_dbt
ts dbt-export sync --model export/model.json --tables-dir export/ \
  --project-name sales --source-name warehouse --project-dir ./sales_dbt
```

| Option | Default | Description |
|---|---|---|
| `--model` | *(required)* | Path to Model TML JSON (from `ts tml export --parse`) |
| `--tables-dir` | *(required)* | Directory with Table TML JSON files |
| `--project-name` | *(required)* | dbt project name (must match the existing project) |
| `--source-name` | *(required)* | dbt source name (must match the existing `sources.yml`) |
| `--project-dir` | *(required)* | Path to the EXISTING dbt project to compare against |
| `--update-metadata` | off | `sync` only — also update `ts_*` meta, descriptions and relationship tests on existing models (see above) |
| `--dry-run` | off | `sync` only — compute and print the change-set, then return **before any write** |
| `--format` | `json` | `json` (the scripting contract) or `md` (the same change-set as markdown) |

**`--dry-run` and `--format md` (v0.133.0).** `sync --dry-run` returns before
the first write — including under `--update-metadata`, the flag that rewrites
existing files — and prints exactly what `diff` prints. Both go through one
renderer over one change-set (`build_case_b_report`), so the plan you review
is the plan that gets applied; they cannot describe it differently.

`--format md` renders the same data as markdown, leading with the two
`removed_*` lists because those are the only lines that need a human decision
— everything else is either applied or reported for information.

**CAVEAT:** `sync`'s `schema.yml`/`sources.yml` writes are a full YAML
parse-then-dump round-trip (the same mechanism `build` already uses to
generate these files from scratch) — appending reformats the WHOLE file and
does not preserve comments. Only run `sync` against a version-controlled
project and review `git diff` before committing.

**Unreadable property files stop `sync`.** Every `*.yml` and `*.yaml` file under
`models/` is parsed before anything is written. dbt renders Jinja before parsing
YAML, so `{% for %}` blocks or an unquoted `{{ doc('x') }}` are valid dbt and not
valid YAML; such a file is listed in `unreadable_files` (with `diff`, and
`sync --dry-run`, warning that the plan is incomplete), and a real `sync` exits 1
without writing. Earlier builds read such a file as empty and rewrote it with
only the generated models. When `sync` does write, every file is staged first
and swapped in together, so a failure part-way leaves the project unchanged.

**Output (stdout):** the change-set JSON — `{unreadable_files, new_tables, removed_tables,
changed_tables, new_source_tables, removed_source_tables}` (`sync` adds a
`written` field listing what it wrote, and a `preserved_meta` field —
`{"<model>.<column>": [unmanaged ts_* keys]}` — whenever `--update-metadata`
left a hand-authored tag alone). Diagnostic counts on stderr. Source tables and
their `database`/`schema` are matched case-insensitively, as the warehouse does
(`orders` in `db.s` is ThoughtSpot's `ORDERS` in `DB.S`); a new source block that
would reuse an existing source name at a different location is refused rather
than written, since dbt rejects duplicate source names.

---

### `ts dbt-export build-model` — assemble a ThoughtSpot Model TML from schema.yml

Reads `ts_*` column meta tags and `ts_join_*` relationship-test metadata from a
dbt `schema.yml` and assembles a single unified ThoughtSpot Model TML. Useful when
`ts dbt generate-tml` splits a multi-fact ThoughtSpot model into separate models
(one per FK-source (fact) table, each with its direct join targets — see
`ts-convert-from-dbt/references/open-items.md` #11).

Emit-only offline transform: no ThoughtSpot profile or dbt connection is needed.
Pipe the output to `ts tml import --profile {name}` to import the assembled model.

```bash
ts dbt-export build-model \
  --schema-yml models/staging/barbershop/schema.yml \
  --model-name BARBERSHOP_OPERATIONS \
  | ts tml import --profile Embed-1-Prod
```

Or write to a file for review first:

```bash
ts dbt-export build-model \
  --schema-yml models/staging/barbershop/schema.yml \
  --model-name BARBERSHOP_OPERATIONS \
  --output ~/barbershop_model.json
```

| Option | Default | Description |
|---|---|---|
| `--schema-yml` | *(required)* | Path to `schema.yml` with `ts_*` meta tags and `ts_join_*` relationship tests |
| `--model-name` | *(required)* | Name for the ThoughtSpot Model (`name:` in TML) |
| `--output` / `-o` | stdout | Write TML JSON to this file instead of stdout |
| `--rls-out` | — | Directory for per-Table `rls_rules` JSON (RLS lives on the Table TML, so this Model-only command writes it for manual merge). A model or alias name that is not a plain file name (`/`, `..`) is refused before anything is written. A malformed `ts_rls_rules` tag stops the command naming the model and the missing key |
| `--model-guid` | — | Update this existing Model in place: sets `guid` at the document root and, with `--import`, imports with `create_new=false` |
| `--import` | off | Import the assembled TML rather than only emitting it. Requires `--profile` |
| `--profile` / `-p` | `TS_PROFILE` | ThoughtSpot profile — only used by `--import` |

**`--model-guid` / `--import` (v0.133.0).** Before these, updating an existing
Model meant emitting the TML, hand-inserting `"guid": "..."` at the document
root, then piping to `ts tml import` — a manual edit between two commands
where getting it wrong, or skipping it, does not fail. It silently creates a
**second Model** beside the one you meant to update. `--model-guid` places the
guid at the root (the one placement ThoughtSpot accepts — see
`thoughtspot-model-tml.md`) for both the emitted file and the import, and
`--import` keeps the guid-bearing document and `create_new=false` in one call.
Importing without `--model-guid` warns on stderr that it is creating a new
Model.

**Output (stdout):** ThoughtSpot Model TML as JSON — `{"model": {...}}` with
`model_tables[]` (join graph from `ts_join_*` tests) and `columns[]` (column
properties from `ts_*` meta tags), plus `guid` at the root when `--model-guid`
is given. With `--import`, stdout is the import result instead —
`{status, guid, model_name, created_new, error}`.

---

## `ts alias` — column alias management

Composable pipeline for managing column aliases on a ThoughtSpot Model — display
names/descriptions per (column, locale, org, group) — covering three use cases:
language localization, tenant-based renaming, and layering locale translation on
top of tenant-specific names. Each command reads a JSON envelope from stdin and
writes one to stdout (or TML YAML for `build`), so the four compose with `|`:

```bash
ts alias export --model <guid> -p prod \
  | ts alias translate --source ai --locales de-DE,fr-FR \
  | ts alias build --merge \
  | ts alias import --model <guid> -p prod
```

| Command | Description |
|---|---|
| `ts alias export --model <guid>` | Export model columns + existing aliases |
| `ts alias translate --source ai\|file\|db` | Generate aliases from AI, CSV, or a Snowflake table |
| `ts alias build [--merge] [--format tml\|csv]` | Assemble alias output (TML or CSV) |
| `ts alias import --model <guid>` | Upload alias TML (sync or async based on size) |

### `ts alias export`

Exports a Model's columns and any existing column aliases via the TML export API
(`export_options.export_with_column_aliases: true`).

```bash
ts alias export --model <guid> -p prod
```

| Option | Default | Description |
|---|---|---|
| `--model` | *(required)* | Model GUID |
| `--profile` / `-p` | first profile / `TS_PROFILE` | ThoughtSpot profile |

**Output:** JSON to stdout — `{"model": {"guid", "name", "fqn"}, "columns":
[{"name", "description", "type"}, ...], "existing_aliases": {"columns": [...]}
| null}`.

### `ts alias translate`

Generates alias translations from one of three sources and writes a
translations envelope. `--source ai` translates every column for the given
`--locales` (language localization only — `--orgs` is rejected). `--source
file` parses a `--csv` of tenant-specific aliases (optionally filtered by
`--locales`/`--orgs`/`--groups`). `--source db` queries a Snowflake
`--table` of the same shape. Either of the last two can layer an AI locale
translation on top (`--ai-locales`, `--locale-config`, or
`--locale-config-table`) for the tenant + locale use case. `--init-table`
emits the standard `TS_COLUMN_ALIASES` / `TS_ALIAS_LOCALES` DDL and exits.

```bash
ts alias export --model <guid> -p prod | ts alias translate --source ai --locales de-DE,fr-FR
ts alias export --model <guid> -p prod | ts alias translate --source file --csv aliases.csv
ts alias export --model <guid> -p prod | ts alias translate --source db --sf-profile sf --table DB.SCHEMA.TS_COLUMN_ALIASES
ts alias translate --init-table --sf-profile sf
```

| Option | Default | Description |
|---|---|---|
| `--source` | *(required unless `--init-table`)* | `ai`, `file`, or `db` |
| `--locales` | — | Comma-separated locale codes (required for `--source ai`; optional filter for file/db) |
| `--orgs` | — | Comma-separated org names to filter (file/db only) |
| `--groups` | — | Comma-separated group names to filter (file/db only) |
| `--input` | stdin | Input JSON envelope file |
| `--translator` | `claude` | AI backend: `claude` or `cortex` |
| `--api-key-env` | `ANTHROPIC_API_KEY` | Env var name for the Anthropic API key |
| `--sf-profile` | — | Snowflake profile name |
| `--table` | — | Snowflake table (`--source db`) |
| `--csv` | — | CSV file path (`--source file`) |
| `--ai-locales` | — | Comma-separated locales for an AI overlay on file/db |
| `--locale-config` | — | YAML file for a per-org locale config |
| `--locale-config-table` | — | Snowflake table for a per-org locale config |
| `--init-table` | `false` | Emit DDL for the alias + locale tables, then exit |
| `--profile` / `-p` | first profile / `TS_PROFILE` | ThoughtSpot profile |

A malformed AI response (wrong shape, wrong count, unknown column) is retried
once with a stricter prompt; a second failure raises.

**Output:** JSON to stdout — `{"model", "translations": [{"column", "locale",
"alias", "description", "org", "group"}, ...], "existing_aliases"}`.

### `ts alias build`

Assembles `column_alias` TML YAML from a translations envelope. With
`--merge`, existing aliases (from the export envelope) are preserved and only
overwritten where the `(column, locale, org, group)` key matches a new
translation; without it, the new translations fully replace prior aliases.

```bash
ts alias translate ... | ts alias build
ts alias translate ... | ts alias build --merge
ts alias build --input translations.json --merge
ts alias build --input translations.json --format csv > aliases.csv
```

| Option | Default | Description |
|---|---|---|
| `--input` | stdin | Translations JSON envelope file |
| `--merge` | `false` | Merge with existing aliases instead of replacing them |
| `--format` | `tml` | Output format: `tml` (column_alias YAML) or `csv` (ThoughtSpot CSV upload format) |

**Output (tml):** `column_alias` TML YAML to stdout. `tml_size_bytes: <n>` and any
size warning/error go to stderr. Warns above 20 MB; errors (exit 1) above the
25 MB platform import limit.

**Output (csv):** ThoughtSpot CSV upload format (`Column,locale,alias,description,org_name,group_name`) to stdout. Row count emitted to stderr.

### `ts alias import`

Uploads `column_alias` TML to ThoughtSpot, picking sync vs. async import
based on payload size.

```bash
ts alias build ... | ts alias import --model <guid> -p prod
ts alias import --model <guid> -p prod --file alias.yaml
ts alias import --model <guid> -p prod --dry-run --file alias.yaml
```

| Option | Default | Description |
|---|---|---|
| `--model` | *(required)* | Model GUID |
| `--profile` / `-p` | first profile / `TS_PROFILE` | ThoughtSpot profile |
| `--file` | stdin | TML file path |
| `--dry-run` | `false` | Validate only (`VALIDATE_ONLY` import policy) |

Payloads under 5 MB import synchronously. 5–25 MB import asynchronously and
poll `.../tml/async/status` until `COMPLETED`/`FAILED` (~10–15 minutes for
large payloads). Above 25 MB is rejected before any API call.

**Output:** JSON to stdout — the import (or async status) response.

---

## `ts tenancy` — provision an Org/user/group topology from a spec

Standing up the multi-tenancy pattern end to end — publish, alias, share, secure — needs a
cluster with several Orgs, users assigned to them, and **per-Org groups with the right
members**. That was undocumented tribal knowledge (BL-137), and the part most often got
wrong is not the tedious part.

**Groups are per-Org, and that is the whole difficulty.** `Analyst` in the Primary Org and
`Analyst` in a tenant Org are different principals; a `ts share` or column-security
manifest naming the wrong one fails with `Invalid group identifiers`. `ts tenancy verify`
and the spec validator refuse an incoherent topology at plan time rather than letting a
half-built cluster look finished.

```bash
ts tenancy export  [--org O ...] [--out F] [--marker M] -p prod
ts tenancy apply   --spec F [--tenant T] [--password-env VAR] [--dry-run] -p prod
ts tenancy verify  --spec F [--tenant T] -p prod
ts tenancy teardown --spec F --org O [--org O] [--tenant T] --yes [--dry-run] -p prod
```

The primitives are available on their own: `ts orgs create`, `ts users create`,
`ts groups create` / `search` / `add-member` (all per-Org).

### The spec

```yaml
marker: ts-tenancy-fixture        # stamped into every created object; teardown requires it
orgs:
  - name: ORG1
groups:                            # keyed by Org — this is the load-bearing part
  Primary: [{name: Analyst, privileges: [AUTHORING, A3ANALYSIS]}]
  ORG1:    [{name: Demo Retail Group}]
users:
  - name: guest1
    email: guest1@example.com
    account_type: LOCAL_USER       # or SAML_USER / OIDC_USER / LDAP_USER — no password
    orgs: [Primary, ORG1]
    groups:
      Primary: [Analyst]
      ORG1:    [Demo Retail Group]
```

A captured reference topology ships at
[`tools/fixtures/tenancy-reference.yaml`](../fixtures/tenancy-reference.yaml).

### Behaviours worth knowing

| | |
|---|---|
| **`apply` is idempotent** | Anything present is skipped, so a run that failed halfway is simply re-run — the normal case when standing up an environment |
| **`export` captures, it does not guess** | The shipped topology is read from a working cluster, so it cannot quietly disagree with it. Built-ins are filtered on the API's own `system_group` / `system_user` flags |
| **`verify` is one-directional** | Objects the cluster has but the spec does not mention are NOT drift. A shared cluster always carries them, and flagging them would make verify permanently red |
| **`teardown` needs three things** | The spec's marker, every Org named with `--org`, and `--yes`. A user who also belongs to an unnamed Org is refused, because deleting them would strip them from it. Primary is never deleted |
| **Passwords are never a flag** | `--password-env` names a variable you export yourself; the value is read from the environment and never echoed. Federated accounts never receive one |
| **`{TENANT}` templating** | One spec, N tenants: `--tenant ACME` substitutes `{TENANT}` / `{TENANT_UPPER}` / `{TENANT_LOWER}`, matching `ts publish resolve --pattern` |

### Calling it from Python

The planning engine is **pure** — no I/O, no typer, no client — so it can be imported and
driven directly when you want the decisions without the command layer. That is a
deliberate design property (`.claude/rules/ts-cli.md`), not an accident, and it is what
makes the whole decision surface unit-testable without a live instance.

```python
import yaml
from ts_cli.tenancy_spec import parse_spec, validate_spec, substitute_tenant
from ts_cli.tenancy_plan import build_apply_plan, diff_topology, format_plan

doc  = yaml.safe_load(open("tools/fixtures/tenancy-reference.yaml"))
doc  = substitute_tenant(doc, "ACME")          # optional: resolve {TENANT}
spec = parse_spec(doc)

problems = validate_spec(spec)                  # ALL problems, not just the first
if problems:
    raise SystemExit("\n".join(problems))

# `current` is the live reading; omit it to plan against an empty cluster.
for line in format_plan(build_apply_plan(spec)):
    print(line)
```

`current` has the shape `{"orgs": [...], "groups": {org: [...]}, "users": [...],
"members": {org: {group: [user]}}}`. `ts tenancy`'s own `_read_cluster` builds it, and
`diff_topology(spec, current)` is what `verify` reports.

Reading live state still needs the command layer (`ts_cli.commands.tenancy._read_cluster`),
which owns the auth and the per-Org clients. Prefer the CLI unless you specifically want
the planning decisions in-process.

**Production note.** The engine is production-capable — a real tenant's Org, groups and
users are the same operation — but production onboarding is usually *partial* (the Org is
created, users arrive via SSO), and selective application (`--only orgs,groups`) plus a
wrapping skill are tracked in BL-143, not implemented here.

---

## `ts migrate scan-sets` — Phase 0: which tenants are blocked by Sets

**Read-only, and needs no target Org**, so it runs before any clean Org exists.

Before planning a migration wave — or committing to build Phase 2 at all — the programme
needs one number: **how many tenants actually use Sets.** That answer decides whether Sets
support gates the whole programme or is a tail of stragglers. This command produces it.

```bash
ts migrate scan-sets --all-models --source-profile prod
ts migrate scan-sets --source-org ORG1 --source-org ORG2 --all-models -o ./scan/ -p prod
ts migrate scan-sets --models-file candidates.csv --source-profile prod
```

### Why Sets block

Verified live 2026-07-26. Three facts:

1. A Set creates a `LOGICAL_COLUMN` **owned by the Model**. Its header `type` is often
   blank (2 of 3 live Sets; only some read `COHORT_*`), so membership is decided by the
   presence of `cohortConfig` in the Model's cohort listing, never by type (BL-325).
2. It **does not appear in the Model's TML at all**.
3. It **blocks publishing** the Model and every Answer and Liveboard on it, used or not.

Fact 2 is the dangerous one, and it dictates the implementation: because the column is
invisible in TML, a lift-and-shift would **silently drop** Sets rather than fail. So the
scan reads each Model's cohort listing through the shared Set discovery
(`ts_cli/sets/discover.py`) — a TML inspection reports a clean Model that is in fact
blocked. Membership is the presence of `cohortConfig`, never the header `type`, which was
blank on 2 of 3 live Sets (BL-325). A Model whose listing fails is reported **blocked**,
with the cohort column `(discovery incomplete)`, never clean; `apply`'s self-scan refuses it
the same way.

### Output

`sets-scan.json` and `sets-scan.md`, carrying the **denominator** as well as the count:
"three blocked Orgs" is not a decision, "three of twelve" is.

The per-object detail is the point. "Blocked" alone is a dead end; "blocked by these four
Answers" is something a tenant can act on — some Set-based content is stale, or rebuilds
trivially as a filter, and retiring it turns a blocked tenant into a migratable one
without waiting for the platform.

```json
{"scanned": {"orgs": 12, "models": 340},
 "summary": {"orgs_blocked": 3, "models_blocked": 4, "objects_affected": 17,
             "models_incomplete": 1},
 "blocked": [{"org": "Tenant1", "model": "Sales", "model_guid": "...",
              "cohort_columns": [{"name": "RSET_QTY_BINS", "guid": "..."}],
              "dependents": [{"type": "ANSWER", "name": "Q4 cohort view", "guid": "..."}]},
             {"org": "Tenant2", "model": "Ops", "model_guid": "...",
              "cohort_columns": [{"name": "(discovery incomplete)", "guid": ""}],
              "dependents": []}],
 "discovery_notes": [{"org": "Tenant2", "kind": "discovery_failed",
                      "object": "Ops (...)", "detail": "cohort listing failed: ..."}]}
```

`summary.models_incomplete` counts the Models in `blocked` **only** because their cohort
listing failed or returned a row that is not a recognisable Set; `discovery_notes` (kinds
`discovery_failed`, `unrecognised_row`) names each one and why. Such a Model is blocked
because its Set list is unknown, not because a Set was found — check it before planning
around it.

### What happens to a blocked tenant

`ts migrate apply` **refuses** any Model carrying a cohort column, with **no override
flag** — silently leaving content behind is precisely the failure mode fact 2 already
makes likely. A blocked tenant retires the dependent content, rebuilds it, or waits for
Sets support on published objects (expected roughly 3–6 months from 2026-07).

Set usage is a **risk class in the batching strategy**, not a stop on the programme:
low-risk tenants migrate now, Sets-using tenants form a later batch.

### Cost

One cohort-listing call per Model (0.3–1.7s each, live). The earlier design — one
cluster-wide `LOGICAL_COLUMN` search per Org — did not finish in 2h45m on se-thoughtspot
(BL-325). Dependents are walked only for Models that actually carry a cohort column, and
are queried as `LOGICAL_COLUMN`; the default `LOGICAL_TABLE` returns nothing for a Set.

---

## `ts audit` — environment health audit

`ts audit run` runs the deterministic rules behind the `ts-audit` skill against one or more
Models and prints a JSON report; `ts audit report` renders that JSON as a self-contained
HTML page. The rules are data — a YAML catalog in `ts_cli/audit/catalog/` run by a small
rule engine. What each rule detects is in `agents/cli/ts-audit/references/check-catalog.md`
(generated from the catalog); how to add, change or retire one is
`agents/cli/ts-audit/references/rule-authoring.md`.

```bash
ts audit run --models <guid> --angles A,D --assessment spotter --profile myprofile -o audit.json
ts audit run --all-models --connection "Snowflake Prod" --dry-run --profile myprofile
ts audit run --all-models --connection "Snowflake Prod" --profile myprofile -o audit.json
ts audit report audit.json -o report.html
```

| Flag | Default | Description |
|---|---|---|
| `--models`, `-m` | — | Model GUID to audit (repeatable). One of `--models`, `--all-models` or `--snapshot-in` is required; ignored with `--snapshot-in` |
| `--all-models` | off | Audit every visible Model (hidden and incomplete Models are not audited). A Model is a `WORKSHEET` search result with `worksheetVersion: V2`; legacy Worksheets are skipped and counted. Not with `--models` or `--snapshot-in` |
| `--connection`, `-c` | — | With `--all-models`: keep only Models with a Table on this connection (display name, case-insensitive; repeatable). Goes through the Tables, since a Model's search result rarely names a connection: the Tables (and SQL Views) whose `dataSourceName` matches, then the Models depending on them directly or through Views (breadth-first, 15 sources per dependents call, depth 4; Views cut off by the cap are counted as `views_not_followed`). Hidden Tables are searched. A Model with **any** Table on a chosen connection is in scope. A name matching no Table exits 1, naming it. Logic in `ts_cli/audit/scope.py` |
| `--dry-run` | off | With `--all-models`: write the resolved scope (`models`, `model_count`, `legacy_worksheets_skipped`, `connections`, `tables_by_connection`, `views_not_followed`) as JSON to `--output` or stdout, and stop. Not with `--snapshot-out`. An empty scope exits 1, with or without `--dry-run` |
| `--angles`, `-a` | all | Comma-separated catalog categories, a subset of `A,D,H,P,S`; a rule runs when any of its categories is selected. A repeated letter counts once; an unknown letter, or a value naming none (`""`, `","`), is a usage error — omit the flag for all |
| `--assessment` | `general` | The assessment profile (`spotter` = Spotter-ready, `general`): which bar the profile-aware rules measure against. What each profile changes — pass marks, severities, lines — is generated from the rule catalog into `agents/cli/ts-audit/SKILL.md` (Step 2b) and `agents/cli/ts-audit/references/check-catalog.md`; it lives in `ts_cli/audit/catalog/` (`profiles.yaml` and each rule's `profiles:` block). The report header names the assessment used. With `--snapshot-in` the default is the assessment the snapshot was captured with; passing the flag overrides it (noted on stderr) |
| `--output`, `-o` | stdout | Write the JSON report to a file |
| `--snapshot-out` | — | Also write the fetched audit data (Model, Table and Answer TML, dependents, metadata, AI instructions, custom calendars, connection settings (derived facts only), usage (GUIDs and counts), warnings) to this directory, then audit as normal. One JSON file per field plus `manifest.json` (`format`, `ts_cli_version`, `created`, `angles`, `needs` — the data fetched —, `files`). Refused if the data would not read back unchanged. The directory is checked before anything is fetched: refused inside a git work tree (a snapshot is real exported TML), or when it is non-empty and holds no earlier snapshot (a `manifest.json` that reads as one `--snapshot-out` wrote; any other file of that name does not count) |
| `--snapshot-in` | — | Audit a `--snapshot-out` directory instead of fetching: no profile, no network. `--angles` defaults to the captured angles. Any selection may be replayed whose rules read only data the snapshot captured (its manifest's `needs`); one whose rules read data that was not captured is an error naming the rules and the missing data — e.g. `--angles H` (Answers, Sets) on a snapshot taken with `--angles A`, while `--angles D` on the same snapshot replays, since D reads only always-fetched data. Cannot be combined with `--snapshot-out` |

**Fire rates.** `ts audit fire-rates --snapshot-in <dir> [--assessment general|spotter]`
replays a snapshot and reports, per rule, how many of its objects it fires on (Models for
a Model, column or join rule, Tables for a Table, RLS or metadata rule, Answers, Sets) and at which severities. A rule at MEDIUM or above on more than half
of its objects **warns** (stderr) unless its catalog entry carries a current
`fire_rate_reviewed` for that assessment: under 180 days old, and the rate not more than
10 points above the one reviewed. A rule whose findings name no object (H8, D12) is
listed but never warns, and so does D8 (reported once per group of duplicates, it cannot
reach half). Only objects the run judges are counted (Models and Tables excluded as
unreadable are not). JSON rows to stdout — counts only, no names or guids — and it exits 0
whatever it finds (1 on a usage error or an unreadable snapshot). `scripts/pr-ready.sh` runs it for both assessments when
`TS_AUDIT_SNAPSHOT` names a snapshot directory (kept outside the repo).

**What is fetched.** Model TML with its associated Table TML, metadata headers (of the
Models and of every source they use, SQL Views included) and dependents, always; AI
instructions, Answer TML, Sets, the connections' custom calendars, the connections'
settings and each Model's usage only when a selected rule declares them (`requires`/`uses`), so a narrow
`--angles` fetches less. The JSON records
what was fetched as `corpus.fetched_needs`. On the AI-instructions lookup, a final 401 (after
the client's one re-authentication), a 429, or any `requests` exception raised by the
request or its re-authentication aborts the run once. Any other non-2xx (403, 404, a 5xx
after the client's retries, a final 1xx or 3xx, …) or a non-JSON 2xx skips that Model's AI-instruction rules
with a warning, and the Model reads `instructions_read: false` ("Could not be read" in the
report). The custom calendar search (`calendars/search`, for P22) and the connection
search (`connection/search` with details, for P23 and P24) are each one paged search per
audit, handled the same way: a final 401, a 429 or a `requests` exception aborts once;
any other failure is a warning and the data reads as unknown. P22 and P24 then judge no
Model, and P23 falls back to each source's metadata header for its type. A page holding
an entry that is not a connection fails the whole search the same way. The metadata
header search, which covers every Model source, retries a request refused as a bad
request (400 or 404) one object at a time, and skips an object still refused. Any other
refusal skips its batch. Each such warning names the status and the path, so one
unreadable source no longer ends the audit.
The connection search answers each connection's configuration, credentials included:
the fetch reduces each connection to its id, name, type and whether it uses OAuth,
PrivateLink or a template variable (and whether the OAuth reading rests only on a
client ID or secret, `oauth_m2m`: a set key whose name, ignoring case and punctuation, contains `clientid` or `clientsecret`
(`client_id`, `clientId`, `Client Secret`, `clientSecretKey`), alone or both, with no
key naming OAuth (a word starting `oauth`, so `no_auth` does not) on any
connection, or on a Databricks connection (or one whose type the search does not give)
`OAuth2ClientId`, `OAuth2Secret` or both with no other setting naming OAuth, which per-user OAuth and a service principal both
hold, so P24 reads it as to confirm), and keeps, logs and reports no configuration
value. The search shows a parameterized connection's settings without
their `${var}` tokens, so a paged `metadata/search` of CONNECTION headers adds whether
each connection is parameterized (`parameterizedConnection` or `isParameterized`). A
connection with no header, or every connection when that search fails, reads as
unknown, and P24 leaves its Models not assessed. A refused connection search is reported by its status and path
alone, never its response body.
Any other exception is a bug and propagates unchanged. A snapshot captured before
ts-cli 0.219.0 holds neither calendars nor connection settings, so replaying the P
angle from it is refused (P22 and P24 read them): capture it again. Its connection
facts are derived when they are fetched and the settings are dropped, so the snapshot
records the version of that derivation (`derived` in its manifest). One that records
an older version, or none (any snapshot written before ts-cli 0.221.0, which read the
Databricks pair as firm OAuth), has its connection facts counted as not captured:
replaying P from it is refused, saying so, and so is `ts audit fire-rates` on it,
which replays every angle the snapshot captured. Capture it again.

**Usage (`usage`, for H17 and the report).** Read from ThoughtSpot's own system Model
"TS: AI and BI Stats", found by its exact name with `metadata/search`, through
`POST /api/rest/2.0/searchdata` (`record_size: -1`): the history's first and last query
time, each Model's last query time over all the history it keeps, and each Model's
queries and distinct users over the last 180 days (the keyword filter
`[TS Query Start Time].'last 180 days'`). Every value is read by its column name, since
`searchdata` answers its columns in an order of its own. A paged `metadata/search` of
the LOGICAL_TABLEs the user can see (500 a page, hidden objects included) says which
Model IDs match nothing visible now. The current Org comes from `auth/session/user`
(`current_org`) and is recorded with the usage. Read from a non-primary Org, `searchdata`
answers that Org's usage only; read from the Primary Org, every Org's. A fourth query,
`[Model ID] [Org ID] [Org] max [TS Query Start Time]`, gives each used Model ID the Org(s)
it was queried in (`model_orgs`; the audit JSON's `corpus.usage.orgs`, `org_read` and each
not-found ID's `orgs`). It runs on its own, so a refusal, or an answer without the Org
columns, is a warning that leaves the rest of the usage readable and the Cleanup list
unsplit ("Org not read"). A Model ID queried in several Orgs keeps one entry per Org with
its last query there; its query and user counts are the Model's across every Org, never
a sum per Org. The header says the usage covers all Orgs when it was read from the
Primary Org and names more than one Org, and gives the count of Orgs the data names when
it was read elsewhere. The Cleanup view splits the not-found IDs into this Org's, other
Orgs' (grouped by Org, collapsed) and those with no Org recorded. The audit keeps GUIDs,
counts and Org names and ids only (the system Model has no Model names); a row with a
blank Model ID is dropped and counted. The history lags by about a day. The corpus records how many whole days the
history covers before the read (`usage.history_days`) and the idle days H17 judged by
(`usage.idle_days`); when the history covers fewer days than the 180-day window, the
report labels the counts with the history's span, and when it covers fewer than the idle
days, H17's report sections say it was partly judged rather than "No findings". A final 401, a 429 or a `requests` exception
aborts once; the system Model missing or ambiguous, any other refusal, a non-JSON
answer, one that cannot be read whole, or a history with no first query leaves the usage unread (null), with a warning
naming the status and path only, and H17 judges no Model while the report says "Not
read". A failed session or visible-object search is a warning that leaves the Org, or
the list of used Models not found in this Org, unknown. A snapshot written before ts-cli
0.223.0 holds no usage, so replaying H from it is refused: capture it again. One written
by 0.223.0 holds usage without Orgs: it replays, and every not-found ID reads "Org not
recorded". Logic in `ts_cli/audit/usage.py`.

**The Usage view (since 0.225.0).** With usage read, each audited Model's
`corpus.models[].usage` also carries its `status` (`active`, `idle`, `never`, `too_new`
or `not_judged`, from H17's own reading, so the view and H17 agree), its `dependents`
(`total`, `liveboards`, `answers`, `sets` and `other`, from the dependents lookup the
audit already runs, which returns the dependents the audit's user can see in its Org;
`visible`, their sum, and `complete`. `total` is null, and `visible` a lower bound, when
the Model's dependents were not read in full: its Sets not fetched, not known to be
fetched, or its Set lookup failed (the context's `sets_incomplete`; an older snapshot's
warnings name them), or its own dependents reading incomplete — dependents hidden from
the user and not returned (`hasInaccessibleDependents` without
`areInaccessibleDependentsReturned`), a body that is not a list, or the Model missing
from its batch's answer or without a dependents map (the context's
`dependents_incomplete`, with a warning naming the Model). `complete` is null for a
snapshot from before 0.225.0, which did not record that check), its `owner` (the metadata
header's author display name, else author name) and its `created` date; `corpus.usage`
gains `status_idle_days`, the idle days the statuses used (H17's, else the catalog's),
and `dependents_checked`, false when the run did not record which dependents were read
in full (a snapshot from before 0.225.0).
No new call. The report's Usage view (`#usage`, a sidebar link only when the run
fetched usage; "Not read" when it could not read it) draws one dot per Model by days
since its last query and its dependents, lists the Models in a sortable table with
status and "No dependents" filters, and exports the selected rows as CSV or as the
`ts-audit-candidates/1` JSON (ts-audit SKILL.md, "Candidates file"), built in the
browser, each stating that its dependents are those visible to the audit's user in this
Org (`dependents_scope`). Logic in `ts_cli/audit/usage_triage.py`.

**Malformed TML is not judged.** A Model whose TML, or a Table it uses, holds the wrong
shape where the audit reads one gets no findings and no readiness score, and neither do
such a Table, the Answers built on either, or the Model's Sets: a list or a single value
where a mapping belongs (`properties`, `spotter_config`, `db_column_properties`,
`model_instructions`, `rls_rules`, the document body itself), a mapping or single value
where a list of mappings belongs (`columns`, `formulas`, `filters`, `model_tables` and
their `joins`, `joins_with`, `rls_rules.rules`, an Answer's `tables` and `formulas`), or
a list entry that is not a mapping. An empty-looking value (null, `0`, `""`) reads as
empty. Each is warned on stderr and listed in the JSON as `corpus.unreadable` (the
report's "Could not be read" box), with the path, e.g. `columns[Amount].properties`.

**What was not checked.** A requested Model ThoughtSpot did not export is listed in the
JSON as `corpus.not_exported` and in the report's "Not exported" box, with the export's
own warning where one names it. A Model or Answer export batch refused as a bad request
(400 or 404) is retried one object at a time, so one deleted object costs only itself;
any other failure skips the batch, and every skip is a warning. The closing line,
`Audit complete: N finding(s) across M checks`, adds how many Models were not exported
and how many items could not be read.

A snapshot holds exported TML from the cluster it was captured on. Keep it outside the
repository — this repo is public.

## `ts sets` — reusable Set inventory and report (read-only)

Used by the `ts-object-set-manager` skill. Reports every **reusable Set** (cohort) on the
scoped Models: what depends on it, a class (keep / candidate / review), and where every
grant on it came from. **Changes nothing.**

```bash
ts sets inventory --model-contains DUNDER -p se
ts sets inventory --org ORG1 --dry-run -p se
ts sets inventory --all-orgs -o ~/sets-run/sets-inventory.json -p se
ts sets report ~/sets-run/sets-inventory.json -o ~/sets-run
```

### `ts sets inventory`

| Option | Meaning |
|---|---|
| `--model <guid\|exact name>` | Repeatable. Combinable with the others; Models are de-duplicated by GUID |
| `--model-contains <text>` | Repeatable; case-insensitive substring of a Model name |
| `--org <name\|id>` | Repeatable; every Model that Org **owns** (visibility is not ownership). Without `--org`, the profile's default Org |
| `--all-orgs` | Cluster scope: every ACTIVE Org in turn. **Ignores `--org`.** A non-ACTIVE Org is skipped and recorded as an `org_skipped` note |
| `--dry-run` | Resolve scope only — Models matched per Org on stdout, a rough time estimate on stderr. No Set scan |
| `-o`, `--output <path>` | Also write the JSON to this file (stdout always carries it) |
| `--export-tml <dir>` | Also write each Set's TML to `<dir>/<org>/<Set name>__<guid>.cohort.tml` (see below). `<dir>` must be new or empty and writable; a file, a non-empty directory, a dangling link or an unwritable path (probed by creating and removing a temp file) exits 1 before any scan, `--dry-run` included (nothing is left behind). With `--dry-run` nothing is exported |
| `--profile`, `-p` | Profile (or `TS_PROFILE`) |

At least one scope flag is required. A selector that matches no Model in any Org exits 1
with `No Model matched: …` before anything is scanned. There is no connection scope yet
(BL-328).

**How it works.** Per Model, one call to the internal cohort listing
`GET /callosum/v1/metadata/detail/{model}?type=LOGICAL_TABLE&fetchcohortcolumnsonly=true`
(0.3–1.7s live). This endpoint is **private and undocumented** (Confluence SAGE/4309319694);
a 404 means the build moved it. The public routes do not work: Model dependents omit Sets,
and a cluster-wide `LOGICAL_COLUMN` search did not finish in 2h45m. Set membership is the
presence of `cohortConfig`, never the header `type`, which is often blank. Per Set it then
reads dependents (as `LOGICAL_COLUMN`), exports each Liveboard dependent's TML to find the
visualizations (`search_query`, `answer_columns[].name`, formula `expr`) and filters that
name `[Set Name]`, and reads `DEFINED` grants on the Set and its consumers.

**`--export-tml`.** Retrieves Set TML for every Set the listing finds, **including Sets no
Answer or Liveboard uses**. The listing supplies their GUIDs: no public route gives a
Model's Sets in practical time (the Model's `export_associated` export returned none, live
2026-11-11, and a cluster-wide `LOGICAL_COLUMN` search did not finish in 2h45m). Per Set,
one public `POST /api/rest/2.0/metadata/tml/export` with the Set's GUID,
`export_fqn: true` (the file names its Model by GUID and re-imports against it) and
`edoc_format: YAML`. The TML is written **exactly as received**, never re-serialised; were
the server to answer JSON, the JSON is written as is (ThoughtSpot imports it). A file is
written only when the answer is this Set's cohort TML; anything else (HTTP error, a call
that fails after the client's retries, export status not `OK`, no TML, another object type,
a root `guid` or `info.id` naming another object, an unwritable path) writes nothing, sets
the Set's `tml_file` to `null` and adds a `tml_export_failed` note; the scan carries on.
`scope.export_tml` records the directory. Live-verified 2026-11-11 on 11 Sets covering 4 of
the 6 `cohort_type` × `cohort_grouping_type` combinations (SIMPLE group/bin, ADVANCED
column/bin); all 11 files passed a `VALIDATE_ONLY` import. One Org per subdirectory, named
as the Org label (`(default)` → `default`); names keep Unicode letters, other characters
become `_`, and each name is capped at 120 characters and 150 UTF-8 bytes (the 255-byte file-name
limit; Windows' 260-character path limit). Every path option (`-o`, `--export-tml`, and
`ts sets report`'s arguments) expands `~` itself, so a quoted path lands with the rest. A YAML answer is checked with
non-printable characters stripped, but written with them.

**Output** — JSON, schema `ts-sets-inventory/1`:

| Key | Content |
|---|---|
| `schema`, `generated_at`, `profile`, `scope` | Run metadata; `scope` echoes the selectors |
| `orgs[]` | `{org, models[], notes[]}` per Org scanned |
| `orgs[].models[]` | `{guid, name, discovery, set_count, sets[]}`. `discovery` is `COMPLETE` or `INCOMPLETE`; an `INCOMPLETE` Model has `set_count: null` — **unknown, not zero** |
| `…sets[]` | `guid, name, model_guid, model_name, author, cohort_type, grouping_type, anchor_column, class, reason, target, dependents[], dependents_complete, liveboards{}, grants[]`, plus `tml_file` (path, or `null` when the export failed) with `--export-tml` |
| `…dependents_complete` | `false` when the dependents list may be short (failed or partial lookup, an uninspected dependent type, an unreadable export). The report then shows the count as "unknown" or "≥N", never as a total |
| `…grants[]` | `{principal_id, principal_name, principal_type, permission, provenance}` |
| `notes[]` (top level) | `org_skipped`, with `reason`: `inactive` (a scope choice) or `malformed` (no `orgId`/`status` — the report marks the totals a floor) |
| `summary` | `models, models_incomplete, sets, by_class, unexplained_grants, unknown_grants`, plus `tml_exported, tml_export_failed` with `--export-tml` (present even when no Set was found) |

`--dry-run` output is `{schema, dry_run: true, scope, orgs: [{org, models}], notes}`.

**Classes** — first matching rule wins; uncertainty is resolved before any candidate verdict:

| Class | Rule |
|---|---|
| `KEEP_FILTER` | Named in a Liveboard filter |
| `REVIEW_MANUAL` | A dependent lookup failed or hid dependents, a Liveboard export was unreadable, a dependent is another type (including another Set), or a Liveboard depends on the Set but no visualization or filter naming it was found. `reason` says which |
| `KEEP_SHARED` | 2+ dependent objects, or one Liveboard with 2+ visualizations using it |
| `CANDIDATE_ANSWER` | Exactly one dependent, an Answer (`target` names it) |
| `CANDIDATE_VIZ` | Exactly one dependent, a Liveboard, one visualization (`target` names the viz) |
| `REVIEW_DELETE` | No recorded dependents — unsaved ad-hoc searches are invisible |

A Set referenced only inside a visualization formula counts as used.

**Provenance** — per `DEFINED` grant on the Set; same-principal matching, groups not expanded:

| Provenance | Rule |
|---|---|
| `DIRECT` | Edit (MODIFY) grant |
| `REQUIRED` | View, and the principal owns (authored) content that uses the Set — revoking breaks it |
| `EXPLAINED` | View, and the principal holds a grant on content that uses the Set (copied at share time) |
| `UNEXPLAINED` | View, and no consumer explains it — the only label on the review list |
| `UNKNOWN` | Grants could not be read, **or** consumers are uncertain (a failed dependents lookup, hidden dependents, a dependent with no author, an uninspected dependent type), so `EXPLAINED`/`UNEXPLAINED` cannot be decided |

`NO_ACCESS` grants are dropped.

**Per-Org `notes[]` kinds** — every one names the object:

| Kind | Meaning |
|---|---|
| `discovery_failed` | A Model's cohort listing failed or returned a non-list; the Model is `INCOMPLETE` |
| `unrecognised_row` | The listing returned a row that is not a recognisable Set; the Model is `INCOMPLETE` |
| `dependents_failed` | A Set's dependents lookup failed or reported inaccessible dependents |
| `export_unreadable` | A Liveboard dependent's TML export failed or was not Liveboard TML |
| `unrecognised_dependent` | A dependent of a type not inspected (e.g. another Set) |
| `grants_unreadable` | `fetch-permissions` failed; that Set's provenance is `UNKNOWN` |

### `ts sets report <inventory.json>`

| Option | Default | Meaning |
|---|---|---|
| `<inventory.json>` | required | Full output of `ts sets inventory` (dry-run output is refused, exit 1) |
| `-o`, `--output <dir>` | `.` | Directory for `report.html` (self-contained) and `report.md` |

**Output:** `{"html": path, "markdown": path}` on stdout. The report carries the summary, a
row per Set per Model, expandable dependents and grants, the review lists (`REVIEW_DELETE`
Sets and `UNEXPLAINED` grants — never a `REQUIRED` one) and every scan note.

**Links.** `ts sets inventory` records the cluster's `base_url` in the document, and the report
links every object that has a ThoughtSpot page: Models (`/#/data/tables/{guid}`), Answers
(`/#/saved-answer/{guid}`) and Liveboards (`/#/pinboard/{guid}`), opening in a new tab in
the HTML and as `[name](url)` in the Markdown, which also lists each used Set's dependents.
Sets are not linked (a Set is a hidden column on its Model and has no page). A link opens in
the Org the browser is signed in to. An inventory without `base_url` renders unlinked.

---

## `ts migrate apply` / `rollback` — Phase 2: move one tenant onto the published Model

Rewrites the tenant's content onto the governed published Model. For each object exactly
two things change: the **data-source reference** and the **column names**.

> **Full operator guide:** `agents/cli/ts-migrate-orgs/references/running-a-migration.md`
> — the sequence, what a human must decide, every check, and the Python API.

```bash
# ALWAYS read the plan first
ts migrate apply --source-org ACME --target-org "ACME NEW" -d ./plan --dry-run

ts migrate apply --source-org ACME --target-org "ACME NEW" -d ./plan \
  --sets-scan ./scan/sets-scan.json
ts migrate apply --source-org ACME --target-org "ACME NEW" -d ./plan --resume
```

`--plan-dir` holds the approved `column-mapping.csv` from `ts migrate audit`, and receives
`backup/` and the `state.json` ledger.

`--sets-scan` is optional: without it apply runs the Set discovery itself. A scan file that
does not carry both `discovery_notes` (list) and `summary.models_incomplete` predates BL-325 (its detection
missed blank-type Sets) and is **refused** — re-run `ts migrate scan-sets`.

**One Model per apply.** A mapping covering several Models (`audit --all-models` writes
one by design) is **refused**: apply binds every rewritten object to ONE published
target, so Model B's content would land on Model A's master — imports cleanly, renders
wrong. Split the mapping per Model and run one apply per Model.

### Three steps

| Step | What it does |
|---|---|
| `backup` | Exports everything in scope before anything is written. All-or-nothing |
| `rewrite_views` | Repoints Views **preserving what they expose**, so their content needs nothing |
| `rewrite_content` | Rewrites the chargeable Answers and Liveboards |

Views go first: in a new-Org run the View must exist before anything references it, and
content it shields is never in the content batch at all.

### Three topologies, one command

The write mode is **derived**, not configured:

| | Content | Rollback |
|---|---|---|
| Same Org, same cluster | updated in place (`guid` kept) | the backup only — weakest |
| New Org, same cluster | created fresh | delete the Org |
| New Org, different cluster | created fresh | delete the Org |

Cross-cluster needs nothing extra — cluster is a property of the profile.

### Two refusals that are the system working

**`rewrite incomplete: N source column reference(s) survive`** — the coverage gate, run
*before* the object is written. A partial rewrite imports cleanly and **renders wrong**, so
do not work around it: the named paths need adding to the transform.

**`the published Model has NO row-level security`** — after the rewrite the content reads
the *shared* published Model, so unfiltered means every tenant sees every other tenant's
rows. `--allow-unfiltered-target` is only for a deliberately single-tenant target. An
**unreadable** check also refuses.

### Rollback

```bash
ts migrate rollback --target-org "ACME NEW" -d ./plan --dry-run
ts migrate rollback --target-org "ACME NEW" -d ./plan
```

Deletes what the ledger records this run as creating — content first (with the right
metadata type per object), then Views. Already-deleted objects are skipped, so a partial
rollback can be re-run. In a new-Org run the source Org was never touched. A **same-Org
ledger is refused**: content was updated in place, so the recorded guids are the tenant's
originals — `plan/backup/` is the rollback for that topology.

---

## `ts migrate aliases` — Phase 2 step 7: one WAVE's per-Org column aliases

```bash
ts migrate aliases -m T2_PUBLISH_MODEL --target-org ORG2 -d ./plan \
    --expect-org ORG1 -p prod | ts alias build --merge | ts alias import --model <guid> -p prod
```

Emits the envelope `ts alias build --merge` consumes, so the transform, the size ceilings and
the async-import path all stay in `ts alias` rather than being restated here.

**Once per WAVE, never per tenant, and serialised.** Per-Org aliases live on the **Primary**
Org's Model and there is no delta update until 26.10, so every append re-imports the whole
document. Per tenant, tenant *k* pays for all *k* before it — O(N²) across a fleet — and past
5 MB each import goes async at 10–15 minutes. Two concurrent full-document writes clobber
each other.

**The aliases are derived from the approved `column-mapping.csv`, not retyped.** They are the
exact inverse of the rename `apply` performed: `apply` rewrote the tenant's content
`Segment` → `STRING_1`, and the alias makes `Segment` what that Org's users see. So
`column` is the published name and `alias` is the tenant's. Transcribing that by hand is a
step whose mistakes are silent — a misspelled column aliases nothing and the tenant sees the
physical name with no error. Scope is always `TS_WILDCARD_ALL`, because a tenant migration
wants every user in the Org to see the tenant's names.

Rows producing no alias: names that already agree (nothing to restore, and the document is
size-bound), an unmapped gap (no target), and `SET_BLOCKER` (the Model cannot be published
at all).

### `--expect-org` is not optional

The import **replaces** the document. An export that came back partial silently strips every
already-cut-over Org it missed, and those users see `STRING_1` where they saw `Region` — with
no error, because every entry left in the document is individually valid. This is the one
catastrophic step in the routine.

`--expect-org` names each Org that must already be present, and the wave is refused if any is
absent:

```
Refused. This wave must not be imported:
  - ORG3: already cut over, but the alias export returned NO entries for it. Merging would
    drop that Org's aliases on import and its users would see the base column names.
    Re-export before retrying
```

Coverage is checked **by Org, not by count**: a count is satisfiable by the wrong Orgs — ten
aliases for one tenant pass a "ten or more" assertion while nine tenants are being wiped.

Pass `--first-wave` instead when no Org has been cut over yet. One of the two is **required**,
because a check that defaults to off is not a check.

Also refused: a merge that came out smaller than what it merged into (unreachable with an
additive merge, asserted because the consequence is fleet-wide alias loss), and any
**overlapping scope** — `ts alias build` refuses that too, but reporting it here means one
refusal listing everything rather than a second round-trip through a serialised window.

Re-running the same wave is a **no-op**: the merged document comes out byte-identical.

> **Verify in Search Data, an Answer, a Liveboard or Spotter — nowhere else.** Aliases are
> not rendered in the Data Management app, and `metadata/answer/data` returns base names too.
> Checking either shows base names for everything and looks like total failure. **What matters
> is the Org the session is in**, not whether the user is an admin: `TS_WILDCARD_ALL` scopes to
> everyone in the Org, admins included, so an admin session in the target Org matches the same
> pathway a tenant user does. (That is the opposite of a *sharing* check, where an admin proves
> nothing.) Confirmed live 2026-07-28: an ORG1 session shows `Segment` on the published master.

## `ts calendar` — Custom calendar generation and registration

Build week-aligned custom calendars (4-4-5, 4-5-4, 5-4-4, 13x4) with correct 52/53-week
tiling, for the `ts-object-calendar-builder` skill. The pure grid/label/row logic lives in
`ts_cli/custom_calendar/*`; `commands/calendars.py` only wires typer options and I/O.
`preview` and `generate` share one option set (`--start-month`, `--start-day`, `--pattern`,
`--anchor`, `--first-year`, `--last-year`, `--leap-week-period`, `--year-prefix`,
`--quarter-prefix`, `--year-basis`, `--monthly-basis`, `--quarterly-basis`,
`--fiscal-year-number`, `--month-names`, `--day-names`) so the two can never drift apart —
see [the skill's anchor-rules reference](../../agents/cli/ts-object-calendar-builder/references/anchor-rules.md)
for what each one means.

**Two label options carry a ThoughtSpot filter-widget caveat**, and `validate` warns on
both. A `month` label that is not a month name (`Period 01`, or any custom
`--month-names`) **cannot be selected** in a filter widget; a prefixed `year`
(`--year-prefix FY` → `FY2024`) **cannot be typed** into the year filter, which takes
`YYYY` only. `--quarter-prefix` (`Q1`) is **unaffected** — the rule is specific to the
year filter, so this is an asymmetry, not "prefixes break filters". Neither limits the
calendar otherwise: date-range and dynamic filters ("this year") work, and query
generation, grouping, aggregation and display are unaffected. Product knowledge confirmed
at review 2026-09-16 (not an automated probe) — detail in
[the skill's open-items.md](../../agents/cli/ts-object-calendar-builder/references/open-items.md)
item 6.

### `ts calendar preview`

Print the year/period shape (which years are 53 weeks, which period absorbs the extra
week) without generating any rows — the confirmation gate before `generate`.

```bash
ts calendar preview --start-month February --start-day Monday \
  --pattern 4-5-4 --anchor nearest --first-year 2015 --last-year 2026
```

**Output:** JSON to stdout — `{pattern, anchor_rule, periods_per_year, years[]}`, each year
carrying `weeks`, `period_weeks[]` and `long_period`.

### `ts calendar generate`

Generate the calendar as a CSV matching the column contract.

```bash
ts calendar generate --start-month February --start-day Monday \
  --pattern 4-5-4 --anchor nearest --first-year 2015 --last-year 2026 \
  --out retail.csv
```

| Option | Default | Description |
|---|---|---|
| `--columns` | `30` | `10` (minimal) or `30` (full) column contract — see [calendar-table-contract.md](../../agents/cli/ts-object-calendar-builder/references/calendar-table-contract.md). **Only 30 registers:** `createCalendar` rejects a 10-column table on 10.12+ even with correct types (verified live 2026-09-16); `10` is an intermediate artifact only, and `validate` warns when it sees one |
| `--out` | *(required)* | CSV output path |
| `--ddl` | — | Also write the Snowflake `CREATE TABLE` for the same shape to this path — quoted lower-case columns and contract types, which is what the API requires. Needs `--database` and `--schema` |
| `--database` / `--schema` | — | Target database/schema for `--ddl`. Rejected without `--ddl` rather than silently ignored |
| `--table` | `--out` stem | Table name for `--ddl` |
| `--discriminator-column` / `--discriminator-value` | — | Give both to tag every row with an RLS discriminator literal, for one variant of a union calendar. `--discriminator-column` also adds the column to `--ddl` output |

**Output:** the CSV at `--out`; a JSON summary (`{rows, columns, path}`, plus `ddl_path` when
`--ddl` is given) to stdout, row count to stderr.

Loading the CSV with `ts load snowflake` produces UPPER_CASE columns, which ThoughtSpot
rejects — the skill's
[`references/fix-column-case.sql`](../../agents/cli/ts-object-calendar-builder/references/fix-column-case.sql)
re-aliases them afterwards. `--ddl` is the alternative for a table created by hand.

### `ts calendar compare`

Show what one option choice actually changes before committing to it — reports only
disagreements, so "0 of 364 rows differ" is a valid (and useful) answer.

```bash
ts calendar compare --vary anchor --start-month February --start-day Monday \
  --pattern 4-5-4 --anchor nearest --first-year 2015 --last-year 2026
```

`--vary anchor` also reports `first_divergence` — the first year the anchor rules stop
agreeing; any test range shorter than that makes the native ThoughtSpot API look correct
when it silently isn't.

| Option | Default | Description |
|---|---|---|
| `--vary` | *(required)* | `anchor`, or one label dimension: `year-basis`, `monthly-basis`, `quarterly-basis`, `fiscal-year-number` |
| `--max-samples` | `10` | Cap on the sample differing rows returned (label dimensions only — `--vary anchor` reports every year) |

A label dimension re-renders every row under both of its values (`fiscal` vs `gregorian`,
or `start` vs `end`) and reports the rows where the `year` / `monthly` / `quarterly`
labels disagree. `--month-names`, `--day-names`, `--year-prefix` and `--quarter-prefix`
are *inputs* to `compare`, not dimensions it can vary — they apply to both sides.

**Output:** JSON to stdout — `{vary, values, total_rows, differing_rows, samples[]}` for a
label dimension; `{vary, values, years[], first_divergence,
nearest_vs_fixed52_first_divergence}` for `--vary anchor`.

### `ts calendar validate`

Check one or more generated CSVs against the column contract and the structural
invariants; with 2+ `--csv` paths, also checks cross-variant label consistency for a
union/RLS calendar set.

```bash
ts calendar validate --csv tenant_a.csv --csv tenant_b.csv
```

| Option | Default | Description |
|---|---|---|
| `--csv` | *(required, repeatable)* | Calendar CSV to check — repeat for an RLS set. Each path must be a distinct file; the same file twice is an error |
| `--allow-label-drift` | `false` | Downgrade cross-variant label mismatches from error to warning |

The header must match the 10- or 30-column contract **exactly**, optionally followed by
one trailing RLS discriminator column; anything else is a `column-contract` error naming
the missing or unexpected columns. Uniqueness and continuity of `date` are checked **per
file**, not across the set — a union/RLS set deliberately repeats each date once per
variant.

Three checks are **warnings** (exit 0) rather than errors, because the calendar they
describe is legitimate — just constrained: `ten-column-not-registrable` (the 10-column
shape the API rejects), `month-label-not-filter-selectable` (a `month` label that is not
a month name cannot be selected in a filter widget) and `year-label-not-filter-typeable`
(the year filter takes `YYYY` only, so a `--year-prefix` value cannot be typed into it).
The last two are mitigated by filtering on a date range, a dynamic filter ("this year"),
or the numeric columns. A prefixed `quarter` (`Q1`) works and is deliberately not
flagged.

**Output:** JSON `{findings[]}` to stdout, each with `severity`/`code`/`message`/`source`.
Exits non-zero if any finding is `severity: error`.

### `ts calendar register`

Register a calendar with ThoughtSpot (`POST /api/rest/2.0/calendars/create`). Default path
is `FROM_EXISTING_TABLE`, registering a table this CLI already generated and loaded.
`--native` uses `FROM_INPUT_PARAMS` and is refused for any anchor rule other than
`fixed52`, and for pattern `13x4` regardless of anchor — the native API has no 13-period
calendar type and never inserts a leap week.

```bash
ts calendar register --name RetailCal --connection "Snowflake Prod" \
  --database CUSTOM_CALENDAR --schema PUBLIC --table retail_cal
```

**Output:** JSON response from `calendars/create`, to stdout.

### `ts calendar search`

List every registered custom calendar, to verify what landed. It pages through the whole
list, 100 at a time: the API returns only the first 10 when no page size is sent, and
`record_size: -1` returns none (live-probed 2026-11-18). Before ts-cli 0.219.0 this
command sent no page size, so it listed at most 10 calendars.

```bash
ts calendar search --connection "Snowflake Prod"
```

**Output:** JSON array of every calendar from `POST /api/rest/2.0/calendars/search`, to
stdout. An answer that cannot be paged (not a list, or a full page repeated) is an error,
exit 1.

## `ts recipe` — Generate the objects for an analytical recipe

Offline: no `ts recipe` command calls the ThoughtSpot API. Each one writes TML files for a
later `ts tml import`, so you can check what it generated before anything lands. Used by
the `ts-recipe-answer-period-comparison` skill.

### `ts recipe period-comparison`

Build an Answer that shows, one row per year, average daily sales during a retail event
against its comparison windows, and the variance, as a column chart: year on the x-axis,
the three measures on one y-axis. The default comparison is the six windows of the same
shape in the weeks before the event. Dates are computed per year, never typed by hand.

**Run it end to end without an agent:**

```bash
# 1. Find the Model's GUID (metadata_id) and name (metadata_header.name)
ts metadata search --subtype WORKSHEET --name "%Retail Sales%"

# 2. Read the column names and types: the Model's columns and formulas, and each
#    Table's db_column_properties.data_type (DATE or DATE_TIME)
ts tml export <model-guid> --associated --parse

# 3. Generate the TML (writes to $OUT, imports nothing). --bucket formula is the default.
#    Name the columns exactly as the Model spells them. Write outside the repo: the
#    files hold the Model's name and GUID, and *.answer.tml is not gitignored.
#    --data-through is the last day the data is loaded through.
OUT=$(mktemp -d)
ts recipe period-comparison --model-name "Retail Sales" --model-guid <model-guid> \
  --date-column "Order Date" --measure-column "Amount" \
  --event black-friday --years 2022-2025 --data-through 2025-12-31 -o "$OUT"

# 4. Exit 2 means a comparison window holds a built-in event's anchor day: another
#    event's (e.g. Black Friday inside Boxing Day's prior weeks), or the event's own
#    when --offset moves the window off it. Read "clashes", then re-run step 3 adding
#    --on-clash skip (take the next earlier week instead) or --on-clash keep.

# 5. Import the Answer
ts tml import --file "$OUT/Black Friday Period Comparison.answer.tml" --policy ALL_OR_NONE --create-new
```

Check three things in step 2 before generating:

- **A DATE_TIME date column needs `--bucket formula`.** The bucket formula and the
  measures wrap the date column in `date ( … )`, so they should count days; the formula
  form is not itself verified on a real DATE_TIME column. A reusable Set's conditions name
  the bare column: a window's last day may lose rows after midnight. The search's year
  filter names the bare column too, in both forms, so a window ending on 31 December of the
  last year in the plan's `years[]` (`--event christmas --length 7` or `--event boxing-day
  --length 6`, each with `--on-clash` at the default six prior weeks, or a custom window)
  may lose that day's late rows. Check that year's figures, or end the window a day
  earlier.
- **`--measure-column` must not be a formula built on `group_aggregate`** or another
  fixed-level function. Such a measure is repeated on every row and inflates the numbers.
- **The date column should be on the measure column's Table,** or on a Table that the
  measure's Table joins `MANY_TO_ONE`. Otherwise `sum_if` adds each sales value once per
  joined row. A check of the SQL for `CROSS JOIN` would not catch an ordinary join.
  Exported Table TML usually omits `joins_with[].cardinality` (it is never emitted on
  export; see `agents/shared/schemas/thoughtspot-table-tml.md`). When neither the Model
  join nor the Table entry gives a cardinality, ask which side has one row per key; never
  assume `MANY_TO_ONE`.

`--bucket reusable-set` shares the bucket as a Set on the Model, so other Answers can use
it. It writes `<set name>.cohort.tml` as well; import that file first, then the Answer:

```bash
ts tml import --file "$OUT/Black Friday Period.cohort.tml" --policy ALL_OR_NONE --create-new
```

`ts tml lint` flags the generated Answer's `tables[].fqn` binding (a bare `fqn` with no
`obj_id`). That is expected: it is the binding verified live (the recipe's open item #3
and its smoke test). Do not change it to `obj_id`; BL-604 narrows the lint rule.

**If an import times out, do not retry at once.** A large import finishes on the server
after the client gives up. In the probes, a 525-window import timed out and a search
straight after found nothing, yet it had been created; a 300-window Answer timed out and
was on the server within 2 minutes. Wait a few minutes, search by name, and retry only if
the object is still missing; otherwise a retry creates a duplicate.

```bash
ts metadata search --type ANSWER --name "Black Friday Period Comparison"
# A Set: list the Model's Sets. Check orgs[].models[].discovery is COMPLETE (INCOMPLETE
# means the list is unknown, not empty), then look for the name in sets[].name
ts sets inventory --model <model-guid>
```

**A same-name Answer may be on another Model.** The Answer search covers the whole Org,
and the default name is shared by everyone analysing the same event. Before updating one
in place, export it and compare what it searches with your Model:

```bash
ts tml export <found-answer-guid> --fqn --parse   # answer.tables[].fqn must be <model-guid>
```

Update it only when its `tables[].fqn` equals your Model's GUID, and check its author
(`metadata_header.authorDisplayName` in the search result) first. Otherwise generate a new
Answer with a distinct `--name`, and never pass that GUID as `--answer-guid`.

To update objects already imported, pass `--answer-guid` (and `--set-guid`) in step 3 and
drop `--create-new` from the import. Updating a Set changes every Answer that uses it
(its `dependents[]` in the inventory); if a label changes, the other Answers' measures
read 0. Back up each object before that import. Without `--parse`, each item's `edoc` is
the TML as the server returned it: JSON on current builds (the export ignores a requested
format, BL-567), which ThoughtSpot imports. Save each `edoc` exactly as returned as
`before-*.tml`, and check it with `VALIDATE_ONLY`; if validation fails, stop before the
update. Re-importing the backup with `ALL_OR_NONE`, without `--create-new`, Set first, is
the rollback:

```bash
ts tml export <answer-guid> --fqn > "$OUT/before-answer.json"   # and <set-guid>; save each item's "edoc" as before-*.tml
ts tml import --file "$OUT/before-answer.tml" --policy VALIDATE_ONLY   # check the backup first
ts tml import --file "$OUT/before-answer.tml" --policy ALL_OR_NONE     # rollback (Set first)
```

| Option | Default | Description |
|---|---|---|
| `--model-name` / `--model-guid` | *(required)* | The Model the Answer searches. The command is offline, so it takes both rather than looking one up |
| `--date-column` / `--measure-column` | *(required)* | Model columns, as the Model spells them, e.g. `"Order Date"` and `"Amount"`. The bucket formula and the measures wrap the date column in `date ( … )`, so they should count days on a DATE_TIME column (not yet verified on one). A reusable Set names the bare column, so use `--bucket formula` on DATE_TIME. The year filter names the bare column in both forms: on DATE_TIME, a window ending on 31 December of the last year in the plan's `years[]` may lose that day's late rows. The measure column must not be a `group_aggregate` or other fixed-level formula |
| `--event` | *(required)* | `black-friday`, `cyber-monday`, `christmas`, `boxing-day`, `easter` or `custom` |
| `--event-name` | built-in name | Display name used in the labels and the measure (`Average <name> Sales`). Required for `custom` |
| `--event-dates` | — | `custom` only: YAML/JSON mapping each year to a start date (`2025: '2025-05-11'`) or to one `[start, end]` range. A date in another year is an error (exit 1), never a dropped year |
| `--offset` / `--length` | `0` / `4` | Event window: starts `offset` days from the anchor day and runs `length` days. Black Friday to Cyber Monday is `0` / `4`; Good Friday to Easter Monday is `-2` / `4` |
| `--years` / `--last` | — | `2025` or `2020-2030`, or the last N finished years. Give exactly one |
| `--comparison` | `prior-weeks` | `prior-weeks`, or `custom` with `--comparison-dates` (YAML/JSON mapping each year to `[start, end]` ranges) |
| `--prior-weeks` | `6` | Comparison windows per year. Window *k* is the event window moved back *k* × step days, where step is the length rounded up to whole weeks |
| `--on-clash` | — | `skip` or `keep`, for comparison windows holding a built-in event's anchor day: another event's, or the analysed event's own when `--offset` moves the event window off it |
| `--bucket` | `formula` | `formula` (a bucket formula private to the Answer) or `reusable-set` (a Set shared on the Model, written as its own file) |
| `--name` | `<event name> Period Comparison` | Answer name |
| `--set-name` | `<event name> Period` | Bucket name: the reusable Set, or the Answer's bucket formula |
| `--labels` | `<event name> Days`, `<N> Prior Weeks` (or `Comparison Periods`), `Not <event name>` | `event=…,comparison=…,other=…`; parts left out keep their defaults |
| `--answer-guid` / `--set-guid` | — | Written at the TML root, so a re-import updates that object in place. `--set-guid` is for `reusable-set` only |
| `--data-through` | the day before the run date | `YYYY-MM-DD`, the last day the Model's data is loaded through. A year with a window ending after it is dropped and reported in `dropped_years`, so a window with no data yet is not averaged as 0 |
| `-o` / `--output` | *(required)* | Directory for the TML files. A `/`, `\` or control character in a name becomes `_` in the file name; the TML keeps the name as given |

A year with a window ending after `--data-through` (default: on or after the run date) is
dropped and reported in `dropped_years`. Every window must fall inside its event's
calendar year, and a group holds no more than 300 windows. The averages count days *with
data* in each window, so filtering the Answer (to one product, say) can change the
denominator. An average of 0 means the window has no data, not zero sales.

**Output:** JSON to stdout: `{years[], step, dropped_years[], clashes[], needs_clash_decision, files[]}`.
Each year carries `event` and `comparisons` as `[start, end]` pairs and `substitutions`
(`{replaced, with}`) when `--on-clash skip` moved a window. Each clash is `{year, window, event}`.
The files are `<dir>/<set name>.cohort.tml` (reusable-set only) and `<dir>/<name>.answer.tml`.

**Exit codes:**

| Code | Meaning |
|---|---|
| `0` | Files written |
| `1` | The request cannot be built (a window crossing 1 January, a missing year in a custom file, a bad label…). Stdout is `{"error": "…"}` and nothing is written |
| `2` | A comparison window holds a built-in event's anchor day (another event's, or the analysed event's own when `--offset` moves off it) and `--on-clash` was not given. Stdout is the plan with `files: []`, and nothing is written. (A missing required option also exits 2, with a usage message and no JSON) |

## `ts link` — Link a semantic-layer object for direct query

Register a semantic object (Snowflake Semantic View, Databricks Metric View, Honeydew, Cube,
Kyvos) as a ThoughtSpot Table plus a thin Model that references only that Table — no joins,
no formulas. The platform generates the SQL from its own definitions. Used by the
`ts-link-semantic-layer` skill. Creates new objects only (re-linking: BL-318).

### `ts link build`

```bash
ts link build --spec spec.json --aggregation aggregate --model-name "Semantic SQL - Sales" --dry-run
TS_ORG=1111689045 ts link build --spec spec.json --aggregation aggregate \
    --model-name "Semantic SQL - Sales" --profile my-profile
ts link build --spec hd.json --aggregation standard --model-name "Sales (Honeydew)" \
    --default-aggregation SUM
```

| Option | Default | Meaning |
|---|---|---|
| `--spec` | required | Normalized spec JSON: `connection`, `db`, `schema`, `db_table`, optional `description` / `instructions`, and `columns[]` of `{name, data_type, kind, description?, synonyms?, ai_context?, display_name?, aggregation?, expr?}`. `kind` is `measure`, `fact`, `attribute` or `dimension` |
| `--aggregation` | required | `aggregate` — every measure `AGGREGATE` (facts excepted, see below). `standard` — each measure's own aggregation from `aggregation`, else inferred from the outermost function of `expr` (`SUM(x)`, `COUNT(DISTINCT x)`, `SUM(x) FILTER (WHERE …)`) |
| `--model-name` | required | Model display name |
| `--table-name` | spec `db_table` | ThoughtSpot Table name |
| `--naming` | `humanize` | Model column names: `humanize` (`revenue_gbp` → `Revenue GBP`) or `raw`; a column's `display_name` always wins |
| `--default-aggregation` | none | `standard` mode only (ignored otherwise): aggregation for measures with no explicit or inferable one. Without it they fail the build, listed |
| `--spotter/--no-spotter` | on | Spotter on the Model |
| `--output-dir` | `.` | Where `table.tml` and `model.tml` are written (overwritten if present) |
| `--profile`, `-p` | first profile / `TS_PROFILE` | ThoughtSpot profile; the Org comes from `TS_ORG` |
| `--dry-run` | off | Build and write TML only |

Behaviour:

- **Facts (`kind: fact`) are never `AGGREGATE`**, in either mode. A Snowflake Semantic View
  FACT has no aggregation of its own and Snowflake rejects `AGG()` on it. A numeric fact gets
  its declared `aggregation` (the view's `default_aggregation`) or `SUM`
  (`aggregation_source`: `fact-declared` / `fact-default`); a fact declaring `AGGREGATE` fails
  the build; a non-numeric fact becomes an ATTRIBUTE. The summary carries a `facts` count.
- **`AGGREGATE` Table columns carry `is_pre_aggregated_measure: true`.** Without it a newer
  build's AgentQL planned the measure as an attribute and rejected `AGG()` with
  `COLUMNS_NOT_GROUPED_OR_AGGREGATED`. Table only; the Model columns do not need it.
- **Non-numeric measures are skipped** and listed in `skipped`: ThoughtSpot coerces a
  non-numeric MEASURE to ATTRIBUTE, which queries the platform measure without its measure
  function (Databricks: `METRIC_VIEW_MISSING_MEASURE_FUNCTION`).
- **Spotter instructions** are written with `POST /api/rest/2.0/ai/instructions/set`
  (scope `GLOBAL`), never TML — a TML import reports OK but persists nothing. A failure is
  reported in `instructions_result` and does not undo the link.
- **Coercion check:** after import the Model is re-exported and every column's
  `column_type` / `aggregation` compared with what was sent; differences land in `coerced`.
- **Already linked:** ThoughtSpot matches a Table on `connection/db/schema/db_table`, not
  name, and refuses a second one; the command exits 1 with `existing_table_guid`.

**Output:** JSON summary to stdout — counts, `aggregation_source`, `skipped`, `instructions`,
`warnings`, `table_guid`, `model_guid`, `instructions_result`, `coerced`, and `error` on
failure. Once the Table exists, every later failure (HTTP error, client exit, non-JSON body)
is reported with `table_guid` on stdout — never an exit that loses it.

---

## `ts formula` — translate one formula from another tool, or scan for date formats

Used by the `ts-object-formula-translate` skill. Runs the **existing converter
translators** (wrapped, never forked — BL-217) over a single formula and returns the
ThoughtSpot formula, its classification, the traps that applied, every column reference,
and a ready-to-paste TML snippet. Optionally proves ThoughtSpot accepts it. The user's
Model is never modified.

```bash
ts formula translate "ROUND(SUM([Sales]) / COUNTD([Customer]), 2)" --from tableau
echo "DIVIDE(SUM(Sales[Amount]), DISTINCTCOUNT(Sales[Customer]))" | ts formula translate --from dax
ts formula translate "SUM(amount)" --from snowflake --columns '{"amount": "ORDERS.AMOUNT"}'
ts formula translate "ROUND(AVG(salary), 0)" --from snowflake -m <model-guid> -p se --validate execute
ts formula translate '=IFERROR([@Revenue]/[@Seats],0)' --from excel --role measure
ts formula translate '=B2*C2' --from excel --columns 'B=ORDERS.QTY, C=ORDERS.PRICE'
ts formula translate "safe_divide ( sum ( [T::a] ) , sum ( [T::b] ) )" --from thoughtspot --to excel
ts formula detect "{FIXED [Region] : SUM([Sales])}"
```

Excel and Google Sheets are translator-backed since v0.158.0 (`ts_cli/excel/`, BL-339): the
formula is parsed — a leading `=`, strings with doubled quotes, error literals, `& ^ %`, dotted
names (`STDEV.S`), array constants, structured references (`[@Col]`, `[@[Col Name]]`,
`Table[@Col]`, `Table[Col]`, `[Col]`, `Table[[#This Row],[Col]]`), A1 cells and ranges
(`B2`, `$B$2`, `B:B`, `B2:B100`, Sheets' `B2:B`, `Sheet1!A1`) — and each function the Excel /
Sheets map rows under *Translator coverage* is applied as code. Highlights: `IFERROR(a/b, 0)` →
`safe_divide` (`""` fallback → `safe_divide`, APPROXIMATED with a trap; one-argument Sheets
`IFERROR(a/b)` → plain `/`, NULL on zero); `&` / `CONCAT` / `TEXTJOIN` → one N-argument `concat`
with `to_string` around operands known to be numeric, date or boolean only (ThoughtSpot rejects a
number in `concat` and Text in `to_string`) — a column of unknown type stays bare and the result
is APPROXIMATED with a note (pass `data_type`, or `--model`, which types columns from the Model);
`x = ""` is a blank test (`isnull ( x ) or x = ''` for text, `isnull ( x )` for a number or date);
a boolean in arithmetic is coerced (`if ( c ) then 1 else 0`) and a number used as a condition
becomes `x != 0`; an A1 formula that depends on a cell's position (another row, a fixed cell, an
expanding or bounded range, another sheet) is NEEDS_REVIEW, pointing at `cumulative_*` /
`moving_*` / a parameter; a per-row criterion inside a conditional aggregate (`COUNTIF(T[r],[@r])`)
is NEEDS_REVIEW (mixed grain — `group_aggregate` is the form); a DATETIME difference is
`diff_time ( t , u ) / 86400` and a fractional day added to a date is NEEDS_REVIEW; `ISNUMBER(SEARCH(x, s))` → `contains`; `FIND` / `EXACT` → passthroughs
(case-sensitive); row-wise `MAX` / `MIN` → `greatest` / `least`; `ROUND` via the shared
digit→increment helper; `WEEKDAY` via `formula_common.ts_weekday_number`; `NETWORKDAYS` as the
live-verified per-weekday counting form; `*IF` / `*IFS` criteria per the map's criteria table.
Anything else is `NEEDS_REVIEW` citing its map row — never guessed. `--role measure` builds a
formula over row-level `[@Col]` references at the right grain: additive → `sum ( a ) - sum ( b )`;
a constant term is summed per row (`sum ( a + 5 )`, never `sum ( a ) + 5`); a ratio → a ratio of
totals, `safe_divide ( sum ( n ) , sum ( d ) )`, never a sum of per-row ratios; a numeric
`IF(…,1,0)` flag stays row-level (its column aggregation totals it); text stays an ATTRIBUTE with
a `group_aggregate` trap. A constant numerator (`1/x`), a ratio inside a non-linear call
(`ROUND(r/q, 2)`, `IF(c, r/q, 0)`), a ratio of ratios, and a mix of an aggregate with a per-row
column (`SUM(T[x])/[@y]`, `A2/SUM(A:A)` — use `group_aggregate ( sum ( x ) , { } ,
query_filters ( ) )` for a share of total) are NEEDS_REVIEW.

### `ts formula translate [EXPR]`

`EXPR` is the source formula; omit it (or pass `-`) to read stdin.

| Option | Meaning |
|---|---|
| `--from`, `-f` | **Required.** `tableau` · `dax` (alias `powerbi`) · `qlik` · `sisense` · `snowflake` · `databricks` · `excel` (alias `xlsx`) · `google_sheets` (alias `sheets`) · `thoughtspot` (input is already ThoughtSpot syntax — references are resolved, nothing is translated; the way to `--validate` a hand-composed formula, and the source of `--to excel`) |
| `--to` | `thoughtspot` (default) · `excel` — the reverse direction: a ThoughtSpot formula (`--from thoughtspot`) becomes an Excel formula; see below |
| `--table` | `--to excel`: the Excel Table the references are written against (default `Table1`) |
| `--columns`, `-c` | Level 1 context, JSON or `@file`: `{"Sales": "ORDERS.SALES_AMT"}`, `["ORDERS.SALES_AMT"]`, or `[{source, table, column, data_type, column_type, key}]`; or the shorthand `A=ORDERS.ORDER_DATE, B=ORDERS.AMOUNT` (spreadsheet column letters). `data_type` decides Excel's `to_string` wrapping and date arithmetic |
| `--model`, `-m` | Level 2 context: a Model GUID or exact name. Its TML (and its Tables', for data types) is exported and source names are matched to its columns — exact, then case/space/underscore-insensitive. **A miss is never fuzzy-matched**: it stays a placeholder in `unresolved[]` with close-match `candidates` |
| `--validate` | `none` (default) · `compile` · `execute` — needs `--model`, see below |
| `--name`, `-n` | Formula display name (default `Translated_Formula`); TML id is `formula_<name>`. Prefer underscores: the editor form can then reference it bare |
| `--key-column` | Column to count rows by when the source has `COUNT(*)` (ThoughtSpot has no row count) |
| `--group-by` | `execute`: the attribute a measure is probed by (default: the Model's first physical attribute) |
| `--context` | `sisense`: the JAQL context object (`{"[rev]": {"dim": "[Orders.Revenue]", "agg": "sum"}}`), JSON or `@file`. Without it each `[key]` reads as a column named `key` |
| `--role` | `measure` / `attribute`. `tableau`: a role hint (default inferred). `excel` / `google_sheets`: the **intended** role — the grain the formula is built at (see above); `role` in the output is the role applied. Without it a ratio reports `role_ambiguous` and both `role_options` |
| `--first-week-day` | `qlik`: the app's `FirstWeekDay`, 0 = Monday … 6 = Sunday (US apps usually 6). Without it a one-argument `Weekday()` is `NEEDS_REVIEW` — a pasted formula has no load script |
| `--profile`, `-p` | Profile (or `TS_PROFILE`); only needed with `--model` |

**Output** (stdout JSON): `dialect`, `input`, `formula` (the **TML form** — bracketed
references, required in TML; null unless translated), `formula_editor` (the **formula-editor
form** — references by display name without brackets, a name with spaces kept in brackets;
`formula_editor_notes[]` says which and why — per ThoughtSpot domain guidance, not covered by
`--validate`), `status`
(`TRANSLATED` · `APPROXIMATED` · `NEEDS_REVIEW`), `classification` (`direct` ·
`direct (downgrade)` · `passthrough` · `unmappable`), `role` (`MEASURE`/`ATTRIBUTE`),
`agentql_wrapper` (`AGG`, or `SUM` for a semi-additive formula), `references[]`
(`source`, `target`, `placeholder`, plus `kind`/`unresolved`/`candidates` when relevant),
`unresolved[]`, `context_level`, `traps[]`, `notes[]`, `verification`
(`translator`, `tests`, and the validation result when run), `tml`. A `NEEDS_REVIEW`
result carries `original_kept` and, when the translator emitted something, `partial`.

**Excel / Google Sheets type check** (ts-cli 0.161.0, formula fidelity M1, BL-352..355): the
translation is type-checked against a signature table (`ts_cli/excel/typecheck.py`, from the
formula reference and live VALIDATE_ONLY probes). A provable type error — a DOUBLE in an
integer slot, Text in `to_string`, a date in `to_string`'s one-argument form, `if` branches of
different types, a comparison across types — makes the result `NEEDS_REVIEW` with a
`type check: …` note, never TRANSLATED. Excel's implicit coercions are written out first
(`ts_cli/excel/coerce.py`; the Excel map's *Implicit type coercion* table).

**The skill's questions** (ts-cli 0.159.0; always present, empty / `false` when there is
nothing to ask — so existing consumers are unaffected):

- `needs_types[]` — one entry per column whose **unknown** type changed the output:
  `{column, target, reason, note, suggested_type, suggested_data_type, confidence}`.
  `reason` is the rule that needed it — `text join` (`&` / `CONCAT` / `CONCATENATE` /
  `TEXTJOIN`: a number needs `to_string`, and `to_string` rejects Text), `condition`
  (`IF([@x])`: a number needs `!= 0`), `blank test` (`x = ""`: `isnull` alone for a
  number or date), `blank IF branch` (`""` beside a number must be `null`), `date
  arithmetic` (listed only when the name suggests a date — the bare `a - b` is already
  right for numbers), `typed argument` (ts-cli 0.161.0: the type checker found the column
  in an integer slot — `substr`, `left`, `right`, `add_days`, `add_months`, `mod`, where a
  DOUBLE is rejected — or in `to_double` / `to_string`, and cannot tell whether it fits); `mixed branches` (an `IF` / `IFERROR` branch is a column of unknown type beside a typed branch, and the branches must share a type);
  `note` is the trap / note text that rule already emits. Several
  reasons for one column join with ` and `. Re-run with `--columns` carrying `data_type`
  (or `--model`) and the list empties. Excel / Google Sheets only today — the other
  translators do not flag unknown types.
- `suggested_type` (`number` · `date` · `text` · null), `suggested_data_type` (the
  `--columns` `data_type` to pass) and `confidence` come from a name heuristic on the
  column's **last** name token (`prompts.NAME_HEURISTIC`): `MONTHS` `DAYS` `WEEKS` `YEARS`
  `COUNT` `QTY` `QUANTITY` `YEAR` → number/INT64; `AMOUNT` `COST` `REVENUE` `PRICE` →
  number/DOUBLE; `ID` → number/INT64 (medium); `DATE` → date; `AT` → DATE_TIME (medium);
  `NAME` `LABEL` `BAND` → text; `CODE` → text (medium). Anything else: no suggestion,
  `confidence: low`. A suggestion is never applied — it is a default for the user to
  confirm.
- `role_ambiguous` — `true` when the formula has a ratio (a division by a column, or
  `safe_divide`, including inside `IFERROR`), no `--role` was given, and the two roles
  translate to different formulas. Only `excel` / `google_sheets` can be ambiguous: theirs is
  the only `--role` that changes the grain. Every other source states its aggregation
  (a DAX measure, a SQL metric, Tableau `SUM()/SUM()`), and Tableau's `--role` is a
  clean-up hint. A ratio whose MEASURE form is `NEEDS_REVIEW` (`1 / [x]`) is not ambiguous.
- `role_options[]` — when ambiguous, both translations:
  `{role, flag, label, meaning, formula, formula_editor, status, column_type}` for
  `attribute` (*per row* — the Excel cell, faithful row by row) and `measure` (*KPI that
  rolls up* — a ratio of totals, right at any grouping). The top-level result is still the
  default (row-level) translation.

**Never more certain than the evidence.** Comments (`--`, `//`, `/* */`) are stripped first.
After translation three layers can lower the status:
- *known defects* (`ts_cli/formula_translate/defects.py`) — constructs a wrapped translator
  gets wrong or cannot vouch for today, each citing its fix: `ZEROIFNULL` (BL-226) and a
  dropped Tableau `ZN()` → `APPROXIMATED` with a trap (the BL-334 weekday and BL-336
  `DATEDIFF` entries were removed when #565 / #564 fixed those translators);
- the *output guard* — a function outside the ThoughtSpot formula catalog (the set
  `check_formula_catalog.py` parses from `thoughtspot-formula-patterns.md`, vendored in
  `formula_translate/catalog.py` with a drift test), a SQL operator read as a column
  (`[TABLE::ILIKE]`), a bare `TOTAL`, `==`, `+` on a string, or a leftover SQL keyword →
  `NEEDS_REVIEW`, with the rejected text in `partial`;
- *downgrade traps* — a trap meaning the output computes something else (Tableau
  `DATEDIFF('week')` → `diff_days / 7`) → `APPROXIMATED`.

Advisory traps never lower the status. One of them is shared with every converter: any output
calling `start_of_week`, `day_number_of_week`, `week_number_of_*` or `diff_weeks` carries
`formula_week.week_start_note` — *"assumes a Monday week start (…)"* — because those follow
the Model's calendar (Monday-start by default) and no calendar argument is emitted (BL-334
item 2). The converters report the same string: Tableau / Qlik `review_notes`, Snowflake SV
`annotations[]`, Databricks MV `annotations[]` kind `week_start_assumption`. Two week notes
DO downgrade (`formula_week.WEEK_REVIEW_PREFIXES`): `diff_days ( … ) / 7` and a known
non-Monday source week start under a Monday-based function (`week start mismatch`).

A `TRANSLATED` result is deterministic translator output, not verified against ThoughtSpot:
only `--validate` verifies.

**Validation.** Both tiers work on a scratch copy of the Model's TML — guid dropped,
renamed `ZZ_FORMULA_PROBE_<UTC timestamp>_DELETE_ME`, the formula and its `columns[]` entry
appended — and refuse to run while any reference is a placeholder or unresolved.

- `compile` imports the copy with `import_policy: VALIDATE_ONLY`, which parses formula
  expressions (a truncated expression, unknown function, unknown column and wrong arity
  are each rejected with error_code 14516) and **creates nothing** (live-verified
  2026-10-06, open item OI-1). It returns no SQL.
- `execute` runs the same VALIDATE_ONLY check, then imports the copy as a new Model, runs
  `ts agentql generate-sql` (→ `verification.sql`) and `fetch-data … LIMIT 5`
  (→ `verification.rows`), and deletes it in `finally`. Absence is confirmed by GUID and by
  name. One formula per query: a measure is selected as `AGG("name")` (`SUM` if
  semi-additive) with one grouping attribute and nothing else.

**Exit codes:** 0 = ran (read `status` / `verification.result`); 1 = the scratch Model could
not be confirmed deleted — every remaining GUID is printed to stderr with the
`ts metadata delete` command (also on Ctrl-C during cleanup) — or `execute` hit an
unexpected error after cleanup ran (`verification.result: ERROR`); 2 = bad input,
validation preconditions not met, or an error before any object was created. The JSON is
always printed.

**`--to excel`** (stdout JSON): `{dialect: "thoughtspot", to: "excel", table, input, formula,
status, references[{source, target}], traps[], notes[], translator}`. The formula starts with
`=`. Row-level references become `[@Col]` (`[@[Col Name]]` with spaces), references inside an
aggregate `Table1[Col]`; `[formula_X]` becomes the calculated column `X`. `safe_divide ( a , b )`
→ `IF(b=0,0,a/b)` (exact — `IFERROR` would also swallow other errors); aggregates →
`SUM` / `AVERAGE` / `COUNTA` / `MIN` / `MAX` / `MEDIAN` / `STDEV.S` / `VAR.S`, `unique count` →
`COUNTA(UNIQUE(…))`; `*_if` with column-vs-literal conditions → `SUMIFS` / `COUNTIFS` /
`AVERAGEIFS` / `MAXIFS` / `MINIFS`; `group_aggregate` at a fixed `{ … }` grain → a self-keyed
`SUMIFS(Table1[m],Table1[g],[@g])` (APPROXIMATED: `*IFS` ignores sheet filters);
`round ( x , inc )` → `ROUND(x, d)` for a power-of-ten increment (`formula_common.ts_increment_to_sql_digits`),
else `ROUND(x/inc,0)*inc` (ThoughtSpot's own compilation; `MROUND` fails on negatives);
`mod ( a , b )` → `a-b*TRUNC(a/b)` (ThoughtSpot's `mod` takes the dividend's sign, Excel's `MOD`
the divisor's — probe record §7); `concat` / `to_string` → `&`; `contains` → `ISNUMBER(SEARCH())`,
with `* ? ~` in a literal escaped as `~* ~? ~~` (also in `*IFS` criteria, where an equality keeps
its leading `=`); a `'yyyy-mm-dd'` literal compared with a value → `DATEVALUE("…")`;
`diff_days ( e , s )` → `e-s`; `diff_months` → the boundary count
`(YEAR(e)-YEAR(s))*12+MONTH(e)-MONTH(s)` (with a trap: not `DATEDIF "M"`);
`day_number_of_week` → `WEEKDAY(d,2)`; `start_of_month` → `EOMONTH(d,-1)+1`; `if` → nested `IF`;
`greatest` / `least` → `MAX` / `MIN` (inside an aggregate, an element-wise `IF`, since `MAX`
collapses an array); `isnull` → `ISBLANK`; `ifnull` → `IF(ISBLANK(x),y,x)`. Window functions,
`rank`, `sql_*_op`, `query_groups ( )` grains and anything unlisted → `NEEDS_REVIEW` with the
reason. Every result with a column carries the blank-vs-NULL trap (Excel treats a blank as 0).

### `ts formula detect [EXPR]`

Scores which language a formula is written in. Output: `{best, guess, ambiguous, ask[],
candidates[{dialect, score, signals, backing, map?, fallback_map?}]}`. `ambiguous` is true when
the top two are within one point, when nothing matched, and for Excel / Google Sheets / Omni
table calc and for LookML / Omni (same grammar) — then ask the user to choose among `ask[]`.
The one exception: a function only Google Sheets has (the Sheets map's Sheets-only rows —
`QUERY`, `ARRAYFORMULA`, `IMPORTRANGE`, `REGEXMATCH`, the operator functions, …) settles
`google_sheets`. Names another dialect also has (`TO_DATE`, `SPLIT`, `FLATTEN`, `POW`, `JOIN`,
`MINUS`, `ISDATE`, DAX `DIVIDE`) count only beside spreadsheet context (a leading `=`, an A1
or whole-column reference). `backing` is `translator` (this command), `map`
(`docs/function-maps/`, translated by the skill) or `none`. `excel` and `google_sheets` are
`translator` since v0.158.0 and still name their `map` — the fallback for a `NEEDS_REVIEW`
construct; `google_sheets` names the Sheets map as `map` and the Excel map as `fallback_map`:
the Sheets map is a delta, so a name it does not row takes its Excel row.

### `ts formula date-formats`

Read-only scan for formulas whose date format breaks on BigQuery from ThoughtSpot 26.11,
when BigQuery started receiving a format exactly as written (`to_string` then returns the
format's own text on every row, and `to_date` fails). It reads the formulas of Models,
Worksheets, Views, saved Answers, Liveboard visualizations and reusable Sets, rates each
format call by the warehouses behind its object, and writes corrected TML for the objects
it can fix. The one write-shaped call is a `VALIDATE_ONLY` TML import of each corrected
file as an update in place (`create_new` false, the import the user would run), which
creates and changes nothing (live 2026-12-13). Logic in `ts_cli/date_formats/`.

```bash
ts formula date-formats -p prod --out ~/scans/date-formats
ts formula date-formats -p prod --org ORG1 --type MODEL,ANSWER --out ~/scans/org1
ts formula date-formats -p prod --guid <guid> --guid <guid> --no-validate --out ~/scans/two
```

| Flag | Meaning |
|---|---|
| `--out`, `-o` (required) | Directory for the output files. Refused (exit 2) inside a git working tree of this repo, since the output holds names, links and TML from the cluster and this repo is public, and when the path exists and is not a directory. Created mode 0700 |
| `--type`, `-t` | Object types to scan, comma-separated or repeated: `MODEL`, `WORKSHEET`, `VIEW`, `ANSWER`, `LIVEBOARD`, `SET` (case-insensitive; default: all six). An unknown type exits 2 |
| `--guid`, `-g` | Scan exactly these objects (repeatable) instead of listing every object of the chosen types. An object of a type not asked for is listed under `skipped` |
| `--no-validate` | Skip the `VALIDATE_ONLY` check of each corrected TML |
| `--org` | Org to scan, by name or numeric id, resolved the way `ts share` and `ts groups` resolve one. Without it, the client's Org (`TS_ORG` or the profile's) is scanned, as recorded in `org`. The scan stops with exit 2, before listing anything, unless `auth/session/user` shows the session in that Org. A profile that authenticates with a token (`token_env`) cannot switch Org |
| `--profile`, `-p` | Profile name (or `TS_PROFILE`) |
| `--assume-warehouse <TYPE>` | **Hidden, test only.** Takes every object's warehouse to be `TYPE` instead of reading connections, for a live check against a cluster with no BigQuery connection. Recorded in `assumed_warehouse` and in the report. Never use it for a real clean-up |

Progress goes to stderr; stdout carries only the JSON summary. Exit 0 when the scan ran,
whatever `complete` says; exit 2 for a refused `--out`, an unknown `--type`, an unknown
Org name, or a session not shown to be in the `--org` asked for.

Exit 1 when authentication fails, with a message on stderr, in these cases:

- the client cannot get a token before the scan starts (no credential, or
  `auth/token/full` refuses it or answers an HTTP error; a 502, 503 or 504 says the token
  endpoint was unavailable and to try again). Resolving an `--org` name gets a token
  first, so this case applies there too;
- the scan's first read, `auth/session/user`, answers HTTP 401 after the client's one
  re-authentication, or 403. This is how a `token_env` token the server no longer accepts
  (expired, revoked, a truncated paste) is found, since the client uses such a token
  without asking the server first. It is checked before the `--org` comparison;
- a later read or `VALIDATE_ONLY` check needs a new token and `auth/token/full` refuses
  the credential or answers an HTTP error (an OIDC account's wrong password gives 500).
  A 502, 503 or 504 there says the token endpoint was unavailable and to try again.

An `--org` given by name that cannot be resolved because `orgs/search` answers an HTTP
error also exits 1, before the scan starts.

An authentication failure in one of the cases above stops the scan and writes nothing
to `--out`, except one while listing a Model's Sets: the Set listing reports every
failure as its own, so that listing is marked failed, under `skipped`, and the scan goes
on (BL-723). A later read that answers 401 without the client failing to get a token (a
`token_env` token revoked mid-scan) is not one of these cases either: it is recorded as
that read's failure, and the scan goes on.

**Summary keys (stdout):**

| Key | Meaning |
|---|---|
| `cluster_version`, `version_note` | `release_version` from `GET /api/rest/2.0/system` (null when unreadable; ratings then assume 26.11 or later), and why it is missing or not comparable. A 26.10 release is rated as 26.11 too, with a note: the change was seen on one 26.9 → 26.11 upgrade, so which release made it is not known |
| `org` | The Org scanned, `{id, name}` from the session user's `current_org`; null when the session does not name one |
| `assumed_warehouse` | The `--assume-warehouse` type, else null |
| `scope` | What the run was asked for: `{types, guids, full_run}`. `types` lists the object types asked for, `guids` the GUIDs given (empty for a listed run), and `full_run` is true only for every type (no `--type`, or all six) with no `--guid`. Also in `findings.json` and the report's header; a run that is not a full one says so there, since it is never proof |
| `notes`, `gaps` | Notes on the run, and each reason a total of 0 would not be proof: a connection search that failed or returned no connection, a connection, Table or source object the scan could not read, a user not shown to be an administrator |
| `complete` | True only with no gap, nothing skipped, and every row's warehouses known (or assumed) |
| `unknown_warehouse` | Rows whose warehouses are unknown or read only in part |
| `total` | BigQuery findings; only these count |
| `by_rating` | BigQuery findings (`total`) per rating, with every key present: `wrong-values`, `query-fails`, `breaks-on-upgrade-maybe-wrong-today` (the cluster is older than 26.10, the format has no replacement and its leftover letters may be literal text, as in `'FY yyyy'`: breaks on upgrade; wrong today too if its leftover letters were meant as date parts, or if the old rewrite cut into a word (`'Summer'` became `'Su%mer'`)), `breaks-on-upgrade` (the cluster is older than 26.10 and the format has a replacement). On a cluster older than 26.10, `wrong-values` and `query-fails` go only to `review_by_hand` formats that were wrong before the change whatever their letters mean (a run such as `MM`, `HH` or `yy`, the `m` of `%%m`, a lone `%`, an `mm` after an hour) or that the old rewrite left as they were. Its `works-by-luck` and `unverified` keys are always 0, since those ratings go only to rows on other warehouses, under `information_only` |
| `by_kind` | Findings per object type (types with none are left out) |
| `review_by_hand` | Findings with no replacement proposed, since the old rewrite did not map the format exactly: a letter is left outside a `%` code (`%%` is a literal `%`, so `%%m` leaves the letter `m`; literal text such as `FY` is a letter left too), a lone `%` is left, or an `mm` follows an hour (`%H`, `%I`, `%k`, `%l`, `HH`, `hh`), where it means minutes but the rewrite made it the month |
| `information_only` | Findings on another warehouse, or an unknown one; none counts toward `total` |
| `not_checkable` | Format arguments that are not one string literal (a parameter, a column, an expression) |
| `skipped` | Objects the scan could not list or export, an object whose TML is not a type the scan reads, an object given by `--guid` whose type was not asked for, and Models whose Sets could not be listed (kind `SET`, marked `set_listing`: the row names the object, and none of the Sets on it was scanned); each with its reason. A system object whose export failed, and a failed Set listing on such an object, are not here: see `system_unreadable` |
| `system_unreadable` | ThoughtSpot's own system objects (header `authorName` `system`, such as the `TS: …` Models) whose export failed, for any reason (most answer FORBIDDEN even to an administrator), and a refused Set listing on such an object (kind `SET`, marked `set_listing`: none of the Sets on it was scanned). Each is listed with its reason and none makes `complete` false; another object's export failure or refused Set listing is under `skipped` |
| `scanned` | Objects read, per type |
| `corrected_tml`, `rewrite_errors`, `validation_failures` | Objects with a corrected TML written; objects whose rewrite was refused; corrected TMLs `VALIDATE_ONLY` rejected (or could not check) |
| `out` | The output directory |

A total of 0 is proof only with all of: a full run (`scope.full_run` true: no `--guid`,
and every type: no `--type`, or all six), one such run in every Org that has BigQuery connections (a run reads one
Org), `complete` true, and every `not_checkable` row checked by hand (those rows stay
listed on every run). The `ts-object-formula-date-formats` skill walks through it.

`system_unreadable` rows do not make `complete` false. That is an accepted cost, not proof
they hold no format: system objects run on ThoughtSpot's own data, not on a BigQuery
connection. Sample Models are the exception, since users can edit them; the skill tells
the reader to check one listed there.

What the scan does not read, even when complete:

- **Hidden and auto-created objects.** The listing leaves them out. In one test
  cluster's Primary Org, listing hidden objects too added 6 Models and 86 Liveboards and
  took Answers from 481 to 26,500 or more; auto-created objects added 28 Liveboards
  (SpotIQ analyses). None of those checked held a date format the scan could read, but
  not every hidden Answer was checked (the skill's open item #6).
- **Table row-level-security rule expressions.** Not read (BL-724).
- **A Liveboard visualization with no `id`** in its TML: its formulas are not read.
- **SQL pass-through formulas** (`sql_*_op`): their formats are raw warehouse SQL, which
  ThoughtSpot never translated.

**Files in `--out`:** `findings.json` (the full result: every row under `findings`,
`information_only` and `not_checkable`, `skipped`, `system_unreadable`, `objects`),
`report.md` (the Org, the cluster version, whether the scan is complete, what no run
reads, a section per rating, then review by hand, not checkable, information only,
skipped and system objects not read), and `tml/<kind>-<guid>.tml` with a `.diff`
for each object it could correct. A rerun deletes the corrected TML files the previous
`findings.json` listed before writing.
