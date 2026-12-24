"""ts_cli.report.source_table — uses of a source that no dependents list shows.

Live 2026-12-24: a join between two Tables makes neither a dependent of the other, so the joins
come from the source Table's own details. A security rule on another Table can reach this one
through such a join, so the Tables joined to it are exported too. A rule further away, on a Table
that no export here brings, is not found: the 'RLS rules' row says so.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from ts_cli.publish_plan import published_org_ids
from . import tml_probes
from .reads import EXPORT_PATH, answer_list, batches_of, object_type, read_batches, read_export
from .walker import _PROBE_ERRORS, SEARCH_PATH, _probe_error_text
from .wording import capped, refusal

_SIDES = ("relationships", "destinationRelationships")    # joins it declares, joins to it


@dataclass
class TableJoin:
    name: str
    owner: str          # the Table that declares it
    others: Set[str]    # the Tables it joins the source to; empty for a join to itself
    columns: Set[str]   # GUIDs of the columns it joins on, at both ends


@dataclass
class TableUses:
    """What was read about the source Table and the Tables around it."""
    guid: Optional[str] = None
    name: str = ""                      # as its TML gives it, which is what other TML refers to
    # What Table-level TML and SQL may call the source column; empty for a whole Table.
    column_names: List[str] = field(default_factory=list)
    name_gap: Optional[str] = None      # why the column's warehouse name is unknown
    currency: List[str] = field(default_factory=list)       # columns in the source's currency
    documents: Dict[str, dict] = field(default_factory=dict)    # every Table's TML, by GUID
    names: Dict[str, str] = field(default_factory=dict)     # names of the other Tables
    joins: List[Tuple[str, str]] = field(default_factory=list)  # (join, other Table's name or GUID)
    joins_gap: Optional[str] = None     # why the joins, or their columns, are unknown
    details_gap: Optional[str] = None   # why the Tables around it are unknown
    unread: Dict[str, str] = field(default_factory=dict)    # Tables whose rules were not read
    orgs: Set[str] = field(default_factory=set)     # ids of the Orgs that have the source Table

    @property
    def rls_gap(self) -> bool:
        """A security rule on a Table joined to this one may have gone unseen."""
        return bool(self.details_gap or self.unread)

    def published_elsewhere(self, signed_in=None) -> Optional[str]:
        """That Orgs other than the signed-in one have the source Table, or None. When the
        signed-in Org is not known it counts as one of `orgs`, since it shows the Table."""
        others = len(self.orgs) - 1 if signed_in is None else len(self.orgs - {str(signed_in)})
        if others < 1:
            return None
        return (f"Table {self.name!r} is published, so {others} other Org(s) can use it too, and use "
                "there is not visible to this report")


def read_own_document(uses: TableUses, doc: dict, column: Optional[str]) -> None:
    """The source Table's own TML: the source column's warehouse name and currency uses."""
    uses.name = doc["table"].get("name") or uses.name
    if column is None:
        return
    warehouse = tml_probes.warehouse_name(doc, column)
    if warehouse:
        uses.name_gap = None
        uses.column_names = [column] + [warehouse] * (warehouse != column)
    else:
        uses.name_gap = "the Table's TML gives none"
    uses.currency = [c for c in tml_probes.find_currency_uses(doc, uses.column_names)
                     if c != column]


def table_joins(detail: dict, table_guid: str) -> List[TableJoin]:
    """The joins in a Table's `metadata_detail`. Raises when they do not have the known shape,
    which would otherwise read as "no joins"."""
    if not isinstance(detail, dict) or not any(
            isinstance(detail.get(key), list) for key in ("columns", *_SIDES)):
        raise RuntimeError("ThoughtSpot's answer holds no details of the Table")
    return [_table_join(entry, table_guid) for side in _SIDES for entry in detail.get(side) or []]


def _table_join(entry: dict, table_guid: str) -> TableJoin:
    ends = {entry.get(key) for key in ("sourceTable", "destinationTable")} \
        if isinstance(entry, dict) else {None}
    if None in ends:
        raise RuntimeError("ThoughtSpot's answer lists a join without its Tables")
    header = entry.get("header") or {}
    columns = {guid for key in ("sourceColumns", "targetColumns") for guid in entry.get(key) or []}
    for pair in (entry.get("content") or {}).get("relationships") or []:
        columns |= {pair.get("sourceColumn"), pair.get("destinationColumn")}
    return TableJoin(name=header.get("name") or "unnamed",
                     owner=header.get("owner") or entry["sourceTable"],
                     others=ends - {table_guid}, columns=columns - {None})


def _orgs(header: Optional[dict]) -> Set[str]:
    """Ids of the Orgs that have the Table, as text: its own and those it is published to. A header
    without `orgIds` comes from a cluster without Orgs, so that Table counts as not published.
    Raises when there is no header, which would otherwise read as "not published"."""
    if not isinstance(header, dict) or not header:
        raise RuntimeError("ThoughtSpot's answer holds no header of the Table")
    return {str(org) for org in [*published_org_ids(header), header.get("ownerOrgId")]
            if org is not None}


def _details(client, table_guid: str) -> dict:
    """The Table's entry in the answer, with its `metadata_header` and `metadata_detail`."""
    resp = client.post(SEARCH_PATH, json={
        "metadata": [{"identifier": table_guid, "type": "LOGICAL_TABLE"}],
        "include_details": True,
        "include_headers": True,
    }, raise_for_status=False)
    if not resp.ok:
        raise RuntimeError(refusal(resp))
    return next((item for item in answer_list(resp) if item.get("metadata_id") == table_guid), {})


