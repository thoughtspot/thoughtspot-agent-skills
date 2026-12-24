# tools/ts-cli/tests/test_report_walker.py
"""Tests for report.walker — per-source-type dep walk."""
from __future__ import annotations

import pytest
from unittest.mock import MagicMock

from ts_cli.report.walker import (
    WalkRecord,
    dependents_query_type_for,
    fetch_level,
    walk_dependents,
)
from ts_cli.report.schema import SourceDescriptor


class TestDependentsQueryTypeFor:
    def test_table_uses_logical_table(self):
        src = SourceDescriptor(input="x", guid="g", type="LOGICAL_TABLE", name="x", parent=None)
        assert dependents_query_type_for(src) == "LOGICAL_TABLE"

    def test_column_uses_logical_column(self):
        src = SourceDescriptor(input="x", guid="g", type="LOGICAL_COLUMN", name="x",
                               parent={"guid": "t", "name": "T", "type": "LOGICAL_TABLE"})
        assert dependents_query_type_for(src) == "LOGICAL_COLUMN"

    def test_set_uses_logical_column(self):
        """Sets are queried as LOGICAL_COLUMN — see open-items.md #11."""
        src = SourceDescriptor(input="x", guid="g", type="LOGICAL_COLUMN", name="x", parent=None)
        assert dependents_query_type_for(src) == "LOGICAL_COLUMN"


from ts_cli.report.walker import walk_dependents_recursive


def _resp(json_):
    r = MagicMock()
    r.json.return_value = json_
    return r


def _v2_dependents(source_guid, by_bucket):
    """Build a v2-shaped response for one source GUID."""
    return [{
        "metadata_id": source_guid,
        "metadata_name": "x",
        "metadata_type": "LOGICAL_TABLE",
        "dependent_objects": {
            "areInaccessibleDependentsReturned": False,
            "hasInaccessibleDependents": False,
            "dependents": {source_guid: by_bucket},
        },
    }]


class TestWalkDependentsRecursive:
    def test_table_to_model_one_hop(self):
        """Source has 1 direct Model dependent; Model has 0 further deps."""
        client = MagicMock()
        client.post.side_effect = [
            _resp(_v2_dependents("tbl", {"LOGICAL_TABLE": [{"id": "mdl", "name": "M", "author": "u", "authorDisplayName": "U"}]})),
            _resp(_v2_dependents("mdl", {})),
        ]
        src = SourceDescriptor(input="tbl", guid="tbl", type="LOGICAL_TABLE", name="x", parent=None)
        out = walk_dependents_recursive(src, client, max_depth=3)
        assert len(out) == 1
        assert out[0]["guid"] == "mdl"
        assert out[0]["hops"] == 1

    def test_table_to_model_to_answer_two_hops(self):
        client = MagicMock()
        client.post.side_effect = [
            _resp(_v2_dependents("tbl", {"LOGICAL_TABLE": [{"id": "mdl", "name": "M", "author": "u", "authorDisplayName": "U"}]})),
            _resp(_v2_dependents("mdl", {"QUESTION_ANSWER_BOOK": [{"id": "ans", "name": "A", "author": "u", "authorDisplayName": "U"}]})),
            _resp(_v2_dependents("ans", {})),
        ]
        src = SourceDescriptor(input="tbl", guid="tbl", type="LOGICAL_TABLE", name="x", parent=None)
        out = walk_dependents_recursive(src, client, max_depth=3)
        guids = sorted(d["guid"] for d in out)
        assert guids == ["ans", "mdl"]
        hops = {d["guid"]: d["hops"] for d in out}
        assert hops["mdl"] == 1
        assert hops["ans"] == 2

    def test_depth_limit_respected(self):
        client = MagicMock()
        client.post.side_effect = [
            _resp(_v2_dependents("tbl", {"LOGICAL_TABLE": [{"id": "mdl", "name": "M", "author": "u", "authorDisplayName": "U"}]})),
            _resp(_v2_dependents("mdl", {"QUESTION_ANSWER_BOOK": [{"id": "ans", "name": "A", "author": "u", "authorDisplayName": "U"}]})),
        ]
        src = SourceDescriptor(input="tbl", guid="tbl", type="LOGICAL_TABLE", name="x", parent=None)
        out = walk_dependents_recursive(src, client, max_depth=1)
        # Only 1 hop: just the Model. Answer not walked.
        assert len(out) == 1
        assert out[0]["guid"] == "mdl"
        assert client.post.call_count == 1


from ts_cli.report.walker import row_to_entry
from ts_cli.report.schema import DependentEntry, RiskTag


class TestRowToEntry:
    def test_minimal_row(self):
        row = {
            "source_guid": "src", "guid": "g", "name": "n",
            "type": "LOGICAL_TABLE", "raw_bucket": "LOGICAL_TABLE",
            "author_id": "u", "author_display_name": "U",
            "hops": 1,
        }
        entry = row_to_entry(row)
        assert isinstance(entry, DependentEntry)
        assert entry.guid == "g"
        assert entry.owner is not None
        assert entry.owner.id == "u"
        assert entry.hops == 1
        assert entry.via == "v2_dependents"
        assert entry.risk.tag == "LOW"   # placeholder

    def test_no_author(self):
        row = {
            "source_guid": "src", "guid": "g", "name": "n",
            "type": "LOGICAL_TABLE", "raw_bucket": "LOGICAL_TABLE",
            "author_id": None, "author_display_name": None,
            "hops": 1,
        }
        entry = row_to_entry(row)
        assert entry.owner is None


