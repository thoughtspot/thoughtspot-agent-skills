"""Pure helpers behind ``ts tableau build-model`` (BL-069 follow-up).

Extracted from the ~440-line ``build_model_cmd`` so each piece is unit-testable
in isolation. Pure functions, no I/O — subprocess calls and stderr echoes stay
in ``ts_cli/commands/tableau.py``.
"""
from __future__ import annotations

import re

from ts_cli.model_builder import (
    add_formula_prefix,
    build_col_table_map,
    build_column_lookup,
    fix_bare_refs,
    fix_double_aggregation,
)
from ts_cli.tml_common import extract_imported_guid  # noqa: F401 — moved (BL-063 PR 5)
from ts_cli.tableau.naming import (  # noqa: F401 — moved (SCAL-339750), re-exported
    disambiguate_sql_view_names,
)

_CSQ_SUFFIX = re.compile(r"\s*\(Custom SQL Query\d*\)\s*$")
_CSQ_IN_REF = re.compile(r"\[([^\]]+?)\s+\(\s*Custom SQL Query\d*\)\]")


def fix_sqlproxy_scoping(
    scoped_columns: dict[str, str],
    existing_tml: dict,
) -> tuple[dict[str, str], str]:
    """Remap ``sqlproxy`` table scopes to actual model tables.

    Published-datasource TWBs scope columns to the ``sqlproxy`` pseudo-table.
    When merging into an existing model, derive the real column→table map from
    the model's ``column_id`` entries (``TABLE::COLUMN``).

    Returns ``(fixed_scoped, message)`` — message is "" when nothing needed
    fixing, otherwise a human-readable summary for the caller to echo.
    """
    if not any(t == "sqlproxy" for t in scoped_columns.values()):
        return scoped_columns, ""

    model_tables = existing_tml["model"].get("model_tables", [])
    if len(model_tables) == 1:
        return _force_single_table(scoped_columns, existing_tml)
    return _remap_multi_table(scoped_columns, existing_tml)


def _force_single_table(
    scoped_columns: dict[str, str],
    existing_tml: dict,
) -> tuple[dict[str, str], str]:
    """Single-table model: force ALL columns to the one table."""
    single_table = existing_tml["model"]["model_tables"][0]["name"]
    fixed_scoped: dict[str, str] = {}
    for col_key in scoped_columns:
        base = _CSQ_SUFFIX.sub("", col_key)
        fixed_scoped[col_key] = single_table
        if base != col_key:
            fixed_scoped[base] = single_table
    for col in existing_tml["model"]["columns"]:
        cid = col.get("column_id", "")
        if "::" in cid:
            _, cname = cid.split("::", 1)
            if cname not in {k.upper() for k in fixed_scoped}:
                fixed_scoped[cname] = single_table
    return fixed_scoped, f"Single-table model: forced all columns → {single_table}"


def _remap_multi_table(
    scoped_columns: dict[str, str],
    existing_tml: dict,
) -> tuple[dict[str, str], str]:
    """Multi-table model: remap sqlproxy scopes via ``column_id`` lookup."""
    col_to_table: dict[str, str] = {}
    for col in existing_tml["model"]["columns"]:
        col_id = col.get("column_id", "")
        if "::" in col_id:
            tbl, cname = col_id.split("::", 1)
            col_to_table[cname.upper()] = tbl
    fixed_scoped = {}
    for col_key, tbl in scoped_columns.items():
        base = _CSQ_SUFFIX.sub("", col_key)
        lookup = base.upper()
        actual_tbl = col_to_table.get(lookup, tbl) if tbl == "sqlproxy" else tbl
        fixed_scoped[col_key] = actual_tbl
        if base != col_key and lookup in col_to_table and base not in fixed_scoped:
            fixed_scoped[base] = col_to_table[lookup]
    for cname, tbl in col_to_table.items():
        if cname not in {k.upper() for k in fixed_scoped}:
            fixed_scoped[cname] = tbl
    remapped = sum(
        1 for k in fixed_scoped
        if k in scoped_columns and fixed_scoped[k] != scoped_columns[k]
    )
    return fixed_scoped, f"Remapped {remapped}/{len(scoped_columns)} sqlproxy columns"


