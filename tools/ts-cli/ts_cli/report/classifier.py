"""ts_cli.report.classifier — risk tag + recommendation rules.

Pure functions; consume walker/tml_probes outputs and produce RiskTag values.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from .schema import CoverageEntry, DependentEntry, RiskTag
from .walker import DEPENDENTS_PER_OBJECT_LIMIT, WalkRecord
from .wording import by_reason, capped, name_objects


@dataclass
class DependentSignals:
    """Signals collected per-dependent during walking and probing."""
    chart_axis_use: List[str] = field(default_factory=list)        # subset of {"x","y","color","size","shape"}
    referenced_in_joins: bool = False
    referenced_in_model_filter: bool = False
    referenced_in_alerts: bool = False
    referenced_in_feedback: bool = False
    referenced_in_ai_surface: bool = False                          # DMI, synonyms
    is_dormant: bool = False                                        # modified_at older than threshold
    is_informational_only: bool = False                             # alias, ACL — no behavioral impact


def classify_dependent(dep: DependentEntry, sig: DependentSignals) -> RiskTag:
    """Compute a RiskTag for one dependent from its signals.

    Note: STOP is handled at the aggregate level via separate RLS / CSR
    findings on the source, not per-dependent.
    """
    if "x" in sig.chart_axis_use or "y" in sig.chart_axis_use:
        return RiskTag(tag="HIGH", reason="chart uses source column on x/y axis")
    if sig.referenced_in_joins:
        return RiskTag(tag="HIGH", reason="referenced in a join condition")
    if sig.referenced_in_model_filter:
        return RiskTag(tag="HIGH", reason="referenced in a model-level filter")
    if any(a in sig.chart_axis_use for a in ("color", "size", "shape")):
        return RiskTag(tag="MEDIUM", reason="chart uses source column on color/size/shape")
    if sig.referenced_in_alerts:
        return RiskTag(tag="MEDIUM", reason="alert filter references source column")
    if sig.referenced_in_feedback:
        return RiskTag(tag="MEDIUM", reason="Spotter feedback references source column")
    if sig.referenced_in_ai_surface:
        return RiskTag(tag="MEDIUM", reason="referenced in Spotter AI surface area")
    if sig.is_dormant or sig.is_informational_only:
        return RiskTag(tag="LOW", reason="dormant or informational only")
    return RiskTag(tag="LOW", reason="no high-risk signals")


_TAG_ORDER = {"SAFE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "UNVERIFIED": 4, "STOP": 5}

_TAG_TO_RECOMMENDATION = {
    "SAFE":       "SAFE_TO_DROP",
    "LOW":        "REVIEW_RECOMMENDED",
    "MEDIUM":     "PLAN_REQUIRED",
    "HIGH":       "PLAN_REQUIRED_WITH_PER_VIZ_DECISIONS",
    "UNVERIFIED": "BLOCKED_VERIFY_SECURITY_FIRST",
    "STOP":       "BLOCKED_RESOLVE_RLS_FIRST",
}


@dataclass
class AggregateInputs:
    per_dependent_tags: List[RiskTag] = field(default_factory=list)
    rls_hits: List[dict] = field(default_factory=list)
    csr_hits: List[dict] = field(default_factory=list)
    # "<row type>: <why>" for each security check (RLS, CSR) that did not run.
    unverified_security: List[str] = field(default_factory=list)
    # Why the dependents list may be incomplete (a walk step or the formula-column
    # cascade failed). Same principle as unverified_security: an approval to drop
    # must never rest on a list with known holes (PR #506 review, 2026-10-07).
    unverified_dependents: List[str] = field(default_factory=list)
    # The other checks that apply to the source and did not complete (`unchecked_rows`).
    unchecked: List[str] = field(default_factory=list)
    # What the checks' own finds require at least (`finding_tags`): most are not dependents.
    finding_tags: List[RiskTag] = field(default_factory=list)


@dataclass
class AggregateResult:
    aggregate: RiskTag
    recommendation: str


def _blocked(inp: AggregateInputs) -> Optional[AggregateResult]:
    """The verdicts that hold whatever the dependents' risk."""
    if inp.rls_hits or inp.csr_hits:
        reasons = []
        if inp.rls_hits:
            elsewhere = sorted({h["table"] for h in inp.rls_hits if h.get("table")})
            reasons.append(f"{len(inp.rls_hits)} RLS rule(s) reference source column"
                           + (f" (on other Tables: {capped(elsewhere)})" if elsewhere else ""))
        if inp.csr_hits:
            reasons.append(f"{len(inp.csr_hits)} CSR rule(s) reference source column")
        return AggregateResult(
            aggregate=RiskTag(tag="STOP", reason="; ".join(reasons)),
            recommendation="BLOCKED_RESOLVE_RLS_FIRST",
        )
    # A security check that did not run means "unknown", never "none": no
    # verdict that lets a removal proceed (SAFE through HIGH) may stand on it.
    if inp.unverified_security:
        return AggregateResult(
            aggregate=RiskTag(tag="UNVERIFIED",
                              reason="not checked — " + "; ".join(inp.unverified_security)),
            recommendation="BLOCKED_VERIFY_SECURITY_FIRST",
        )
    if inp.unverified_dependents:
        return AggregateResult(
            aggregate=RiskTag(tag="UNVERIFIED",
                              reason="dependents incomplete — " + "; ".join(inp.unverified_dependents)),
            recommendation="BLOCKED_VERIFY_DEPENDENTS_FIRST",
        )
    return None


