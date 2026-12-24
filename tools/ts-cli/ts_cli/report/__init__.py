"""ts_cli.report — public entry points.

build_report(source_ref) → single-source report dict (schema_version 1.0)
build_reports([refs])    → multi-source wrapper {"reports": [...]}
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from ts_cli.client import ThoughtSpotClient, resolve_profile
from .schema import Report, Classification, SCHEMA_VERSION
from .resolver import resolve_source, SourceUnresolvedError, SourceAmbiguousError
from .reads import (
    EXPORT_PATH, batches_of, is_alias_info, partial_hits, read_batches, read_export, visibility_gap,
)
from .walker import (
    _PROBE_ERRORS, WalkRecord, _probe_error_text, walk_dependents_recursive, row_to_entry,
)
from .classifier import (
    aggregate_classification, AggregateInputs, build_matched_columns_map,
    classify_dependent, DependentSignals, dependents_gaps, finding_tags, hop_gap,
    missing_content, table_use_tags, unchecked_rows, without_proof,
)
from .coverage import (
    _extended_probe_map, _security_coverage, build_coverage, build_extended_coverage,
)
from .source_table import (
    TableUses, keep_document, read_joined_tables, read_own_document, rls_on_other_tables,
)
from .wording import COLUMN_LIMITS, by_reason, capped, name_objects, reasons_only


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
        # Cascade hops that failed: (warning text, problem) -> what was not walked.
        self.walk_failures: Dict[Tuple[str, str], List[str]] = {}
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
        # Liveboards whose alerts were asked for (GUID -> name), those not read (GUID -> why), and
        # why other items that may hold alerts failed.
        self.alerts_asked: dict = {}
        self.alerts_unread: dict = {}
        self.alerts_failed: list = []
        # The source's own Table and the Tables around it.
        self.table = TableUses()
        # That other Orgs have the source's Table too, in words.
        self.published: Optional[str] = None

    def add_walk_failure(self, text: str, what: str, problem: str) -> None:
        """`text` is the warning, with `{what}` and `{problem}` to fill in."""
        self.walk_failures.setdefault((text, problem), []).append(what)

    @property
    def walk_warnings(self) -> List[str]:
        """One line for all the cascade hops that failed for the same reason."""
        return [text.format(what=capped(what), problem=problem)
                for (text, problem), what in self.walk_failures.items()]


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
    # The rules of the scope's own table, by column name. On another Table a same-named column
    # is a different column: `rls_on_other_tables` reads those by the Table each rule names.
    if doc_guid == scope["table_guid"] and isinstance(parsed.get("table"), dict):
        rls = (tml_probes.list_rls_rules(parsed) if scope["kind"] == "table"
               else tml_probes.find_rls_column_uses(parsed, state.table.column_names))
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
    """Primary TML export: RLS, alias, join, AI-surface, formula, model-filter — one export of
    the objects in _export_targets() covers all six. An object that is refused costs only itself.
    """
    if scope["export"] is None:
        state.primary_probe_ok = False
        state.primary_probe_error = scope["reason"]
        return
    kinds = {t["identifier"]: t["type"] for t in _export_targets(scope, dependents)}
    got = read_batches(client, EXPORT_PATH, lambda batch: {
        "metadata": [{"identifier": guid, "type": kinds[guid]} for guid in batch],
        "export_associated": True,
        "export_fqn": True,
        "edoc_format": "YAML",
        "export_options": {"export_with_column_aliases": True},
    }, batches_of(list(kinds)), is_gone=lambda _resp, _guid: False)
    try:
        if not got.answers:
            raise RuntimeError(reasons_only(got.unread.values()))
        read = _keep_what_was_read(state, scope, got, physical_column)
        for info, parsed in read.documents:
            _probe_primary_doc(state, scope, info, parsed, target_cols, physical_column)
    except _PROBE_ERRORS as exc:
        state.primary_probe_ok = False
        state.primary_probe_error = _probe_error_text(exc)


def _keep_what_was_read(state, scope, got, physical_column):
    """Sort a primary export into the Tables read and the parts that failed; return the export."""
    read = read_export(item for _asked, items in got.answers for item in items)
    asked = [guid for batch, _items in got.answers for guid in batch]
    unread = {**read.unread(asked), **got.unread}
    for info, parsed in read.documents:
        keep_document(state.table, info, parsed)
    table, why = scope["table_guid"], unread.pop(scope["table_guid"], None)
    if table in state.table.documents:
        read_own_document(state.table, state.table.documents[table], physical_column)
    elif table:
        state.rls_error = why or "its TML holds no Table"
    if unread:      # no error text on the rows: `_export_warnings` names the objects once
        state.unread_models = unread
        state.variables_probe_ok = state.memory_probe_ok = state.formula_cascade_ok = False
        state.formula_cascade_error = "Models or Views could not be read — see warnings"
    for info, why in read.failed:
        _keep_failed_item(state, info, why, asked)
    return read


def _keep_failed_item(state, info: dict, why: str, asked: list) -> None:
    """A failed alias document, or a failed Table under one of the Models."""
    guid, name = info.get("id"), info.get("name") or ""
    if is_alias_info(info):
        state.alias_errors.append(f"{name or guid or 'object'}: {why}")
    elif ((info.get("type") or "").lower() in ("table", "logical_table")
          and guid not in {*state.table.documents, *asked}):
        state.table.unread[guid] = why
        state.table.names[guid] = name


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
        state.alerts_unread.update(read.unread)
        state.alerts_failed += read.failed
        for info, parsed in read.documents:
            state.alert_hits.extend(_tag_hits(
                tml_probes.find_alert_column_uses(parsed, target_cols), info["id"]))
    except _PROBE_ERRORS as exc:
        state.alerts_failed.append(_probe_error_text(exc))
    if state.alerts_unread or state.alerts_failed:
        state.monitor_probe_ok = False
        state.monitor_probe_error = "; ".join(filter(None, [
            by_reason(state.alerts_unread, state.alerts_asked), reasons_only(state.alerts_failed)]))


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

    variables_unread, memory_unread = {}, {}
    for doc_guid, parsed_model in state.model_docs:
        if not doc_guid:
            continue
        try:
            state.variable_hits.extend(
                impact_probes.fetch_formula_variables(client, doc_guid, target_cols))
        except _PROBE_ERRORS as exc:
            variables_unread[doc_guid] = _probe_error_text(exc)
        try:
            state.memory_hits.extend(
                impact_probes.fetch_business_terms_and_ai_memory(client, doc_guid, target_cols))
        except _PROBE_ERRORS as exc:
            state.memory_hits.extend(partial_hits(exc))
            memory_unread[doc_guid] = _probe_error_text(exc)
        # Cascade (column_impact.py Pass 3): a formula referencing the dropped
        # physical column is itself a column other Answers/Liveboards may
        # query directly — walk its own dependents too.
        for f in tml_probes.find_formula_column_uses(parsed_model, physical_column):
            _walk_formula_column(state, client, impact_probes, f["name"], doc_guid, parsed_model)
    names = {guid: (parsed.get("model") or {}).get("name") for guid, parsed in state.model_docs}
    if variables_unread:
        state.variables_probe_ok = False
        state.variables_probe_error = by_reason(variables_unread, names)
    if memory_unread:
        state.memory_probe_ok = False
        state.memory_probe_error = by_reason(memory_unread, names)


_FORMULA_NOT_WALKED = (
    "Dependents of {{what}} could NOT be {walked} ({{problem}}). Answers and Liveboards that use "
    "this {missing} missing from the dependents list; the 'Formula column dependents' row is "
    "UNVERIFIED (checked=False).")


def _walk_formula_column(state, client, impact_probes, fname, doc_guid, parsed_model) -> None:
    """Cascade hop for one formula column: find its GUID on the Model, walk its dependents.

    A lookup that errors or finds nothing leaves that formula's Answers and Liveboards unwalked,
    and an incomplete answer leaves some out. Each gives a warning and an unchecked "Formula
    column dependents" row. The empty case used to skip silently, reading as "nothing depends on
    this" (PR #506 review, 2026-10-08; blocker 6's class)."""
    owner = (parsed_model.get("model") or {}).get("name") if isinstance(parsed_model, dict) else None
    owner_label = f"Model {owner!r} ({doc_guid})" if owner else f"Model {doc_guid}"
    text = _FORMULA_NOT_WALKED.format(walked="walked", missing="are")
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
            text = _FORMULA_NOT_WALKED.format(walked="walked in full", missing="may be")
    except _PROBE_ERRORS as exc:
        problem = _probe_error_text(exc)
    state.formula_cascade_ok = False
    state.formula_cascade_error = "see warnings"
    state.add_walk_failure(text, f"formula column {fname!r} on {owner_label}", problem)


