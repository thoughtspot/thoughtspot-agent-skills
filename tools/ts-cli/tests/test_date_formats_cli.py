"""`ts formula date-formats`: the command around `scan.run_scan` (monkeypatched here; the
scan itself is tested in test_date_formats_scan.py). Synthetic values only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ansi import plain

from runners import msg_runner, runner
from ts_cli.cli import app
from ts_cli.commands import formula
from ts_cli.date_formats import scan

GUID = "00000000-0000-4000-8000-0000000000a1"
REPO_ROOT = Path(__file__).resolve().parents[3]

SUMMARY_KEYS = {"cluster_version", "total", "by_rating", "by_kind", "information_only",
                "not_checkable", "skipped", "unknown_warehouse", "complete", "org", "out",
                "assumed_warehouse", "gaps"}


class FakeClient:
    base_url = "https://example.thoughtspot.cloud"

    def get_token(self):
        return "synthetic-token"


AUTH_MSG = "Authentication failed (401) for profile 'p'.\nPassword may be wrong or expired."


class BadAuthClient(FakeClient):
    def __init__(self, exc):
        self.exc = exc

    def get_token(self):
        raise self.exc


def _result(*, org=None, assumed=None, gaps=()):
    result = scan._new_result()
    result.update(cluster_version="26.11.0.cl-1", org=org, assumed_warehouse=assumed,
                  gaps=list(gaps), scanned={"MODEL": 1})
    row = {"kind": "MODEL", "guid": GUID, "name": "Sales", "url": None, "formula_id": "f1",
           "formula_name": "Month Key", "viz_id": None, "viz_name": None,
           "cohort_name": None, "expr": "to_string ( [d] , 'yyyymm' )",
           "func": "to_string", "format": "yyyymm", "warehouses": ["GOOGLE_BIGQUERY"],
           "warehouses_complete": True, "rating": "wrong-values", "status": "replaceable",
           "replacement": "%Y%m"}
    result["findings"].append(row)
    result["objects"][GUID] = {"kind": "MODEL", "name": "Sales", "url": None,
                               "tml_path": None, "diff_path": None, "validation": None,
                               "rewrite_error": None}
    return result


@pytest.fixture
def calls(monkeypatch):
    """Record what the command hands the client builder and `run_scan`."""
    seen: dict = {"client": [], "scan": []}

    def fake_client(profile, org):
        seen["client"].append((profile, org))
        return FakeClient(), (7 if org else None)

    def fake_run_scan(client, base_url, **kwargs):
        seen["scan"].append({"client": client, "base_url": base_url, **kwargs})
        kwargs["log"]("Reading the cluster version...")
        org = {"id": 7, "name": "ORG1"} if kwargs.get("org_id") == 7 else None
        return seen.get("result") or _result(org=org,
                                             assumed=kwargs.get("assume_warehouse"))

    monkeypatch.setattr(formula, "_org_client", fake_client)
    monkeypatch.setattr(scan, "run_scan", fake_run_scan)
    return seen


def _invoke(args, use=runner):
    return use.invoke(app, ["formula", "date-formats", *args])


def test_summary_json_shape(tmp_path, calls):
    out = tmp_path / "out"
    res = _invoke(["--profile", "p", "--out", str(out)])
    assert res.exit_code == 0, res.output
    summary = json.loads(res.stdout)
    assert SUMMARY_KEYS <= set(summary)
    assert summary["total"] == 1
    assert summary["by_rating"]["wrong-values"] == 1
    assert summary["by_kind"] == {"MODEL": 1}
    assert summary["complete"] is True
    assert summary["unknown_warehouse"] == 0
    assert summary["org"] is None
    assert summary["assumed_warehouse"] is None
    assert summary["out"] == str(out)
    assert (out / "findings.json").is_file() and (out / "report.md").is_file()


def test_stdout_is_json_only_and_progress_goes_to_stderr(tmp_path, calls):
    res = _invoke(["--profile", "p", "--out", str(tmp_path / "out")])
    assert res.exit_code == 0
    json.loads(res.stdout)
    assert "Reading the cluster version" not in res.stdout
    assert "Reading the cluster version" in res.stderr


def test_defaults_scan_every_type_and_validate(tmp_path, calls):
    _invoke(["--profile", "p", "--out", str(tmp_path / "out")])
    (call,) = calls["scan"]
    assert set(call["kinds"]) == set(scan.KINDS)
    assert call["guids"] is None
    assert call["validate"] is True
    assert call["assume_warehouse"] is None
    assert call["org_id"] is None
    assert call["base_url"] == FakeClient.base_url
    assert calls["client"] == [("p", None)]


def test_types_guids_and_no_validate_are_passed_through(tmp_path, calls):
    res = _invoke(["--profile", "p", "--out", str(tmp_path / "out"),
                   "--type", "model, answer", "--type", "SET",
                   "--guid", GUID, "--guid", "g-2", "--no-validate"])
    assert res.exit_code == 0, res.output
    (call,) = calls["scan"]
    assert set(call["kinds"]) == {"MODEL", "ANSWER", "SET"}
    assert call["guids"] == [GUID, "g-2"]
    assert call["validate"] is False


def test_org_switches_the_client_and_is_recorded(tmp_path, calls):
    out = tmp_path / "out"
    res = _invoke(["--profile", "p", "--org", "ORG1", "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert calls["client"] == [("p", "ORG1")]
    assert calls["scan"][0]["org_id"] == 7
    assert json.loads(res.stdout)["org"] == {"id": 7, "name": "ORG1"}
    assert "- Org: ORG1 (id 7)" in (out / "report.md").read_text(encoding="utf-8")


def test_report_says_when_the_org_is_unknown(tmp_path, calls):
    out = tmp_path / "out"
    _invoke(["--profile", "p", "--out", str(out)])
    assert "- Org: unknown" in (out / "report.md").read_text(encoding="utf-8")


def test_a_session_in_another_org_exits_2(tmp_path, calls, monkeypatch):
    def refuse(client, base_url, **kwargs):
        raise scan.OrgMismatch("asked for Org id 7, but the session is in Primary (id 0)")
    monkeypatch.setattr(scan, "run_scan", refuse)
    out = tmp_path / "out"
    res = _invoke(["--profile", "p", "--org", "7", "--out", str(out)], use=msg_runner)
    assert res.exit_code == 2
    assert "session is in Primary" in plain(res)
    assert not out.exists()


def test_hidden_assume_warehouse_is_passed_through_and_summarised(tmp_path, calls):
    res = _invoke(["--profile", "p", "--out", str(tmp_path / "out"),
                   "--assume-warehouse", "GOOGLE_BIGQUERY"])
    assert res.exit_code == 0, res.output
    assert calls["scan"][0]["assume_warehouse"] == "GOOGLE_BIGQUERY"
    assert json.loads(res.stdout)["assumed_warehouse"] == "GOOGLE_BIGQUERY"


def test_assume_warehouse_is_hidden_from_help():
    res = msg_runner.invoke(app, ["formula", "date-formats", "--help"])
    assert res.exit_code == 0
    assert "--out" in plain(res)
    assert "--assume-warehouse" not in plain(res)


def test_an_out_dir_inside_the_repo_exits_2(calls):
    out = REPO_ROOT / "date-format-scan-out"
    res = _invoke(["--profile", "p", "--out", str(out)], use=msg_runner)
    assert res.exit_code == 2
    assert "--out refused" in plain(res) and "public repo" in plain(res)
    assert calls["scan"] == [] and calls["client"] == []
    assert not out.exists()


def test_an_unknown_type_exits_2(tmp_path, calls):
    res = _invoke(["--profile", "p", "--out", str(tmp_path / "out"), "--type", "FOO"],
                  use=msg_runner)
    assert res.exit_code == 2
    assert "FOO" in plain(res)
    assert calls["scan"] == [] and calls["client"] == []


def test_an_incomplete_scan_still_exits_0(tmp_path, calls):
    calls["result"] = _result(gaps=["the connection search failed"])
    res = _invoke(["--profile", "p", "--out", str(tmp_path / "out")])
    assert res.exit_code == 0
    summary = json.loads(res.stdout)
    assert summary["complete"] is False
    assert summary["gaps"] == ["the connection search failed"]


@pytest.mark.parametrize("org_args", [[], ["--org", "7"]])
def test_an_authentication_failure_exits_1_with_the_clients_message(tmp_path, calls,
                                                                    monkeypatch, org_args):
    monkeypatch.setattr(formula, "_org_client",
                        lambda profile, org: (BadAuthClient(SystemExit(AUTH_MSG)), 7))
    out = tmp_path / "out"
    res = _invoke(["--profile", "p", "--out", str(out), *org_args], use=msg_runner)
    assert res.exit_code not in (0, 2)
    assert "Password may be wrong or expired" in plain(res)
    assert "--org refused" not in plain(res)
    assert calls["scan"] == [] and not out.exists()


def test_a_request_error_while_authenticating_exits_1(tmp_path, calls, monkeypatch):
    import requests
    monkeypatch.setattr(formula, "_org_client", lambda profile, org: (
        BadAuthClient(requests.ConnectionError("no route to host")), None))
    res = _invoke(["--profile", "p", "--out", str(tmp_path / "out")], use=msg_runner)
    assert res.exit_code == 1
    assert "authentication failed: ConnectionError: no route to host" in plain(res)
    assert calls["scan"] == []


@pytest.mark.parametrize("status", [502, 503, 504])
def test_an_unavailable_token_endpoint_before_the_scan_says_try_again(tmp_path, calls,
                                                                    monkeypatch, status):
    import requests
    resp = requests.models.Response()
    resp.status_code = status
    monkeypatch.setattr(formula, "_org_client", lambda profile, org: (
        BadAuthClient(requests.HTTPError(f"{status} Server Error", response=resp)), None))
    out = tmp_path / "out"
    res = _invoke(["--profile", "p", "--out", str(out)], use=msg_runner)
    assert res.exit_code == 1
    assert "unavailable" in plain(res) and "try again" in plain(res)
    assert "Refresh credential" not in plain(res)
    assert calls["scan"] == [] and not out.exists()



# ---------------------------------------------------------------------------------
# The real client, with only its profiles, token cache and HTTP layer faked
# ---------------------------------------------------------------------------------

TOKEN_FULL = "/api/rest/2.0/auth/token/full"
SESSION_USER = "/api/rest/2.0/auth/session/user"
PROFILES = {
    "tok": {"name": "tok", "base_url": "https://example.invalid", "username": "u",
            "token_env": "DF_TEST_TOKEN"},
    "pw": {"name": "pw", "base_url": "https://example.invalid", "username": "u",
           "password_env": "DF_TEST_PASSWORD"},
}


def _resp(status, body):
    import requests
    r = requests.models.Response()
    r.status_code, r._content = status, json.dumps(body).encode()
    r.headers["Content-Type"] = "application/json"
    r.url, r.encoding = "https://example.invalid/x", "utf-8"
    return r


@pytest.fixture
def real_client(monkeypatch, tmp_path):
    """Route every HTTP request of a real ThoughtSpotClient through `answer`."""
    import tempfile

    import requests

    import ts_cli.client as tsclient
    monkeypatch.setattr(tsclient, "load_profiles", lambda: PROFILES)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tokens"))
    (tmp_path / "tokens").mkdir()
    monkeypatch.setenv("DF_TEST_TOKEN", "synthetic-token")
    monkeypatch.setenv("DF_TEST_PASSWORD", "synthetic-password")
    monkeypatch.delenv("TS_ORG", raising=False)
    seen: list = []

    def answer(method, path):
        raise AssertionError(f"unrouted {method} {path}")
    route = {"answer": answer}

    def fake_request(self, method, url, *args, **kwargs):
        path = url.replace("https://example.invalid", "").split("?")[0]
        seen.append((method, path))
        return route["answer"](method, path)
    monkeypatch.setattr(requests.Session, "request", fake_request)
    return route, seen


@pytest.mark.parametrize("org_args", [[], ["--org", "7"]])
def test_a_token_the_server_refuses_exits_1_not_an_empty_scan(tmp_path, real_client,
                                                              org_args):
    route, seen = real_client
    route["answer"] = lambda method, path: _resp(401, {"error": "token expired"})
    out = tmp_path / "out"
    res = _invoke(["--profile", "tok", "--out", str(out), *org_args], use=msg_runner)
    assert res.exit_code == 1
    assert "answered HTTP 401, so the credential was refused" in plain(res)
    assert "--org refused" not in plain(res)
    assert {p for _, p in seen} == {SESSION_USER} and not out.exists()


def test_a_re_mint_that_fails_mid_scan_exits_1_and_writes_nothing(tmp_path, real_client):
    route, seen = real_client
    revoked = {"yes": False}

    def answer(method, path):
        if path == TOKEN_FULL:
            if revoked["yes"]:
                return _resp(500, {"error": "10000"})
            return _resp(200, {"token": "t1", "expiration_time_in_millis": 9_999_999_999_999})
        if path == SESSION_USER:
            return _resp(200, {"privileges": ["ADMINISTRATION"],
                               "current_org": {"id": 0, "name": "Primary"}})
        if path == "/api/rest/2.0/system":
            return _resp(200, {"release_version": "26.11.0.cl-1"})
        revoked["yes"] = True
        return _resp(401, {"error": "revoked"})
    route["answer"] = answer
    out = tmp_path / "out"
    res = _invoke(["--profile", "pw", "--out", str(out)], use=msg_runner)
    assert res.exit_code == 1
    assert "auth/token/full answered HTTP 500 while the client was getting a token" \
        in plain(res)
    assert ("POST", TOKEN_FULL) in seen[1:] and not out.exists()


ORGS_SEARCH = "/api/rest/2.0/orgs/search"


@pytest.mark.parametrize("org", ["ORG1", "7"])
def test_an_unavailable_token_endpoint_while_resolving_the_org_exits_1_with_a_message(
        tmp_path, real_client, monkeypatch, org):
    """Resolving an Org name gets a token first; a 503 there must read like any other
    authentication failure, not end in a traceback."""
    from ts_cli.commands import share
    monkeypatch.setattr(share, "_ORG_INDEX_CACHE", {})
    route, seen = real_client
    route["answer"] = lambda method, path: _resp(503, {"error": "unavailable"})
    out = tmp_path / "out"
    res = _invoke(["--profile", "pw", "--out", str(out), "--org", org], use=msg_runner)
    assert res.exit_code == 1
    assert isinstance(res.exception, SystemExit)
    assert "authentication failed" in plain(res) and "try again" in plain(res)
    assert {p for _, p in seen} == {TOKEN_FULL} and not out.exists()


def test_an_org_search_error_exits_1_naming_the_org(tmp_path, real_client, monkeypatch):
    from ts_cli.commands import share
    monkeypatch.setattr(share, "_ORG_INDEX_CACHE", {})
    route, seen = real_client

    def answer(method, path):
        if path == TOKEN_FULL:
            return _resp(200, {"token": "t1", "expiration_time_in_millis": 9_999_999_999_999})
        return _resp(500, {"error": "boom"})
    route["answer"] = answer
    out = tmp_path / "out"
    res = _invoke(["--profile", "pw", "--out", str(out), "--org", "ORG1"], use=msg_runner)
    assert res.exit_code == 1
    assert isinstance(res.exception, SystemExit)
    assert "500 on POST" in plain(res) and "orgs/search" in plain(res)   # the client's own
    assert ("POST", ORGS_SEARCH) in seen and not out.exists()

