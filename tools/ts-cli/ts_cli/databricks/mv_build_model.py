"""Model TML assembly from parse-mv + translate-formulas output.

Pure functions: dicts in, dicts out. No I/O, no network. Shared formula
transforms are IMPORTED from ts_cli.formula_common (BL-063 PR 5) —
never forked (spec 2026-07-08 §Background). No phased import: cross-measure
refs were inlined at translate time.
"""
from __future__ import annotations

import re

from ts_cli.databricks.mv_translate import (  # noqa: F401 — display_title re-exported
    display_title, formula_id, normalize_tables, reused_physicals)
from ts_cli.formula_common import (add_formula_prefix, fix_double_aggregation,
                                   promote_duplicate_column_ids,
                                   resolve_name_collisions)
from ts_cli.semantic_sync.bundle import table_key

FILTER_SOURCE_NAME = "__filter__"  # source_identity's name for the MV filter, which has none


def _currency_type(entry: dict) -> dict | None:
    """`format: {type: currency, currency_code: USD}` -> `{iso_code: USD}`.

    The MEASURE-only half of the `format:` mapping that
    ts-databricks-properties.md documents in both directions (the
    properties.currency_type and `format:` rows) and that the reverse leg
    already implements (mv_emit_classify._build_metadata).
    Returns None for every other case, all of which are declared unmapped in
    ts-convert-from-databricks-mv/references/coverage-matrix.md #79:
    `type: percentage` (no ThoughtSpot equivalent), `decimal_places` (no
    currency_type field), and a `format:` on a fields:/dimensions: entry
    (properties.currency_type is a measure property — thoughtspot-model-tml.md,
    "`columns[]` fields" -> the properties.currency_type row). BL-174 defect 2.
    """
    if entry["column_type"] != "MEASURE":
        return None
    fmt = entry.get("format")
    if not isinstance(fmt, dict):
        return None
    if str(fmt.get("type") or "").strip().lower() != "currency":
        return None
    iso = fmt.get("currency_code")
    if not iso:
        return None
    return {"iso_code": str(iso)}


def _column_entry(base: dict, entry: dict, props: dict) -> dict:
    """Assemble one `columns[]` entry.

    `description` is a SIBLING of `name`, never a `properties` key. A Model
    import silently ignores unknown keys inside `properties`, so a description
    written there validates clean, imports with status OK, and is then lost —
    see thoughtspot-model-tml.md, the `columns[]` field table.
    """
    col = dict(base)
    if entry.get("comment"):
        col["description"] = entry["comment"]
    col["properties"] = props
    return col


def _column_props(entry: dict, *, is_formula: bool) -> dict:
    props: dict = {"column_type": entry["column_type"]}
    if entry["column_type"] == "MEASURE":
        props["aggregation"] = entry.get("aggregation") or "SUM"
        if is_formula:
            props["index_type"] = "DONT_INDEX"
    if entry.get("synonyms"):
        props["synonyms"] = list(entry["synonyms"])
        props["synonym_type"] = "USER_DEFINED"
    currency = _currency_type(entry)
    if currency:
        props["currency_type"] = currency
    return props


