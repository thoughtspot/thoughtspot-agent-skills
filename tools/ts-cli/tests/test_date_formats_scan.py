"""The date-format scan over a fake cluster: enumeration, export, Sets, warehouses,
ratings, corrected TML, validation, the output files and the report.

No network. The fake answers each path the scan calls and fails the test on any other,
so a request the scan should not make (a write, say) cannot pass unnoticed. Every
object, name and GUID is synthetic.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from ts_cli.date_formats.yaml_text import load as load_yaml
from ts_cli.date_formats.cluster import Connections
from ts_cli.date_formats.report import render_report
from ts_cli.date_formats.resolve import Warehouses
from ts_cli.date_formats.rules import RATING_ORDER
from ts_cli.date_formats.scan import (
    OrgMismatch,
    OutDirRefused,
    check_out_dir,
    run_scan,
    summarize,
    write_outputs,
)

FIXTURES = Path(__file__).parent / "fixtures" / "date_formats"
REPO = Path(__file__).resolve().parents[3]
BASE = "https://example.thoughtspot.cloud"

SYSTEM = "/api/rest/2.0/system"
SESSION_USER = "/api/rest/2.0/auth/session/user"
CONNECTION_SEARCH = "/api/rest/2.0/connection/search"
METADATA_SEARCH = "/api/rest/2.0/metadata/search"
TML_EXPORT = "/api/rest/2.0/metadata/tml/export"
TML_IMPORT = "/api/rest/2.0/metadata/tml/import"
COHORT_DETAIL = "/callosum/v1/metadata/detail/"


PRIMARY = {"id": 0, "name": "Primary"}


def g(suffix: str) -> str:
    return f"00000000-0000-4000-8000-0000000000{suffix}"


SALES, LEGACY, VIEW, ANSWER, LIVEBOARD, SET = g("a1"), g("a2"), g("a3"), g("a4"), g("a5"), g("a6")
SHIPPING, PARAM, BROKEN, ORPHAN, GONE = g("a7"), g("a8"), g("a9"), g("aa"), g("ff")
ORDERS, RATES, SHIPMENTS = g("b1"), g("b2"), g("b3")


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def _table(guid: str, name: str, connection: str, conn_guid: str = "") -> str:
    fqn = f"    fqn: {conn_guid}\n" if conn_guid else ""
    return (f"guid: {guid}\ntable:\n  name: {name}\n  db: SYNTH\n  schema: PUBLIC\n"
            f"  db_table: {name}\n  connection:\n    name: {connection}\n{fqn}  columns:\n"
            "  - name: ID\n    db_column_name: ID\n    properties:\n"
            "      column_type: ATTRIBUTE\n    db_column_properties:\n      data_type: INT64\n")


# A Model over a BigQuery table and a Snowflake table: rated as BigQuery.
SALES_MODEL = f"""guid: {SALES}
obj_id: Sales-00000000
model:
  name: Sales
  model_tables:
  - name: ORDERS
    fqn: {ORDERS}
  - name: RATES
    fqn: {RATES}
  columns:
  - name: Month Text
    column_id: ORDERS::MONTH_TEXT
    properties:
      column_type: ATTRIBUTE
  - name: Order Month
    formula_id: formula_Order Month
    properties:
      column_type: ATTRIBUTE
  - name: Month Code
    formula_id: formula_Month Code
    properties:
      column_type: ATTRIBUTE
  formulas:
  - id: formula_Order Month
    name: Order Month
    expr: "to_date ( [ORDERS::MONTH_TEXT] , 'yyyy-mm' )"
  - id: formula_Month Code
    name: Month Code
    expr: "to_string ( [ORDERS::ORDER_DATE] , 'yyyy-MM' )"
"""

SHIPPING_MODEL = f"""guid: {SHIPPING}
model:
  name: Shipping
  model_tables:
  - name: SHIPMENTS
    fqn: {SHIPMENTS}
  formulas:
  - id: formula_Ship Date
    name: Ship Date
    expr: "to_date ( [SHIPMENTS::SHIP_TEXT] , 'yyyy-MM-dd' )"
"""

PARAM_ANSWER = f"""guid: {PARAM}
answer:
  name: Parsed by Parameter
  tables:
  - id: Sales
    name: Sales
    fqn: {SALES}
  formulas:
  - id: formula_Parsed
    name: Parsed
    expr: "to_date ( [Month Text] , [Date Format] )"
"""

# An Answer on a Model the scan cannot read: its export answers 400.
ORPHAN_ANSWER = f"""guid: {ORPHAN}
answer:
  name: Orphan Months
  tables:
  - id: Gone
    name: Gone
    fqn: {GONE}
  formulas:
  - id: formula_Month Key
    name: Month Key
    expr: "to_string ( [Order Date] , 'yyyymm' )"
"""

# guid -> (search type, subtype, name, TML text, guids an associated export adds)
OBJECTS = {
    SALES: ("LOGICAL_TABLE", "WORKSHEET", "Sales", SALES_MODEL, [ORDERS, RATES]),
    LEGACY: ("LOGICAL_TABLE", "WORKSHEET", "Sales Legacy", _fixture("worksheet.tml"), [ORDERS]),
    VIEW: ("LOGICAL_TABLE", "AGGR_WORKSHEET", "Monthly Sales View", _fixture("view.tml"),
           [SALES]),
    SHIPPING: ("LOGICAL_TABLE", "WORKSHEET", "Shipping", SHIPPING_MODEL, [SHIPMENTS]),
    ORDERS: ("LOGICAL_TABLE", "ONE_TO_ONE_LOGICAL", "ORDERS", _table(ORDERS, "ORDERS", "BQ Prod"),
             []),
    RATES: ("LOGICAL_TABLE", "ONE_TO_ONE_LOGICAL", "RATES", _table(RATES, "RATES", "SF Prod"), []),
    # its connection was renamed since: only the block's fqn (by_id) finds it
    SHIPMENTS: ("LOGICAL_TABLE", "ONE_TO_ONE_LOGICAL", "SHIPMENTS",
                _table(SHIPMENTS, "SHIPMENTS", "SF Prod Old Name", "c-sf"), []),
    ANSWER: ("ANSWER", None, "Orders by Month", _fixture("answer.tml"), [SALES]),
    PARAM: ("ANSWER", None, "Parsed by Parameter", PARAM_ANSWER, [SALES]),
    BROKEN: ("ANSWER", None, "Broken Answer", "", []),
    ORPHAN: ("ANSWER", None, "Orphan Months", ORPHAN_ANSWER, []),
    LIVEBOARD: ("LIVEBOARD", None, "Sales Overview", _fixture("liveboard.tml"), [SALES, LEGACY]),
    SET: ("LOGICAL_COLUMN", None, "Top Months", _fixture("cohort.tml"), []),
}

CONNECTIONS = [
    {"id": "c-bq", "name": "BQ Prod", "data_warehouse_type": "GOOGLE_BIGQUERY",
     "details": {"configuration": json.dumps({"projectId": "cfg-marker-x9",
                                              "password": "pw-marker-x9"})}},
    {"id": "c-sf", "name": "SF Prod", "data_warehouse_type": "SNOWFLAKE",
     "details": {"configuration": json.dumps({"accountName": "acct-marker-x9"})}},
]


class FakeResp:
    def __init__(self, data, status: int = 200):
        self._data, self.status_code = data, status
        self.ok = 200 <= status < 300
        self.text = json.dumps(data)

    def json(self):
        return self._data


class FakeCluster:
    """The endpoints the scan reads, plus VALIDATE_ONLY import. `broken` is how BROKEN's
    export fails: "item" (an error item inside an HTTP 200) or "http" (the whole request
    answers 400, as one bad object does to a batch). `authors` gives an object's header
    `authorName` (default "u"); each GUID in `forbidden` fails its export with FORBIDDEN, as
    ThoughtSpot's system Models do."""

    def __init__(self, *, release="26.11.0.cl-15", system_status=200, broken="item",
                 import_errors=None, objects=None, batch_fails=None,
                 privileges=("ADMINISTRATION", "AUTHORING"), session_status=200,
                 current_org=PRIMARY, authors=None, forbidden=()):
        self.release, self.system_status, self.broken = release, system_status, broken
        self.privileges, self.session_status = list(privileges), session_status
        self.current_org = current_org
        self.import_errors = import_errors or {}
        self.batch_fails = batch_fails      # None, "500" or "exit": every batch of 2+ fails
        self.objects = dict(OBJECTS if objects is None else objects)
        self.authors, self.forbidden = dict(authors or {}), set(forbidden)
        self.calls: list = []

    # -- GET --------------------------------------------------------------------------
    def get(self, path, params=None, raise_for_status=True, timeout=None):
        self.calls.append(("GET", path, params))
        if path == SYSTEM:
            if self.system_status != 200:
                return FakeResp({"error": {"message": "forbidden"}}, self.system_status)
            return FakeResp({"release_version": self.release, "type": "CLOUD"})
        if path == SESSION_USER:
            if self.session_status != 200:
                return FakeResp({"error": {"message": "unexpected"}}, self.session_status)
            user = {"id": "u-1", "name": "scanner", "privileges": self.privileges}
            if self.current_org is not None:
                user["current_org"] = self.current_org
            return FakeResp(user)
        if path.startswith(COHORT_DETAIL):
            assert params["fetchcohortcolumnsonly"] == "true"
            if path.endswith(SALES):
                return FakeResp([{"header": {"id": SET, "name": "Top Months", "authorName": "u"},
                                  "cohortConfig": {"name": "Top Months",
                                                   "cohort_type": "ADVANCED"}}])
            return FakeResp([])
        raise AssertionError(f"unexpected GET {path}")

    # -- POST -------------------------------------------------------------------------
    def post(self, path, json=None, raise_for_status=True, timeout=None):
        self.calls.append(("POST", path, json))
        if path == CONNECTION_SEARCH:
            assert "include_details" not in json      # settings are never asked for
            return FakeResp(self._page(CONNECTIONS, json))
        if path == METADATA_SEARCH and "identifier" in json["metadata"][0]:
            return self._lookup(json["metadata"][0]["identifier"])
        if path == METADATA_SEARCH:
            assert json["include_incomplete_objects"] is True
            assert not json.get("include_hidden_objects")
            return FakeResp(self._page(self._search(json["metadata"][0]), json))
        if path == TML_EXPORT:
            return self._export(json)
        if path == TML_IMPORT:
            return self._import(json)
        raise AssertionError(f"unexpected POST {path}")

    @staticmethod
    def _page(rows, body):
        start = body["record_offset"]
        return rows[start:start + body["record_size"]]

    def _row(self, guid):
        kind, _, name, _, _ = self.objects[guid]
        return {"metadata_id": guid, "metadata_name": name, "metadata_type": kind,
                "metadata_header": {"authorName": self.authors.get(guid, "u")}}

    def _search(self, f):
        subtypes = f.get("subtypes")
        return [self._row(guid) for guid, (kind, subtype, _, _, _) in self.objects.items()
                if kind == f["type"] and (not subtypes or subtype in subtypes)]

    def _lookup(self, guid):
        """By GUID with no type: an unknown GUID fails the request, as live."""
        if guid not in self.objects:
            return FakeResp({"error": {"message": "Specify the metadata_type"}}, 400)
        return FakeResp([self._row(guid)])

    def _item(self, guid):
        _, _, name, text, _ = self.objects[guid]
        return {"info": {"id": guid, "name": name, "status": {"status_code": "OK"}},
                "edoc": text}

    def _export(self, body):
        assert body["export_fqn"] is True and body["edoc_format"] == "YAML"
        ids = [m["identifier"] for m in body["metadata"]]
        if self.batch_fails == "exit" and len(ids) > 1:
            raise SystemExit(1)              # the client gave up after its retries
        if self.batch_fails == "500" and len(ids) > 1:
            return FakeResp({"error": {"message": "internal"}}, 500)
        if any(i not in self.objects for i in ids):
            return FakeResp({"error": {"message": "object not found"}}, 400)
        if self.broken == "http" and BROKEN in ids:
            return FakeResp({"error": {"message": "cannot export"}}, 400)
        items = []
        for i in ids:
            if i in self.forbidden:
                name = self.objects[i][2]
                items.append({"info": {"id": i, "name": name, "status": {
                    "status_code": "ERROR",
                    "error_message": "Error Code: FORBIDDEN Incident Id: x-1"}},
                    "edoc": None})
                continue
            if i == BROKEN:
                items.append({"info": {"id": i, "name": "Broken Answer",
                                       "status": {"status_code": "ERROR",
                                                  "error_message": "User has no access"}},
                              "edoc": None})
                continue
            items.append(self._item(i))
            if body.get("export_associated"):
                items.extend(self._item(a) for a in self.objects[i][4])
        return FakeResp(items)

    def _import(self, body):
        assert body["import_policy"] == "VALIDATE_ONLY"
        guid = load_yaml(body["metadata_tmls"][0]).get("guid")   # reads a plain `=`
        if guid in self.import_errors:
            return FakeResp([{"response": {"status": {
                "status_code": "ERROR", "error_code": 14516,
                "error_message": self.import_errors[guid]}}}])
        return FakeResp([{"response": {"status": {"status_code": "OK"}}}])

    def imports(self):
        return [c[2] for c in self.calls if c[1] == TML_IMPORT]


