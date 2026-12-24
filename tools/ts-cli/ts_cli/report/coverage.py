"""ts_cli.report.coverage — the coverage rows and their warnings.

One row per check: whether it was made, what it found, and why not. Pure functions over what the
probes left behind; `ts_cli.report` runs them. A row must never read as "checked, none found" when
nobody looked.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from .schema import CoverageEntry
from .source_table import TableUses
from .wording import by_reason

SETS_REASON = ("ThoughtSpot does not list the Sets built on a Model, so only Sets it lists as "
               "dependents are counted")
WHOLE_TABLE_JOINS = "for a whole Table, only its joins with other Tables are counted"
RLS_NOTE = ("not found: a rule that reaches the source through more than one join, on a Table that "
            "this report did not export")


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


def _static_coverage_rows(dependents: list, source_is_set: bool) -> List[CoverageEntry]:
    """Coverage rows that count the dependents list. Sets are unchecked but for a source that is a
    Set: no request here asks for the Sets of a Model. Informational, so it does not block."""
    counts = _dependent_type_counts(dependents)
    return [
        CoverageEntry(type="Models / Views / Tables", checked=True, found=counts.get("LOGICAL_TABLE", 0)),
        CoverageEntry(type="Answers", checked=True, found=counts.get("ANSWER", 0)),
        CoverageEntry(type="Liveboards", checked=True, found=counts.get("LIVEBOARD", 0)),
        CoverageEntry(type="Sets / Cohorts", checked=source_is_set, found=counts.get("SET", 0),
                      informational=not source_is_set,
                      reason=None if source_is_set else SETS_REASON),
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
    joins_ok: bool,
) -> List[CoverageEntry]:
    """Coverage rows fed by the two deep-probe families.

    RLS rules / Joins / Spotter AI surface area / Column alias TML all come from the
    "primary" TML export/parse; Monitor alerts comes from the separate Liveboard TML
    export. A row is only checked=True when BOTH deep_active (the probe applies to
    this source type) AND its backing probe's success flag are true. `models_ok` and
    `alias_ok` are the parts of the primary export that can fail on their own; `joins_ok` is
    whether the joins between Tables were read, which count in the Joins row.
    """
    primary_checked = deep_active and primary_probe_ok
    models_checked = primary_checked and models_ok
    alias_checked = models_checked and alias_ok
    joins_checked = models_checked and joins_ok
    alerts_checked = deep_active and monitor_probe_ok
    return [
        CoverageEntry(type="RLS rules", checked=primary_checked, found=len(rls_hits),
                      reason=_probe_reason(primary_checked, deep_active)),
        CoverageEntry(type="Monitor alerts", checked=alerts_checked, found=len(alert_hits),
                      reason=_probe_reason(alerts_checked, deep_active)),
        CoverageEntry(type="Column alias TML", checked=alias_checked, found=len(alias_hits),
                      reason=_probe_reason(alias_checked, deep_active)),
        CoverageEntry(type="Joins", checked=joins_checked, found=len(join_hits),
                      reason=(WHOLE_TABLE_JOINS if join_hits and not deep_active
                              else _probe_reason(joins_checked, deep_active))),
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
            "the probe could not run. SQL Views were searched for the column's display name only."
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
    joins_ok: bool = True,
    source_is_set: bool = False,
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

    coverage = _static_coverage_rows(dependents, source_is_set)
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
        joins_ok=joins_ok,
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
            matches=result.get("matches"),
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


def _table_warnings(table: TableUses) -> List[str]:
    """What could not be read about the joins between Tables, and the Tables they lead to."""
    warnings = []
    if table.details_gap:
        warnings.append(
            f"The joins of {table.name!r} with other Tables could not be read ({table.details_gap}), "
            "so row-level security on the Tables joined to it was not checked. The 'Joins' and "
            "'RLS rules' rows are UNVERIFIED (checked=False).")
    elif table.joins_gap:
        warnings.append(f"The joins of {table.name!r} with other Tables could not be read in full "
                        f"({table.joins_gap}). The 'Joins' row is UNVERIFIED (checked=False).")
    if table.unread:
        warnings.append(
            f"Row-level security was not read on {len(table.unread)} Table(s) that are joined to "
            f"{table.name!r} or share a Model with it: {by_reason(table.unread, table.names)}. "
            "The 'RLS rules' row is UNVERIFIED (checked=False).")
    return warnings


def _security_coverage(coverage: List[CoverageEntry], scope: dict, state, with_deep: bool):
    """Set the RLS row and add the CSR row from the scope's checks; return
    (csr_row, warnings, unverified) where `unverified` lists every security row
    that did not run, for the aggregate verdict.

    Decided here rather than by `deep_active`, because the security checks have
    their own reach: a whole-table source IS checkable (every rule on the table
    goes with it), while a Model or a Model's column is not (its rules live on
    base tables). An unchecked row must never count toward SAFE.
    """
    def reason_for(ok: bool) -> Optional[str]:
        if not with_deep:
            return "security probes skipped (--fast)"
        if scope["kind"] == "unsupported":
            return scope["reason"]
        return None if ok else "probe failed — see warnings"

    rls_row = next(c for c in coverage if c.type == "RLS rules")
    rls_reason = reason_for(state.primary_probe_ok and not state.rls_error and not state.table.rls_gap)
    rls_row.checked, rls_row.found, rls_row.reason = rls_reason is None, len(state.rls_hits), rls_reason
    rls_row.note = RLS_NOTE if rls_row.checked else None

    csr_reason = reason_for(state.csr_probe_ok)
    csr_row = CoverageEntry(type="Column security rules (CSR)", checked=csr_reason is None,
                            found=len(state.csr_hits), reason=csr_reason)

    unverified = [f"{row.type}: {row.reason}" for row in (rls_row, csr_row) if not row.checked]
    return csr_row, _security_warnings(scope, state) if with_deep else [], unverified


def _security_warnings(scope: dict, state) -> List[str]:
    if scope["kind"] == "unsupported":
        return [f"RLS rules and column security rules were NOT checked: {scope['reason']}. "
                "The report cannot be SAFE until they are."]
    warnings = []
    # A column source's primary-export failure is already warned by build_coverage.
    if state.rls_error or (scope["kind"] == "table" and not state.primary_probe_ok):
        warnings.append(
            f"RLS probe failed: {state.rls_error or state.primary_probe_error}. The 'RLS rules' row "
            "is UNVERIFIED (checked=False) — found=0 does NOT mean the table has no RLS."
            + (" SQL Views were searched for the column's display name only."
               if scope["kind"] == "column" else ""))
    warnings += _table_warnings(state.table)
    if not state.csr_probe_ok:
        warnings.append(f"Column security rules (CSR) probe failed: {state.csr_probe_error}. This row "
                        "is UNVERIFIED (checked=False) — found=0 does NOT mean nothing was found.")
    return warnings


def _extended_probe_map(state) -> dict:
    """Assemble the `probes` dict build_extended_coverage() expects from a _ProbeState."""
    models_ok = state.primary_probe_ok and not state.unread_models
    table = state.table
    # The Table's own failure says so already.
    name_gap_told = not state.primary_probe_ok or state.rls_error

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
            "hits": state.sql_view_hits, "ok": state.sql_view_probe_ok and not table.name_gap,
            "error": state.sql_view_probe_error or (
                "they were searched for the column's display name only, since its name in the "
                f"warehouse could not be read ({table.name_gap})"),
            "skip_warning": state.sql_view_probe_ok and name_gap_told,
            "matches": [{"guid": v.get("guid"), "name": v.get("name")} for v in state.sql_view_hits]},
        "Currency of other columns": {
            "hits": table.currency, "ok": table.guid in table.documents, "skip_warning": True},
        "Custom actions": {
            "hits": state.action_hits, "ok": state.actions_probe_ok,
            "error": state.actions_probe_error},
        "Scheduled reports": {
            "hits": state.schedule_hits, "ok": state.schedules_probe_ok,
            "error": state.schedules_probe_error, "informational": True},
    }


