"""A Model table's Table object, as ThoughtSpot's export holds it. Pure, stdlib only.

`location`: the `db`, `schema` and `db_table` a Table object reads. The merge compares it
with where the source says the table is (build-model's source_identity `tables`). A build
that kept a Table object at another location is a report error: Step 8A could reuse the
old Table of a moved source table under its name, the build then named the same Table
object as ThoughtSpot, and the merge saw no change at all (PR #804 re-review, item 3).
"""
from __future__ import annotations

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
