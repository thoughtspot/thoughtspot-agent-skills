"""ts sisense — Sisense (offline bundle) -> ThoughtSpot conversion commands.

I/O + typer live here; the conversion logic is pure functions in ts_cli/sisense/*.
Conventions (.claude/rules/ts-cli.md): structured JSON to stdout, diagnostics to stderr,
connection by display name (never GUID). Consumes the offline bundle JSON
``{dashboard, widgets, datamodel}`` — no live Sisense/ThoughtSpot connection required.

Both paths are complete. build-liveboard emits Answer + tabbed-Liveboard TML via the shared
emitter's ``build_answer`` using the Sisense-resolved ts_chart per widget (see
``ts_cli.sisense.answers.build_liveboard_result``), then injects the dashboard filter bar as
Liveboard filter chips.
"""
from __future__ import annotations

import json
from pathlib import Path

import typer

app = typer.Typer(help="Sisense (offline bundle) -> ThoughtSpot conversion commands.")


def _load_bundle(input_file: str) -> dict:
    from ts_cli.io_helpers import load_json_file
    try:
        return load_json_file(input_file, "bundle")
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise SystemExit(1)


@app.command("parse")
def parse_cmd(
    input_file: str = typer.Option(..., "--input", "-i",
                                   help="Path to the offline Sisense bundle JSON "
                                        "({dashboard, widgets, datamodel})"),
    output_file: str = typer.Option(None, "--output", "-o",
                                    help="Optional path to also write the inventory JSON"),
) -> None:
    """Parse an offline Sisense bundle into a structured inventory.

    Emits tables/columns/relations (from the datamodel) plus a best-effort parse of
    widgets and dashboard filters — the inventory ``build-model`` consumes. The full
    inventory JSON goes to stdout; anything the parser could not confidently read is
    listed under ``warnings`` (echoed to stderr) rather than guessed.
    """
    from ts_cli.sisense.parsing import parse_inventory

    bundle = _load_bundle(input_file)
    inv = parse_inventory(bundle)

    if output_file:
        Path(output_file).write_text(json.dumps(inv, indent=2), encoding="utf-8")

    typer.echo(json.dumps(inv))
    for w in inv.get("warnings", []):
        typer.echo(f"warning: {w}", err=True)


@app.command("build-model")
def build_model_cmd(
    input_file: str = typer.Option(..., "--input", "-i",
                                   help="Path to the offline Sisense bundle JSON"),
    connection: str = typer.Option(..., "--connection", "-c",
                                   help="ThoughtSpot connection display name the tables bind to"),
    database: str = typer.Option(..., "--database", help="Warehouse database"),
    schema: str = typer.Option(..., "--schema", help="Warehouse schema"),
    out: str = typer.Option(..., "--out", "-o",
                            help="Output dir for .tml + mapping.json"),
    model_name: str = typer.Option(None, "--model-name", help="Name for the generated Model"),
    join_type: str = typer.Option("LEFT_OUTER", "--join-type",
                                  help="Join type for relations (LEFT_OUTER keeps fact rows)"),
    lower_db_table: bool = typer.Option(False, "--lower-db-table",
                                        help="Lowercase db_table (Databricks folds unquoted names)"),
    overrides: str = typer.Option(None, "--overrides",
                                  help="overrides.json (connection / model_name / spotter_enabled)"),
) -> None:
    """Build Table + Model TML (and mapping.json) from an offline Sisense bundle.

    Parses the datamodel, emits a Table TML per source table + one Model TML with joins
    (most-connected table = fact, cardinality read from the relation), dedups duplicate
    column names to the fact table, translates any calculated-column formulas, and
    enables Spotter. Serialized via the shared dump_tml_yaml; the connection block
    carries name only (never fqn).
    """
    from ts_cli.tml_common import dump_tml_yaml
    from ts_cli.sisense.parsing import parse_inventory
    from ts_cli.sisense.build_model import assemble

    bundle = _load_bundle(input_file)
    inv = parse_inventory(bundle)
    ov = json.loads(Path(overrides).read_text(encoding="utf-8")) if overrides else {}
    files, mapping = assemble(inv, ov, connection, database, schema, join_type,
                              lower_db_table, model_name)

    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for fname, tml in files:
        (out_dir / fname).write_text(dump_tml_yaml(tml), encoding="utf-8")
    (out_dir / "mapping.json").write_text(json.dumps(mapping, indent=2), encoding="utf-8")

    mr = mapping["measures"]

    def _n(rows, s):
        return sum(1 for r in rows if r.get("status") == s)
    typer.echo(json.dumps({
        "tables": _n(mapping["tables"], "Migrated"), "model": 1, "measures": len(mr),
        "migrated": _n(mr, "Migrated"), "approximated": _n(mr, "Approximated"),
        "needs_review": _n(mr, "NEEDS REVIEW")}))
    for w in mapping.get("warnings", []):
        typer.echo(f"warning: {w}", err=True)


