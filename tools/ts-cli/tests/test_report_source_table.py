"""Uses of a column that no dependents list shows, and who may prove there are none.

A SQL View that names the column's warehouse name, a join between two Tables, a row-level security
rule on another Table, another column's currency: each can be the only use there is, so missing
one gives SAFE_TO_DROP. Each test runs the whole report over a synthetic estate.
"""
from __future__ import annotations

import json

import pytest

from ts_cli.report.source_table import table_joins

from report_estate import (
    DOES_NOT_EXIST, RLS, UNABLE_TO_FIND, asked, column_estate, report, rls_through, row, verdict, why,
)
from test_report_safe_verdict import (
    DEPENDENTS, LOW, MEDIUM, SAFE, SECURITY, STOP, warned, with_model,
)

HIGH = ("HIGH", "PLAN_REQUIRED_WITH_PER_VIZ_DECISIONS")


def renamed(**kw):
    """Column "Customer Region", CUST_RGN_CD in the warehouse, on Table ORDERS."""
    return column_estate().add("c", "Column", name="Customer Region", owner="t",
                               db="CUST_RGN_CD", **kw)


class TestWarehouseName:
    @pytest.mark.parametrize("sql", [
        "select CUST_RGN_CD from orders", "select cust_rgn_cd from orders",
        'select "Customer Region" from v'])
    def test_a_sql_view_is_searched_for_both_names(self, sql):
        out = report(renamed().add("q", "SQL View", name="Raw", sql_query=sql))
        assert verdict(out) == MEDIUM
        assert row(out, "SQL views")["found"] == 1

    def test_a_view_that_matches_both_names_counts_once(self):
        e = renamed().add("q", "SQL View", sql_query='select CUST_RGN_CD "Customer Region" from x')
        assert row(report(e), "SQL views")["found"] == 1

    def test_neither_name_is_safe(self):
        assert verdict(report(renamed().add("q", "SQL View", sql_query="select RGN from x"))) == SAFE

    @pytest.mark.parametrize("columns", [
        [], [{"name": "Other", "db_column_name": "OTHER"}], [{"name": "Customer Region"}], None])
    def test_a_name_that_could_not_be_read_makes_the_scan_incomplete(self, columns):
        e = renamed()
        e.tml["t"]["columns"] = columns
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert row(out, "SQL views")["checked"] is False
        assert warned(out, "SQL", "warehouse")

    def test_that_blocks_at_any_risk(self):
        """A SQL View not found is a gap in the dependents list, as a failed scan is."""
        e = with_model(filters=[{"column": ["REGION"]}])
        assert verdict(report(e)) == HIGH
        e.tml["t"] = {"columns": []}
        assert verdict(report(e)) == DEPENDENTS

    def test_security_rules_may_use_either_name(self):
        for column in ("Customer Region", "CUST_RGN_CD"):
            own = {"rls_rules": {"table_paths": [{"id": "p", "table": "ORDERS", "column": [column]}],
                                 "rules": [{"name": "r", "expr": f"[p::{column}] = ts_groups"}]}}
            e = renamed()
            e.tml["t"] = own
            assert verdict(report(e)) == STOP, column
            e = renamed()
            e.csr = [column]
            assert verdict(report(e)) == STOP, column

    def test_a_column_security_rule_is_found_by_the_columns_guid(self):
        e = renamed()
        e._csr = lambda a, b: (200, [{"table_guid": "t", "column_security_rules": [
            {"column": {"id": "c", "name": "an older name"}, "groups": []}]}])
        assert verdict(report(e)) == STOP


class TestSqlViewListing:
    def test_only_sql_views_are_listed_and_hidden_ones_are_asked_for(self):
        e = with_model().add("q", "SQL View", sql_query="select REGION from x")
        e.concealed.add("q")
        assert verdict(report(e)) == MEDIUM
        (body,) = [body for step, _, body in e.calls if step == "sql list"]
        assert body["metadata"] == [{"type": "LOGICAL_TABLE", "subtypes": ["SQL_VIEW"]}]
        assert asked(e, "sql export") == [["q"]]

    def test_every_page_is_read(self):
        e = column_estate()
        for i in range(120):
            e.add(f"q{i}", "SQL View", sql_query="select REGION from x" if i == 119 else "select 1")
        assert row(report(e), "SQL views")["found"] == 1
        assert len(asked(e, "sql list")) == 3

    def test_a_listing_that_ignores_the_filter_is_still_filtered(self):
        """A build that returns every object must not count the Tables as unread SQL Views."""
        e = with_model().add("q", "SQL View", sql_query="select 1")
        real = e._sql_list
        e._sql_list = lambda a, b: real(a, {**b, "metadata": [{"type": "LOGICAL_TABLE"}]})
        assert verdict(report(e)) == LOW
        assert asked(e, "sql export") == [["q"]]