_TARGET_KEYS = frozenset({"name", "db_table"})


def _is_table_target(value) -> bool:
    """A table-name-map target: a non-empty name, or {"name"?, "db_table"?} strings."""
    if isinstance(value, str):
        return bool(value)
    return (isinstance(value, dict) and bool(value) and set(value) <= _TARGET_KEYS
            and all(isinstance(v, str) and v for v in value.values()))


def _table_target(value) -> dict:
    """Normalise a target to {"name", "db_table"}; db_table None keeps the parsed one."""
    if isinstance(value, str):
        return {"name": value, "db_table": value}
    return {"name": value.get("name") or value["db_table"], "db_table": value.get("db_table")}


def _refuse_qualified_db_table(where: str, value) -> None:
    """A target's ``db_table`` is a bare table name. The Table TML takes its
    database and schema from ``--database``/``--schema``, so a dotted
    ``SCHEMA.TABLE`` would lose its schema there while the Model's ``fqn`` kept
    it: two different tables, with no error. Refused, naming the entry."""
    db = _table_target(value).get("db_table")
    if db and "." in db:
        raise ValueError(f"{where}: db_table {db!r} is schema-qualified; give the table "
                         "name alone (database and schema come from --database/--schema)")
    # The Table TML's db_table goes through tables._parsed_db_table, which
    # rewrites anything outside [0-9A-Za-z_] and strips a leading or trailing `_`
    # (`Order Details` -> `Order_Details`,
    # a non-Latin name -> `col`): two stated tables could land on one physical
    # table with no error. Refuse a db_table that would not be written as given.
    from ts_cli.tableau.tables import _parsed_db_table
    written = _parsed_db_table({"db_table": db}) if db else None
    if db and written != db:
        raise ValueError(f"{where}: db_table {db!r} would be written as {written!r} (the "
                         "Table TML keeps only [0-9A-Za-z_], without a leading or trailing "
                         "'_'); if the warehouse table has that name, give it; a table whose "
                         "real name does not fit cannot be mapped yet (BL-667 #24)")


def resolve_table_name_maps(raw: dict, datasource_names: list[str]) -> dict[str, dict]:
    """Validate a ``--table-name-map`` document; returns ``{datasource or "": map}``.

    Each top-level key is either a TWB table name with a target (the flat form,
    applied to every datasource), or a datasource name whose value is its own
    ``{TWB table: target}`` map, which overrides the flat entries for that
    datasource. Two datasources that both parse to ``sqlproxy`` need the second
    form to land on different tables. A target is a name (the ThoughtSpot table
    name and the physical ``db_table``), or ``{"name": ..., "db_table": ...}``
    to set them separately; either key may be left out. The ``db_table`` (a
    string target's value) is a bare table name the Table TML carries as given:
    a dotted one, or one ``tables._dbname`` would rewrite, is refused.

    Raises ``ValueError`` naming the problem: a document that is not an object,
    a malformed target, a schema-qualified ``db_table``, or a nested map under a
    key that names no datasource.
    """
    if not isinstance(raw, dict):
        raise ValueError("expected a JSON object")
    names = set(datasource_names)
    maps: dict[str, dict] = {"": {}}
    for key, value in raw.items():
        if key in names and isinstance(value, dict) and not _is_table_target(value):
            bad = [k for k, v in value.items() if not _is_table_target(v)]
            if bad:
                raise ValueError(f"datasource {key!r}: bad target for {', '.join(map(repr, bad))}")
            for k, v in value.items():
                _refuse_qualified_db_table(f"datasource {key!r} table {k!r}", v)
            maps[key] = dict(value)
        elif _is_table_target(value):
            _refuse_qualified_db_table(repr(key), value)
            maps[""][key] = value
        elif isinstance(value, dict):
            raise ValueError(
                f"{key!r} is not a datasource in this workbook "
                f"(available: {', '.join(sorted(names))})"
            )
        else:
            raise ValueError(f"{key!r}: a target is a table name or "
                             '{"name": ..., "db_table": ...}')
    return maps