def build_columns_and_formulas(
    translated: list[dict], filter_entry: dict | None, sources: dict | None = None
) -> tuple[list[dict], list[dict], dict[str, str]]:
    # `sources` (build-model's source_identity) gets {formula id: MV name} under `formulas` and
    # {physical column name: MV name} under `columns`, recorded where each one is emitted.
    # 1. candidates, titled — plain dicts so resolve_name_collisions can
    #    operate BEFORE formula ids / paired columns exist. Each candidate
    #    carries the MV `name` (distinct from its display "name"/title) so
    #    step 4 can walk `translated` once and emit in MV declaration order
    #    (worked-example docs interleave formula and physical columns in MV
    #    order — see ts-from-databricks.md "Output — Model TML": Transaction
    #    Id, Product Category, Transaction Month [formula], Region,
    #    Transaction Date, ... — not physical-first).
    physical = []
    formula_entries = []
    for entry in translated:
        titled = dict(entry, title=display_title(entry))
        if entry["output_kind"] == "column":
            physical.append({"name": titled["title"], "entry": titled,
                             "mv_name": entry["name"]})
        else:
            formula_entries.append({"name": titled["title"],
                                    "expr": entry["ts_expr"], "entry": titled,
                                    "mv_name": entry["name"]})
    if filter_entry is not None:
        # mv_name None is the sentinel for "not in `translated`" — the MV
        # Filter is always emitted last (step 4), never in-place.
        formula_entries.append({
            "name": filter_entry["name"], "expr": filter_entry["ts_expr"],
            "entry": {"column_type": "ATTRIBUTE", "comment": None, "synonyms": [],
                      "aggregation": None}, "mv_name": None})

    # 2. collisions. A column and a formula with one display title are two MV
    #    dimensions/measures: the shared helper would keep the formula and drop
    #    the column without a word (BL-630), so fail loud here as the
    #    formula-vs-formula clash already does (_check_no_duplicate_display_names).
    #    Parameter renames never fire (MVs have no parameters).
    _check_no_column_formula_clash(physical, formula_entries)
    physical, formula_entries, rename_map = resolve_name_collisions(
        physical, formula_entries, [])

    # 2b. I8/I5: a raw measure + an aggregate metric on the SAME physical column
    #     (e.g. F_TIME_TO_RESOLVE + AVG(TIMETORESOLVE__C)) both classify as
    #     physical column candidates with an identical TABLE::col — promote the
    #     duplicate(s) to aggregation formulas so column_id stays unique.
    physical, formula_entries, _ = promote_duplicate_column_ids(
        physical, formula_entries)

    # 3. formula-text pipeline via the shared helpers (safety net — translate
    #    already inlined cross-refs, so these are usually no-ops).
    formula_exprs = {f["name"]: f["expr"] for f in formula_entries}
    formula_names = set(formula_exprs)
    for f in formula_entries:
        expr = add_formula_prefix(f["expr"], formula_names, set())
        f["expr"] = fix_double_aggregation(expr, formula_exprs)

    # 4. stamp ids + emit TML entries, walking `translated` once so each
    #    entry is emitted in place (dropped-by-collision entries have no
    #    mv_name match in either map and are skipped); the filter — never
    #    part of `translated` — is emitted last.
    physical_by_mv = {p["mv_name"]: p for p in physical}
    formula_by_mv = {f["mv_name"]: f for f in formula_entries
                     if f["mv_name"] is not None}

    formulas = []
    columns = []

    def _emit(candidate: dict, *, is_formula: bool) -> None:
        entry, name = candidate["entry"], candidate["name"]
        if is_formula:
            formula = {"id": formula_id(candidate["name"]),
                      "name": candidate["name"], "expr": candidate["expr"]}
            if entry["column_type"] == "ATTRIBUTE":
                formula["properties"] = {"column_type": "ATTRIBUTE"}
            formulas.append(formula)
            columns.append(_column_entry(
                {"name": candidate["name"], "formula_id": formula["id"]},
                entry, _column_props(entry, is_formula=True)))
        else:
            columns.append(_column_entry(
                {"name": candidate["name"],
                 "column_id": f"{entry['table']}::{entry['column']}"},
                entry, _column_props(entry, is_formula=False)))
        if sources is not None:
            kind, key = ("formulas", formulas[-1]["id"]) if is_formula else ("columns", name)
            mv_name = candidate["mv_name"]
            sources[kind][key] = FILTER_SOURCE_NAME if mv_name is None else mv_name

    for entry in translated:
        mv_name = entry["name"]
        if mv_name in physical_by_mv:
            _emit(physical_by_mv[mv_name], is_formula=False)
        elif mv_name in formula_by_mv:
            _emit(formula_by_mv[mv_name], is_formula=True)
        # else: dropped by the collision pass (physical shadowed by a formula).

    filter_candidate = next(
        (f for f in formula_entries if f["mv_name"] is None), None)
    if filter_candidate is not None:
        _emit(filter_candidate, is_formula=True)

    return columns, formulas, rename_map


# ---------------------------------------------------------------------------
# Joins -> model_tables[] (ts-from-databricks-rules.md "Joins -> ThoughtSpot
# Model Joins" / "using: Joins")
# ---------------------------------------------------------------------------

_CARDINALITY = {"many_to_one": "MANY_TO_ONE", "one_to_many": "ONE_TO_MANY"}


def flatten_join_aliases(parsed_joins: list) -> list[tuple[str, str, dict]]:
    """Pre-order walk of the parsed joins tree.

    Returns (alias_path, parent_path, join_node) triples. alias_path is
    dot-joined from the root; the parent of a top-level join is "source".
    """
    out: list[tuple[str, str, dict]] = []

    def walk(joins: list, parent_path: str) -> None:
        for j in joins:
            path = j["alias"] if parent_path == "source" else f"{parent_path}.{j['alias']}"
            out.append((path, parent_path, j))
            walk(j.get("joins") or [], path)

    walk(parsed_joins or [], "source")
    return out


