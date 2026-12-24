"""Tests for report.reads: what a request asked for, against what came back."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from ts_cli.report import impact_probes
from ts_cli.report.reads import (
    MAX_SPLIT_REQUESTS, MISSING, PartialRead, answer_list, names_missing_object, read_batches,
    read_export,
)


def _resp(status, body):
    return SimpleNamespace(status_code=status, ok=status == 200, json=lambda: body, text=str(body))


class _Client:
    """Answers each request with its GUIDs, unless one of them is `bad`: GUID -> (status, body)."""

    def __init__(self, bad):
        self.bad, self.asked = bad, []

    def post(self, path, json=None, raise_for_status=True):
        assert raise_for_status is False
        self.asked.append(json)
        hit = next((g for g in json if g in self.bad), None)
        if hit is None:
            return _resp(200, list(json))
        if self.bad[hit] is None:
            raise SystemExit(1)
        return _resp(*self.bad[hit])


def _read(bad, *batches, is_gone=lambda resp, guid: False):
    client = _Client(bad)
    return client, read_batches(client, "/x", lambda guids: guids, batches, is_gone)


class TestReadBatches:
    def test_a_refused_batch_is_halved_down_to_the_one_refused(self):
        client, out = _read({"c": (400, "no")}, list("abcd"), ["e"])
        assert client.asked == [list("abcd"), ["e"], ["a", "b"], ["c", "d"], ["c"], ["d"]]
        assert sorted(g for asked, _ in out.answers for g in asked) == list("abde")
        assert list(out.unread) == ["c"] and "400" in out.unread["c"]
        assert out.gone == set()

    def test_one_that_does_not_exist_is_not_unread(self):
        _, out = _read({"c": (400, "no")}, list("abcd"), is_gone=lambda resp, guid: guid == "c")
        assert (out.gone, out.unread) == ({"c"}, {})

    @pytest.mark.parametrize("failure", [(401, ""), (403, ""), (500, ""), None, (200, {"a": 1})])
    def test_any_other_failure_ends_the_reading(self, failure):
        client, out = _read({"c": failure}, ["a"], ["b", "c"], ["d"])
        assert client.asked == [["a"], ["b", "c"]]
        assert [asked for asked, _ in out.answers] == [["a"]]
        assert set(out.unread) == {"b", "c", "d"}

    def test_the_further_requests_are_capped(self):
        guids = [str(i) for i in range(200)]
        client, out = _read({g: (400, "no") for g in guids}, guids[:100], guids[100:])
        assert len(client.asked) == 2 + MAX_SPLIT_REQUESTS
        assert set(out.unread) == set(guids)

    def test_an_empty_batch_asks_nothing(self):
        assert _read({}, [], [])[0].asked == []


class TestNamesMissingObject:
    BODY = '{"error":{"message":{"debug":{"code":10002,"debug":"Specified identifier [g-1] doesn\'t exist"}}}}'

    def test_the_code_and_the_guid(self):
        assert names_missing_object(_resp(400, self.BODY), "g-1")
        assert names_missing_object(_resp(400, self.BODY))
        assert not names_missing_object(_resp(400, self.BODY), "g-2")
        assert not names_missing_object(_resp(500, self.BODY), "g-1")
        assert not names_missing_object(_resp(400, self.BODY.replace("10002", "100021")), "g-1")

    @pytest.mark.parametrize("text", [
        "Specified identifier doesn't exist g-1", "Specified metadata doesn't exist. g-1",
        "Specified identifier doesn\\u0027t exist g-1", "g-1 does not exist"])
    def test_the_words_for_an_object_that_does_not_exist(self, text):
        assert names_missing_object(_resp(400, '{"code":10002,"debug":"%s"}' % text), "g-1")

    @pytest.mark.parametrize("text", [
        "No accessible metadata objects found: g-1", "User has no access to g-1", "g-1 exists"])
    def test_the_same_code_with_other_words_is_not_enough(self, text):
        assert not names_missing_object(_resp(400, '{"code":10002,"debug":"%s"}' % text), "g-1")


@pytest.mark.parametrize("body", [{}, None, "x", {"data": []}])
def test_only_a_list_is_an_answer(body):
    with pytest.raises(RuntimeError, match="not a list"):
        answer_list(_resp(200, body))
    assert answer_list(_resp(200, [])) == []


def _item(guid, key="model", type_=None, error=None, **info):
    status = {"status_code": "ERROR", "error_message": error} if error else {"status_code": "OK"}
    return {"info": {**({"id": guid} if guid else {}), "type": type_ or key, "status": status, **info},
            "edoc": None if error else f"guid: {guid}\n{key}:\n  name: X\n"}


class TestReadExport:
    def test_what_came_back_and_what_did_not(self):
        read = read_export([_item("a"), _item("b", error="FORBIDDEN"), _item("t", "table")])
        assert [info["id"] for info, _ in read.documents] == ["a", "t"]
        unread = read.unread(["a", "b", "z"])
        assert set(unread) == {"b", "z"}
        assert "FORBIDDEN" in unread["b"] and unread["z"] == MISSING

    def test_a_failed_item_without_a_guid_gives_the_reason(self):
        assert "FORBIDDEN" in read_export([_item(None, error="FORBIDDEN")]).unread(["a"])["a"]

    def test_the_guid_can_come_from_the_document(self):
        item = _item("a")
        del item["info"]["id"]
        assert read_export([item]).unread(["a"]) == {}

    def test_a_shared_document_is_kept_once(self):
        assert len(read_export([_item("a"), _item("a")]).documents) == 1

    def test_an_alias_document_is_not_the_model(self):
        alias = _item("a", "column_alias")
        assert "a" in read_export([alias]).unread(["a"])
        assert read_export([_item("a"), alias]).unread(["a"]) == {}
        assert read_export([alias, _item("a")]).unread(["a"]) == {}

    @pytest.mark.parametrize("key", ["worksheet", "something_new"])
    def test_a_document_the_probes_cannot_read(self, key):
        assert "a" in read_export([_item("a", key)]).unread(["a"])


class TestSecurityRuleShapes:
    """The API documents two shapes for the column security rules."""

    def _fetch(self, body):
        client = SimpleNamespace(post=lambda *a, **k: _resp(200, body))
        return impact_probes.fetch_column_security_rules(client, "t", "REGION")

    RULE = [{"column": {"id": "c", "name": "REGION"}, "groups": [{"name": "G"}]}]

    @pytest.mark.parametrize("body", [
        [{"table_guid": "t", "column_security_rules": RULE}],
        {"data": [{"guid": "t", "columnSecurityRules": RULE}]}])
    def test_both_are_read(self, body):
        assert [h["column"] for h in self._fetch(body)] == ["REGION"]

    @pytest.mark.parametrize("body", [[], [{"table_guid": "t", "column_security_rules": []}],
                                      [{"table_guid": "t", "column_security_rules": None}]])
    def test_none(self, body):
        assert self._fetch(body) == []

    @pytest.mark.parametrize("body", [{}, {"error": "x"}, None, [{"table_guid": "t"}]])
    def test_anything_else_is_not_none(self, body):
        with pytest.raises(RuntimeError):
            self._fetch(body)


def test_business_terms_survive_a_failed_memory_export():
    def post(path, json=None, raise_for_status=True):
        if "memory" in path:
            raise SystemExit(1)
        return _resp(200, [{"edoc": "nls_feedback:\n  feedback:\n  - search_tokens: '[REGION]'\n"}])
    with pytest.raises(PartialRead, match="AI memory") as failed:
        impact_probes.fetch_business_terms_and_ai_memory(SimpleNamespace(post=post), "m", ["REGION"])
    assert [h["source"] for h in failed.value.hits] == ["business_term"]


def test_a_sql_view_without_its_sql_was_not_searched():
    def post(path, json=None, raise_for_status=True):
        if path.endswith("metadata/search"):
            return _resp(200, [{"metadata_id": "q", "metadata_header": {"type": "SQL_VIEW"}}])
        return _resp(200, [_item("q", "sql_view")])
    with pytest.raises(PartialRead, match="holds no SQL"):
        impact_probes.fetch_sql_view_hits(SimpleNamespace(post=post), "REGION")
