# tools/ts-cli/tests/test_report_classifier.py
"""Tests for report.classifier — risk tags and aggregate recommendation."""
from __future__ import annotations

from ts_cli.report.classifier import (
    classify_dependent,
    DependentSignals,
)
from ts_cli.report.schema import DependentEntry, Owner, RiskTag


def _dep(guid="g", type_="LOGICAL_TABLE", hops=1):
    return DependentEntry(
        guid=guid, name="x", type=type_, subtype=None,
        via="v2_dependents", hops=hops,
        owner=Owner(id="u", display_name="U"),
        modified_at="2026-01-01T00:00:00Z",
        risk=RiskTag(tag="LOW", reason="placeholder"),
    )


class TestClassifyDependent:
    def test_chart_on_x_axis_is_high(self):
        sig = DependentSignals(chart_axis_use=["y"])
        tag = classify_dependent(_dep(), sig)
        assert tag.tag == "HIGH"
        assert "axis" in tag.reason.lower()

    def test_chart_on_color_is_medium(self):
        sig = DependentSignals(chart_axis_use=["color"])
        tag = classify_dependent(_dep(), sig)
        assert tag.tag == "MEDIUM"

    def test_join_reference_is_high(self):
        sig = DependentSignals(referenced_in_joins=True)
        tag = classify_dependent(_dep(), sig)
        assert tag.tag == "HIGH"

    def test_dormant_only_is_low(self):
        sig = DependentSignals(is_dormant=True)
        tag = classify_dependent(_dep(), sig)
        assert tag.tag == "LOW"

    def test_no_signals_default_is_low(self):
        tag = classify_dependent(_dep(), DependentSignals())
        assert tag.tag == "LOW"


from ts_cli.report.classifier import aggregate_classification, AggregateInputs


class TestAggregateClassification:
    def test_all_safe(self):
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[],
            rls_hits=[],
            csr_hits=[],
        ))
        assert agg.aggregate.tag == "SAFE"
        assert agg.recommendation == "SAFE_TO_DROP"

    def test_any_low(self):
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[RiskTag(tag="LOW", reason="x")],
            rls_hits=[], csr_hits=[],
        ))
        assert agg.aggregate.tag == "LOW"
        assert agg.recommendation == "REVIEW_RECOMMENDED"

    def test_medium_promotes(self):
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[RiskTag(tag="LOW", reason="x"), RiskTag(tag="MEDIUM", reason="y")],
            rls_hits=[], csr_hits=[],
        ))
        assert agg.aggregate.tag == "MEDIUM"
        assert agg.recommendation == "PLAN_REQUIRED"

    def test_high_promotes(self):
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[RiskTag(tag="HIGH", reason="x")],
            rls_hits=[], csr_hits=[],
        ))
        assert agg.aggregate.tag == "HIGH"
        assert agg.recommendation == "PLAN_REQUIRED_WITH_PER_VIZ_DECISIONS"

    def test_rls_makes_stop(self):
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[RiskTag(tag="LOW", reason="x")],
            rls_hits=[{"rule_name": "geo"}],
            csr_hits=[],
        ))
        assert agg.aggregate.tag == "STOP"
        assert agg.recommendation == "BLOCKED_RESOLVE_RLS_FIRST"

    def test_csr_makes_stop(self):
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[],
            rls_hits=[],
            csr_hits=[{"column": "X"}],
        ))
        assert agg.aggregate.tag == "STOP"
        assert agg.recommendation == "BLOCKED_RESOLVE_RLS_FIRST"

    def test_unverified_security_blocks_safe(self):
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[],
            unverified_security=["Column security rules (CSR): probe failed"],
        ))
        assert agg.aggregate.tag == "UNVERIFIED"
        assert agg.recommendation == "BLOCKED_VERIFY_SECURITY_FIRST"
        assert "Column security rules (CSR)" in agg.aggregate.reason

    def test_unverified_security_outranks_high(self):
        """Every verdict below STOP lets a removal plan proceed, so none may stand
        on a security check that did not run."""
        agg = aggregate_classification(AggregateInputs(
            per_dependent_tags=[RiskTag(tag="HIGH", reason="x")],
            unverified_security=["RLS rules: probe failed"],
        ))
        assert agg.aggregate.tag == "UNVERIFIED"

    def test_found_rules_outrank_unverified(self):
        """A rule that WAS found is a definite STOP, whatever else went unchecked."""
        agg = aggregate_classification(AggregateInputs(
            rls_hits=[{"rule_name": "geo"}],
            unverified_security=["Column security rules (CSR): probe failed"],
        ))
        assert agg.aggregate.tag == "STOP"