def _run_csr_probe(state, client, scope, source) -> None:
    """Column security rules on the scope's table: the rules covering the source
    column, or every rule when the source is the whole table."""
    if scope["kind"] == "unsupported":
        state.csr_probe_ok = False
        state.csr_probe_error = scope["reason"]
        return
    from . import impact_probes
    try:
        state.csr_hits = impact_probes.fetch_column_security_rules(
            client, scope["table_guid"], source.name if scope["kind"] == "column" else None,
            also=[*state.table.column_names, source.guid])
    except _PROBE_ERRORS as exc:
        state.csr_probe_ok = False
        state.csr_probe_error = _probe_error_text(exc)


def _run_table_probe(state, client, scope, source) -> None:
    """The joins between the source's Table and others, and the security rules on those others."""
    if scope["kind"] == "unsupported":
        return
    try:
        read_joined_tables(client, state.table, source.guid if scope["kind"] == "column" else None)
        state.rls_hits.extend(rls_on_other_tables(state.table))
    except _PROBE_ERRORS as exc:
        state.table.details_gap = state.table.joins_gap = _probe_error_text(exc)


def _run_sql_view_probe(state, client, deep_active, physical_column) -> None:
    """SQL views — org-wide text scan (most expensive probe here, see
    impact_probes.fetch_sql_view_hits docstring) + their downstream dependents."""
    if not deep_active:
        return
    from . import impact_probes
    try:
        state.sql_view_hits = impact_probes.fetch_sql_view_hits(
            client, physical_column, also=state.table.column_names)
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
        state.add_walk_failure(
            "Dependents of {what} could not be walked in full ({problem}); the dependents list may "
            "be incomplete.", f"SQL view {view.get('name') or view['guid']!r}", problem)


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
            state.walk.unread, state.gone, {d.guid: d.name for d in dependents})
    except _PROBE_ERRORS as exc:
        state.schedule_hits = partial_hits(exc)
        state.schedules_probe_ok = False
        state.schedules_probe_error = _probe_error_text(exc)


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
    failed = sum(len(what) for what in state.walk_failures.values())
    if failed:
        reasons.append(f"{failed} dependency walk step(s) failed — see warnings")
    if not state.sql_view_probe_ok:
        reasons.append("SQL Views were not all searched — see warnings")
    if state.table.name_gap:
        reasons.append("SQL Views were searched for the column's display name only — see warnings")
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
            + by_reason(state.unread_models, names)
            + f". {rows} uses their formulas may be missing from the dependents list.")
    if state.alias_errors and deep_active:
        warnings.append("Column alias TML could not be read: " + reasons_only(state.alias_errors)
                        + ". This row is UNVERIFIED (checked=False).")
    return warnings