class TestWalkRecord:
    """What `fetch_level` notes about an answer. The live shape of an object without dependents
    is a dict under its own GUID, with both flags false."""

    def _record(self, body, guids=("g",)):
        client, record = MagicMock(), WalkRecord()
        client.post.return_value = _resp(body)
        rows = fetch_level(client, list(guids), "LOGICAL_TABLE", record)
        return rows, record

    def _item(self, has=False, returned=False, **buckets):
        return {"metadata_id": "g", "dependent_objects": {
            "hasInaccessibleDependents": has, "areInaccessibleDependentsReturned": returned,
            "dependents": {"g": buckets}}}

    def test_a_complete_answer_leaves_no_mark(self):
        assert self._record([self._item()])[1] == WalkRecord()
        row = {"id": "a", "name": "A"}
        rows, record = self._record([self._item(True, True, QUESTION_ANSWER_BOOK=[row])])
        assert record == WalkRecord() and [r["guid"] for r in rows] == ["a"]

    @pytest.mark.parametrize("returned", [False, None])
    def test_withheld(self, returned):
        assert self._record([self._item(True, returned)])[1].hidden == {"g"}

    def test_missing(self):
        assert self._record([self._item()], ("g", "h"))[1].unread == {"h"}
        assert self._record([{"metadata_id": "g"}])[1].unread == {"g"}

    @pytest.mark.parametrize("body", [{}, {"error": "x"}, None, "text"])
    def test_not_a_list(self, body):
        rows, record = self._record(body)
        assert rows == [] and record.no_list == record.unread == {"g"}

    def test_at_the_limit(self, monkeypatch):
        monkeypatch.setattr("ts_cli.report.walker.DEPENDENTS_PER_OBJECT_LIMIT", 2)
        rows = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
        assert self._record([self._item(QUESTION_ANSWER_BOOK=rows[:1], FEEDBACK=rows)])[1].truncated == set()
        assert self._record([self._item(QUESTION_ANSWER_BOOK=rows)])[1].truncated == {"g"}

    def test_dependents_that_exist_and_are_not_listed_are_withheld(self):
        """Not seen live (0 of 800 objects), so an answer like this is not trusted."""
        assert self._record([self._item(True, True)])[1].hidden == {"g"}

    def test_the_size_is_sent(self):
        from ts_cli.commands.metadata import DEPENDENTS_PER_OBJECT_LIMIT
        client = MagicMock()
        client.post.return_value = _resp([])
        fetch_level(client, ["g"], "LOGICAL_TABLE")
        assert client.post.call_args.kwargs["json"]["dependent_objects_record_size"] == \
            DEPENDENTS_PER_OBJECT_LIMIT == 5000


class TestRequests:
    """A walk sends at most OBJECTS_PER_REQUEST objects at a time and outlives a failure."""

    GUIDS = [f"g{i:03}" for i in range(250)]

    def _walk(self, *failures, record=True):
        """Each failure is `(request number, exception or (status, message))`."""
        faults, sizes, record = dict(failures), [], WalkRecord() if record else None

        def post(_path, json, raise_for_status=True):
            assert raise_for_status is False
            guids = [m["identifier"] for m in json["metadata"]]
            sizes.append(len(guids))
            fault = faults.get(len(sizes))
            if isinstance(fault, BaseException):
                raise fault
            resp = _resp({"error": {"message": fault[1]}} if fault else
                         [_v2_dependents(g, {})[0] for g in guids])
            resp.status_code, resp.ok = (fault or (200,))[0], not fault
            return resp

        client = MagicMock()
        client.post.side_effect = post
        fetch_level(client, self.GUIDS, "LOGICAL_TABLE", record)
        return sizes, record

    def test_a_hundred_at_a_time(self):
        assert self._walk() == ([100, 100, 50], WalkRecord())

    @pytest.mark.parametrize("fault", [(500, "boom"), (403, "boom"), ValueError("boom")])
    def test_a_refused_request_costs_only_its_own_objects(self, fault):
        sizes, record = self._walk((2, fault))
        assert sizes == [100, 100, 50] and list(record.failed) == self.GUIDS[100:200]
        assert "boom" in record.failed["g100"] and not record.stopped

    def test_no_answer_ends_the_walk_and_leaves_the_rest_unread(self):
        sizes, record = self._walk((2, SystemExit(1)))
        assert sizes == [100, 100] and list(record.failed) == self.GUIDS[100:]

    @pytest.mark.parametrize("fault", [(401, "expired"), SystemExit("Authentication failed: x")])
    def test_a_refused_credential_ends_the_command(self, fault):
        with pytest.raises(SystemExit, match="Authentication failed"):
            self._walk((1, fault))

    def test_a_failure_nobody_records_is_raised(self):
        with pytest.raises(RuntimeError, match="boom"):
            self._walk((1, (500, "boom")), record=False)
