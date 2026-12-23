"""A Model table's Table object, as ThoughtSpot's export holds it: where it reads from,
and the security that lives on it. Pure, stdlib only.

`location`: the `db`, `schema` and `db_table` a Table object reads. The merge compares it
with where the source says the table is (build-model's source_identity `tables`). A build
that kept a Table object at another location is a report error: Step 8A could reuse the
old Table of a moved source table under its name, the build then named the same Table
object as ThoughtSpot, and the merge saw no change at all (PR #804 re-review, item 3).

`moved_why`: why the build names another Table object for a table (it moved, or a SQL View
source got a new SQL View), and `security_reason`: why moving a table off its Table object
may drop security, which lives on the Table object, not on the Model (W11). There is always
a reason: the export may show RLS rules, and it never shows column security rules or
column-level sharing, since `ts tml export` requests neither. So the merge treats every
change of Table object as one that may drop security, and fails closed (PR #804
re-review 2, item 1). `security_check`: what to read before taking the new Table. Column
security rules have a read that fails loudly; column-level sharing has none, so the user
confirms it (PR #804 re-review 3).
"""
from __future__ import annotations

import json

ROOTS = ("table", "sql_view")  # the root key of a Table object's TML
LOCATION_KEYS = ("db", "schema", "db_table")


def _body(docs: list[dict], fqn) -> dict | None:
    """The TML body (under `table` or `sql_view`) of the document whose guid is `fqn`."""
    for doc in docs:
        if not isinstance(doc, dict) or not fqn or doc.get("guid") != fqn:
            continue
        for root in ROOTS:
            if isinstance(doc.get(root), dict):
                return doc[root]
    return None


def _parts(body: dict | None) -> tuple[str, ...] | None:
    if not isinstance(body, dict):
        return None
    parts = tuple(str(body.get(k) or "") for k in LOCATION_KEYS)
    return parts if all(parts) else None


def location(docs: list[dict], fqn) -> tuple[str, ...] | None:
    """(`db`, `schema`, `db_table`) of Table object `fqn`, or None when the export does not
    carry it or it names no full location (a SQL View has none)."""
    return _parts(_body(docs, fqn))


def same_location(have, want) -> bool:
    """Two (db, schema, table) locations, compared ignoring case, as Databricks names are."""
    return [str(p).casefold() for p in have] == [str(p).casefold() for p in want]


def security_reason(docs: list[dict], fqn) -> str:
    """Why taking another Table object than `fqn` may drop the security `fqn` carries.
    Never empty: column security rules and column-level sharing live on the Table object,
    and `ts tml export` carries neither, so the export cannot show they are absent. The
    RLS rules the export shows, or a Table it lacks, come first."""
    unread = ("column security rules and column-level sharing cannot be read from the "
              "export (`ts tml export` carries neither)")
    body = _body(docs, fqn)
    if body is None:
        held = f"ThoughtSpot's Table {fqn}" if fqn else "ThoughtSpot's Table"
        return f"{held} is not in the export, so its RLS rules cannot be read, and its {unread}"
    if body.get("rls_rules"):
        return f"the old Table carries RLS rules the new Table will not have, and its {unread}"
    return f"the old Table's {unread}"


def security_check(ref: str) -> str:
    """How to check the old Table `ref` before taking the new one. Column security rules
    can be read: `ts security column-rules get` exits non-zero on a failed read, which is
    unknown, never none (CSR is Beta and off on most clusters). Column-level sharing has
    no reliable read: `ts share status --columns` lists grants, so an unsecured Table
    returns many column rows, and a failed permissions read prints `[]` with exit 0. So
    the user's word decides that half (the ts-object-model-aggregates Step 6e pattern;
    PR #804 re-review 3)."""
    return (f"Read its column security rules with `ts security column-rules get {ref} "
            "--profile {profile}`; a failed read is unknown, never none. No command reads "
            "column-level sharing reliably: the user must confirm whether the old Table "
            "restricts columns by sharing")


def _doc(docs: list[dict], fqn) -> tuple[str | None, dict | None]:
    """(root, body) of the document whose guid is `fqn`: root `table` or `sql_view`."""
    for doc in docs:
        if not isinstance(doc, dict) or not isinstance(fqn, str) or doc.get("guid") != fqn:
            continue
        for root in ROOTS:
            if isinstance(doc.get(root), dict):
                return root, doc[root]
    return None, None


def sql_query(body: dict | None) -> str | None:
    """A SQL View's `sql_query` with its ends trimmed, and no other change; None when there
    is none to read. Whitespace inside a quoted value or a backtick name is data, and a
    newline ends a `--` comment, so collapsing it could call two queries that run
    differently "the same" (PR #804 re-review 4)."""
    query = body.get("sql_query") if isinstance(body, dict) else None
    return query.strip() if isinstance(query, str) and query.strip() else None


def _shown(query: str) -> str:
    """A query as the `why` shows it: JSON-quoted, so its whitespace and newlines show."""
    return json.dumps(query, ensure_ascii=False)


