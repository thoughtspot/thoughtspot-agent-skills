"""ts_cli.report — public entry points.

build_report(source_ref) → single-source report dict (schema_version 1.0)
build_reports([refs])    → multi-source wrapper {"reports": [...]}
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional, Tuple

from ts_cli.client import ThoughtSpotClient, resolve_profile
from .schema import (
    Report, CoverageEntry, Classification, RiskTag, SCHEMA_VERSION,
)
from .resolver import resolve_source, SourceUnresolvedError, SourceAmbiguousError
from .reads import EXPORT_PATH, answer_list, is_alias_info, partial_hits, read_export
from .walker import (
    _PROBE_ERRORS, WalkRecord, _probe_error_text, walk_dependents_recursive, row_to_entry,
)
from .classifier import (
    aggregate_classification, AggregateInputs, build_matched_columns_map,
    classify_dependent, DependentSignals, dependents_gaps, finding_tags, hop_gap,
    left_at_depth, missing_content, name_objects, unchecked_rows,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _tag_hits(hits: List[dict], object_guid: Optional[str]) -> List[dict]:
    """Attach the owning TML document's GUID to each probe hit.

    The per-identifier `putVariableValues`-style doc-header GUID (confirmed by the
    exportMetadataTML spec: "including the GUID of each object within the headers")
    lets `build_matched_columns_map` attribute a hit back to the specific dependent
    that referenced the column, instead of only an aggregate count. Mutates and
    returns `hits` in place — safe because each hit list is freshly built by the
    tml_probes call immediately before this is applied.
    """
    for hit in hits:
        hit["object_guid"] = object_guid
    return hits


def _probe_reason(checked: bool, deep_active: bool) -> Optional[str]:
    """Reason string for a deep-probe-derived coverage row that isn't checked.

    Two distinct causes collapse into one row-level flag (`checked=False`) but need
    different explanations: the probe never ran at all for non-column sources
    (`deep_active=False`), vs. the probe ran but raised (`deep_active=True` — the
    detail then lives in the report's `warnings` list, not repeated per-row).
    """
    if checked:
        return None
    if not deep_active:
        return "deep probes only populate for column sources in v1"
    return "TML probe failed — see warnings"


def _dependent_type_counts(dependents: list) -> dict:
    """Count dependents by type once, for the static (always-checked) coverage rows."""
    counts: dict = {}
    for d in dependents:
        counts[d.type] = counts.get(d.type, 0) + 1
    return counts


def _static_coverage_rows(dependents: list) -> List[CoverageEntry]:
    """Coverage rows with no probe dependency — always checked=True."""
    counts = _dependent_type_counts(dependents)
    return [
        CoverageEntry(type="Models / Views / Tables", checked=True, found=counts.get("LOGICAL_TABLE", 0)),
        CoverageEntry(type="Answers", checked=True, found=counts.get("ANSWER", 0)),
        CoverageEntry(type="Liveboards", checked=True, found=counts.get("LIVEBOARD", 0)),
        CoverageEntry(type="Sets / Cohorts", checked=True, found=counts.get("SET", 0)),
        CoverageEntry(type="Spotter feedback", checked=True, found=counts.get("FEEDBACK", 0)),
    ]


def _deep_probe_coverage_rows(
    *,
    rls_hits: list,
    alert_hits: list,
    alias_hits: list,
    join_hits: list,
    ai_hits: list,
    deep_active: bool,
    primary_probe_ok: bool,
    monitor_probe_ok: bool,
    models_ok: bool,
    alias_ok: bool,
) -> List[CoverageEntry]:
    """Coverage rows fed by the two deep-probe families.

    RLS rules / Joins / Spotter AI surface area / Column alias TML all come from the
    "primary" TML export/parse; Monitor alerts comes from the separate Liveboard TML
    export. A row is only checked=True when BOTH deep_active (the probe applies to
    this source type) AND its backing probe's success flag are true. `models_ok` and
    `alias_ok` are the parts of the primary export that can fail on their own.
    """
    primary_checked = deep_active and primary_probe_ok
    models_checked = primary_checked and models_ok
    alias_checked = models_checked and alias_ok
    alerts_checked = deep_active and monitor_probe_ok
    return [
        CoverageEntry(type="RLS rules", checked=primary_checked, found=len(rls_hits),
                      reason=_probe_reason(primary_checked, deep_active)),
        CoverageEntry(type="Monitor alerts", checked=alerts_checked, found=len(alert_hits),
                      reason=_probe_reason(alerts_checked, deep_active)),
        CoverageEntry(type="Column alias TML", checked=alias_checked, found=len(alias_hits),
                      reason=_probe_reason(alias_checked, deep_active)),
        CoverageEntry(type="Joins", checked=models_checked, found=len(join_hits),
                      reason=_probe_reason(models_checked, deep_active)),
        CoverageEntry(type="Spotter AI surface area", checked=models_checked, found=len(ai_hits),
                      reason=_probe_reason(models_checked, deep_active)),
    ]


def _probe_failure_warnings(
    *,
    deep_active: bool,
    primary_probe_ok: bool,
    monitor_probe_ok: bool,
    primary_probe_error: Optional[str],
    monitor_probe_error: Optional[str],
) -> List[str]:
    """Human-readable warnings for each deep-probe family that raised.

    This is the fix for the "probe failure reads as verified absence" defect: a deep
    probe exception must not leave its coverage row(s) silently reporting
    `checked=True, found=0` (which ts-dependency-manager reads as "verified: no
    RLS/alert usage" and uses to green-light destructive removals).
    """
    warnings: List[str] = []
    if deep_active and not primary_probe_ok:
        detail = f": {primary_probe_error}" if primary_probe_error else ""
        warnings.append(
            f"TML probe failed{detail}. Coverage rows for RLS rules, Joins, "
            "Spotter AI surface area, Column alias TML, Formula / template variables "
            "and Business terms / AI memory are UNVERIFIED "
            "(checked=False) — found=0 does NOT mean no usage was found, it means "
            "the probe could not run."
        )
    if deep_active and not monitor_probe_ok:
        detail = f": {monitor_probe_error}" if monitor_probe_error else ""
        warnings.append(
            f"Monitor-alert TML probe failed{detail}. The 'Monitor alerts' coverage "
            "row is UNVERIFIED (checked=False) — found=0 does NOT mean no alerts "
            "were found, it means the probe could not run."
        )
    return warnings


def build_coverage(
    dependents: list,
    *,
    rls_hits: list,
    alert_hits: list,
    alias_hits: list,
    join_hits: list,
    ai_hits: list,
    deep_active: bool,
    primary_probe_ok: bool,
    monitor_probe_ok: bool,
    primary_probe_error: Optional[str] = None,
    monitor_probe_error: Optional[str] = None,
    models_ok: bool = True,
    alias_ok: bool = True,
) -> Tuple[List[CoverageEntry], List[str]]:
    """Build coverage rows + warnings from probe results and per-probe success flags.

    Pure function — no I/O, no network. See _deep_probe_coverage_rows and
    _probe_failure_warnings for the two probe families (primary TML export vs. the
    separate Monitor-alerts Liveboard export) and how a failure of either propagates.
    """
    warnings = _probe_failure_warnings(
        deep_active=deep_active,
        primary_probe_ok=primary_probe_ok,
        monitor_probe_ok=monitor_probe_ok,
        primary_probe_error=primary_probe_error,
        monitor_probe_error=monitor_probe_error,
    )

    coverage = _static_coverage_rows(dependents)
    coverage.extend(_deep_probe_coverage_rows(
        rls_hits=rls_hits,
        alert_hits=alert_hits,
        alias_hits=alias_hits,
        join_hits=join_hits,
        ai_hits=ai_hits,
        deep_active=deep_active,
        primary_probe_ok=primary_probe_ok,
        monitor_probe_ok=monitor_probe_ok,
        models_ok=models_ok,
        alias_ok=alias_ok,
    ))
    coverage.append(CoverageEntry(type="Column-level sharing (ACLs)", checked=False, found=0,
                                   informational=True, reason="not implemented in v1"))

    return coverage, warnings


def build_extended_coverage(*, deep_active: bool, probes: dict) -> Tuple[List[CoverageEntry], List[str]]:
    """Coverage rows + warnings for the impact_probes.py probe family.

    `probes` maps a coverage-row type name to a dict with keys `hits` (list),
    `ok` (bool, default True), `error` (str, optional), and `informational`
    (bool, default False). Pure function — no I/O.

    Kept separate from build_coverage() (rather than growing that function's
    signature further) so the original probe family's tests are untouched.
    """
    coverage: List[CoverageEntry] = []
    warnings: List[str] = []
    for type_name, result in probes.items():
        hits = result.get("hits", [])
        ok = result.get("ok", True)
        error = result.get("error")
        checked = deep_active and ok
        reason = None
        if not checked:
            reason = "deep probes only populate for column sources in v1" if not deep_active else \
                "probe failed — see warnings"
        coverage.append(CoverageEntry(
            type=type_name, checked=checked, found=len(hits),
            informational=result.get("informational", False), reason=reason,
        ))
        # skip_warning: this row shares its ok/error flag with a probe family
        # that already emits its own warning elsewhere (e.g. "Model-level
        # filters" and "Formula references" ride the same primary-TML-export
        # probe as the RLS/Joins/AI-surface rows in build_coverage) — without
        # this, one underlying failure would be reported twice.
        if deep_active and not ok and not result.get("skip_warning", False):
            detail = f": {error}" if error else ""
            warnings.append(
                f"{type_name} probe failed{detail}. This coverage row is UNVERIFIED "
                f"(checked=False) — found=0 does NOT mean nothing was found, it means "
                f"the probe could not run."
            )
    return coverage, warnings


class _ProbeState:
    """Mutable accumulator for every probe family's hits + success flags.

    Threaded through the build_report phase functions below rather than
    passed/returned as a growing tuple. Internal to this module — not part of
    the public Report schema.
    """
    def __init__(self):
        self.rls_hits: list = []
        self.csr_hits: list = []
        self.alias_hits: list = []
        self.alert_hits: list = []
        self.join_hits: list = []
        self.ai_hits: list = []
        self.formula_hits: list = []
        self.model_filter_hits: list = []
        self.variable_hits: list = []
        self.memory_hits: list = []
        self.sql_view_hits: list = []
        self.action_hits: list = []
        self.schedule_hits: list = []
        # Cascade hops discovered mid-report (formula columns, SQL views) —
        # merged into `dependents` once all cascade sources have run.
        self.extra_dependent_rows: list = []
        # One line per cascade hop that failed — surfaced in `warnings`.
        self.walk_warnings: list = []
        # (doc_guid, parsed_model_dict) for every MODEL-type doc seen in the
        # primary export — consumed by the per-model impact_probes phase.
        self.model_docs: list = []

        # Per-probe success — a failed probe must not read as "verified: no
        # usage found" (2026-07 audit finding this module's docstrings cite).
        self.primary_probe_ok = True
        self.primary_probe_error: Optional[str] = None
        # Parts of the primary export that can fail on their own inside an HTTP 200: the
        # source's Table (RLS), the Models and Views (GUID -> why), and an alias document.
        self.rls_error: Optional[str] = None
        self.unread_models: dict = {}
        self.alias_errors: list = []
        self.monitor_probe_ok = True
        self.monitor_probe_error: Optional[str] = None
        self.csr_probe_ok = True
        self.csr_probe_error: Optional[str] = None
        self.variables_probe_ok = True
        self.variables_probe_error: Optional[str] = None
        self.memory_probe_ok = True
        self.memory_probe_error: Optional[str] = None
        self.sql_view_probe_ok = True
        self.sql_view_probe_error: Optional[str] = None
        self.actions_probe_ok = True
        self.actions_probe_error: Optional[str] = None
        self.schedules_probe_ok = True
        self.schedules_probe_error: Optional[str] = None
        # Formula-column cascade: dependents of model formulas that reference the
        # column. Not ok when any formula's column lookup errored OR came back
        # empty — either way that formula's Answers/Liveboards were never walked
        # (PR #506 review, 2026-10-08).
        self.formula_cascade_rows: list = []
        self.formula_cascade_ok = True
        self.formula_cascade_error: Optional[str] = None
        # Where the dependents walk is incomplete, and the Liveboards refused as non-existent.
        self.walk = WalkRecord()
        self.gone: set = set()
        self.alerts_asked: set = set()


_TABLE_SUBTYPE = "ONE_TO_ONE_LOGICAL"


def _security_scope(source) -> dict:
    """Where this source's RLS rules and column security rules live, if anywhere checkable.

    Both are defined on a TABLE: RLS in the table TML's `rls_rules`, CSR in its
    `column_security_rules` document. Returns {"kind", "table_guid", "export",
    "reason"}:
      - "column": a column on a table — check the table's rules for that column
      - "table":  a whole table — every rule on it goes with it
      - "unsupported": no table to check (a Model, a Model's column, or a column
        whose owner did not resolve); `reason` says why, and both rows report
        unchecked
    `export` is the {identifier, type} the primary TML export asks for. The export
    API rejects LOGICAL_COLUMN (HTTP 400, live-verified 2026-10-02), so a column
    source exports its owning object, never itself.
    """
    if source.type == "LOGICAL_COLUMN":
        parent = source.parent
        if not parent:
            return {"kind": "unsupported", "table_guid": None, "export": None,
                    "reason": "the column's owning table could not be resolved"}
        export = {"identifier": parent["guid"], "type": "LOGICAL_TABLE"}
        if parent.get("subtype") == _TABLE_SUBTYPE:
            return {"kind": "column", "table_guid": parent["guid"], "export": export, "reason": None}
        return {"kind": "unsupported", "table_guid": None, "export": export,
                "reason": (f"the column belongs to {parent.get('name')!r} "
                           f"({parent.get('subtype') or 'unknown type'}), not a table; RLS and CSR are "
                           "defined on its base tables — run the report on the base table's column")}
    export = {"identifier": source.guid, "type": source.type}
    if source.type == "LOGICAL_TABLE" and source.subtype == _TABLE_SUBTYPE:
        return {"kind": "table", "table_guid": source.guid, "export": export, "reason": None}
    return {"kind": "unsupported", "table_guid": None, "export": export,
            "reason": (f"{source.name!r} is a {source.subtype or source.type}, not a table; RLS and CSR "
                       "are defined on its base tables — review their rules before removing it")}


def _export_targets(scope: dict, dependents: list) -> List[dict]:
    """The scope's object plus every LOGICAL_TABLE dependent (the Models/Views built
    on it). export_associated pulls in what an object is built FROM, never what is
    built on it, so without the dependents a table column's export holds no Model
    doc and the join / AI-surface / formula / model-filter rows would read
    "checked, none found" from a document set that could not contain a hit."""
    targets = [scope["export"]]
    seen = {scope["export"]["identifier"]}
    for dep in dependents:
        if dep.type == "LOGICAL_TABLE" and dep.guid not in seen:
            seen.add(dep.guid)
            targets.append({"identifier": dep.guid, "type": "LOGICAL_TABLE"})
    return targets


def _probe_primary_doc(state, scope, info, parsed, target_cols, physical_column) -> None:
    from . import tml_probes

    doc_guid = info["id"]
    info_type = (info.get("type") or "").upper()
    if is_alias_info(info):
        state.alias_hits.extend(_tag_hits(
            tml_probes.find_alias_column_uses(parsed, target_cols), doc_guid))
    # RLS only from the scope's own table: the dependents' associated docs
    # bring other base tables, where a same-named column is a different column.
    if doc_guid == scope["table_guid"] and isinstance(parsed.get("table"), dict):
        rls = (tml_probes.list_rls_rules(parsed) if scope["kind"] == "table"
               else tml_probes.find_rls_column_uses(parsed, target_cols))
        state.rls_hits.extend(_tag_hits(rls, doc_guid))
    if info_type in ("MODEL", "LOGICAL_MODEL", "WORKSHEET") or "model" in parsed:
        state.join_hits.extend(_tag_hits(
            tml_probes.find_join_column_uses(parsed, target_cols), doc_guid))
        state.ai_hits.extend(_tag_hits(
            tml_probes.find_ai_surface_uses(parsed, target_cols), doc_guid))
        if physical_column:
            state.formula_hits.extend(_tag_hits(
                tml_probes.find_formula_column_uses(parsed, physical_column), doc_guid))
            state.model_filter_hits.extend(_tag_hits(
                tml_probes.find_model_filter_column_uses(parsed, target_cols), doc_guid))
            state.model_docs.append((doc_guid, parsed))


def _run_primary_probes(state, client, scope, dependents, target_cols, physical_column) -> None:
    """Primary TML export: RLS, alias, join, AI-surface, formula, model-filter —
    one export call over _export_targets() covers all six."""
    if scope["export"] is None:
        state.primary_probe_ok = False
        state.primary_probe_error = scope["reason"]
        return
    targets = _export_targets(scope, dependents)
    try:
        read = read_export(answer_list(client.post(EXPORT_PATH, json={
            "metadata": targets,
            "export_associated": True,
            "export_fqn": True,
            "edoc_format": "YAML",
            "export_options": {"export_with_column_aliases": True},
        })))
        unread = read.unread(t["identifier"] for t in targets)
        table, why = scope["table_guid"], unread.pop(scope["table_guid"], None)
        if table and not any(info["id"] == table and isinstance(doc.get("table"), dict)
                             for info, doc in read.documents):
            state.rls_error = why or "its TML holds no Table"
        if unread:      # no error text on the rows: `_export_warnings` names the objects once
            state.unread_models = unread
            state.variables_probe_ok = state.memory_probe_ok = state.formula_cascade_ok = False
            state.formula_cascade_error = "Models or Views could not be read — see warnings"
        state.alias_errors = [why for info, why in read.failed if is_alias_info(info)]
        for info, parsed in read.documents:
            _probe_primary_doc(state, scope, info, parsed, target_cols, physical_column)
    except _PROBE_ERRORS as exc:
        state.primary_probe_ok = False
        state.primary_probe_error = _probe_error_text(exc)


def _run_monitor_alert_probe(state, client, dependents, target_cols) -> None:
    """Monitor alerts: export the TML of each Liveboard dependent not asked for yet. Runs again
    after the cascades, which find more Liveboards."""
    from . import impact_probes, tml_probes

    names = {dep.guid: dep.name for dep in dependents
             if dep.type == "LIVEBOARD" and dep.guid not in state.alerts_asked}
    if not names or not target_cols:
        return
    state.alerts_asked.update(names)
    try:
        read = impact_probes.fetch_alert_documents(client, list(names), state.walk.unread)
        state.gone |= read.gone
        for info, parsed in read.documents:
            state.alert_hits.extend(_tag_hits(
                tml_probes.find_alert_column_uses(parsed, target_cols), info["id"]))
        problems = _each_with_reason(read.unread, names) + read.failed
    except _PROBE_ERRORS as exc:
        problems = [_probe_error_text(exc)]
    if problems:
        state.monitor_probe_ok = False
        state.monitor_probe_error = "; ".join(filter(None, [state.monitor_probe_error] + problems))


def _each_with_reason(unread: dict, names: dict) -> List[str]:
    return [f"{name_objects([guid], names)}: {why}" for guid, why in sorted(unread.items())]


def _run_per_model_probes(state, client, target_cols, physical_column) -> None:
    """Formula/template variables + business terms/AI memory + formula cascade.

    One model at a time, in the same order model_docs was populated — deferred
    to its own phase (after the monitor-alerts export) so call ordering stays
    predictable regardless of how many associated models a source has.
    """
    from . import tml_probes, impact_probes

    if not state.primary_probe_ok:
        # model_docs is filled only by a successful primary export, so these
        # probes have nothing to run on. Without this they kept their default
        # ok=True and reported "checked, found 0" without a request (PR #506
        # review, blocker 6).
        reason = "skipped — the primary TML export failed, so no Model was loaded to check"
        state.variables_probe_ok, state.variables_probe_error = False, reason
        state.memory_probe_ok, state.memory_probe_error = False, reason
        state.formula_cascade_ok, state.formula_cascade_error = False, reason
        return

    for doc_guid, parsed_model in state.model_docs:
        if not doc_guid:
            continue
        try:
            state.variable_hits.extend(
                impact_probes.fetch_formula_variables(client, doc_guid, target_cols))
        except _PROBE_ERRORS as exc:
            state.variables_probe_ok = False
            state.variables_probe_error = _probe_error_text(exc)
        try:
            state.memory_hits.extend(
                impact_probes.fetch_business_terms_and_ai_memory(client, doc_guid, target_cols))
        except _PROBE_ERRORS as exc:
            state.memory_hits.extend(partial_hits(exc))
            state.memory_probe_ok = False
            state.memory_probe_error = _probe_error_text(exc)
        # Cascade (column_impact.py Pass 3): a formula referencing the dropped
        # physical column is itself a column other Answers/Liveboards may
        # query directly — walk its own dependents too.
        for f in tml_probes.find_formula_column_uses(parsed_model, physical_column):
            _walk_formula_column(state, client, impact_probes, f["name"], doc_guid, parsed_model)


def _walk_formula_column(state, client, impact_probes, fname, doc_guid, parsed_model) -> None:
    """Cascade hop for one formula column: find its GUID on the Model, walk its
    dependents. A lookup that errors OR finds nothing leaves that formula's
    Answers/Liveboards unwalked, and an incomplete answer leaves some out, so each warns and mark the "Formula column
    dependents" row unchecked. The empty case used to skip silently, reading as
    "nothing depends on this" (PR #506 review, 2026-10-08; blocker 6's class)."""
    owner = (parsed_model.get("model") or {}).get("name") if isinstance(parsed_model, dict) else None
    owner_label = f"Model {owner!r} ({doc_guid})" if owner else f"Model {doc_guid}"
    walked, missing = "walked", "are"
    try:
        fguid = impact_probes.find_column_guid_by_name(client, fname, doc_guid)
        if not fguid:
            problem = "no column of that name was found on the Model by metadata search"
        else:
            record = WalkRecord()
            rows = impact_probes.walk_one_hop(client, fguid, "LOGICAL_COLUMN", 2, record)
            state.formula_cascade_rows.extend(rows)
            state.extra_dependent_rows.extend(rows)
            problem = hop_gap(record)
            if not problem:
                return
            walked, missing = "walked in full", "may be"
    except _PROBE_ERRORS as exc:
        problem = _probe_error_text(exc)
    state.formula_cascade_ok = False
    state.formula_cascade_error = "see warnings"
    state.walk_warnings.append(
        f"Dependents of formula column {fname!r} on {owner_label} could NOT be {walked} "
        f"({problem}). Answers and Liveboards that use this formula {missing} missing from the "
        "dependents list; the 'Formula column dependents' row is UNVERIFIED (checked=False).")


def _run_csr_probe(state, client, scope, physical_column) -> None:
    """Column security rules on the scope's table: the rules covering the source
    column, or every rule when the source is the whole table."""
    if scope["kind"] == "unsupported":
        state.csr_probe_ok = False
        state.csr_probe_error = scope["reason"]
        return
    from . import impact_probes
    try:
        state.csr_hits = impact_probes.fetch_column_security_rules(
            client, scope["table_guid"], physical_column if scope["kind"] == "column" else None)
    except _PROBE_ERRORS as exc:
        state.csr_probe_ok = False
        state.csr_probe_error = _probe_error_text(exc)


def _run_sql_view_probe(state, client, deep_active, physical_column) -> None:
    """SQL views — org-wide text scan (most expensive probe here, see
    impact_probes.fetch_sql_view_hits docstring) + their downstream dependents."""
    if not deep_active:
        return
    from . import impact_probes
    try:
        state.sql_view_hits = impact_probes.fetch_sql_view_hits(client, physical_column)
    except _PROBE_ERRORS as exc:
        state.sql_view_hits = partial_hits(exc)
        state.sql_view_probe_ok = False
        state.sql_view_probe_error = _probe_error_text(exc)
    for view in state.sql_view_hits:
        if view.get("guid"):        # without one, the scan already counts the view as unread
            _walk_sql_view(state, client, impact_probes, view)


def _walk_sql_view(state, client, impact_probes, view) -> None:
    record = WalkRecord()
    try:
        state.extra_dependent_rows.extend(
            impact_probes.walk_one_hop(client, view["guid"], "LOGICAL_TABLE", 1, record))
        problem = hop_gap(record)
    except _PROBE_ERRORS as exc:
        problem = _probe_error_text(exc)
    if problem:
        state.walk_warnings.append(
            f"Dependents of SQL view {view.get('name') or view['guid']!r} could not be walked in full "
            f"({problem}); the dependents list may be incomplete.")


def _merge_cascade_rows(dependents: list, state, with_deep: bool, physical_column) -> None:
    """Merge formula-column + SQL-view downstream dependents into `dependents`,
    deduped by GUID, before anything counts or classifies dependents."""
    seen_guids = {d.guid for d in dependents}
    for row in state.extra_dependent_rows:
        if row.get("guid") in seen_guids:
            continue
        seen_guids.add(row["guid"])
        entry = row_to_entry(row)
        entry.matched_columns = [physical_column] if with_deep and physical_column else []
        dependents.append(entry)


def _run_custom_actions_and_schedules(state, client, dependents) -> None:
    """Custom actions + scheduled reports — computed from the final dependents list."""
    from . import impact_probes
    try:
        state.action_hits = impact_probes.fetch_custom_actions_for_guids(
            client, [d.guid for d in dependents])
    except _PROBE_ERRORS as exc:
        state.actions_probe_ok = False
        state.actions_probe_error = _probe_error_text(exc)
    try:
        state.schedule_hits = impact_probes.fetch_scheduled_reports(
            client, [d.guid for d in dependents if d.type == "LIVEBOARD" and d.guid not in state.gone],
            state.walk.unread, state.gone)
    except _PROBE_ERRORS as exc:
        state.schedule_hits = partial_hits(exc)
        state.schedules_probe_ok = False
        state.schedules_probe_error = _probe_error_text(exc)


def _security_coverage(coverage: List[CoverageEntry], scope: dict, state, with_deep: bool):
    """Set the RLS row and add the CSR row from the scope's checks; return
    (csr_row, warnings, unverified) where `unverified` lists every security row
    that did not run, for the aggregate verdict.

    Decided here rather than by `deep_active`, because the security checks have
    their own reach: a whole-table source IS checkable (every rule on the table
    goes with it), while a Model or a Model's column is not (its rules live on
    base tables). An unchecked row must never count toward SAFE.
    """
    warnings: List[str] = []
    unverified: List[str] = []

    def reason_for(ok: bool) -> Optional[str]:
        if not with_deep:
            return "security probes skipped (--fast)"
        if scope["kind"] == "unsupported":
            return scope["reason"]
        return None if ok else "probe failed — see warnings"

    rls_row = next(c for c in coverage if c.type == "RLS rules")
    rls_reason = reason_for(state.primary_probe_ok and not state.rls_error)
    rls_row.checked, rls_row.found, rls_row.reason = rls_reason is None, len(state.rls_hits), rls_reason

    csr_reason = reason_for(state.csr_probe_ok)
    csr_row = CoverageEntry(type="Column security rules (CSR)", checked=csr_reason is None,
                            found=len(state.csr_hits), reason=csr_reason)

    for row in (rls_row, csr_row):
        if not row.checked:
            unverified.append(f"{row.type}: {row.reason}")
    if with_deep and scope["kind"] == "unsupported":
        warnings.append(f"RLS rules and column security rules were NOT checked: {scope['reason']}. "
                        "The report cannot be SAFE until they are.")
    else:
        # A column source's primary-export failure is already warned by build_coverage.
        export_failed = scope["kind"] == "table" and not state.primary_probe_ok
        if with_deep and (export_failed or state.rls_error):
            warnings.append(f"RLS probe failed: {state.rls_error or state.primary_probe_error}. The 'RLS rules' row is "
                            "UNVERIFIED (checked=False) — found=0 does NOT mean the table has no RLS.")
        if with_deep and not state.csr_probe_ok:
            warnings.append(f"Column security rules (CSR) probe failed: {state.csr_probe_error}. This row "
                            "is UNVERIFIED (checked=False) — found=0 does NOT mean nothing was found.")
    return csr_row, warnings, unverified


def _extended_probe_map(state) -> dict:
    """Assemble the `probes` dict build_extended_coverage() expects from a _ProbeState."""
    models_ok = state.primary_probe_ok and not state.unread_models

    def explained(error: Optional[str]) -> bool:
        # Skipped (not failed) when the Models could not be read: that failure's own warning
        # already explains these rows, so don't repeat it.
        return not state.primary_probe_ok or error is None

    return {
        "Model-level filters": {
            "hits": state.model_filter_hits, "ok": models_ok,
            "error": state.primary_probe_error, "skip_warning": True},
        "Formula references": {
            "hits": state.formula_hits, "ok": models_ok,
            "error": state.primary_probe_error, "skip_warning": True},
        "Formula / template variables": {
            "hits": state.variable_hits, "ok": state.variables_probe_ok,
            "error": state.variables_probe_error, "skip_warning": explained(state.variables_probe_error)},
        "Business terms / AI memory": {
            "hits": state.memory_hits, "ok": state.memory_probe_ok,
            "error": state.memory_probe_error, "skip_warning": explained(state.memory_probe_error)},
        # Per-formula failures are already itemised in walk_warnings.
        "Formula column dependents": {
            "hits": state.formula_cascade_rows, "ok": state.formula_cascade_ok,
            "error": state.formula_cascade_error, "skip_warning": True},
        "SQL views": {
            "hits": state.sql_view_hits, "ok": state.sql_view_probe_ok,
            "error": state.sql_view_probe_error},
        "Custom actions": {
            "hits": state.action_hits, "ok": state.actions_probe_ok,
            "error": state.actions_probe_error},
        "Scheduled reports": {
            "hits": state.schedule_hits, "ok": state.schedules_probe_ok,
            "error": state.schedules_probe_error, "informational": True},
    }


def _classify_all_dependents(dependents: list, state) -> None:
    """Real per-dependent risk classification.

    Previously dead code: every dependent got a hardcoded LOW placeholder from
    walker.row_to_entry, and classify_dependent (despite being fully
    implemented) was never called — see
    agents/cli/ts-convert-from-dbt/references/open-items.md #8. Signals still
    without any backing probe (chart axis use, dormancy, informational-only)
    stay unset; that's a smaller, separately-scoped remaining gap, not
    silently claimed fixed here.
    """
    join_guids = {h["object_guid"] for h in state.join_hits if h.get("object_guid")}
    model_filter_guids = {h["object_guid"] for h in state.model_filter_hits if h.get("object_guid")}
    alert_guids = {h["object_guid"] for h in state.alert_hits if h.get("object_guid")}
    ai_guids = {h["object_guid"] for h in state.ai_hits if h.get("object_guid")}
    for dep in dependents:
        sig = DependentSignals(
            referenced_in_joins=dep.guid in join_guids,
            referenced_in_model_filter=dep.guid in model_filter_guids,
            referenced_in_alerts=dep.guid in alert_guids,
            referenced_in_feedback=(dep.type == "FEEDBACK"),
            referenced_in_ai_surface=dep.guid in ai_guids,
        )
        dep.risk = classify_dependent(dep, sig)


def _unverified_dependents(state: "_ProbeState") -> list:
    """Reasons the dependents list may be missing entries, for the verdict.

    Each failed walk step is already a warning; this makes it also block a
    SAFE / SAFE_TO_DROP verdict, so nobody approves a deletion from a list known
    to have holes (PR #506 review, 2026-10-07)."""
    reasons = []
    if not state.formula_cascade_ok:
        reasons.append("formula-column dependents were not walked"
                       + (f" ({state.formula_cascade_error})" if state.formula_cascade_error else ""))
    if state.walk_warnings:
        reasons.append(f"{len(state.walk_warnings)} dependency walk step(s) failed — see warnings")
    if not state.sql_view_probe_ok:
        reasons.append("SQL Views were not all searched"
                       + (f" ({state.sql_view_probe_error})" if state.sql_view_probe_error else ""))
    return reasons


def _object_names(source, dependents: list) -> dict:
    names = {d.guid: d.name for d in dependents}
    names[source.guid] = source.name
    if source.parent:
        names[source.parent["guid"]] = source.parent.get("name")
    return names


def _export_warnings(state, names: dict, deep_active: bool) -> List[str]:
    """Names the Models and Views, and the alias documents, that the primary export left out."""
    warnings = []
    if state.unread_models:
        rows = ("Joins, Spotter AI surface area, Column alias TML, Model-level filters, Formula "
                "references, Formula / template variables, Business terms / AI memory and Formula "
                "column dependents are UNVERIFIED (checked=False), and what" if deep_active else "What")
        warnings.append(
            f"{len(state.unread_models)} Model(s) or View(s) could not be read: "
            + "; ".join(_each_with_reason(state.unread_models, names))
            + f". {rows} uses their formulas may be missing from the dependents list.")
    if state.alias_errors and deep_active:
        warnings.append("Column alias TML could not be read: " + "; ".join(state.alias_errors)
                        + ". This row is UNVERIFIED (checked=False).")
    return warnings


def _walk_findings(source, dependents: list, state, names: dict, max_depth: int) -> Tuple[list, list]:
    """`(gap reasons, warnings)` for everything the dependents walk could not see."""
    types = {d.guid: d.type for d in dependents}
    reasons, warnings = dependents_gaps(state.walk, source.guid, types, names)
    deleted = missing_content(state.walk, source.guid, types) | state.gone
    if deleted:
        warnings.append(f"{len(deleted)} Liveboard(s) or Answer(s) listed as dependents were not found, "
                        f"so they may have been deleted: {name_objects(deleted, names)}.")
    left = left_at_depth(state.walk, source.guid, types)
    if left:
        warnings.append(f"Not followed past --depth {max_depth}: {name_objects(left, names)}. "
                        "What uses them is not in the dependents list.")
    return reasons, warnings


def _aggregate(source, dependents: list, coverage: list, state, unverified_security: list,
               gap_reasons: list):
    is_column = source.type == "LOGICAL_COLUMN"
    return aggregate_classification(AggregateInputs(
        per_dependent_tags=[d.risk for d in dependents],
        rls_hits=state.rls_hits,
        csr_hits=state.csr_hits,
        unverified_security=unverified_security,
        unverified_dependents=gap_reasons + _unverified_dependents(state),
        unchecked=unchecked_rows(coverage) if is_column else [],
        finding_tags=finding_tags(coverage, is_column=is_column, matched_actions=sum(
            1 for action in state.action_hits if action["matched_guids"])),
    ))


def build_report(source_ref: str, *, profile: str, with_deep: bool = True, max_depth: int = 3) -> dict:
    """Resolve source → walk dependents → (optionally) probe TML → classify → return dict.

    Returns the to_dict() result of a Report. Raises SourceUnresolvedError /
    SourceAmbiguousError if the source ref can't be uniquely resolved.

    The deep-probe phases (RLS/alias/join/AI-surface/formula/model-filter,
    monitor alerts, formula/template variables, business terms/AI memory,
    column security rules, SQL views, custom actions, scheduled reports) were
    ported from a live-tested prototype (api_work/column_impact.py) that found
    this module covered only ~4 of 13 real impact-analysis passes — see
    agents/cli/ts-convert-from-dbt/references/open-items.md #8.
    """
    client = ThoughtSpotClient(resolve_profile(profile))
    source = resolve_source(source_ref, client)

    state = _ProbeState()
    raw_rows = walk_dependents_recursive(source, client, max_depth=max_depth, record=state.walk)
    dependents = [row_to_entry(r) for r in raw_rows]

    # Deep probes filter by column name; for table/model sources there is no
    # single target column, so all probe functions return zero hits. Track
    # whether deep probes were truly active so coverage rows can be honest.
    deep_active = with_deep and source.type == "LOGICAL_COLUMN"
    target_cols = {source.name} if source.type == "LOGICAL_COLUMN" else set()
    physical_column = source.name if target_cols else None

    scope = _security_scope(source)
    if with_deep:
        _run_primary_probes(state, client, scope, dependents, target_cols, physical_column)
        _run_monitor_alert_probe(state, client, dependents, target_cols)
        _run_per_model_probes(state, client, target_cols, physical_column)
        _run_csr_probe(state, client, scope, physical_column)
        _run_sql_view_probe(state, client, deep_active, physical_column)

    _merge_cascade_rows(dependents, state, with_deep, physical_column)

    if deep_active:
        _run_monitor_alert_probe(state, client, dependents, target_cols)
        _run_custom_actions_and_schedules(state, client, dependents)

    coverage, probe_warnings = build_coverage(
        dependents,
        rls_hits=state.rls_hits,
        alert_hits=state.alert_hits,
        alias_hits=state.alias_hits,
        join_hits=state.join_hits,
        ai_hits=state.ai_hits,
        deep_active=deep_active,
        primary_probe_ok=state.primary_probe_ok,
        monitor_probe_ok=state.monitor_probe_ok,
        primary_probe_error=state.primary_probe_error,
        monitor_probe_error=state.monitor_probe_error,
        models_ok=not state.unread_models,
        alias_ok=not state.alias_errors,
    )
    csr_row, security_warnings, unverified_security = _security_coverage(
        coverage, scope, state, with_deep)
    coverage.append(csr_row)
    probe_warnings.extend(security_warnings)
    extended_coverage, extended_warnings = build_extended_coverage(
        deep_active=deep_active, probes=_extended_probe_map(state))
    coverage.extend(extended_coverage)
    probe_warnings.extend(extended_warnings)
    names = _object_names(source, dependents)
    gap_reasons, gap_warnings = _walk_findings(source, dependents, state, names, max_depth)
    probe_warnings.extend(
        _export_warnings(state, names, deep_active) + state.walk_warnings + gap_warnings)

    # Attribute deep-probe hits back to the specific dependent that referenced the
    # column (see build_matched_columns_map docstring) — fixes the scope-filter bug
    # where ts-dependency-manager's Step 4 tried to match on risk.reason text.
    matched_columns_map = build_matched_columns_map(
        state.rls_hits, state.alert_hits, state.join_hits, state.ai_hits, state.alias_hits,
    )
    for dep in dependents:
        if dep.guid in matched_columns_map:
            dep.matched_columns = matched_columns_map[dep.guid]

    _classify_all_dependents(dependents, state)

    agg = _aggregate(source, dependents, coverage, state, unverified_security, gap_reasons)
    classification = Classification(
        per_dependent=dependents,
        aggregate=agg.aggregate,
        recommendation=agg.recommendation,
    )

    report = Report(
        source=source,
        walked_at=_now_iso(),
        profile=profile,
        dependents=dependents,
        coverage=coverage,
        classification=classification,
        warnings=probe_warnings,
    )
    return report.to_dict()


def build_reports(source_refs: List[str], *, profile: str, with_deep: bool = True, max_depth: int = 3) -> dict:
    """Multi-source: returns the {"reports": [...]} wrapper."""
    reports = []
    for ref in source_refs:
        try:
            reports.append(build_report(ref, profile=profile, with_deep=with_deep, max_depth=max_depth))
        except (SourceUnresolvedError, SourceAmbiguousError) as e:
            reports.append({
                "schema_version": SCHEMA_VERSION,
                "source": {"input": ref, "guid": None, "type": None, "name": None, "parent": None},
                "error": str(e),
            })
    return {
        "schema_version": SCHEMA_VERSION,
        "walked_at": _now_iso(),
        "reports": reports,
    }
