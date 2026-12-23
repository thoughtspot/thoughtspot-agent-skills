"""A bundle: one Model TML document, its Table TMLs and its Spotter instructions, with the
Model's mergeable parts indexed as items by a stable key (design: "Matching"). Pure
functions, stdlib only.

Keys: `column:{column_id}`, `formula:{id}`, `formula_column:{id}:{column name}`,
`join:{source}->{with}`, `model`, `instructions`. A display name is never part of a
column or formula key, so a renamed column keeps its key.

`Item.props` holds the raw value at every path in `ITEM_PROPERTIES[kind]`, `MISSING` when
the key is absent. Nothing is normalised here; that is the merge's job.

Column and formula items come in `columns[]` order: each formula at its first surfacing
column, and formulas no column surfaces after the last column. Joins, then `model`, then
`instructions` follow. A rebuild from the items in order reproduces `columns[]`.

`Item.raw` is a deep copy: editing it never changes `Bundle.model`. Its shape per kind:

- column: the `columns[]` entry.
- formula: the first surfacing `columns[]` entry (so `name`, `description` and
  `properties.*` are the column's), plus `expr` from the `formulas[]` entry, that whole
  entry under `FORMULA_ENTRY` and a read-time flag under `NAME_FOLLOWS`.
  `split_formula` turns it back into the two entries. A formula no column surfaces reads
  `name`, `description` and `properties` from its `formulas[]` entry.
- formula_column: a second or later `columns[]` entry surfacing the same formula. Its
  props are the column paths; the formula's own props sit on the formula item.
- join: the `joins[]` entry. Its source table is in the key only.
- model: the `model` mapping without `columns`, `formulas` and `model_tables`.
- instructions: `{"text": [...]}`, or `{}` when there are none.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

from ts_cli.semantic_sync.missing import MISSING, is_missing
from ts_cli.semantic_sync.supplies import ITEM_PROPERTIES

# Private keys on a formula item's raw, for split_formula: the whole `formulas[]` entry,
# and whether that entry's name equalled its surfacing column's name when read.
FORMULA_ENTRY = "_formula_entry"
NAME_FOLLOWS = "_formula_name_follows_column"
_PRIVATE_KEYS = (FORMULA_ENTRY, NAME_FOLLOWS)
_UNSURFACED_KEYS = ("name", "description", "properties")
# The item paths a `formulas[]` entry can hold (schema: thoughtspot-model-tml.md
# "formulas[] fields"); every other item path belongs on a `columns[]` entry.
FORMULA_ENTRY_PATHS = ("name", "expr", "properties.column_type")

_MODEL_ITEM_EXCLUDES = ("columns", "formulas", "model_tables")


@dataclass
class Item:
    kind: str
    key: str
    name: str
    props: dict[str, object]
    raw: dict


@dataclass
class Bundle:
    model: dict  # the whole Model TML document: `guid` (when known) and `model`
    tables: list[dict]  # Table TML documents
    instructions: list[str] | None
    items: dict[str, Item]
    guid: str | None
    # every other document an export carries (i.e. a `sql_view`): read for the RLS rules
    # on a Table object a moved table leaves, and whether it is a SQL View (table_objects.py)
    associated: list[dict] = field(default_factory=list)


def get_path(raw: dict, path: str):
    """The value at dotted `path`, or `MISSING` when any step is absent or not a mapping."""
    node = raw
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return MISSING
        node = node[part]
    return node


def set_path(raw: dict, path: str, value) -> None:
    """Set dotted `path` in place, creating parent mappings. Setting `MISSING` deletes the
    key, and any parent mapping that deletion leaves empty; an absent key is a no-op."""
    parts = path.split(".")
    if value is MISSING:
        _delete_path(raw, parts)
        return
    node = raw
    for part in parts[:-1]:
        child = node.get(part)
        if child is None:
            child = node[part] = {}
        elif not isinstance(child, dict):
            raise ValueError(f"cannot set {path!r}: {part!r} holds a {type(child).__name__}")
        node = child
    node[parts[-1]] = value


def _delete_path(node: dict, parts: list[str]) -> None:
    head = parts[0]
    if not isinstance(node, dict) or head not in node:
        return
    if len(parts) == 1:
        del node[head]
        return
    child = node[head]
    _delete_path(child, parts[1:])
    if isinstance(child, dict) and not child:
        del node[head]


def split_formula(raw: dict) -> tuple[dict, dict | None]:
    """A formula item's raw back to its `formulas[]` entry and its first surfacing
    `columns[]` entry (None when no column surfaces it), reversing the read:

    - no column: the entry takes the item's `name`, `expr` and `properties.column_type`,
      the only item paths a `formulas[]` entry can hold. Any other path keeps what the
      entry carried when read; a value there that the entry did not carry raises
      ValueError, as it has no valid place without a column;
    - with a column: the entry takes `expr`; its `name` follows the item's only if it
      equalled the column's name when read; its own `properties.column_type`, when it
      carries one, is kept in step with the item's.
    """
    formula = copy.deepcopy(raw[FORMULA_ENTRY])
    set_path(formula, "expr", get_path(raw, "expr"))
    if "formula_id" not in raw:
        _check_unsurfaced(raw, formula)
        for path in FORMULA_ENTRY_PATHS:
            set_path(formula, path, copy.deepcopy(get_path(raw, path)))
        return formula, None
    if raw.get(NAME_FOLLOWS):
        set_path(formula, "name", get_path(raw, "name"))
    if get_path(formula, "properties.column_type") is not MISSING:
        set_path(formula, "properties.column_type", get_path(raw, "properties.column_type"))
    column = {k: copy.deepcopy(v) for k, v in raw.items()
              if k != "expr" and k not in _PRIVATE_KEYS}
    return formula, column


def _check_unsurfaced(raw: dict, entry: dict) -> None:
    """Raise when an unsurfaced formula's item holds a column-only value its `formulas[]`
    entry did not carry at read time."""
    for path in ITEM_PROPERTIES["formula"]:
        if path in FORMULA_ENTRY_PATHS:
            continue
        value = get_path(raw, path)
        if not is_missing(value) and value != get_path(entry, path):
            fid = entry.get("id") or entry.get("name")
            raise ValueError(f"formula {fid!r} has no surfacing column, so {path!r} "
                             "has nowhere valid to go")


def bundle_from_export(items: list[dict], instructions: list[str] | None = None) -> Bundle:
    """A bundle from `ts tml export --parse` output: the one item whose `type` is `model`,
    plus every `table` item, and every other item's TML as `associated`."""
    models = [it for it in items if it.get("type") == "model"]
    if len(models) != 1:
        found = sorted({str(it.get("type")) for it in items}) or ["nothing"]
        raise ValueError(
            f"expected exactly one model item in the export, found {len(models)} "
            f"(types found: {', '.join(found)})")
    doc = models[0]["tml"]
    tables = [copy.deepcopy(it["tml"]) for it in items if it.get("type") == "table"]
    guid = models[0].get("guid") or doc.get("guid") or None
    bundle = build_bundle(doc, tables, instructions, guid)
    bundle.associated = [copy.deepcopy(it["tml"]) for it in items
                         if it.get("type") not in ("model", "table")
                         and isinstance(it.get("tml"), dict)]
    return bundle


