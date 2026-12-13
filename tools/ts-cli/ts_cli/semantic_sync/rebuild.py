"""The merged Model rebuilt from the merge's entries, and the checks on the result (design:
Part 3 "The merge engine"). Pure functions, stdlib plus `tml_join_graph.on_clause_tables`.

The rebuild starts from current: the document root, the Tables and every Model key outside
the items are ThoughtSpot's, and the merged items fill `columns`, `formulas` and each
table's `joins`. A current table keeps its `fqn` (its Table object) unless the merge chose
another one for it (`fqns`, merge.py's table identity rows). A proposed table new to the
Model is added; one in the base was deleted in ThoughtSpot, so only mode a re-adds it. In
mode a a current table that nothing in the merged Model uses (no column, no join, no
`[TABLE::col]` in a formula) is dropped, and the merge reports it (review finding I3).

The checks: a display name two columns share, or a filter naming no column, raises
MergeError; a `[formula_x]` reference to no formula is returned as a report error.
"""
from __future__ import annotations

import copy
import re

from ts_cli.tml_join_graph import on_clause_tables

from .bundle import Bundle, Item, build_bundle, split_formula, table_key
from .formula_ids import formula_ids
from .missing import FILTERS, MISSING, is_missing

_FORMULA_REF = re.compile(r"\[(formula_[^\]]+)\]")


class MergeError(ValueError):
    """The merge's inputs are invalid, or its result is a Model ThoughtSpot would reject."""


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


def tables_of(bundle: Bundle | None) -> list[dict]:
    """A bundle's `model_tables` entries (none for no bundle)."""
    return (bundle.model["model"].get("model_tables") or []) if bundle is not None else []


def _model_tables(mode: str, current: Bundle, proposed: Bundle, base: Bundle | None,
                  joins: dict, fqns: dict) -> tuple[list[dict], set]:
    """Current's tables, each on the Table object `fqns` chose for it (its own `fqn`
    otherwise), then proposed tables new to the Model, each with its merged joins; and
    the keys of the tables that came from current."""
    tables = copy.deepcopy(tables_of(current))
    for table in tables:
        if table_key(table) in fqns:
            _set_fqn(table, fqns[table_key(table)])
    have = {table_key(t) for t in tables}
    from_current = set(have)
    in_base = {table_key(t) for t in tables_of(base)}
    for table in tables_of(proposed):
        key = table_key(table)
        if key not in have and (mode == "a" or key not in in_base):
            tables.append({k: copy.deepcopy(v) for k, v in table.items() if k != "joins"})
            have.add(key)
    _attach_joins(tables, joins)
    return tables, from_current


def _set_fqn(table: dict, fqn) -> None:
    if is_missing(fqn):
        table.pop("fqn", None)
    else:
        table["fqn"] = copy.deepcopy(fqn)


def _attach_joins(tables: list[dict], joins: dict) -> None:
    for table in tables:
        merged = joins.pop(table_key(table), None)
        if merged:
            table["joins"] = merged
        else:
            table.pop("joins", None)
    if joins:
        raise MergeError(f"joins from tables the merged Model does not have: {sorted(joins)}")


def _used_tables(columns: list, formulas: list, tables: list) -> set[str]:
    """Every table name the Model refers to, casefolded: `column_id` prefixes,
    `[TABLE::col]` in formulas and join conditions, and both ends of every join."""
    used = set()
    for column in columns:
        prefix, sep, _ = str(column.get("column_id") or "").partition("::")
        if sep:
            used.add(prefix)
    for formula in formulas:
        used.update(on_clause_tables(str(formula.get("expr") or "")))
    for table in tables:
        for join in table.get("joins") or []:
            used.update((str(table_key(table)), str(join.get("with"))))
            used.update(on_clause_tables(str(join.get("on") or "")))
    return {name.casefold() for name in used}


