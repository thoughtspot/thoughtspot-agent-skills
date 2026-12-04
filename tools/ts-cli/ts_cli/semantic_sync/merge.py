"""Three-way item merge (design: Part 3 "The merge engine", "Master modes"). Pure; stdlib
plus `ts_cli.snowflake_ops.normalise_expr`. The base is the source's proposed bundle from
the last sync, its formula ids already those ThoughtSpot holds, so base items match by key.

1. **Formulas** match by source identity (`identity["formulas"]`: proposed id -> source
   name; `base_identity`: source name -> ThoughtSpot's id), then the same id, then
   `normalise_expr` equality with an unclaimed current formula. A match keeps ThoughtSpot's
   id; a new formula keeps its own, or a fresh one when that id is taken. Proposed ids and
   `[formula_x]` references are rewritten (`rewrite_formula_ids`) before any comparison.
2. **Items** by key: in proposed and current, resolved per property; current only (not in
   the base, or no base), kept in b/c and removed in a; base and current only, kept with a
   "removed from the source" row in b/c and removed in a; base and proposed only, a
   "deleted in ThoughtSpot" row, re-added only in a; proposed only, added. A
   `formula_column` item is ThoughtSpot-only by construction: kept verbatim in every mode
   unless its formula leaves the Model.
3. **Properties** resolve through `resolve.py`, `properties.column_type` first, so the
   rest are judged on the merged column's type. The merged entry starts as ThoughtSpot's and
   a property is written only when the result differs from ThoughtSpot's under `same`, so
   anything unchanged stays as exported. Mode a lists, and keeps until `confirm_clear`, a
   value it clears because the source does not supply it. A column-only property is never
   written to a formula no column surfaces; it gets a row instead.
4. **Needs a decision:** removals, "deleted in ThoughtSpot" rows, formula `expr` rows (R1),
   overwritten ThoughtSpot values and pending mode-a clears. Overrides apply after.
5. **Rebuild** from current: guid, Tables and Model keys outside the items kept; a proposed
   table new to the Model is added (one in the base only in mode a). A shared display name
   raises MergeError; a `[formula_x]` reference to no formula is a report error.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from ts_cli.snowflake_ops import normalise_expr

# _build and _FORMULA_ENTRY_PATHS are bundle.py's own rules (how a bundle is indexed, and
# which item paths a formulas[] entry can hold); importing them keeps one copy.
from .bundle import _FORMULA_ENTRY_PATHS, Bundle, Item, _build, get_path, set_path, split_formula
from .missing import MISSING, is_missing, same
from .report import ABSENT, ITEM, PRESENT, Report, Row
from .resolve import MODES, Resolution, resolve_property, resolve_synonyms
from .supplies import ITEM_PROPERTIES, SUPPLIES

PENDING_CLEAR = "mode a clears this after confirmation"
TAKES = ("current", "proposed")
COLUMN_TYPE = "properties.column_type"
SYNONYMS = "properties.synonyms"
_REF = re.compile(r"\[([^\]]+)\]")
_FORMULA_REF = re.compile(r"\[(formula_[^\]]+)\]")
_UNSURFACED_WHY = "no column surfaces this formula, so this property cannot go on it; not written"


class MergeError(ValueError):
    """The merge's inputs are invalid, or its result is a Model ThoughtSpot would reject."""


# --- formula ids --------------------------------------------------------------------------

def _rewrite_refs(text, id_map: dict[str, str]):
    if not isinstance(text, str) or not id_map:
        return text
    return _REF.sub(lambda m: f"[{id_map.get(m.group(1), m.group(1))}]", text)


def _rewrite_formula_entries(model: dict, id_map: dict[str, str]) -> None:
    for formula in model.get("formulas") or []:
        fid = formula.get("id") or formula.get("name")  # bundle.py's formula key
        if fid in id_map:
            formula["id"] = id_map[fid]
        if "expr" in formula:
            formula["expr"] = _rewrite_refs(formula["expr"], id_map)


def _rewrite_columns_and_joins(model: dict, id_map: dict[str, str]) -> None:
    for column in model.get("columns") or []:
        if column.get("formula_id") in id_map:
            column["formula_id"] = id_map[column["formula_id"]]
    for table in model.get("model_tables") or []:
        for join in table.get("joins") or []:
            if "on" in join:
                join["on"] = _rewrite_refs(join["on"], id_map)


def rewrite_formula_ids(model_tml: dict, id_map: dict[str, str]) -> dict:
    """A copy of a Model TML document with each formula id in `id_map` replaced in
    `formulas[].id`, `columns[].formula_id`, and every `[id]` reference in `formulas[].expr`
    and join `on` conditions. Every replacement happens at once, so swapping two ids is
    safe. The input is not changed."""
    doc = copy.deepcopy(model_tml)
    model = doc.get("model")
    if isinstance(model, dict) and id_map:
        _rewrite_formula_entries(model, id_map)
        _rewrite_columns_and_joins(model, id_map)
    return doc