def _physical_from_source(src, path: str, notes: list[str]) -> str:
    """Physical table name for one parsed `source:`, or the alias when there isn't one."""
    if isinstance(src, dict) and src.get("kind") == "table_fqn":
        parts = src.get("parts")
        if parts:
            return parts[-1]
        raw = (src.get("raw") or "").strip()
        if raw:
            return raw.split(".")[-1].strip("`")
    kind = src.get("kind", "unknown") if isinstance(src, dict) else "unknown"
    notes.append(
        f"'{path}' has no table FQN to take a name from (source kind {kind!r}); "
        f"using the alias. A real conversion turns this source into a SQL View.")
    return path.split(".")[-1]


def tables_map_from_parsed(parsed: dict) -> tuple[dict[str, str], list[str]]:
    """Derive the `--tables` map straight from parse-mv output, no warehouse round-trip.

    Returns ``(map, notes)``. Keys are exactly what `build_model_tables` looks up:
    ``"source"`` plus every join's dot-path, produced by the same
    `flatten_join_aliases` walk so the two cannot disagree about what a path is.
    Values are plain name strings, which `normalize_tables` already accepts.

    A `sql_query` source has no physical table to name, so it degrades to the
    alias and says so in ``notes`` — enough for a diagram, and the note is the
    honest signal that a real conversion would build a SQL View there instead.

    Plain strings also mean no entry carries ``create: true``, so no Table TML is
    built and no ThoughtSpot connection is needed: the map is for emitting Model
    TML to read, never to import (BL-205).
    """
    notes: list[str] = []
    out: dict[str, str] = {
        "source": _physical_from_source(parsed.get("source"), "source", notes),
    }
    for path, _parent, node in flatten_join_aliases(parsed.get("joins") or []):
        out[path] = _physical_from_source(node.get("source"), path, notes)
    return out, notes


def _alias_index(flat: dict) -> dict:
    """Map last-path-segment -> [full paths] for single-token alias resolution."""
    index: dict = {}
    for path in flat:
        last = path.split(".")[-1]
        index.setdefault(last, []).append(path)
    return index


def _resolve_join_ref(ref: str, flat: dict, index: dict) -> str:
    parts = ref.strip().split(".")
    if len(parts) < 2:
        raise ValueError(f"join reference '{ref}' has no alias qualifier")
    col = parts[-1]
    path = ".".join(parts[:-1])
    if path not in flat:
        candidates = index.get(path, [])
        if len(candidates) == 1:
            path = candidates[0]
        elif len(candidates) > 1:
            raise ValueError(
                f"join reference '{ref}': alias '{path}' is ambiguous across "
                f"{sorted(candidates)} — disambiguate the tables map")
        else:
            raise ValueError(
                f"join reference '{ref}': alias '{path}' is not in the tables map")
    return f"[{flat[path]}::{col}]"


# Standalone `=` only — not part of a wider operator like `>=`, `<=`, `!=`,
# `==`, or `<=>`. Negative lookbehind/lookahead exclude `=` chars adjacent to
# `<`, `>`, `!`, or another `=`.
_EQUALITY_SPLIT = re.compile(r"(?<![<>!=])=(?!=)")


def _translate_on(on: str, flat: dict, index: dict) -> str:
    conjuncts = re.split(r"(?i)\bAND\b", on)
    parts = []
    for conjunct in conjuncts:
        sides = _EQUALITY_SPLIT.split(conjunct)
        if len(sides) != 2 or any(
                ch in side for side in sides for ch in "<>!="):
            raise ValueError(
                f"join on-clause conjunct '{conjunct.strip()}' is not a simple "
                f"equality — only 'a.COL = b.COL [AND ...]' joins are supported")
        left = _resolve_join_ref(sides[0], flat, index)
        right = _resolve_join_ref(sides[1], flat, index)
        parts.append(f"{left} = {right}")
    return " AND ".join(parts)


def _join_display(parent_path: str, alias_path: str) -> str:
    parent = "fact" if parent_path == "source" else parent_path.split(".")[-1]
    return f"{parent}_to_{alias_path.split('.')[-1]}"


def _join_on_clause(node: dict, parent_path: str, path: str, flat: dict, index: dict) -> str:
    if node.get("on"):
        return _translate_on(node["on"], flat, index)
    using = node.get("using")
    if not using:
        raise ValueError(
            f"join '{path}' has neither an on: clause nor a non-empty "
            f"using: list")
    return " AND ".join(
        f"[{flat[parent_path]}::{c}] = [{flat[path]}::{c}]"
        for c in using)


