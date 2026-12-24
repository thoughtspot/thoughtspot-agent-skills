"""ts_cli.report.reads — what a request asked for, against what came back.

A check that read less than it asked for must say so: a part that is missing from an answer
looks exactly like "nothing found". These helpers keep what was read and name what was not.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import yaml

from ts_cli.tml_common import export_item_doc
from .walker import _PROBE_ERRORS, _probe_error_text
from .wording import reasons_only, refusal, short, without_guid

EXPORT_PATH = "/api/rest/2.0/metadata/tml/export"
MISSING = "missing from ThoughtSpot's answer"
OBJECTS_PER_EXPORT = 50

# One object ThoughtSpot refuses makes it refuse the whole request, so a refused batch is asked
# for again in halves. This caps the requests one check spends on that, on top of its batches.
MAX_SPLIT_REQUESTS = 50

# How ThoughtSpot refuses an identifier that does not exist (HTTP 400). It gives the same code to
# other refusals (i.e. "No accessible metadata objects found"), so the text has to say it too.
_NOT_FOUND = re.compile(r"code\W{1,8}10002\b")
_NOT_EXIST = re.compile(r"\bdoes(?:n\S{1,6}t| not) exist\b", re.IGNORECASE)

# Documents the report's probes cannot read: they look for a Model under `model:`.
_UNREADABLE = {"worksheet": "exported in the older Worksheet format, which this report does not read",
               None: "its TML holds no object this report can read"}


def visibility_gap(client) -> Optional[str]:
    """Why nothing found is no proof that nothing exists, or None for an administrator.

    Only an administrator is shown every object in the Org. ThoughtSpot does not say what it
    leaves out of a listing, so a user who is not shown to be one cannot prove a column unused.
    """
    from ts_cli.date_formats.cluster import SESSION_USER, call
    from ts_cli.dependency.cascade import is_admin
    try:
        user, reason, _status = call(client, "GET", SESSION_USER)
        if isinstance(user, dict) and is_admin(user):
            return None
    except _PROBE_ERRORS as exc:
        reason = _probe_error_text(exc)
    return ("nothing was found, but this user is not shown to be an administrator, so what uses the "
            "column may be hidden from them" + (f" ({reason})" if reason else ""))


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
    return bool(_NOT_FOUND.search(text) and _NOT_EXIST.search(text)) and (guid is None or guid in text)


def batches_of(guids: List[str], size: int = OBJECTS_PER_EXPORT) -> List[List[str]]:
    return [guids[i:i + size] for i in range(0, len(guids), size)]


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
            out.unread[guids[0]] = without_guid(problem, guids[0])
    return out


def _try(client, path: str, body: dict) -> Tuple[Any, Optional[str]]:
    """One request: `(the answer's list, None)`, `(response, problem)` when it was refused, or
    `(None, problem)` when there was no usable response."""
    try:
        resp = client.post(path, json=body, raise_for_status=False)
        if not resp.ok:
            return resp, refusal(resp)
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
        unnamed = reasons_only(why for info, why in self.failed if not info.get("id"))
        out = {}
        for guid in asked:
            if guid not in kinds:
                out[guid] = failed.get(guid) or unnamed or MISSING
            elif kinds[guid] in _UNREADABLE:
                out[guid] = _UNREADABLE[kinds[guid]]
        return out


def _item_doc(item: Any, info: dict) -> Tuple[Optional[dict], Optional[str]]:
    """`(document, None)` or `(None, why)`. The reason leaves out the object's name, so that the
    same failure of many objects is one reason."""
    try:
        doc, why = export_item_doc(item)
    except (ValueError, yaml.YAMLError) as exc:
        return None, f"its TML could not be parsed ({type(exc).__name__})"
    label = f"{info.get('name') or info.get('id') or 'object'}: "
    return doc, why and short(why[len(label):] if why.startswith(label) else why)


def read_export(items: Iterable[Any]) -> ExportRead:
    """Parse a TML export's answer. An item can fail on its own inside an HTTP 200."""
    out, seen = ExportRead(), set()
    for item in items:
        info = (item.get("info") or {}) if isinstance(item, dict) else {}
        key = (info.get("id"), (info.get("type") or "").upper(), (info.get("filename") or "").lower())
        if key[0] and key in seen:
            continue
        doc, why = _item_doc(item, info)
        if why:
            out.failed.append((info, why))
            continue
        seen.add(key)
        out.documents.append(({**info, "id": info.get("id") or doc.get("guid")}, doc))
    return out