class TestVisibility:
    """Only an administrator is shown every object, so only they can prove a column unused."""

    def test_an_unseen_sql_view_is_not_safe(self):
        e = column_estate().add("q", "SQL View", sql_query="select REGION from x")
        e.admin = False
        e.unseen.add("q")
        out = report(e)
        assert verdict(out) == LOW
        assert "administrator" in why(out)

    @pytest.mark.parametrize("how", [401, 403, 500, "network", "shape"])
    def test_a_failed_read_means_not_shown_and_never_ends_the_report(self, how):
        out = report(column_estate().breaks("session", how))
        assert verdict(out) == LOW
        assert "administrator" in why(out)

    def test_a_credential_error_on_this_read_does_not_end_the_report(self):
        e = column_estate()
        def refuse(*_a, **_k):
            raise SystemExit("Authentication failed: the token was refused")
        e.get = refuse
        assert verdict(report(e)) == LOW

    def test_other_verdicts_are_unchanged(self):
        def tags(admin):
            low, medium = with_model(), column_estate().add("f", "Feedback", ["c"])
            stop = column_estate().add("t", "Table", name="ORDERS", **RLS)
            blocked = column_estate().breaks("actions", 500)
            for e in (low, medium, stop, blocked):
                e.admin = admin
            return [(verdict(report(e)), why(report(e))) for e in (low, medium, stop, blocked)]
        assert tags(admin=False) == tags(admin=True)

    def test_it_is_read_once_and_only_when_the_verdict_rests_on_it(self):
        clean, used = column_estate(), with_model()
        report(clean), report(used)
        assert len(asked(clean, "session")) == 1
        assert len(asked(used, "session")) == 0


