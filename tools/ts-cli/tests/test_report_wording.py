"""Tests for report.wording: names are capped, and a reason is given once."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from ts_cli.report.wording import (
    MAX_NAMED, MAX_QUOTED, by_reason, capped, name_objects, reasons_only, refusal, short,
    without_guid,
)


def _resp(status, body):
    resp = MagicMock(status_code=status)
    if isinstance(body, Exception):
        resp.json.side_effect = body
    else:
        resp.json.return_value = body
    return resp


def test_names_are_capped():
    assert capped(map(str, range(MAX_NAMED))).endswith(", 19")
    assert capped(map(str, range(MAX_NAMED + 3))).endswith(", 19 and 3 more")
    assert capped([]) == ""


def test_objects_are_named_when_the_name_is_known():
    assert name_objects({"b", "a"}, {"a": "Sales", "b": ""}) == "'Sales' (a), b"


def test_a_reason_is_given_once_and_the_largest_group_first():
    unread = {"a": "locked", "b": "HTTP 500", "c": "HTTP 500"}
    assert by_reason(unread, {"a": "A"}) == "b, c: HTTP 500; 'A' (a): locked"


def test_reasons_are_capped():
    told = by_reason({f"g{i}": f"why {i}" for i in range(7)}, {})
    assert "why 4" in told and "why 5" not in told and told.endswith("; 2 more for other reasons")
    assert reasons_only(["b", "a", "b"]) == "a; b"
    assert reasons_only(map(str, range(7))) == "0; 1; 2; 3; 4; 2 more"


@pytest.mark.parametrize("body,text", [
    ({"error": {"message": {"code": 10002, "debug": "No such object"}}}, "HTTP 400: No such object"),
    ({"message": "Bad"}, "HTTP 400: Bad"),
    ({"error": {"message": None, "debug": "Bad"}}, "HTTP 400: Bad"),
    ({"token": "s3cret"}, "HTTP 400"), (["x"], "HTTP 400"), ("text", "HTTP 400: text"),
    (ValueError("no JSON"), "HTTP 400")])
def test_only_the_message_of_a_refusal_is_quoted(body, text):
    assert refusal(_resp(400, body)) == text


def test_a_long_message_is_cut():
    assert short("a\n  b") == "a b"
    assert len(short("x" * 500)) == MAX_QUOTED + 1


def test_the_same_refusal_of_many_objects_is_one_reason():
    told = {without_guid(f"Specified identifier doesn't exist {g}", g) for g in ("g-1", "g-2")}
    assert told == {"Specified identifier doesn't exist"}