def read_table_name_maps(path: str, datasource_names: list[str]) -> dict[str, dict]:
    """Read a ``--table-name-map`` file through resolve_table_name_maps;
    ``ValueError`` names the file (missing, not JSON, or malformed)."""
    import json
    from pathlib import Path
    if not Path(path).exists():
        raise ValueError(f"Table name map file not found: {path}")
    try:
        return resolve_table_name_maps(json.loads(Path(path).read_text()), datasource_names)
    except ValueError as exc:  # includes json.JSONDecodeError
        raise ValueError(f"--table-name-map {path}: {exc}") from exc


def table_name_map_for(maps: dict[str, dict], datasource_name: str) -> dict | None:
    """One datasource's map: the flat entries, overridden by its own; None with no map."""
    if not maps:
        return None
    return {**maps.get("", {}), **maps.get(datasource_name, {})}


def table_file_slug(name: str) -> str:
    """The stem of the ``<slug>.table.tml`` file build-model writes a Table to;
    its ASCII part is the obj_id's (``tables.name_slug``)."""
    from ts_cli.tableau.tables import name_slug
    return name_slug(name.lower(), "_") or "table"


def _table_claim(table: dict, name_map: dict) -> tuple[str, str, bool]:
    """``(ThoughtSpot name, db_table as the Table TML gets it, mapped?)`` for one table."""
    from ts_cli.tableau.tables import _parsed_db_table
    target = _table_target(name_map[table["name"]]) if table["name"] in name_map else None
    name = target["name"] if target else table["name"]
    db = (target or {}).get("db_table") or table.get("db_table") or table["name"]
    return name, _parsed_db_table({"db_table": db}) or db, target is not None


def table_name_map_conflicts(datasources: list[dict], maps: dict[str, dict]) -> list[str]:
    """Map targets that would put two physical tables under one ThoughtSpot Table.

    build-model writes one Table per table name (one ``<slug>.table.tml``, one
    ``obj_id``, columns merged across datasources) and a Model binds to its tables
    by name, so two names that slug alike, or one name over two ``db_table``s,
    become one Table and one datasource's Model reads the other's physical
    table, with no error. Before display names, a mapped name always was its
    ``db_table``. Only groups holding a mapped table are checked: unmapped tables
    that share a name are the existing cross-datasource column merge. A table is
    compared by the ``db_table`` the Table TML gets (``tables._parsed_db_table``:
    the last segment, case kept), so ``ORDERS`` and ``ANALYTICS.PUBLIC.ORDERS`` are
    one table and ``orders`` and ``ORDERS`` are two: some warehouses tell them apart.
    Returns one message per conflicting file; empty when there is none.
    """
    claims: dict[str, list[tuple]] = {}
    for ds in datasources:
        name_map = table_name_map_for(maps, ds.get("name", "")) or {}
        for t in ds.get("tables", []):
            name, db, mapped = _table_claim(t, name_map)
            claims.setdefault(table_file_slug(name), []).append(
                (name, db, ds.get("name", ""), t["name"], mapped))
    problems = []
    for slug, group in claims.items():
        if any(c[4] for c in group) and len({(c[0], c[1]) for c in group}) > 1:
            who = "; ".join(f"datasource {c[2]!r} table {c[3]!r} -> {c[0]!r} over {c[1]!r}"
                            for c in group)
            problems.append(f"--table-name-map would write two physical tables to one "
                            f"ThoughtSpot table ({slug}.table.tml): {who}. Use one name "
                            "per physical table, and spell a table the same way (case "
                            "included) wherever it appears.")
    return problems