class TestPublishedTable:
    """The report sees one Org. A Table that others have too may be used there."""

    def in_orgs(self, here=0, e=None, **header):
        e = e or column_estate()
        e.here, e.org_header = here, header
        return e

    @pytest.mark.parametrize("here,header,count", [
        (0, {"orgIds": [0, 101], "ownerOrgId": 0}, 1),
        (0, {"orgIds": [102, 0, 101], "ownerOrgId": 0}, 2),
        (None, {"orgIds": [0, 101, 102], "ownerOrgId": 0}, 2),
        (0, {"orgIds": [0, 101]}, 1),
        # Signed in to an Org that the owner published it to.
        (101, {"orgIds": [55, 101], "ownerOrgId": 55}, 1),
        (101, {"orgIds": [55, 101, 102], "ownerOrgId": 55}, 2),
        (101, {"orgIds": [101], "ownerOrgId": 55}, 1),
        (101, {"orgIds": [55], "ownerOrgId": 55}, 1),
        (101, {"ownerOrgId": 55}, 1)])
    def test_nothing_found_is_low_not_safe(self, here, header, count):
        e = self.in_orgs(here, **header)
        out = report(e)
        assert verdict(out) == LOW
        assert f"{count} other Org(s)" in why(out) and "not visible to this report" in why(out)
        assert warned(out, "'ORDERS' is published", f"{count} other Org(s)", "not visible")
        assert len(asked(e, "details")) == len(asked(e, "session")) == 1

    @pytest.mark.parametrize("here,header", [
        (0, {"orgIds": [0], "ownerOrgId": 0}), (101, {"orgIds": [101], "ownerOrgId": 101}),
        ("0", {"orgIds": [0], "ownerOrgId": 0}), (0, {"orgIds": ["0"], "ownerOrgId": 0}),
        (None, {"orgIds": [101], "ownerOrgId": 101}),
        # A cluster without Orgs.
        (None, {}), (0, {}), (0, {"ownerOrgId": 0}), (None, {"ownerOrgId": 0}),
        (0, {"orgIds": None, "ownerOrgId": None})])
    def test_a_table_in_this_org_only_is_still_safe(self, here, header):
        out = report(self.in_orgs(here, **header))
        assert verdict(out) == SAFE
        assert out["warnings"] == []

    def test_other_verdicts_stand_and_carry_the_warning(self):
        def reports(**header):
            estates = [
                with_model(), column_estate().add("f", "Feedback", ["c"]),
                two_tables().join("j", "t", "n", ("c", "nr")),
                column_estate().add("t", "Table", name="ORDERS", **RLS),
                column_estate().breaks("actions", 500), column_estate().breaks("csr", 500)]
            outs = [report(self.in_orgs(e=e, **header)) for e in estates]
            return outs + [report(self.in_orgs(**header), "t")]
        own, shared = reports(orgIds=[0]), reports(orgIds=[0, 101, 102], ownerOrgId=0)
        assert [(verdict(out), why(out)) for out in own] == [(verdict(o), why(o)) for o in shared]
        assert [verdict(out) for out in own] == [
            LOW, MEDIUM, HIGH, STOP, DEPENDENTS, SECURITY, LOW]
        assert all(warned(out, "'ORDERS' is published", "2 other Org(s)") for out in shared)
        assert not any(warned(out, "published") for out in own)

    def test_the_orgs_are_counted_not_named(self):
        out = report(self.in_orgs(0, orgIds=[0, 98765, 98766], ownerOrgId=0))
        assert "9876" not in json.dumps(out)

    @pytest.mark.parametrize("fmt", ["render_text", "render_md"])
    def test_every_format_shows_it(self, fmt):
        from ts_cli.commands.metadata import _dict_to_report
        from ts_cli.report import formatters
        for e, times in ((column_estate(), 2), (with_model(), 1)):      # the reason and the warning
            out = report(self.in_orgs(e=e, orgIds=[0, 101], ownerOrgId=0))
            assert getattr(formatters, fmt)(_dict_to_report(out)).count("1 other Org(s)") == times

    def test_a_user_who_is_not_an_administrator_is_told_both(self):
        e = self.in_orgs(orgIds=[0, 101], ownerOrgId=0)
        e.admin = False
        assert "administrator" in why(report(e)) and "1 other Org(s)" in why(report(e))

    @pytest.mark.parametrize("how", [401, 500, "network", "shape"])
    def test_a_failed_session_read_leaves_the_header_to_count(self, how):
        e = self.in_orgs(orgIds=[0, 101, 102], ownerOrgId=0).breaks("session", how)
        assert "2 other Org(s)" in why(report(e))

    @pytest.mark.parametrize("source", ["c", "t"])
    def test_no_header_is_not_read_as_unpublished(self, source):
        e = column_estate()
        e.org_header = None
        out = report(e, source)
        assert verdict(out) == SECURITY
        assert warned(out, "ORDERS", "no header") and not warned(out, "published")

    @pytest.mark.parametrize("header", [None, {}, [], "x"])
    def test_a_header_that_is_empty_or_no_object(self, header):
        e = column_estate()
        real = e._details
        e._details = lambda a, b: (200, [{**real(a, b)[1][0], "metadata_header": header}])
        assert verdict(report(e)) == SECURITY

    def test_org_ids_of_another_shape_are_not_read_as_unpublished(self):
        assert verdict(report(self.in_orgs(orgIds=5, ownerOrgId=0))) == SECURITY

    def test_the_warning_stands_when_only_the_joins_are_unknown(self):
        e = self.in_orgs(orgIds=[0, 101], ownerOrgId=0)
        real = e._details
        e._details = lambda a, b: (200, [{**real(a, b)[1][0], "metadata_detail": None}])
        out = report(e)
        assert verdict(out) == SECURITY
        assert warned(out, "published", "1 other Org(s)")


def two_tables(**kw):
    """ORDERS and REGIONS, each with a REGION column."""
    return column_estate().add("n", "Table", name="REGIONS", **kw).add(
        "nr", "Column", name="REGION", owner="n").add("d", "Column", name="AMOUNT", owner="t")