def _read_tables(client, uses: TableUses, guids: Iterable[str]) -> None:
    """Export the Tables not read yet. One that is refused or missing is unread, a Table said not
    to exist included: a join still names it."""
    got = read_batches(client, EXPORT_PATH, lambda batch: {
        "metadata": [{"identifier": g, "type": "LOGICAL_TABLE"} for g in batch],
        "export_associated": False,
        "export_fqn": True,
        "edoc_format": "YAML",
    }, batches_of(sorted(guids)), is_gone=lambda _resp, _guid: False)
    uses.unread.update(got.unread)
    for asked, items in got.answers:
        read = read_export(items)
        uses.unread.update(read.unread(asked))
        uses.names.update({info["id"]: info["name"] for info, _why in read.failed
                           if info.get("id") and info.get("name")})
        for info, doc in read.documents:
            keep_document(uses, info, doc)


def keep_document(uses: TableUses, info: dict, doc: dict) -> None:
    """Keep a document's name, and the document itself when it is a Table's."""
    kind = object_type(doc)
    if kind and info["id"]:
        uses.names[info["id"]] = doc[kind].get("name") or info.get("name") or ""
        if kind == "table":
            uses.documents[info["id"]] = doc
            uses.unread.pop(info["id"], None)


def read_joined_tables(client, uses: TableUses, column_guid: Optional[str]) -> None:
    """Fill in the Orgs that have the Table and the joins on the source column (every join, for a
    whole Table), and read the Tables at their other end."""
    try:
        entry = _details(client, uses.guid)
        uses.orgs = _orgs(entry.get("metadata_header"))
        joins = table_joins(entry.get("metadata_detail"), uses.guid)
    except _PROBE_ERRORS as exc:
        uses.details_gap = uses.joins_gap = _probe_error_text(exc)
        return
    declared = _name_destinations(uses, joins)
    listed = sum(join.owner == uses.guid for join in joins)
    if declared > listed:
        uses.details_gap = uses.joins_gap = (
            f"its TML declares {declared} join(s) and ThoughtSpot's details list {listed}")
    known = {uses.guid, *uses.documents, *uses.unread}
    _read_tables(client, uses, set().union(*(join.others for join in joins)) - known)
    _keep_joins(uses, joins, column_guid)


def _keep_joins(uses: TableUses, joins: List[TableJoin], column_guid: Optional[str]) -> None:
    found = [join for join in joins if not column_guid or _joins_on(join, uses, column_guid)]
    uses.joins = sorted((join.name, _other_end(uses, join)) for join in found)
    blank = sorted(join.name for join in joins if not join.columns and join not in found)
    if blank:
        uses.joins_gap = f"ThoughtSpot gave no columns for {capped(blank)}"


def _other_end(uses: TableUses, join: TableJoin) -> str:
    return ", ".join(sorted(uses.names.get(guid) or guid for guid in join.others)) or uses.name


def _name_destinations(uses: TableUses, joins: List[TableJoin]) -> int:
    """The details hold GUIDs only. The source's own TML names the Tables it joins to, which is
    all there is to call one that cannot be read. Returns how many joins that TML declares."""
    declared = ((uses.documents.get(uses.guid) or {}).get("table") or {}).get("joins_with") or []
    named = {j.get("name"): (j.get("destination") or {}).get("name") for j in declared}
    for join in joins:
        if join.owner == uses.guid and named.get(join.name):
            uses.names.update({guid: named[join.name] for guid in join.others
                               if not uses.names.get(guid)})
    return len(declared)


def _joins_on(join: TableJoin, uses: TableUses, column_guid: str) -> bool:
    """The join is on the source column. Its condition in TML counts as well as its details: a
    join on more than equal columns may leave some out of the details."""
    declared = uses.documents.get(join.owner) or {}
    return column_guid in join.columns or join.name in tml_probes.find_table_join_uses(
        declared, uses.name, uses.column_names)


def rls_on_other_tables(uses: TableUses) -> List[dict]:
    """Security rules on the other Tables read that reach the source."""
    return [{**hit, "object_guid": guid, "table": uses.names.get(guid) or guid}
            for guid, doc in sorted(uses.documents.items()) if guid != uses.guid
            for hit in tml_probes.find_rls_path_uses(doc, uses.name, uses.column_names or None)]
