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
from .wording import refusal

SEARCH_PATH = "/api/rest/2.0/metadata/search"

# Objects one dependents request asks about. Each can bring DEPENDENTS_PER_OBJECT_LIMIT rows.
OBJECTS_PER_REQUEST = 100

# ThoughtSpotClient ends a non-2xx response with SystemExit(1) (a BaseException),
# so a probe guarded by `except Exception` let an HTTP error abort the whole
# report instead of marking its row unchecked (PR #506 review, blocker 6).
_PROBE_ERRORS = (Exception, SystemExit)


def _probe_error_text(exc: BaseException) -> str:
    """Why a check failed; never empty, since an empty reason would read as "no problem"."""
    if isinstance(exc, SystemExit):
        return "API request failed (HTTP error details on stderr)"
    return str(exc) or type(exc).__name__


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
        SEARCH_PATH,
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
    failed: Dict[str, str] = field(default_factory=dict)     # its request failed: GUID -> why
    stopped: str = ""       # why no more requests are sent: one got no answer


def fetch_level(
    client: ThoughtSpotClient,
    guids: List[str],
    qtype: str,
    record: Optional[WalkRecord] = None,
) -> List[dict]:
    """Direct dependents of `guids` (all of one query type). `record` collects each GUID whose
    answer is missing, withheld or at the limit, and each whose request failed. Without a
    `record` a failure raises, since nothing would tell the caller about it.

    A refused request costs only the objects it asked for. One that got no answer cost minutes of
    retries, so it ends the walk. A refused credential is not a gap: it ends the command.
    """
    rows: List[dict] = []
    for start in range(0, len(guids), OBJECTS_PER_REQUEST):
        batch = guids[start:start + OBJECTS_PER_REQUEST]
        if record is not None and record.stopped:
            record.failed.update(dict.fromkeys(batch, record.stopped))
            continue
        try:
            rows += _fetch_batch(client, batch, qtype, record)
        except _PROBE_ERRORS as exc:
            _keep_failure(exc, batch, record)
    return rows


class _Refused(RuntimeError):
    """ThoughtSpot answered a dependents request with an error."""


def _fetch_batch(client, guids: List[str], qtype: str, record: Optional[WalkRecord]) -> List[dict]:
    resp = client.post(SEARCH_PATH, json=_build_dependents_payload(guids, qtype),
                       raise_for_status=False)
    if resp.status_code == 401:     # after the client's own second sign-in
        from ts_cli.date_formats.cluster import REFRESH_HINT
        raise SystemExit(f"Authentication failed: POST {SEARCH_PATH} answered HTTP 401, so the "
                         f"credential was refused; {REFRESH_HINT}.")
    if not resp.ok:
        raise _Refused(refusal(resp))
    body = resp.json()
    rows = _normalize_dependents_response(body)
    if record is not None:
        _record_level(record, guids, body, rows)
    return rows


def _keep_failure(exc: BaseException, guids: List[str], record: Optional[WalkRecord]) -> None:
    """Record a failed request, or raise it again: a credential failure, or no `record`."""
    from ts_cli.date_formats.cluster import raise_if_auth_failure

    raise_if_auth_failure(exc)
    if record is None:
        raise exc
    why = _probe_error_text(exc)
    record.failed.update(dict.fromkeys(guids, why))
    if isinstance(exc, SystemExit):     # how the client reports that its retries got no answer
        record.stopped = why


def _record_level(record: WalkRecord, guids: List[str], body, rows: List[dict]) -> None:
    from ts_cli.sets.consumers import _own_item

    if not isinstance(body, list):
        record.no_list.update(guids)
    items: Dict[str, List[dict]] = {}
    for item in body if isinstance(body, list) else []:
        items.setdefault(item.get("metadata_id") or item.get("identifier"), []).append(item)
    counts = Counter(row["source_guid"] for row in rows if row["raw_bucket"] != "FEEDBACK")
    listed = {row["source_guid"] for row in rows}
    for guid in guids:
        own = items.get(guid, [])
        if _own_item(own, guid) is None:
            record.unread.add(guid)
        if any(_withheld(item.get("dependent_objects") or {}, guid in listed) for item in own):
            record.hidden.add(guid)
        if counts[guid] >= DEPENDENTS_PER_OBJECT_LIMIT:
            record.truncated.add(guid)


def _withheld(told: dict, has_rows: bool) -> bool:
    """Dependents exist and this user was not given them. An answer that says so and lists none
    cannot be trusted, whatever its other flag."""
    from ts_cli.sets.consumers import _dependents_hidden

    return _dependents_hidden(told) or bool(told.get("hasInaccessibleDependents") and not has_rows)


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