class TestTableJoins:
    @pytest.mark.parametrize("ends", [("t", "n", ("c", "nr")), ("n", "t", ("nr", "c"))])
    def test_a_join_on_the_column_needs_a_plan_whichever_table_declares_it(self, ends):
        source, target, pair = ends
        out = report(two_tables().join("by_region", source, target, pair))
        assert verdict(out) == HIGH
        assert row(out, "Joins")["found"] == 1 and row(out, "Joins")["checked"] is True
        assert "by_region" in why(out) and "REGIONS" in why(out)

    def test_a_join_on_another_column_is_no_use_of_this_one(self):
        out = report(two_tables().join("by_amount", "t", "n", ("d", "nr")))
        assert verdict(out) == SAFE
        assert row(out, "Joins") == {"type": "Joins", "checked": True, "found": 0}

    def test_the_second_column_of_a_join_counts(self):
        assert verdict(report(two_tables().join("j", "n", "t", ("nr", "d"), ("nr", "c")))) == HIGH

    def test_a_join_known_only_from_the_tml_counts(self):
        """A join whose details leave the column out: the join condition still names it."""
        for ends in (("t", "n", ("c", "nr")), ("n", "t", ("nr", "c"))):
            e = two_tables().join("j", *ends)
            real = e._details
            def without(a, b):
                status, body = real(a, b)
                for side in ("relationships", "destinationRelationships"):
                    for join in body[0]["metadata_detail"][side]:
                        join.update(sourceColumns=["d"], targetColumns=["d"], content={})
                return status, body
            e._details = without
            out = report(e)
            assert verdict(out) == HIGH
            assert row(out, "Joins")["found"] == 1

    def test_a_join_without_its_columns_leaves_the_row_unchecked(self):
        e = two_tables().join("j", "t", "n")
        out = report(e)
        assert row(out, "Joins")["checked"] is False
        assert verdict(out) == DEPENDENTS
        assert warned(out, "j", "columns")

    def test_a_table_joined_twice_or_to_itself_is_exported_once(self):
        e = two_tables().join("a", "t", "n", ("d", "nr")).join("b", "n", "t", ("nr", "d"))
        e.join("self", "t", "t", ("d", "d"))
        assert verdict(report(e)) == SAFE
        assert asked(e, "neighbours") == [["n"]]

    @pytest.mark.parametrize("ends", [("t", "n", ("d", "nr")), ("n", "t", ("nr", "d"))])
    def test_a_whole_table_with_joins_is_low_and_says_so(self, ends):
        out = report(two_tables().join("by_amount", *ends), "t")
        assert verdict(out) == LOW
        assert "by_amount" in why(out) and "REGIONS" in why(out)
        assert row(out, "Joins")["found"] == 1

    @pytest.mark.parametrize("how", [400, 403, 500, "network", "shape"])
    @pytest.mark.parametrize("source", ["c", "t"])
    def test_details_that_could_not_be_read(self, how, source):
        """The joins are unknown, and so are the Tables whose security rules might reach it."""
        out = report(two_tables().breaks("details", how), source)
        assert row(out, "Joins")["checked"] is False
        assert verdict(out) == SECURITY
        assert warned(out, "joins", "ORDERS")

    @pytest.mark.parametrize("body", [
        [], [{"metadata_id": "t"}], [{"metadata_id": "t", "metadata_detail": None}],
        [{"metadata_id": "t", "metadata_detail": {}}],
        [{"metadata_id": "x", "metadata_detail": {"columns": []}}],
        [{"metadata_id": "t", "metadata_detail": {"columns": [], "relationships": {"a": 1}}}],
        [{"metadata_id": "t", "metadata_detail": {"columns": [], "relationships": ["a"]}}],
        [{"metadata_id": "t", "metadata_detail": {"columns": [], "relationships": [{}]}}]])
    def test_an_answer_without_usable_details_is_not_no_joins(self, body):
        e = column_estate()
        e._details = lambda a, b: (200, body)
        assert verdict(report(e)) == SECURITY


class TestTableJoinsInTheDetails:
    """`table_joins` reads the source Table's `metadata_detail`."""

    def _entry(self, **over):
        return {"sourceTable": "t", "destinationTable": "n", "sourceColumns": ["c"],
                "targetColumns": ["k"], "content": {"relationships": []},
                "header": {"owner": "t", "name": "j"}, **over}

    def test_both_sides(self):
        joins = table_joins({"relationships": [self._entry()], "destinationRelationships": [
            self._entry(sourceTable="x", destinationTable="t", header={"owner": "x", "name": "k"})]}, "t")
        assert [(j.name, j.owner, j.others) for j in joins] == [("j", "t", {"n"}), ("k", "x", {"x"})]
        assert joins[0].columns == {"c", "k"}

    def test_columns_given_only_as_pairs(self):
        (join,) = table_joins({"relationships": [self._entry(
            sourceColumns=None, targetColumns=[],
            content={"relationships": [{"sourceColumn": "c", "destinationColumn": "k"}]})]}, "t")
        assert join.columns == {"c", "k"}

    @pytest.mark.parametrize("detail", [
        {"columns": []}, {"relationships": []}, {"columns": [], "relationships": None}])
    def test_none(self, detail):
        assert table_joins(detail, "t") == []

    @pytest.mark.parametrize("detail", [
        None, {}, [], {"error": "x"}, {"relationships": None}, {"relationships": ["x"]},
        {"relationships": [{"sourceTable": "t"}]}])
    def test_an_unknown_shape_is_not_none(self, detail):
        with pytest.raises(RuntimeError):
            table_joins(detail, "t")


