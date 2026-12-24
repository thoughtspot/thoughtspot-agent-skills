"""`ts metadata report` must not let a deletion go ahead on a check that failed, was partial, or
found a use.

Each class runs the whole report over a synthetic estate (`report_estate.py`) and reads the
verdict. People delete columns and Tables on that verdict.
"""
from __future__ import annotations

import pytest

from report_estate import (
    DOES_NOT_EXIST, RLS, UNABLE_TO_FIND, asked, column_estate, refusal, refused_with, report, row,
    verdict, why,
)

from ts_cli.report.wording import COLUMN_LIMITS

SAFE = ("SAFE", "SAFE_TO_DROP")
LOW = ("LOW", "REVIEW_RECOMMENDED")
MEDIUM = ("MEDIUM", "PLAN_REQUIRED")
DEPENDENTS = ("UNVERIFIED", "BLOCKED_VERIFY_DEPENDENTS_FIRST")
SECURITY = ("UNVERIFIED", "BLOCKED_VERIFY_SECURITY_FIRST")
STOP = ("STOP", "BLOCKED_RESOLVE_RLS_FIRST")

MODEL_ROWS = ("Joins", "Column alias TML", "Spotter AI surface area", "Model-level filters",
              "Formula references", "Formula / template variables", "Business terms / AI memory",
              "Formula column dependents")


def warned(out, *parts):
    """One warning holds every part."""
    return any(all(p in w for p in parts) for w in out["warnings"])


def with_model(**tml):
    return column_estate().add("m", "Model", ["c"], name="Sales", **tml)


class TestStillSafe:
    """The fix must not simply block everything."""

    def test_a_clean_column_is_safe_to_drop(self):
        out = report(column_estate().add("q", "SQL View", sql_query="select 1"))
        assert verdict(out) == SAFE
        assert out["warnings"] == []
        assert [c["type"] for c in out["coverage"] if not c["checked"]] == [
            "Sets / Cohorts", "Column-level sharing (ACLs)"]

    def test_a_used_column_with_every_check_complete_is_low(self):
        e = with_model().add("a", "Answer", ["m"]).add("lb", "Liveboard", ["m"])
        out = report(e)
        assert verdict(out) == LOW
        assert out["warnings"] == [COLUMN_LIMITS]

    def test_fast_blocks_on_security_as_before(self):
        assert verdict(report(column_estate(), with_deep=False)) == SECURITY