def _join_entries(triples: list, flat: dict, index: dict) -> dict[str, list[dict]]:
    """Build the joins[] list for each parent path, keyed by parent path."""
    by_parent: dict[str, list[dict]] = {}
    for path, parent_path, node in triples:
        on = _join_on_clause(node, parent_path, path, flat, index)
        # `with` references the target's node identity (its alias for a role-play,
        # so two paths to the same physical table don't collide); the `on` clause
        # keeps physical names on both sides (the ThoughtSpot role-play convention).
        with_node = path if flat[path] in reused_physicals(flat) else flat[path]
        by_parent.setdefault(parent_path, []).append({
            "name": _join_display(parent_path, path),
            "with": with_node,
            "on": on,
            # A Metric View has no join-type field because Databricks fixes it:
            # "In a star schema, the `source` is the fact table and joins with
            # one or more dimension tables using a LEFT OUTER JOIN"
            # (docs.databricks.com/aws/en/business-semantics/metric-views/joins,
            # re-confirmed 2026-07-31). This was INNER until BL-174, which
            # DROPPED every fact row with a NULL or unmatched FK — measures read
            # lower in ThoughtSpot than in Databricks, silently. Nested joins are
            # LEFT OUTER from their own parent, so the rule is unconditional.
            "type": "LEFT_OUTER",
            # Always written, even when the MV declared only the runtime-agnostic
            # `rely: {at_most_one_match: true}` hint: ThoughtSpot REFUSES an
            # inline join that omits it — "both  type and cardinality should be
            # defined" (live-probed on se-thoughtspot 2026-07-31, import_policy
            # VALIDATE_ONLY; thoughtspot-model-tml.md:125). The round-trip
            # redundancy BL-174 defect 3 reported is fixed on the reverse leg
            # instead — mv_emit_joins.py only re-emits `cardinality:` for the
            # one_to_many case the MV default does not already cover.
            "cardinality": _CARDINALITY[node.get("cardinality") or "many_to_one"],
        })
    return by_parent


def build_model_tables(parsed: dict, tables: dict) -> list[dict]:
    flat = normalize_tables(tables)
    triples = flatten_join_aliases(parsed.get("joins") or [])
    for path, _, _ in triples:
        if path not in flat:
            raise ValueError(f"join alias '{path}' has no entry in the tables map")
    index = _alias_index(flat)
    has_joins = bool(triples)
    reused = reused_physicals(flat)

    def _node(path: str) -> str:
        # A reused physical table (role-play) is identified by its alias path so
        # its instances stay distinct; otherwise the physical name is the identity.
        phys = flat[path]
        return path if phys in reused else phys

    def entry(path: str) -> dict:
        info = tables[path]
        phys = flat[path]
        node = _node(path)
        e: dict = {}
        if node != phys:
            # Role-play instance: physical name + a disambiguating alias; no `id`
            # (I4 requires id == name, and joins reference the alias).
            e["name"] = phys
            e["alias"] = node
        else:
            if has_joins:
                e["id"] = phys
            e["name"] = phys
        fqn = info.get("fqn") if isinstance(info, dict) else None
        if fqn:
            e["fqn"] = fqn
        return e

    by_path = {"source": entry("source")}
    for path, _, _ in triples:
        by_path[path] = entry(path)

    joins_by_parent = _join_entries(triples, flat, index)
    for parent_path, joins in joins_by_parent.items():
        by_path[parent_path]["joins"] = joins

    return [by_path["source"]] + [by_path[p] for p, _, _ in triples]


def source_locations(parsed: dict, model_tables: list[dict]) -> dict[str, list[str]]:
    """{table key: [catalog, schema, table]} for each `model_tables` entry whose Metric
    View source is a three-part table name; source_identity's `tables`, which `ts semantic
    merge` compares with the Table object the build kept (PR #804 re-review, item 3). A SQL
    source (Step 5T's SQL View) or a shorter name has no location, so no entry.
    `build_model_tables` lists the entries in this same order: the source, then each join
    in `flatten_join_aliases` order."""
    sources = [parsed.get("source")] + [
        node.get("source") for _, _, node in flatten_join_aliases(parsed.get("joins") or [])]
    out: dict[str, list[str]] = {}
    for entry, src in zip(model_tables, sources):
        if isinstance(src, dict) and src.get("kind") == "table_fqn" and src.get("parts"):
            out[table_key(entry)] = [str(p) for p in src["parts"]]
    return out


def build_description(comment: str | None, mv_fqn: str | None, has_filter: bool) -> str:
    parts = []
    if comment:
        parts.append(str(comment).strip())
    if mv_fqn:
        parts.append(f"Converted from Databricks Metric View {mv_fqn}.")
    if not parts:
        parts.append("Converted from a Databricks Metric View.")
    if has_filter:
        parts.append("MV Filter applied automatically via model filter.")
    return " ".join(parts)


