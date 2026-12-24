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

# One object ThoughtSpot refuses makes it refuse the whole request, with one of these statuses.
# The rest is then asked for again: without the object, when the refusal says which one does not
# exist, or else in halves. The first settles one object a request. The second is capped for each
# check, on top of its batches: 29 refused among 108 in one request take up to 178.
_REFUSED = (400, 404)
MAX_SPLIT_REQUESTS = 200

# The two ways ThoughtSpot refuses an identifier that does not exist. It gives code 10002 to other
# refusals too (i.e. "No accessible metadata objects found"), so the text has to say it as well.
_CODE_10002 = re.compile(r"code\W{1,8}10002\b")
_NOT_EXIST = re.compile(r"\bdoes(?:n\S{1,6}t| not) exist\b", re.IGNORECASE)
_CODE_13003 = re.compile(r"code\W{1,8}13003\b")
_UNABLE_TO_FIND = r"\bUnable to find object corresponding to the guid\s*:\s*"

# Documents the report's probes cannot read: they look for a Model under `model:`.
_UNREADABLE = {"worksheet": "exported in the older Worksheet format, which this report does not read",
               None: "its TML holds no object this report can read"}


def visibility_gap(client) -> Tuple[Optional[str], Any]:
    """`(gap, id of the signed-in Org)`. The gap is why nothing found is no proof that nothing
    exists, or None for an administrator. The id is None when it is not known.

    Only an administrator is shown every object in the Org. ThoughtSpot does not say what it
    leaves out of a listing, so a user who is not shown to be one cannot prove a column unused.
    """
    from ts_cli.date_formats.cluster import SESSION_USER, call
    from ts_cli.dependency.cascade import is_admin
    signed_in = None
    try:
        user, reason, _status = call(client, "GET", SESSION_USER)
        user = user if isinstance(user, dict) else {}
        org = user.get("current_org")
        signed_in = org.get("id") if isinstance(org, dict) else None
        if is_admin(user):
            return None, signed_in
    except _PROBE_ERRORS as exc:
        reason = _probe_error_text(exc)
    return ("this user is not shown to be an administrator, so what uses the column may be hidden "
            "from them" + (f" ({reason})" if reason else "")), signed_in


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


def says_missing_object(resp) -> bool:
    """A refusal with code 10002 because an object does not exist, whether it names one or not.
    Only proof about an object that was the only one asked for."""
    text = (resp.text or "") if resp.status_code in _REFUSED else ""
    return bool(_CODE_10002.search(text) and _NOT_EXIST.search(text))


def names_missing_object(resp, guid: str) -> bool:
    """A refusal, in either form, that says this object does not exist."""
    text = (resp.text or "") if resp.status_code in _REFUSED else ""
    named = rf"(?<![\w-]){re.escape(guid)}(?![\w-])"
    if _CODE_13003.search(text):
        return bool(re.search(_UNABLE_TO_FIND + named, text))
    return says_missing_object(resp) and bool(re.search(named, text))


def batches_of(guids: List[str], size: int = OBJECTS_PER_EXPORT) -> List[List[str]]:
    return [guids[i:i + size] for i in range(0, len(guids), size)]


@dataclass
class BatchRead:
    """What `read_batches` got."""
    answers: List[Tuple[List[str], list]] = field(default_factory=list)   # (asked, answer)
    gone: Set[str] = field(default_factory=set)            # refused as non-existent
    unread: Dict[str, str] = field(default_factory=dict)   # GUID -> why


def read_batches(client, path: str, body_for: Callable[[List[str]], dict],
                 batches: Iterable[List[str]], is_gone: Callable[[Any, str], bool]) -> BatchRead:
    """POST `body_for(guids)` for each batch, one after the other. One refused with HTTP 400 or 404
    is asked for again without the object it says does not exist, or else in halves, down to
    single objects, within MAX_SPLIT_REQUESTS. Any other failure (sign-in, server, network) would
    meet every request, so it ends the reading and leaves the rest unread.
    `is_gone(response, guid)` tells whether an object that was refused on its own, or is named as
    missing, does not exist. Otherwise it is unread.
    """
    out = BatchRead()
    queue = deque((list(batch), False) for batch in batches if batch)
    halves = 0
    while queue:
        guids, is_half = queue.popleft()
        if is_half and halves >= MAX_SPLIT_REQUESTS:
            out.unread.update({g: f"not read within {MAX_SPLIT_REQUESTS} further requests"
                               for g in guids})
            continue
        halves += is_half
        resp, problem = _try(client, path, body_for(guids))
        if not problem:
            out.answers.append((guids, resp))
        elif resp is None or resp.status_code not in _REFUSED:
            out.unread.update({g: problem for left in [guids] + [q[0] for q in queue]
                               for g in left})
            break
        else:
            queue.extend(_after_refusal(out, guids, resp, problem, is_gone))
    return out


def _after_refusal(out: BatchRead, guids: List[str], resp, problem: str, is_gone) -> List[tuple]:
    """What to ask for next, as `(GUIDs, whether they are a half)`. Puts the object that caused the
    refusal in `out`: the only one asked for, or the only one that the refusal names as missing."""
    causes = guids if len(guids) == 1 else [g for g in guids if names_missing_object(resp, g)]
    if len(causes) != 1:
        half = len(guids) // 2
        return [(guids[:half], True), (guids[half:], True)]
    cause = causes[0]
    if is_gone(resp, cause):
        out.gone.add(cause)
    else:
        out.unread[cause] = without_guid(problem, cause)
    rest = [g for g in guids if g != cause]
    return [(rest, False)] if rest else []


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
