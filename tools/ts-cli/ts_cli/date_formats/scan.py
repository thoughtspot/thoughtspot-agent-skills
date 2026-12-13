"""`ts formula date-formats`: find every formula whose date format breaks on BigQuery from
ThoughtSpot 26.11 (rules.py), in Models, Worksheets, Views, saved Answers, Liveboard
visualizations and reusable Sets, and write the findings, a report and corrected TML.

Read-only. The one write-shaped call is `metadata/tml/import` with `VALIDATE_ONLY`
(`Validator.validate_only_text`, which posts the corrected TML text as written, as an
update in place); a VALIDATE_ONLY import creates and changes nothing (live 2026-10-06 and
2026-12-13).

A rerun that reports zero findings must mean the clean-up is complete, so of the objects
the scan lists and the formulas it reads, none it could not read is dropped (what it does
not read at all is below): an object that fails to list or export, and a Model whose
Sets cannot be listed, go to `skipped`; a format argument that is not one string literal
goes to `not_checkable`; a finding on any warehouse but BigQuery, an unknown one
included, goes to `information_only`. Only BigQuery findings (`findings`) count toward
the total. What leaves a zero short of proof is a `gap`: a connection search that failed
or returned nothing, a connection or Table the scan could not read, a source object it
could not read, or a user not shown to be an administrator. The summary's `complete` is
true only with no gap, nothing skipped and every row's warehouses known (report.py).
The result's `scope` records what the run was asked for (types, GUIDs, and `full_run`:
every type and no GUID); only a full run can prove a clean-up done.
One kind of unreadable object is not skipped: ThoughtSpot's own system objects (header
`authorName` "system"), such as the `TS: …` Models, whose export fails (most answer
FORBIDDEN even to an administrator). They go to `system_unreadable` with the reason,
listed but not a gap (open items #8 and #9, live 2026-12-13); so does a refused Set
listing on one of them (marked `set_listing`). That is an accepted cost, not a proof they
hold no format: system objects run on ThoughtSpot's own data, not on a BigQuery
connection; sample Models, which users can edit, are the named exception the skill tells
the reader to check. Any other object's export failure or refused Set listing stays in
`skipped`.

What the scan does not read at all: hidden and auto-created objects (the listing leaves
them out, open item #6), a Liveboard visualization with no `id` (locate.py), Table
row-level-security rule expressions, and SQL pass-through formulas.

Flow (cluster.py and resolve.py do the reading):

1. Whether the user is an administrator, and the Org the session is in
   (`GET /api/rest/2.0/auth/session/user`); a scan asked for one Org (`org_id`) stops
   unless the session is shown to be in it. The cluster version
   (`GET /api/rest/2.0/system`); unreadable means "26.11 or later", and so does 26.10
   (rules.py: the change was seen between 26.9 and 26.11), each with a `version_note`.
2. The warehouse type of every connection, unless `assume_warehouse` replaces them all.
3. The objects: listed by type and exported (Models, Worksheets and Views with their
   associated Tables), or exactly the GUIDs given; Sets through each listed Model.
4. Each formula's format calls (detect.py), rated by the warehouses behind the object.
5. For each object with a replaceable BigQuery finding: the exported text with those
   format literals replaced (rewrite.py), checked with VALIDATE_ONLY.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from ts_cli.date_formats.cluster import (
    Connections,
    cluster_version,
    connection_types,
    org_refusal,
    raise_if_auth_failure,
    session_facts,
)
from ts_cli.date_formats.detect import FormatCall, find_format_calls
from ts_cli.date_formats.locate import FormulaSite, formula_sites, source_model_refs
from ts_cli.date_formats.report import gap_count, render_report, unknown_warehouse
from ts_cli.date_formats.resolve import (
    LOGICAL_KINDS,
    Behind,
    Exported,
    Log,
    Warehouses,
    export_objects,
    list_objects,
    object_header,
)
from ts_cli.date_formats.rewrite import Edit, apply_edits, replace_format_literals, unified_diff
from ts_cli.date_formats.rules import (
    RATING_ORDER,
    is_bigquery,
    needs_attention,
    parse_version,
    propose,
    rate,
)
from ts_cli.formula_text import ts_string_literal
from ts_cli.formula_translate.validate import Validator
from ts_cli.sets.discover import discover_sets
from ts_cli.sets.export import safe_name
from ts_cli.sets.render import _GUID, object_url

KINDS = ("MODEL", "WORKSHEET", "VIEW", "ANSWER", "LIVEBOARD", "SET")
_KIND_ORDER = {kind: i for i, kind in enumerate(KINDS)}
# A git working tree of this repo holds this directory; output inside one is refused.
_REPO_MARKER = Path("tools", "ts-cli", "ts_cli")

_Swap = Tuple[int, int, str]
#: The header `authorName` of ThoughtSpot's own system objects (the `TS: …` Models and
#: the like; author "System User"), live 2026-12-13.
SYSTEM_AUTHOR = "system"


def print_to_stderr(msg: str) -> None:
    print(msg, file=sys.stderr)


@dataclass
class _Scan:
    client: Any
    base_url: str
    kinds: Set[str]
    version: Optional[Tuple[int, int]]
    registry: Warehouses
    validate: bool
    assume: Optional[str]
    log: Log
    result: dict
    # Set GUID -> (the GUID and name of the Model it was found on)
    set_models: Dict[str, Tuple[str, Optional[str]]] = field(default_factory=dict)

    def skip(self, kind: Optional[str], guid: Optional[str], name: Optional[str],
             reason: str, set_listing: bool = False) -> None:
        row = {"kind": kind, "guid": guid, "name": name, "reason": reason}
        if set_listing:
            row["set_listing"] = True
        self.result["skipped"].append(row)
        self.log(f"Skipped {kind or 'object'} {name or guid or ''}: {reason}")


class OrgMismatch(ValueError):
    """The session is not shown to be in the Org the scan was asked for."""


class OutDirRefused(ValueError):
    """The output directory is one `check_out_dir` refuses."""


def check_kinds(kinds: Iterable[str]) -> Set[str]:
    """The object types asked for, upper-cased; ValueError naming any the scan lacks."""
    wanted = {str(k).strip().upper() for k in kinds}
    unknown = sorted(wanted - set(KINDS))
    if unknown or not wanted:
        raise ValueError(f"unknown object type(s) {unknown}: choose from {', '.join(KINDS)}")
    return wanted


def _scope(kinds: Set[str], guids: Optional[List[str]]) -> dict:
    """What the run was asked for. `full_run` is true only for every type (no `--type`,
    or all six) and no GUID: only such a run can prove a clean-up done."""
    given = list(dict.fromkeys(guids or []))
    return {"types": [k for k in KINDS if k in kinds], "guids": given,
            "full_run": set(kinds) == set(KINDS) and not given}


def _new_result() -> dict:
    return {"cluster_version": None, "version_note": None, "org": None,
            "assumed_warehouse": None, "scope": None,
            "notes": [], "gaps": [], "scanned": {}, "findings": [], "information_only": [],
            "not_checkable": [], "skipped": [], "system_unreadable": [], "objects": {},
            "corrected_tml": {}}


def run_scan(client: Any, base_url: str, *, kinds: Iterable[str],
             guids: Optional[List[str]], validate: bool = True, log: Log = print_to_stderr,
             assume_warehouse: Optional[str] = None, org_id: Optional[int] = None) -> dict:
    """Scan the cluster `client` reads and return the result (module docstring).
    `assume_warehouse` replaces every object's warehouses (a live check's override).
    `org_id` is the Org the client was asked for: OrgMismatch, before anything is listed,
    unless the session is shown to be in it."""
    kinds = check_kinds(kinds)
    result = _new_result()
    result["scope"] = _scope(kinds, guids)
    log("Reading the session user...")
    gap, result["org"], session_error = session_facts(client)
    refusal = org_refusal(result["org"], org_id, session_error)
    if refusal:
        raise OrgMismatch(refusal)
    log("Reading the cluster version...")
    release, note = cluster_version(client)
    result["cluster_version"], result["version_note"] = release, note
    connections, conn_gap = Connections(), None
    if assume_warehouse:
        result["assumed_warehouse"] = assume_warehouse
        result["notes"].append(f"every object's warehouse was taken to be {assume_warehouse} "
                               "(assume_warehouse), not read from the cluster")
    else:
        log("Reading the connections' warehouse types...")
        connections, conn_gap = connection_types(client)
    result["gaps"] += [g for g in (gap, conn_gap) if g]
    for line in [note] + result["gaps"]:
        if line:
            log(f"Note: {line}")
    scan = _Scan(client, base_url, kinds, parse_version(release),
                 Warehouses(client, connections, log), validate, assume_warehouse, log,
                 result)
    objects = _gather_guids(scan, guids) if guids else _gather_listed(scan)
    log(f"Scanning the formulas of {len(objects)} object(s)...")
    for obj in objects:
        _scan_object(scan, obj)
    for key in ("findings", "information_only", "not_checkable"):
        result[key].sort(key=_order)
    result["gaps"] += scan.registry.gaps
    result["notes"] += scan.registry.notes
    return result


# ---------------------------------------------------------------------------------
# Gathering the objects
# ---------------------------------------------------------------------------------

_LABEL = {"LOGICAL_TABLE": "Model, Worksheet and View", "ANSWER": "Answer",
          "LIVEBOARD": "Liveboard", "SET": "Set", None: "given"}


def _list(scan: _Scan, label: str, metadata: dict) -> List[dict]:
    scan.log(f"Listing {_LABEL[label]} objects...")
    rows, reason = list_objects(scan.client, metadata)
    if reason:
        scan.skip(label, None, None, f"the {_LABEL[label]} objects could not be listed "
                                     f"({reason}), so none of them was scanned")
    return rows


def _export(scan: _Scan, headers: List[dict], *, associated: bool,
            label: Optional[str]) -> List[Exported]:
    known = {h["guid"]: h for h in headers}
    if known:
        scan.log(f"Exporting {len(known)} {_LABEL[label]} object(s)...")
    got, failed = export_objects(scan.client, known, associated=associated, log=scan.log)
    for guid, reason in failed.items():
        _export_failed(scan, label, known[guid], reason)
    for obj in got:
        if obj.kind in LOGICAL_KINDS:
            scan.registry.add(obj.guid, obj.doc, obj.related, obj.errors)
    return got


def _export_failed(scan: _Scan, label: Optional[str], header: dict, reason: str) -> None:
    """A system object whose export fails goes to `system_unreadable`, whatever the
    reason; any other object's failure is skipped. A GUID given without a listing is
    looked up for its author and name; when the lookup fails, the failure is skipped."""
    if "author" not in header:
        header = object_header(scan.client, header["guid"]) or header
        label = label or header.get("type")
    guid, name = header["guid"], header.get("name")
    if header.get("author") == SYSTEM_AUTHOR:
        scan.result["system_unreadable"].append(
            {"kind": label, "guid": guid, "name": name, "reason": f"export failed: {reason}"})
        scan.log(f"System object {name or guid} cannot be exported ({reason}); listed "
                 "under system_unreadable")
        return
    scan.skip(label, guid, name, f"export failed: {reason}")


def _in_scope(scan: _Scan, objects: List[Exported], explicit: bool) -> List[Exported]:
    """The objects of a type asked for. Another type the scan reads is dropped when it was
    exported only to resolve warehouses, and listed in `skipped` when asked for by GUID."""
    out: List[Exported] = []
    for obj in objects:
        if obj.kind in scan.kinds:
            out.append(obj)
        elif obj.kind is None:
            scan.skip(None, obj.guid, obj.name, "its TML is not a type the scan reads "
                                                f"(top level: {sorted(map(str, obj.doc))})")
        elif explicit:
            scan.skip(obj.kind, obj.guid, obj.name, "it is not of a type asked for")
    return out


def _subtypes(kinds: Set[str]) -> List[str]:
    """LOGICAL_TABLE subtypes to list: Models and Worksheets are WORKSHEET (or
    PRIVATE_WORKSHEET), Views are AGGR_WORKSHEET; Sets may sit on any of them."""
    out = []
    if kinds & {"MODEL", "WORKSHEET", "SET"}:
        out += ["WORKSHEET", "PRIVATE_WORKSHEET"]
    if kinds & {"VIEW", "SET"}:
        out.append("AGGR_WORKSHEET")
    return out


def _gather_listed(scan: _Scan) -> List[Exported]:
    objects: List[Exported] = []
    logical: List[dict] = []
    if scan.kinds & (LOGICAL_KINDS | {"SET"}):
        logical = _list(scan, "LOGICAL_TABLE",
                        {"type": "LOGICAL_TABLE", "subtypes": _subtypes(scan.kinds)})
        for header in logical:
            scan.registry.add_name(header["guid"], header.get("name"))
        if scan.kinds & LOGICAL_KINDS:
            objects += _export(scan, logical, associated=True, label="LOGICAL_TABLE")
    for kind in ("ANSWER", "LIVEBOARD"):
        if kind in scan.kinds:
            objects += _export(scan, _list(scan, kind, {"type": kind}), associated=False,
                               label=kind)
    if "SET" in scan.kinds:
        objects += _sets(scan, logical, {o.guid for o in objects})
    return _in_scope(scan, objects, explicit=False)


def _gather_guids(scan: _Scan, guids: List[str]) -> List[Exported]:
    objects = _export(scan, [{"guid": g} for g in dict.fromkeys(guids)], associated=True,
                      label=None)
    if "SET" in scan.kinds:
        logical = [{"guid": o.guid, "name": o.name} for o in objects
                   if o.kind in LOGICAL_KINDS]
        objects += _sets(scan, logical, {o.guid for o in objects})
    return _in_scope(scan, objects, explicit=True)


def _sets(scan: _Scan, logical: List[dict], exported: Set[str]) -> List[Exported]:
    """The reusable Sets on each listed object, one cohort listing per object, timed.
    A refused listing on a system object the scan could not export is `system_unreadable`,
    on any other object it is skipped; either row is marked `set_listing`, since it names
    the object the Sets are on, not a Set. Not reading the Sets on a system object is an
    accepted cost, not a proof that none holds a format: system objects run on
    ThoughtSpot's own data, not on a BigQuery connection (module docstring)."""
    names: Dict[str, Optional[str]] = {}
    unreadable = {r["guid"] for r in scan.result["system_unreadable"]}
    for header in logical:
        guid, name = header["guid"], header.get("name")
        started = time.monotonic()
        found = discover_sets(scan.client, [{"guid": guid, "name": name or guid}])
        took = time.monotonic() - started
        if guid in found["incomplete"]:
            detail = "; ".join(n["detail"] for n in found["notes"]) or "the listing failed"
            reason = f"the Sets on this object could not be listed ({detail})"
            if guid in unreadable:
                scan.result["system_unreadable"].append(
                    {"kind": "SET", "guid": guid, "name": name, "reason": reason,
                     "set_listing": True})
                scan.log(f"Sets on system object {name or guid} cannot be listed ({detail}); "
                         "listed under system_unreadable")
            else:
                scan.skip("SET", guid, name, f"{reason}, so none of them was scanned",
                          set_listing=True)
            continue
        sets = found["sets"].get(guid, [])
        scan.log(f"Sets on {name or guid}: {len(sets)} ({took:.1f}s)")
        for s in sets:
            scan.set_models.setdefault(s["guid"], (guid, name))
            names.setdefault(s["guid"], s.get("name"))
    todo = [{"guid": g, "name": n} for g, n in names.items() if g not in exported]
    return _export(scan, todo, associated=False, label="SET")