ALL = {"MODEL", "WORKSHEET", "VIEW", "ANSWER", "LIVEBOARD", "SET"}
LOGICAL = {"MODEL", "WORKSHEET", "VIEW"}


def _scan(cluster=None, **kwargs):
    cluster = cluster or FakeCluster()
    kwargs.setdefault("kinds", ALL)
    kwargs.setdefault("guids", None)
    result = run_scan(cluster, BASE, log=lambda msg: None, **kwargs)
    return cluster, result


def _key(row):
    return (row["kind"], row["name"], row["formula_name"], row["viz_name"],
            row.get("cohort_name"), row["format"], row["rating"], row["status"],
            row["replacement"])


EXPECTED_FINDINGS = {
    ("WORKSHEET", "Sales Legacy", "Ship Day", None, None, "mm/dd/yyyy", "wrong-values",
     "replaceable", "%m/%d/%Y"),
    ("MODEL", "Sales", "Month Code", None, None, "yyyy-MM", "wrong-values",
     "review-by-hand", None),
    ("LIVEBOARD", "Sales Overview", "Month Key", "Monthly Orders", None, "yyyymm",
     "wrong-values", "replaceable", "%Y%m"),
    ("LIVEBOARD", "Sales Overview", "Month Key", "Orders by Month Key", None, "yyyymm",
     "wrong-values", "replaceable", "%Y%m"),
    ("LIVEBOARD", "Sales Overview", "Short Date", "Orders by Month Key", None, "dd/mm",
     "wrong-values", "replaceable", "%d/%m"),
    ("LIVEBOARD", "Sales Overview", "Day Key", "Orders by Month Key", "Top Days", "yyyymmdd",
     "wrong-values", "replaceable", "%Y%m%d"),
    ("SET", "Top Months", "Month Number", None, None, "mm", "wrong-values", "replaceable",
     "%m"),
    ("MODEL", "Sales", "Order Month", None, None, "yyyy-mm", "query-fails", "replaceable",
     "%Y-%m"),
    ("VIEW", "Monthly Sales View", "Period Start", None, None, "yyyy-mm", "query-fails",
     "replaceable", "%Y-%m"),
    ("ANSWER", "Orders by Month", "Parsed Month", None, None, "yyyy-mm", "query-fails",
     "replaceable", "%Y-%m"),
    ("ANSWER", "Orders by Month", "Parsed Month", None, "Busy Months", "mm-yyyy",
     "query-fails", "replaceable", "%m-%Y"),
}


# ---------------------------------------------------------------------------- findings

def test_ratings_and_replacements_are_exact():
    _, result = _scan()
    assert {_key(f) for f in result["findings"]} == EXPECTED_FINDINGS
    assert len(result["findings"]) == len(EXPECTED_FINDINGS)
    assert result["cluster_version"] == "26.11.0.cl-15" and result["version_note"] is None


def test_findings_are_sorted_by_rating():
    _, result = _scan()
    order = ["wrong-values", "query-fails"]
    ratings = [f["rating"] for f in result["findings"]]
    assert ratings == sorted(ratings, key=order.index)


def test_total_counts_only_bigquery_findings(tmp_path):
    _, result = _scan()
    summary = write_outputs(result, tmp_path / "out")
    assert summary["total"] == len(EXPECTED_FINDINGS)
    assert summary["by_rating"]["wrong-values"] == 7
    assert summary["by_rating"]["query-fails"] == 4
    assert summary["information_only"] == 2
    assert summary["not_checkable"] == 1
    assert summary["skipped"] == 1
    assert summary["by_kind"] == {"MODEL": 2, "WORKSHEET": 1, "VIEW": 1, "ANSWER": 2,
                                  "LIVEBOARD": 4, "SET": 1}


def test_snowflake_finding_is_information_only_as_works_by_luck():
    _, result = _scan()
    shipping = [r for r in result["information_only"] if r["name"] == "Shipping"]
    assert [(r["format"], r["rating"], r["warehouses"], r["replacement"])
            for r in shipping] == [("yyyy-MM-dd", "works-by-luck", ["SNOWFLAKE"], None)]


def test_answer_on_an_unresolvable_model_is_information_only_as_unverified():
    _, result = _scan()
    orphan = [r for r in result["information_only"] if r["name"] == "Orphan Months"]
    assert [(r["format"], r["rating"], r["warehouses"]) for r in orphan] == \
        [("yyyymm", "unverified", [])]


def test_model_on_bigquery_and_snowflake_is_rated_as_bigquery():
    _, result = _scan()
    sales = [f for f in result["findings"] if f["guid"] == SALES]
    assert {f["rating"] for f in sales} == {"query-fails", "wrong-values"}
    assert all(f["warehouses"] == ["GOOGLE_BIGQUERY", "SNOWFLAKE"] for f in sales)


def test_parameter_format_is_not_checkable():
    _, result = _scan()
    assert [(r["name"], r["formula_name"], r["format"], r["rating"])
            for r in result["not_checkable"]] == \
        [("Parsed by Parameter", "Parsed", "[Date Format]", None)]


@pytest.mark.parametrize("broken, batch_fails", [("item", None), ("http", None),
                                                  ("item", "500"), ("item", "exit")])
def test_an_answer_that_fails_to_export_is_skipped_and_the_scan_carries_on(broken,
                                                                           batch_fails):
    _, result = _scan(FakeCluster(broken=broken, batch_fails=batch_fails))
    assert [(s["kind"], s["guid"], s["name"]) for s in result["skipped"]] == \
        [("ANSWER", BROKEN, "Broken Answer")]
    assert result["skipped"][0]["reason"]
    # the batch it was in was retried one by one: its neighbours were still scanned
    assert {f["name"] for f in result["findings"] if f["kind"] == "ANSWER"} == {"Orders by Month"}
    assert [r["name"] for r in result["not_checkable"]] == ["Parsed by Parameter"]


def test_links_per_kind():
    _, result = _scan()
    urls = {(f["kind"], f["viz_name"]): f["url"] for f in result["findings"]}
    assert urls[("WORKSHEET", None)] == f"{BASE}/#/data/tables/{LEGACY}"
    assert urls[("VIEW", None)] == f"{BASE}/#/data/tables/{VIEW}"
    assert urls[("MODEL", None)] == f"{BASE}/#/data/tables/{SALES}"
    assert urls[("ANSWER", None)] == f"{BASE}/#/saved-answer/{ANSWER}"
    assert urls[("LIVEBOARD", "Monthly Orders")] == f"{BASE}/#/pinboard/{LIVEBOARD}/{g('c1')}"
    assert urls[("SET", None)] == f"{BASE}/#/data/tables/{SALES}"   # a Set links to its Model
    assert result["objects"][SET]["model_name"] == "Sales"
    assert result["objects"][LIVEBOARD]["url"] == f"{BASE}/#/pinboard/{LIVEBOARD}"