def test_a_join_that_only_the_tml_shows_leaves_the_check_unfinished():
    """The details and the TML are two accounts of one Table. If the details leave a join out,
    the Table at its other end is unknown."""
    e = column_estate().add("n", "Table", name="REGIONS").add(
        "nr", "Column", name="ID", owner="n").add("d", "Column", name="AMOUNT", owner="t")
    e.join("j", "t", "n", ("d", "nr"))
    assert verdict(report(e)) == SAFE
    e.undetailed.add("j")
    out = report(e)
    assert verdict(out) == SECURITY
    assert warned(out, "TML declares 1 join(s)", "list 0")


@pytest.mark.parametrize("step", [
    "tml", "details", "neighbours", "csr", "sql list", "sql export", "actions", "dependents"])
def test_a_failure_without_a_message_is_a_failure(step):
    """An empty reason must not read as "no problem"."""
    e = column_estate().add("n", "Table", name="REGIONS").add(
        "nr", "Column", name="ID", owner="n").add("d", "Column", name="AMOUNT", owner="t")
    e.join("j", "n", "t", ("nr", "d")).add("q", "SQL View", sql_query="select 1")
    out = report(e.breaks(step, "silent"))
    assert verdict(out)[0] == "UNVERIFIED"
    assert warned(out, "TimeoutError")


class TestCurrency:
    def test_a_column_that_names_anothers_currency_needs_a_plan(self):
        e = column_estate().add("d", "Column", name="AMOUNT", owner="t", currency="REGION")
        out = report(e)
        assert verdict(out) == MEDIUM
        assert "AMOUNT" in why(out)

    def test_by_its_warehouse_name_too(self):
        e = renamed().add("d", "Column", name="AMOUNT", owner="t", currency="CUST_RGN_CD")
        assert verdict(report(e)) == MEDIUM

    def test_its_own_currency_column_is_no_use_of_it(self):
        e = column_estate().add("d", "Column", name="CODE", owner="t")
        e.currency["c"] = "CODE"
        assert verdict(report(e)) == SAFE