# ---------------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------------

def _set_model(scan: _Scan, obj: Exported) -> Tuple[Optional[str], Optional[str]]:
    """(GUID, name) of the Model a Set sits on: where it was found, else its `tables[]`."""
    if obj.guid in scan.set_models:
        return scan.set_models[obj.guid]
    ref = next((r for r in source_model_refs(obj.doc) if r.get("fqn")), None)
    return (ref["fqn"], ref.get("name")) if ref else (None, None)


def _object_entry(scan: _Scan, obj: Exported) -> dict:
    entry = {"kind": obj.kind, "name": obj.name, "url": None, "tml_path": None,
             "diff_path": None, "validation": None, "rewrite_error": None}
    if obj.kind == "SET":
        entry["model_guid"], entry["model_name"] = _set_model(scan, obj)
        entry["url"] = object_url(scan.base_url, "MODEL", entry["model_guid"])
    else:
        entry["url"] = object_url(scan.base_url, obj.kind, obj.guid)
    return entry


def _warehouses(scan: _Scan, obj: Exported, site: FormulaSite, refs: List[dict]) -> Behind:
    if scan.assume:
        return [scan.assume], True
    if obj.kind in LOGICAL_KINDS:
        return scan.registry.of_object(obj.guid)
    if obj.kind == "SET" and obj.guid in scan.set_models:
        return scan.registry.of_object(scan.set_models[obj.guid][0])
    mine = [r for r in refs if r.get("viz_id") == site.viz_id] or refs
    return scan.registry.of_refs(mine)