# ----------------------------------------------------------------------------- version

def test_system_403_gives_no_version_and_ratings_as_for_26_11():
    _, result = _scan(FakeCluster(system_status=403))
    assert result["cluster_version"] is None
    assert "403" in result["version_note"] and "administrator" in result["version_note"]
    assert {_key(f) for f in result["findings"]} == EXPECTED_FINDINGS
    # /system is read for the version only: an administrator's 403 there is no gap
    assert not any("administrator" in gap for gap in result["gaps"])


def test_a_26_10_cluster_is_rated_as_26_11_and_says_why():
    _, result = _scan(FakeCluster(release="26.10.0.cl-3"))
    assert result["cluster_version"] == "26.10.0.cl-3"
    assert "between 26.9 and 26.11" in result["version_note"]
    assert {_key(f) for f in result["findings"]} == EXPECTED_FINDINGS
    assert summarize(result, Path("/nowhere"))["version_note"] == result["version_note"]
    assert f"> Note: {result['version_note']}" in render_report(result)


def test_a_26_9_cluster_has_no_version_note():
    _, result = _scan(FakeCluster(release="26.9.0.cl-40"))
    assert result["version_note"] is None


def test_an_older_cluster_rates_bigquery_findings_breaks_on_upgrade():
    _, result = _scan(FakeCluster(release="26.9.0.cl-40"))
    # a review-by-hand format was already wrong before the change: not "works today"
    assert {(f["status"], f["rating"]) for f in result["findings"]} == \
        {("replaceable", "breaks-on-upgrade"), ("review-by-hand", "wrong-values")}
    assert len(result["findings"]) == len(EXPECTED_FINDINGS)
    by_rating = summarize(result, Path("/nowhere"))["by_rating"]
    assert (by_rating["breaks-on-upgrade"], by_rating["wrong-values"]) == (10, 1)
    report = render_report(result)
    assert "## breaks-on-upgrade (10)" in report and "## wrong-values" not in report
    review = report[report.index("## Review by hand"):report.index("## Not checkable")]
    assert "| wrong-values |" in review
    assert "wrong today on any cluster version" not in review


def test_an_older_cluster_says_a_format_with_literal_text_may_be_wrong_today(tmp_path):
    # 'FYyyyy' became 'FY%Y' and 'Week of dd/mm/yyyy' 'Week of %d/%m/%Y' before the
    # change: correct, if their leftover letters are text. The scan cannot tell, so it
    # does not say they are wrong today; 'yyyy-MM' ('%Y-MM') was wrong whatever MM means.
    objects = dict(OBJECTS)
    objects[SHIPPING] = OBJECTS[SHIPPING][:3] + (SHIPPING_MODEL.replace(
        "'yyyy-MM-dd' )\"\n",
        "'FYyyyy' )\"\n"
        "  - id: formula_Week\n    name: Week\n"
        "    expr: \"to_string ( [SHIPMENTS::SHIP_DATE] , 'Week of dd/mm/yyyy' )\"\n"
        "  - id: formula_Month\n    name: Month\n"
        "    expr: \"to_string ( [SHIPMENTS::SHIP_DATE] , 'yyyy-MM' )\"\n"), [SHIPMENTS])
    _, result = _scan(FakeCluster(release="26.9.0.cl-40", objects=objects), kinds=LOGICAL,
                      assume_warehouse="GOOGLE_BIGQUERY")
    rows = [f for f in result["findings"] if f["guid"] == SHIPPING]
    assert [(f["format"], f["status"], f["rating"]) for f in rows] == [
        ("yyyy-MM", "review-by-hand", "wrong-values"),
        ("FYyyyy", "review-by-hand", "breaks-on-upgrade-maybe-wrong-today"),
        ("Week of dd/mm/yyyy", "review-by-hand", "breaks-on-upgrade-maybe-wrong-today"),
    ]
    summary = write_outputs(result, tmp_path / "out")
    assert list(summary["by_rating"]) == list(RATING_ORDER)       # every key, always
    assert summary["by_rating"]["breaks-on-upgrade-maybe-wrong-today"] == 2
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    review = report[report.index("## Review by hand"):report.index("## Not checkable")]
    assert review.count("| breaks-on-upgrade-maybe-wrong-today |") == 2
    assert ("breaks on upgrade; wrong today too if its leftover letters were meant "
            "as date parts, or if the old rewrite cut into a word") in " ".join(review.split())
    assert "wrong today on any cluster version" not in report
    assert "## breaks-on-upgrade-maybe-wrong-today" not in report   # no replacement
    # the same formats from the change on: the rating says what goes wrong
    _, later = _scan(FakeCluster(objects=objects), kinds=LOGICAL,
                     assume_warehouse="GOOGLE_BIGQUERY")
    assert {(f["format"], f["rating"]) for f in later["findings"]
            if f["guid"] == SHIPPING} == {("FYyyyy", "query-fails"),
                                          ("Week of dd/mm/yyyy", "wrong-values"),
                                          ("yyyy-MM", "wrong-values")}


# ------------------------------------------------------------------- corrected TML

def _corrected(result, guid):
    return result["corrected_tml"][guid]["tml"]


def test_corrected_tml_changes_only_the_replaceable_format_literals():
    _, result = _scan()
    want = yaml.safe_load(SALES_MODEL)
    want["model"]["formulas"][0]["expr"] = "to_date ( [ORDERS::MONTH_TEXT] , '%Y-%m' )"
    # the review-by-hand finding stays as it is, in the same file
    assert yaml.safe_load(_corrected(result, SALES)) == want
    assert result["objects"][SALES]["tml_path"] == f"tml/model-{SALES}.tml"
    assert result["objects"][SALES]["rewrite_error"] is None


def test_identical_formulas_in_two_visualizations_are_both_corrected():
    _, result = _scan()
    doc = yaml.safe_load(_corrected(result, LIVEBOARD))
    viz = doc["liveboard"]["visualizations"]
    assert viz[0]["answer"]["formulas"][0]["expr"] == "to_string ( [Order Date] , '%Y%m' )"
    assert viz[1]["answer"]["formulas"][0]["expr"] == "to_string ( [Order Date] , '%Y%m' )"
    assert viz[1]["answer"]["formulas"][1]["expr"] == "to_string ( [Order Date] , '%d/%m' )"
    assert viz[1]["answer"]["cohorts"][0]["answer"]["formulas"][0]["expr"] == \
        "to_string ( [Order Date] , '%Y%m%d' )"


def test_validate_only_gets_each_corrected_text_and_nothing_else_is_imported():
    cluster, result = _scan()
    corrected = {SALES, LEGACY, VIEW, ANSWER, LIVEBOARD, SET}
    assert set(result["corrected_tml"]) == corrected
    sent = {}
    for body in cluster.imports():
        assert body["import_policy"] == "VALIDATE_ONLY"
        # The check of an update in place, which is what importing the file does. With
        # create_new a Set is refused for its own name (14500, live 2026-12-13).
        assert body["create_new"] is False
        assert len(body["metadata_tmls"]) == 1
        text = body["metadata_tmls"][0]
        sent[load_yaml(text)["guid"]] = text
    assert set(sent) == corrected and len(cluster.imports()) == len(corrected)
    for guid in corrected:
        assert sent[guid] == _corrected(result, guid)        # the text, byte for byte
        assert result["objects"][guid]["validation"] == "ok"


@pytest.mark.parametrize("value", ["2024-01-31", "Yes", "12:30"])
def test_a_scalar_yaml_reads_as_another_type_is_validated_as_written(value):
    text = OBJECTS[ANSWER][3].replace('description: ""', f"description: {value}", 1)
    assert text != OBJECTS[ANSWER][3]
    objects = dict(OBJECTS)
    objects[ANSWER] = ("ANSWER", None, "Orders by Month", text, [SALES])
    cluster, result = _scan(FakeCluster(objects=objects), kinds={"ANSWER"})
    assert result["objects"][ANSWER]["validation"] == "ok"
    [body] = cluster.imports()
    assert f"description: {value}\n" in body["metadata_tmls"][0]


def test_a_validation_error_is_reported_on_the_object():
    _, result = _scan(FakeCluster(import_errors={LEGACY: "Invalid formula"}))
    assert "Invalid formula" in result["objects"][LEGACY]["validation"]
    assert result["objects"][SALES]["validation"] == "ok"


def test_no_validate_posts_no_import():
    cluster, result = _scan(validate=False)
    assert cluster.imports() == []
    assert result["objects"][SALES]["validation"] is None
    assert SALES in result["corrected_tml"]


def test_a_refused_rewrite_is_recorded_and_writes_no_file(tmp_path):
    twice = f"""guid: {ANSWER}
answer:
  name: Twice
  tables:
  - id: Sales
    name: Sales
    fqn: {SALES}
  formulas:
  - id: formula_Key
    name: Key
    expr: "to_string ( [Order Date] , 'yyyymm' )"
  - id: formula_Key
    name: Key
    expr: "to_string ( [Order Date] , 'mm' )"
"""
    objects = {k: v for k, v in OBJECTS.items() if v[0] != "ANSWER"}
    objects[ANSWER] = ("ANSWER", None, "Twice", twice, [])
    _, result = _scan(FakeCluster(objects=objects), kinds={"ANSWER"})
    assert len(result["findings"]) == 2
    entry = result["objects"][ANSWER]
    assert entry["rewrite_error"] and entry["tml_path"] is None
    assert ANSWER not in result["corrected_tml"]
    write_outputs(result, tmp_path / "out")
    assert not list((tmp_path / "out").glob("tml/*"))


# --------------------------------------------------------------------- scope and options

