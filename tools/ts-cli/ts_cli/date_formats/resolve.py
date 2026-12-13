"""How the date-format scan reads the objects in scope: their listing, their exported TML,
and the warehouses behind each one. The cluster itself (version, administrator, connections)
is read in cluster.py.

Every request here is a read, and each failure is a reason the scan reports (`notes`,
`gaps`, `skipped`), so nothing unread is dropped, except an authentication failure while
the client gets a token, which stops the scan (`cluster.raise_if_auth_failure`). A reason names the
status and the path, never a response body.

Exports send `edoc_format: YAML` (`formattype` is ignored, BL-567) and keep each `edoc`
exactly as received: the corrected TML is that text with its format literals changed
(rewrite.py). A batch that fails as a whole (an HTTP error, a timeout, a body that is
not a list) is retried one object at a time.

Warehouses (`Warehouses`) answer a pair: the sorted warehouse types, and whether every
source behind the object was read.

- A Model's or a Worksheet's: those of each source its `model_tables[]` or `tables[]`
  names. A ref with an `fqn` is found by that GUID among the objects read and the Table
  documents of every associated export so far, else exported on its own; a ref without
  one is the one Table of that exact name in the object's own export. A Table gives its
  connection's warehouse; a View, Model or Worksheet gives its own warehouses, read the
  same way (a cycle stops, incomplete). A source still unread, on a connection the search
  did not return, or of any other type, is a gap.
- A View's: those of the Models and Worksheets its `tables[]` names.
- An Answer's, Liveboard visualization's or Set's: those of the objects its `tables[]`
  names. A ref with an `fqn` is resolved by that GUID alone, with no fallback (one the
  scan has not read costs an associated export); a ref without one by `obj_id`, then by
  exact name (or `id`), among the objects read. A name or `obj_id` matching several
  objects takes them all, so BigQuery decides when any is (rules.rate's worst case). A
  ref that resolves to nothing is incomplete.

The scan rates an incomplete answer as BigQuery when any type it read is BigQuery, else
as unknown, never as the narrower set it read (scan.py).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import yaml

from ts_cli.commands.tml import strip_nonprintable
from ts_cli.date_formats.cluster import Connections, call, text
from ts_cli.date_formats.locate import object_kind, source_model_refs
from ts_cli.date_formats.yaml_text import load as load_yaml
from ts_cli.paged_search import PagedSearchError, search_pages
from ts_cli.tml_common import export_item_doc

METADATA_SEARCH = "/api/rest/2.0/metadata/search"
TML_EXPORT = "/api/rest/2.0/metadata/tml/export"

LOGICAL_KINDS = frozenset({"MODEL", "WORKSHEET", "VIEW"})
#: Objects a batch export asks for at once; an associated export asks for one, so every
#: document it returns belongs to that object.
EXPORT_BATCH = 50
_ROOTS = ("model", "worksheet", "view", "answer", "liveboard", "cohort", "table", "sql_view")
_TABLE_ROOTS = ("table", "sql_view")

Log = Callable[[str], None]
#: (sorted warehouse types, whether every source behind the object was read)
Behind = Tuple[List[str], bool]


# ---------------------------------------------------------------------------------
# Listing and exporting
# ---------------------------------------------------------------------------------

def list_objects(client: Any, metadata: dict) -> Tuple[List[dict], Optional[str]]:
    """`([{guid, name, author}], None)` for every `metadata/search` match of one
    `metadata[]` filter, paged (`author` is the header's `authorName`); `([], reason)`
    when the search failed.

    `include_incomplete_objects` lists an object whose sources are broken too: its
    formulas still hold formats (as `ts dependency` does). Hidden objects stay out: a
    hidden Answer is a Liveboard visualization's own answer, which the scan reads through
    its Liveboard, so listing it would count each of its findings twice."""
    def page(body: dict) -> Any:
        data, reason, _ = call(client, "POST", METADATA_SEARCH, json=body, timeout=300)
        if reason:
            raise PagedSearchError(reason)
        return data.get("metadata") if isinstance(data, dict) else data
    try:
        rows = search_pages(page, {"metadata": [metadata], "include_incomplete_objects": True},
                            200, id_key="metadata_id", what="metadata/search",
                            items="objects")
    except PagedSearchError as exc:
        return [], str(exc)
    return [{"guid": r["metadata_id"], "name": r.get("metadata_name"),
             "author": _author(r)} for r in rows
            if isinstance(r.get("metadata_id"), str) and r["metadata_id"]], None


def _author(row: dict) -> Optional[str]:
    header = row.get("metadata_header")
    return text(header.get("authorName")) if isinstance(header, dict) else None


def object_header(client: Any, guid: str) -> Optional[dict]:
    """`{guid, name, author, type}` of one object by GUID (`metadata_type` as `type`), or
    None when the search fails or finds nothing. One GUID a request: an unknown GUID
    fails the whole request (HTTP 400, "Specify the metadata_type", live 2026-12-13).
    An exact lookup, so the default page size holds the answer: no paging."""
    data, reason, _ = call(client, "POST", METADATA_SEARCH, timeout=60, json={
        "metadata": [{"identifier": guid}], "include_incomplete_objects": True,
        "include_hidden_objects": True})
    rows = data.get("metadata") if isinstance(data, dict) else data
    row = rows[0] if not reason and isinstance(rows, list) and rows \
        and isinstance(rows[0], dict) else None
    if row is None:
        return None
    return {"guid": guid, "name": text(row.get("metadata_name")), "author": _author(row),
            "type": text(row.get("metadata_type"))}


@dataclass
class Exported:
    guid: str
    kind: Optional[str]      # locate.object_kind of the document; None for another type
    name: Optional[str]
    text: str                # the edoc exactly as exported
    doc: dict
    related: List[dict]      # the other documents of an associated export
    errors: List[str] = field(default_factory=list)  # its items that held no document


@dataclass
class _Item:
    keys: Set[str]            # the item's `info.id` and its document's `guid`
    name: Optional[str]       # the item's `info.name`
    text: Optional[str]
    doc: Optional[dict]
    reason: Optional[str]


def doc_name(doc: dict) -> Optional[str]:
    """The `name` under a document's root key."""
    for root in _ROOTS:
        body = doc.get(root)
        if isinstance(body, dict) and body.get("name") is not None:
            return str(body["name"])
    return None


def _load_edoc(edoc: str) -> Any:
    """The export parsed as it came, with the scan's loader (yaml_text.py: `=` is a
    string); only if that fails, after parse_edoc's cleanup. The cleanup drops every
    character past U+FFFD, so a value opening with an emoji (`name: 🔷 'a' b`) becomes a
    quoted string followed by text, which does not parse; the raw text does."""
    try:
        return load_yaml(edoc)
    except yaml.YAMLError:
        return load_yaml(strip_nonprintable(edoc))


def _parse_item(item: Any) -> _Item:
    if not isinstance(item, dict):
        return _Item(set(), None, None, None, "the export returned an item that is not an object")
    info = item.get("info") if isinstance(item.get("info"), dict) else {}
    status = info.get("status") if isinstance(info.get("status"), dict) else {}
    edoc = item.get("edoc")
    keys = {info["id"]} if isinstance(info.get("id"), str) else set()
    name = text(info.get("name"))
    if (status.get("status_code") not in (None, "OK") or not isinstance(edoc, str)
            or not edoc.strip()):
        why = export_item_doc(item)[1] if not isinstance(edoc, dict) else None
        return _Item(keys, name, None, None, why or "the export returned no TML text")
    try:
        doc = _load_edoc(edoc)
    except yaml.YAMLError as exc:
        problem = getattr(exc, "problem", None) or type(exc).__name__
        return _Item(keys, name, edoc, None, f"the exported TML does not parse: {problem}")
    if not isinstance(doc, dict):
        return _Item(keys, name, edoc, None, "the exported TML is not a mapping")
    if isinstance(doc.get("guid"), str):
        keys.add(doc["guid"])
    return _Item(keys, name, edoc, doc, None)


def _item_for(items: List[_Item], guid: str, alone: bool) -> Optional[_Item]:
    """The item of `guid`: the one carrying its id or GUID; for a request of one object,
    else its first item when that item names no object at all."""
    mine = next((i for i in items if guid in i.keys), None)
    if mine is None and alone and items and not items[0].keys:
        return items[0]
    return mine


def _error(item: _Item) -> str:
    """An item's reason, led by its name once (`export_item_doc`'s reasons already are)."""
    label = item.name or ", ".join(sorted(item.keys)) or "an item"
    reason = item.reason or ""
    return reason if reason.startswith(f"{label}:") else f"{label}: {reason}"


def _match(items: List[_Item], guids: List[str]) -> Tuple[List[Exported], Dict[str, str]]:
    out: List[Exported] = []
    failed: Dict[str, str] = {}
    alone = len(guids) == 1
    for guid in guids:
        item = _item_for(items, guid, alone)
        if item is None or item.reason:
            failed[guid] = item.reason if item else "the export returned no TML for this object"
            continue
        others = [i for i in items if i is not item] if alone else []
        errors = [_error(i) for i in others if i.reason]
        out.append(Exported(guid, object_kind(item.doc), doc_name(item.doc), item.text,
                            item.doc, [i.doc for i in others if i.doc is not None], errors))
    return out, failed


def _export_request(client: Any, guids: List[str], associated: bool
                    ) -> Tuple[List[Exported], Dict[str, str], bool]:
    """`(exported, {guid: reason}, whether the request failed as a whole)`."""
    body: Dict[str, Any] = {"metadata": [{"identifier": g} for g in guids],
                            "export_fqn": True, "edoc_format": "YAML"}
    if associated:
        body["export_associated"] = True
    data, reason, _ = call(client, "POST", TML_EXPORT, json=body, timeout=300)
    if reason is None and not isinstance(data, list):
        reason = "the export answered something other than a list"
    if reason:
        return [], {g: reason for g in guids}, True
    out, failed = _match([_parse_item(i) for i in data], guids)
    return out, failed, False


def export_objects(client: Any, guids: Iterable[str], *, associated: bool,
                   log: Log) -> Tuple[List[Exported], Dict[str, str]]:
    """`(exported, {guid: reason})` for `guids`: an associated export one object a
    request, else EXPORT_BATCH a request; a batch that fails as a whole (one deleted
    object fails it with a 400; a timeout, a 5xx or a 413 fails it too) is retried one
    object at a time, so one unreadable object does not take its neighbours with it."""
    guids = list(dict.fromkeys(guids))
    size = 1 if associated else EXPORT_BATCH
    exported: List[Exported] = []
    failed: Dict[str, str] = {}
    for start in range(0, len(guids), size):
        batch = guids[start:start + size]
        got, bad, whole = _export_request(client, batch, associated)
        if whole and len(batch) > 1:
            log(f"Export of {len(batch)} objects failed ({bad[batch[0]]}); retrying them "
                "one at a time")
            got, bad = [], {}
            for guid in batch:
                one, one_bad, _ = _export_request(client, [guid], associated)
                got += one
                bad.update(one_bad)
        exported += got
        failed.update(bad)
    return exported, failed


# ---------------------------------------------------------------------------------
# Warehouses
# ---------------------------------------------------------------------------------

def _obj_ids(doc: dict) -> Set[str]:
    """The `obj_id` a document carries at its top level or under its root key."""
    holders = [doc] + [doc.get(root) for root in _ROOTS]
    return {h["obj_id"] for h in holders
            if isinstance(h, dict) and isinstance(h.get("obj_id"), str) and h["obj_id"]}


def _is_table(doc: Any) -> bool:
    return isinstance(doc, dict) and any(isinstance(doc.get(r), dict) for r in _TABLE_ROOTS)


def _table_refs(doc: dict) -> List[dict]:
    """A Model's `model_tables[]` or a Worksheet's `tables[]`."""
    body, key = (doc.get("model"), "model_tables") if "model" in doc else \
        (doc.get("worksheet"), "tables")
    refs = body.get(key) if isinstance(body, dict) else None
    return [r for r in refs if isinstance(r, dict)] if isinstance(refs, list) else []


class Warehouses:
    """The warehouse types behind each Model, Worksheet and View the scan meets, and
    what the scan could not read on the way: `gaps` (each leaves an answer incomplete)
    and `notes` (items an associated export returned no document for)."""

    def __init__(self, client: Any, connections: Connections, log: Log):
        self._client, self._connections, self._log = client, connections, log
        self._objects: Dict[str, Tuple[dict, List[dict]]] = {}
        self._tables: Dict[str, Optional[dict]] = {}   # Table GUID -> doc; None: unread
        self._cache: Dict[str, Behind] = {}
        self._tried: Set[str] = set()
        self._by_obj_id: Dict[str, Set[str]] = defaultdict(set)
        self._by_name: Dict[str, Set[str]] = defaultdict(set)
        self._gaps: Dict[Tuple[str, str], str] = {}
        self._notes: Dict[str, None] = {}

    @property
    def gaps(self) -> List[str]:
        return list(self._gaps.values())

    @property
    def notes(self) -> List[str]:
        return list(self._notes)

    def add_name(self, guid: str, name: Optional[str]) -> None:
        """A listed object, known by name before (or without) its export."""
        if name:
            self._by_name[name].add(guid)

    def add(self, guid: str, doc: dict, related: List[dict],
            errors: Iterable[str] = ()) -> None:
        """An exported object with the documents of its associated export, and the
        items of that export that held no document."""
        self._objects[guid] = (doc, list(related))
        self.add_name(guid, doc_name(doc))
        for obj_id in _obj_ids(doc):
            self._by_obj_id[obj_id].add(guid)
        for other in related:
            if _is_table(other) and isinstance(other.get("guid"), str):
                self._tables.setdefault(other["guid"], other)
        for error in errors:
            self._notes[f"the associated export of {doc_name(doc) or guid} ({guid}) "
                        f"returned no TML for {error}"] = None

    def kind_of(self, guid: Optional[str]) -> Optional[str]:
        """The kind of an object already read, without reading it."""
        entry = self._objects.get(guid) if guid else None
        return object_kind(entry[0]) if entry else None

    def _table_type(self, doc: dict) -> Optional[str]:
        """The warehouse type of a Table's (or SQL View's) connection: by its `fqn`, else
        by its name; None, with a gap, for a connection the search did not return."""
        for root in _TABLE_ROOTS:
            body = doc.get(root)
            if not isinstance(body, dict):
                continue
            conn = body.get("connection") if isinstance(body.get("connection"), dict) else {}
            fqn, name = text(conn.get("fqn")), text(conn.get("name"))
            kind = (self._connections.by_id.get(fqn) if fqn else None) or \
                (self._connections.by_name.get(name) if name else None)
            known = self._connections.by_id or self._connections.by_name
            if kind is None and known:        # with no connection map, that is the gap
                self._gaps.setdefault(("connection", fqn or name or ""), (
                    f"connection {name or fqn or '(none named)'} of Table {body.get('name')} is "
                    "not among those the connection search returned, so the warehouse of each "
                    "Table on it is unknown"))
            return kind
        return None

    def _table(self, ref: dict, owner: str, related: List[dict]) -> Optional[dict]:
        """The document of a source `owner` names: by its GUID among the objects read and
        every associated export so far, else exported alone; with no GUID, the one Table
        of its name in the owner's own export. None, with a gap, when there is none."""
        guid, name = text(ref.get("fqn")), ref.get("name")
        if guid in self._objects:
            return self._objects[guid][0]
        if guid is None:
            same = [d for d in related if _is_table(d) and doc_name(d) == name]
            if len(same) != 1:
                self._gaps.setdefault(("ref", f"{owner}/{name}"), (
                    f"Table {name} of {owner} has no GUID and is not one Table of its export, "
                    "so its warehouse is unknown"))
            return same[0] if len(same) == 1 else None
        if guid not in self._tables:
            got, failed = export_objects(self._client, [guid], associated=False,
                                         log=self._log)
            self._tables[guid] = got[0].doc if got else None
            if not got:
                self._gaps.setdefault(("table", guid), (
                    f"Table {guid}, which {owner} uses, could not be read ({failed.get(guid)}), "
                    "so its warehouse is unknown"))
        return self._tables[guid]

    def _source(self, ref: dict, owner: str, related: List[dict], seen: frozenset) -> Behind:
        """The warehouses behind one source a Model or a Worksheet names: a Table's
        connection, or a View's, Model's or Worksheet's own warehouses."""
        doc = self._table(ref, owner, related)
        if doc is None:
            return [], False
        if _is_table(doc):
            kind = self._table_type(doc)
            return ([kind] if kind else []), kind is not None
        guid = text(ref.get("fqn")) or text(doc.get("guid"))
        if object_kind(doc) in LOGICAL_KINDS and guid:
            return self.of_object(guid, seen)
        self._gaps.setdefault(("source", f"{owner}/{guid}"), (
            f"{doc_name(doc) or guid}, a source of {owner}, is not a Table, View, Model or "
            "Worksheet, so its warehouse is unknown"))
        return [], False

    def _of_tables(self, guid: str, doc: dict, related: List[dict], seen: frozenset) -> Behind:
        """A Model's or a Worksheet's warehouses, from each source it names (or, naming
        none, each Table of its export)."""
        owner = f"{doc_name(doc) or guid} ({guid})"
        refs = _table_refs(doc)
        if not refs:
            kinds = [self._table_type(d) for d in related if _is_table(d)]
            return sorted({k for k in kinds if k}), bool(kinds) and all(kinds)
        types: Set[str] = set()
        complete = True
        for ref in refs:
            found, ok = self._source(ref, owner, related, seen)
            types.update(found)
            complete = complete and ok
        return sorted(types), complete

    def _fetch(self, guid: str) -> Optional[Tuple[dict, List[dict]]]:
        if guid not in self._objects and guid not in self._tried:
            self._tried.add(guid)
            got, failed = export_objects(self._client, [guid], associated=True, log=self._log)
            if got:
                self.add(guid, got[0].doc, got[0].related, got[0].errors)
            else:
                self._gaps.setdefault(("object", guid), (
                    f"{guid}, which a formula's object sits on, could not be read "
                    f"({failed.get(guid)}), so its warehouse is unknown"))
                self._log(f"Could not read {guid}: {failed.get(guid)}")
        return self._objects.get(guid)

    def of_object(self, guid: str, _seen: frozenset = frozenset()) -> Behind:
        """The warehouses behind a Model, Worksheet, View or Table (module docstring)."""
        if guid in self._cache:
            return self._cache[guid]
        entry = None if guid in _seen else self._fetch(guid)
        if entry is None:
            return [], False
        doc, related = entry
        kind = object_kind(doc)
        if kind in ("MODEL", "WORKSHEET"):
            found = self._of_tables(guid, doc, related, _seen | {guid})
        elif kind == "VIEW":
            found = self.of_refs(source_model_refs(doc), _seen | {guid})
        else:
            own = self._table_type(doc) if _is_table(doc) else None
            found = ([own] if own else [], own is not None)
        self._cache[guid] = found
        return found

    def resolve(self, ref: Dict[str, Optional[str]]) -> List[str]:
        """The GUIDs a `tables[]` ref names: its `fqn` alone when it has one; else the
        objects with its `obj_id`; else those with its exact `name` (or `id`)."""
        if ref.get("fqn"):
            return [ref["fqn"]]
        for key, index in (("obj_id", self._by_obj_id), ("name", self._by_name),
                           ("id", self._by_name)):
            value = ref.get(key)
            if value and index.get(value):
                return sorted(index[value])
        return []

    def of_refs(self, refs: Iterable[Dict[str, Optional[str]]],
                _seen: frozenset = frozenset()) -> Behind:
        """The warehouses behind every object the refs name; incomplete when a ref
        resolves to nothing, or to an object whose own answer is incomplete."""
        refs = list(refs)
        types: Set[str] = set()
        complete = bool(refs)
        for ref in refs:
            guids = self.resolve(ref)
            if not guids:
                complete = False
                label = (ref.get("name") or ref.get("id") or ref.get("obj_id")
                         or "a source with no name")
                self._gaps.setdefault(("unresolved", str(label)), (
                    f"{label} is named as a formula's source but matches no object the scan "
                    "read, so its warehouse is unknown"))
            for guid in guids:
                found, ok = self.of_object(guid, _seen)
                types.update(found)
                complete = complete and ok
        return sorted(types), complete
