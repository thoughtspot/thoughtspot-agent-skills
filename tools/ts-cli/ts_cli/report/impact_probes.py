"""ts_cli.report.impact_probes — network-calling dependency-impact checks.

Each function issues its own REST calls and returns a list of hit dicts. They
raise on transport error — callers wrap each in their own try/except, matching
the existing primary/monitor probe pattern in report/__init__.py (a failed
probe must report checked=False, never a silent found=0).

Ported from a live-tested prototype (api_work/column_impact.py, run against a
ThoughtSpot staging instance) that found the shipped `ts metadata report`
implemented only ~4 of its 13 impact-analysis passes. See
agents/cli/ts-convert-from-dbt/references/open-items.md #8.
"""
from __future__ import annotations

import json as _json
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from ts_cli.client import ThoughtSpotClient
from ts_cli.date_formats import yaml_text
from .reads import (EXPORT_PATH, PartialRead, answer_list, batches_of, names_missing_object,
                    object_type, read_batches, read_export, says_missing_object)
from .walker import _PROBE_ERRORS, WalkRecord, _probe_error_text, fetch_level
from .wording import by_reason, refusal


def _security_rule_entries(body) -> List[tuple]:
    """`(entry, rules)` per table of a rules answer. The API documents two shapes (see
    `csr_plan._first`), and a table without rules comes back as an empty list or not at all.
    Anything else is not an answer, and must not read as "no rules"."""
    entries = body.get("data") if isinstance(body, dict) else body
    if not isinstance(entries, list):
        raise RuntimeError("ThoughtSpot's answer was not a list of tables")
    out = []
    for entry in entries:
        key = next((k for k in ("column_security_rules", "columnSecurityRules") if k in entry), None)
        if key is None:
            raise RuntimeError("ThoughtSpot's answer names a table without its rules")
        out.append((entry, entry[key] or []))
    return out


def fetch_column_security_rules(
    client: ThoughtSpotClient, table_guid: str, physical_column: Optional[str],
    also: Iterable[str] = (),
) -> List[dict]:
    """Column security rules on `table_guid` that cover `physical_column`, or
    every rule on the table when `physical_column` is None (a whole-table source).
    `also` holds what else a rule may call the column: its warehouse name and its GUID.

    POST /api/rest/2.0/security/column/rules/fetch (beta, 10.12.0.cl+).
    """
    resp = client.post("/api/rest/2.0/security/column/rules/fetch", json={
        "tables": [{"identifier": table_guid}],
    })
    wanted = {n.lower() for n in (physical_column, *also) if n}
    hits = []
    for _entry, rules in _security_rule_entries(resp.json()):
        for rule in rules:
            col = rule.get("column") or {}
            told = {str(col.get(key) or "").lower() for key in ("name", "id")}
            if physical_column is None or told & wanted:
                hits.append({
                    "column": col.get("name"),
                    "column_id": col.get("id"),
                    "groups": [g.get("name") for g in (rule.get("groups") or [])],
                })
    return hits


def _variable_matches(var: dict, targets: List[str]) -> Optional[List[dict]]:
    """Return the matching value entries for `var` against `targets`, or None.

    A variable "matches" if its own name contains a target, or any of its
    value/value_list entries do. Returns [] (not None) for a name-only match
    with no matching value entries — callers check `is not None`, not truthy.
    """
    name = (var.get("name") or "").lower()
    name_hit = any(t in name for t in targets)
    val_hits = [
        v for v in (var.get("values") or [])
        if any(t in (v.get("value") or "").lower() for t in targets)
        or any(t in s.lower() for t in targets for s in (v.get("value_list") or []))
    ]
    if name_hit or val_hits:
        return val_hits
    return None


def fetch_formula_variables(
    client: ThoughtSpotClient, model_guid: str, target_names: Iterable[str],
) -> List[dict]:
    """Formula (template) variables scoped to `model_guid` referencing a target name.

    POST /api/rest/2.0/template/variables/search (26.4.0.cl+). Matches on the
    variable's own name or any value/value_list expression containing a target.
    Auto-paginates — a model can plausibly have more than one page of variables.
    """
    targets = [t.lower() for t in target_names if t]
    hits: List[dict] = []
    offset = 0
    page = 50
    while True:
        resp = client.post("/api/rest/2.0/template/variables/search", json={
            "variable_details": [{"type": "FORMULA_VARIABLE"}],
            "value_scope": [{"model_identifier": model_guid}],
            "response_content": "METADATA_AND_VALUES",
            "record_size": page,
            "record_offset": offset,
        })
        page_resp = answer_list(resp)
        for var in page_resp:
            val_hits = _variable_matches(var, targets)
            if val_hits is not None:
                hits.append({"name": var.get("name") or "", "id": var.get("id"), "values": val_hits})
        if len(page_resp) < page:
            break
        offset += page
    return hits


