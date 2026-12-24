"""ts_cli.report.reads — what a request asked for, against what came back.

A check that read less than it asked for must say so: a part that is missing from an answer
looks exactly like "nothing found". These helpers keep what was read and name what was not.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from ts_cli.client import format_http_error
from ts_cli.tml_common import export_item_doc
from .walker import _PROBE_ERRORS, _probe_error_text

EXPORT_PATH = "/api/rest/2.0/metadata/tml/export"
MISSING = "missing from ThoughtSpot's answer"

# One object ThoughtSpot refuses makes it refuse the whole request, so a refused batch is asked
# for again in halves. This caps the requests one check spends on that, on top of its batches.
MAX_SPLIT_REQUESTS = 50

# ThoughtSpot's error code for an identifier that does not exist (HTTP 400).
_NOT_FOUND = re.compile(r"code\W{1,8}10002\b")

# Documents the report's probes cannot read: they look for a Model under `model:`.
_UNREADABLE = {"worksheet": "exported in the older Worksheet format, which this report does not read",
               None: "its TML holds no object this report can read"}


class PartialRead(RuntimeError):
    """Part of what was asked for could not be read. `hits` holds what the rest gave."""

    def __init__(self, message: str, hits: List[dict]):
        super().__init__(message)
        self.hits = hits


def partial_hits(exc: BaseException) -> List[dict]:
    """What a failed check found before it failed."""
    return exc.hits if isinstance(exc, PartialRead) else []


def answer_list(resp) -> list:
    """The answer's list. Raises for any other shape, which would otherwise read as "none"."""
    body = resp.json()
    if not isinstance(body, list):
        raise RuntimeError("ThoughtSpot's answer was not a list")
    return body


def names_missing_object(resp, guid: Optional[str] = None) -> bool:
    """A refusal because an object does not exist. With `guid`, only when it names that one."""
    text = (resp.text or "") if resp.status_code == 400 else ""
    return bool(_NOT_FOUND.search(text)) and (guid is None or guid in text)


@dataclass
class BatchRead:
    """What `read_batches` got."""
    answers: List[Tuple[List[str], list]] = field(default_factory=list)   # (asked, answer)
    gone: Set[str] = field(default_factory=set)            # refused alone, as non-existent
    unread: Dict[str, str] = field(default_factory=dict)   # GUID -> why


def read_batches(client, path: str, body_for: Callable[[List[str]], dict],
                 batches: Iterable[List[str]], is_gone: Callable[[Any, str], bool]) -> BatchRead:
    """POST `body_for(guids)` for each batch. One refused with HTTP 400 is asked for again in
    halves, down to single objects, within MAX_SPLIT_REQUESTS. Any other failure (sign-in,
    server, network) would meet every request, so it ends the reading and leaves the rest unread.
    `is_gone(response, guid)` tells whether an object refused on its own does not exist.
    """
    out = BatchRead()
    queue = deque((list(b), False) for b in batches if b)
    splits = 0
    while queue:
        guids, is_split = queue.popleft()
        if is_split and splits >= MAX_SPLIT_REQUESTS:
            out.unread.update({g: f"not read within {MAX_SPLIT_REQUESTS} further requests"
                               for g in guids})
            continue
        splits += is_split
        resp, problem = _try(client, path, body_for(guids))
        if not problem:
            out.answers.append((guids, resp))
        elif resp is None or resp.status_code != 400:
            out.unread.update({g: problem for left in [guids] + [q[0] for q in queue]
                               for g in left})
            break
        elif len(guids) > 1:
            half = len(guids) // 2
            queue.extend([(guids[:half], True), (guids[half:], True)])
        elif is_gone(resp, guids[0]):
            out.gone.add(guids[0])
        else:
            out.unread[guids[0]] = problem
    return out


def _try(client, path: str, body: dict) -> Tuple[Any, Optional[str]]:
    """One request: `(the answer's list, None)`, `(response, problem)` when it was refused, or
    `(None, problem)` when there was no usable response."""
    try:
        resp = client.post(path, json=body, raise_for_status=False)
        if not resp.ok:
            return resp, format_http_error("POST", path, resp)
        return answer_list(resp), None
    except _PROBE_ERRORS as exc:
        return None, _probe_error_text(exc)


def object_type(doc: dict) -> Optional[str]:
    """The kind of object a TML document holds, or None when it holds no known kind."""
    from ts_cli.commands.tml import _TML_TYPE_KEYS
    return next((key for key in _TML_TYPE_KEYS if isinstance(doc.get(key), dict)), None)


def is_alias_info(info: dict) -> bool:
    return ("COLUMN_ALIAS" in (info.get("type") or "").upper()
            or "alias" in (info.get("filename") or "").lower())


@dataclass
class ExportRead:
    """What an export answer holds, each document once: two Models over one Table both bring it."""
    documents: List[Tuple[dict, dict]] = field(default_factory=list)   # (info, parsed TML)
    failed: List[Tuple[dict, str]] = field(default_factory=list)       # (info, why)

    def unread(self, asked: Iterable[str]) -> Dict[str, str]:
        """The objects asked for that have no document the probes can read: GUID -> why. An
        associated object that failed is not one of them, since nothing was asked about it."""
        kinds: Dict[Optional[str], Optional[str]] = {}
        for info, doc in self.documents:
            if object_type(doc) or not is_alias_info(info):
                kinds[info["id"]] = object_type(doc) or kinds.get(info["id"])
        failed = {info.get("id"): why for info, why in reversed(self.failed)}
        unnamed = "; ".join(why for info, why in self.failed if not info.get("id"))
        out = {}
        for guid in asked:
            if guid not in kinds:
                out[guid] = failed.get(guid) or unnamed or MISSING
            elif kinds[guid] in _UNREADABLE:
                out[guid] = _UNREADABLE[kinds[guid]]
        return out


def read_export(items: Iterable[Any]) -> ExportRead:
    """Parse a TML export's answer. An item can fail on its own inside an HTTP 200."""
    out, seen = ExportRead(), set()
    for item in items:
        info = (item.get("info") or {}) if isinstance(item, dict) else {}
        key = (info.get("id"), (info.get("type") or "").upper(), (info.get("filename") or "").lower())
        if key[0] and key in seen:
            continue
        doc, why = export_item_doc(item)
        if why:
            out.failed.append((info, why))
            continue
        seen.add(key)
        out.documents.append(({**info, "id": info.get("id") or doc.get("guid")}, doc))
    return out
