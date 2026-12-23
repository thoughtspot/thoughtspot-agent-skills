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


def is_sql_view(docs: list[dict], fqn) -> bool:
    """Table object `fqn` is a SQL View, per the export."""
    return any(isinstance(doc, dict) and fqn and doc.get("guid") == fqn
               and isinstance(doc.get("sql_view"), dict) for doc in docs)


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


def moved_why(docs: list[dict], fqn) -> tuple[str, str]:
    """Why the build names another Table object than ThoughtSpot's `fqn` for a table, and
    what `fqn` may carry that the new one will not have (`security_reason`, capitalised)."""
    if is_sql_view(docs, fqn):
        moved = ("the build names another Table object for this table than ThoughtSpot's "
                 "SQL View: a SQL View source gets a new SQL View on each build")
    else:
        parts = location(docs, fqn)
        where = f" ({'.'.join(parts)})" if parts else ""
        moved = (f"the source's build names another Table object for this table than "
                 f"ThoughtSpot's{where}: it may have moved to another db or schema")
    reason = security_reason(docs, fqn)
    return moved, f"{reason[0].upper()}{reason[1:]}"