def _match_targets(haystack: str, targets: List[str]) -> List[str]:
    """Return the subset of `targets` (case-insensitive) present in `haystack`."""
    haystack = haystack.lower()
    return [t for t in targets if t.lower() in haystack]


def _fetch_business_terms(client: ThoughtSpotClient, model_guid: str, targets: List[str]) -> List[dict]:
    """Business terms (NLS feedback) — BUSINESS_TERM entries in a model's FEEDBACK TML.

    ThoughtSpot refuses the export for a Model that has none, so that refusal is an answer.
    `feedback_count` tells it from one that could not be read, in an HTTP 200 too."""
    from ts_cli.dependency.cascade import feedback_count
    resp = client.post(EXPORT_PATH, json={
        "metadata": [{"identifier": model_guid, "type": "FEEDBACK"}],
        "export_associated": False,
    }, raise_for_status=False)
    status = 200 if resp.ok else resp.status_code
    count = feedback_count(status, resp.json())
    if count is None:
        raise RuntimeError("the answer holds no readable feedback" if resp.ok else refusal(resp))
    if not count:
        return []

    hits = []
    for fb in yaml_text.load(resp.json()[0]["edoc"])["nls_feedback"]["feedback"]:
        haystack = " ".join([
            fb.get("search_tokens", "") or "",
            fb.get("feedback_phrase", "") or "",
            str(fb.get("axis_config") or ""),
        ])
        matched = _match_targets(haystack, targets)
        if matched:
            hits.append({
                "source": "business_term", "type": fb.get("type"),
                "phrase": fb.get("feedback_phrase"), "matched": matched,
            })
    return hits


def _ai_memory_haystack(mem: dict) -> str:
    """Flatten one AI-memory entry's content to a searchable string."""
    content = mem.get("content") or {}
    content_str = _json.dumps(content)
    if mem.get("type") == "RECIPE":
        try:
            content_str += " " + _json.dumps(_json.loads(content.get("recipe", "{}")))
        except Exception:
            pass
    return content_str


def _fetch_ai_memory(client: ThoughtSpotClient, model_guid: str, targets: List[str]) -> List[dict]:
    """AI memory (rules/recipes) referencing a target name. Live: the answer holds a `content`
    text for a Model without memories too, so one without it was not read."""
    body = client.post("/api/rest/2.0/ai/memory/export", json={
        "sources": [{"identifiers": [model_guid], "type": "DATA_MODEL"}],
    }).json()
    content = body.get("content") if isinstance(body, dict) else None
    mem_doc = yaml_text.load(content) if isinstance(content, str) else None
    if not isinstance(mem_doc, dict):
        raise RuntimeError("the answer holds no readable memories")

    hits = []
    for mem in (mem_doc.get("memories") or []):
        matched = _match_targets(_ai_memory_haystack(mem), targets)
        if matched:
            content = mem.get("content") or {}
            label = content.get("rule_definition") or content.get("user_query") or str(content)[:120]
            hits.append({
                "source": "ai_memory", "type": mem.get("type"),
                "phrase": label, "matched": matched,
            })
    return hits


def fetch_business_terms_and_ai_memory(
    client: ThoughtSpotClient, model_guid: str, target_names: Iterable[str],
) -> List[dict]:
    """Business terms (NLS feedback) + AI memory entries referencing a target name.

    Two sources, combined: FEEDBACK-type TML export (`nls_feedback.feedback[]`,
    BUSINESS_TERM entries) and POST /api/rest/2.0/ai/memory/export (rules/recipes).
    Raises PartialRead with the other's hits when one cannot be read.
    """
    targets = [t for t in target_names if t]
    hits: List[dict] = []
    failed: List[str] = []
    for label, fetch in (("business terms", _fetch_business_terms), ("AI memory", _fetch_ai_memory)):
        try:
            hits.extend(fetch(client, model_guid, targets))
        except _PROBE_ERRORS as exc:
            failed.append(f"{label}: {_probe_error_text(exc)}")
    if failed:
        raise PartialRead("; ".join(failed), hits)
    return hits


def _list_sql_views(client: ThoughtSpotClient) -> Dict[str, str]:
    """Every SQL View in the Org, hidden ones included: GUID -> name. The type in the header is
    checked too, in case a build does not apply the subtype filter; without one, the TML tells."""
    views: Dict[str, str] = {}
    offset = 0
    page = 50
    while True:
        resp = client.post("/api/rest/2.0/metadata/search", json={
            "metadata": [{"type": "LOGICAL_TABLE", "subtypes": ["SQL_VIEW"]}],
            "include_headers": True,
            "include_hidden_objects": True,
            "record_size": page,
            "record_offset": offset,
        })
        page_resp = answer_list(resp)
        for r in page_resp:
            h = r.get("metadata_header") or {}
            if (h.get("subType") or h.get("type") or "SQL_VIEW") == "SQL_VIEW":
                views[r["metadata_id"]] = r.get("metadata_name") or h.get("name") or ""
        if len(page_resp) < page:
            return views
        offset += page


