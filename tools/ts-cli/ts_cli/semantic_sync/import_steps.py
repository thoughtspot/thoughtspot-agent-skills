"""The import steps `ts semantic merge` writes beside merged.model.tml, for whoever imports
it later: the files-only exit of an update sync (PR #804 re-review, item 2). That import
replaces the Model in place, so it gets Step 11's guards: a fresh export, `ts semantic
backup --fresh` against the export the merge read (which keeps it as the backup and marks
the sync record), a lint, `--no-create-new --policy ALL_OR_NONE`, and `ts semantic record`
only after a successful import. Pure, stdlib only.
"""
from __future__ import annotations

import shlex
from pathlib import Path

FILE_NAME = "import-steps.md"


def _arg(value: str | None, placeholder: str) -> str:
    """`value` quoted for a POSIX shell, or the placeholder as written when there is none."""
    return shlex.quote(value) if value else placeholder


def render_import_steps(*, output_dir: Path, current: Path, guid: str | None,
                        profile: str | None, org: str | None, errors: int) -> str:
    """The steps, with absolute paths so they run from any directory. A value the merge was
    not given (the guid, --profile, --org; never the source's name) stays a `{placeholder}`.
    """
    out, export = output_dir.resolve(), current.resolve()
    fresh = shlex.quote(str(export.parent / "pre-import.json"))
    backups = shlex.quote(str(export.parent / "backups"))
    merged = shlex.quote(str(out / "merged.model.tml"))
    next_base = shlex.quote(str(out / "next-base.json"))
    g, p, o = _arg(guid, "{guid}"), _arg(profile, "{profile}"), _arg(org, "{org}")
    lines = ["# Import merged.model.tml later", ""]
    if errors:
        lines += [f"**Do not import these files.** merge-report.json lists {errors} "
                  "error(s) to fix first. Fix or decide them and merge again.", ""]
    lines += [
        "`ts semantic merge` wrote this folder and imported nothing. Importing",
        "merged.model.tml replaces the Model in ThoughtSpot, so run these steps in order,",
        "and stop where a step says so. The paths are absolute.",
        "",
        f"Keep {shlex.quote(str(export))}: step 2 checks the Model against it and keeps it",
        "as the backup.",
    ]
    if not (guid and profile and org):
        lines += ["", "Replace each `{placeholder}` with the Model's guid, and the profile "
                  "and Org it is in."]
    lines += [
        "",
        "1. Export the Model as it is now:",
        "",
        f"       ts tml export {g} --fqn --associated --parse --profile {p} > {fresh}",
        "",
        "2. Check that it has not changed since the merge, back it up, and mark the sync",
        "   record \"import attempted\":",
        "",
        f"       ts semantic backup --export {shlex.quote(str(export))} --fresh {fresh} \\",
        f"         --model-guid {g} --profile {p} --org {o} --backup-dir {backups}",
        "",
        "   Exit 3: the Model changed in ThoughtSpot since the merge. Import nothing, and",
        "   run the sync again from a new export. Exit 1: import nothing; stderr says why.",
        "   Exit 0 prints the backup's two paths. They are the only backup for undoing the",
        "   import: if their folder can be cleared (a session scratchpad), move both",
        "   somewhere durable, and note where.",
        "",
        "3. Lint the merged Model. Import only when it reports `\"clean\": true`:",
        "",
        f"       ts tml lint --file {merged}",
        "",
        "4. Import it in place, all or nothing:",
        "",
        f"       ts tml import --file {merged} --no-create-new --policy ALL_OR_NONE \\",
        f"         --profile {p}",
        "",
        f"   Check that the status is OK and the GUID is {g}. If ThoughtSpot refuses it, do",
        "   not edit the file to make it import: stop, show the error, and run the sync",
        "   again.",
        "",
        "5. Only after a successful import, record the sync, so the next merge has a base:",
        "",
        f"       ts semantic record --next-base {next_base} --model-guid {g} \\",
        f"         --profile {p} --org {o} --source-name {{source name}}",
        "",
        "   `{source name}` is the source object's name: catalog.schema.view for a",
        "   Databricks Metric View.",
        "",
        "To undo the import, put back the pair of files step 2 printed (`backup.model_tml`",
        f"and `backup.export`), never one picked from {backups} by name: it gets a pair",
        "on each update import. Follow ts-convert-from-databricks-mv,",
        "references/update-mode.md, \"Undo an update import\", which re-checks the Model",
        "just before it imports.",
    ]
    return "\n".join(lines) + "\n"