def apply_table_name_map(
    ds: dict,
    scoped_columns: dict[str, str],
    name_map: dict,
) -> tuple[dict, dict[str, str]]:
    """Remap TWB physical table names to actual ThoughtSpot table TML names.

    GENERATE-mode-only helper (``ts tableau build-model`` without
    ``--existing-guid``). Used when the ThoughtSpot table was created under a
    different name than the TWB relation name — warehouse-normalized names,
    or ``sqlproxy``/published-datasource scoping where the TWB never recorded
    the real physical table name.

    Renames, everywhere a TWB table name feeds the generated model TML:
      - ``ds["tables"][].name`` (the target's ``name``) and ``.db_table`` (its
        ``db_table``; a name-only target keeps the parsed one) — see
        ``build_model_tml``'s ``model.tables[].fqn`` construction, which reads
        ``t.get("db_table", t["name"])``
      - ``ds["joins"][].left_table`` / ``.right_table``
      - ``ds["columns"][].table``, when present (defensive — the TWB parser
        does not currently populate this key, but ``build_model_tml`` honors
        it for ``column_id`` prefixing when it is)
      - the table values in ``scoped_columns`` (column name → table name),
        so formula translation's ``scope_columns()`` embeds
        ``[MAPPED_NAME::COL]`` refs rather than the stale TWB name

    Returns a new ``(ds, scoped_columns)`` pair — inputs are not mutated.
    Table names absent from ``name_map`` pass through unchanged. When
    ``name_map`` is empty, returns the inputs unchanged (no-op).
    """
    if not name_map:
        return ds, scoped_columns

    # A target is a name (sets both `name` and `db_table`) or
    # {"name": <ThoughtSpot table name>, "db_table": <physical table>}; see
    # resolve_table_name_maps. Joins, columns and scopes take the `name`.
    targets = {k: _table_target(v) for k, v in name_map.items()}

    def _remap(table_name: str) -> str:
        target = targets.get(table_name)
        return target["name"] if target else table_name

    new_tables = []
    for t in ds.get("tables", []):
        target = targets.get(t["name"])
        if target is None:
            new_tables.append(t)
            continue
        nt = dict(t)
        nt["name"] = target["name"]
        nt["db_table"] = target["db_table"] or t.get("db_table") or t["name"]
        new_tables.append(nt)

    new_joins = []
    for j in ds.get("joins", []):
        nj = dict(j)
        nj["left_table"] = _remap(j.get("left_table", ""))
        nj["right_table"] = _remap(j.get("right_table", ""))
        new_joins.append(nj)

    new_columns = []
    for c in ds.get("columns", []):
        if c.get("table") in targets:
            nc = dict(c)
            nc["table"] = _remap(c["table"])
            new_columns.append(nc)
        else:
            new_columns.append(c)

    new_scoped = {col: _remap(tbl) for col, tbl in scoped_columns.items()}

    new_ds = dict(ds)
    new_ds["tables"] = new_tables
    new_ds["joins"] = new_joins
    new_ds["columns"] = new_columns

    return new_ds, new_scoped


def parse_warehouse_columns(data) -> dict:
    """Normalise a ``--warehouse-columns`` JSON document to ``{table: {cols}}``.

    Accepted shapes:
      - a list of column names (or of ``{"name": ...}`` objects): applies to
        whichever single table the datasource binds to; returned under key ``""``
      - ``{"columns": [...]}``: a table-metadata response (Unity Catalog
        ``tables/get`` returns this shape); same as a bare list
      - ``{"<table name>": [...], ...}``: per table, keyed by the ThoughtSpot
        table name AFTER ``--table-name-map`` is applied, or by its ``db_table``
        (which differs under a ``{"name", "db_table"}`` target)

    Raises ``ValueError`` on anything else, so a malformed file fails loudly
    instead of silently disabling the binding.
    """
    def _names(items) -> set[str]:
        if not isinstance(items, list):
            raise ValueError("expected a list of column names")
        out: set[str] = set()
        for it in items:
            if isinstance(it, str):
                out.add(it)
            elif isinstance(it, dict) and isinstance(it.get("name"), str):
                out.add(it["name"])
            else:
                raise ValueError(f"column entry must be a name or {{'name': ...}}: {it!r}")
        return out

    if isinstance(data, list):
        return {"": _names(data)}
    if isinstance(data, dict):
        if "columns" in data and isinstance(data["columns"], list):
            return {"": _names(data["columns"])}
        return {str(k): _names(v) for k, v in data.items()}
    raise ValueError("expected a JSON list or object")