def test_assume_warehouse_overrides_every_object():
    _, result = _scan(assume_warehouse="BIGQUERY")
    assert result["information_only"] == []
    rows = result["findings"] + result["not_checkable"]
    assert {tuple(r["warehouses"]) for r in rows} == {("BIGQUERY",)}
    shipping = [f for f in result["findings"] if f["name"] == "Shipping"]
    assert [(f["rating"], f["status"]) for f in shipping] == [("query-fails", "review-by-hand")]
    assert any("BIGQUERY" in n and "assume_warehouse" in n for n in result["notes"])


def test_an_export_answer_with_a_stray_item_still_reads_the_rest():
    class StrayItem(FakeCluster):
        def _export(self, body):
            resp = super()._export(body)
            if resp.ok:
                resp._data = ["not an item"] + resp._data
            return resp

    _, result = _scan(StrayItem())
    assert {_key(f) for f in result["findings"]} == EXPECTED_FINDINGS


def test_an_export_item_without_info_id_is_matched_by_its_guid():
    class NoInfoId(FakeCluster):
        def _item(self, guid):
            item = super()._item(guid)
            del item["info"]["id"]
            return item

    _, result = _scan(NoInfoId())
    assert {_key(f) for f in result["findings"]} == EXPECTED_FINDINGS


def test_each_visualization_is_rated_by_its_own_model():
    on_shipping = OBJECTS[LIVEBOARD][3].replace(
        f"fqn: {LEGACY}\n      search_query: \"[Order Date]\"",
        f"fqn: {SHIPPING}\n      formulas:\n      - id: formula_Ship Key\n"
        "        name: Ship Key\n        expr: \"to_string ( [Ship Date] , 'yyyymm' )\"\n"
        "      search_query: \"[Order Date]\"")
    assert on_shipping != OBJECTS[LIVEBOARD][3]
    objects = dict(OBJECTS)
    objects[LIVEBOARD] = ("LIVEBOARD", None, "Sales Overview", on_shipping, [])
    _, result = _scan(FakeCluster(objects=objects), kinds={"LIVEBOARD"})
    assert len(result["findings"]) == 4
    assert [(r["viz_name"], r["warehouses"], r["rating"]) for r in result["information_only"]] \
        == [("Orders Total", ["SNOWFLAKE"], "unverified")]


def test_answers_only_resolve_their_model_by_one_extra_export():
    cluster, result = _scan(kinds={"ANSWER"})
    assert {f["kind"] for f in result["findings"]} == {"ANSWER"}
    assert {tuple(f["warehouses"]) for f in result["findings"]} == \
        {("GOOGLE_BIGQUERY", "SNOWFLAKE")}
    searched = [c[2]["metadata"][0]["type"] for c in cluster.calls if c[1] == METADATA_SEARCH]
    assert searched == ["ANSWER"]
    sales_exports = [c for c in cluster.calls if c[1] == TML_EXPORT
                     and c[2]["metadata"] == [{"identifier": SALES}]]
    assert len(sales_exports) == 1 and sales_exports[0][2]["export_associated"] is True


def test_guids_scan_exactly_those_objects():
    _, result = _scan(guids=[LIVEBOARD, "not-a-real-guid"])
    assert {f["kind"] for f in result["findings"]} == {"LIVEBOARD"}
    assert len(result["findings"]) == 4
    assert [(s["guid"], s["kind"]) for s in result["skipped"]] == [("not-a-real-guid", None)]


def test_a_guid_of_a_type_not_asked_for_is_skipped_not_dropped():
    _, result = _scan(guids=[SALES], kinds={"ANSWER"})
    assert result["findings"] == []
    assert [(s["guid"], s["kind"]) for s in result["skipped"]] == [(SALES, "MODEL")]


def test_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        _scan(kinds={"MODEL", "TABLE"})


def test_a_set_is_rated_by_the_model_it_was_found_on():
    # Its own tables[] names nothing the scan can resolve; the Model it was listed on can.
    unnamed = OBJECTS[SET][3].replace(f"      fqn: {SALES}\n", "").replace(
        "    - id: Sales\n      name: Sales\n", "    - id: Sales_tbl\n      name: Sales_tbl\n")
    assert "Sales_tbl" in unnamed and SALES not in unnamed
    objects = dict(OBJECTS)
    objects[SET] = ("LOGICAL_COLUMN", None, "Top Months", unnamed, [])
    _, result = _scan(FakeCluster(objects=objects), kinds={"SET"})
    assert [(f["name"], f["rating"], f["warehouses"]) for f in result["findings"]] == \
        [("Top Months", "wrong-values", ["GOOGLE_BIGQUERY", "SNOWFLAKE"])]


def test_set_discovery_failure_is_skipped_not_dropped():
    class NoListing(FakeCluster):
        def get(self, path, params=None, raise_for_status=True, timeout=None):
            if path.startswith(COHORT_DETAIL) and path.endswith(SALES):
                return FakeResp({"error": "moved"}, 404)
            return super().get(path, params, raise_for_status, timeout)

    _, result = _scan(NoListing())
    assert [(s["kind"], s["guid"]) for s in result["skipped"]
            if s["kind"] == "SET"] == [("SET", SALES)]
    assert not [f for f in result["findings"] if f["kind"] == "SET"]


def test_connection_search_failure_is_a_note_and_nothing_is_rated_as_bigquery():
    class NoConnections(FakeCluster):
        def post(self, path, json=None, raise_for_status=True, timeout=None):
            if path == CONNECTION_SEARCH:
                return FakeResp({"error": "no"}, 500)
            return super().post(path, json, raise_for_status, timeout)

    _, result = _scan(NoConnections())
    assert result["findings"] == []
    assert any("connection search failed" in g for g in result["gaps"])
    assert {r["rating"] for r in result["information_only"]} == {"unverified"}
    summary = summarize(result, Path("/nowhere"))
    rows = len(result["information_only"]) + len(result["not_checkable"])
    assert summary["complete"] is False and summary["unknown_warehouse"] == rows
    assert "Complete: no" in render_report(result)


def test_connection_search_with_no_connection_is_a_gap():
    class EmptyConnections(FakeCluster):
        def post(self, path, json=None, raise_for_status=True, timeout=None):
            if path == CONNECTION_SEARCH:
                self.calls.append(("POST", path, json))
                return FakeResp([])
            return super().post(path, json, raise_for_status, timeout)

    _, result = _scan(EmptyConnections(), kinds=LOGICAL)
    assert result["findings"] == []
    assert any("returned no connection" in g for g in result["gaps"])
    assert summarize(result, Path("/nowhere"))["complete"] is False


def test_the_listing_asks_for_every_model_subtype_and_incomplete_objects():
    cluster, _ = _scan()
    bodies = [c[2] for c in cluster.calls if c[1] == METADATA_SEARCH]
    logical = [b for b in bodies if b["metadata"][0]["type"] == "LOGICAL_TABLE"]
    assert logical and all(b["metadata"][0]["subtypes"] ==
                           ["WORKSHEET", "PRIVATE_WORKSHEET", "AGGR_WORKSHEET"]
                           for b in logical)
    assert all(b["include_incomplete_objects"] is True for b in bodies)


def _error_item(guid, name):
    return {"info": {"id": guid, "name": name,
                     "status": {"status_code": "ERROR",
                                "error_message": "Dependency could not be exported."}},
            "edoc": ""}


def test_a_table_an_associated_export_drops_is_exported_on_its_own():
    class DropsOrders(FakeCluster):
        def _export(self, body):
            resp = super()._export(body)
            if resp.ok and body.get("export_associated"):
                resp._data = [_error_item(ORDERS, "ORDERS") if i["info"]["id"] == ORDERS
                              else i for i in resp._data]
            return resp

    cluster, result = _scan(DropsOrders())
    assert {_key(f) for f in result["findings"]} == EXPECTED_FINDINGS
    alone = [c for c in cluster.calls if c[1] == TML_EXPORT
             and c[2]["metadata"] == [{"identifier": ORDERS}]]
    assert len(alone) == 1 and not alone[0][2].get("export_associated")
    assert any(n.endswith("returned no TML for ORDERS: Dependency could not be exported.")
               for n in result["notes"])
    assert not any(ORDERS in gap for gap in result["gaps"])


def test_a_bigquery_table_no_export_returns_leaves_the_model_unknown_not_snowflake():
    class OrdersUnreadable(FakeCluster):        # P2: ORDERS fails everywhere
        def _item(self, guid):
            return _error_item(guid, "ORDERS") if guid == ORDERS else super()._item(guid)

    _, result = _scan(OrdersUnreadable(), kinds={"MODEL"})
    assert result["findings"] == []
    sales = [r for r in result["information_only"] if r["guid"] == SALES]
    assert len(sales) == 2
    assert all((r["warehouses"], r["warehouses_complete"], r["rating"]) ==
               (["SNOWFLAKE"], False, "unverified") for r in sales)
    assert any(ORDERS in gap and "could not be read" in gap for gap in result["gaps"])
    summary = summarize(result, Path("/nowhere"))
    assert summary["complete"] is False and summary["unknown_warehouse"] == 2
    assert "| SNOWFLAKE, unknown |" in render_report(result)


def test_objects_on_a_partly_known_model_are_partly_known_too():
    class OrdersUnreadable(FakeCluster):
        def _item(self, guid):
            return _error_item(guid, "ORDERS") if guid == ORDERS else super()._item(guid)

    _, result = _scan(OrdersUnreadable())
    rows = result["findings"] + result["information_only"] + result["not_checkable"]
    known = [(r["name"], r["warehouses"]) for r in rows if r["warehouses_complete"]]
    assert known == [("Shipping", ["SNOWFLAKE"])]     # only Shipping avoids ORDERS
    assert summarize(result, Path("/nowhere"))["unknown_warehouse"] == len(rows) - 1