class TestRlsOnAnotherTable:
    @pytest.mark.parametrize("ends", [("t", "n", ("d", "nr")), ("n", "t", ("nr", "d"))])
    @pytest.mark.parametrize("source", ["c", "t"])
    def test_a_rule_on_a_joined_table_that_reaches_the_column_stops(self, ends, source):
        out = report(two_tables(**rls_through("j")).join("j", *ends), source)
        assert verdict(out) == STOP
        assert row(out, "RLS rules")["found"] == 1
        assert "REGIONS" in why(out)

    def test_a_rule_on_a_table_that_only_a_model_brings_stops(self):
        e = two_tables(**rls_through("j")).add("m", "Model", ["c", "nr"])
        assert verdict(report(e)) == STOP
        assert asked(e, "neighbours") == []     # the main export already holds it

    @pytest.mark.parametrize("rules", [
        rls_through("j", column="AMOUNT"),              # another column of this Table
        rls_through("j", table="REGIONS"),              # its own column of the same name
        {"rls_rules": {"table_paths": [{"id": "p", "table": "REGIONS", "column": ["REGION"]}],
                       "rules": [{"name": "r", "expr": "[p::REGION] = ts_groups"}]}}])
    def test_a_rule_that_does_not_reach_the_column(self, rules):
        assert verdict(report(two_tables(**rules).join("j", "n", "t", ("nr", "d")))) == SAFE

    def test_a_table_of_the_same_name_with_a_rule_on_its_own_column(self):
        """Two connections can each hold an ORDERS. A path without a join is the Table's own."""
        e = column_estate().add("n", "Table", name="ORDERS", **RLS).add(
            "nr", "Column", name="REGION", owner="n").add("nk", "Column", name="KEY", owner="n")
        e.add("d", "Column", name="AMOUNT", owner="t").join("j", "n", "t", ("nk", "d"))
        assert verdict(report(e)) == SAFE
        e.tml["n"] = rls_through("j")       # with a join it is about the other ORDERS
        assert verdict(report(e)) == STOP

    @pytest.mark.parametrize("source", ["c", "t"])
    @pytest.mark.parametrize("fault", ["locked", "absent", DOES_NOT_EXIST, UNABLE_TO_FIND])
    def test_an_unread_neighbour_leaves_security_unverified(self, fault, source):
        e = two_tables().join("j", "n", "t", ("nr", "d"))
        if "{}" in fault:
            e.refused["n"] = fault.format("n")
        else:
            getattr(e, fault).add("n")
        out = report(e, source)
        assert verdict(out) == SECURITY
        assert row(out, "RLS rules")["checked"] is False
        # Only an error item tells the name of a Table that declares the join.
        assert warned(out, "security was not read on 1 Table",
                      "'REGIONS' (n): " if fault == "locked" else " n: ")

    def test_an_unread_table_that_the_source_joins_to_is_named(self):
        e = two_tables().join("j", "t", "n", ("d", "nr"))
        e.absent.add("n")
        assert warned(report(e), "security", "'REGIONS' (n)")

    def test_an_unread_neighbour_blocks_whatever_the_risk(self):
        e = two_tables().join("j", "n", "t", ("nr", "c"))
        e.locked.add("n")
        assert verdict(report(e)) == SECURITY

    def test_a_table_the_main_export_failed_to_give_leaves_security_unverified(self):
        e = two_tables().add("m", "Model", ["c", "nr"])
        e.locked.add("n")
        out = report(e)
        assert verdict(out) == SECURITY
        assert warned(out, "security", "(n)", "FORBIDDEN")

    def test_neighbours_are_exported_fifty_at_a_time_and_one_refused_costs_only_itself(self):
        e = two_tables()
        for i in range(70):
            e.add(f"n{i:02}", "Table", name=f"T{i:02}", **(rls_through("j") if i == 69 else {}))
            e.add(f"k{i:02}", "Column", name="K", owner=f"n{i:02}")
            e.join(f"j{i:02}", f"n{i:02}", "t", (f"k{i:02}", "d"))
        assert verdict(report(e)) == STOP
        assert [len(g) for g in asked(e, "neighbours")] == [50, 20]
        e.tml["n69"], e.refused["n03"] = {}, "refused"
        out = report(e)
        assert verdict(out) == SECURITY
        assert warned(out, "security", " n03: HTTP 400") and not warned(out, "n04")

    def test_the_rls_row_states_its_limit(self):
        for source in ("c", "t"):
            assert "more than one join" in row(report(column_estate(), source), "RLS rules")["note"]
        assert "note" not in row(report(column_estate(), with_deep=False), "RLS rules")

    def test_fast_reads_none_of_this(self):
        e = two_tables().join("j", "n", "t", ("nr", "d"))
        report(e, with_deep=False)
        assert not asked(e, "details") + asked(e, "neighbours") + asked(e, "session")


class TestPlainEqualsInYaml:
    """ThoughtSpot writes `oper: =`, which PyYAML's safe loader refuses."""

    def test_in_an_alert(self):
        e = column_estate().add("lb", "Liveboard", ["c"])
        e.alerts["lb"] = ["REGION"]
        out = report(e)
        assert row(out, "Monitor alerts") == {"type": "Monitor alerts", "checked": True, "found": 1}

    def test_in_a_model_filter(self):
        e = with_model(filters=[{"column": ["REGION"], "oper": "=", "values": ["x"]}])
        assert verdict(report(e)) == HIGH

    def test_in_feedback_and_ai_memory(self):
        e = with_model()
        e.terms["m"] = [{"search_tokens": "[REGION]", "feedback_phrase": "="}]
        e.memories["m"] = [{"type": "RULE", "content": {"rule_definition": "REGION", "op": "="}}]
        from report_estate import as_yaml
        real_terms = e._terms
        e._terms = lambda a, b: (200, [{**real_terms(a, b)[1][0], "edoc": as_yaml(
            {"nls_feedback": {"feedback": e.terms["m"]}})}])
        e._memory = lambda a, b: (200, {"content": as_yaml({"memories": e.memories["m"]})})
        out = report(e)
        assert row(out, "Business terms / AI memory")["checked"] is True
        assert row(out, "Business terms / AI memory")["found"] == 2

    def test_a_document_that_is_not_yaml_costs_only_itself(self):
        e = with_model(filters=[{"column": ["REGION"]}]).add("m2", "Model", ["c"], name="Broken")
        real = e._tml
        e._tml = lambda a, b: (200, [{**d, "edoc": "a: [" if d["info"]["id"] == "m2" else d["edoc"]}
                                     for d in real(a, b)[1]])
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "'Broken' (m2)")
        assert row(out, "Model-level filters")["found"] == 1