def warehouse_columns_for(wh_map: dict, *table_names: str) -> set[str]:
    """The warehouse column set for one table: the entry under the first of its
    names that has one (ThoughtSpot name, then ``db_table``), else the unkeyed one."""
    if not wh_map:
        return set()
    for name in table_names:
        if name and wh_map.get(name):
            return wh_map[name]
    return wh_map.get("") or set()


def load_warehouse_columns(path: str) -> dict:
    """Read and parse a ``--warehouse-columns`` file; ``ValueError`` names the file."""
    import json
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        raise ValueError(f"Warehouse columns file not found: {path}")
    try:
        return parse_warehouse_columns(json.loads(p.read_text()))
    except ValueError as exc:  # includes json.JSONDecodeError
        raise ValueError(f"--warehouse-columns {path}: {exc}") from exc


def resolve_bound_suffixed(
    ds: dict, warehouse_columns: dict, existing_tml: dict | None,
) -> tuple[set[str], str | None]:
    """The ``(Custom SQL Query N)`` columns to keep distinct, plus a progress line.

    Merge mode reads them off the live model (``live_suffixed_columns``).
    GENERATE mode binds them from ``--warehouse-columns`` on a single-table
    datasource (``reconcile.bound_suffixed_columns``); anything else keeps none.
    """
    if existing_tml is not None:
        return live_suffixed_columns(existing_tml), None
    if not warehouse_columns or len(ds.get("tables", [])) != 1:
        return set(), None
    from ts_cli.tableau.reconcile import bound_suffixed_columns
    from ts_cli.tableau.tables import _parsed_db_table
    t = ds["tables"][0]
    tbl = t["name"]
    # A display-name target ({"name", "db_table"}) leaves the db_table as the only
    # name the warehouse knows; a parsed dotted db_table also matches by its last part.
    names = (tbl, t.get("db_table"), _parsed_db_table(t))
    bound = bound_suffixed_columns(ds["columns"], warehouse_columns_for(warehouse_columns, *names))
    return bound, (f"  Warehouse columns: {len(bound)} suffixed column(s) kept "
                   f"as distinct columns of {tbl}")


def strip_csq_suffixes(formulas: list[dict], keep: set[str] | None = None) -> int:
    """Strip `` (Custom SQL QueryN)`` suffixes from bracketed refs, in place.

    A ref whose full suffixed column name (upper-cased) is in ``keep`` is a real
    column of the target model and is left alone. Returns the number of formulas
    whose expression changed.
    """
    keep_upper = {k.upper() for k in (keep or ())}

    def _sub(m: re.Match) -> str:
        whole = m.group(0)[1:-1]
        col = whole.rsplit("::", 1)[-1]
        if col.upper() in keep_upper:
            return m.group(0)
        return f"[{m.group(1)}]"

    changed = 0
    for f in formulas:
        new_expr = _CSQ_IN_REF.sub(_sub, f["expr"])
        if new_expr != f["expr"]:
            f["expr"] = new_expr
            changed += 1
    return changed


def live_suffixed_columns(existing_tml: dict) -> set[str]:
    """Upper-cased ``(Custom SQL Query N)`` column names the live model really has.

    Merge mode's counterpart of ``reconcile.bound_suffixed_columns``: a model
    built with ``--warehouse-columns`` carries those columns, so pre-import
    validation must not report refs to them as unresolved aliases.
    """
    cols = collect_existing_model_context(existing_tml)["existing_cols"]
    return {c.upper() for c in cols if _CSQ_IN_REF.search(f"[{c}]")}


