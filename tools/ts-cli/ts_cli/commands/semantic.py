"""`ts semantic merge` and `ts semantic record`: the semantic-sync engine
(`ts_cli/semantic_sync/`) behind two offline commands. Neither calls ThoughtSpot and
neither imports anything; the skill imports the merged Model after review.

merge: the source's proposed Model (a build-model `.model.tml`), its source identity and
ThoughtSpot's current Model (`ts tml export {guid} --fqn --associated --parse`) are merged
under master mode a, b or c, against the base from the last-sync store when there is one.
Six files go to --output-dir, the report JSON to stdout and the console report to stderr:
the sixth, import-steps.md, tells whoever imports merged.model.tml later how to do it with
the checks the skill's own import makes (`semantic_sync/import_steps.py`).

record: once the import has succeeded, saves the source's proposed bundle as the base for
the next merge (`semantic_sync/store.py`), never a ThoughtSpot export: a base taken from
ThoughtSpot holds ThoughtSpot's edits, and the next merge would undo them unreported.

Design: docs/superpowers/specs/2026-12-04-semantic-sync-design.md.
"""
from __future__ import annotations

import contextlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Optional

import typer
import yaml

from ts_cli.commands.tml import parse_edoc
from ts_cli.semantic_sync import import_steps
from ts_cli.semantic_sync.bundle import Bundle, build_bundle, bundle_from_export, bundle_from_tml
from ts_cli.semantic_sync.merge import TAKES, merge_bundles, rewrite_formula_ids
from ts_cli.semantic_sync.resolve import MODES
from ts_cli.semantic_sync.store import load_store, save_store, store_path
from ts_cli.semantic_sync.supplies import SUPPLIES
from ts_cli.tml_common import dump_tml_yaml

app = typer.Typer(
    help="Three-way merge of a re-converted source Model with ThoughtSpot's edits (offline).",
    no_args_is_help=True)

# Exit codes for `merge`. 2 is Click's usage error, which prints nothing on stdout.
EXIT_FAILED = 1
EXIT_REPORT_ERRORS = 3
OUTPUTS = ("merged.model.tml", "merged-instructions.json", "merge-report.json",
           "merged-identity.json", "next-base.json", import_steps.FILE_NAME)

NEXT_BASE_SCHEMA = 1
_NEXT_BASE_KEYS = ("source", "proposed_tml", "instructions", "identity")
# What a malformed Model or export raises inside build_bundle: not only ValueError.
_BAD_INPUT = (ValueError, TypeError, AttributeError, KeyError)


@dataclass
class _MergeInputs:
    proposed: Bundle
    current: Bundle
    identity: dict
    proposed_instructions: list[str] | None
    overrides: list | None


# --- messages ------------------------------------------------------------------------------

def _fail(message: str) -> NoReturn:
    """One line on stderr, then exit 1: never a traceback."""
    typer.echo("ts semantic: " + " ".join(str(message).splitlines()), err=True)
    raise typer.Exit(EXIT_FAILED)