def bundle_from_tml(doc: dict, identity: dict | None = None) -> Bundle:
    """A bundle from a `build-model` Model TML document (no Tables, no instructions).
    `identity` is the build summary's `source_identity`; a formula id it names that the
    document lacks means the two files are from different builds, so it raises."""
    bundle = build_bundle(doc, [], None, doc.get("guid") or None)
    if identity:
        unknown = sorted(fid for fid in (identity.get("formulas") or {})
                         if f"formula:{fid}" not in bundle.items)
        if unknown:
            raise ValueError("source identity names formulas the Model TML does not have: "
                             + ", ".join(unknown))
    return bundle


def build_bundle(doc: dict, tables: list[dict], instructions, guid) -> Bundle:
    """A bundle over a deep copy of Model TML document `doc`, with `tables`, `instructions`
    and `guid` as given. The two `bundle_from_*` readers and the merge's rebuild use it."""
    if not isinstance(doc, dict) or not isinstance(doc.get("model"), dict):
        raise ValueError("not a Model TML document: no 'model' mapping at the root")
    doc = copy.deepcopy(doc)
    model = doc["model"]
    items: dict[str, Item] = {}
    for item in (*_column_and_formula_items(model), *_join_items(model)):
        if item.key in items:
            raise ValueError(f"two Model entries share the key {item.key!r}")
        items[item.key] = item
    model_raw = {k: copy.deepcopy(v) for k, v in model.items() if k not in _MODEL_ITEM_EXCLUDES}
    items["model"] = _item("model", "model", str(model.get("name", "")), model_raw)
    instr_raw = {} if instructions is None else {"text": list(instructions)}
    items["instructions"] = _item("instructions", "instructions", "Spotter instructions",
                                  instr_raw)
    return Bundle(model=doc, tables=tables,
                  instructions=None if instructions is None else list(instructions),
                  items=items, guid=guid)