def _formula_ids(bundle: Bundle | None) -> list[str]:
    if bundle is None:
        return []
    return [key.split(":", 1)[1] for key, item in bundle.items.items() if item.kind == "formula"]


def _norm_expr(value):
    return normalise_expr(value) if isinstance(value, str) and value.strip() else None


def _claim(claims: dict[str, str], pid: str, target, targets: set) -> None:
    if pid not in claims and target in targets and target not in claims.values():
        claims[pid] = target


def _match_by_expr(claims: dict[str, str], pids: list[str], proposed: Bundle,
                   current: Bundle) -> None:
    for pid in pids:
        if pid in claims:
            continue
        # references to formulas already matched read as ThoughtSpot's ids
        expr = _norm_expr(_rewrite_refs(proposed.items[f"formula:{pid}"].props["expr"], claims))
        if expr is None:
            continue
        for cid in _formula_ids(current):
            if (cid not in claims.values()
                    and _norm_expr(current.items[f"formula:{cid}"].props["expr"]) == expr):
                claims[pid] = cid
                break


def _fresh_id(pid: str, used: set) -> str:
    n = 2
    while f"{pid}_{n}" in used:
        n += 1
    return f"{pid}_{n}"


def _match_formulas(proposed: Bundle, current: Bundle, base: Bundle | None,
                    identity: dict | None, base_identity: dict | None) -> dict[str, str]:
    """Every proposed formula id -> its id in the merged Model."""
    pids = _formula_ids(proposed)
    known = set(_formula_ids(current)) | set(_formula_ids(base))
    names = (identity or {}).get("formulas") or {}
    stored = base_identity or {}
    claims: dict[str, str] = {}
    for pid in pids:
        _claim(claims, pid, stored.get(names.get(pid)), known)
    for pid in pids:
        _claim(claims, pid, pid, known)
    _match_by_expr(claims, pids, proposed, current)
    taken = set(claims.values())
    used = known | set(pids) | taken
    for pid in pids:
        if pid not in claims:
            claims[pid] = pid if pid not in taken else _fresh_id(pid, used)
            taken.add(claims[pid])
            used.add(claims[pid])
    return claims


# --- per-item merge ------------------------------------------------------------------------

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


def _presence(thing) -> str:
    return ABSENT if thing is None else PRESENT


def _item_row(ctx: _Ctx, entry: _Entry, *, keep: bool, origin: str, why: str,
              needs: bool) -> None:
    if not keep:
        entry.raw = None
    ctx.rows.append(Row(
        entry.key, entry.name, ITEM,
        base=_presence(entry.base) if ctx.has_base else MISSING,
        current=_presence(entry.current), proposed=_presence(entry.proposed),
        result=_presence(entry.raw), origin=origin, why=why, needs_decision=needs))


def _from_current(ctx: _Ctx, c: Item, p: Item | None, b: Item | None) -> _Entry:
    entry = _Entry(c.kind, c.key, c.name, copy.deepcopy(c.raw), c, p, b)
    keep = ctx.mode != "a"
    if c.kind == "formula_column":
        return entry
    if p is not None:
        _resolve_item(ctx, entry)
    elif b is not None:
        why = f"{ctx.mode}: removed from the source; " + ("kept" if keep else "removed")
        _item_row(ctx, entry, keep=keep, origin="source", why=why, needs=True)
    elif not keep:
        origin = "thoughtspot" if ctx.has_base else "unknown origin"
        why = ("a: only in ThoughtSpot; removed" if ctx.has_base else
               "a: not in the source, maybe added in ThoughtSpot (no base); removed")
        _item_row(ctx, entry, keep=False, origin=origin, why=why, needs=True)
    return entry


def _from_proposed(ctx: _Ctx, p: Item, b: Item | None) -> _Entry:
    entry = _Entry(p.kind, p.key, p.name, copy.deepcopy(p.raw), None, p, b)
    if b is None:
        origin = "source" if ctx.has_base else "unknown origin"
        why = ("new in the source; added" if ctx.has_base else
               "not in ThoughtSpot, maybe deleted there (no base); added")
        _item_row(ctx, entry, keep=True, origin=origin, why=why, needs=False)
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
    """`ref`'s text when `normalise_expr` finds the two equal, else `value`: the server
    re-spaces an expression on import, and that is not a change."""
    norm = _norm_expr(value)
    return ref if norm is not None and norm == _norm_expr(ref) else value


