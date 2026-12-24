"""ts_cli.report.walker — per-source-type dependency walk.

Wraps the existing `ts metadata dependents` logic
(`_build_dependents_payload` + `_normalize_dependents_response`)
with multi-hop logic for Table → Model → Answers/Liveboards.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from ts_cli.client import ThoughtSpotClient
from ts_cli.commands.metadata import (
    DEPENDENTS_PER_OBJECT_LIMIT,
    _build_dependents_payload,
    _normalize_dependents_response,
)
from .schema import DependentEntry, Owner, RiskTag, SourceDescriptor


# ThoughtSpotClient ends a non-2xx response with SystemExit(1) (a BaseException),
# so a probe guarded by `except Exception` let an HTTP error abort the whole
# report instead of marking its row unchecked (PR #506 review, blocker 6).
_PROBE_ERRORS = (Exception, SystemExit)


def _probe_error_text(exc: BaseException) -> str:
    if isinstance(exc, SystemExit):
        return "API request failed (HTTP error details on stderr)"
    return str(exc)


def dependents_query_type_for(source: SourceDescriptor) -> str:
    """Map a SourceDescriptor.type to the type argument expected by
    POST /api/rest/2.0/metadata/search dependents query.

    Tables / Models / Views / Answers / Liveboards → LOGICAL_TABLE/LIVEBOARD/ANSWER
    Columns / Sets (cohorts)                       → LOGICAL_COLUMN
    """
    t = source.type
    if t == "LOGICAL_COLUMN":
        return "LOGICAL_COLUMN"
    if t == "LIVEBOARD":
        return "LIVEBOARD"
    if t == "ANSWER":
        return "ANSWER"
    # LOGICAL_TABLE covers tables, models, and views.
    return "LOGICAL_TABLE"


def walk_dependents(source: SourceDescriptor, client: ThoughtSpotClient) -> List[dict]:
    """Direct (one-hop) dependents for `source`. Returns the flat normalized list."""
    resp = client.post(
        "/api/rest/2.0/metadata/search",
        json=_build_dependents_payload([source.guid], dependents_query_type_for(source)),
    )
    return _normalize_dependents_response(resp.json())


@dataclass
class WalkRecord:
    """Where a walk is incomplete: the GUIDs asked for whose answer has a gap, by kind of gap.
    `classifier.dependents_gaps` decides what each one means for the verdict."""
    no_list: Set[str] = field(default_factory=set)       # the answer to the request was not a list
    unread: Set[str] = field(default_factory=set)        # absent from the answer, `no_list` included
    hidden: Set[str] = field(default_factory=set)        # has dependents not returned to this user
    truncated: Set[str] = field(default_factory=set)     # its list is at the limit asked for
    unwalked: Set[str] = field(default_factory=set)      # found at max_depth, so never asked


def fetch_level(
    client: ThoughtSpotClient,
    guids: List[str],
    qtype: str,
    record: Optional[WalkRecord] = None,
) -> List[dict]:
    """Direct dependents of `guids` (all of one query type), in one request. `record` collects
    each GUID whose answer is missing, withheld or at the limit."""
    resp = client.post(
        "/api/rest/2.0/metadata/search",
        json=_build_dependents_payload(guids, qtype),
    )
    body = resp.json()
    rows = _normalize_dependents_response(body)
    if record is not None:
        _record_level(record, guids, body, rows)
    return rows


def _record_level(record: WalkRecord, guids: List[str], body, rows: List[dict]) -> None:
    from ts_cli.sets.consumers import _dependents_hidden, _own_item

    if not isinstance(body, list):
        record.no_list.update(guids)
    items: Dict[str, List[dict]] = {}
    for item in body if isinstance(body, list) else []:
        items.setdefault(item.get("metadata_id") or item.get("identifier"), []).append(item)
    counts = Counter(row["source_guid"] for row in rows if row["raw_bucket"] != "FEEDBACK")
    for guid in guids:
        own = items.get(guid, [])
        if _own_item(own, guid) is None:
            record.unread.add(guid)
        # From every item, not the one `_own_item` gives: that needs the dependents map.
        if any(_dependents_hidden(item.get("dependent_objects") or {}) for item in own):
            record.hidden.add(guid)
        if counts[guid] >= DEPENDENTS_PER_OBJECT_LIMIT:
            record.truncated.add(guid)


def walk_dependents_recursive(
    source: SourceDescriptor,
    client: ThoughtSpotClient,
    *,
    max_depth: int = 3,
    record: Optional[WalkRecord] = None,
) -> List[dict]:
    """Walk dependents up to `max_depth` hops, deduped by GUID.

    Each output row carries a `hops` field indicating distance from source.
    GUIDs at each depth level are batched by query type to reduce API calls.
    `record` collects where the answers were incomplete.
    """
    seen: dict = {}            # guid -> row
    asked: Set[str] = set()
    frontier = [(source.guid, dependents_query_type_for(source), 0)]
    while frontier:
        current_depth = frontier[0][2]
        if current_depth >= max_depth:
            if record is not None:
                record.unwalked.update({f[0] for f in frontier} - asked)
            break
        level = []
        while frontier and frontier[0][2] == current_depth:
            level.append(frontier.pop(0))
        by_type: dict = {}
        for guid, qtype, _depth in level:
            by_type.setdefault(qtype, []).append(guid)
        for qtype, guids in by_type.items():
            asked.update(guids)
            for row in fetch_level(client, guids, qtype, record):
                if row["guid"] in seen:
                    continue
                row["hops"] = current_depth + 1
                seen[row["guid"]] = row
                next_type = _next_hop_type(row)
                if next_type is not None:
                    frontier.append((row["guid"], next_type, current_depth + 1))
    return list(seen.values())


def _next_hop_type(row: dict) -> Optional[str]:
    """Return the dependents-query type to use when walking through `row`.

    - Models, Views, Answers, Liveboards -> LOGICAL_TABLE / ANSWER / LIVEBOARD
    - Sets (COHORT bucket)               -> LOGICAL_COLUMN (queries the set as a column)
    - Feedback                           -> None (no further walk; feedback is a leaf)
    """
    t = row.get("type")
    bucket = row.get("raw_bucket")
    if bucket == "FEEDBACK":
        return None
    if bucket == "COHORT":
        return "LOGICAL_COLUMN"
    if t == "ANSWER":
        return "ANSWER"
    if t == "LIVEBOARD":
        return "LIVEBOARD"
    return "LOGICAL_TABLE"


def row_to_entry(row: dict) -> DependentEntry:
    """Convert a normalized dependents row into a DependentEntry.

    Owner is set from author_* fields when present.
    Modified-at is left as None here; tml_probes can fill it later.
    Risk is set to a placeholder LOW tag; the classifier replaces it.
    """
    author_id = row.get("author_id")
    author_name = row.get("author_display_name")
    owner = Owner(id=author_id, display_name=author_name) if author_id else None
    return DependentEntry(
        guid=row["guid"],
        name=row["name"],
        type=row["type"],
        subtype=None,
        via="v2_dependents",
        hops=row.get("hops", 1),
        owner=owner,
        modified_at=None,
        risk=RiskTag(tag="LOW", reason="placeholder — classifier overrides"),
    )
