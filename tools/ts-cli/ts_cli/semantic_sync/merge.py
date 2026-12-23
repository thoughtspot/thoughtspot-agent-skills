"""Three-way item merge (design: Part 3 "The merge engine", "Master modes"). Pure; stdlib
plus the other semantic_sync modules. The base is the source's proposed bundle from the
last sync, its formula ids already those ThoughtSpot holds, so base items match by key.

1. **Formulas** get their merged ids from `formula_ids.match_formulas` (source identity,
   then the same id, then, only without a base, an equal expression), and the proposed
   document is rewritten to them (`rewrite_formula_ids`) before any comparison.
2. **Items** by key: in proposed and current, resolved per property; current only, kept
   in b/c and removed in a, with a row in every mode when there is no base, and with
   one (ThoughtSpot added it) a row only for mode a's removal; base and current only,
   kept with a "removed from the source" row in b/c and removed in a; base and proposed
   only, a "deleted in ThoughtSpot" row, re-added only in a; proposed only, added, with a
   row in every mode, which needs a decision when there is no base (it may have been
   deleted in ThoughtSpot). A `formula_column` item is ThoughtSpot-only by construction:
   kept verbatim in every mode unless its formula leaves the Model.
3. **Properties** resolve through `resolve.py`, `properties.column_type` first, so the
   rest are judged on the merged column's type; synonyms have their own resolver, and the
   Model's `filters` list resolves as one value compared on its canonical form (`same`),
   with the filter settings only ThoughtSpot has handled by `filters.py`.
   The merged entry starts as ThoughtSpot's and a property is written only when the
   result differs from ThoughtSpot's under `same`, so anything unchanged stays as
   exported. Expressions compare with string literals kept verbatim (`expr.py`). Mode a
   lists (`Row.pending_clear`), and keeps until `confirm_clear`, a value it clears because
   the source does not supply it, and ThoughtSpot's filter settings (`filters.py`). A
   column-only property is never written to a formula no column surfaces; it gets a row
   instead.
4. **Tables** keep their key (`id`, else `alias`, else `name`), so a source table that
   moved to another db or schema under the same name matches ThoughtSpot's table. Its
   Table object (`fqn`) is compared: when the proposed table names one and it differs
   from current's, a `table:{key}` / `fqn` row lists it under "Needs a decision" (review
   blocker: a moved source table was kept silently). No mode takes the new Table by
   default: security lives on the Table object, and the export never shows the old
   Table's column security rules or column-level sharing, so the row keeps current's and
   is a report error until an override decides it, in every mode and for a SQL View too
   (W11; PR #804 re-review 2, item 1). Its `why` reads both Table objects and says what
   take current keeps; for two SQL Views, whether their queries are the same, differ or
   could not be compared (`table_objects.moved_why`; re-review 3). Its origin still
   comes from `resolve.py`. A
   proposed table with no `fqn` names no Table object, so current's stays, with no row.
   When the source says where a table is (the identity's `tables`), a table with no such
   row whose Table object, per the export, reads another location is a report error: the
   build kept the old Table of a moved source (`table_objects.py`).
5. **Needs a decision:** removals, items only on one side when there is no base,
   "deleted in ThoughtSpot" rows, formula `expr` rows (R1), every change to the Model's
   `filters` whatever its origin (rule B), a table's Table object, overwritten
   ThoughtSpot values and pending mode-a clears. Overrides apply after.
6. **Rebuild** (`rebuild.py`) from current; mode a drops a table nothing uses, reported
   as a `table:{key}` item row, which no override can name. A shared display name
   (naming the rows an override can use) or a filter naming no column raises MergeError;
   a `[formula_x]` reference to no formula is a report error.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .bundle import FORMULA_ENTRY_PATHS, Bundle, Item, build_bundle, get_path, set_path, table_key
from .expr import normalise_formula_expr
from .filters import carry_settings, same_settings, settle_filters
from .formula_ids import match_formulas, rewrite_formula_ids
from .missing import FILTERS, MISSING, is_missing, same
from .rebuild import (
    MergeError,
    check_filter_columns,
    dangling_refs,
    find_collision,
    merged_bundle,
    tables_of,
)
from .report import ABSENT, ITEM, PRESENT, Report, Row
from .resolve import MODES, Resolution, resolve_property, resolve_synonyms
from .supplies import ITEM_PROPERTIES, SUPPLIES
from .table_objects import location, moved_why, same_location, security_check

# MergeError and rewrite_formula_ids live in rebuild.py and formula_ids.py; callers import
# them from here.
__all__ = ["MergeError", "merge_bundles", "rewrite_formula_ids"]

PENDING_CLEAR = "mode a clears this after confirmation"
TAKES = ("current", "proposed")
COLUMN_TYPE = "properties.column_type"
SYNONYMS = "properties.synonyms"
TABLE_PREFIX = "table:"
FQN = "fqn"  # a model_tables entry's Table object
_RESOLVERS = {SYNONYMS: resolve_synonyms}
_UNSURFACED_WHY = "no column surfaces this formula, so this property cannot go on it; not written"
_TABLE_WHY = "a: nothing in the merged Model uses this table; removed"


@dataclass
class _Entry:
    kind: str
    key: str
    name: str
    raw: dict | None  # the merged entry; None when it is not in the merged Model
    current: Item | None
    proposed: Item | None
    base: Item | None


@dataclass
class _Ctx:
    mode: str
    supplies: dict[str, frozenset]
    has_base: bool
    confirm_clear: bool
    rows: list[Row] = field(default_factory=list)
    # `table:{key}` -> {"current", "proposed"}: the two Table objects of a table whose
    # `fqn` differs; and table key -> the `fqn` the merge chose for it
    table_sides: dict[str, dict] = field(default_factory=dict)
    # `table:{key}` -> the report error a moved table's row raises until an override
    # decides it: its old Table may carry security the new one will not have
    table_errors: dict[str, str] = field(default_factory=dict)
    fqns: dict[str, object] = field(default_factory=dict)


def _presence(thing) -> str:
    return ABSENT if thing is None else PRESENT


# --- per-item merge ------------------------------------------------------------------------

def _item_row(ctx: _Ctx, entry: _Entry, *, keep: bool, origin: str, why: str,
              needs: bool) -> None:
    if not keep:
        entry.raw = None
    ctx.rows.append(Row(
        entry.key, entry.name, ITEM,
        base=_presence(entry.base) if ctx.has_base else MISSING,
        current=_presence(entry.current), proposed=_presence(entry.proposed),
        result=_presence(entry.raw), origin=origin, why=why, needs_decision=needs))


def _not_in_source(ctx: _Ctx, entry: _Entry) -> None:
    """An item only in current. Without a base it may have been removed from the source or
    added in ThoughtSpot, so it is flagged in every mode (review finding I1); with one it
    was added in ThoughtSpot, which only mode a undoes."""
    keep = ctx.mode != "a"
    if not ctx.has_base:
        why = (f"{ctx.mode}: not in the source; it may have been removed there or added in "
               "ThoughtSpot (no base); kept" if keep else
               "a: not in the source, maybe added in ThoughtSpot (no base); removed")
        _item_row(ctx, entry, keep=keep, origin="unknown origin", why=why, needs=True)
    elif not keep:
        _item_row(ctx, entry, keep=False, origin="thoughtspot",
                  why="a: only in ThoughtSpot; removed", needs=True)


def _from_current(ctx: _Ctx, c: Item, p: Item | None, b: Item | None) -> _Entry:
    entry = _Entry(c.kind, c.key, c.name, copy.deepcopy(c.raw), c, p, b)
    if c.kind == "formula_column":
        return entry
    if p is not None:
        _resolve_item(ctx, entry)
    elif b is not None:
        keep = ctx.mode != "a"
        why = f"{ctx.mode}: removed from the source; " + ("kept" if keep else "removed")
        _item_row(ctx, entry, keep=keep, origin="source", why=why, needs=True)
    else:
        _not_in_source(ctx, entry)
    return entry


def _from_proposed(ctx: _Ctx, p: Item, b: Item | None) -> _Entry:
    """An item only in proposed. Without a base it may be new in the source or deleted in
    ThoughtSpot, so it is added and flagged in every mode (final review I2), the mirror of
    `_not_in_source`; with one it is new in the source, or (in the base) deleted in
    ThoughtSpot, which only mode a undoes."""
    entry = _Entry(p.kind, p.key, p.name, copy.deepcopy(p.raw), None, p, b)
    if b is None and ctx.has_base:
        _item_row(ctx, entry, keep=True, origin="source", why="new in the source; added",
                  needs=False)
    elif b is None:
        why = (f"{ctx.mode}: not in ThoughtSpot; it may be new in the source or deleted "
               "there (no base); added")
        _item_row(ctx, entry, keep=True, origin="unknown origin", why=why, needs=True)
    elif ctx.mode == "a":
        _item_row(ctx, entry, keep=True, origin="thoughtspot",
                  why="a: deleted in ThoughtSpot; re-added from the source", needs=True)
    else:
        _item_row(ctx, entry, keep=False, origin="thoughtspot",
                  why=f"{ctx.mode}: deleted in ThoughtSpot; not re-added", needs=True)
    return entry


def _plan(ctx: _Ctx, proposed: Bundle, current: Bundle, base: Bundle | None) -> dict:
    entries: dict[str, _Entry] = {}
    base_items = base.items if base is not None else {}
    for key, item in current.items.items():
        entries[key] = _from_current(ctx, item, proposed.items.get(key), base_items.get(key))
    for key, item in proposed.items.items():
        if key not in entries:
            entries[key] = _from_proposed(ctx, item, base_items.get(key))
    return entries


def _resolve_item(ctx: _Ctx, entry: _Entry) -> None:
    paths = sorted(ITEM_PROPERTIES[entry.kind], key=lambda p: p != COLUMN_TYPE)
    column_type = None
    for path in paths:
        _resolve_path(ctx, entry, path, column_type)
        if path == COLUMN_TYPE:
            merged = get_path(entry.raw, COLUMN_TYPE)
            column_type = merged.strip() if isinstance(merged, str) and merged.strip() else None


def _as_if_same(value, ref):
    """`ref`'s text when the two are the same expression (`expr.normalise_formula_expr`),
    else `value`: the server re-spaces an expression on import, and that is not a change."""
    norm = normalise_formula_expr(value)
    return ref if norm is not None and norm == normalise_formula_expr(ref) else value


def _resolve(ctx: _Ctx, path: str, supplied: bool, base, current, proposed,
             column_type) -> Resolution:
    if path == "expr":
        base, proposed = _as_if_same(base, current), _as_if_same(proposed, current)
    resolver = _RESOLVERS.get(path, resolve_property)
    return resolver(path, mode=ctx.mode, supplied=supplied, base=base, current=current,
                    proposed=proposed, has_base=ctx.has_base, column_type=column_type)


def _changes(path: str, value, current, column_type) -> bool:
    """Whether the merged value differs from ThoughtSpot's. For `filters` the settings
    only ThoughtSpot holds count too, though the comparison leaves them out."""
    if not same(path, value, current, column_type=column_type):
        return True
    return path == FILTERS and not same_settings(value, current)


def _resolve_path(ctx: _Ctx, entry: _Entry, path: str, column_type) -> None:
    base = entry.base.props[path] if entry.base is not None else MISSING
    current, proposed = entry.current.props[path], entry.proposed.props[path]
    supplied = path in ctx.supplies[entry.kind]
    res = _resolve(ctx, path, supplied, base, current, proposed, column_type)
    pending = False  # mode a keeps ThoughtSpot's filter settings until confirm_clear
    if path == FILTERS and supplied:
        res, pending = settle_filters(res, mode=ctx.mode, confirm_clear=ctx.confirm_clear,
                                      has_base=ctx.has_base, base=base, current=current)
    changes = _changes(path, res.value, current, column_type)
    # a pending clear has origin source (filters.py), so it always gets its row
    if not changes and (not supplied or res.origin == "unchanged"):
        return
    # R1: every expr row; rule B: every filters row that changes the merged list
    needs = path == "expr" or (path == FILTERS and (changes or pending))
    row = Row(entry.key, entry.name, path, base, current, proposed, current, res.origin,
              res.why, needs_decision=needs, pending_clear=pending)
    ctx.rows.append(row)
    if changes:
        _write(ctx, entry, row, res, supplied)


def _write(ctx: _Ctx, entry: _Entry, row: Row, res: Resolution, supplied: bool) -> None:
    path = row.property
    if (entry.kind == "formula" and "formula_id" not in entry.raw
            and path not in FORMULA_ENTRY_PATHS):
        row.why = _UNSURFACED_WHY
        return
    if not supplied and not ctx.confirm_clear:
        row.why, row.needs_decision, row.pending_clear = PENDING_CLEAR, True, True
        return
    set_path(entry.raw, path, copy.deepcopy(res.value))
    row.result = res.value
    row.needs_decision = row.needs_decision or res.overwrote_thoughtspot


# --- a table's Table object ----------------------------------------------------------------

def _table_fqn_rows(ctx: _Ctx, current: Bundle, proposed: Bundle, base: Bundle | None,
                    built_tables: list[dict], locations: dict) -> None:
    """A `table:{key}` / `fqn` row for each current table whose proposed namesake names
    another Table object: the source table moved (another db, schema or table) under the
    same name, the build found another Table for it, or a SQL View source got a new SQL
    View. Every column on the table reads the Table chosen, and security lives on the
    Table object, where the export cannot show all of it. So no mode takes the new Table
    by default: the row keeps current's, needs a decision, and is a report error until an
    override decides it (fail closed, W11). Its origin is resolved as for a property the
    source supplies. Its `why` reads both Table objects: the export's, and the build's
    from `built_tables` (`--proposed-tables`) or, for a table, where the source says it
    is (`locations`).
    It says what take current keeps; for two SQL Views, whether their queries are the
    same, differ or could not be compared (PR #804 re-review 3)."""
    proposed_tables = {table_key(t): t for t in tables_of(proposed)}
    base_tables = {table_key(t): t for t in tables_of(base)}
    for table in tables_of(current):
        key = table_key(table)
        other = proposed_tables.get(key)
        prop = other.get(FQN, MISSING) if other is not None else MISSING
        cur = table.get(FQN, MISSING)
        if is_missing(prop) or same(FQN, cur, prop):
            continue  # the build names no Table object, or the same one
        old = base_tables[key].get(FQN, MISSING) if key in base_tables else MISSING
        res = resolve_property(FQN, mode=ctx.mode, supplied=True, base=old, current=cur,
                               proposed=prop, has_base=ctx.has_base)
        row_key = f"{TABLE_PREFIX}{key}"
        moved, keeps, reason = moved_why([*current.tables, *current.associated], cur,
                                         built_tables, prop, locations.get(key))
        ref = cur if not is_missing(cur) else "{old Table guid}"
        check = security_check(ref)
        why = (f"{moved}. {reason}. {check}. No mode takes the new Table by default: "
               "recreate the old Table's security on the new Table, then override with take "
               f"proposed. {keeps}")
        ctx.table_errors[row_key] = (
            f"{row_key}: the new Table {prop} may lack security the old Table {ref} "
            f"carries. {reason}. {check}. Then decide its fqn row with an override before "
            "importing; the row's why says what take current keeps")
        ctx.rows.append(Row(row_key, str(table.get("name") or key), FQN, old, cur, prop,
                            cur, res.origin, why, needs_decision=True))
        ctx.table_sides[row_key] = {"current": cur, "proposed": prop}
        ctx.fqns[key] = cur


def _location_errors(ctx: _Ctx, current: Bundle, locations: dict | None) -> list[str]:
    """A report error for each table with no `fqn` row whose Table object, per the
    export's Table TML, reads another location than the source's. The merged Model keeps
    that Table, so it would go on reading the old location with nothing in the report."""
    errors = []
    for table in tables_of(current):
        key = table_key(table)
        want = (locations or {}).get(key)
        if not want or f"{TABLE_PREFIX}{key}" in ctx.table_sides:
            continue
        have = location(current.tables, table.get(FQN))
        if have is not None and not same_location(have, want):
            errors.append(
                f"{TABLE_PREFIX}{key}: the merged Model keeps ThoughtSpot's Table "
                f"{table.get(FQN)} at {'.'.join(have)}, but the source reads "
                f"{'.'.join(want)}. The build reused a Table at another location: find or "
                f"create the Table at {'.'.join(want)} (the skill's Step 8), then build "
                "and merge again")
    return errors


# --- overrides -----------------------------------------------------------------------------

def _override_target(override) -> tuple[str, str, str]:
    if not isinstance(override, dict):
        raise MergeError("an override is a mapping with item_key, property and take, "
                         f"not {override!r}")
    key, path, take = override.get("item_key"), override.get("property"), override.get("take")
    if take not in TAKES:
        raise MergeError(f"override for {key!r} {path!r}: take must be 'current' or "
                         f"'proposed', not {take!r}")
    if str(key).startswith(TABLE_PREFIX) and path != FQN:
        raise MergeError(f"override for {key!r}: a table's item row cannot be overridden. "
                         "Mode a drops a table nothing in the merged Model uses: to keep "
                         "one, override the column or join row that removed its last use; "
                         "a table already unused in ThoughtSpot has no such row, so merge "
                         "in mode b or c to keep it")
    return key, path, take


def _override_value(ctx: _Ctx, entry: _Entry, path: str, take: str):
    side = entry.current if take == "current" else entry.proposed
    value = copy.deepcopy(get_path(side.raw, path))
    if path == FILTERS and take == "proposed" and ctx.mode != "a":
        # ruling A: modes b and c keep the filter settings only ThoughtSpot has
        value = carry_settings(value, entry.current.props[path])[0]
    return value


def _apply_overrides(ctx: _Ctx, entries: dict, overrides: list[dict] | None) -> None:
    index = {(row.item_key, row.property): row for row in ctx.rows}
    for override in overrides or []:
        key, path, take = _override_target(override)
        row = index.get((key, path))
        if row is None:
            raise MergeError(f"override for {key!r} {path!r} names no row of the report")
        if key in ctx.table_sides:  # a table's Table object
            value = ctx.table_sides[key][take]
            ctx.fqns[key[len(TABLE_PREFIX):]] = row.result = value
            ctx.table_errors.pop(key, None)
            row.why = f"{row.why}; override: took the {take} value"
            row.needs_decision = False
            continue
        entry = entries[key]
        if path == ITEM:
            side = entry.current if take == "current" else entry.proposed
            entry.raw = None if side is None else copy.deepcopy(side.raw)
            row.result = _presence(entry.raw)
        else:  # a property row exists only for an item on both sides
            value = _override_value(ctx, entry, path, take)
            set_path(entry.raw, path, value)
            row.result = value
        row.why = f"{row.why}; override: took the {take} value"
        row.needs_decision = row.pending_clear = False


def _drop_orphan_formula_columns(ctx: _Ctx, entries: dict) -> None:
    """A formula_column goes with its formula, with the origin of the formula's removal."""
    present = {key.split(":", 1)[1] for key, e in entries.items()
               if e.kind == "formula" and e.raw is not None}
    origins = {row.item_key: row.origin for row in ctx.rows if row.property == ITEM}
    for entry in entries.values():
        fid = entry.raw.get("formula_id") if entry.kind == "formula_column" and entry.raw else None
        if fid is not None and fid not in present:
            origin = origins.get(f"formula:{fid}", "unknown origin")
            _item_row(ctx, entry, keep=False, origin=origin,
                      why="its formula is not in the merged Model; removed", needs=True)


# --- tables mode a dropped (finding I3) ----------------------------------------------------

def _table_rows(ctx: _Ctx, dropped: list[dict], proposed: Bundle,
                base: Bundle | None) -> list[str]:
    """A row per table the rebuild dropped, and their keys for the removals. Neither a
    decision of its own nor overridable. When a column or join row removed the table's
    last use, an override on that row keeps the table; a table already unused in
    ThoughtSpot has no such row, and mode a always drops it."""
    in_base = {table_key(t) for t in tables_of(base)}
    in_proposed = {table_key(t) for t in tables_of(proposed)}
    keys = []
    for table in dropped:
        tkey = table_key(table)
        origin = ("unknown origin" if not ctx.has_base else
                  "source" if tkey in in_base else "thoughtspot")
        keys.append(f"{TABLE_PREFIX}{tkey}")
        ctx.rows.append(Row(
            keys[-1], str(table.get("name") or tkey), ITEM,
            base=(PRESENT if tkey in in_base else ABSENT) if ctx.has_base else MISSING,
            current=PRESENT, proposed=PRESENT if tkey in in_proposed else ABSENT,
            result=ABSENT, origin=origin, why=_TABLE_WHY, needs_decision=False))
    return keys


# --- display-name collisions (M4) ----------------------------------------------------------

def _collision_remedy(rows: list[Row], keys: tuple[str, str]) -> str:
    """The rows of the report an override can use to part two colliding columns."""
    named = [r for r in rows if r.item_key in keys and r.property in (ITEM, "name")]
    items = [f"the item row for {r.item_key} with take "
             f"{'current' if r.current == ABSENT else 'proposed'!r}"
             for r in named if r.property == ITEM]
    if items:
        return f"override {' or '.join(items)} to leave it out"
    if named:
        return "override " + " or ".join(f"the name row for {r.item_key}" for r in named)
    return ("the report has no item or name row for either; rename one of them in the "
            "source or in ThoughtSpot")


def _check_collisions(ctx: _Ctx, merged: Bundle) -> None:
    hit = find_collision(merged)
    if hit is not None:
        name, first, second = hit
        raise MergeError(f"two columns share the display name {name!r}: {first} and "
                         f"{second}; {_collision_remedy(ctx.rows, (first, second))}")


# --- entry point ---------------------------------------------------------------------------

def _check_args(mode: str, source: str) -> None:
    if mode not in MODES:
        raise MergeError(f"unknown master mode {mode!r}; expected one of {', '.join(MODES)}")
    if source not in SUPPLIES:
        raise MergeError(f"unknown source {source!r}; accepted: {', '.join(sorted(SUPPLIES))}")


def merge_bundles(*, proposed: Bundle, current: Bundle, base: Bundle | None, mode: str,
                  source: str, identity: dict | None = None,
                  base_identity: dict | None = None, overrides: list[dict] | None = None,
                  confirm_clear: bool = False,
                  proposed_tables: list[dict] | None = None) -> tuple[Bundle, Report, dict]:
    """Merge `proposed` into `current` under master `mode` (see the module docstring).
    `proposed_tables`: TML documents of Table objects the build names that the export
    lacks (Step 5T's new SQL View), read only to describe a `fqn` row.
    Returns the merged bundle, the report, and the merged identity map
    `{source_name: formula_id}` for every proposed formula `identity` names, which the
    last-sync store saves. Raises MergeError on invalid input, an override naming no row,
    a display-name collision, or a filter naming no column."""
    _check_args(mode, source)
    ids = match_formulas(proposed, current, base, identity, base_identity)
    id_map = {pid: fid for pid, fid in ids.items() if pid != fid}
    proposed = build_bundle(rewrite_formula_ids(proposed.model, id_map), proposed.tables,
                            proposed.instructions, proposed.guid)
    ctx = _Ctx(mode, SUPPLIES[source], base is not None, confirm_clear)
    entries = _plan(ctx, proposed, current, base)
    locations = (identity or {}).get("tables") or {}
    _table_fqn_rows(ctx, current, proposed, base, proposed_tables or [], locations)
    _apply_overrides(ctx, entries, overrides)
    _drop_orphan_formula_columns(ctx, entries)
    merged, dropped = merged_bundle(entries, current, proposed, base, mode, ctx.fqns)
    _check_collisions(ctx, merged)
    check_filter_columns(merged)
    removals = [key for key in current.items if entries[key].raw is None]
    removals += _table_rows(ctx, dropped, proposed, base)
    errors = _location_errors(ctx, current, locations)
    errors += list(ctx.table_errors.values())
    report = Report(mode, ctx.has_base, ctx.rows, removals=removals,
                    errors=errors + dangling_refs(merged))
    names = (identity or {}).get("formulas") or {}
    return merged, report, {name: ids[pid] for pid, name in names.items() if pid in ids}