def _search_sql_views(items: list, asked: List[str], columns: List[str],
                      hits: List[dict]) -> Dict[str, str]:
    """Add the SQL Views in one export answer that name one of `columns` to `hits`; return those
    asked for whose SQL did not come back: GUID -> why."""
    from .tml_probes import find_sql_view_column_uses
    read = read_export(items)
    unread = read.unread(asked)
    for info, doc in read.documents:
        if object_type(doc) != "sql_view":
            continue
        hit = next(filter(None, (find_sql_view_column_uses(doc, name) for name in columns)), None)
        if hit:
            hits.append({**hit, "guid": info["id"] or hit["guid"]})
        elif not doc["sql_view"].get("sql_query"):
            unread[info["id"]] = "its TML holds no SQL"
    return unread


def fetch_sql_view_hits(client: ThoughtSpotClient, physical_column: str,
                        also: Iterable[str] = ()) -> List[dict]:
    """The Org's SQL Views whose SQL text names `physical_column`, or a name in `also`: SQL uses
    the column's name in the warehouse, which can differ from the one ThoughtSpot shows.

    The dependents API does not track column references inside a SQL View's raw query text, so
    this lists every SQL View in the Org and scans its TML: O(number of SQL Views), not
    O(dependents of the source).

    A view we could not read may well reference the column, and a partial list
    would read as "checked, none found" (PR #506 review, blocker 7), so it raises
    PartialRead with the hits in the others.
    """
    views = _list_sql_views(client)
    columns = [physical_column, *(name for name in also if name and name != physical_column)]
    got = read_batches(client, EXPORT_PATH, lambda batch: {
        "metadata": [{"identifier": g} for g in batch],
        "export_associated": False,
        "edoc_format": "JSON",
    }, batches_of(list(views), 10), is_gone=lambda _resp, _guid: False)
    hits: List[dict] = []
    unread = dict(got.unread)
    for asked, items in got.answers:
        unread.update(_search_sql_views(items, asked, columns, hits))
    if unread:
        raise PartialRead(f"{len(unread)} of {len(views)} SQL view(s) could not be exported: "
                          f"{by_reason(unread, views)}", hits)
    return hits


# Associated objects a Liveboard export brings along. They hold no alerts, so one that failed
# hides none; any other failed item may be an alert.
_HOLDS_NO_ALERT = ("table", "logical_table", "model", "logical_model", "worksheet", "view",
                   "sql_view", "answer", "cohort", "column_alias")

# Measured on one cluster, with their associated objects: 5 Liveboards export in 2.5 s, 10 in
# 7.6 s, and 50 in more than the 60 s the client waits.
LIVEBOARDS_PER_EXPORT = 10


@dataclass
class AlertRead:
    documents: List[Tuple[dict, dict]] = field(default_factory=list)   # (info, alert TML)
    gone: Set[str] = field(default_factory=set)            # Liveboards that do not exist
    unread: Dict[str, str] = field(default_factory=dict)   # Liveboard -> why
    failed: List[str] = field(default_factory=list)        # why other items that may hold alerts failed


def _suspects_apart(guids: Iterable[str], suspects: Iterable[str]) -> List[List[str]]:
    """The GUIDs in two groups. `suspects` are those that may no longer exist: they are asked for
    on their own, because one deleted Liveboard makes ThoughtSpot refuse all those with it."""
    guids, suspects = list(guids), set(suspects)
    return [[g for g in guids if g not in suspects], [g for g in guids if g in suspects]]


def fetch_alert_documents(client: ThoughtSpotClient, liveboard_guids: List[str],
                          suspects: Iterable[str] = ()) -> AlertRead:
    """The TML of every alert on these Liveboards, read LIVEBOARDS_PER_EXPORT at a time."""
    batches = [batch for group in _suspects_apart(liveboard_guids, suspects)
               for batch in batches_of(group, LIVEBOARDS_PER_EXPORT)]
    got = read_batches(client, EXPORT_PATH, lambda batch: {
        "metadata": [{"identifier": g, "type": "LIVEBOARD"} for g in batch],
        "export_associated": True,
        "edoc_format": "YAML",
    }, batches, is_gone=names_missing_object)
    out = AlertRead(gone=got.gone, unread=dict(got.unread))
    for asked, items in got.answers:
        read = read_export(items)
        out.documents.extend((info, doc) for info, doc in read.documents if "monitor_alert" in doc)
        out.unread.update(read.unread(asked))
        out.failed.extend(f"{info.get('name') or info.get('type') or 'object'}: {why}"
                          for info, why in read.failed if info.get("id") not in asked
                          and (info.get("type") or "").lower() not in _HOLDS_NO_ALERT)
    return out


