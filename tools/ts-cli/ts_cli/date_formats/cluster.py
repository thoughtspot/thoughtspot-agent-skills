"""What the date-format scan reads about the cluster before any object: its version, whether
the user is an administrator, and the warehouse type of each connection.

Every request is a read. A failure is a reason the scan reports, as a note
(`version_note`, `notes`) or as a gap (`gaps`: a reason a total of 0 is not proof), with
two exceptions that stop the scan (SystemExit with a message): an authentication failure
while the client gets a token (`raise_if_auth_failure`), and a 401 or 403 on the session
read (`session_facts`). A reason names the status and the path, never a response body: a
`connection/search` answer can hold connection settings.

- The version comes from `GET /api/rest/2.0/system`, and only the version: on a cluster
  with role-based access control, that call needs SYSTEM_INFO_ADMINISTRATION rather than
  ADMINISTRATION, so its answer says nothing about what the user can see.
- Whether the user is an administrator comes from `GET /api/rest/2.0/auth/session/user`,
  which any user may call: its `privileges` must include ADMINISTRATION
  (`dependency.cascade.is_admin`). Without that, or when the call fails, the listing may
  cover only the objects shared with the user, and that is a gap; a 401 or 403 on this
  read stops the scan instead. The same answer's `current_org` is the Org the scan reads.
- Connections come from `POST /api/rest/2.0/connection/search`, without details: each entry
  is reduced on its page to its `id`, `name` and `data_warehouse_type`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

import requests

from ts_cli.dependency.cascade import is_admin
from ts_cli.paged_search import PagedSearchError, search_pages

SYSTEM = "/api/rest/2.0/system"
SESSION_USER = "/api/rest/2.0/auth/session/user"
CONNECTION_SEARCH = "/api/rest/2.0/connection/search"
TOKEN_FULL = "/api/rest/2.0/auth/token/full"
REFRESH_HINT = ("refresh the credential (/ts-profile-thoughtspot, Update, Refresh "
                "credential), or clear a cached token with `ts auth logout --profile <name>`")
# A gateway answer from the token endpoint says nothing about the credential.
UNAVAILABLE = (502, 503, 504)
UNAVAILABLE_HINT = "the token endpoint was unavailable, so try again in a few minutes"

_ASSUME_26_11 = "ratings assume 26.11 or later"
NOT_ADMIN = ("not shown to be an administrator: the listing covers only objects shared "
             "with this user, so a total of 0 is not proof")


def call(client: Any, method: str, path: str,
         **kwargs: Any) -> Tuple[Any, Optional[str], Optional[int]]:
    """`(decoded JSON, None, status)` for a 2xx JSON answer, else `(None, reason, status)`.
    The client exits after its own retries (`SystemExit(1)`, its diagnostic already on
    stderr): that is a reason here too. An authentication failure while the client gets a
    token is not (`raise_if_auth_failure`): every later read would fail the same way, and
    a scan of nothing must not pass for a scan."""
    try:
        resp = getattr(client, method.lower())(path, raise_for_status=False, **kwargs)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 — one failed read, reported
        raise_if_auth_failure(exc)
        return None, f"{method} {path} failed ({type(exc).__name__})", None
    status = resp.status_code
    if not 200 <= status < 300:
        return None, f"{method} {path} answered HTTP {status}", status
    try:
        return resp.json(), None, status
    except ValueError:
        return None, f"{method} {path} answered HTTP {status} with a body that is not JSON", status


def _raised_getting_a_token(exc: BaseException) -> bool:
    """True when `exc` came from the client's `_authenticate` (`auth/token/full`), not
    from the read itself."""
    response = getattr(exc, "response", None)
    if str(getattr(response, "url", "") or "").split("?")[0].endswith(TOKEN_FULL):
        return True
    tb = exc.__traceback__
    while tb is not None:
        if tb.tb_frame.f_code.co_name == "_authenticate":
            return True
        tb = tb.tb_next
    return False


def raise_if_auth_failure(exc: BaseException) -> None:
    """Raise again, as SystemExit with a message, an exception that is an authentication
    failure: a SystemExit carrying a message (or no code), which is how the client
    reports a credential it could not read or one `auth/token/full` refused; or an
    HTTPError raised while the client was getting a token (`auth/token/full` answering,
    say, the 500 an OIDC account gives for a wrong password). A 502, 503 or 504 there
    says the endpoint was unavailable, not that the credential is wrong, so its message
    says to try again rather than to refresh the credential. Anything else returns."""
    if isinstance(exc, SystemExit):
        if not isinstance(exc.code, int):
            raise exc
        return
    if isinstance(exc, requests.HTTPError) and _raised_getting_a_token(exc):
        status = getattr(exc.response, "status_code", None)
        hint = UNAVAILABLE_HINT if status in UNAVAILABLE else REFRESH_HINT
        raise SystemExit(f"Authentication failed: {TOKEN_FULL} answered HTTP {status} "
                         f"while the client was getting a token; {hint}.") from exc


def text(value: Any) -> Optional[str]:
    """`value` when it is a non-empty string, else None."""
    return value if isinstance(value, str) and value else None


def cluster_version(client: Any) -> Tuple[Optional[str], Optional[str]]:
    """`(release_version, note)` from `GET /api/rest/2.0/system`; `(None, note)` when it
    cannot be read. A release `rules.parse_version` cannot compare is kept, with a note;
    so is one rated as 26.11 without being known to be (`rules.boundary_note`: 26.10)."""
    from ts_cli.date_formats.rules import boundary_note, parse_version
    data, reason, status = call(client, "GET", SYSTEM)
    if status == 403:
        return None, (f"GET {SYSTEM} answered 403: reading the cluster version needs an "
                      f"administrator, so it is unknown and {_ASSUME_26_11}")
    if reason:
        return None, f"the cluster version could not be read ({reason}), so {_ASSUME_26_11}"
    release = data.get("release_version") if isinstance(data, dict) else None
    if not isinstance(release, str) or not release.strip():
        return None, f"GET {SYSTEM} gave no release_version, so {_ASSUME_26_11}"
    version = parse_version(release)
    if version is None:
        return release, (f"release {release!r} cannot be compared with 26.11, so "
                         f"{_ASSUME_26_11}")
    return release, boundary_note(version)


def session_facts(client: Any) -> Tuple[Optional[str], Optional[dict], Optional[str]]:
    """`(admin gap, org, reason)` from one `auth/session/user` read. The gap is None when
    its `privileges` include ADMINISTRATION, else the gap, also when the call fails or its
    answer is not a user. The org is its `current_org` as `{"id", "name"}`, None when the
    answer names no Org id; `reason` is why the call failed, else None.

    This is the scan's first read, so it is the credential check: any user may call it,
    and an HTTP 401 here after the client's one re-authentication, or a 403, means the
    credential was refused (a `token_env` token is used without contacting the server
    first, so an expired or revoked one is found here). That raises SystemExit with a
    message, before the Org is compared with an `--org` asked for."""
    data, reason, status = call(client, "GET", SESSION_USER)
    if status in (401, 403):
        raise SystemExit(f"Authentication failed: GET {SESSION_USER} answered HTTP "
                         f"{status}, so the credential was refused; {REFRESH_HINT}.")
    user = data if isinstance(data, dict) else {}
    gap = None if user and is_admin(user) else \
        (f"{NOT_ADMIN} ({reason})" if reason else NOT_ADMIN)
    current = user.get("current_org")
    org = None
    if isinstance(current, dict) and current.get("id") is not None:
        org = {"id": current["id"], "name": text(current.get("name"))}
    return gap, org, reason


def org_refusal(org: Optional[dict], org_id: Optional[int],
                reason: Optional[str]) -> Optional[str]:
    """Why a scan asked for Org `org_id` must not run in the session's `org`, or None: the
    session is in another Org, or it is not shown to be in that one."""
    if org_id is None or (org is not None and str(org["id"]) == str(org_id)):
        return None
    if org is not None:
        return (f"asked for Org id {org_id}, but the session is in "
                f"{org['name'] or 'an unnamed Org'} (id {org['id']}), so the scan would "
                "read the wrong Org. A profile that authenticates with a token "
                "(token_env) cannot switch Org: its token belongs to the Org it was made "
                "in; use a token made in that Org, or a password or secret-key profile")
    why = reason or "the session did not say which Org it is in"
    return f"asked for Org id {org_id}, but the session's Org could not be read ({why})"


@dataclass
class Connections:
    """Warehouse type (`data_warehouse_type`) by connection id and by name."""
    by_id: Dict[str, str] = field(default_factory=dict)
    by_name: Dict[str, str] = field(default_factory=dict)


def _facts_page(page: Any) -> Any:
    """A page reduced at once to each connection's `id`, `name` and `type` (its top-level
    `data_warehouse_type`), so nothing else of it outlives the page; a page that is not
    a list of mappings is left whole for the pager to refuse."""
    if not isinstance(page, list) or not all(isinstance(c, dict) for c in page):
        return page
    return [{"id": text(c.get("id")), "name": text(c.get("name")),
             "type": text(c.get("data_warehouse_type"))} for c in page]


def connection_types(client: Any) -> Tuple[Connections, Optional[str]]:
    """Every connection's warehouse type (`connection/search`, 100 a page, no details);
    `(empty, gap)` when the search failed or returned no connection with a type."""
    def page(body: dict) -> Any:
        data, reason, _ = call(client, "POST", CONNECTION_SEARCH, json=body)
        if reason:
            raise PagedSearchError(reason)
        return _facts_page(data)
    unknown = ("so no warehouse is known: every finding is rated unverified and listed "
               "for information only, and none counts toward the total")
    try:
        facts = search_pages(page, {}, 100, id_key="id", what="connection/search",
                             items="connections")
    except PagedSearchError as exc:
        return Connections(), f"the connection search failed ({exc}), {unknown}"
    out = Connections()
    for fact in facts:
        if fact["type"] and fact["id"]:
            out.by_id[fact["id"]] = fact["type"]
        if fact["type"] and fact["name"]:
            out.by_name[fact["name"]] = fact["type"]
    if not out.by_id and not out.by_name:
        return out, ("the connection search returned no connection with a warehouse type "
                     f"(this user may not be allowed to see connections), {unknown}")
    return out, None