def test_a_partly_known_snowflake_model_is_rated_as_unknown_not_as_snowflake():
    extra = g("b9")                             # a second Table, which cannot be read
    two = SHIPPING_MODEL.replace(f"    fqn: {SHIPMENTS}\n",
                                 f"    fqn: {SHIPMENTS}\n  - name: RETURNS\n    fqn: {extra}\n")
    assert two != SHIPPING_MODEL
    objects = dict(OBJECTS)
    objects[SHIPPING] = OBJECTS[SHIPPING][:3] + (two, [SHIPMENTS])
    _, result = _scan(FakeCluster(objects=objects), kinds={"MODEL"})
    [row] = [r for r in result["information_only"] if r["name"] == "Shipping"]
    # read in full this would be works-by-luck, as test_snowflake_finding_... shows
    assert (row["warehouses"], row["warehouses_complete"], row["rating"]) == \
        (["SNOWFLAKE"], False, "unverified")
    assert any(extra in gap for gap in result["gaps"])


def test_a_skipped_object_alone_leaves_the_scan_incomplete():
    _, result = _scan(kinds=LOGICAL, guids=[SALES, "not-a-real-guid"])
    assert (result["gaps"], len(result["skipped"])) == ([], 1)
    summary = summarize(result, Path("/nowhere"))
    assert (summary["unknown_warehouse"], summary["complete"]) == (0, False)
    assert "  - 1 object skipped (see Skipped)" in render_report(result)


def test_a_system_model_whose_export_is_forbidden_is_listed_not_skipped(tmp_path):
    cluster = FakeCluster(authors={SHIPPING: "system"}, forbidden={SHIPPING})
    _, result = _scan(cluster, kinds=LOGICAL)
    assert result["skipped"] == []
    assert [(r["kind"], r["guid"], r["name"]) for r in result["system_unreadable"]] == \
        [("LOGICAL_TABLE", SHIPPING, "Shipping")]
    assert "FORBIDDEN" in result["system_unreadable"][0]["reason"]
    summary = write_outputs(result, tmp_path / "out")
    assert (summary["system_unreadable"], summary["skipped"], summary["complete"]) == \
        (1, 0, True)
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "## System objects not read" in report and "| Shipping |" in report
    assert "- Complete: yes." in report


def test_an_ordinary_object_whose_export_is_forbidden_is_skipped():
    _, result = _scan(FakeCluster(forbidden={SHIPPING}), kinds=LOGICAL)
    assert result["system_unreadable"] == []
    assert [(s["guid"], s["name"]) for s in result["skipped"]] == [(SHIPPING, "Shipping")]
    assert summarize(result, Path("/nowhere"))["complete"] is False


def test_a_listed_object_with_no_author_whose_export_fails_is_skipped():
    cluster = FakeCluster(authors={SHIPPING: None}, forbidden={SHIPPING})
    _, result = _scan(cluster, kinds=LOGICAL)
    assert result["system_unreadable"] == []
    assert [(s["kind"], s["guid"], s["name"]) for s in result["skipped"]] == \
        [("LOGICAL_TABLE", SHIPPING, "Shipping")]


def test_a_set_whose_export_fails_keeps_its_kind_through_the_lookup():
    cluster = FakeCluster(forbidden={SET})
    _, result = _scan(cluster, kinds={"SET"})
    assert [(s["kind"], s["guid"]) for s in result["skipped"]] == [("SET", SET)]
    assert any(c[0] == "POST" and (c[2] or {}).get("metadata") == [{"identifier": SET}]
               for c in cluster.calls if len(c) > 2)


def _cohort_refused(on):
    class CohortRefused(FakeCluster):
        def get(self, path, params=None, raise_for_status=True, timeout=None):
            if path.startswith(COHORT_DETAIL) and path.endswith(on):
                self.calls.append(("GET", path, params))
                return FakeResp({"error": {"message": "Error Code: FORBIDDEN"}}, 403)
            return super().get(path, params, raise_for_status, timeout)
    return CohortRefused


def test_a_refused_set_listing_on_an_unreadable_system_object_is_system_unreadable():
    objects = {k: v for k, v in OBJECTS.items() if k != BROKEN}
    cluster = _cohort_refused(SHIPPING)(authors={SHIPPING: "system"}, forbidden={SHIPPING},
                                        objects=objects)
    _, result = _scan(cluster, kinds=ALL)
    assert [(r["kind"], r["guid"]) for r in result["system_unreadable"]] == \
        [("LOGICAL_TABLE", SHIPPING), ("SET", SHIPPING)]
    assert "could not be listed" in result["system_unreadable"][1]["reason"]
    assert not [s for s in result["skipped"] if s["guid"] == SHIPPING]


def test_a_refused_set_listing_on_a_system_object_is_labelled_and_logged():
    objects = {k: v for k, v in OBJECTS.items() if k != BROKEN}
    cluster = _cohort_refused(SHIPPING)(authors={SHIPPING: "system"}, forbidden={SHIPPING},
                                        objects=objects)
    logged = []
    result = run_scan(cluster, BASE, kinds=ALL, guids=None, log=logged.append)
    assert result["system_unreadable"][1]["set_listing"] is True
    assert "set_listing" not in result["system_unreadable"][0]
    assert any(line.startswith("Sets on system object Shipping cannot be listed")
               and "system_unreadable" in line for line in logged)
    report = render_report(result)
    assert f"| Set listing | Sets on Shipping | {SHIPPING} |" in report
    assert "| Set | Shipping |" not in report


def test_a_refused_set_listing_on_a_user_object_whose_export_failed_stays_skipped():
    objects = {k: v for k, v in OBJECTS.items() if k != BROKEN}
    cluster = _cohort_refused(SHIPPING)(forbidden={SHIPPING}, objects=objects)
    _, result = _scan(cluster, kinds=ALL)
    assert result["system_unreadable"] == []
    assert [(s["kind"], s["guid"], s.get("set_listing", False)) for s in result["skipped"]
            if s["guid"] == SHIPPING] == \
        [("LOGICAL_TABLE", SHIPPING, False), ("SET", SHIPPING, True)]
    assert summarize(result, Path("/nowhere"))["complete"] is False
    report = render_report(result)
    assert f"| Set listing | Sets on Shipping | {SHIPPING} |" in report


def test_a_refused_set_listing_on_a_readable_system_object_is_skipped():
    cluster = _cohort_refused(SHIPPING)(authors={SHIPPING: "system"})
    _, result = _scan(cluster, kinds=ALL)
    assert result["system_unreadable"] == []
    assert [(s["kind"], s["guid"]) for s in result["skipped"] if s["guid"] == SHIPPING] == \
        [("SET", SHIPPING)]


def test_a_system_object_failing_for_another_reason_is_listed_with_its_reason():
    class Broken(FakeCluster):
        def _item(self, guid):
            if guid == SHIPPING:
                return _error_item(guid, "Shipping")
            return super()._item(guid)

    _, result = _scan(Broken(authors={SHIPPING: "system"}), kinds=LOGICAL)
    assert result["skipped"] == []
    [row] = result["system_unreadable"]
    assert (row["guid"], row["name"]) == (SHIPPING, "Shipping")
    assert "Dependency could not be exported." in row["reason"]
    assert summarize(result, Path("/nowhere"))["complete"] is True


def test_a_model_holding_a_plain_equals_is_scanned_and_corrected(tmp_path):
    text = SHIPPING_MODEL.replace("'yyyy-MM-dd'", "'yyyymm'") + "  columns:\n" \
        "  - name: Ship Date\n    formula_id: formula_Ship Date\n    properties:\n" \
        "      column_type: ATTRIBUTE\n      oper: =\n"
    objects = dict(OBJECTS)
    objects[SHIPPING] = OBJECTS[SHIPPING][:3] + (text, [SHIPMENTS])
    _, result = _scan(FakeCluster(objects=objects), kinds=LOGICAL,
                      assume_warehouse="GOOGLE_BIGQUERY")
    assert result["skipped"] == []
    assert any(f["guid"] == SHIPPING for f in result["findings"])
    write_outputs(result, tmp_path / "out")
    corrected = (tmp_path / "out" / result["objects"][SHIPPING]["tml_path"]).read_text()
    assert "      oper: =\n" in corrected
    assert "to_date ( [SHIPMENTS::SHIP_TEXT] , '%Y%m' )" in corrected
    assert result["objects"][SHIPPING]["validation"] == "ok"


def _shipping_with(fmt: str) -> dict:
    objects = dict(OBJECTS)
    objects[SHIPPING] = OBJECTS[SHIPPING][:3] + (
        SHIPPING_MODEL.replace("'yyyy-MM-dd'", f"'{fmt}'"), [SHIPMENTS])
    return objects


@pytest.mark.parametrize("fmt", ["%Y-%mm", "%Y-%%m", "dd/mm/yyyy %H:mm"])
def test_a_format_the_old_rewrite_got_wrong_is_reviewed_and_never_corrected(fmt):
    # `%Y-%mm` became `%Y-%%m` (a literal `%m`), and a rerun after importing that must
    # still flag it; `%H:mm` became `%H:%m`, the month in the minutes slot.
    _, result = _scan(FakeCluster(objects=_shipping_with(fmt)), kinds=LOGICAL,
                      assume_warehouse="GOOGLE_BIGQUERY")
    rows = [f for f in result["findings"] if f["guid"] == SHIPPING]
    assert [(f["format"], f["status"], f["replacement"]) for f in rows] == \
        [(fmt, "review-by-hand", None)]
    assert SHIPPING not in result["corrected_tml"]
    assert result["objects"][SHIPPING]["tml_path"] is None


def test_a_given_guid_is_looked_up_when_its_export_fails():
    cluster = FakeCluster(authors={SHIPPING: "system"}, forbidden={SHIPPING, SALES})
    _, result = _scan(cluster, kinds=LOGICAL, guids=[SHIPPING, SALES, "not-a-real-guid"])
    assert [(r["guid"], r["name"]) for r in result["system_unreadable"]] == \
        [(SHIPPING, "Shipping")]
    # the lookup also names a skipped GUID; an unknown GUID stays unnamed
    assert [(s["kind"], s["guid"], s["name"]) for s in result["skipped"]] == \
        [("LOGICAL_TABLE", SALES, "Sales"), (None, "not-a-real-guid", None)]