def aggregate_classification(inp: AggregateInputs) -> AggregateResult:
    """Compute the top-level aggregate tag + recommendation.

    A gap in the security checks or in the dependents list blocks at any risk. Any other check
    that did not complete blocks SAFE and LOW: MEDIUM and HIGH already ask for a plan, and what
    the check might have found would only add to it.
    """
    blocked = _blocked(inp)
    if blocked:
        return blocked
    tags = inp.per_dependent_tags + inp.finding_tags
    top = max((t.tag for t in tags), key=lambda tag: _TAG_ORDER.get(tag, 0), default="SAFE")
    if inp.unchecked and top in ("SAFE", "LOW"):
        return AggregateResult(
            aggregate=RiskTag(tag="UNVERIFIED", reason="not checked — " + ", ".join(inp.unchecked)),
            recommendation="BLOCKED_VERIFY_DEPENDENTS_FIRST",
        )
    # The dependents' reasons are a few fixed texts, so the first will do; each find has its own.
    reasons = ([t.reason for t in inp.per_dependent_tags if t.tag == top][:1]
               + [t.reason for t in inp.finding_tags if t.tag == top])
    return AggregateResult(
        aggregate=RiskTag(tag=top, reason="; ".join(reasons) or "No dependents found"),
        recommendation=_TAG_TO_RECOMMENDATION[top],
    )


def without_proof(result: AggregateResult, gap: Optional[str]) -> AggregateResult:
    """SAFE rests on nothing having been found, which proves nothing for a user who may not be
    shown everything. `gap` says why (`reads.visibility_gap`). Any other verdict rests on a find
    or a failure, so it stands."""
    if not gap or result.aggregate.tag != "SAFE":
        return result
    return AggregateResult(aggregate=RiskTag(tag="LOW", reason=gap),
                           recommendation=_TAG_TO_RECOMMENDATION["LOW"])


SQL_VIEWS_ROW = "SQL views"
CUSTOM_ACTIONS_ROW = "Custom actions"
# Rows with a verdict of their own: STOP when found, BLOCKED_VERIFY_SECURITY_FIRST when unchecked.
SECURITY_ROWS = ("RLS rules", "Column security rules (CSR)")
# Rows that count the dependents list, where each entry carries its own tag.
DEPENDENT_ROWS = ("Models / Views / Tables", "Answers", "Liveboards", "Sets / Cohorts",
                  "Spotter feedback")


def unchecked_rows(coverage: Iterable[CoverageEntry]) -> List[str]:
    """The checks of a column source that did not complete, security ones aside. A row that can
    never apply to the source type is not a failure, so call this for a column source only."""
    return [row.type for row in coverage
            if not row.checked and not row.informational and row.type not in SECURITY_ROWS]


def finding_tags(coverage: Iterable[CoverageEntry], *, is_column: bool,
                 matched_actions: int = 0) -> List[RiskTag]:
    """The least risk each check's own finds allow.

    `matched_actions` replaces the Custom actions count: an action on every visualization is
    found for every column, so it says nothing about this one unless it matches a dependent.
    """
    if not is_column:
        return [RiskTag(tag="LOW", reason="SQL Views are not searched for a whole Table, so one "
                                          "that reads it would not show here")]
    tags = []
    for row in coverage:
        found = matched_actions if row.type == CUSTOM_ACTIONS_ROW else row.found
        if not found or row.informational or row.type in SECURITY_ROWS + DEPENDENT_ROWS:
            continue
        if row.type == SQL_VIEWS_ROW:
            tags.append(RiskTag(tag="MEDIUM", reason=(
                f"{found} SQL View(s) name the source column (a text match, so check each)")))
        else:
            tags.append(RiskTag(tag="LOW", reason=f"{row.type}: {found} found"))
    return tags


def table_use_tags(joins: List[Tuple[str, str]], currency: List[str], *,
                   is_column: bool) -> List[RiskTag]:
    """The least risk that uses on Table level allow (`source_table.TableUses`). `joins` holds
    each join's name and the Table at its other end."""
    tags = []
    told = capped(f"{name!r} ({other})" for name, other in joins)
    if joins and is_column:
        tags.append(RiskTag(tag="HIGH", reason=(
            f"{len(joins)} join(s) between Tables use the source column: {told}")))
    elif joins:
        tags.append(RiskTag(tag="LOW", reason=(
            f"{len(joins)} join(s) from or to the Table: {told}")))
    if currency:
        tags.append(RiskTag(tag="MEDIUM", reason=(
            f"the source column sets the currency of {len(currency)} column(s) of its Table: "
            f"{capped(currency)}")))
    return tags