class TestDependentsAnswer:
    """Rule 2: what was asked for against what came back."""

    def test_every_dependent_is_asked_for(self):
        e = column_estate()
        for i in range(120):
            e.add(f"a{i}", "Answer", ["c"])
        assert len(report(e)["dependents"]) == 120

    @pytest.mark.parametrize("fault", ["unlisted", "hidden"])
    @pytest.mark.parametrize("target,label", [("c", "'REGION' (c)"), ("m", "'Sales' (m)")])
    def test_an_object_missing_or_with_withheld_users_blocks(self, fault, target, label):
        e = with_model() if target == "m" else column_estate()
        e.add("a", "Answer", [target])
        getattr(e, fault).add(target)
        e.withheld.add("a")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, label)

    def test_a_missing_set_blocks(self):
        e = column_estate().add("s", "Set", ["c"], name="Top regions")
        e.unlisted.add("s")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "'Top regions' (s)")

    def test_an_answer_that_is_not_a_list_blocks(self):
        out = report(column_estate().breaks("dependents", "shape"))
        assert verdict(out) == DEPENDENTS
        assert warned(out, "not a list", "'REGION' (c)")

    def test_an_object_at_the_limit_blocks_and_feedback_is_not_counted(self, monkeypatch):
        import ts_cli.commands.metadata as md
        import ts_cli.report.walker as walker
        for module in (md, walker):
            monkeypatch.setattr(module, "DEPENDENTS_PER_OBJECT_LIMIT", 3)
        at_limit = column_estate()
        for i in range(3):
            at_limit.add(f"a{i}", "Answer", ["c"])
        out = report(at_limit)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "limit", "'REGION' (c)")
        below = column_estate().add("a0", "Answer", ["c"]).add("a1", "Answer", ["c"])
        for i in range(5):
            below.add(f"f{i}", "Feedback", ["c"])
        assert verdict(report(below)) == MEDIUM      # feedback on the column

    def test_a_missing_liveboard_or_answer_is_a_warning_only(self):
        e = with_model().add("lb", "Liveboard", ["m"], name="Old board").add(
            "a", "Answer", ["m"], name="Old answer")
        e.unlisted.update(("lb", "a"))
        out = report(e)
        assert verdict(out) == LOW
        assert warned(out, "may have been deleted", "'Old board' (lb)", "'Old answer' (a)")

    def test_both_flags_true_is_a_complete_answer(self):
        """For a user who can see everything both flags are true, and nothing was withheld."""
        out = report(column_estate().add("a", "Answer", ["c"]))
        assert verdict(out) == LOW

    def test_dependents_said_to_exist_but_not_listed_are_withheld(self):
        """The two flags contradict the empty list, so the list cannot be trusted."""
        e = column_estate()
        e.contradicted.add("c")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "'REGION' (c)", "not allowed to see")

    @pytest.mark.parametrize("how", [400, 403, 500, "network"])
    @pytest.mark.parametrize("source", ["c", "t"])
    def test_a_failed_request_blocks_and_does_not_end_the_report(self, how, source):
        out = report(column_estate().breaks("dependents", how), source)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "The dependents list may be incomplete")

    def test_a_request_refused_later_in_the_walk_keeps_what_was_found(self):
        e = with_model().add("m2", "Model", ["c"], name="Costs").breaks("dependents", 500, "m")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert {d["guid"] for d in out["dependents"]} == {"m", "m2"}
        assert warned(out, "'Sales' (m)", "500")

    def test_a_refused_credential_still_ends_the_report(self):
        with pytest.raises(SystemExit, match="Authentication failed"):
            report(column_estate().breaks("dependents", 401))

    def test_a_hundred_objects_are_asked_for_at_a_time(self):
        e = column_estate()
        for i in range(230):
            e.add(f"a{i}", "Answer", ["c"])
        assert verdict(report(e)) == LOW
        assert [len(g) for g in asked(e, "dependents")] == [1, 100, 100, 30]

    def test_one_that_gets_no_answer_ends_the_walk(self):
        """Each costs minutes of retries, and the verdict is already blocked."""
        e = column_estate()
        for i in range(230):
            e.add(f"a{i:03}", "Answer", ["c"])
        out = report(e.breaks("dependents", "network", "a150"))
        assert len(asked(e, "dependents")) == 3
        assert verdict(out) == DEPENDENTS

    def test_no_walk_at_all_is_not_safe(self):
        out = report(column_estate().add("a", "Answer", ["c"]), max_depth=0)
        assert verdict(out) == DEPENDENTS

    @pytest.mark.parametrize("kind", ["Model", "View", "SQL View", "Table", "Set"])
    @pytest.mark.parametrize("source", ["c", "t"])
    def test_an_object_left_at_the_depth_limit_blocks_and_is_named(self, kind, source):
        e = column_estate().add("m", kind, ["c"], name="Sales").add("a", "Answer", ["m"])
        out = report(e, source, max_depth=1)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "--depth", "'Sales' (m)")
        assert "--depth" in why(out)

    def test_the_default_depth_can_be_too_small(self):
        e = column_estate().add("v1", "View", ["c"]).add("v2", "View", ["v1"])
        e.add("m", "Model", ["v2"]).add("lb", "Liveboard", ["m"])
        assert verdict(report(e)) == DEPENDENTS
        assert verdict(report(e, max_depth=4)) == LOW

    def test_content_and_feedback_at_the_depth_limit_do_not_block(self):
        e = column_estate().add("a", "Answer", ["c"]).add("lb", "Liveboard", ["c"])
        assert verdict(report(e, max_depth=1)) == LOW
        assert verdict(report(e.add("f", "Feedback", ["c"]), max_depth=1)) == MEDIUM

    def test_a_gap_blocks_whatever_the_risk_found(self):
        e = with_model(filters=[{"column": ["REGION"], "oper": "=", "values": ["x"]}])
        e.unlisted.add("m")
        assert verdict(report(e)) == DEPENDENTS

    @pytest.mark.parametrize("fault", ["unlisted", "hidden"])
    def test_a_formula_columns_users_are_compared_too(self, fault):
        e = with_model(formulas=[{"id": "f", "name": "Net", "expr": "sum ( [REGION] )"}])
        e.add("fc", "Column", name="Net", owner="m").add("a", "Answer", ["fc"])
        getattr(e, fault).add("fc")
        e.withheld.add("a")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "'Net'", "'Sales'")
        assert row(out, "Formula column dependents")["checked"] is False

    @pytest.mark.parametrize("fault", ["unlisted", "hidden"])
    def test_a_found_sql_views_users_are_compared_too(self, fault):
        e = column_estate().add("q", "SQL View", name="Raw", sql_query="select REGION from x")
        e.add("a", "Answer", ["q"])
        getattr(e, fault).add("q")
        e.withheld.add("a")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "Raw")