def _row(obj: Exported, entry: dict, site: FormulaSite, call: FormatCall) -> dict:
    url = entry["url"]
    if url and site.viz_guid and _GUID.match(site.viz_guid):
        url = f"{url}/{site.viz_guid}"
    return {"kind": obj.kind, "guid": obj.guid, "name": obj.name, "url": url,
            "formula_id": site.formula_id, "formula_name": site.name, "viz_id": site.viz_id,
            "viz_name": site.viz_name, "cohort_name": site.cohort_name, "expr": site.expr,
            "func": call.func, "format": call.fmt, "warehouses": [],
            "warehouses_complete": None, "rating": None, "status": None,
            "replacement": None}


def _classify(scan: _Scan, row: dict, call: FormatCall) -> Optional[_Swap]:
    """File the row in its list; the format literal swap a replaceable finding needs.
    Warehouses read only in part rate as BigQuery when one read is, else as unknown."""
    result = scan.result
    if call.fmt is None:
        row["format"] = call.arg_text.strip()
        result["not_checkable"].append(row)
        return None
    known = row["warehouses"]
    rated = known if row["warehouses_complete"] or is_bigquery(known) else []
    row["rating"] = rate(call.func, rated, scan.version, call.fmt)
    if not is_bigquery(rated):
        result["information_only"].append(row)
        return None
    row["replacement"], row["status"] = propose(call.fmt)
    result["findings"].append(row)
    if row["replacement"] is None:
        return None
    literal = ts_string_literal(row["replacement"])
    return None if literal == call.literal else (call.start, call.end, literal)