# Each kind of gap a `WalkRecord` holds, in words.
_GAP_TEXT = {
    "no_list": "ThoughtSpot's answer was not a list",
    "unread": "missing from ThoughtSpot's answer",
    "truncated": (f"at the limit of {DEPENDENTS_PER_OBJECT_LIMIT} dependents per object, "
                  "so more may exist"),
    "hidden": "with dependents this user is not allowed to see",
    "unwalked": ("found at the --depth limit, so what uses them was not looked for; a higher "
                 "--depth follows them"),
}
# Liveboards and Answers have no dependents of their own, so one that is missing hides nothing.
# ThoughtSpot can list Liveboards that no longer exist.
CONTENT_TYPES = ("ANSWER", "LIVEBOARD")


def _gap_guids(record: WalkRecord, source_guid: str, types: Dict[str, str]) -> Dict[str, set]:
    unread = record.unread - record.no_list - missing_content(record, source_guid, types)
    if source_guid in record.unwalked:      # --depth 0: nothing was asked about it
        unread.add(source_guid)
    return {"no_list": record.no_list, "unread": unread,
            "truncated": record.truncated, "hidden": record.hidden,
            "unwalked": left_at_depth(record, source_guid, types)}


def dependents_gaps(record: WalkRecord, source_guid: str, types: Dict[str, str],
                    names: Dict[str, str]) -> Tuple[List[str], List[str]]:
    """What a walk's record means: `(reasons, warnings)`. Each reason goes to
    `AggregateInputs.unverified_dependents`, so it blocks the verdict; its warning names the
    objects. `types` and `names` are the dependents' types and names, by GUID."""
    reasons, warnings = [], []
    for kind, guids in _gap_guids(record, source_guid, types).items():
        if guids:
            reasons.append(f"{len(guids)} object(s) {_GAP_TEXT[kind]}")
            warnings.append("The dependents list may be incomplete: "
                            f"{name_objects(guids, names)} ({_GAP_TEXT[kind]}).")
    if record.failed:
        reasons.append(f"{len(record.failed)} object(s) whose dependents request failed")
        warnings.append("The dependents list may be incomplete, since a request for what uses "
                        f"these failed: {by_reason(record.failed, names)}.")
    return reasons, warnings


def missing_content(record: WalkRecord, source_guid: str, types: Dict[str, str]) -> set:
    """Liveboards and Answers absent from the answer: they may have been deleted."""
    return {g for g in record.unread - record.no_list
            if g != source_guid and types.get(g) in CONTENT_TYPES}


def left_at_depth(record: WalkRecord, source_guid: str, types: Dict[str, str]) -> set:
    """Models, Views, Tables and Sets the walk found at its last level and so did not follow."""
    return {g for g in record.unwalked if g != source_guid and types.get(g) not in CONTENT_TYPES}


def hop_gap(record: WalkRecord) -> str:
    """Why the answer for the one object of a single hop is incomplete, or ""."""
    unread = record.unread - record.no_list
    gaps = {"no_list": record.no_list, "unread": unread,
            "truncated": record.truncated, "hidden": record.hidden}
    return "; ".join([_GAP_TEXT[kind] for kind, guids in gaps.items() if guids]
                     + sorted(set(record.failed.values())))


def build_matched_columns_map(*hit_lists: List[dict]) -> Dict[str, List[str]]:
    """Map an object's GUID to the sorted column names the deep TML probes matched for it.

    2026-07 audit fix (dependency-manager column-scope filter bug): every
    ``reason`` string produced by ``classify_dependent`` above is a fixed literal
    that never names a column, so a filter like "keep dependents whose
    ``risk.reason`` references the column name" (ts-dependency-manager SKILL.md
    Step 4) can never match. This function gives callers a field that actually
    carries the matched column name(s).

    Each hit list is one of the probe families from ``ts_cli.report.tml_probes``
    (rls/join/ai/alias hits) or the Monitor-alerts probe — all tagged by the
    caller (``ts_cli.report.build_report``) with an ``object_guid`` key holding
    the GUID of the TML document the hit was found in (the dependent that
    referenced the column), alongside the ``column`` key every probe function
    already returns. Hits missing either key are skipped defensively (e.g. an
    RLS hit against the source table itself, which is not a "dependent").

    Pure function — no I/O — so it is fully unit-testable without a live probe.
    """
    mapping: Dict[str, set] = {}
    for hits in hit_lists:
        for hit in hits:
            guid = hit.get("object_guid")
            column = hit.get("column")
            if not guid or not column:
                continue
            mapping.setdefault(guid, set()).add(column)
    return {guid: sorted(cols) for guid, cols in mapping.items()}