def _resolve(ctx: _Ctx, path: str, supplied: bool, base, current, proposed,
             column_type) -> Resolution:
    if path == "expr":
        base, proposed = _as_if_same(base, current), _as_if_same(proposed, current)
    resolver = resolve_synonyms if path == SYNONYMS else resolve_property
    return resolver(path, mode=ctx.mode, supplied=supplied, base=base, current=current,
                    proposed=proposed, has_base=ctx.has_base, column_type=column_type)


def _resolve_path(ctx: _Ctx, entry: _Entry, path: str, column_type) -> None:
    base = entry.base.props[path] if entry.base is not None else MISSING
    current, proposed = entry.current.props[path], entry.proposed.props[path]
    supplied = path in ctx.supplies[entry.kind]
    res = _resolve(ctx, path, supplied, base, current, proposed, column_type)
    changes = not same(path, res.value, current, column_type=column_type)
    if not changes and (not supplied or res.origin == "unchanged"):
        return
    row = Row(entry.key, entry.name, path, base, current, proposed, current, res.origin,
              res.why, needs_decision=path == "expr")
    ctx.rows.append(row)
    if changes:
        _write(ctx, entry, row, res, supplied)


def _write(ctx: _Ctx, entry: _Entry, row: Row, res: Resolution, supplied: bool) -> None:
    path = row.property
    if (entry.kind == "formula" and "formula_id" not in entry.raw
            and path not in _FORMULA_ENTRY_PATHS):
        row.why = _UNSURFACED_WHY
        return
    if not supplied and not ctx.confirm_clear:
        row.why, row.needs_decision = PENDING_CLEAR, True
        return
    set_path(entry.raw, path, copy.deepcopy(res.value))
    row.result = res.value
    row.needs_decision = row.needs_decision or res.overwrote_thoughtspot


# --- overrides -----------------------------------------------------------------------------

def _override_target(override) -> tuple[str, str, str]:
    if not isinstance(override, dict):
        raise MergeError("an override is a mapping with item_key, property and take, "
                         f"not {override!r}")
    key, path, take = override.get("item_key"), override.get("property"), override.get("take")
    if take not in TAKES:
        raise MergeError(f"override for {key!r} {path!r}: take must be 'current' or "
                         f"'proposed', not {take!r}")
    return key, path, take


def _apply_overrides(ctx: _Ctx, entries: dict, overrides: list[dict] | None) -> None:
    index = {(row.item_key, row.property): row for row in ctx.rows}
    for override in overrides or []:
        key, path, take = _override_target(override)
        row = index.get((key, path))
        if row is None:
            raise MergeError(f"override for {key!r} {path!r} names no row of the report")
        entry = entries[key]
        side = entry.current if take == "current" else entry.proposed
        if path == ITEM:
            entry.raw = None if side is None else copy.deepcopy(side.raw)
            row.result = _presence(entry.raw)
        else:  # a property row exists only for an item on both sides
            value = copy.deepcopy(get_path(side.raw, path))
            set_path(entry.raw, path, value)
            row.result = value
        row.why = f"{row.why}; override: took the {take} value"
        row.needs_decision = False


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


# --- rebuild and checks ----------------------------------------------------------------------

def _table_key(table: dict):
    return table.get("id") or table.get("alias") or table.get("name")  # bundle.py's join key


def _collect(entries: dict) -> tuple[list, list, dict]:
    columns, formulas, joins = [], [], {}
    for key, entry in entries.items():
        if entry.raw is None:
            continue
        if entry.kind in ("column", "formula_column"):
            columns.append(entry.raw)
        elif entry.kind == "formula":
            formula, column = split_formula(entry.raw)
            formulas.append(formula)
            if column is not None:
                columns.append(column)
        elif entry.kind == "join":
            source = key[len("join:"):].partition("->")[0]
            joins.setdefault(source, []).append(entry.raw)
    return columns, formulas, joins


def _tables_of(bundle: Bundle | None) -> list[dict]:
    return (bundle.model["model"].get("model_tables") or []) if bundle is not None else []


def _model_tables(ctx: _Ctx, current: Bundle, proposed: Bundle, base: Bundle | None,
                  joins: dict) -> list[dict]:
    """Current's tables, then proposed tables new to the Model (one in the base was
    deleted in ThoughtSpot, so only mode a re-adds it), each with its merged joins."""
    tables = copy.deepcopy(_tables_of(current))
    have = {_table_key(t) for t in tables}
    in_base = {_table_key(t) for t in _tables_of(base)}
    for table in _tables_of(proposed):
        key = _table_key(table)
        if key not in have and (ctx.mode == "a" or key not in in_base):
            tables.append({k: copy.deepcopy(v) for k, v in table.items() if k != "joins"})
            have.add(key)
    _attach_joins(tables, joins)
    return tables