def _scan_object(scan: _Scan, obj: Exported) -> None:
    scanned = scan.result["scanned"]
    scanned[obj.kind] = scanned.get(obj.kind, 0) + 1
    entry = _object_entry(scan, obj)
    refs = source_model_refs(obj.doc)
    swaps: List[Tuple[FormulaSite, List[_Swap]]] = []
    for site in formula_sites(obj.doc):
        site_swaps: List[_Swap] = []
        for call in find_format_calls(site.expr):
            if call.fmt is not None and not needs_attention(call.fmt):
                continue
            row = _row(obj, entry, site, call)
            row["warehouses"], row["warehouses_complete"] = _warehouses(scan, obj, site, refs)
            scan.result["objects"][obj.guid] = entry
            swap = _classify(scan, row, call)
            if swap:
                site_swaps.append(swap)
        if site_swaps:
            swaps.append((site, site_swaps))
    if obj.kind == "SET":       # read by now, unless every warehouse was assumed
        entry["model_kind"] = scan.registry.kind_of(entry["model_guid"])
    if swaps:
        _correct(scan, obj, entry, swaps)


def _order(row: dict) -> tuple:
    """Worst rating first, then fixable before review-by-hand, then object; formulas of
    one object stay in document order (the sort is stable)."""
    rating = row.get("rating")
    return (RATING_ORDER.index(rating) if rating in RATING_ORDER else len(RATING_ORDER),
            row.get("status") == "review-by-hand", _KIND_ORDER.get(row["kind"], len(KINDS)),
            str(row.get("name") or "").casefold(), row["guid"])