# ---------------------------------------------------------------------------
# build_matched_columns_map — 2026-07 audit fix for the dep-manager
# column-scope filter bug (Step 4's "Filtering by scope" table used to key
# on risk.reason text, which never names a column).
# ---------------------------------------------------------------------------

from ts_cli.report.classifier import build_matched_columns_map


class TestBuildMatchedColumnsMap:
    def test_empty_hit_lists_yield_empty_map(self):
        assert build_matched_columns_map([], [], []) == {}

    def test_single_hit_maps_guid_to_column(self):
        hits = [{"object_guid": "ws-1", "column": "ZIPCODE"}]
        assert build_matched_columns_map(hits) == {"ws-1": ["ZIPCODE"]}

    def test_multiple_hit_lists_merge_by_guid(self):
        join_hits = [{"object_guid": "ws-1", "column": "ZIPCODE"}]
        ai_hits = [{"object_guid": "ws-1", "column": "REGION"}]
        result = build_matched_columns_map(join_hits, ai_hits)
        assert result == {"ws-1": ["REGION", "ZIPCODE"]}  # sorted

    def test_same_column_matched_twice_is_deduped(self):
        join_hits = [{"object_guid": "ws-1", "column": "ZIPCODE"}]
        ai_hits = [{"object_guid": "ws-1", "column": "ZIPCODE"}]
        result = build_matched_columns_map(join_hits, ai_hits)
        assert result == {"ws-1": ["ZIPCODE"]}

    def test_different_guids_get_separate_entries(self):
        hits = [
            {"object_guid": "ws-1", "column": "ZIPCODE"},
            {"object_guid": "lb-1", "column": "ZIPCODE"},
        ]
        result = build_matched_columns_map(hits)
        assert result == {"ws-1": ["ZIPCODE"], "lb-1": ["ZIPCODE"]}

    def test_hit_missing_object_guid_is_skipped(self):
        """Defensive: an RLS hit on the source table itself (not a dependent) or
        a doc whose header carried no GUID must not crash or pollute the map."""
        hits = [{"column": "ZIPCODE"}, {"object_guid": None, "column": "ZIPCODE"}]
        assert build_matched_columns_map(hits) == {}

    def test_hit_missing_column_is_skipped(self):
        hits = [{"object_guid": "ws-1"}]
        assert build_matched_columns_map(hits) == {}

    def test_result_values_are_sorted_lists(self):
        hits = [
            {"object_guid": "ws-1", "column": "ZIPCODE"},
            {"object_guid": "ws-1", "column": "AMOUNT"},
        ]
        result = build_matched_columns_map(hits)
        assert result["ws-1"] == ["AMOUNT", "ZIPCODE"]


# ---------------------------------------------------------------------------
# The verdict rules for checks that did not complete and for finds
# ---------------------------------------------------------------------------

import pytest

from ts_cli.report.classifier import (
    dependents_gaps, finding_tags, hop_gap, left_at_depth, missing_content, table_use_tags,
    unchecked_rows, without_proof,
)
from ts_cli.report.schema import CoverageEntry
from ts_cli.report.walker import WalkRecord


def _verdict(**inputs):
    out = aggregate_classification(AggregateInputs(**inputs))
    return out.aggregate.tag, out.recommendation


def _tag(tag, reason="r"):
    return RiskTag(tag=tag, reason=reason)