class TestTheSourcesOwnTable:
    """Rule 3: RLS lives in the Table's TML."""

    @pytest.mark.parametrize("source", ["c", "t"])
    @pytest.mark.parametrize("fault,reason", [
        ("locked", "FORBIDDEN no download access"), ("absent", "missing from ThoughtSpot's answer")])
    def test_no_document_for_the_table_blocks_on_security(self, source, fault, reason):
        e = column_estate().add("t", "Table", name="ORDERS", **RLS)
        assert verdict(report(e, source)) == STOP
        getattr(e, fault).add("t")
        out = report(e, source)
        assert verdict(out) == SECURITY
        assert row(out, "RLS rules")["checked"] is False
        assert warned(out, "RLS", reason)

    def test_the_other_rows_stay_checked(self):
        e = with_model()
        e.locked.add("t")
        out = report(e)
        assert all(row(out, name)["checked"] for name in MODEL_ROWS)

    def test_a_table_document_without_a_table_body_is_not_a_check(self):
        e = column_estate()
        real = e._tml
        e._tml = lambda a, b: (200, [{**d, "edoc": "guid: t\n"} for d in real(a, b)[1]])
        assert verdict(report(e)) == SECURITY


class TestModelsAndViews:
    """Rule 4: a Model or View asked for whose TML did not come back."""

    @pytest.mark.parametrize("kind", ["Model", "View"])
    @pytest.mark.parametrize("fault,reason", [
        ("locked", "FORBIDDEN no download access"), ("absent", "missing from ThoughtSpot's answer")])
    def test_it_is_named_its_rows_are_unchecked_and_it_blocks(self, kind, fault, reason):
        e = column_estate().add("x", kind, ["c"], name="Sales")
        getattr(e, fault).add("x")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "'Sales' (x)", reason)
        assert {name for name in MODEL_ROWS if row(out, name)["checked"]} == set()
        assert row(out, "RLS rules")["checked"] is True

    def test_what_the_other_models_hold_is_kept(self):
        e = with_model(filters=[{"column": ["REGION"], "oper": "=", "values": ["x"]}]).add("m2", "Model", ["c"])
        e.locked.add("m2")
        out = report(e)
        assert row(out, "Model-level filters")["found"] == 1
        assert next(d for d in out["dependents"] if d["guid"] == "m")["risk"]["tag"] == "HIGH"
        assert verdict(out) == DEPENDENTS

    def test_a_model_in_the_old_worksheet_format_was_not_searched(self):
        e = with_model()
        real = e._tml
        e._tml = lambda a, b: (200, [
            {**d, "edoc": d["edoc"].replace("model:", "worksheet:")} for d in real(a, b)[1]])
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert warned(out, "'Sales' (m)", "Worksheet")

    def test_an_alias_document_that_failed_leaves_only_its_row_unchecked(self):
        e = with_model()
        real = e._tml
        e._tml = lambda a, b: (200, real(a, b)[1] + [
            {"info": {"id": "m", "type": "column_alias", "name": "Sales",
                      "status": {"status_code": "ERROR", "error_message": "FORBIDDEN"}},
             "edoc": None}])
        out = report(e)
        assert row(out, "Column alias TML")["checked"] is False
        assert row(out, "Joins")["checked"] is True
        assert verdict(out) == DEPENDENTS

    def test_an_error_item_for_an_object_we_did_not_ask_for_is_ignored(self):
        """An associated export brings what is under a Model. Only its Tables are searched."""
        e = with_model()
        real = e._tml
        e._tml = lambda a, b: (200, real(a, b)[1] + [
            {"info": {"id": "other", "type": "sql_view", "name": "OTHER",
                      "status": {"status_code": "ERROR", "error_message": "FORBIDDEN"}},
             "edoc": None}])
        assert verdict(report(e)) == LOW

    @pytest.mark.parametrize("text", [DOES_NOT_EXIST, UNABLE_TO_FIND])
    def test_a_refused_model_costs_only_itself_and_is_named(self, text):
        e = column_estate()
        for i in range(10):
            e.add(f"m{i}", "Model", ["c"], name=f"Model {i}")
        e.tml["m7"] = {"filters": [{"column": ["REGION"]}]}
        e.refused["m3"] = text.format("m3")
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert row(out, "RLS rules")["checked"] is True
        assert row(out, "Model-level filters")["found"] == 1
        assert warned(out, "'Model 3' (m3)", text.split(" {}")[0])
        assert not warned(out, "'Model 4'")

    def test_a_refused_source_table_costs_only_its_own_rows(self):
        e = with_model(filters=[{"column": ["REGION"]}])
        e.refused["t"], e.tables_under = "refused", lambda asked: []
        out = report(e)
        assert verdict(out) == SECURITY
        assert row(out, "Model-level filters") == {
            "type": "Model-level filters", "checked": True, "found": 1}

    def test_a_refused_source_table_that_a_model_brings_was_read(self):
        e = with_model().add("t", "Table", name="ORDERS", **RLS)
        e.refused["t"] = "refused"
        assert verdict(report(e)) == STOP

    def test_fifty_objects_are_exported_at_a_time_and_each_table_is_read_once(self):
        e = column_estate().add("t", "Table", name="ORDERS", **RLS)
        for i in range(120):
            e.add(f"m{i}", "Model", ["c"])
        out = report(e)
        assert [len(g) for g in asked(e, "tml")] == [50, 50, 21]
        assert row(out, "RLS rules")["found"] == 1

    @pytest.mark.parametrize("how", [401, 403, 500, "network", "shape"])
    def test_a_later_batch_that_failed_names_what_it_held(self, how):
        e = column_estate()
        for i in range(60):
            e.add(f"m{i:02}", "Model", ["c"], name=f"Model {i:02}")
        out = report(e.breaks("tml", how, "m55"))
        assert verdict(out) == DEPENDENTS
        assert warned(out, "11 Model(s) or View(s)", "'Model 55' (m55)")
        assert row(out, "RLS rules")["checked"] is True

    def test_it_blocks_a_whole_table_too(self):
        e = with_model()
        e.locked.add("m")
        out = report(e, "t")
        assert verdict(out) == DEPENDENTS
        assert warned(out, "'Sales' (m)", "FORBIDDEN")


