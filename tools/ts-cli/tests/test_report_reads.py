"""Tests for report.reads: what a request asked for, against what came back."""
from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from ts_cli.report import impact_probes
from ts_cli.report.reads import (
    MAX_SPLIT_REQUESTS, MISSING, PartialRead, answer_list, names_missing_object, read_batches,
    read_export, says_missing_object,
)

# The body of each refusal as ThoughtSpot sends it, for a GUID that does not exist.
NOT_EXIST = ('{"error":{"message":{"debug":{"code":10002,'
             '"debug":"Specified identifier doesn\'t exist %s"}}}}')
UNABLE = ('{"error": {"message": {"debug": {"code": 13003, "debug": '
          '"[\\"Unable to find object corresponding to the guid : %s\\",\\"\\"]"}}}}')
UNNAMED = NOT_EXIST.replace("identifier", "metadata").replace(" %s", ".")
FORMS = [(400, NOT_EXIST), (404, UNABLE)]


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


def _read_ids(out):
    return sorted(g for asked, _ in out.answers for g in asked)


class TestReadBatches:
    @pytest.mark.parametrize("status", [400, 404])
    def test_a_refused_batch_is_halved_down_to_the_one_refused(self, status):
        client, out = _read({"c": (status, "no")}, list("abcd"), ["e"])
        assert client.asked == [list("abcd"), ["e"], ["a", "b"], ["c", "d"], ["c"], ["d"]]
        assert _read_ids(out) == list("abde")
        assert list(out.unread) == ["c"] and str(status) in out.unread["c"]
        assert out.gone == set()

    @pytest.mark.parametrize("status,text", FORMS)
    def test_one_named_as_missing_is_left_out_and_the_rest_asked_for_again(self, status, text):
        bad = {g: (status, text % g) for g in "cf"}
        client, out = _read(bad, list("abcdefgh"), ["i"], is_gone=names_missing_object)
        assert client.asked == [list("abcdefgh"), ["i"], list("abdefgh"), list("abdegh")]
        assert (_read_ids(out), out.gone, out.unread) == (list("abdeghi"), {"c", "f"}, {})

    @pytest.mark.parametrize("status,text", FORMS)
    def test_one_named_as_missing_is_unread_where_the_check_does_not_take_it_as_gone(
            self, status, text):
        client, out = _read({"g-1": (status, text % "g-1")}, ["a", "g-1", "b"])
        assert client.asked == [["a", "g-1", "b"], ["a", "b"]]
        assert list(out.unread) == ["g-1"] and str(status) in out.unread["g-1"]
        assert "g-1" not in out.unread["g-1"]       # one reason for the same refusal of many
        assert out.gone == set()

    @pytest.mark.parametrize("status,text", FORMS)
    def test_a_batch_of_missing_ones_only(self, status, text):
        client, out = _read({g: (status, text % g) for g in "abc"}, list("abc"),
                            is_gone=names_missing_object)
        assert client.asked == [list("abc"), ["b", "c"], ["c"]]
        assert out.gone == set("abc")

    @pytest.mark.parametrize("status,text", FORMS)
    def test_a_refusal_that_names_another_object_is_halved_and_its_cause_unread(self, status, text):
        client, out = _read({"c": (status, text % "x")}, list("abcd"), is_gone=names_missing_object)
        assert client.asked == [list("abcd"), ["a", "b"], ["c", "d"], ["c"], ["d"]]
        assert (list(out.unread), out.gone) == (["c"], set())

    def test_a_refusal_that_names_two_is_halved(self):
        client, out = _read({"c": (400, NOT_EXIST % "[b, c]")}, list("abcd"),
                            is_gone=lambda resp, guid: False)
        assert client.asked[1:3] == [["a", "b"], ["c", "d"]]
        assert list(out.unread) == ["c"]

    def test_an_id_inside_a_longer_one_is_not_named(self):
        client, out = _read({"lb10": (404, UNABLE % "lb10")}, ["lb1", "lb10"],
                            is_gone=names_missing_object)
        assert client.asked == [["lb1", "lb10"], ["lb1"]]
        assert out.gone == {"lb10"}

    def test_one_that_does_not_exist_is_not_unread(self):
        _, out = _read({"c": (400, "no")}, list("abcd"), is_gone=lambda resp, guid: guid == "c")
        assert (out.gone, out.unread) == ({"c"}, {})

    @pytest.mark.parametrize("failure", [(401, ""), (403, ""), (405, ""), (500, ""), None,
                                         (200, {"a": 1})])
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

    def test_leaving_out_the_missing_ones_does_not_count_towards_the_cap(self):
        """Each such request settles an object, so there are at most as many as objects."""
        guids = [f"g{i}" for i in range(3 * MAX_SPLIT_REQUESTS)]
        client, out = _read({g: (404, UNABLE % g) for g in guids[1:]}, guids,
                            is_gone=names_missing_object)
        assert len(client.asked) == len(guids)
        assert (_read_ids(out), len(out.gone), out.unread) == (["g0"], len(guids) - 1, {})

    @pytest.mark.parametrize("size", [10, 50, 108])
    @pytest.mark.parametrize("status,text", [*FORMS, (400, UNNAMED)])
    def test_29_deleted_among_108_are_all_read(self, status, text, size):
        """A real case. `costly` is the placement that takes the most halving in one batch."""
        guids = [f"g{i:03}" for i in range(108)]
        costly = (5, 12, 19, 22, 26, 29, 32, 35, 39, 42, 46, 49, 53, 56, 59, 62, 66, 69, 73, 76,
                  80, 83, 86, 89, 93, 96, 100, 103, 107)
        placements = [[guids[i] for i in costly],
                      *(random.Random(seed).sample(guids, 29) for seed in range(50))]
        for gone in placements:
            client, out = _read({g: (status, text % g if "%s" in text else text) for g in gone},
                                *[guids[i:i + size] for i in range(0, 108, size)],
                                is_gone=lambda resp, guid: (names_missing_object(resp, guid)
                                                            or says_missing_object(resp)))
            assert (out.gone, out.unread) == (set(gone), {})
            assert _read_ids(out) == sorted(set(guids) - set(gone))
            further = len(client.asked) - -(-108 // size)
            assert further <= (29 if "%s" in text else 178)

    def test_an_empty_batch_asks_nothing(self):
        assert _read({}, [], [])[0].asked == []


class TestNamesMissingObject:
    BODY = '{"error":{"message":{"debug":{"code":10002,"debug":"Specified identifier [g-1] doesn\'t exist"}}}}'

    def test_the_code_and_the_guid(self):
        assert names_missing_object(_resp(400, self.BODY), "g-1")
        assert not names_missing_object(_resp(400, self.BODY), "g-2")
        assert not names_missing_object(_resp(400, self.BODY.replace("g-1", "g-10")), "g-1")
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

    def test_the_second_form(self):
        assert names_missing_object(_resp(404, UNABLE % "g-1"), "g-1")
        assert not names_missing_object(_resp(404, UNABLE % "g-2"), "g-1")
        assert not names_missing_object(_resp(404, UNABLE % "g-10"), "g-1")
        assert not names_missing_object(_resp(404, UNABLE.replace("13003", "13004") % "g-1"), "g-1")
        assert not names_missing_object(_resp(500, UNABLE % "g-1"), "g-1")

    @pytest.mark.parametrize("text", [
        "Unable to read object corresponding to the guid : g-1", "g-1 doesn't exist",
        "Unable to find object corresponding to the guid : x, used by g-1",
        "Unable to find object corresponding to the owner of g-1"])
    def test_the_second_code_needs_its_own_words(self, text):
        assert not names_missing_object(_resp(404, '{"code":13003,"debug":"%s"}' % text), "g-1")

    def test_a_refusal_without_a_name(self):
        """Only the first form counts: the schedules search uses it, and the second always names."""
        assert says_missing_object(_resp(400, UNNAMED))
        assert not says_missing_object(_resp(404, UNABLE % "x"))
        assert not says_missing_object(_resp(400, UNNAMED.replace("10002", "10023")))
        assert not says_missing_object(_resp(500, UNNAMED))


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