class TestUncheckedRows:
    def test_only_checks_that_apply_and_failed(self):
        rows = [CoverageEntry(type="Joins", checked=False, found=0),
                CoverageEntry(type="Custom actions", checked=True, found=0),
                CoverageEntry(type="RLS rules", checked=False, found=0),
                CoverageEntry(type="Column security rules (CSR)", checked=False, found=0),
                CoverageEntry(type="Scheduled reports", checked=False, found=0, informational=True)]
        assert unchecked_rows(rows) == ["Joins"]

    @pytest.mark.parametrize("tag,verdict", [
        (None, ("UNVERIFIED", "BLOCKED_VERIFY_DEPENDENTS_FIRST")),
        ("LOW", ("UNVERIFIED", "BLOCKED_VERIFY_DEPENDENTS_FIRST")),
        ("MEDIUM", ("MEDIUM", "PLAN_REQUIRED")),
        ("HIGH", ("HIGH", "PLAN_REQUIRED_WITH_PER_VIZ_DECISIONS"))])
    def test_block_safe_and_low_only(self, tag, verdict):
        assert _verdict(per_dependent_tags=[_tag(tag)] if tag else [], unchecked=["Joins"]) == verdict

    @pytest.mark.parametrize("tag", ["LOW", "HIGH"])
    def test_a_gap_in_the_dependents_blocks_at_any_tag(self, tag):
        assert _verdict(per_dependent_tags=[_tag(tag)], unverified_dependents=["x"]) == (
            "UNVERIFIED", "BLOCKED_VERIFY_DEPENDENTS_FIRST")

    def test_security_comes_first(self):
        assert _verdict(unverified_security=["x"], unverified_dependents=["y"], unchecked=["z"]) == (
            "UNVERIFIED", "BLOCKED_VERIFY_SECURITY_FIRST")


class TestFindingTags:
    def _tags(self, type_, found, **kw):
        row = CoverageEntry(type=type_, checked=True, found=found,
                            informational=type_ == "Scheduled reports")
        return [(t.tag, t.reason) for t in finding_tags([row], is_column=True, **kw)]

    def test_a_sql_view_needs_a_plan(self):
        [(tag, reason)] = self._tags("SQL views", 2)
        assert tag == "MEDIUM" and "2 SQL View(s)" in reason and "text match" in reason

    def test_any_other_find_is_low(self):
        assert self._tags("Monitor alerts", 3) == [("LOW", "Monitor alerts: 3 found")]
        assert self._tags("Monitor alerts", 0) == []

    @pytest.mark.parametrize("type_", ["Scheduled reports", "RLS rules", "Answers", "Spotter feedback"])
    def test_rows_with_their_own_rule_add_nothing(self, type_):
        assert self._tags(type_, 1) == []

    def test_custom_actions_count_only_when_they_match_a_dependent(self):
        assert self._tags("Custom actions", 4) == []
        assert self._tags("Custom actions", 4, matched_actions=1) == [("LOW", "Custom actions: 1 found")]

    def test_a_whole_table_is_at_least_low(self):
        [tag] = finding_tags([], is_column=False)
        assert tag.tag == "LOW" and "SQL Views are not searched" in tag.reason

    def test_the_reason_names_each_find_at_the_top_risk(self):
        out = aggregate_classification(AggregateInputs(
            per_dependent_tags=[_tag("LOW", "a use"), _tag("LOW", "a use")],
            finding_tags=[_tag("LOW", "an alert"), _tag("LOW", "a variable")]))
        assert out.aggregate.reason == "a use; an alert; a variable"
        out = aggregate_classification(AggregateInputs(
            per_dependent_tags=[_tag("LOW", "a use")], finding_tags=[_tag("MEDIUM", "a SQL View")]))
        assert (out.aggregate.tag, out.aggregate.reason) == ("MEDIUM", "a SQL View")


