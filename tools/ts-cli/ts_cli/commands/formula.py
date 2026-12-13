"""`ts formula` — translate one formula from another tool into ThoughtSpot syntax, and scan
a cluster's formulas for date formats.

  translate — run the existing converter translator for the source dialect over ONE
              formula, record every column reference, list the traps that applied, and
              emit a ready-to-paste TML snippet. Optional proof that ThoughtSpot accepts it
              (--validate compile | execute) against a scratch copy of a Model.
              With --to excel (and --from thoughtspot) it runs the other way: a ThoughtSpot
              formula becomes an Excel formula over an Excel Table (--table).
  detect    — score which language a formula is written in; flags ties that must be asked.
  date-formats — read-only scan of a cluster's formulas for date formats that break on
              BigQuery from 26.11; writes findings, a report and corrected TML to --out.

The logic is in ts_cli/formula_translate/ and ts_cli/date_formats/ (unit-tested); this
module is I/O only. Skill: agents/cli/ts-object-formula-translate/SKILL.md.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import typer

app = typer.Typer(help="Translate one formula from another tool into ThoughtSpot syntax, "
                       "or scan a cluster's formulas for date formats that break on "
                       "BigQuery from 26.11 (date-formats).",
                  no_args_is_help=True)

_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


def _read_expr(expr: Optional[str]) -> str:
    if expr is None or expr == "-":
        if sys.stdin.isatty():
            raise typer.BadParameter("pass the formula as an argument or on stdin")
        expr = sys.stdin.read()
    expr = expr.strip()
    if not expr:
        raise typer.BadParameter("empty formula")
    return expr


def _read_json_arg(value: Optional[str]) -> Optional[str]:
    if value and value.startswith("@"):
        return Path(value[1:]).expanduser().read_text()
    return value


def _client(profile: Optional[str]):
    from ts_cli.client import ThoughtSpotClient, resolve_profile

    return ThoughtSpotClient(resolve_profile(profile))


def _resolve_model_guid(client, model: str) -> str:
    if _GUID.match(model.strip()):
        return model.strip()
    resp = client.post("/api/rest/2.0/metadata/search", json={
        "metadata": [{"type": "LOGICAL_TABLE", "subtypes": ["WORKSHEET"], "name_pattern": model}],
        "record_size": -1, "record_offset": 0})
    rows = resp.json() or []
    hits = [r for r in rows if r.get("metadata_name") == model]
    if len(hits) != 1:
        raise SystemExit(f"--model {model!r}: expected one Model with that exact name, "
                         f"found {len(hits)}; pass its GUID")
    return hits[0]["metadata_id"]


@app.command("translate")
def translate_cmd(
    expr: Optional[str] = typer.Argument(None, help="The source formula (or '-' / omit to read stdin)"),
    source: str = typer.Option(..., "--from", "-f",
                               help="Source dialect: tableau | dax | qlik | sisense | snowflake | databricks | "
                                    "excel | google_sheets | thoughtspot (already TS syntax: resolve refs + "
                                    "validate only; or the source of --to excel)"),
    target: str = typer.Option("thoughtspot", "--to",
                               help="thoughtspot (default) | excel — excel needs --from thoughtspot"),
    table: str = typer.Option("Table1", "--table",
                              help="--to excel: the Excel Table name references are written against"),
    columns: Optional[str] = typer.Option(
        None, "--columns", "-c",
        help="Level 1 column map, JSON (or @file): {\"Sales\": \"ORDERS.SALES_AMT\"}, "
             "[\"ORDERS.SALES_AMT\"], or [{source, table, column, data_type, column_type, key}]"),
    model: Optional[str] = typer.Option(
        None, "--model", "-m", help="Level 2: a Model GUID or exact name; its columns resolve references"),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", envvar="TS_PROFILE",
                                          help="Profile (needed only with --model)"),
    validate: str = typer.Option("none", "--validate",
                                 help="none | compile (VALIDATE_ONLY, creates nothing) | "
                                      "execute (scratch Model + AgentQL, deleted after)"),
    name: str = typer.Option("Translated_Formula", "--name", "-n",
                             help="Display name for the formula (TML id is formula_<name>). "
                                  "Prefer underscores to spaces: the editor form can then "
                                  "reference it bare"),
    key_column: Optional[str] = typer.Option(
        None, "--key-column", help="Column to count rows by when the source has COUNT(*)"),
    group_by: Optional[str] = typer.Option(
        None, "--group-by", help="execute: the ATTRIBUTE a measure is probed by "
                                 "(default: the Model's first physical attribute)"),
    jaql_context: Optional[str] = typer.Option(
        None, "--context", help="sisense: the JAQL context object, JSON or @file"),
    role: Optional[str] = typer.Option(
        None, "--role",
        help="measure | attribute. tableau: a role hint. excel / google_sheets: the intended "
             "role — MEASURE over row-level [@Col] references is built at the right grain "
             "(sum of each column; ratio of totals with safe_divide); default: inferred "
             "(a ratio then reports role_ambiguous + role_options)"),
    first_week_day: Optional[int] = typer.Option(
        None, "--first-week-day", min=0, max=6,
        help="qlik: the app's FirstWeekDay (0 = Monday … 6 = Sunday; US apps are usually 6). "
             "Without it a one-argument Weekday() is NEEDS_REVIEW"),
) -> None:
    """Translate ONE formula into ThoughtSpot formula syntax.

    Output: JSON to stdout — {dialect, input, formula (TML form, bracketed refs),
    formula_editor (formula-editor form, bare names), status, classification, role,
    references[], unresolved[], traps[], notes[], verification, tml, needs_types[],
    role_ambiguous, role_options[]}. status is TRANSLATED | APPROXIMATED | NEEDS_REVIEW
    (formula null, original kept). needs_types lists columns whose unknown type changed the
    output (with a name-based suggested_type); role_ambiguous is true for an Excel / Sheets
    ratio given no --role, with both translations in role_options.

    Context levels: none (placeholders [TABLE::Col]), --columns (names), --model (real
    columns; enables --validate). The user's Model is never modified.

    Exit codes: 0 = ran (read status / verification.result), 1 = the scratch Model could
    not be confirmed deleted (its GUID is printed), 2 = bad input or validation
    preconditions not met.

    Examples:

    \b
      ts formula translate "ROUND(SUM([Sales]) / COUNTD([Customer]), 2)" --from tableau
      echo "DIVIDE(SUM(Sales[Amount]), DISTINCTCOUNT(Sales[Customer]))" | ts formula translate --from dax
      ts formula translate "SUM(amount)" --from snowflake --columns '{"amount": "ORDERS.AMOUNT"}'
      ts formula translate "ROUND(AVG(salary), 0)" --from snowflake -m <model-guid> -p prod --validate execute
      ts formula translate '=IFERROR([@Revenue]/[@Seats],0)' --from excel --role measure
      ts formula translate '=B2*C2' --from excel --columns 'B=ORDERS.QTY, C=ORDERS.PRICE'
      ts formula translate "safe_divide ( sum ( [T::a] ) , sum ( [T::b] ) )" --from thoughtspot --to excel
    """
    from ts_cli.formula_translate.adapters import normalise_dialect
    from ts_cli.formula_translate.engine import translate

    if validate not in ("none", "compile", "execute"):
        raise typer.BadParameter("--validate must be none, compile or execute")
    try:
        dialect = normalise_dialect(source)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    text = _read_expr(expr)
    if target.strip().lower() == "excel":
        _to_excel(text, dialect, table, validate, columns)
        return
    if target.strip().lower() not in ("thoughtspot", "ts"):
        raise typer.BadParameter("--to must be thoughtspot or excel")
    if validate != "none" and not model:
        _err("--validate needs --model (context level 2)")
        raise typer.Exit(2)

    ctx, validator, model_doc = _build_context(columns, model, profile, key_column)
    try:
        result = translate(text, dialect, ctx, name=name,
                           sisense_context=_json_option(jaql_context, "--context"),
                           role=role, first_week_day=first_week_day)
    except ValueError as exc:
        _err(str(exc))
        raise typer.Exit(2)
    exit_code = 0
    if validate != "none":
        exit_code = _validate(result, validate, validator, model_doc, name, group_by)
    print(json.dumps(result, indent=2))
    if exit_code:
        raise typer.Exit(exit_code)


def _to_excel(text: str, dialect: str, table: str, validate: str,
              columns: Optional[str] = None) -> None:
    """``--to excel``: a ThoughtSpot formula → an Excel formula (JSON to stdout).
    ``--columns`` (with ``data_type``) tells it which columns are dates or numbers."""
    from ts_cli.excel.to_excel import to_excel
    from ts_cli.formula_translate.context import parse_columns_json

    specs = []
    if columns:
        try:
            specs = parse_columns_json(_read_json_arg(columns) or "")
        except ValueError as exc:
            _err(str(exc))
            raise typer.Exit(2)

    if dialect != "thoughtspot":
        _err("--to excel translates a ThoughtSpot formula: pass --from thoughtspot")
        raise typer.Exit(2)
    if validate != "none":
        _err("--validate checks ThoughtSpot formulas; it does not apply to --to excel")
        raise typer.Exit(2)
    out = to_excel(text, table=table, specs=specs)
    print(json.dumps({
        "dialect": "thoughtspot", "to": "excel", "table": table, "input": text,
        "formula": out.formula, "status": out.status, "references": out.references,
        "traps": out.traps, "notes": out.notes,
        "translator": "ts_cli.excel.to_excel.to_excel",
    }, indent=2))


def _json_option(value: Optional[str], flag: str):
    if not value:
        return None
    try:
        return json.loads(_read_json_arg(value) or "{}")
    except ValueError as exc:
        _err(f"{flag} is not valid JSON: {exc}")
        raise typer.Exit(2)


def _build_context(columns: Optional[str], model: Optional[str], profile: Optional[str],
                   key_column: Optional[str]):
    """(ColumnContext, Validator or None, model TML or None) for the three levels."""
    from ts_cli.formula_translate.context import (
        ColumnContext, parse_columns_json, specs_from_model_tml,
    )
    from ts_cli.formula_translate.validate import ValidationError, Validator

    specs = []
    if columns:
        try:
            specs.extend(parse_columns_json(_read_json_arg(columns) or ""))
        except ValueError as exc:
            _err(str(exc))
            raise typer.Exit(2)
    level = 1 if specs else 0
    validator = model_doc = None
    if model:
        client = _client(profile)
        validator = Validator(client, log=_err)
        guid = _resolve_model_guid(client, model)
        try:
            model_doc, table_docs = validator.export_model(guid)
        except ValidationError as exc:
            _err(str(exc))
            raise typer.Exit(2)
        specs.extend(specs_from_model_tml(model_doc, table_docs))
        level = 2
        _err(f"model: {model_doc['model'].get('name')} ({guid}), {len(specs)} column(s)")
    ctx = ColumnContext(specs, level=level,
                        model_name=model_doc["model"].get("name") if model_doc else None)
    if key_column:
        spec = ctx.find(key_column)
        if spec is None:
            _err(f"--key-column {key_column!r} matches no column in the context")
            raise typer.Exit(2)
        spec.key = True
    return ctx, validator, model_doc


def _validation_blockers(result: dict) -> list[str]:
    blockers = []
    if result["formula"] is None:
        blockers.append(f"status is {result['status']} — nothing to validate")
    if result["unresolved"]:
        blockers.append(f"unresolved references: {result['unresolved']}")
    if any(r["placeholder"] for r in result["references"]):
        blockers.append("placeholder references remain")
    return blockers


def _validate(result: dict, level: str, validator, model_doc: dict, name: str,
              group_by: Optional[str]) -> int:
    """Run validation into ``result['verification']``; return the exit code."""
    from ts_cli.formula_translate.validate import ValidationError

    blockers = _validation_blockers(result)
    if blockers:
        result["verification"].update(level=level, result="NOT_RUN", error="; ".join(blockers))
        _err("validation not run: " + "; ".join(blockers))
        return 2
    try:
        ver = validator.run(level, model_doc, name, result["formula"], result["role"],
                            result.get("agentql_wrapper"), group_by=group_by)
    except ValidationError as exc:
        result["verification"].update(level=level, result="NOT_RUN", error=str(exc))
        _err(f"validation not run: {exc}")
        return 2
    except Exception as exc:  # e.g. the VALIDATE_ONLY call failing before any object exists
        result["verification"].update(level=level, result="ERROR",
                                      error=f"{type(exc).__name__}: {exc}")
        _err(f"validation error: {exc}")
        return 2
    result["verification"].update(ver)
    scratch = ver.get("scratch")
    if scratch and not scratch.get("confirmed_absent"):
        return 1  # Validator._cleanup has already logged every remaining GUID
    return 1 if ver.get("result") == "ERROR" else 0


@app.command("detect")
def detect_cmd(
    expr: Optional[str] = typer.Argument(None, help="The source formula (or '-' / omit to read stdin)"),
) -> None:
    """Score which language a formula is written in.

    Output: JSON {best, guess, ambiguous, ask[], candidates[{dialect, score, signals,
    backing}]}. When ambiguous is true, ask the user to choose among ask[] — never route
    on guess alone. Excel / Google Sheets / Omni table calc, and LookML / Omni, are always
    asked.

    \b
      ts formula detect "{FIXED [Region] : SUM([Sales])}"
    """
    from ts_cli.formula_translate.detect import detect

    print(json.dumps(detect(_read_expr(expr)), indent=2))


def _org_client(profile: Optional[str], org: Optional[str]) -> Tuple[object, Optional[int]]:
    """A client for `profile`, scoped to `org` (name or numeric id) the way `ts share` and
    `ts groups` scope one, and the Org's numeric id (None without `org`)."""
    from ts_cli.commands.share import _client_for_org, _resolve_org_id

    client = _client_for_org(profile, org)
    return client, (_resolve_org_id(profile, org) if org else None)