def _spaced_alike(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def _label(fqn) -> str:
    return f" {fqn}" if isinstance(fqn, str) and fqn.strip() else ""


def _keeps_view(old_query: str | None) -> str:
    if old_query is None:
        return ("Take current keeps the old SQL View and whatever query it runs: the "
                "export carries no sql_query for it")
    return f"Take current keeps the old SQL View and its query: {_shown(old_query)}"


def _new_side(prop, new_root, new_body, new_at) -> str:
    """The build's Table object, as far as `--proposed-tables` and the source tell."""
    if new_root == "sql_view":
        query = sql_query(new_body)
        runs = f", which runs: {_shown(query)}" if query else ", which has no sql_query to read"
        return f"a SQL View{_label(prop)}{runs}"
    if new_at:
        return f"a Table{_label(prop)} at {'.'.join(new_at)}"
    return f"another Table object{_label(prop)}"


def _from_sql_view(cur, old_body, prop, new_root, new_body, new_at) -> tuple[str, str]:
    """ThoughtSpot's Table object is a SQL View: compare its query with the build's."""
    old_query = sql_query(old_body)
    held = f"ThoughtSpot's SQL View{_label(cur)}"
    if new_root != "sql_view":
        unseen = ("" if new_root or new_at else ". The two queries could not be compared: "
                  f"--proposed-tables does not carry{_label(prop) or ' it'}")
        return (f"the build replaces {held} with {_new_side(prop, new_root, new_body, new_at)}"
                f"{unseen}", _keeps_view(old_query))
    new_query = sql_query(new_body)
    built = f"the build's new SQL View{_label(prop)}"
    if old_query is None or new_query is None:
        lacks = held if old_query is None else built
        return (f"{built} replaces {held}. The two queries could not be compared: {lacks} "
                "has no sql_query to read", _keeps_view(old_query))
    if old_query == new_query:
        return (f"{built} replaces {held}. The two queries are the same: {_shown(old_query)}",
                "Take current keeps the old SQL View, which runs the same query")
    both = f"{held} runs: {_shown(old_query)}. The build's runs: {_shown(new_query)}"
    if _spaced_alike(old_query, new_query):
        return (f"{built} replaces {held}, and the queries differ only in whitespace, which "
                "changes what runs when it is inside a quoted value or a backtick name, or "
                f"ends a -- comment. {both}",
                "Take current keeps the old SQL View and its old query, which runs "
                "differently from the build's if the whitespace that differs is inside a "
                "quoted value or a backtick name, or ends a -- comment")
    return (f"{built} replaces {held}, and the queries differ. {both}",
            "Take current keeps the old SQL View and its old query, so the Model's numbers "
            "stay as they were, not as the Metric View now defines them")


def _from_table(cur, old_body, prop, new_root, new_body, new_at) -> tuple[str, str]:
    """ThoughtSpot's Table object is a Table, or one the export does not carry."""
    held = f"ThoughtSpot's Table{_label(cur)}"
    new = _new_side(prop, new_root, new_body, new_at)
    if old_body is None:
        return (f"{held} is not in the export, so what it reads cannot be shown; the build "
                f"names {new}", f"Take current keeps {held}, whatever it reads")
    old_at = _parts(old_body)
    if old_at is None:
        return (f"the build replaces {held} with {new}",
                f"Take current keeps {held}, wherever it reads")
    at = ".".join(old_at)
    keeps = f"Take current keeps the old Table at {at}, the old location"
    if new_root != "sql_view" and new_at and same_location(old_at, new_at):
        return (f"{held} and the build's Table{_label(prop)} both read {at}: two Table "
                "objects at one location", keeps)
    if new_root == "sql_view" or new_at:
        return f"the build replaces {held} ({at}) with {new}", keeps
    return (f"the build names another Table object{_label(prop)} for this table than "
            f"{held} ({at}): the source may have moved to another db or schema", keeps)


def moved_why(docs: list[dict], fqn, new_docs: list[dict] | None = None, prop=None,
              source_at=None) -> tuple[str, str, str]:
    """Why the build names Table object `prop` for a table ThoughtSpot reads from `fqn`,
    what `take: current` keeps, and what `fqn` may carry that `prop` will not have
    (`security_reason`, capitalised). `docs` is the export; `new_docs` the build's Table
    objects (`--proposed-tables`), and `source_at` where the source says the table is.
    Both sides are read, so a SQL View replaced by a Table, or the reverse, is told as
    such. For two SQL Views the queries are compared as written (ends trimmed): "the
    same" only for identical text, "differ only in whitespace" or "differ" with both shown
    JSON-quoted, or "could not be compared", never "the same" by default (PR #804
    re-reviews 3 and 4)."""
    old_root, old_body = _doc(docs, fqn)
    new_root, new_body = _doc(new_docs or [], prop)
    new_at = None
    if new_root != "sql_view":  # a Table: where its TML says, else where the source is
        new_at = _parts(new_body) or (tuple(str(p) for p in source_at) if source_at else None)
    side = _from_sql_view if old_root == "sql_view" else _from_table
    moved, keeps = side(fqn, old_body, prop, new_root, new_body, new_at)
    reason = security_reason(docs, fqn)
    return moved, keeps, f"{reason[0].upper()}{reason[1:]}"