def collect_existing_model_context(existing_tml: dict) -> dict:
    """Extract the name/id sets and lookups the merge flow needs from a model TML."""
    model = existing_tml["model"]
    model_tables = model.get("model_tables", [])
    return {
        "existing_ids": {f["id"] for f in model.get("formulas", [])},
        "existing_cols": {
            c.get("column_id", "").split("::")[-1]
            for c in model.get("columns", [])
            if "::" in c.get("column_id", "")
        },
        "formula_names": {f["name"] for f in model.get("formulas", [])},
        "param_names": {p["name"] for p in model.get("parameters", [])},
        "col_lookup": build_column_lookup(existing_tml),
        "col_table_map": build_col_table_map(
            existing_tml,
            model_tables[0]["name"] if model_tables else None,
        ),
        "primary_table": model_tables[0]["name"] if model_tables else None,
    }


def merge_csq_keep(ctx: dict, column_name_map: dict[str, str] | None = None) -> set[str]:
    """Upper-cased ``(Custom SQL Query N)`` names merge mode neither strips nor remaps.

    The live model's own columns are real. A ``--column-name-map`` value names a
    target column, so a suffix it introduces is never stripped onto its base and
    then mapped again: the ref stays unresolved and the merge drops the formula
    (loud), instead of binding it to a sibling column with no warning.
    """
    keep = {c.upper() for c in ctx.get("existing_cols", ())}
    return keep | {v.upper() for v in (column_name_map or {}).values()}


def prepare_formulas_for_merge(
    cleaned_formulas: list[dict],
    ctx: dict,
    csq_keep: set[str] | None = None,
) -> tuple[list[dict], int]:
    """CSQ-strip, bare-ref fix, ``formula_`` prefix, and double-agg fix.

    Mutates ``cleaned_formulas`` expressions in place (matching the original
    inline behavior), then builds the ``{expr, id, name}`` dicts the merge
    consumes. Returns ``(formula_dicts, bare_fixed_count)``. ``csq_keep``
    defaults to the live model's columns (see ``merge_csq_keep``).
    """
    # A suffixed column the live model really has (kept by --warehouse-columns
    # at GENERATE time) must keep its suffix, or the ref silently rebinds to
    # the unsuffixed sibling column.
    strip_csq_suffixes(cleaned_formulas, ctx.get("existing_cols") if csq_keep is None else csq_keep)

    new_formula_names = {f["name"] for f in cleaned_formulas}
    all_formula_names = ctx["formula_names"] | new_formula_names
    param_names = ctx["param_names"]

    bare_fixed = 0
    # "is not None", not truthy — the original gated on model_tables being
    # non-empty, so an empty-string table name must still run the loop
    if ctx["primary_table"] is not None:
        for f in cleaned_formulas:
            before = f["expr"]
            f["expr"] = fix_bare_refs(
                f["expr"], all_formula_names, param_names,
                ctx["col_lookup"], ctx["primary_table"],
                ctx.get("col_table_map"),
            )
            if f["expr"] != before:
                bare_fixed += 1

    formula_exprs = {f["name"]: f["expr"] for f in cleaned_formulas}
    formula_dicts = []
    for f in cleaned_formulas:
        expr = add_formula_prefix(f["expr"], all_formula_names, param_names)
        expr = fix_double_aggregation(expr, formula_exprs)
        formula_dicts.append({
            "expr": expr,
            "id": f"formula_{f['name']}",
            "name": f["name"],
        })
    return formula_dicts, bare_fixed


# Non-greedy `.+?` over ANY char, not `[^,]+` — a formula name can itself
# contain a comma (Tableau's own LOD-scope naming convention produces names
# like "Order Count {F} Region, Date {E} Channel, Segment"), and `[^,]+`
# stops at that first comma, failing the match entirely since ", Error:"
# never follows at that position. `.+?` keeps extending past internal
# commas until it finds the actual ", Error:" boundary.
_IMPORT_ERR = re.compile(r"Formula:\s*(.+?),\s*Error:")


