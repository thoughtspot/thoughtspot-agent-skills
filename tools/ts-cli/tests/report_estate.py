"""A synthetic ThoughtSpot for the `ts metadata report` verdict tests.

`Estate` holds objects and what each one uses, and answers the report's requests in the shapes
ThoughtSpot uses. Faults are set per object or per step. `fired` names each fault that changed an
answer, so a test knows which checks were incomplete without asking the report.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Dict, List, Optional, Set
from unittest.mock import patch

import yaml

# kind -> (metadata type, subtype, TML key, bucket in a dependents answer)
KINDS = {
    "Table": ("LOGICAL_TABLE", "ONE_TO_ONE_LOGICAL", "table", "LOGICAL_TABLE"),
    "Model": ("LOGICAL_TABLE", "WORKSHEET", "model", "LOGICAL_TABLE"),
    "View": ("LOGICAL_TABLE", "AGGR_WORKSHEET", "view", "LOGICAL_TABLE"),
    "SQL View": ("LOGICAL_TABLE", "SQL_VIEW", "sql_view", "LOGICAL_TABLE"),
    "Answer": ("ANSWER", "", "answer", "QUESTION_ANSWER_BOOK"),
    "Liveboard": ("LIVEBOARD", "", "liveboard", "PINBOARD_ANSWER_BOOK"),
    "Set": ("LOGICAL_COLUMN", "", None, "COHORT"),
    "Feedback": ("FEEDBACK", "", None, "FEEDBACK"),
    "Column": ("LOGICAL_COLUMN", "", None, None),
}

NO_FEEDBACK = {"error": {"message": {"debug": {
    "code": 10002, "debug": "No accessible metadata objects found for the provided input."}}}}

RLS = {"rls_rules": {"table_paths": [{"id": "p1", "table": "ORDERS", "column": ["REGION"]}],
                     "rules": [{"name": "by region", "expr": "[p1::REGION] = ts_groups"}]}}


def rls_through(join: str, column: str = "REGION", table: str = "ORDERS") -> dict:
    """A row-level security rule that reaches a column of another Table through a join."""
    return {"rls_rules": {
        "table_paths": [{"id": "p1", "table": table, "column": [column],
                         "join_path": [{"join": [join]}]}],
        "rules": [{"name": "by far column", "expr": f"[p1::{column}] = ts_groups"}]}}


def refusal(text: str) -> dict:
    return {"error": {"message": {"debug": {"code": 10002, "debug": text}}}}


def not_found(text: str) -> dict:
    """ThoughtSpot's other refusal, sent with HTTP 404: the text is a JSON list in a string."""
    return {"error": {"message": {"debug": {"code": 13003, "debug": json.dumps([text, ""])}}}}


# The two texts of a TML export for a GUID that does not exist.
DOES_NOT_EXIST = "Specified identifier doesn't exist {}"
UNABLE_TO_FIND = "Unable to find object corresponding to the guid : {}"


def refused_with(text: str) -> tuple:
    """`(status, body)` of a refusal, in the form that goes with its text."""
    return (404, not_found(text)) if text.startswith("Unable to find") else (400, refusal(text))


def as_yaml(doc: dict) -> str:
    """YAML as ThoughtSpot writes it: a plain `=`, which PyYAML quotes."""
    return yaml.safe_dump(doc).replace("'='", "=")