def _model_names(inv, ov, connection, database, schema, join_type, lower_db_table, model_name):
    """Build the model in-memory to derive the (column_names, measure_names) the report spec
    resolves widget fields against. Mirrors powerbi.build_liveboard's _model_names helper."""
    from ts_cli.sisense.build_model import assemble
    files, _ = assemble(inv, ov, connection or "conn", database, schema, join_type,
                        lower_db_table, model_name)
    model = next(tml for fn, tml in files if fn.endswith(".model.tml"))["model"]
    cols = model["columns"]
    return ([c["name"] for c in cols],
            {c["name"] for c in cols
             if (c.get("properties") or {}).get("column_type") == "MEASURE"})


@app.command("build-liveboard")
def build_liveboard_cmd(
    input_file: str = typer.Option(..., "--input", "-i",
                                   help="Path to the offline Sisense bundle JSON"),
    model_name: str = typer.Option(None, "--model-name",
                                   help="Model name the answers bind to (must match `build-model`); "
                                        "defaults to the --target-model's name"),
    target_model: str = typer.Option(None, "--target-model",
                                     help="Exported TML (YAML or JSON) of an EXISTING Model to bind to, "
                                          "instead of the model build-model would generate"),
    drill: list[str] = typer.Option(None, "--drill",
                                    help="A jump-to-dashboard target's .dash / bundle JSON (repeatable); "
                                         "each becomes a details table (with --target-model)"),
    out: str = typer.Option(None, "--out", "-o",
                            help="Output dir for the emitted .tml (required once the emitter lands)"),
    model_fqn: str = typer.Option(None, "--model-fqn", help="Model GUID to bind to (optional; more robust)"),
    report_name: str = typer.Option(None, "--report-name", help="Liveboard name (default: dashboard title)"),
    connection: str = typer.Option("", "--connection", "-c",
                                   help="Connection name (for the in-memory model build)"),
    database: str = typer.Option("db", "--database"),
    schema: str = typer.Option("schema", "--schema"),
    join_type: str = typer.Option("LEFT_OUTER", "--join-type"),
    lower_db_table: bool = typer.Option(False, "--lower-db-table"),
    overrides: str = typer.Option(None, "--overrides",
                                  help="overrides.json (report_name / extra_visuals)"),
) -> None:
    """Emit Answer + tabbed-Liveboard TML from a Sisense dashboard's widgets, then inject the
    Sisense dashboard filter bar as cross-viz Liveboard filter chips.

    Each widget's Answer is emitted via the shared emitter's ``build_answer`` using the
    Sisense-resolved ``ts_chart`` (COLUMN/PIE/KPI/…) directly, so the widget-type mapping and
    the Approximated/NEEDS-REVIEW signal are honoured (main's build_from_spec would otherwise
    re-infer the chart from a mark and report everything as Migrated).
    """
    from ts_cli.sisense.parsing import parse_inventory
    from ts_cli.sisense.answers import build_liveboard_result, extract_liveboard_filters
    from ts_cli.sisense.tables import _slug
    from ts_cli.tml_common import dump_tml_yaml

    bundle = _load_bundle(input_file)
    inv = parse_inventory(bundle)
    ov = json.loads(Path(overrides).read_text(encoding="utf-8")) if overrides else {}
    if report_name:
        ov["report_name"] = report_name
    if not out:
        typer.echo("Provide --out to write the emitted TML.", err=True)
        raise SystemExit(1)

    if target_model:
        _target_liveboard(inv, target_model, model_fqn, ov, drill or [], out)
        return
    if not model_name:
        typer.echo("Provide --model-name (or --target-model).", err=True)
        raise SystemExit(1)

    column_names, measure_names = _model_names(inv, ov, connection, database, schema,
                                               join_type, lower_db_table, model_name)
    result = build_liveboard_result(inv, model_name, model_fqn, column_names, measure_names, ov)
    chips = extract_liveboard_filters(inv, column_names, measure_names)

    for w in inv.get("warnings", []):
        typer.echo(f"warning: {w}", err=True)

    lb_tml = result.get("liveboard")
    if lb_tml and chips:  # inject the Sisense dashboard filter bar as cross-viz chips
        lb_tml["liveboard"]["filters"] = chips

    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for a in result.get("answers", []):
        (out_dir / f"{_slug(a['answer']['name'])}.answer.tml").write_text(
            dump_tml_yaml(a), encoding="utf-8")
    if lb_tml:
        (out_dir / f"{_slug(result['report_name'])}.liveboard.tml").write_text(
            dump_tml_yaml(lb_tml), encoding="utf-8")

    vr = result["visual_rows"]

    def _c(rows, s):
        return sum(1 for r in rows if r.get("status") == s)
    typer.echo(json.dumps({
        "report_name": result["report_name"], "answers": len(result["answers"]),
        "visuals_migrated": _c(vr, "Migrated"), "approximated": _c(vr, "Approximated"),
        "needs_review": _c(vr, "NEEDS REVIEW"), "filter_chips": len(chips),
        "liveboard": bool(lb_tml)}))