def parse_import_error(msg: str) -> tuple[str, str] | None:
    """Parse a ThoughtSpot import error into ``(formula_name, detail)``.

    Returns None when the message doesn't name a failing formula (caller
    should stop retrying and surface the raw message).
    """
    m = _IMPORT_ERR.search(msg)
    if not m:
        return None
    bad_name = m.group(1).strip()
    err_detail = msg.split("Error:", 1)[-1].strip()[:120] if "Error:" in msg else ""
    return bad_name, err_detail


def remove_formula(merged: dict, formula_name: str) -> None:
    """Drop a formula and its derived columns from a model TML, in place."""
    fid = f"formula_{formula_name}"
    merged["model"]["formulas"] = [
        f for f in merged["model"]["formulas"] if f.get("id") != fid
    ]
    merged["model"]["columns"] = [
        c for c in merged["model"]["columns"] if c.get("formula_id") != fid
    ]


def apply_prefix_and_double_agg(
    cleaned_formulas: list[dict],
    formula_names: set[str],
    param_names: set[str],
) -> None:
    """Generate-flow formula rewrite: ``formula_`` prefix + double-agg fix, in place.

    ``formula_exprs`` is snapshotted before the loop (pre-mutation values) —
    this matches the original inline behavior exactly.
    """
    formula_exprs = {f["name"]: f["expr"] for f in cleaned_formulas}
    for f in cleaned_formulas:
        f["expr"] = add_formula_prefix(f["expr"], formula_names, param_names)
        f["expr"] = fix_double_aggregation(f["expr"], formula_exprs)


# ---------------------------------------------------------------------------
# Data-blend graph → join plan (A4-A6)
# ---------------------------------------------------------------------------

def build_blend_components(blend_graph: dict) -> list[dict]:
    """Group blended datasources into connected components via BFS.

    ``blend_graph`` is keyed by source datasource caption (see
    ``extract_blends``): ``{caption: [{"target_ds": caption, ...}]}``.
    Within each component, the ``primary`` is a node that appears as a
    source but never as a target (the root of the blend); if no such node
    exists (e.g. a cycle), falls back to the first member found.

    Returns ``[{"primary": caption, "members": [caption, ...]}]``.
    """
    adjacency: dict = {}
    for src, targets in blend_graph.items():
        for t in targets:
            adjacency.setdefault(src, set()).add(t["target_ds"])
            adjacency.setdefault(t["target_ds"], set()).add(src)
    all_targets = {t["target_ds"] for edges in blend_graph.values() for t in edges}
    visited: set = set()
    groups: list = []
    for ds_id in adjacency:
        if ds_id in visited:
            continue
        comp: list = []
        queue = [ds_id]
        while queue:
            node = queue.pop(0)
            if node in visited:
                continue
            visited.add(node)
            comp.append(node)
            queue.extend(adjacency.get(node, set()) - visited)
        roots = [d for d in comp if d in blend_graph and d not in all_targets]
        groups.append({"primary": roots[0] if roots else comp[0], "members": comp})
    return groups


def map_ds_to_tables(datasources: list[dict]) -> dict:
    """Map each datasource caption to its primary (first) table name.

    ``datasources`` is the ``parse_twb`` output: keyed by caption in each
    entry's ``name`` field, with the primary table at ``tables[0]["name"]``.
    A datasource with no tables maps to ``None``.
    """
    out: dict = {}
    for ds in datasources:
        tables = ds.get("tables") or []
        out[ds["name"]] = tables[0]["name"] if tables else None
    return out


