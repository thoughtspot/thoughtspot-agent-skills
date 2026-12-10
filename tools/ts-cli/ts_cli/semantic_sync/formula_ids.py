"""Formula ids for the merge (design: Part 3 "Matching"). Pure functions, stdlib plus
`expr.normalise_formula_expr`.

`match_formulas` gives every proposed formula its id in the merged Model, in passes:

1. source identity: `identity["formulas"]` (proposed id -> source name), then
   `base_identity` (source name -> ThoughtSpot's id);
2. the same id;
3. only without a base, `normalise_formula_expr` equality with an unclaimed current
   formula. With a base, an unmatched formula is new in the source or was renamed there
   without an identity, and the base settles which, so a ThoughtSpot formula that happens
   to share its expression is never taken over (review finding I2).

A match keeps ThoughtSpot's id; a new formula keeps its own, or a fresh `{id}_{n}` when
that id is taken. `rewrite_formula_ids` then rewrites the proposed document to those ids.
"""
from __future__ import annotations

import copy
import re

from .bundle import Bundle
from .expr import normalise_formula_expr

_REF = re.compile(r"\[([^\]]+)\]")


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


def formula_ids(bundle: Bundle | None) -> list[str]:
    """The ids of a bundle's formula items, in item order (none for no bundle)."""
    if bundle is None:
        return []
    return [key.split(":", 1)[1] for key, item in bundle.items.items() if item.kind == "formula"]


def _claim(claims: dict[str, str], pid: str, target, targets: set) -> None:
    if pid not in claims and target in targets and target not in claims.values():
        claims[pid] = target


def _match_by_expr(claims: dict[str, str], pids: list[str], proposed: Bundle,
                   current: Bundle) -> None:
    for pid in pids:
        if pid in claims:
            continue
        # references to formulas already matched read as ThoughtSpot's ids
        expr = normalise_formula_expr(
            _rewrite_refs(proposed.items[f"formula:{pid}"].props["expr"], claims))
        if expr is None:
            continue
        for cid in formula_ids(current):
            if (cid not in claims.values() and normalise_formula_expr(
                    current.items[f"formula:{cid}"].props["expr"]) == expr):
                claims[pid] = cid
                break


def _fresh_id(pid: str, used: set) -> str:
    n = 2
    while f"{pid}_{n}" in used:
        n += 1
    return f"{pid}_{n}"


def match_formulas(proposed: Bundle, current: Bundle, base: Bundle | None,
                   identity: dict | None, base_identity: dict | None) -> dict[str, str]:
    """Every proposed formula id -> its id in the merged Model (see the module docstring)."""
    pids = formula_ids(proposed)
    known = set(formula_ids(current)) | set(formula_ids(base))
    names = (identity or {}).get("formulas") or {}
    stored = base_identity or {}
    claims: dict[str, str] = {}
    for pid in pids:
        _claim(claims, pid, stored.get(names.get(pid)), known)
    for pid in pids:
        _claim(claims, pid, pid, known)
    if base is None:
        _match_by_expr(claims, pids, proposed, current)
    taken = set(claims.values())
    used = known | set(pids) | taken
    for pid in pids:
        if pid not in claims:
            claims[pid] = pid if pid not in taken else _fresh_id(pid, used)
            taken.add(claims[pid])
            used.add(claims[pid])
    return claims