# ---------------------------------------------------------------------------------
# Corrected TML
# ---------------------------------------------------------------------------------

def _correct(scan: _Scan, obj: Exported, entry: dict,
             swaps: List[Tuple[FormulaSite, List[_Swap]]]) -> None:
    """The exported text with each swap made, its diff, and its VALIDATE_ONLY check; a
    refusal is the object's `rewrite_error`, and no file is written for it."""
    edits: List[Edit] = []
    for site, site_swaps in swaps:
        try:
            new_expr = replace_format_literals(site.expr, site_swaps)
        except ValueError as exc:
            entry["rewrite_error"] = f"formula {site.name!r}: {exc}"
            break
        edits.append(Edit(site.formula_id, site.viz_id, site.cohort_name, site.expr,
                          new_expr))
    else:
        new_text, entry["rewrite_error"] = apply_edits(obj.text, edits)
        if new_text is not None:
            _keep(scan, obj, entry, new_text)
            return
    scan.log(f"No corrected TML for {obj.kind} {obj.name}: {entry['rewrite_error']}")


def _keep(scan: _Scan, obj: Exported, entry: dict, new_text: str) -> None:
    stem = f"tml/{obj.kind.lower()}-{safe_name(obj.guid, max_chars=64)}"
    entry["tml_path"], entry["diff_path"] = f"{stem}.tml", f"{stem}.diff"
    scan.result["corrected_tml"][obj.guid] = {
        "tml": new_text, "diff": unified_diff(obj.text, new_text, f"{stem}.tml")}
    if not scan.validate:
        return
    scan.log(f"Validating the corrected TML of {obj.kind} {obj.name} (VALIDATE_ONLY)...")
    try:
        error = Validator(scan.client).validate_only_text(new_text)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 — reported on the object
        raise_if_auth_failure(exc)          # unless authentication failed: that stops
        error = f"validation could not run: {type(exc).__name__}: {exc}"
    entry["validation"] = "ok" if error is None else error