def derive_blend_joins(component: dict, blend_graph: dict, ds_to_table: dict) -> list[dict]:
    """Derive model-table joins for every blend edge inside a component.

    Iterates ALL edges among ``component["members"]`` (not just edges from
    the primary), so star topologies (one primary, multiple secondaries)
    and transitive chains both produce a join per edge. Edges whose source
    or target datasource has no mapped table (``ds_to_table``) are skipped.

    Returns ``[{"with", "table", "on", "type": "LEFT_OUTER",
    "cardinality": "MANY_TO_ONE"}]``.
    """
    joins: list = []
    for member in component["members"]:
        for tinfo in blend_graph.get(member, []):
            src_t = ds_to_table.get(member)
            tgt_t = ds_to_table.get(tinfo["target_ds"])
            if not src_t or not tgt_t:
                continue
            on = " and ".join(
                f"[{src_t}::{cm['source_col']}] = [{tgt_t}::{cm['target_col']}]"
                for cm in tinfo["column_mappings"]
            )
            joins.append({"with": src_t, "table": tgt_t, "on": on,
                          "type": "LEFT_OUTER", "cardinality": "MANY_TO_ONE"})
    return joins


def build_generated_tables_map(
    tables: list[dict],
    columns: list[dict],
    sql_views: list[dict] | None = None,
) -> dict[str, set[str]]:
    """Approximate "generated table/sql_view name -> column-name set" for the
    ``lint_cross_references`` pre-flight check (BL-cross-ref-check).

    GENERATE-mode ``ts tableau build-model`` does not write physical Table TML —
    those tables are assumed to already exist in ThoughtSpot (created separately via
    ``ts tables create``), so there is no on-disk Table TML to read authoritative
    column names from at this point. This mirrors the exact column->table
    attribution ``_build_model_columns`` uses (``c.get("table") or single_table``)
    over the SAME ``tables``/``columns`` inputs ``build_model_tml`` consumes, so the
    map reflects what the just-assembled model TML was actually built from. Any
    finding this surfaces is therefore a genuine bug in the assembly pipeline
    (a dropped column, an unresolved blend-join table, ...), not a false alarm from
    stale external state.

    ``sql_views`` columns ARE exact — the SQL View TML is written by this command
    (``_write_sql_view_files``) before the model, so its column list is ground truth.
    """
    single_table = tables[0]["name"] if len(tables) == 1 else None
    result: dict[str, set[str]] = {t["name"]: set() for t in tables}
    for c in columns:
        table = c.get("table") or single_table or ""
        if table in result:
            result[table].add(c.get("db_column_name", c["name"]))
    for sv in sql_views or []:
        result[sv["name"]] = {c["name"] for c in sv.get("columns", [])}
    return result


def join_warning_entries(ds: dict) -> list[dict]:
    """`validation_warnings` entries for the datasource's joins.

    `kind: "join"`: joins and relationships the parser skipped (`join_warnings`).
    `kind: "join_review"`: joins it made on the bare columns of a key cast with
    `INT()`/`STR()` (`join_reviews`), which can match different rows than the source
    and need approval before import (invariant R1). A key in any other wrapper
    makes no join and is a `kind: "join"` entry.
    Carries `kind` because the rest of that list is per-FORMULA —
    `validate_pre_import` returns `{name: <formula name>, warnings}` — while
    these are per-datasource: same shape, different meaning. The skill and the
    report select on the marker rather than matching warning text, which changes.
    """
    return [{"kind": kind, "name": ds["name"], "warnings": ds[key]}
            for kind, key in (("join", "join_warnings"), ("join_review", "join_reviews"))
            if ds.get(key)]


def build_blend_plan(blend_graph: dict, datasources: list[dict]) -> dict:
    """Assemble the full blend plan: components, table map, and joins.

    Returns ``{"components", "ds_table_map", "joins"}``. An empty
    ``blend_graph`` (no blends in the workbook) short-circuits to an
    all-empty plan.
    """
    if not blend_graph:
        return {"components": [], "ds_table_map": {}, "joins": []}
    ds_to_table = map_ds_to_tables(datasources)
    components = build_blend_components(blend_graph)
    joins: list = []
    for c in components:
        joins.extend(derive_blend_joins(c, blend_graph, ds_to_table))
    return {"components": components, "ds_table_map": ds_to_table, "joins": joins}