def _edocs(doc, parse_edoc) -> list:
    """A loaded TML file or `ts tml export` array -> its TML documents, each parsed."""
    items = doc if isinstance(doc, list) else [doc]
    items = [(d.get("edoc", d) if isinstance(d, dict) else d) for d in items]
    return [parse_edoc(d) if isinstance(d, str) else d for d in items]


def _load_tml(path: str) -> tuple:
    """--target-model file -> (Model TML dict, Table TML dicts). Accepts a raw TML file (YAML
    or JSON) or the JSON array `ts tml export` prints (edoc string, or parsed dict with
    --parse); with `--associated` that array also carries the Tables, whose db_column_name
    maps the warehouse columns a Sisense dim names onto the Table column names."""
    import yaml
    from ts_cli.commands.tml import parse_edoc
    try:
        text = Path(path).read_text(encoding="utf-8")
        doc = json.loads(text) if text.lstrip()[:1] in ("[", "{") else parse_edoc(text)
        docs = _edocs(doc, parse_edoc)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot read --target-model {path}: {exc}", err=True)
        raise SystemExit(1)
    model = next((d for d in docs if isinstance(d, dict) and (d.get("model") or d.get("worksheet"))), None)
    if model is None:
        typer.echo(f"--target-model {path} is not a Model TML", err=True)
        raise SystemExit(1)
    return model, [d for d in docs if isinstance(d, dict) and (d.get("table") or d.get("sql_view"))]


def _target_liveboard(inv, target_model, model_fqn, ov, drill_files, out) -> None:
    """--target-model path: bind to an existing Model (ts_cli.sisense.target_answers)."""
    from ts_cli.sisense.parsing import parse_inventory
    from ts_cli.sisense.target_answers import build_target_liveboard
    from ts_cli.sisense.tables import _slug
    from ts_cli.tml_common import dump_tml_yaml

    drills = []
    for f in drill_files:
        doc = _load_bundle(f)          # a raw .dash export is the dashboard itself, not a bundle
        drills.append(parse_inventory(doc if "dashboard" in doc else {"dashboard": doc}))
    model_tml, table_tmls = _load_tml(target_model)
    result = build_target_liveboard(inv, model_tml, model_fqn, ov, drills, tables=table_tmls)
    for w in inv.get("warnings", []) + [w for d in drills for w in d.get("warnings", [])]:
        typer.echo(f"warning: {w}", err=True)
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    lb = result.get("liveboard")
    # the report names the board THIS run wrote (null when none), so a board an earlier run left
    # in --out is never read as this run's (render_report_html.py reads only this file)
    board = f"{_slug(result['report_name'])}.liveboard.tml" if lb else None
    if lb:
        (out_dir / board).write_text(dump_tml_yaml(lb), encoding="utf-8")
    (out_dir / "migration-report.json").write_text(
        json.dumps({"report_name": result["report_name"], "liveboard": board, "visuals": result["visual_rows"]},
                   indent=2), encoding="utf-8")
    vr = result["visual_rows"]

    def _c(s):
        return sum(1 for r in vr if r.get("status") == s)
    typer.echo(json.dumps({
        "report_name": result["report_name"], "answers": len(result["answers"]),
        "visuals_migrated": _c("Migrated"), "approximated": _c("Approximated"),
        "merged_tabs": _c("Merged"), "needs_review": _c("NEEDS REVIEW"),
        "filter_chips": result["filter_chips"], "liveboard": bool(lb)}))
    for r in vr:
        if r.get("status") == "NEEDS REVIEW":
            typer.echo(f"NEEDS REVIEW: {r['visual']}: {r.get('note', '')}", err=True)