# ---------------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------------

def check_out_dir(out_dir: Path) -> Optional[str]:
    """Why `out_dir` is refused, or None: inside a git working tree of this repo (the
    output holds names, links and TML from a cluster, and this repo is public), or a
    path that exists and is not a directory."""
    try:
        target = Path(out_dir).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        return f"{out_dir} cannot be resolved: {exc}"
    if target.exists() and not target.is_dir():
        return f"{target} exists and is not a directory"
    for parent in (target, *target.parents):
        if (parent / ".git").exists() and (parent / _REPO_MARKER).is_dir():
            return (f"{target} is inside {parent}, a working tree of this public repo; the "
                    "scan writes names, links and TML from the cluster, so choose a "
                    "directory outside it")
    return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:   # bytes as exported
        fh.write(text)


def _remove_previous_tml(out_dir: Path) -> None:
    """Delete the corrected TML and diffs the last run's `findings.json` lists, so a
    rerun never leaves a stale file beside a report that no longer names it."""
    try:
        objects = json.loads((out_dir / "findings.json").read_text(encoding="utf-8"))["objects"]
        entries = list(objects.values())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    tml_dir = (out_dir / "tml").resolve()
    for entry in entries:
        for key in ("tml_path", "diff_path"):
            rel = entry.get(key) if isinstance(entry, dict) else None
            path = (out_dir / rel).resolve() if isinstance(rel, str) else None
            if path is not None and path.parent == tml_dir and path.is_file():
                path.unlink()


def summarize(result: dict, out_dir: Path) -> dict:
    """The stdout summary of a scan written to `out_dir`."""
    findings, objects = result["findings"], list(result["objects"].values())
    by_rating = {rating: 0 for rating in RATING_ORDER}
    by_kind = {kind: sum(f["kind"] == kind for f in findings) for kind in KINDS}
    by_kind = {kind: n for kind, n in by_kind.items() if n}
    for f in findings:
        by_rating[f["rating"]] = by_rating.get(f["rating"], 0) + 1
    return {
        "cluster_version": result["cluster_version"], "version_note": result["version_note"],
        "org": result.get("org"), "assumed_warehouse": result.get("assumed_warehouse"),
        "scope": result.get("scope"),
        "notes": result.get("notes", []), "gaps": result.get("gaps", []),
        "complete": gap_count(result) == 0, "unknown_warehouse": unknown_warehouse(result),
        "total": len(findings), "by_rating": by_rating, "by_kind": by_kind,
        "review_by_hand": sum(f["status"] == "review-by-hand" for f in findings),
        "information_only": len(result["information_only"]),
        "not_checkable": len(result["not_checkable"]), "skipped": len(result["skipped"]),
        "system_unreadable": len(result.get("system_unreadable") or []),
        "scanned": result.get("scanned", {}),
        "corrected_tml": sum(bool(o.get("tml_path")) for o in objects),
        "rewrite_errors": sum(bool(o.get("rewrite_error")) for o in objects),
        "validation_failures": sum(o.get("validation") not in (None, "ok") for o in objects),
        "out": str(out_dir),
    }


def write_outputs(result: dict, out_dir: Path) -> dict:
    """Write `findings.json`, `report.md` and each corrected `tml/<kind>-<guid>.tml` with
    its `.diff` to `out_dir`, and return the summary. Raises ValueError for an output
    directory `check_out_dir` refuses (OutDirRefused)."""
    reason = check_out_dir(out_dir)
    if reason:
        raise OutDirRefused(reason)
    out_dir = Path(out_dir).expanduser()
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _remove_previous_tml(out_dir)
    public = {k: v for k, v in result.items() if k != "corrected_tml"}
    corrected = result.get("corrected_tml") or {}
    for guid, entry in public["objects"].items():
        if entry.get("tml_path") and guid in corrected:
            _write(out_dir / entry["tml_path"], corrected[guid]["tml"])
            _write(out_dir / entry["diff_path"], corrected[guid]["diff"])
    _write(out_dir / "findings.json", json.dumps(public, indent=2, ensure_ascii=False) + "\n")
    _write(out_dir / "report.md", render_report(public))
    return summarize(public, out_dir)