def fetch_custom_actions_for_guids(client: ThoughtSpotClient, affected_guids: Iterable[str]) -> List[dict]:
    """Custom actions that are global, or explicitly scoped to any GUID in affected_guids."""
    guid_set = set(affected_guids)
    resp = client.post("/api/rest/2.0/customization/custom-actions/search", json={
        "include_metadata_associations": True,
        "include_group_associations": False,
    })
    hits = []
    for action in answer_list(resp):
        is_global = (action.get("default_action_config") or {}).get("visibility", False)
        assoc_guids = {a["identifier"] for a in (action.get("metadata_association") or [])}
        matched = assoc_guids & guid_set
        if is_global or matched:
            hits.append({
                "id": action.get("id"), "name": action.get("name"),
                "is_global": is_global, "matched_guids": sorted(matched),
            })
    return hits


def fetch_scheduled_reports(client: ThoughtSpotClient, liveboard_guids: Iterable[str],
                            suspects: Iterable[str] = (), gone: Optional[Set[str]] = None,
                            names: Optional[Dict[str, str]] = None) -> List[dict]:
    """Scheduled reports (9.4.0.cl+) scoped to any of `liveboard_guids`.

    Informational only — the schedule keeps running; delivered output will be
    missing data once the column is actually removed.

    `suspects` as in `_suspects_apart`; a Liveboard that does not exist is added to `gone`.
    Raises PartialRead with the hits of the others when some could not be read; `names` (GUID ->
    name) is for naming them.
    """
    guids = list(liveboard_guids)
    got = read_batches(client, "/api/rest/2.0/schedules/search", lambda batch: {
        "metadata": [{"identifier": g, "type": "LIVEBOARD"} for g in batch],
        "record_size": -1,
        "record_offset": 0,
    }, _suspects_apart(guids, suspects),
        # This search does not name the Liveboard, but then it was the only one asked for.
        is_gone=lambda resp, guid: names_missing_object(resp, guid) or says_missing_object(resp))
    if gone is not None:
        gone.update(got.gone)
    hits = []
    for s in (s for _asked, schedules in got.answers for s in schedules):
        lb = s.get("metadata") or {}
        hits.append({
            "id": s.get("id"), "name": s.get("name"),
            "liveboard": lb.get("name") or lb.get("id"),
            "status": s.get("status"),
        })
    if got.unread:
        raise PartialRead(f"{len(got.unread)} of {len(guids)} Liveboard(s) not checked: "
                          f"{by_reason(got.unread, names or {})}", hits)
    return hits


_COL_LOOKUP_PAGE = 50


def find_column_guid_by_name(
    client: ThoughtSpotClient, name: str, owner_guid: str,
) -> Optional[str]:
    """Find a LOGICAL_COLUMN GUID by exact name, owned by `owner_guid`.

    Paginates until the owner matches or the results run out. The search matches
    the column NAME cluster-wide and metadata/search has no owner filter for
    LOGICAL_COLUMN, so the owner check is in memory; a single 50-record page let
    a common name ("Revenue") push the real column past the page and its
    Answers/Liveboards drop out of the report (PR #506 review, 2026-10-08). Same
    loop as commands/columns.py:_find_col_guid. None means "searched every page,
    no column of that name on that owner" — the caller must warn, not skip.
    """
    record_offset = 0
    while True:
        resp = client.post("/api/rest/2.0/metadata/search", json={
            "metadata": [{"identifier": name, "type": "LOGICAL_COLUMN"}],
            "include_headers": True,
            "record_size": _COL_LOOKUP_PAGE,
            "record_offset": record_offset,
        })
        page_resp = resp.json() or []
        for r in page_resp:
            if (r.get("metadata_header") or {}).get("owner") == owner_guid:
                return r.get("metadata_id")
        if len(page_resp) < _COL_LOOKUP_PAGE:
            return None
        record_offset += _COL_LOOKUP_PAGE


def walk_one_hop(
    client: ThoughtSpotClient, guid: str, qtype: str, hops: int,
    record: Optional[WalkRecord] = None,
) -> List[dict]:
    """Single (non-recursive) dependents hop for one GUID, tagged with `hops`.

    Used for cascading walks (formula columns, SQL views) that aren't part of
    the main recursive walk in walker.py — those objects are discovered mid-report,
    after the primary walk already ran. `record` as in `walker.fetch_level`.
    """
    rows = fetch_level(client, [guid], qtype, record)
    for row in rows:
        row["hops"] = hops
    return rows
