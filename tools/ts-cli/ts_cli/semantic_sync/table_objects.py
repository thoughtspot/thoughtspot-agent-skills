"""A Model table's Table object, as ThoughtSpot's export holds it: where it reads from,
and the security that lives on it. Pure, stdlib only.

`location`: the `db`, `schema` and `db_table` a Table object reads. The merge compares it
with where the source says the table is (build-model's source_identity `tables`). A build
that kept a Table object at another location is a report error: Step 8A could reuse the
old Table of a moved source table under its name, the build then named the same Table
object as ThoughtSpot, and the merge saw no change at all (PR #804 re-review, item 3).

`security_problem`: whether moving a table off its Table object drops row-level security
or column security, which live on the Table object, not on the Model (W11, item 4). A
Table the export does not carry counts as one that may have them.
"""
from __future__ import annotations

ROOTS = ("table", "sql_view")  # the root key of a Table object's TML
CSR_ROOT = "column_security_rules"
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


def location(docs: list[dict], fqn) -> tuple[str, ...] | None:
    """(`db`, `schema`, `db_table`) of Table object `fqn`, or None when the export does not
    carry it or it names no full location (a SQL View has none)."""
    body = _body(docs, fqn)
    if body is None:
        return None
    parts = tuple(str(body.get(k) or "") for k in LOCATION_KEYS)
    return parts if all(parts) else None


def same_location(have, want) -> bool:
    """Two (db, schema, table) locations, compared ignoring case, as Databricks names are."""
    return [str(p).casefold() for p in have] == [str(p).casefold() for p in want]


def _secures(doc, fqn, name) -> bool:
    """`doc` is a column_security_rules document with rules, for Table `fqn` or `name`."""
    body = doc.get(CSR_ROOT) if isinstance(doc, dict) else None
    if not isinstance(body, dict) or not body.get("rules"):
        return False
    table = body.get("table") if isinstance(body.get("table"), dict) else {}
    return bool((fqn and table.get("fqn") == fqn) or (name and table.get("name") == name))


def security_problem(docs: list[dict], fqn) -> str:
    """Why moving a table off Table object `fqn` may drop security it carries, or "".
    Column security rules count when the export carries them, matched to the Table by its
    guid or its name; a name another Table shares counts too, so the check fails closed."""
    body = _body(docs, fqn)
    if body is None:
        return (f"ThoughtSpot's Table {fqn} is not in the export, so whether it carries RLS "
                "rules or column security cannot be checked")
    found = []
    if body.get("rls_rules"):
        found.append("RLS rules")
    if any(_secures(doc, fqn, body.get("name")) for doc in docs):
        found.append("column security rules")
    if not found:
        return ""
    return f"the old Table carries {' and '.join(found)} the new Table will not have"