def _match_warnings(state) -> List[str]:
    """Names the SQL Views to check by hand. The "SQL views" row holds the whole list."""
    if not state.sql_view_hits:
        return []
    named = name_objects(*_sql_views_found(state))
    return [f"{len(state.sql_view_hits)} SQL View(s) name the source column in their SQL (a text "
            f"match), so check each: {named}."]


def _sql_views_found(state) -> Tuple[list, dict]:
    found = {view.get("guid") or view.get("name"): view.get("name") for view in state.sql_view_hits}
    return list(found), found


def _walk_findings(source, dependents: list, state, names: dict) -> Tuple[list, list]:
    """`(gap reasons, warnings)` for everything the dependents walk could not see."""
    types = {d.guid: d.type for d in dependents}
    reasons, warnings = dependents_gaps(state.walk, source.guid, types, names)
    deleted = missing_content(state.walk, source.guid, types) | state.gone
    if deleted:
        warnings.append(f"{len(deleted)} Liveboard(s) or Answer(s) listed as dependents were not found, "
                        f"so they may have been deleted: {name_objects(deleted, names)}.")
    return reasons, warnings


def _aggregate(client, source, dependents: list, coverage: list, state, unverified_security: list,
               gap_reasons: list):
    is_column = source.type == "LOGICAL_COLUMN"
    result = aggregate_classification(AggregateInputs(
        per_dependent_tags=[d.risk for d in dependents],
        rls_hits=state.rls_hits,
        csr_hits=state.csr_hits,
        unverified_security=unverified_security,
        unverified_dependents=gap_reasons + _unverified_dependents(state),
        unchecked=unchecked_rows(coverage) if is_column else [],
        finding_tags=finding_tags(coverage, is_column=is_column, matched_actions=sum(
            1 for action in state.action_hits if action["matched_guids"]))
        + table_use_tags(state.table.joins, state.table.currency, is_column=is_column),
    ))
    state.published = state.table.published_elsewhere()
    if result.aggregate.tag != "SAFE":
        return result
    # Asked for only when the verdict rests on it.
    hidden, signed_in = visibility_gap(client)
    state.published = state.table.published_elsewhere(signed_in)
    gaps = [gap for gap in (hidden, state.published) if gap]
    return without_proof(result, "nothing was found, but " + "; ".join(gaps) if gaps else None)