@pytest.mark.parametrize("how", ["unreadable", "unknown connection"])
def test_a_partly_known_model_with_bigquery_is_still_rated_as_bigquery(how):
    objects = dict(OBJECTS)
    if how == "unknown connection":
        objects[RATES] = OBJECTS[RATES][:3] + (_table(RATES, "RATES", "Retired Conn"), [])

    class RatesUnreadable(FakeCluster):
        def _item(self, guid):
            if guid == RATES and how == "unreadable":
                return _error_item(guid, "RATES")
            return super()._item(guid)

    _, result = _scan(RatesUnreadable(objects=objects), kinds={"MODEL"})
    sales = [f for f in result["findings"] if f["guid"] == SALES]
    assert {_key(f) for f in sales} == {k for k in EXPECTED_FINDINGS if k[1] == "Sales"}
    assert all((f["warehouses"], f["warehouses_complete"]) == (["GOOGLE_BIGQUERY"], False)
               for f in sales)
    named = RATES if how == "unreadable" else "Retired Conn"
    assert any(named in gap for gap in result["gaps"])
    summary = summarize(result, Path("/nowhere"))
    assert summary["complete"] is False and summary["unknown_warehouse"] == 2


def test_a_scan_that_read_everything_is_complete():
    _, result = _scan(kinds=LOGICAL)
    summary = summarize(result, Path("/nowhere"))
    assert summary["total"] == 4          # 2 on Sales, 1 on Sales Legacy, 1 on the View
    assert (summary["complete"], summary["unknown_warehouse"], summary["gaps"]) == \
        (True, 0, [])
    assert "- Complete: yes." in render_report(result)


def test_a_scoped_run_records_its_scope_and_says_it_is_not_proof(tmp_path):
    _, result = _scan(kinds=LOGICAL)
    assert result["scope"] == {"types": ["MODEL", "WORKSHEET", "VIEW"], "guids": [],
                               "full_run": False}
    summary = write_outputs(result, tmp_path / "out")
    assert summary["scope"] == result["scope"] and summary["complete"] is True
    saved = json.loads((tmp_path / "out" / "findings.json").read_text(encoding="utf-8"))
    assert saved["scope"] == result["scope"]
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert ("- Scope: only the types Model, Worksheet, View. Not a full run, so a total "
            "of 0 here is not proof that the clean-up is done") in report
    assert ("a full run (every type, no GUID), one such run in every Org that has "
            "BigQuery connections (a run reads one Org), Complete yes, and every "
            "not-checkable row checked by hand.") in report


def test_a_guid_run_is_not_a_full_run_even_with_every_type():
    _, result = _scan(kinds=ALL, guids=[SALES, SALES])
    assert result["scope"] == {"types": list(("MODEL", "WORKSHEET", "VIEW", "ANSWER",
                                              "LIVEBOARD", "SET")),
                               "guids": [SALES], "full_run": False}
    assert ("- Scope: 1 object given by GUID, of type Model, Worksheet, View, Answer, "
            "Liveboard, Set. Not a full run") in render_report(result)


def test_a_full_run_records_its_scope():
    _, result = _scan()
    assert result["scope"]["full_run"] is True and result["scope"]["guids"] == []
    assert summarize(result, Path("/nowhere"))["scope"]["full_run"] is True
    report = render_report(result)
    assert "- Scope: a full run (every object type, no GUID given)" in report
    assert "Not a full run" not in report


def test_the_full_fixture_is_not_complete_and_says_why():
    _, result = _scan()
    summary = summarize(result, Path("/nowhere"))
    assert summary["complete"] is False and summary["unknown_warehouse"] == 1  # Orphan
    assert any(GONE in gap for gap in summary["gaps"])
    report = render_report(result)
    assert "  - 1 object skipped (see Skipped)" in report
    assert "  - 1 formula on a warehouse the scan could not read in full" in report


def test_a_user_without_administration_leaves_the_scan_incomplete():
    # /system answers 200 (on an RBAC cluster SYSTEM_INFO_ADMINISTRATION is enough)
    _, result = _scan(FakeCluster(privileges=["AUTHORING", "SYSTEM_INFO_ADMINISTRATION"]),
                      kinds=LOGICAL)
    assert result["cluster_version"] == "26.11.0.cl-15"
    assert result["gaps"] == ["not shown to be an administrator: the listing covers only "
                              "objects shared with this user, so a total of 0 is not proof"]
    assert summarize(result, Path("/nowhere"))["complete"] is False


def test_a_failed_session_user_call_leaves_the_scan_incomplete():
    _, result = _scan(FakeCluster(session_status=500), kinds=LOGICAL)
    assert len(result["gaps"]) == 1
    assert result["gaps"][0].startswith("not shown to be an administrator")
    assert "HTTP 500" in result["gaps"][0]
    assert summarize(result, Path("/nowhere"))["complete"] is False


def test_an_administrator_is_no_gap():
    cluster, result = _scan(kinds=LOGICAL)
    assert result["gaps"] == []
    assert [c for c in cluster.calls if c[1] == SESSION_USER]


OVER = g("c9")
OVER_MODEL = f"""guid: {OVER}
model:
  name: Over View
  model_tables:
  - name: Monthly Sales View
    fqn: {VIEW}
  formulas:
  - id: formula_Key
    name: Key
    expr: "to_string ( [Monthly Sales View::Period Start] , 'yyyymm' )"
"""


@pytest.mark.parametrize("associated", [[VIEW, SALES, ORDERS, RATES], [VIEW]])
def test_a_model_on_a_view_is_rated_by_the_views_warehouses(associated):
    objects = dict(OBJECTS)
    objects[OVER] = ("LOGICAL_TABLE", "WORKSHEET", "Over View", OVER_MODEL, associated)
    _, result = _scan(FakeCluster(objects=objects), kinds={"MODEL"})
    [row] = [f for f in result["findings"] if f["guid"] == OVER]
    assert (row["warehouses"], row["warehouses_complete"], row["rating"],
            row["replacement"]) == (["GOOGLE_BIGQUERY", "SNOWFLAKE"], True, "wrong-values",
                                    "%Y%m")
    assert OVER in result["corrected_tml"]
    assert result["gaps"] == []


def test_a_view_already_read_is_not_exported_again_for_a_model_on_it():
    objects = dict(OBJECTS)
    objects[OVER] = ("LOGICAL_TABLE", "WORKSHEET", "Over View", OVER_MODEL, [VIEW])
    cluster, result = _scan(FakeCluster(objects=objects), kinds=LOGICAL)
    assert [f["rating"] for f in result["findings"] if f["guid"] == OVER] == ["wrong-values"]
    view_exports = [c for c in cluster.calls if c[1] == TML_EXPORT
                    and {"identifier": VIEW} in c[2]["metadata"]]
    assert len(view_exports) == 1          # the listing's own associated export


def test_a_source_of_another_type_is_a_gap():
    on_answer = OVER_MODEL.replace(f"fqn: {VIEW}", f"fqn: {ANSWER}")
    objects = dict(OBJECTS)
    objects[OVER] = ("LOGICAL_TABLE", "WORKSHEET", "Over View", on_answer, [])
    _, result = _scan(FakeCluster(objects=objects), kinds={"MODEL"})
    [row] = [r for r in result["information_only"] if r["guid"] == OVER]
    assert (row["warehouses"], row["warehouses_complete"]) == ([], False)
    assert any("Orders by Month" in gap and "is not a Table" in gap for gap in result["gaps"])


def test_models_on_each_other_stop_and_read_as_incomplete():
    loop_a, loop_b = g("d1"), g("d2")
    def model(guid, name, on):
        return (f"guid: {guid}\nmodel:\n  name: {name}\n  model_tables:\n"
                f"  - name: {on[0]}\n    fqn: {on[1]}\n  formulas:\n"
                f"  - id: formula_K\n    name: K\n"
                f"    expr: \"to_string ( [{on[0]}::D] , 'yyyymm' )\"\n")
    objects = dict(OBJECTS)
    objects[loop_a] = ("LOGICAL_TABLE", "WORKSHEET", "Loop A", model(loop_a, "Loop A",
                                                                    ("Loop B", loop_b)), [])
    objects[loop_b] = ("LOGICAL_TABLE", "WORKSHEET", "Loop B", model(loop_b, "Loop B",
                                                                    ("Loop A", loop_a)), [])
    _, result = _scan(FakeCluster(objects=objects), kinds={"MODEL"})
    loops = [r for r in result["information_only"] if r["name"] in ("Loop A", "Loop B")]
    assert len(loops) == 2 and all(not r["warehouses_complete"] for r in loops)


def test_connection_settings_never_reach_the_result():
    _, result = _scan()
    text = json.dumps(result)
    assert "marker-x9" not in text


# --------------------------------------------------------------------- the warehouse map

def _registry():
    conns = Connections(by_id={"c-bq": "GOOGLE_BIGQUERY", "c-sf": "SNOWFLAKE"},
                        by_name={"BQ Prod": "GOOGLE_BIGQUERY", "SF Prod": "SNOWFLAKE"})
    reg = Warehouses(FakeCluster(), conns, log=lambda m: None)
    return reg


def test_a_ref_resolves_by_obj_id_then_exact_name():
    reg = _registry()
    reg.add(SALES, yaml.safe_load(SALES_MODEL),
            [yaml.safe_load(OBJECTS[ORDERS][3]), yaml.safe_load(OBJECTS[RATES][3])])
    reg.add(SHIPPING, yaml.safe_load(SHIPPING_MODEL), [yaml.safe_load(OBJECTS[SHIPMENTS][3])])
    both = (["GOOGLE_BIGQUERY", "SNOWFLAKE"], True)
    assert reg.of_refs([{"obj_id": "Sales-00000000"}]) == both
    assert reg.of_refs([{"name": "Shipping"}]) == (["SNOWFLAKE"], True)
    assert reg.of_refs([{"name": "shipping"}]) == ([], False)    # exact name only
    assert reg.of_refs([{"obj_id": "nope", "name": "Shipping"}]) == (["SNOWFLAKE"], True)
    assert any("shipping" in g for g in reg.gaps)