class Estate:
    def __init__(self):
        self.kind: Dict[str, str] = {}
        self.name: Dict[str, str] = {}
        self.on: Dict[str, List[str]] = {}
        self.owner: Dict[str, str] = {}
        self.tml: Dict[str, dict] = {}
        self.alerts: Dict[str, List[str]] = {}      # Liveboard -> columns its alerts filter on
        self.csr: List[str] = []                    # columns of the Table with a security rule
        self.actions: List[dict] = []
        self.variables: Dict[str, List[dict]] = {}  # Model -> its formula variables
        self.terms: Dict[str, List[dict]] = {}      # Model -> its feedback entries
        self.memories: Dict[str, List[dict]] = {}   # Model -> its AI memories
        self.db: Dict[str, str] = {}                # Column -> its name in the warehouse
        self.currency: Dict[str, str] = {}          # Column -> the column that names its currency
        self.joins: List[tuple] = []                # (name, from Table, to Table, column pairs)
        self.admin = True
        self.here: Optional[int] = 0        # the signed-in Org; None: the session names none
        # The Orgs a Table's header names, on top of the rest of it. None: it has no header at all.
        self.org_header: Optional[dict] = {"orgIds": [0], "ownerOrgId": 0}
        self.unseen: Set[str] = set()       # SQL Views only an administrator is shown
        self.concealed: Set[str] = set()    # SQL Views flagged as hidden in ThoughtSpot
        self.undetailed: Set[str] = set()   # joins in a Table's TML that its details leave out
        # Faults
        self.contradicted: Set[str] = set()     # says dependents exist and were returned; lists none
        self.refused: Dict[str, str] = {}       # refuses any TML export it is in, with this text
        self.unlisted: Set[str] = set()     # left out of the dependents answer
        self.hidden: Set[str] = set()       # some of its dependents are withheld
        self.withheld: Set[str] = set()     # the objects withheld
        self.locked: Set[str] = set()       # an error item in place of its TML
        self.absent: Set[str] = set()       # left out of a TML export
        self.ghosts: Set[str] = set()       # listed, but gone: refuses any batch it is in
        self.vanished: Set[str] = set()     # as ghosts in ThoughtSpot's other form (404, code
        #                                     13003), and the dependents answer still holds it
        self.broken: Dict[str, object] = {}         # step -> HTTP status, "network", "shape" or "silent"
        self.broken_for: Dict[str, Set[str]] = {}   # step -> only when one of these is asked for
        self.fired: Set[str] = set()
        self.given: Set[str] = set()        # objects whose TML an answer held, asked for or not
        self.calls: List[tuple] = []

    # ---- Building ----

    def add(self, guid, kind, on=(), *, name=None, owner=None, db=None, currency=None, **tml):
        self.kind[guid], self.name[guid] = kind, name or guid.upper()
        self.on[guid], self.tml[guid] = list(on), tml
        self.owner[guid] = owner or "u1"
        if kind == "Column":
            self.db[guid] = db or self.name[guid]
            if currency:
                self.currency[guid] = currency
        return self

    def join(self, name, source, target, *pairs):
        """A join that Table `source` declares to Table `target`, on pairs of columns."""
        self.joins.append((name, source, target, pairs))
        return self

    def under(self, guid) -> set:
        """Everything an object is built on, at any depth."""
        out, todo = set(), list(self.on.get(guid, ()))
        while todo:
            g = todo.pop()
            if g not in out:
                out.add(g)
                todo += self.on.get(g, ())
        return out

    def breaks(self, step, how=500, *guids):
        self.broken[step] = how
        self.broken_for[step] = set(guids)
        return self

    # ---- Requests ----

    def post(self, path, json=None, raise_for_status=True, **_):
        step, asked = self._step(path.replace("/api/rest/2.0", ""), json or {})
        self.calls.append((step, asked, json))
        status, body = self._answer(step, asked, json or {})
        if status is None or (status != 200 and raise_for_status):
            raise SystemExit(1)
        return SimpleNamespace(status_code=status, ok=status == 200, json=lambda: body,
                               text=str(body))

    def get(self, path, raise_for_status=True, **_):
        assert path == "/api/rest/2.0/auth/session/user", f"unexpected request {path}"
        self.calls.append(("session", [], None))
        status, body = self._answer("session", [], {})
        if status is None or (status != 200 and raise_for_status):
            raise SystemExit(1)
        return SimpleNamespace(status_code=status, ok=status == 200, json=lambda: body,
                               text=str(body))

    def _step(self, path, body):
        if path == "/metadata/search":
            asked = [m.get("identifier") for m in body["metadata"]]
            if body.get("include_dependent_objects"):
                return "dependents", asked
            if body.get("include_details"):
                return "details", asked
            if asked == [None]:
                return "sql list", []
            return ("column" if body["metadata"][0].get("type") == "LOGICAL_COLUMN"
                    else "resolve"), asked
        if path == "/metadata/tml/export":
            asked = [m["identifier"] for m in body["metadata"]]
            kind = body["metadata"][0].get("type")
            if kind in ("FEEDBACK", "LIVEBOARD"):
                return {"FEEDBACK": "terms", "LIVEBOARD": "alerts"}[kind], asked
            if kind is None:
                return "sql export", asked
            return ("tml" if body["export_associated"] else "neighbours"), asked
        if path == "/schedules/search":
            return "schedules", [m["identifier"] for m in body["metadata"]]
        if path == "/security/column/rules/fetch":
            return "csr", [t["identifier"] for t in body["tables"]]
        if path == "/template/variables/search":
            return "variables", [body["value_scope"][0]["model_identifier"]]
        if path == "/ai/memory/export":
            return "memory", body["sources"][0]["identifiers"]
        if path == "/customization/custom-actions/search":
            return "actions", []
        raise AssertionError(f"unexpected request {path}")

    def _answer(self, step, asked, body):
        how = self.broken.get(step)
        only = self.broken_for.get(step) or set()
        if how is not None and (not only or only & set(asked)):
            self.fired.add(step)
            if how == "network":
                return None, None
            if how == "silent":
                raise TimeoutError      # an exception without a message
            if how == "shape":
                return 200, {"unexpected": True}
            return how, {"error": {"message": {"debug": {"code": 10000, "debug": "refused"}}}}
        if step in ("alerts", "schedules") and (self.ghosts | self.vanished) & set(asked):
            gone = sorted((self.ghosts | self.vanished) & set(asked))[0]
            if step == "schedules":         # it does not name the Liveboard
                return 400, refusal("Specified metadata doesn't exist.")
            return refused_with((UNABLE_TO_FIND if gone in self.vanished else DOES_NOT_EXIST)
                                .format(gone))
        if step in ("tml", "neighbours", "sql export", "alerts") and set(self.refused) & set(asked):
            guid = sorted(set(self.refused) & set(asked))[0]
            self.fired.add(f"{step}:{guid}")
            return refused_with(self.refused[guid])
        return getattr(self, "_" + step.replace(" ", "_"))(asked, body)

    # ---- Answers ----

    def _rows(self, guids):
        return [{"metadata_id": g, "metadata_name": self.name[g],
                 "metadata_type": KINDS[self.kind[g]][0],
                 "metadata_header": {"id": g, "name": self.name[g], "owner": self.owner[g],
                                     "type": KINDS[self.kind[g]][1]}} for g in guids]

    def _resolve(self, asked, _body):
        return 200, self._rows([g for g in asked if g in self.kind])

    def _column(self, asked, _body):
        return 200, self._rows([g for g, k in self.kind.items()
                                if k == "Column" and self.name[g] in asked])

    def _session(self, _asked, _body):
        return 200, {"id": "u1", "name": "someone",
                     "privileges": ["DATADOWNLOADING"] + ["ADMINISTRATION"] * self.admin,
                     "current_org": None if self.here is None else {"id": self.here, "name": "Here"}}

    def _details(self, asked, _body):
        table = asked[0]
        def listed(side):
            return [{"sourceTable": source, "destinationTable": target,
                     "sourceColumns": [a for a, _ in pairs], "targetColumns": [b for _, b in pairs],
                     "content": {"relationships": [
                         {"sourceColumn": a, "destinationColumn": b} for a, b in pairs]},
                     "header": {"owner": source, "name": name}}
                    for name, source, target, pairs in self.joins
                    if (source, target)[side] == table and name not in self.undetailed]
        (row,) = self._rows([table])
        if self.org_header is None:
            self.fired.add("details")
            del row["metadata_header"]
        else:
            row["metadata_header"].update(self.org_header)
        return 200, [{**row, "metadata_detail": {
            "columns": [{"header": {"id": c, "name": self.name[c]}} for c in self.columns(table)],
            "relationships": listed(0), "destinationRelationships": listed(1)}}]

    def _sql_list(self, _asked, body):
        every = [g for g, k in self.kind.items() if KINDS[k][0] == "LOGICAL_TABLE"
                 and KINDS[k][1] in body["metadata"][0].get("subtypes", [KINDS[k][1]])
                 and (body.get("include_hidden_objects") or g not in self.concealed)
                 and (self.admin or g not in self.unseen)]
        start = body["record_offset"]
        return 200, self._rows(every[start:start + body["record_size"]])

    def columns(self, table):
        return [c for c, k in self.kind.items() if k == "Column" and self.owner[c] == table]

    def users(self, guid):
        """What uses an object. A Table is used by whatever uses one of its columns. Live: a join
        between two Tables makes neither a dependent of the other."""
        targets = {guid, *self.columns(guid)}
        return [g for g, on in self.on.items() if targets & set(on)]

    def _dependents(self, asked, body):
        size = body.get("dependent_objects_record_size", 50)
        out = []
        for guid in asked:
            if guid in self.ghosts:
                continue
            if guid in self.unlisted:
                self.fired.add(f"dependents:{guid}")
                continue
            out.append({"metadata_id": guid, "dependent_objects": self._users_of(guid, size)})
        return 200, out

    def _users_of(self, guid, size):
        every = self.users(guid)
        if guid in self.contradicted:
            self.fired.add(f"dependents:{guid}")
            return {"hasInaccessibleDependents": True, "areInaccessibleDependentsReturned": True,
                    "dependents": {guid: {}}}
        withheld = {g for g in every if g in self.withheld and guid in self.hidden}
        listed = [g for g in every if g not in withheld]
        counted = [g for g in listed if self.kind[g] != "Feedback"]
        if len(counted) >= size or withheld:
            self.fired.add(f"dependents:{guid}")
        kept = counted[:size] + [g for g in listed if self.kind[g] == "Feedback"]
        buckets: Dict[str, list] = {}
        for g in kept:
            buckets.setdefault(KINDS[self.kind[g]][3], []).append({"id": g, "name": self.name[g]})
        # Live: a user who can see everything gets both flags true on an object with dependents.
        return {"hasInaccessibleDependents": bool(every),
                "areInaccessibleDependentsReturned": bool(every) and not withheld,
                "dependents": {guid: buckets}}

    def _documents(self, asked, dump, step):
        docs = []
        for guid in asked:
            key = KINDS[self.kind[guid]][2]
            info = {"id": guid, "name": self.name[guid], "type": key}
            if guid in self.absent:
                self.fired.add(f"{step}:{guid}")
                continue
            if guid in self.locked:
                self.fired.add(f"{step}:{guid}")
                status = {"status_code": "ERROR", "error_message": "FORBIDDEN no download access"}
                docs.append({"info": {**info, "status": status}, "edoc": None})
                continue
            self.given.add(guid)
            docs.append({"info": {**info, "status": {"status_code": "OK"}},
                         "edoc": dump({"guid": guid, key: {"name": self.name[guid],
                                                           **self._table_body(guid),
                                                           **self.tml[guid]}})})
        return docs

    def _table_body(self, guid) -> dict:
        if self.kind[guid] != "Table":
            return {}
        def ref(column):
            return f"[{self.name[self.owner[column]]}::{self.name[column]}]"
        return {
            "columns": [{"name": self.name[c], "db_column_name": self.db[c], "properties": (
                {"currency_type": {"column": self.currency[c]}} if c in self.currency else {})}
                        for c in self.columns(guid)],
            "joins_with": [{"name": name, "destination": {"name": self.name[target]},
                            "on": " and ".join(f"{ref(a)} = {ref(b)}" for a, b in pairs)}
                           for name, source, target, pairs in self.joins if source == guid]}

    def tables_under(self, asked) -> List[str]:
        """The Tables an associated export brings along with the objects asked for."""
        return sorted({self.owner[c] for guid in asked for c in self.under(guid)
                       if self.kind[c] == "Column" and self.kind.get(self.owner[c]) == "Table"}
                      - set(asked))

    def _tml(self, asked, _body):
        return 200, self._documents(asked + self.tables_under(asked), as_yaml, "tml")

    def _neighbours(self, asked, _body):
        return 200, self._documents(asked, as_yaml, "neighbours")

    def _sql_export(self, asked, _body):
        return 200, self._documents(asked, json.dumps, "sql export")

    def _alerts(self, asked, _body):
        docs = self._documents(asked, as_yaml, "alerts")
        for guid in asked:
            if self.alerts.get(guid) and guid not in self.locked | self.absent:
                # Live: an alert document carries no `info.id`.
                docs.append({"info": {"type": "monitor_alert", "status": {"status_code": "OK"}},
                             "edoc": as_yaml({"monitor_alert": [{
                                 "guid": f"alert-{guid}", "name": "alert",
                                 "personalised_view_info": {"filters": [
                                     {"column": [f"M::{c}"], "oper": "=", "values": ["x"]}
                                     for c in self.alerts[guid]]}}]})})
        return 200, docs

    def _terms(self, asked, _body):
        entries = self.terms.get(asked[0])
        if not entries:
            return 400, NO_FEEDBACK
        return 200, [{"info": {"id": asked[0]},
                      "edoc": yaml.safe_dump({"nls_feedback": {"feedback": entries}})}]

    def _memory(self, asked, _body):
        return 200, {"content": yaml.safe_dump({"memories": self.memories.get(asked[0], [])})}

    def _variables(self, asked, _body):
        return 200, self.variables.get(asked[0], [])

    def _csr(self, asked, _body):
        return 200, [{"table_guid": asked[0], "column_security_rules": [
            {"column": {"id": c, "name": c}, "groups": [{"name": "G"}]} for c in self.csr]}]

    def _actions(self, _asked, _body):
        return 200, self.actions

    def _schedules(self, asked, _body):
        return 200, []


def column_estate() -> Estate:
    """Column REGION of Table ORDERS, with nothing that uses it."""
    return Estate().add("t", "Table", name="ORDERS").add("c", "Column", name="REGION", owner="t")


@contextmanager
def connected(estate):
    """Run the report against `estate`, whose short ids stand for GUIDs."""
    with patch("ts_cli.report.ThoughtSpotClient", return_value=estate), \
            patch("ts_cli.report.resolver.looks_like_guid", return_value=True):
        yield


def report(estate, source="c", **kw) -> dict:
    from ts_cli.report import build_report
    with connected(estate):
        return build_report(source, profile="test", **kw)


def verdict(out) -> tuple:
    return out["classification"]["aggregate"]["tag"], out["classification"]["recommendation"]


def why(out) -> str:
    return out["classification"]["aggregate"]["reason"]


def row(out, name) -> dict:
    return next(c for c in out["coverage"] if c["type"] == name)


def asked(estate, step) -> List[List[str]]:
    """What each request of a step asked for, in order."""
    return [guids for name, guids, _ in estate.calls if name == step]