def _json_text(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


# --- reading inputs ------------------------------------------------------------------------

def _read_text(path: str, label: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:  # ValueError: not UTF-8, or a NUL in the path
        _fail(f"cannot read {label} {path}: {exc}")


def _read_json(path: str, label: str):
    text = _read_text(path, label)
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        _fail(f"{label} {path} is not valid JSON: {exc}")


def _read_model_tml(path: str, label: str) -> dict:
    """A Model TML file, YAML or JSON (`commands/tml.parse_edoc`, as `ts tml` reads one)."""
    text = _read_text(path, label)
    try:
        doc = parse_edoc(text)
    except (yaml.YAMLError, RecursionError) as exc:
        _fail(f"{label} {path} is not valid YAML: {exc}")
    if not isinstance(doc, dict) or not isinstance(doc.get("model"), dict):
        _fail(f"{label} {path} is not a Model TML document (no 'model' mapping at the root)")
    return doc


def _locations_ok(tables) -> bool:
    """An identity's optional `tables`: {table key: [catalog, schema, table]}."""
    if tables is None:
        return True
    return isinstance(tables, dict) and all(
        isinstance(k, str) and isinstance(v, list) and len(v) == 3
        and all(isinstance(part, str) and part for part in v) for k, v in tables.items())


def _identity_problem(identity, source: str | None) -> str | None:
    """Why `identity` is not a usable source identity, or None."""
    if not isinstance(identity, dict) or not isinstance(identity.get("formulas"), dict):
        return ("neither a build summary with a source_identity key nor an identity object "
                "with a formulas map")
    formulas = identity["formulas"]
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in formulas.items()):
        return "formulas is not a map of formula ids to source names"
    shared = sorted(name for name, n in Counter(formulas.values()).items() if n > 1)
    if shared:
        return "two formulas share the source name " + ", ".join(map(repr, shared))
    if not _locations_ok(identity.get("tables")):
        return "tables is not a map of table keys to [catalog, schema, table]"
    named = identity.get("source")
    if source is not None and named not in (None, source):
        return f"it is the identity of a {named!r} source, not {source!r}"
    return None


def _read_identity(path: str, source: str | None) -> dict:
    """A build-model summary's `source_identity`, or that object on its own:
    `{"source", "formulas": {proposed formula id: source name}, "columns"}`, and
    optionally `"tables": {table key: [catalog, schema, table]}`."""
    data = _read_json(path, "--identity")
    if isinstance(data, dict) and "source_identity" in data:
        data = data["source_identity"]
    problem = _identity_problem(data, source)
    if problem:
        _fail(f"--identity {path}: {problem}")
    return data


def _read_instructions(path: str | None, label: str) -> list[str] | None:
    """Spotter instructions: a JSON list of strings, or null."""
    if path is None:
        return None
    data = _read_json(path, label)
    if data is not None and not (isinstance(data, list)
                                 and all(isinstance(t, str) for t in data)):
        _fail(f"{label} {path} is neither null nor a JSON list of strings")
    return data


def _override_problem(entry) -> str | None:
    if not isinstance(entry, dict):
        return f"{entry!r} is not a mapping"
    for field in ("item_key", "property"):
        if not isinstance(entry.get(field), str):
            return f"{field} {entry.get(field)!r} is not a string"
    if entry.get("take") not in TAKES:
        return f"take {entry.get('take')!r} is not one of {', '.join(TAKES)}"
    return None


def _read_overrides(path: str | None) -> list | None:
    if path is None:
        return None
    data = _read_json(path, "--overrides")
    if not isinstance(data, list):
        _fail(f"--overrides {path} is not a JSON list of {{item_key, property, take}}")
    for number, entry in enumerate(data, 1):
        problem = _override_problem(entry)
        if problem:
            _fail(f"--overrides {path}: entry {number}: {problem}")
    return data


def _named_bundle(doc: dict, identity: dict, path: str) -> Bundle:
    """The proposed bundle, when `identity` names every formula in it and nothing else: a
    formula it does not name keeps its proposed id in next-base whatever id ThoughtSpot
    holds, so the next merge could not track it."""
    try:
        bundle = bundle_from_tml(doc, identity)  # raises when the two are from other builds
    except _BAD_INPUT as exc:
        _fail(f"--proposed {path}: {exc}")
    unnamed = sorted(key.removeprefix("formula:") for key, item in bundle.items.items()
                     if item.kind == "formula"
                     and key.removeprefix("formula:") not in identity["formulas"])
    if unnamed:
        _fail(f"--identity names no source name for these formulas of --proposed {path}: "
              + ", ".join(unnamed))
    return bundle


def _proposed_bundle(path: str, identity: dict, instructions) -> Bundle:
    bundle = _named_bundle(_read_model_tml(path, "--proposed"), identity, path)
    if instructions is None:
        return bundle
    try:
        return build_bundle(bundle.model, [], instructions, bundle.guid)
    except _BAD_INPUT as exc:
        _fail(f"--proposed {path}: {exc}")


def _current_bundle(path: str, instructions) -> Bundle:
    items = _read_json(path, "--current")
    if not isinstance(items, list):
        _fail(f"--current {path} is not the JSON array `ts tml export --parse` prints")
    try:
        return bundle_from_export(items, instructions)
    except _BAD_INPUT as exc:
        _fail(f"--current {path}: {exc}")


def _proposed_tables(path: str | None) -> list[dict]:
    """The TML documents of `--proposed-tables`: the JSON array `ts tml export --parse`
    prints for the Table objects the build names that the export lacks (Step 5T's new
    SQL View). The merge reads them only to describe a table's `fqn` row."""
    if path is None:
        return []
    items = _read_json(path, "--proposed-tables")
    if not isinstance(items, list) or not all(isinstance(it, dict) for it in items):
        _fail(f"--proposed-tables {path} is not the JSON array `ts tml export --parse` "
              "prints")
    return [it["tml"] for it in items if isinstance(it.get("tml"), dict)]


def _merge_inputs(proposed: str, identity: str, current: str, instructions_current,
                  instructions_proposed, overrides, source: str) -> _MergeInputs:
    ids = _read_identity(identity, source)
    proposed_lines = _read_instructions(instructions_proposed, "--instructions-proposed")
    current_bundle = _current_bundle(
        current, _read_instructions(instructions_current, "--instructions-current"))
    return _MergeInputs(
        proposed=_proposed_bundle(proposed, ids, proposed_lines), current=current_bundle,
        identity=ids, proposed_instructions=proposed_lines,
        overrides=_read_overrides(overrides))


# --- the base ------------------------------------------------------------------------------

def _check_choice(flag: str, value: str, accepted) -> None:
    if value not in accepted:
        _fail(f"unknown {flag} {value!r}; accepted: {', '.join(accepted)}")


def _check_base_options(profile, org, base) -> None:
    if (profile is None) != (org is None):
        _fail("--profile and --org go together: give both, or neither")
    if base is not None and profile is not None:
        _fail("give --base or --profile/--org, not both")


def _base_path(profile, org, base_file, current_guid) -> Path | None:
    if base_file is None and profile is None:
        return None
    if not current_guid:  # nothing to look a record up by, or to check --base against
        typer.echo("semantic-sync: " + (
            "the current export carries no Model guid, so there is no last-sync record to "
            "look up; the merge is two-way." if base_file is None else
            f"warning: the current export carries no Model guid to check --base {base_file} "
            "against; ignoring it, so the merge is two-way."), err=True)
        return None
    return Path(base_file) if base_file is not None else store_path(profile, org, current_guid)


def _load_base(profile, org, base_file, inputs: _MergeInputs,
               warnings: list[str]) -> tuple[Bundle | None, dict | None]:
    """The base and its identity `{source name: formula id}`, or (None, None): no store
    asked for, none found or usable (load_store says which, and adds to `warnings` why a
    record `ts semantic backup` marked is ignored), or one for another Model."""
    current_guid = inputs.current.guid
    path = _base_path(profile, org, base_file, current_guid)
    loaded = load_store(path, warnings) if path is not None else None
    if loaded is None:
        return None, None
    base, base_identity = loaded
    if base.guid and current_guid and base.guid != current_guid:
        typer.echo(f"semantic-sync: warning: the last-sync record at {path} is for Model "
                   f"{base.guid}, not {current_guid}; ignoring it, so the merge is two-way.",
                   err=True)
        return None, None
    return base, base_identity


# --- outputs -------------------------------------------------------------------------------

def _with_guid(doc: dict, guid: str) -> dict:
    """`doc` with `guid` first at its root, replacing any guid it held."""
    return {"guid": guid, **{k: v for k, v in doc.items() if k != "guid"}}


def _next_base(inputs: _MergeInputs, merged_identity: dict, source: str) -> dict:
    """The base `record --next-base` saves: the source's proposed Model, its formula ids
    and `[formula_x]` references rewritten to the merged ids (the identity, naming every
    formula, joined to the merged identity), stamped with the current Model's guid."""
    names = inputs.identity["formulas"]
    id_map = {pid: merged_identity[name] for pid, name in names.items()
              if merged_identity.get(name) not in (None, pid)}
    doc = rewrite_formula_ids(inputs.proposed.model, id_map)
    if inputs.current.guid:
        doc = _with_guid(doc, inputs.current.guid)
    return {"schema": NEXT_BASE_SCHEMA, "source": source, "proposed_tml": doc,
            "instructions": inputs.proposed_instructions, "identity": merged_identity}


def _clear_outputs(out_dir: Path) -> None:
    """Remove an earlier merge's files from --output-dir: a failed merge leaves none."""
    for path in (out_dir / name for name in OUTPUTS):
        try:
            path.unlink(missing_ok=True)
        except NotADirectoryError:
            return  # --output-dir is a file: writing to it fails, and says so
        except OSError as exc:
            _fail(f"cannot remove {path}, left by an earlier merge: {exc}")


def _write_outputs(out_dir: Path, texts: dict[str, str]) -> None:
    """Each file to a temporary name in --output-dir, then each renamed into place. An
    OSError part-way removes what was written, so no file is left under its final name."""
    temps = {name: out_dir / f".{name}.tmp" for name in texts}
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, text in texts.items():
            temps[name].write_text(text, encoding="utf-8")
        for name, temp in temps.items():
            os.replace(temp, out_dir / name)
    except OSError as exc:
        for path in (*temps.values(), *(out_dir / name for name in texts)):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        _fail(f"cannot write to --output-dir {out_dir}: {exc}")


# --- ts semantic merge ---------------------------------------------------------------------

@app.command("merge")
def merge(
    proposed: str = typer.Option(
        ..., "--proposed",
        help="The source's proposed Model TML: the .model.tml `ts databricks build-model` "
             "wrote, run without --profile and --existing-guid."),
    identity: str = typer.Option(
        ..., "--identity",
        help="The build-model summary JSON, whose source_identity is read, or that object "
             "itself: {source, formulas: {formula id: source name}, columns}."),
    current: str = typer.Option(
        ..., "--current",
        help="ThoughtSpot's Model now: the JSON `ts tml export {guid} --fqn --associated "
             "--parse` prints."),
    proposed_tables: Optional[str] = typer.Option(
        None, "--proposed-tables",
        help="Table objects the build names that --current lacks, i.e. a SQL View the "
             "build imported: the JSON `ts tml export {guid} --parse` prints. A table's "
             "fqn row then compares the two SQL Views' queries."),
    instructions_current: Optional[str] = typer.Option(
        None, "--instructions-current",
        help="ThoughtSpot's Spotter instructions: a JSON list of strings."),
    instructions_proposed: Optional[str] = typer.Option(
        None, "--instructions-proposed",
        help="The source's Spotter instructions: a JSON list of strings."),
    source: str = typer.Option(
        ..., "--source", help="The source platform. This release accepts databricks."),
    mode: str = typer.Option(
        "b", "--mode",
        help="Master mode: a (the source is master, replace), b (the source is master, "
             "ThoughtSpot's extras are kept; the default), c (ThoughtSpot is master)."),
    profile: Optional[str] = typer.Option(
        None, "--profile",
        help="With --org: read the base from the last-sync store for this profile, Org "
             "and the current Model's guid."),
    org: Optional[str] = typer.Option(None, "--org", help="With --profile: the Model's Org."),
    base: Optional[str] = typer.Option(
        None, "--base", help="Read the base from this last-sync store file instead."),
    overrides: Optional[str] = typer.Option(
        None, "--overrides",
        help="A JSON list of {item_key, property, take: current|proposed}, one per report "
             "row decided."),
    confirm_clear: bool = typer.Option(
        False, "--confirm-clear",
        help="Mode a: clear the values the report lists in pending_clears. Without it they "
             "are kept."),
    output_dir: str = typer.Option(..., "--output-dir", help="Where the six files go."),
) -> None:
    """Merge the source's proposed Model into ThoughtSpot's current Model. Offline.

    Removes an earlier merge's files from --output-dir, then writes merged.model.tml (to
    lint and import), merged-instructions.json, merge-report.json, merged-identity.json,
    next-base.json (for `ts semantic record --next-base` once the import succeeds) and
    import-steps.md (how to import the folder later, with the re-check, the backup and
    the record).
    Prints the report JSON to stdout and the console report to stderr. With neither
    --profile/--org nor --base, or no usable record, the merge is two-way.

    The merge marks nothing. A store record `ts semantic backup` marked (an update import
    attempted, and no `ts semantic record` since) is never the base: the merge is two-way
    and the report's `warnings` says why.

    Exit codes: 0, merged. 1, none of the six files written: an unreadable input, an
    unknown --source or --mode, an identity that does not name every formula, a merge
    error (two columns sharing a display name, a filter naming no column, an override
    naming no row), told in one line on stderr. 2, a usage error (a missing or unknown
    option), nothing on stdout. 3, every file written and the report printed, but the
    report lists errors to fix before importing: a formula referencing a formula id the
    merged Model lacks, which the import would reject, or a table kept on a Table object
    at another location than the source's (with --identity's `tables`).
    """
    _clear_outputs(Path(output_dir))
    _check_choice("--source", source, sorted(SUPPLIES))
    _check_choice("--mode", mode, MODES)
    _check_base_options(profile, org, base)
    inputs = _merge_inputs(proposed, identity, current, instructions_current,
                           instructions_proposed, overrides, source)
    built_tables = _proposed_tables(proposed_tables)
    warnings: list[str] = []
    base_bundle, base_identity = _load_base(profile, org, base, inputs, warnings)
    try:
        merged, report, merged_identity = merge_bundles(
            proposed=inputs.proposed, current=inputs.current, base=base_bundle, mode=mode,
            source=source, identity=inputs.identity, base_identity=base_identity,
            overrides=inputs.overrides, confirm_clear=confirm_clear,
            proposed_tables=built_tables)
    except ValueError as exc:  # MergeError, or a value the merge could not place
        _fail(f"merge failed: {exc}")
    report.warnings = warnings
    report_text = _json_text({**report.to_json(), "pending_clears": report.pending_clears()})
    _write_outputs(Path(output_dir), {
        "merged.model.tml": dump_tml_yaml(merged.model),
        "merged-instructions.json": _json_text(merged.instructions),
        "merge-report.json": report_text,
        "merged-identity.json": _json_text(merged_identity),
        "next-base.json": _json_text(_next_base(inputs, merged_identity, source)),
        import_steps.FILE_NAME: import_steps.render_import_steps(
            output_dir=Path(output_dir), current=Path(current), guid=inputs.current.guid,
            profile=profile, org=org, errors=len(report.errors)),
    })
    typer.echo(report_text, nl=False)
    typer.echo(report.render_console(), err=True, nl=False)
    if report.errors:
        typer.echo(f"ts semantic: the merged Model has {len(report.errors)} error(s) to "
                   "fix before importing; the report's errors say how.", err=True)
        raise typer.Exit(EXIT_REPORT_ERRORS)


# --- ts semantic record --------------------------------------------------------------------

def _check_record_options(next_base, proposed, identity, instructions) -> None:
    if (next_base is None) == (proposed is None):
        _fail("give --next-base (the update path) or --proposed with --identity (the "
              "create path), not both or neither")
    if proposed is not None and identity is None:
        _fail("--proposed needs --identity, the build summary that names its formulas")
    if next_base is not None and (identity is not None or instructions is not None):
        _fail("--identity and --instructions go with --proposed; --next-base holds both")


def _next_base_problem(data) -> str | None:
    if not isinstance(data, dict):
        return "not a JSON object"
    schema = data.get("schema")
    if isinstance(schema, bool) or schema != NEXT_BASE_SCHEMA:
        return f"schema {schema!r}, expected {NEXT_BASE_SCHEMA}"
    missing = [key for key in _NEXT_BASE_KEYS if key not in data]
    return "missing " + ", ".join(missing) if missing else None


def _update_record(path: str) -> dict:
    data = _read_json(path, "--next-base")
    problem = _next_base_problem(data)
    if problem:
        _fail(f"--next-base {path} is not a next-base.json from ts semantic merge: {problem}")
    return {key: data[key] for key in _NEXT_BASE_KEYS}


def _create_record(proposed: str, identity: str, instructions) -> dict:
    """The create path: the imported ids are the proposed ids, so the identity is the
    inverse of the build's `formulas` map."""
    ids = _read_identity(identity, None)
    doc = _read_model_tml(proposed, "--proposed")
    _named_bundle(doc, ids, proposed)
    return {"proposed_tml": doc,
            "instructions": _read_instructions(instructions, "--instructions"),
            "identity": {name: fid for fid, name in ids["formulas"].items()},
            "source": ids.get("source")}


def _for_model(doc, model_guid: str, label: str):
    """`doc` stamped with `model_guid`, so the store record names its Model; a doc for
    another Model is refused. A doc that is not a mapping is left for save_store."""
    if not isinstance(doc, dict):
        return doc
    held = doc.get("guid")
    if held and held != model_guid:
        _fail(f"{label} is the base for Model {held}, not --model-guid {model_guid}")
    return _with_guid(doc, model_guid)


@app.command("record")
def record(
    next_base: Optional[str] = typer.Option(
        None, "--next-base",
        help="The update path: the next-base.json `ts semantic merge` wrote."),
    proposed: Optional[str] = typer.Option(
        None, "--proposed",
        help="The create path: the .model.tml that was imported as a new Model."),
    identity: Optional[str] = typer.Option(
        None, "--identity",
        help="With --proposed: the build-model summary JSON, or its source_identity."),
    instructions: Optional[str] = typer.Option(
        None, "--instructions",
        help="With --proposed: the source's Spotter instructions, a JSON list of strings."),
    model_guid: str = typer.Option(..., "--model-guid", help="The imported Model's guid."),
    profile: str = typer.Option(..., "--profile", help="The profile it was imported with."),
    org: str = typer.Option(..., "--org", help="The Model's Org."),
    source_name: str = typer.Option(
        ..., "--source-name",
        help="The source object's name, e.g. catalog.schema.view for a Metric View."),
) -> None:
    """Save the base for the next `ts semantic merge`. Run it only after a successful import.

    The base is the source's proposed bundle, never a ThoughtSpot export. --next-base is
    the update path; --proposed with --identity is the create path, where the imported
    formula ids are the proposed ones. Writes
    ~/.claude/semantic-sync/{profile}/{org}/{model guid}.json ($TS_SEMANTIC_SYNC_HOME
    replaces the root) and prints {"store": path}. The new record carries no mark, so it
    clears the one `ts semantic backup` set before the import. Exits 1, saving nothing, on an
    unreadable input, a blank --model-guid, an identity that misses a formula, a
    next-base for another Model, or a record the store would discard.
    """
    _check_record_options(next_base, proposed, identity, instructions)
    if not model_guid.strip():
        _fail("--model-guid is blank: give the imported Model's guid")
    if next_base is not None:
        rec, label = _update_record(next_base), f"--next-base {next_base}"
    else:
        rec, label = _create_record(proposed, identity, instructions), f"--proposed {proposed}"
    path = store_path(profile, org, model_guid)
    try:
        save_store(path, proposed_tml=_for_model(rec["proposed_tml"], model_guid, label),
                   instructions=rec["instructions"], identity=rec["identity"],
                   source={"source": rec["source"], "name": source_name})
    except (ValueError, TypeError) as exc:
        _fail(str(exc))
    except OSError as exc:
        _fail(f"cannot write the last-sync record {path}: {exc}")
    typer.echo(json.dumps({"store": str(path)}))