class TestDependentsGaps:
    TYPES = {"m": "LOGICAL_TABLE", "s": "SET", "lb": "LIVEBOARD", "a": "ANSWER"}
    NAMES = {"m": "Sales", "lb": "Board"}

    def _gaps(self, source="c", **record):
        return dependents_gaps(WalkRecord(**record), source, self.TYPES, self.NAMES)

    def test_a_complete_walk_has_none(self):
        assert self._gaps() == ([], [])

    def test_a_missing_object_is_a_gap_unless_it_is_content(self):
        reasons, warnings = self._gaps(unread={"m", "s", "lb", "a"})
        assert len(reasons) == len(warnings) == 1 and reasons[0].startswith("2 object(s)")
        assert "'Sales' (m)" in warnings[0] and "lb" not in warnings[0]
        assert self._gaps(unread={"lb", "a"}) == ([], [])

    def test_a_missing_source_is_a_gap_whatever_it_is(self):
        assert self._gaps(source="lb", unread={"lb"})[0]

    @pytest.mark.parametrize("kind", ["hidden", "truncated", "no_list"])
    def test_the_other_kinds_are_gaps_for_every_type(self, kind):
        for guid in ("m", "lb"):
            reasons, warnings = self._gaps(**{kind: {guid}})
            assert len(reasons) == 1 and f"({guid})" in warnings[0]

    def test_an_answer_that_was_not_a_list_is_reported_once(self):
        assert len(self._gaps(no_list={"m"}, unread={"m"})[0]) == 1

    def test_an_object_never_asked_about_is_a_gap_unless_it_is_content(self):
        assert self._gaps(unwalked={"c"})[0]
        reasons, warnings = self._gaps(unwalked={"m", "s", "lb", "a"})
        assert len(reasons) == 1 and reasons[0].startswith("2 object(s)")
        assert "--depth" in reasons[0] and "'Sales' (m)" in warnings[0]
        assert self._gaps(unwalked={"lb", "a"}) == ([], [])

    def test_a_failed_request_is_a_gap_for_every_type_and_gives_each_reason_once(self):
        reasons, warnings = self._gaps(failed={"m": "HTTP 500", "s": "HTTP 500", "lb": "HTTP 403"})
        assert len(reasons) == len(warnings) == 1 and reasons[0].startswith("3 object(s)")
        assert warnings[0].count("HTTP 500") == 1 and "'Board' (lb): HTTP 403" in warnings[0]

    def test_which_objects_each_kind_means(self):
        record = WalkRecord(unread={"m", "lb"}, unwalked={"c", "m", "a"})
        assert missing_content(record, "c", self.TYPES) == {"lb"}
        assert left_at_depth(record, "c", self.TYPES) == {"m"}

    def test_one_hop(self):
        assert hop_gap(WalkRecord()) == ""
        assert "missing" in hop_gap(WalkRecord(unread={"x"}))
        assert hop_gap(WalkRecord(unread={"x"}, no_list={"x"})) == "ThoughtSpot's answer was not a list"
        assert hop_gap(WalkRecord(failed={"x": "HTTP 500"})) == "HTTP 500"


class TestWithoutProof:
    """Only an administrator can prove that nothing uses a column."""

    def _result(self, **inputs):
        return aggregate_classification(AggregateInputs(**inputs))

    def test_safe_becomes_low_with_the_reason(self):
        out = without_proof(self._result(), "not shown to be an administrator")
        assert (out.aggregate.tag, out.recommendation) == ("LOW", "REVIEW_RECOMMENDED")
        assert out.aggregate.reason == "not shown to be an administrator"

    def test_safe_stands_without_a_gap(self):
        assert without_proof(self._result(), None).recommendation == "SAFE_TO_DROP"

    @pytest.mark.parametrize("inputs", [
        {"finding_tags": [RiskTag("LOW", "x")]}, {"finding_tags": [RiskTag("HIGH", "x")]},
        {"unchecked": ["x"]}, {"rls_hits": [{}]}, {"unverified_security": ["x"]}])
    def test_any_other_verdict_stands(self, inputs):
        result = self._result(**inputs)
        assert without_proof(result, "not an administrator") is result


class TestTableUses:
    JOINS = [("by_region", "REGIONS")]

    def _tags(self, *args, **kw):
        return [(t.tag, t.reason) for t in table_use_tags(*args, **kw)]

    def test_nothing(self):
        assert self._tags([], [], is_column=True) == self._tags([], [], is_column=False) == []

    def test_a_join_is_high_for_a_column_and_low_for_a_table(self):
        for is_column, tag in ((True, "HIGH"), (False, "LOW")):
            ((got, reason),) = self._tags(self.JOINS, [], is_column=is_column)
            assert got == tag and "'by_region' (REGIONS)" in reason

    def test_a_currency_use_is_medium(self):
        ((tag, reason),) = self._tags([], ["AMOUNT"], is_column=True)
        assert tag == "MEDIUM" and "AMOUNT" in reason

    def test_a_security_rule_on_another_table_names_it(self):
        out = aggregate_classification(AggregateInputs(rls_hits=[{"table": "REGIONS"}, {}]))
        assert out.aggregate.tag == "STOP" and "other Tables: REGIONS" in out.aggregate.reason