def _request_failure(exc: Exception, what: str) -> "typer.Exit":
    """Report a request error that stops the date-format scan before it starts, and the
    exit to raise: a 502, 503 or 504 says to try again, as `cluster` does."""
    from ts_cli.date_formats.cluster import UNAVAILABLE, UNAVAILABLE_HINT

    status = getattr(getattr(exc, "response", None), "status_code", None)
    hint = f"; {UNAVAILABLE_HINT}" if status in UNAVAILABLE else ""
    _err(f"{what}: {type(exc).__name__}: {exc}{hint}")
    return typer.Exit(1)


def _date_formats_client(profile: Optional[str], org: Optional[str]):
    """`_org_client`, with a request error while resolving an Org name reported, not
    raised as a traceback. Resolving a name gets a token, then calls `orgs/search`. The
    client reports an `orgs/search` failure itself (SystemExit with its message); what
    escapes is an HTTPError from `auth/token/full` (a 5xx), an authentication failure.
    Any other request error is reported against the Org."""
    import requests

    from ts_cli.date_formats.cluster import _raised_getting_a_token

    try:
        return _org_client(profile, org)
    except requests.RequestException as exc:
        what = ("authentication failed" if _raised_getting_a_token(exc)
                else f"--org {org!r} could not be resolved (orgs/search)")
        raise _request_failure(exc, what)