def _check_no_column_formula_clash(physical: list[dict],
                                   formula_entries: list[dict]) -> None:
    """Fail loud when a column and a formula share a display title (BL-630).

    Both are MV dimensions or measures. The shared resolve_name_collisions keeps the
    formula and drops the column without a word, a rule other converters rely on
    (a Tableau calculation may shadow a field), so the MV builder refuses first."""
    # ThoughtSpot names are case-insensitive (`Revenue` and `REVENUE` collide)
    folded = {f["name"].casefold() for f in formula_entries}
    clash = {c["name"] for c in physical if c["name"].casefold() in folded}
    if clash:
        raise ValueError(
            f"duplicate display title(s): {sorted(clash)} — set distinct "
            f"display_name values in the MV")


def _check_no_reserved_source_name(translated: list[dict]) -> None:
    """Refuse an MV entry named like source_identity's filter name, with or without a
    filter: it would share that name with the filter, or a later sync's filter would take
    over its ThoughtSpot id once the entry is gone."""
    if any(e["name"] == FILTER_SOURCE_NAME for e in translated):
        raise ValueError(
            f"the Metric View has a dimension or measure named {FILTER_SOURCE_NAME!r}, "
            f"the name the build gives the MV filter; rename that MV entry")


def _check_no_duplicate_display_names(columns: list[dict]) -> None:
    """Fail loud on display-title collisions across ALL columns[] entries.

    resolve_name_collisions only resolves formula-vs-parameter and
    column-vs-formula clashes — two dimensions (or two measures) that resolve
    to the same display title pass through it untouched and would emit
    duplicate column names. `ts tml lint` I8 (unique column_id) cannot catch
    this: column_id and display name are different fields. (BL-099 #2)
    """
    seen: set[str] = set()
    dupes: set[str] = set()
    for c in columns:
        key = c["name"].casefold()  # ThoughtSpot names are case-insensitive
        if key in seen:
            dupes.add(c["name"])
        seen.add(key)
    if dupes:
        raise ValueError(
            f"duplicate display title(s): {sorted(dupes)} — set distinct "
            f"display_name values in the MV")


def build_model_tml_dbx(*, model_name: str, parsed: dict, translated_doc: dict,
                        tables: dict, mv_fqn: str | None = None,
                        spotter_enabled: bool | None = None,
                        existing_guid: str | None = None) -> tuple[dict, dict]:
    filter_entry = translated_doc.get("filter")
    _check_no_reserved_source_name(translated_doc["translated"])
    identity: dict = {"source": "databricks", "formulas": {}, "columns": {}}
    columns, formulas, rename_map = build_columns_and_formulas(
        translated_doc["translated"], filter_entry, identity)
    _check_no_duplicate_display_names(columns)

    model_tables = build_model_tables(parsed, tables)
    identity["tables"] = source_locations(parsed, model_tables)
    model: dict = {
        "name": model_name,
        "description": build_description(parsed.get("comment"), mv_fqn,
                                         filter_entry is not None),
        "model_tables": model_tables,
        "formulas": formulas,
        "columns": columns,
    }
    if filter_entry is not None:
        model["filters"] = [{"column": [filter_entry["name"]], "oper": "in",
                             "values": ["true"]}]
    props: dict = {"is_bypass_rls": False, "join_progressive": True}
    if spotter_enabled is not None:
        props["spotter_config"] = {"is_spotter_enabled": bool(spotter_enabled)}
    model["properties"] = props

    by_mv_name = {e["name"]: e for e in translated_doc["translated"]}
    window_measures = []
    for mv_name in translated_doc.get("window_measures") or []:
        e = by_mv_name.get(mv_name)
        if e is None:
            continue  # skipped window measure — reported via skipped[]
        window_measures.append({
            "name": rename_map.get(display_title(e), display_title(e)),
            "mv_name": mv_name, "ts_expr": e.get("ts_expr"),
            "annotations": e.get("annotations") or []})
    build_info = {
        "rename_map": rename_map,
        "window_measures": window_measures,
        "filter_applied": filter_entry is not None,
        "attributes": [c["name"] for c in columns
                       if c["properties"]["column_type"] == "ATTRIBUTE"],
        "measures": [c["name"] for c in columns
                     if c["properties"]["column_type"] == "MEASURE"],
        "formula_count": len(formulas),
        "source_identity": identity,
    }
    doc = {"model": model}
    if existing_guid:
        doc = {"guid": existing_guid, "model": model}
    return doc, build_info