class TestSqlViews:
    """Rules 5 and 8."""

    def two(self):
        return (column_estate().add("q1", "SQL View", name="Raw", sql_query="select REGION from x")
                .add("q2", "SQL View", name="Other", sql_query="select 1"))

    def test_a_find_needs_a_plan(self):
        out = report(self.two())
        assert verdict(out) == MEDIUM
        assert "1 SQL View" in why(out) and "text match" in why(out)

    @pytest.mark.parametrize("fault", ["locked", "absent"])
    def test_a_partial_scan_blocks_and_keeps_its_hits(self, fault):
        e = self.two()
        getattr(e, fault).add("q2")
        e.add("a", "Answer", ["q1"])
        out = report(e)
        assert verdict(out) == DEPENDENTS
        assert row(out, "SQL views")["checked"] is False
        assert row(out, "SQL views")["found"] == 1
        assert [d["guid"] for d in out["dependents"]] == ["a"]
        assert warned(out, "SQL views", "1 of 2")

    @pytest.mark.parametrize("step", ["sql list", "sql export"])
    @pytest.mark.parametrize("how", [400, 403, 500, "network", "shape"])
    def test_a_failed_scan_blocks(self, step, how):
        out = report(self.two().breaks(step, how))
        assert verdict(out) == DEPENDENTS
        assert row(out, "SQL views")["checked"] is False

    def test_the_matching_views_are_named(self):
        out = report(self.two())
        assert warned(out, "'Raw' (q1)", "text match")
        assert not warned(out, "'Other'")
        assert row(out, "SQL views")["matches"] == [{"guid": "q1", "name": "Raw"}]

    def test_every_match_is_in_the_json_and_twenty_in_the_warning(self):
        e = column_estate()
        for i in range(35):
            e.add(f"q{i:02}", "SQL View", name=f"View {i:02}", sql_query="select REGION from x")
        out = report(e)
        assert len(row(out, "SQL views")["matches"]) == 35
        assert warned(out, "'View 19' (q19) and 15 more")

    @pytest.mark.parametrize("fault", ["locked", "absent", DOES_NOT_EXIST, UNABLE_TO_FIND])
    def test_an_unread_view_is_named(self, fault):
        e = self.two()
        if "{}" in fault:
            e.refused["q2"] = fault.format("q2")
        else:
            getattr(e, fault).add("q2")
        assert warned(report(e), "SQL views", "'Other' (q2)")
        assert len(asked(e, "sql export")) == (2 if "{}" in fault else 1)   # then without it

    def test_one_failed_batch_keeps_the_hits_of_the_others(self):
        e = column_estate()
        for i in range(12):
            e.add(f"q{i}", "SQL View", sql_query="select REGION from x")
        out = report(e.breaks("sql export", 500, "q10"))
        assert row(out, "SQL views")["found"] == 10
        assert verdict(out) == DEPENDENTS