def _authenticate(client) -> None:
    """Get the client's token now, so a credential failure exits 1 with the client's own
    message rather than surfacing inside the scan as an unreadable cluster. The client
    raises SystemExit with that message itself; a request error is reported here."""
    import requests

    try:
        client.get_token()
    except requests.RequestException as exc:
        raise _request_failure(exc, "authentication failed")


@app.command("date-formats")
def date_formats_cmd(
    out: Path = typer.Option(..., "--out", "-o",
                             help="Directory for findings.json, report.md and tml/; refused "
                                  "inside a working tree of this repo"),
    types: Optional[List[str]] = typer.Option(
        None, "--type", "-t",
        help="Object types to scan, comma-separated or repeated: MODEL, WORKSHEET, VIEW, "
             "ANSWER, LIVEBOARD, SET (default: all)"),
    guids: Optional[List[str]] = typer.Option(
        None, "--guid", "-g", help="Scan exactly these objects (repeatable) instead of listing"),
    no_validate: bool = typer.Option(
        False, "--no-validate",
        help="Skip the VALIDATE_ONLY check of each corrected TML"),
    org: Optional[str] = typer.Option(
        None, "--org",
        help="Org to scan, by name or numeric id. Without it, the client's Org (TS_ORG or "
             "the profile's) is scanned, as recorded in `org`"),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", envvar="TS_PROFILE",
                                          help="Profile name"),
    assume_warehouse: Optional[str] = typer.Option(
        None, "--assume-warehouse", hidden=True,
        help="Test only: take every object's warehouse to be this type"),
) -> None:
    """Find every formula whose date format breaks on BigQuery from ThoughtSpot 26.11.

    Read-only: lists and exports objects, and checks each corrected TML with a
    VALIDATE_ONLY import, which creates nothing. Writes to --out: findings.json,
    report.md, and tml/<kind>-<guid>.tml with a .diff for each object it can correct.

    Output: JSON summary to stdout — {cluster_version, version_note, org,
    assumed_warehouse, scope, notes[], gaps[], complete, unknown_warehouse, total, by_rating,
    by_kind, review_by_hand, information_only, not_checkable, skipped, system_unreadable,
    scanned, corrected_tml, rewrite_errors, validation_failures, out}. A total of 0 is proof
    only from a full run (no --guid, and every type: no --type, or all six) in every Org
    with BigQuery connections, with complete true and every not_checkable row checked by
    hand.

    Exit codes: 0 = the scan ran (the summary's `complete` says whether it read
    everything), 1 = authentication failed before or during the scan (no credential,
    auth/token/full refusing it or answering an HTTP error, or auth/session/user
    answering 401/403), or an --org name could not be resolved (orgs/search answering an
    HTTP error); nothing is written, 2 = refused
    (--out inside this repo or not a directory, an unknown --type, an unknown Org, or a
    session not shown to be in the --org asked for).

    \b
      ts formula date-formats -p prod --out ~/scans/date-formats
      ts formula date-formats -p prod --org ORG1 --type MODEL,ANSWER --out ~/scans/org1
      ts formula date-formats -p prod --guid <guid> --no-validate --out ~/scans/one
    """
    from ts_cli.date_formats import scan

    try:
        kinds = scan.check_kinds([t for v in (types or scan.KINDS) for t in v.split(",")
                                  if t.strip()])
    except ValueError as exc:
        _err(f"--type: {exc}")
        raise typer.Exit(2)
    refusal = scan.check_out_dir(out)
    if refusal:
        _err(f"--out refused: {refusal}")
        raise typer.Exit(2)
    client, org_id = _date_formats_client(profile, org)
    _authenticate(client)
    try:
        result = scan.run_scan(client, client.base_url, kinds=kinds, guids=guids or None,
                               validate=not no_validate, log=_err,
                               assume_warehouse=assume_warehouse, org_id=org_id)
    except scan.OrgMismatch as exc:
        _err(f"--org refused: {exc}")
        raise typer.Exit(2)
    try:
        summary = scan.write_outputs(result, out)
    except scan.OutDirRefused as exc:   # --out became unusable while the scan ran
        _err(f"--out refused: {exc}")
        raise typer.Exit(2)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