def _attach_joins(tables: list[dict], joins: dict) -> None:
    for table in tables:
        merged = joins.pop(_table_key(table), None)
        if merged:
            table["joins"] = merged
        else:
            table.pop("joins", None)
    if joins:
        raise MergeError(f"joins from tables the merged Model does not have: {sorted(joins)}")


def _assemble_model(current_model: dict, model_raw: dict, parts: dict) -> dict:
    """Current's key order; the merged model item, then the rebuilt parts."""
    out = {}
    for key in current_model:
        if key in parts:
            out[key] = parts[key]
        elif key in model_raw:
            out[key] = model_raw[key]
    for key, value in model_raw.items():
        out.setdefault(key, value)
    for key, value in parts.items():
        if value:
            out.setdefault(key, value)
    return out


def _instructions(current: Bundle, raw: dict):
    if "text" in raw:
        return list(raw["text"])
    return None if current.instructions is None else []


def _merged_bundle(ctx: _Ctx, current: Bundle, proposed: Bundle, base: Bundle | None,
                   entries: dict) -> Bundle:
    try:
        columns, formulas, joins = _collect(entries)
        parts = {"columns": columns, "formulas": formulas,
                 "model_tables": _model_tables(ctx, current, proposed, base, joins)}
        doc = {k: copy.deepcopy(v) for k, v in current.model.items() if k != "model"}
        if current.guid and "guid" not in doc:
            doc = {"guid": current.guid, **doc}
        doc["model"] = _assemble_model(current.model["model"], entries["model"].raw, parts)
        return _build(doc, copy.deepcopy(current.tables),
                      _instructions(current, entries["instructions"].raw), current.guid)
    except MergeError:
        raise
    except ValueError as err:
        raise MergeError(f"the merged Model is not valid: {err}") from err


def _is_column(item: Item) -> bool:
    return item.kind in ("column", "formula_column") or (
        item.kind == "formula" and "formula_id" in item.raw)


def _check_collisions(bundle: Bundle) -> None:
    seen: dict[str, str] = {}
    for item in bundle.items.values():
        name = item.props.get("name") if _is_column(item) else MISSING
        if is_missing(name):
            continue
        folded = str(name).strip().casefold()  # ThoughtSpot names are case-insensitive
        if folded in seen:
            raise MergeError(
                f"two columns share the display name {name!r}: {seen[folded]} and "
                f"{item.key}; override the name row that renamed one of them")
        seen[folded] = item.key


def _dangling_refs(bundle: Bundle) -> list[str]:
    ids = set(_formula_ids(bundle))
    errors = []
    for item in bundle.items.values():
        expr = item.props.get("expr") if item.kind == "formula" else None
        refs = _FORMULA_REF.findall(expr) if isinstance(expr, str) else []
        errors += [f"formula {item.name!r} references [{ref}], which the merged Model "
                   "does not have" for ref in dict.fromkeys(refs) if ref not in ids]
    return errors


def _check_args(mode: str, source: str) -> None:
    if mode not in MODES:
        raise MergeError(f"unknown master mode {mode!r}; expected one of {', '.join(MODES)}")
    if source not in SUPPLIES:
        raise MergeError(f"unknown source {source!r}; accepted: {', '.join(sorted(SUPPLIES))}")


def merge_bundles(*, proposed: Bundle, current: Bundle, base: Bundle | None, mode: str,
                  source: str, identity: dict | None = None,
                  base_identity: dict | None = None, overrides: list[dict] | None = None,
                  confirm_clear: bool = False) -> tuple[Bundle, Report, dict]:
    """Merge `proposed` into `current` under master `mode` (see the module docstring).
    Returns the merged bundle, the report, and the merged identity map
    `{source_name: formula_id}` for every proposed formula `identity` names, which the
    last-sync store saves. Raises MergeError on invalid input, an override naming no row,
    or a display-name collision."""
    _check_args(mode, source)
    ids = _match_formulas(proposed, current, base, identity, base_identity)
    id_map = {pid: fid for pid, fid in ids.items() if pid != fid}
    proposed = _build(rewrite_formula_ids(proposed.model, id_map), proposed.tables,
                      proposed.instructions, proposed.guid)
    ctx = _Ctx(mode, SUPPLIES[source], base is not None, confirm_clear)
    entries = _plan(ctx, proposed, current, base)
    _apply_overrides(ctx, entries, overrides)
    _drop_orphan_formula_columns(ctx, entries)
    merged = _merged_bundle(ctx, current, proposed, base, entries)
    _check_collisions(merged)
    report = Report(mode, ctx.has_base, ctx.rows,
                    removals=[key for key in current.items if entries[key].raw is None],
                    errors=_dangling_refs(merged))
    names = (identity or {}).get("formulas") or {}
    return merged, report, {name: ids[pid] for pid, name in names.items() if pid in ids}