class TestAlerts:
    """Rule 6, the Monitor alerts row."""

    def boards(self, n):
        e = column_estate()
        for i in range(n):
            e.add(f"lb{i}", "Liveboard", ["c"], name=f"Board {i}")
        return e

    @pytest.mark.parametrize("form", ["ghosts", "vanished"])
    def test_a_deleted_liveboard_costs_only_itself(self, form):
        e = self.boards(8)
        getattr(e, form).add("lb3")
        e.alerts["lb6"] = ["REGION"]
        out = report(e)
        assert row(out, "Monitor alerts") == {"type": "Monitor alerts", "checked": True, "found": 1}
        assert row(out, "Scheduled reports")["checked"] is True
        assert verdict(out) == LOW
        assert warned(out, "may have been deleted", "'Board 3' (lb3)")

    def test_liveboards_the_walk_missed_are_asked_for_on_their_own(self):
        """So the six deleted ones refuse no request for the others."""
        e = self.boards(200)
        e.ghosts.update(f"lb{i}" for i in range(0, 180, 30))
        out = report(e)
        assert row(out, "Monitor alerts")["checked"] is True
        batches = asked(e, "alerts")
        assert len(batches) == 26                   # 194 by 10s, then one for each of the six
        assert all(e.ghosts >= set(batch) for batch in batches if e.ghosts & set(batch))

    @pytest.mark.parametrize("missed", [False, True])
    def test_liveboards_are_exported_ten_at_a_time(self, missed):
        """Fifty with their associated objects take longer than the client waits for an answer."""
        e = self.boards(25)
        if missed:
            e.unlisted.update(f"lb{i}" for i in range(25))
        report(e)
        assert [len(batch) for batch in asked(e, "alerts")] == [10, 10, 5]

    @pytest.mark.parametrize("form", ["ghosts", "vanished"])
    @pytest.mark.parametrize("count,gone", [(60, range(0, 60, 4)), (60, range(20, 35)),
                                            (108, range(1, 108, 4)), (108, range(29))])
    def test_many_deleted_liveboards_leave_no_other_unread(self, form, count, gone):
        e = self.boards(count)
        deleted = {f"lb{i}" for i in gone}
        getattr(e, form).update(deleted)
        kept = next(g for g in e.kind if g.startswith("lb") and g not in deleted)
        e.alerts[kept] = ["REGION"]
        out = report(e)
        assert row(out, "Monitor alerts") == {"type": "Monitor alerts", "checked": True, "found": 1}
        assert row(out, "Scheduled reports")["checked"] is True
        assert verdict(out) == LOW
        assert warned(out, "may have been deleted")
        assert len(asked(e, "alerts")) <= -(-count // 10) + 1 + len(deleted)
        assert len(asked(e, "schedules")) == 1      # they are known to be gone by then

    def test_the_second_form_for_an_object_we_did_not_ask_for_is_unread(self):
        """An object under the Liveboard is gone, not the Liveboard: it may hold alerts."""
        e = self.boards(12)
        e.refused["lb3"] = "Unable to find object corresponding to the guid : t9"
        out = report(e)
        assert row(out, "Monitor alerts")["checked"] is False
        assert verdict(out) == DEPENDENTS
        assert warned(out, "Monitor", "'Board 3' (lb3)") and not warned(out, "'Board 4'")
        assert not warned(out, "deleted")

    @pytest.mark.parametrize("fault", ["locked", "absent"])
    def test_an_unread_liveboard_blocks_low(self, fault):
        e = self.boards(2)
        getattr(e, fault).add("lb1")
        out = report(e)
        assert row(out, "Monitor alerts")["checked"] is False
        assert verdict(out) == DEPENDENTS
        assert warned(out, "Monitor", "'Board 1' (lb1)")

    def test_an_alert_that_did_not_export_blocks_low(self):
        e = self.boards(1)
        real = e._alerts
        e._alerts = lambda a, b: (200, real(a, b)[1] + [
            {"info": {"type": "monitor_alert", "name": "Alert",
                      "status": {"status_code": "ERROR", "error_message": "FORBIDDEN"}},
             "edoc": None}])
        assert verdict(report(e)) == DEPENDENTS

    def test_a_table_under_a_liveboard_that_did_not_export_does_not_matter(self):
        e = self.boards(1)
        real = e._alerts
        e._alerts = lambda a, b: (200, real(a, b)[1] + [
            {"info": {"id": "t9", "type": "table", "name": "T9",
                      "status": {"status_code": "ERROR", "error_message": "FORBIDDEN"}},
             "edoc": None}])
        assert verdict(report(e)) == LOW

    @pytest.mark.parametrize("how", [401, 403, 500, "network"])
    def test_other_errors_are_not_split(self, how):
        e = self.boards(8).breaks("alerts", how)
        out = report(e)
        assert len(asked(e, "alerts")) == 1
        assert row(out, "Monitor alerts")["checked"] is False
        assert verdict(out) == DEPENDENTS

    def test_a_refusal_that_is_not_about_a_missing_liveboard_is_unread(self):
        out = report(self.boards(1).breaks("alerts", 400))
        assert row(out, "Monitor alerts")["checked"] is False
        assert verdict(out) == DEPENDENTS

    @pytest.mark.parametrize("text", [
        "No accessible metadata objects found for lb0.",
        "Specify the metadata_type for identifier lb0"])
    def test_code_10002_with_another_text_is_unread_not_deleted(self, text):
        """ThoughtSpot uses this code for refusals that are not about a deleted object."""
        e = self.boards(1)
        e.refused["lb0"] = text
        e._schedules = lambda a, b: (400, refusal(text))
        out = report(e)
        assert row(out, "Monitor alerts")["checked"] is False
        assert row(out, "Scheduled reports")["checked"] is False
        assert verdict(out) == DEPENDENTS
        assert not warned(out, "deleted")

    def test_a_failure_of_many_is_one_short_warning_without_the_body(self):
        e = self.boards(2000)
        e._alerts = lambda a, b: (500, {"error": {"message": {"debug": {
            "code": 1, "debug": "It broke. " + "secret " * 200}}}, "trace": "stack of the server"})
        out = report(e)
        (told,) = [w for w in out["warnings"] if "Monitor" in w]
        assert "and 1980 more" in told and "It broke." in told
        assert "stack of the server" not in told
        assert len(told) < 2000

    def test_unread_schedules_are_named(self):
        out = report(self.boards(2).breaks("schedules", 500))
        assert warned(out, "Scheduled reports", "'Board 1' (lb1)")

    def test_the_splitting_is_capped(self):
        from ts_cli.report.reads import MAX_SPLIT_REQUESTS
        e = self.boards(200).breaks("alerts", 400)
        out = report(e)
        assert len(asked(e, "alerts")) == 20 + MAX_SPLIT_REQUESTS     # 10 Liveboards a request
        assert verdict(out) == DEPENDENTS

    def test_a_schedules_search_without_access_is_unread_not_deleted(self):
        e = self.boards(4)
        e._schedules = lambda a, b: (400, {"error": {"message": {"debug": {
            "code": 10023, "debug": "Logged In User doesn't have access to of type "
                                    "PINBOARD_ANSWER_BOOK"}}}})
        out = report(e)
        assert row(out, "Scheduled reports")["checked"] is False
        assert warned(out, "Scheduled reports", "access", "'Board 1' (lb1)")
        assert not warned(out, "deleted")
        assert verdict(out) == LOW                  # that row is informational

    @pytest.mark.parametrize("named,checked", [("lb1", True), ("t9", False)])
    def test_a_schedules_search_that_names_what_is_missing(self, named, checked):
        """Not seen live. Another object's GUID says nothing about the Liveboard."""
        e = self.boards(4)
        real = e._schedules
        e._schedules = lambda a, b: (refused_with(UNABLE_TO_FIND.format(named)) if "lb1" in a
                                     else real(a, b))
        out = report(e)
        assert row(out, "Scheduled reports")["checked"] is checked
        assert warned(out, "deleted", "'Board 1' (lb1)") is checked

    def test_schedules_are_all_read_when_the_alerts_could_not_tell_what_is_deleted(self):
        """The schedules search does not name the deleted one, so it is found by halves."""
        e = self.boards(108).breaks("alerts", 500)
        e.vanished.update(f"lb{i * 108 // 29}" for i in range(29))
        assert row(report(e), "Scheduled reports")["checked"] is True

    def test_schedules_never_change_the_verdict(self):
        out = report(self.boards(4).breaks("schedules", 500))
        assert row(out, "Scheduled reports")["checked"] is False
        assert verdict(out) == LOW

    def test_a_liveboard_found_through_a_formula_is_read_too(self):
        e = with_model(formulas=[{"id": "f", "name": "Net", "expr": "sum ( [REGION] )"}])
        e.add("fc", "Column", name="Net", owner="m").add("lb", "Liveboard", ["fc"])
        e.alerts["lb"] = ["REGION"]
        out = report(e, max_depth=1)
        assert asked(e, "alerts") == [["lb"]]
        assert row(out, "Monitor alerts")["found"] == 1

    def test_a_whole_table_asks_for_no_alerts(self):
        e = self.boards(2)
        report(e, "t")
        assert asked(e, "alerts") == []


class TestChecksThatDidNotComplete:
    """Rule 7."""

    @pytest.mark.parametrize("step,name", [
        ("actions", "Custom actions"), ("variables", "Formula / template variables"),
        ("terms", "Business terms / AI memory"), ("memory", "Business terms / AI memory")])
    @pytest.mark.parametrize("how", [403, 500, "network"])
    def test_low_becomes_unverified(self, step, name, how):
        out = report(with_model().breaks(step, how))
        assert row(out, name)["checked"] is False
        assert verdict(out) == DEPENDENTS
        assert name in why(out)

    @pytest.mark.parametrize("step", ["actions", "variables"])
    def test_an_answer_of_another_shape_is_not_none(self, step):
        assert verdict(report(with_model().breaks(step, "shape"))) == DEPENDENTS

    def test_safe_becomes_unverified(self):
        assert verdict(report(column_estate().breaks("actions", 403))) == DEPENDENTS

    @pytest.mark.parametrize("entry,tag", [
        ({"filters": [{"column": ["REGION"], "oper": "=", "values": ["x"]}]}, "HIGH"),
        ({"model_instructions": {"data_model_instructions": "use [REGION]"}}, "MEDIUM")])
    def test_medium_and_high_stand_with_the_warning(self, entry, tag):
        out = report(with_model(**entry).breaks("actions", 500))
        assert verdict(out)[0] == tag
        assert warned(out, "Custom actions")

    @pytest.mark.parametrize("how", [403, 500, "shape"])
    def test_an_unread_security_rule_check_blocks_on_security(self, how):
        assert verdict(report(column_estate().breaks("csr", how))) == SECURITY

    def test_security_rules_under_an_unknown_key_are_not_none(self):
        e = column_estate()
        e._csr = lambda a, b: (200, [{"table_guid": "t", "rules": [{"column": {"name": "REGION"}}]}])
        assert verdict(report(e)) == SECURITY

    ERROR_ITEM = [{"info": {"id": "m", "status": {"status_code": "ERROR", "error_message": "no"}},
                   "edoc": None}]

    @pytest.mark.parametrize("step,body", [
        ("_terms", ERROR_ITEM), ("_terms", []), ("_terms", [{"info": {"id": "m"}}]),
        ("_terms", {"unexpected": True}), ("_terms", [{"edoc": "nls_feedback: {}"}]),
        ("_memory", {}), ("_memory", {"error": "x"}), ("_memory", {"content": None}),
        ("_memory", {"content": ""}), ("_memory", {"content": "  "}), ("_memory", []),
        ("_memory", {"content": {"memories": []}}), ("_memory", {"content": "just text"})])
    def test_feedback_or_memory_that_is_not_readable_is_not_none(self, step, body):
        e = with_model()
        setattr(e, step, lambda a, b: (200, body))
        out = report(e)
        assert row(out, "Business terms / AI memory")["checked"] is False
        assert verdict(out) == DEPENDENTS
        assert warned(out, "Business terms / AI memory", "'Sales' (m)")

    def test_a_failure_for_many_models_is_one_warning(self):
        e = column_estate()
        for i in range(30):
            e.add(f"m{i:02}", "Model", ["c"], name=f"Model {i:02}")
        out = report(e.breaks("variables", 403))
        (told,) = [w for w in out["warnings"] if "variables probe failed" in w]
        assert "'Model 19' (m19) and 10 more" in told

    def test_a_model_with_no_feedback_is_a_completed_check(self):
        """ThoughtSpot answers 400, code 10002, for a Model that has none."""
        out = report(with_model())
        assert row(out, "Business terms / AI memory")["checked"] is True


class TestFinds:
    """Rule 8: a find that is no dependent still counts."""

    def test_a_variable_an_action_and_an_alias_are_at_least_low(self):
        e = with_model()
        e.variables["m"] = [{"id": "v", "name": "by_region", "values": []}]
        out = report(e)
        assert verdict(out) == LOW
        assert "Formula / template variables: 1 found" in why(out)

    def test_a_global_action_that_matches_nothing_does_not_count(self):
        e = column_estate()
        e.actions = [{"id": "x", "name": "Export", "default_action_config": {"visibility": True},
                      "metadata_association": []}]
        out = report(e)
        assert row(out, "Custom actions")["found"] == 1
        assert verdict(out) == SAFE


class TestRowsThatSayWhatWasNotRead:
    def test_sets_are_not_claimed_as_checked(self):
        """ThoughtSpot does not list the Sets built on a Model."""
        for source in ("c", "t"):
            sets = row(report(with_model(), source), "Sets / Cohorts")
            assert (sets["checked"], sets["informational"]) == (False, True)
            assert "Sets" in sets["reason"]

    def test_the_standing_limits_go_with_low_medium_and_high_only(self):
        high = with_model(filters=[{"column": ["REGION"]}])
        medium = column_estate().add("f", "Feedback", ["c"])
        for e in (with_model(), medium, high):
            assert COLUMN_LIMITS in report(e)["warnings"]
        blocked = column_estate().breaks("actions", 500)
        for out in (report(column_estate()), report(blocked), report(with_model(), "t")):
            assert COLUMN_LIMITS not in out["warnings"]

    @pytest.mark.parametrize("kind,tml", [
        ("View", {"formulas": [{"name": "f", "expr": "[REGION]"}], "filters": [{"column": ["f"]}]}),
        ("Model", {"columns": [{"name": "Sales Area", "column_id": "ORDERS::REGION"}],
                   "filters": [{"column": ["Sales Area"]}]})])
    def test_a_view_or_a_renamed_model_column_never_leads_to_safe(self, kind, tml):
        """Their own uses are not read, but each is itself a dependent of the column."""
        assert verdict(report(column_estate().add("x", kind, ["c"], **tml))) == LOW


class TestWholeTable:
    """Rule 9."""

    def test_an_unused_table_is_low_never_safe(self):
        out = report(column_estate(), "t")
        assert verdict(out) == LOW
        assert "SQL Views are not searched" in why(out)

    def test_rows_that_do_not_apply_do_not_block(self):
        out = report(with_model(), "t")
        assert row(out, "Monitor alerts")["checked"] is False
        assert verdict(out) == LOW