def test_an_ambiguous_name_takes_every_candidate():
    reg = _registry()
    reg.add(SALES, yaml.safe_load(SALES_MODEL),
            [yaml.safe_load(OBJECTS[ORDERS][3]), yaml.safe_load(OBJECTS[RATES][3])])
    other = SHIPPING_MODEL.replace("name: Shipping", "name: Sales")
    reg.add(SHIPPING, yaml.safe_load(other), [yaml.safe_load(OBJECTS[SHIPMENTS][3])])
    assert reg.of_refs([{"name": "Sales"}]) == (["GOOGLE_BIGQUERY", "SNOWFLAKE"], True)


def test_a_table_ref_without_a_guid_is_matched_by_name_in_its_own_export():
    reg = _registry()
    no_fqn = SHIPPING_MODEL.replace(f"    fqn: {SHIPMENTS}\n", "")
    assert no_fqn != SHIPPING_MODEL
    reg.add(SHIPPING, yaml.safe_load(no_fqn), [yaml.safe_load(OBJECTS[SHIPMENTS][3])])
    assert reg.of_object(SHIPPING) == (["SNOWFLAKE"], True)
    reg2 = _registry()
    reg2.add(SHIPPING, yaml.safe_load(no_fqn), [])
    assert reg2.of_object(SHIPPING) == ([], False)
    assert any("has no GUID" in g for g in reg2.gaps)


# ----------------------------------------------------------------------------- outputs

def test_check_out_dir_refuses_the_repo_and_accepts_elsewhere(tmp_path):
    assert check_out_dir(REPO / "docs") is not None
    assert check_out_dir(REPO / "docs" / "not-yet" / "made") is not None
    assert check_out_dir(tmp_path / "out") is None
    (tmp_path / "file").write_text("x")
    assert check_out_dir(tmp_path / "file") is not None


def test_write_outputs_refuses_the_repo():
    _, result = _scan()
    with pytest.raises(OutDirRefused):
        write_outputs(result, REPO / "docs" / "scan-out")