def _source_table(scope: dict, source) -> TableUses:
    """What is known about the source's Table before its TML is read."""
    is_column = source.type == "LOGICAL_COLUMN"
    return TableUses(
        guid=scope["table_guid"],
        name=((source.parent or {}).get("name") if is_column else source.name) or "",
        column_names=[source.name] if is_column else [],
        name_gap=(scope["reason"] or "the Table's TML could not be read") if is_column else None)


def _run_deep_probes(state, client, source, scope, dependents: list) -> None:
    """Every check past the dependents walk. The cascades add to `dependents`, so what is asked
    about all of them comes after. `ts metadata report --fast` skips this."""
    is_column = source.type == "LOGICAL_COLUMN"
    target_cols = {source.name} if is_column else set()
    column = source.name if is_column else None
    state.table = _source_table(scope, source)
    _run_primary_probes(state, client, scope, dependents, target_cols, column)
    _run_monitor_alert_probe(state, client, dependents, target_cols)
    _run_per_model_probes(state, client, target_cols, column)
    _run_csr_probe(state, client, scope, source)
    _run_sql_view_probe(state, client, is_column, column)
    _merge_cascade_rows(dependents, state, True, column)
    if is_column:
        _run_monitor_alert_probe(state, client, dependents, target_cols)
        _run_custom_actions_and_schedules(state, client, dependents)
    _run_table_probe(state, client, scope, source)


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

    # Most deep probes filter by column name, so for a Table or Model they do not apply. Track
    # whether they were truly active so coverage rows can be honest.
    deep_active = with_deep and source.type == "LOGICAL_COLUMN"
    scope = _security_scope(source)
    if with_deep:
        _run_deep_probes(state, client, source, scope, dependents)

    coverage, probe_warnings = build_coverage(
        dependents,
        rls_hits=state.rls_hits,
        alert_hits=state.alert_hits,
        alias_hits=state.alias_hits,
        join_hits=state.join_hits + state.table.joins,
        ai_hits=state.ai_hits,
        deep_active=deep_active,
        primary_probe_ok=state.primary_probe_ok,
        monitor_probe_ok=state.monitor_probe_ok,
        primary_probe_error=state.primary_probe_error,
        monitor_probe_error=state.monitor_probe_error,
        models_ok=not state.unread_models,
        alias_ok=not state.alias_errors,
        joins_ok=not state.table.joins_gap,
        source_is_set=(source.subtype or "").startswith("COHORT"),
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
    gap_reasons, gap_warnings = _walk_findings(source, dependents, state, names)
    probe_warnings.extend(_export_warnings(state, names, deep_active) + state.walk_warnings
                          + gap_warnings + _match_warnings(state))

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

    agg = _aggregate(client, source, dependents, coverage, state, unverified_security, gap_reasons)
    if state.published:
        probe_warnings.append(f"{state.published}.")
    if source.type == "LOGICAL_COLUMN" and agg.aggregate.tag in ("LOW", "MEDIUM", "HIGH"):
        probe_warnings.append(COLUMN_LIMITS)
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