def _is_unused(table: dict, used: set[str]) -> bool:
    names = (table.get(k) for k in ("id", "alias", "name"))
    return not any(str(name).casefold() in used for name in names if name)


def _drop_unused(tables: list[dict], from_current: set, columns: list,
                 formulas: list) -> list[dict]:
    """Remove from `tables` each table from current that nothing uses; return those."""
    used = _used_tables(columns, formulas, tables)
    dropped = [t for t in tables if table_key(t) in from_current and _is_unused(t, used)]
    tables[:] = [t for t in tables if all(t is not d for d in dropped)]
    return dropped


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


def merged_bundle(entries: dict, current: Bundle, proposed: Bundle, base: Bundle | None,
                  mode: str, fqns: dict | None = None) -> tuple[Bundle, list[dict]]:
    """The merged bundle built from `entries` (key -> the merge's entry: `kind`, and `raw`,
    the merged entry or None), and the current tables mode a dropped as unused. `fqns`
    maps a current table's key to the `fqn` the merge chose for it (MISSING removes it)."""
    try:
        columns, formulas, joins = _collect(entries)
        tables, from_current = _model_tables(mode, current, proposed, base, joins,
                                             fqns or {})
        dropped = _drop_unused(tables, from_current, columns, formulas) if mode == "a" else []
        parts = {"columns": columns, "formulas": formulas, "model_tables": tables}
        doc = {k: copy.deepcopy(v) for k, v in current.model.items() if k != "model"}
        if current.guid and "guid" not in doc:
            doc = {"guid": current.guid, **doc}
        doc["model"] = _assemble_model(current.model["model"], entries["model"].raw, parts)
        bundle = build_bundle(doc, copy.deepcopy(current.tables),
                              _instructions(current, entries["instructions"].raw),
                              current.guid)
        return bundle, dropped
    except MergeError:
        raise
    except ValueError as err:
        raise MergeError(f"the merged Model is not valid: {err}") from err


def _is_column(item: Item) -> bool:
    return item.kind in ("column", "formula_column") or (
        item.kind == "formula" and "formula_id" in item.raw)


def find_collision(bundle: Bundle) -> tuple[str, str, str] | None:
    """The first display name two columns of the merged Model share, as (name, the first
    column's item key, the second's), or None. The merge raises on it, naming the rows
    an override can use."""
    seen: dict[str, str] = {}
    for item in bundle.items.values():
        name = item.props.get("name") if _is_column(item) else MISSING
        if is_missing(name):
            continue
        folded = str(name).strip().casefold()  # ThoughtSpot names are case-insensitive
        if folded in seen:
            return str(name), seen[folded], item.key
        seen[folded] = item.key
    return None


def check_filter_columns(bundle: Bundle) -> None:
    """Raise when a Model filter names a column the merged Model does not have (review
    finding C1): the filter list and the column's name resolve separately, so a rename on
    one side only leaves the filter pointing at nothing."""
    model = bundle.model["model"]
    names = {str(c.get("name", "")).strip().casefold() for c in model.get("columns") or []}
    for entry in model.get(FILTERS) or []:
        columns = entry.get("column") if isinstance(entry, dict) else None
        for name in columns if isinstance(columns, list) else [columns]:
            if is_missing(name) or str(name).strip().casefold() not in names:
                raise MergeError(
                    f"the Model filter on {name!r} names no column of the merged Model; "
                    "override the model's filters row, or the row that renamed or "
                    "removed that column")


def dangling_refs(bundle: Bundle) -> list[str]:
    """One message per `[formula_x]` reference to a formula the merged Model lacks."""
    ids = set(formula_ids(bundle))
    errors = []
    for item in bundle.items.values():
        expr = item.props.get("expr") if item.kind == "formula" else None
        refs = _FORMULA_REF.findall(expr) if isinstance(expr, str) else []
        errors += [f"formula {item.name!r} references [{ref}], which the merged Model "
                   "does not have" for ref in dict.fromkeys(refs) if ref not in ids]
    return errors