def test_write_outputs_writes_findings_report_and_tml(tmp_path):
    _, result = _scan()
    out = tmp_path / "out"
    summary = write_outputs(result, out)
    assert summary["out"] == str(out)
    findings = json.loads((out / "findings.json").read_text())
    assert "corrected_tml" not in findings
    assert {_key(f) for f in findings["findings"]} == EXPECTED_FINDINGS
    assert (out / "report.md").read_text() == render_report(findings)
    tml = sorted(p.name for p in (out / "tml").iterdir())
    assert len(tml) == 12
    lb = out / "tml" / f"liveboard-{LIVEBOARD}.tml"
    assert yaml.safe_load(lb.read_text()) == yaml.safe_load(_corrected(result, LIVEBOARD))
    diff = (out / "tml" / f"liveboard-{LIVEBOARD}.diff").read_text()
    changed = [ln for ln in diff.splitlines()
               if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    assert len(changed) == 8 and all("expr:" in ln for ln in changed)


def test_a_rerun_removes_the_corrected_tml_of_the_last_run(tmp_path):
    out = tmp_path / "out"
    _, result = _scan()
    write_outputs(result, out)
    keep = out / "tml" / "mine.txt"
    keep.write_text("not the scan's")
    _, clean = _scan(kinds={"SET"}, assume_warehouse="SNOWFLAKE")
    summary = write_outputs(clean, out)
    assert summary["total"] == 0
    assert [p.name for p in (out / "tml").iterdir()] == ["mine.txt"]


# ------------------------------------------------------------------------------ report

def test_report_lists_wrong_values_before_query_fails_then_the_other_lists():
    _, result = _scan()
    report = render_report(result)
    order = ["## wrong-values", "## query-fails", "## Review by hand", "## Not checkable",
             "## Information only", "## Skipped"]
    positions = [report.index(h) for h in order]
    assert positions == sorted(positions)
    assert f"({BASE}/#/pinboard/{LIVEBOARD}/{g('c1')})" in report
    assert f"tml/model-{SALES}.tml" in report
    assert "`'yyyymm'`" in report and "`'%Y%m'`" in report


@pytest.mark.parametrize("parent, label", [(SALES, "(on Model Sales)"),
                                           (LEGACY, "(on Worksheet Sales Legacy)")])
def test_report_names_a_sets_parent_by_its_kind(parent, label):
    class SetOn(FakeCluster):
        def get(self, path, params=None, raise_for_status=True, timeout=None):
            if path.startswith(COHORT_DETAIL) and parent != SALES:   # move the Set
                path = path.replace(SALES, "x").replace(parent, SALES)
            return super().get(path, params, raise_for_status, timeout)

    _, result = _scan(SetOn(), kinds={"SET"})
    assert result["objects"][SET]["model_kind"] == ("MODEL" if parent == SALES
                                                    else "WORKSHEET")
    assert f"[Top Months]({BASE}/#/data/tables/{parent}) {label}" in render_report(result)


def test_report_names_a_sets_parent_without_a_kind_when_it_was_never_read():
    _, result = _scan(kinds={"SET"}, assume_warehouse="BIGQUERY")
    assert result["objects"][SET]["model_kind"] is None
    assert f"[Top Months]({BASE}/#/data/tables/{SALES}) (on Sales)" in render_report(result)


def test_report_says_an_assumed_warehouse_was_assumed():
    _, result = _scan(kinds=LOGICAL, assume_warehouse="BIGQUERY")
    assert result["assumed_warehouse"] == "BIGQUERY"
    assert summarize(result, Path("/nowhere"))["complete"] is True
    report = render_report(result)
    assert ("- Complete: yes. Every object in scope was read and every formula's "
            "warehouse was assumed to be BIGQUERY, not read.") in report
    assert "warehouse is known" not in report


def test_report_escapes_names():
    _, result = _scan()
    result["findings"][0]["name"] = "a | b ] [c"
    report = render_report(result)
    assert "a \\| b \\] \\[c" in report


# A value read from the cluster, in every place report.md shows one. The backslashes would
# undo an escape that left them alone (`\[x\](…)` -> `\\[x\\](…)`, a live link).
EVIL = "[Click me](https://evil.example/b)"
EVIL_VALUES = [EVIL, "\\[Click me\\](https://evil.example/b)",
               "![Click me](https://evil.example/b)"]


def _live_markdown(report: str) -> str:
    """The report without its code spans, where Markdown makes no link."""
    return re.sub(r"`[^`]*`", "", report)


def _assert_no_link_but_ours(report: str) -> None:
    text = _live_markdown(report)
    assert "https://evil.example" in text                 # the values are there...
    assert not re.search(r"(?<!\\)(?:\\\\)*\[Click", text)      # ...and open no link
    assert not re.search(r"(?<!\\)(?:\\\\)*\]\(https://evil", text)


def _poison(result: dict, value: str) -> dict:
    result.update(cluster_version=value, version_note=value, notes=[value],
                  gaps=[value], org={"id": value, "name": value},
                  scope={"types": [value], "guids": [], "full_run": False},
                  scanned={value: 1})
    for key in ("findings", "information_only", "not_checkable"):
        for row in result[key]:
            row.update(name=value, formula_name=value, viz_name=value, cohort_name=value,
                       warehouses=[value], url=None)
    for entry in result["objects"].values():
        entry.update(model_name=value, rewrite_error=None, validation=value)
    first = next(iter(result["objects"].values()))
    first.update(rewrite_error=value)
    result["skipped"] = [{"kind": value, "name": value, "guid": value, "reason": value},
                         {"kind": "SET", "set_listing": True, "name": value, "guid": value,
                          "reason": value}]
    result["system_unreadable"] = [dict(r) for r in result["skipped"]]
    return result


@pytest.mark.parametrize("value", EVIL_VALUES)
def test_report_escapes_every_value_read_from_the_cluster(value):
    _, result = _scan()
    _assert_no_link_but_ours(render_report(_poison(result, value)))


@pytest.mark.parametrize("value", EVIL_VALUES)
def test_report_escapes_the_assumed_warehouse_of_a_complete_scan(value):
    _, result = _scan(kinds=LOGICAL, assume_warehouse="BIGQUERY")
    result["assumed_warehouse"] = value
    report = render_report(result)
    assert "- Complete: yes." in report
    _assert_no_link_but_ours(report)


def _md_links(report: str) -> list:
    """Every link and image target a CommonMark parser (with GFM tables) finds."""
    markdown_it = pytest.importorskip("markdown_it")    # installed with rich, via typer
    found: list = []

    def walk(tokens):
        for tok in tokens:
            if tok.type in ("link_open", "image"):
                found.append(tok.attrGet("href") or tok.attrGet("src"))
            walk(tok.children or [])

    walk(markdown_it.MarkdownIt("commonmark").enable("table").parse(report))
    return found


@pytest.mark.parametrize("value", EVIL_VALUES + ["<https://evil.example/c>",
                                                 "[a]: https://evil.example/d\n[a]"])
def test_a_markdown_parser_finds_no_link_a_cluster_value_made(value):
    _, result = _scan()
    clean = _md_links(render_report(result))
    assert clean and not any("evil" in link for link in clean)
    assert _md_links(render_report(_poison(result, value))) == []   # url=None: none of ours


def _md_blocks(report: str) -> list:
    """The block structure a CommonMark parser (with GFM tables) finds: each heading's
    text, and each table row's cell count."""
    markdown_it = pytest.importorskip("markdown_it")    # installed with rich, via typer
    tokens = markdown_it.MarkdownIt("commonmark").enable("table").parse(report)
    blocks, cells = [], None
    for i, tok in enumerate(tokens):
        if tok.type == "heading_open":
            blocks.append(("heading", tokens[i + 1].content))
        elif tok.type == "tr_open":
            cells = 0
        elif tok.type in ("th_open", "td_open"):
            cells += 1
        elif tok.type == "tr_close":
            blocks.append(("row", cells))
    return blocks


# CommonMark ends a line at `\r` and `\r\n` as well as `\n`: a carriage return in a
# cluster value would split a table row, or start a heading or a row of its own.
@pytest.mark.parametrize("value", [
    "x\r## Forged heading", "x\r\n## Forged heading", "x\r| forged | row |",
    "a\rb\r\nc\nd", "x\r[a]: https://evil.example/e\r[a]",
])
def test_a_carriage_return_in_a_cluster_value_cannot_split_a_line(value):
    flat = value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    _, poisoned = _scan()
    _, plain = _scan()
    for result in (poisoned, plain):
        for key in ("findings", "information_only", "not_checkable"):
            for row in result[key]:
                row["format"] = value if result is poisoned else flat
    report = render_report(_poison(poisoned, value))
    expected = render_report(_poison(plain, flat))
    assert "\r" not in report
    assert report == expected
    blocks = _md_blocks(report)
    assert not any(kind == "heading" and "Forged" in text for kind, text in blocks
                   if isinstance(text, str))
    assert _md_blocks(report) == _md_blocks(expected)
    assert _md_links(report) == []


@pytest.mark.parametrize("kinds", [ALL, LOGICAL])
def test_report_header_names_what_the_scan_never_reads(kinds):
    _, result = _scan(kinds=kinds)
    report = render_report(result)
    header = report[:report.index("\n## ")]
    line = next(x for x in header.splitlines() if x.startswith("- Never read"))
    for part in ("hidden and auto-created objects", "row-level-security rule expressions "
                 "(BL-724)", "Liveboard visualizations with no `id`",
                 "SQL pass-through formulas"):
        assert part in line


def test_report_keeps_its_own_links():
    _, result = _scan()
    assert f"[Top Months]({BASE}/#/data/tables/{SALES})" in render_report(result)


def test_report_shows_every_cluster_value_through_one_escape():
    import inspect
    import ts_cli.date_formats.report as report_module
    calls = re.findall(r"\b_md\(", inspect.getsource(report_module))
    assert len(calls) == 1      # inside `_text`, which every cluster value goes through


# ---------------------------------------------------------------------------------
# The Org scanned
# ---------------------------------------------------------------------------------

def test_the_org_scanned_is_read_from_the_session_user():
    cluster, result = _scan(FakeCluster(current_org={"id": 7, "name": "ORG1"}),
                            kinds=LOGICAL)
    assert result["org"] == {"id": 7, "name": "ORG1"}
    assert len([c for c in cluster.calls if c[1] == SESSION_USER]) == 1
    summary = summarize(result, Path("/nowhere"))
    assert summary["org"] == {"id": 7, "name": "ORG1"}
    assert summary["assumed_warehouse"] is None
    assert "- Org: ORG1 (id 7)" in render_report(result)


@pytest.mark.parametrize("cluster", [FakeCluster(current_org=None),
                                     FakeCluster(session_status=500)])
def test_an_org_the_session_does_not_name_is_null(cluster):
    _, result = _scan(cluster, kinds=LOGICAL)
    assert result["org"] is None
    assert summarize(result, Path("/nowhere"))["org"] is None
    assert "- Org: unknown" in render_report(result)


def test_an_org_name_is_escaped_in_the_report():
    _, result = _scan(FakeCluster(current_org={"id": 3, "name": "a | b"}), kinds=LOGICAL)
    assert "- Org: a \\| b (id 3)" in render_report(result)


def test_the_org_asked_for_is_accepted():
    _, result = _scan(FakeCluster(current_org={"id": 7, "name": "ORG1"}), kinds=LOGICAL,
                      org_id=7)
    assert result["org"] == {"id": 7, "name": "ORG1"}


@pytest.mark.parametrize("cluster,said", [
    (FakeCluster(), "the session is in Primary (id 0)"),
    (FakeCluster(current_org={"id": 0}), "the session is in an unnamed Org (id 0)"),
    (FakeCluster(current_org=None), "the session did not say which Org it is in"),
    (FakeCluster(session_status=500), "HTTP 500"),
])
def test_a_session_not_shown_in_the_org_asked_for_is_refused_before_any_listing(
        cluster, said):
    with pytest.raises(OrgMismatch) as exc:
        _scan(cluster, kinds=LOGICAL, org_id=7)
    assert "Org id 7" in str(exc.value) and said in str(exc.value)
    assert [c[1] for c in cluster.calls] == [SESSION_USER]


def test_summary_carries_the_assumed_warehouse():
    _, result = _scan(kinds=LOGICAL, assume_warehouse="BIGQUERY")
    assert summarize(result, Path("/nowhere"))["assumed_warehouse"] == "BIGQUERY"


def test_the_org_refusal_says_a_token_profile_cannot_switch_org():
    with pytest.raises(OrgMismatch) as exc:
        _scan(FakeCluster(), kinds=LOGICAL, org_id=7)
    assert "(token_env) cannot switch Org" in str(exc.value)


# ---------------------------------------------------------------------------------
# Authentication failures stop the scan
# ---------------------------------------------------------------------------------

AUTH_MSG = "Authentication failed (401) for profile 'p'.\nPassword may be wrong or expired."


class FailsOn(FakeCluster):
    """Raises `exit` on every request to `path`, as the client does."""

    def __init__(self, path, exit, **kwargs):
        super().__init__(**kwargs)
        self.fail_path, self.exit = path, exit

    def get(self, path, params=None, raise_for_status=True, timeout=None):
        if path == self.fail_path:
            raise self.exit
        return super().get(path, params, raise_for_status, timeout)

    def post(self, path, json=None, raise_for_status=True, timeout=None):
        if path == self.fail_path:
            raise self.exit
        return super().post(path, json, raise_for_status, timeout)


@pytest.mark.parametrize("path", [SESSION_USER, CONNECTION_SEARCH, METADATA_SEARCH,
                                  TML_EXPORT, TML_IMPORT])
def test_an_authentication_failure_stops_the_scan_with_the_clients_message(path):
    with pytest.raises(SystemExit) as exc:
        _scan(FailsOn(path, SystemExit(AUTH_MSG)), kinds=LOGICAL)
    assert exc.value.code == AUTH_MSG


def test_a_retry_exhaustion_exit_is_a_reason_not_a_stop():
    _, result = _scan(FailsOn(CONNECTION_SEARCH, SystemExit(1)), kinds=LOGICAL)
    assert any("connection search failed" in g and "SystemExit" in g
               for g in result["gaps"])


def test_a_retry_exhaustion_exit_on_validation_is_reported_on_the_object():
    _, result = _scan(FailsOn(TML_IMPORT, SystemExit(1)), kinds=LOGICAL)
    validations = [o["validation"] for o in result["objects"].values() if o["tml_path"]]
    assert validations and all(v.startswith("validation could not run: SystemExit")
                               for v in validations)



@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("org_id", [None, 7])
def test_a_refused_credential_on_the_session_read_stops_before_the_org_check(status, org_id):
    cluster = FakeCluster(session_status=status)
    with pytest.raises(SystemExit) as exc:
        _scan(cluster, kinds=LOGICAL, org_id=org_id)
    assert not isinstance(exc.value, OrgMismatch)
    assert f"answered HTTP {status}, so the credential was refused" in exc.value.code
    assert "Refresh credential" in exc.value.code and "ts auth logout" in exc.value.code
    assert [c[1] for c in cluster.calls] == [SESSION_USER]


def _token_endpoint_error(status=500):
    """The HTTPError the client raises from `_authenticate` when `auth/token/full`
    answers `status` (500 is the OIDC wrong-password shape)."""
    import requests

    def _authenticate():
        resp = requests.models.Response()
        resp.status_code = status
        resp.url = BASE + "/elsewhere"     # the URL is not what identifies it
        raise requests.HTTPError("500 Server Error", response=resp)
    try:
        _authenticate()
    except requests.HTTPError as exc:
        return exc


@pytest.mark.parametrize("path", [CONNECTION_SEARCH, METADATA_SEARCH, TML_IMPORT])
def test_a_token_endpoint_error_mid_scan_stops_the_scan(path):
    with pytest.raises(SystemExit) as exc:
        _scan(FailsOn(path, _token_endpoint_error()), kinds=LOGICAL)
    assert "auth/token/full answered HTTP 500 while the client was getting a token" \
        in exc.value.code
    assert "Refresh credential" in exc.value.code


@pytest.mark.parametrize("status", [502, 503, 504])
def test_an_unavailable_token_endpoint_says_try_again_not_refresh(status):
    """A gateway error from `auth/token/full` says nothing about the credential, so the
    message must not send the user to replace a credential that may be fine."""
    with pytest.raises(SystemExit) as exc:
        _scan(FailsOn(CONNECTION_SEARCH, _token_endpoint_error(status)), kinds=LOGICAL)
    message = exc.value.code
    assert f"auth/token/full answered HTTP {status}" in message
    assert "unavailable" in message and "try again" in message
    assert "Refresh credential" not in message and "ts auth logout" not in message


def test_an_http_error_from_the_read_itself_is_a_reason():
    import requests
    resp = requests.models.Response()
    resp.status_code = 500
    resp.url = BASE + CONNECTION_SEARCH
    _, result = _scan(FailsOn(CONNECTION_SEARCH, requests.HTTPError("500", response=resp)),
                      kinds=LOGICAL)
    assert any("connection search failed" in g and "HTTPError" in g for g in result["gaps"])


def test_a_name_opening_with_an_emoji_parses():
    # Live 2026-12-13: a viz name opening with U+1F537 failed as "expected <block end>",
    # because the non-printable cleanup drops characters past U+FFFD and left
    # `name:  'Nichtkunde' im ...`. The raw text is valid YAML and must be read as is.
    from ts_cli.date_formats.resolve import _parse_item
    edoc = "guid: abc\nliveboard:\n  name: \U0001F537 'Nichtkunde' im Namen\n"
    item = _parse_item({"info": {"id": "abc", "status": {"status_code": "OK"}}, "edoc": edoc})
    assert item.reason is None
    assert item.doc["liveboard"]["name"].endswith("'Nichtkunde' im Namen")