def _item(kind: str, key: str, name: str, raw: dict) -> Item:
    props = {path: get_path(raw, path) for path in ITEM_PROPERTIES[kind]}
    return Item(kind=kind, key=key, name=name, props=props, raw=raw)


def _formulas_by_id(model: dict) -> dict[str, dict]:
    formulas = {}
    for f in model.get("formulas") or []:
        fid = f.get("id") or f.get("name")
        if fid in formulas:
            raise ValueError(f"two Model entries share the key 'formula:{fid}'")
        formulas[fid] = f
    return formulas


def _formula_item(fid: str, formula: dict, column: dict | None) -> Item:
    if column is not None:
        raw = copy.deepcopy(column)
        raw[NAME_FOLLOWS] = formula.get("name") == column.get("name")
    else:
        raw = {k: copy.deepcopy(formula[k]) for k in _UNSURFACED_KEYS if k in formula}
    if "expr" in formula:
        raw["expr"] = formula["expr"]
    raw[FORMULA_ENTRY] = copy.deepcopy(formula)
    return _item("formula", f"formula:{fid}", str(raw.get("name", fid)), raw)


def _surfacing_item(col: dict, formulas: dict[str, dict], seen: set) -> Item:
    """The item for one formula-backed column: the formula item at its first surfacing
    column, a formula_column item at each later one."""
    fid = col["formula_id"]
    if fid not in formulas:
        raise ValueError(f"column {col.get('name')!r} names formula {fid!r}, "
                         "which the Model does not have")
    if fid not in seen:
        seen.add(fid)
        return _formula_item(fid, formulas[fid], col)
    name = str(col.get("name", ""))
    return _item("formula_column", f"formula_column:{fid}:{name}", name, copy.deepcopy(col))


def _column_and_formula_items(model: dict) -> list[Item]:
    formulas = _formulas_by_id(model)
    seen: set = set()
    items = []
    for col in model.get("columns") or []:
        if "column_id" in col:
            items.append(_item("column", f"column:{col['column_id']}", str(col.get("name", "")),
                               copy.deepcopy(col)))
        elif "formula_id" in col:
            items.append(_surfacing_item(col, formulas, seen))
        else:
            raise ValueError(f"column {col.get('name')!r} has neither column_id nor formula_id")
    items.extend(_formula_item(fid, f, None) for fid, f in formulas.items() if fid not in seen)
    return items


def table_key(table: dict):
    """A `model_tables` entry's key, the source in a join item's key: its `id`, else its
    `alias`, else its `name`."""
    return table.get("id") or table.get("alias") or table.get("name")


def _join_items(model: dict) -> list[Item]:
    items = []
    for table in model.get("model_tables") or []:
        source = table_key(table)
        for join in table.get("joins") or []:
            dest = join.get("with")
            items.append(_item("join", f"join:{source}->{dest}", f"{source} -> {dest}",
                               copy.deepcopy(join)))
    return items
