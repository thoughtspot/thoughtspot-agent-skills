"""`ts semantic backup`: before the update import, keep a dated copy of the Model the
import overwrites and, with `--fresh`, check it has not changed in ThoughtSpot since the
merge read it. Then mark the Model's last-sync record as "import attempted"
(`store.mark_import_attempted`), so that record is never the next merge's base until
`ts semantic record` runs after a successful import. Registered on `semantic.app` at
import, as `load_databricks` registers on `load.app`, so `commands/semantic.py` does not
grow.

Offline: it reads exports the skill took with `ts tml export {guid} --fqn --associated
--parse` and writes files; it calls nothing. Logic in `semantic_sync/backup.py`.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import NoReturn, Optional

import typer

from ts_cli.commands.semantic import EXIT_FAILED, app
from ts_cli.semantic_sync.backup import (
    DIFF_LIMIT,
    ExportError,
    backup_names,
    export_model,
    model_differences,
)
from ts_cli.semantic_sync.store import _segment, mark_import_attempted, store_path
from ts_cli.tml_common import dump_tml_yaml

# Exit 3: the Model changed since the merge read it; nothing written. 2 is Click's.
EXIT_CHANGED = 3


def _fail(message: str) -> NoReturn:
    typer.echo("ts semantic backup: " + " ".join(str(message).splitlines()), err=True)
    raise typer.Exit(EXIT_FAILED)


def _read_export(path: str, flag: str, guid: str) -> tuple[bytes, dict]:
    """The file's bytes and the Model TML document in it, checked to be Model `guid`."""
    try:
        raw = Path(path).read_bytes()
        items = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        _fail(f"cannot read {flag} {path}: {exc}")
    try:
        doc, held = export_model(items)
    except ExportError as exc:
        _fail(f"{flag} {path}: {exc}")
    if held != guid:
        _fail(f"{flag} {path} is the export of Model {held}, not --model-guid {guid}")
    return raw, doc


def _write_new(path: Path, data: bytes) -> None:
    with open(path, "xb") as handle:
        handle.write(data)


def _write_backup(out_dir: Path, guid: str, export_raw: bytes, doc: dict) -> list[Path]:
    """Both files under names no earlier backup holds; neither left on a failure."""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # a file in the way, or a parent that cannot be written
        _fail(f"cannot create --backup-dir {out_dir}: {exc}")
    now = datetime.now(timezone.utc)
    for attempt in range(100):
        names = backup_names(_segment(guid), now, attempt)
        paths = [out_dir / name for name in names]
        if not any(p.exists() for p in paths):
            break
    else:
        _fail(f"--backup-dir {out_dir} already holds 100 backups stamped this second")
    model_tml = dump_tml_yaml({"guid": guid, **{k: v for k, v in doc.items() if k != "guid"}})
    written = []
    try:
        for path, data in zip(paths, (export_raw, model_tml.encode("utf-8"))):
            _write_new(path, data)
            written.append(path)
    except OSError as exc:
        for path in written:
            path.unlink(missing_ok=True)
        _fail(f"cannot write the backup to --backup-dir {out_dir}: {exc}")
    return paths


def _mark_record(profile: str, org: str, guid: str, written: list[Path]) -> dict:
    """Mark the Model's last-sync record "import attempted", after the backup is written
    and before the import runs. When the mark cannot be written, remove the backup and
    exit 1: the import must not run, or a record that fails afterwards would leave the
    record behind the Model, unnoticed."""
    path = store_path(profile, org, guid)
    try:
        marked = mark_import_attempted(path)
    except OSError as exc:
        for file in written:
            file.unlink(missing_ok=True)
        _fail(f"cannot mark the last-sync record at {path} as import attempted: {exc}. "
              "Nothing written; do not import. Fix that, or delete the record (the next "
              "merge is then two-way)")
    return {"path": str(path), "marked": marked}


@app.command("backup")
def backup(
    export: str = typer.Option(
        ..., "--export",
        help="The export the merge read: `ts tml export {guid} --fqn --associated --parse` "
             "output. It is copied as the backup, and its Model written as a .model.tml."),
    fresh: Optional[str] = typer.Option(
        None, "--fresh",
        help="An export taken just before the import. The backup is written only when its "
             "Model equals --export's; otherwise exit 3 and nothing is written."),
    model_guid: str = typer.Option(
        ..., "--model-guid", help="The Model's guid; each export's Model must carry it."),
    profile: str = typer.Option(
        ..., "--profile",
        help="With --org and --model-guid: the last-sync record to mark as import "
             "attempted, as `ts semantic merge` and `record` name it."),
    org: str = typer.Option(..., "--org", help="With --profile: the Model's Org."),
    backup_dir: str = typer.Option(..., "--backup-dir", help="Where the backup goes."),
) -> None:
    """Back up the Model an update import will overwrite, after checking it is unchanged.

    Compares the Model's TML only: the export's `info` envelope and the Tables
    `--associated` adds are not compared. Writes `{guid}-{UTC stamp}.export.json` (the
    --export file, byte for byte) and `{guid}-{UTC stamp}.model.tml` (its Model, guid at the
    root, ready for `ts tml import --no-create-new`). Then it marks the last-sync record
    for --profile, --org and --model-guid "import attempted": the next merge reads no base
    from it until `ts semantic record` runs after a successful import. It prints
    {"model_guid", "checked", "changed": false, "backup": {"export", "model_tml"},
    "record": {"path", "marked"}}; `marked` is false when there is no usable record, or it
    is already marked.

    Exit codes: 0, written and marked. 1, nothing written and nothing marked: an
    unreadable export, one holding no Model or another Model's, a backup that cannot be
    written, or a record that cannot be marked. 2, a usage error. 3, nothing written and
    nothing marked: the --fresh Model differs from --export's, and {"changed": true,
    "differences": [...]} names where (the first 20 paths, and how many more).
    """
    guid = model_guid.strip()
    if not guid:
        _fail("--model-guid is blank: give the Model's guid")
    export_raw, doc = _read_export(export, "--export", guid)
    if fresh is not None:
        _, now = _read_export(fresh, "--fresh", guid)
        differences = model_differences(doc, now)
        if differences:
            typer.echo(json.dumps({
                "model_guid": guid, "checked": True, "changed": True,
                "differences": differences[:DIFF_LIMIT],
                "more": max(0, len(differences) - DIFF_LIMIT), "backup": None}))
            typer.echo(f"ts semantic backup: Model {guid} changed in ThoughtSpot since "
                       f"--export was taken ({len(differences)} difference(s)); nothing "
                       "written. Export it again and merge again before importing.",
                       err=True)
            raise typer.Exit(EXIT_CHANGED)
    written = _write_backup(Path(backup_dir), guid, export_raw, doc)
    record = _mark_record(profile, org, guid, written)
    files = {"export": str(written[0].resolve()), "model_tml": str(written[1].resolve())}
    typer.echo(json.dumps({"model_guid": guid, "checked": fresh is not None,
                           "changed": False, "backup": files, "record": record}))
