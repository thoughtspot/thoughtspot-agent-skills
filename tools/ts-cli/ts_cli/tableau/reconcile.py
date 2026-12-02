# tools/ts-cli/ts_cli/tableau/reconcile.py
"""Reconcile Tableau-parsed columns/formulas against a real target schema.

Pure functions, no I/O. Tier 1 (clean_*) is always-safe and needs no schema;
Tier 2 (suggest_column_mappings / apply_reconciliation, Task 2) needs the target
table's real column names.
"""
from __future__ import annotations
import re

_SUFFIX = re.compile(r"\s*\(Custom SQL Query\d+\)")
_JUNK = "__tableau_internal_object_id__"

# Tableau's own internal pseudo-fields, which arrive as ordinary `<column>`
# elements but name no warehouse column. Emitting one produces a Model column
# whose `column_id` resolves to nothing, and no gate reports it in either shape:
# on a single-table model the id comes out qualified (`ORDERS:::Measure Names`) and
# the same phantom is written into that table's TML, so the cross-reference check
# resolves it; on a genuine multi-table model no ownership resolves, so the id is
# bare — and I12, which flags a bare `column_id`, is scoped to single-table models.
#
# Matched by EQUALITY, not as a substring like _JUNK (which arrives decorated,
# `__tableau_internal_object_id__].[agg_booked_monthly (…)_HASH`) and not by
# leading-colon prefix: a colon is Tableau's marker, but a prefix rule would
# reach past the evidence and a real column is only ever one false positive
# away. Add a member to `_PSEUDO_FIELDS` when one is actually observed as a
# `<column>` — see the constants note below before touching
# `_PIVOT_PSEUDO_FIELDS`.
#
# `Multiple Values` is deliberately NOT a member. It is the other half of
# Tableau's Measure Values pivot and is recognised on a SHELF (see
# `_PIVOT_PSEUDO_FIELDS`), but it has never been observed as a `<column>`; and
# unlike its colon-led sibling it is a name a user could legitimately give a
# warehouse column, so excluding it would delete real data.
#
# `Number of Records` is deliberately NOT here, and the reason is not the one it
# looks like. Tableau's built-in one is a CALCULATED field, and `_extract_columns`
# skips any `<column>` carrying a `<calculation>` child before this runs — so it
# never reaches this predicate at all. A warehouse column genuinely named that is
# not a calculated field, does reach here, and must survive.
#
# Three DISTINCT meanings, deliberately separate:
#
#   _PSEUDO_FIELDS       — column names that must never be emitted as real
#                          warehouse columns. Evidence-gated: a member has been
#                          observed as a `<column>`.
#   _PIVOT_PSEUDO_FIELDS — tokens whose presence in raw shelf TEXT means "this
#                          worksheet is a Measure Values pivot".
#   _is_pivot_field      — a resolved worksheet FIELD that is one of those
#                          tokens, so it is never emitted into an Answer.
#
# The last two share tokens on purpose — a pivot token should both fire the
# branch and be kept out of the output — but they match different inputs. The
# first is strictly narrower and is NOT an alias of the second.
_PIVOT_PSEUDO_FIELDS = frozenset({":Measure Names", "Multiple Values"})

_PSEUDO_FIELDS = frozenset({":Measure Names"})


def _is_pivot_field(name: str) -> bool:
    """True for a Measure Values pivot pseudo-field resolved as a worksheet FIELD.

    Separate from ``_is_internal_column``: this is about what an Answer emits, not
    what a Model may contain, so it reads the pivot tokens rather than the
    (narrower) column-exclusion set.
    """
    return name in _PIVOT_PSEUDO_FIELDS


def _is_internal_column(raw: str) -> bool:
    """True for a Tableau-internal column that must never reach emitted TML.

    Shared by ``clean_column_name`` (single-table path), ``drop_junk_columns``
    (multi-table path) and ``dashboards.py``'s field assembly, so they cannot
    drift — the parse records the marker in BOTH ``name`` and
    ``db_column_name``, so either key may be the one passed in.

    The ``_SUFFIX``-normalised form is tested as well, still by EQUALITY. Nothing
    in this repo shows Tableau decorating a pseudo-field, so this is defensive:
    ``clean_column_name`` strips that suffix AFTER this check, so a decorated one
    would be stripped back to the exact string the filter exists to remove, while
    ``drop_junk_columns`` (which never strips) kept a third spelling.
    """
    return (_JUNK in raw
            or raw in _PSEUDO_FIELDS
            or _SUFFIX.sub("", raw).strip() in _PSEUDO_FIELDS)


# The same members as a REFERENCE, both forms a formula can carry: the bare
# bracketed one, and the `TABLE::col` one `scope_columns` produces. For a name
# that already starts with a colon the qualified form carries three
# (`[ORDERS:::Measure Names]`), which is why this is built rather than written out.
_PSEUDO_REFS = frozenset(
    form for tok in _PSEUDO_FIELDS for form in (f"[{tok}]", f"::{tok}]")
)


def _references_internal_column(expr: str) -> bool:
    """True when a formula expression references a column that never reaches TML.

    Reference matching, not the name matching ``_is_internal_column`` does: a
    pseudo-field is matched there by EQUALITY against a column name, so passing an
    expression to it returns False for every member. Both forms a formula can carry
    are matched — the bare ``[:Measure Names]`` and the ``TABLE::col`` one
    ``scope_columns`` produces during translation, which runs BEFORE this — because
    a ref to a column the parse knows is already qualified by the time it arrives.
    Each form is anchored (``[`` or ``::``), so a longer name ending in a member's
    text cannot match.
    """
    return _JUNK in expr or any(ref in expr for ref in _PSEUDO_REFS)


def clean_column_name(name: str | None) -> str | None:
    if not name or _is_internal_column(name):
        return None
    cleaned = _SUFFIX.sub("", name).strip()
    return cleaned or None


def bound_suffixed_columns(
    columns: list[dict], warehouse_columns: set[str] | None,
) -> set[str]:
    """Upper-cased suffixed column names the target warehouse table really has.

    A published datasource that joins several Custom SQL queries server-side
    disambiguates a repeated column with a ``(Custom SQL Query N)`` suffix:
    ``LEVEL`` and ``LEVEL (Custom SQL Query8)`` are different columns holding
    different data. When the datasource is landed as one flattened table that
    keeps those names, the suffixed column must stay a column of its own;
    stripping the suffix would collapse it onto ``LEVEL`` and every formula that
    read it would silently read the other column.

    Returns the names (upper-cased, for a case-insensitive compare) of parsed
    columns that carry the suffix AND exist verbatim in ``warehouse_columns``.
    Empty when ``warehouse_columns`` is None or empty, which keeps the default
    strip-everything behaviour for callers that do not know the target schema.
    """
    if not warehouse_columns:
        return set()
    wh_upper = {w.upper() for w in warehouse_columns}
    bound: set[str] = set()
    for c in columns:
        raw = c.get("db_column_name") or c.get("name") or ""
        if _SUFFIX.search(raw) and raw.upper() in wh_upper:
            bound.add(raw.upper())
    return bound


_REF = re.compile(r"\[([^\]]+)\]")


def _ref_column(ref: str) -> str:
    """The column part of a bracketed ref body: after the last ``::`` if qualified."""
    return ref.rsplit("::", 1)[-1]


def has_unbound_suffixed_ref(expr: str, bound: set[str] | None = None) -> bool:
    """True when ``expr`` mentions a ``(Custom SQL Query N)`` name that is not bound.

    With no ``bound`` set this is the plain substring test the pre-import
    validator always used. With one, a ref whose column is a bound suffixed
    column is a real warehouse column and does not count.
    """
    if not bound:
        return "Custom SQL Query" in expr
    rest = _REF.sub(
        lambda m: "" if _ref_column(m.group(1)).upper() in bound else m.group(0),
        expr,
    )
    return "Custom SQL Query" in rest


def strip_suffix_in_expr(expr: str, bound: set[str] | None = None) -> str:
    """Strip ``(Custom SQL Query N)`` suffixes from an expression.

    Refs whose column is in ``bound`` (see ``bound_suffixed_columns``) keep their
    suffix: they name a real warehouse column. Everything else is stripped
    exactly as before, so ``bound=None`` is the original behaviour.
    """
    if not bound:
        return _SUFFIX.sub("", expr)
    kept: list[str] = []

    def _protect(m: re.Match) -> str:
        if _ref_column(m.group(1)).upper() in bound:
            kept.append(m.group(0))
            return f"\x00{len(kept) - 1}\x00"
        return m.group(0)

    protected = _REF.sub(_protect, expr)
    stripped = _SUFFIX.sub("", protected)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], stripped)


def clean_columns(
    columns: list[dict], table_name: str, bound: set[str] | None = None,
) -> list[dict]:
    """Tier-1 single-table cleanup: drop junk, strip suffixes, dedupe, stamp table.

    A column in ``bound`` (upper-cased suffixed names the warehouse really has,
    from ``bound_suffixed_columns``) keeps its name and ``db_column_name``
    verbatim and is deduped on that full name, so it survives next to its
    unsuffixed sibling instead of being collapsed into it. When its caption is
    also another kept column's name (Tableau lets ``LEVEL`` and
    ``LEVEL (Custom SQL Query8)`` share the caption ``Level``), it is named by
    its full suffixed name instead: downstream maps are keyed by column name,
    so two equal names would bind both Table columns to one warehouse column.
    """
    bound = bound or set()
    out = _clean_columns_pass(columns, table_name, bound)
    if bound:
        counts: dict[str, int] = {}
        for nc in out:
            key = str(nc["name"]).upper()
            counts[key] = counts.get(key, 0) + 1
        for nc in out:
            if (str(nc["db_column_name"]).upper() in bound
                    and counts[str(nc["name"]).upper()] > 1):
                nc["name"] = nc["db_column_name"]
    return out


def _clean_columns_pass(
    columns: list[dict], table_name: str, bound: set[str],
) -> list[dict]:
    """One pass of ``clean_columns``: drop junk, strip unbound suffixes, dedupe."""
    out: list[dict] = []
    seen: set[str] = set()
    for c in columns:
        raw = c.get("db_column_name") or c.get("name")
        if raw and raw.upper() in bound:
            db = raw
            display = c.get("name") or raw
        else:
            db = clean_column_name(raw)
            if db is None:
                continue
            display = clean_column_name(c.get("name")) or db
        if db in seen:
            continue
        seen.add(db)
        nc = dict(c)
        nc["db_column_name"] = db
        nc["name"] = display
        nc["table"] = table_name
        out.append(nc)
    return out


def drop_junk_columns(columns: list[dict]) -> list[dict]:
    """Drop Tableau-internal columns — ``__tableau_internal_object_id__`` junk
    and the pseudo-fields in ``_PSEUDO_FIELDS`` (see ``_is_internal_column``)
    — (Fix #A — multi-table companion to clean_columns).

    clean_columns() does this too, but it ALSO stamps every surviving column
    onto one ``table_name`` and dedupes by db_column_name within that single
    table — both wrong on a multi-table datasource, where columns legitimately
    belong to different tables (stamping them all onto one would mis-qualify
    every column not actually owned by it) and two different tables can
    legitimately share a bare column name (deduping globally would silently
    drop one of them). This is the narrow, table-blind half of that cleanup:
    it only removes the junk, leaving each column's own ``table``/ownership
    untouched. Order-preserving; matches on db_column_name (falling back to
    name) the same way clean_column_name does.
    """
    out: list[dict] = []
    for c in columns:
        raw = c.get("db_column_name") or c.get("name")
        if raw and _is_internal_column(raw):
            continue
        out.append(c)
    return out


def _tokens(s: str) -> set[str]:
    return {t for t in s.upper().replace("-", "_").split("_") if t}


def suggest_column_mappings(absent: list[str], target: set[str]) -> list[dict]:
    targets = sorted(target)
    out: list[dict] = []
    for a in absent:
        au = a.upper()
        best, best_score = None, 0.0
        for t in targets:
            tu = t.upper()
            if au == tu:
                score = 1.0
            elif tu == "DM_" + au or au == "DM_" + tu or tu.endswith("_" + au) or au.endswith("_" + tu):
                score = 0.9
            else:
                ta, tt = _tokens(a), _tokens(t)
                score = len(ta & tt) / len(ta | tt) if (ta | tt) else 0.0
            if score > best_score:
                best, best_score = t, score
        if best is not None and best_score > 0.5:
            out.append({"from": a, "to": best, "confidence": round(best_score, 2)})
    return out


def validate_name_map(name_map: dict[str, str]) -> str | None:
    """Validate a --column-name-map for a rename chain or convergent targets.
    Returns an error message if invalid, None if OK.

    apply_reconciliation rewrites renamed-column formula refs by applying
    name_map pairs sequentially on a mutating expression string:
    - A chain (A -> B, B -> C) would corrupt that rewrite (A ends up
      rewritten to C via B, or vice versa depending on dict order), since
      the first substitution's output becomes the second's input.
    - A convergent map (A -> X, B -> X) would collide two source columns
      into one column_id in the emitted model TML ("column_id values are
      incorrect" on import). apply_reconciliation's post-condition dedupe
      is defense-in-depth for this; failing fast here is a clearer error.

    suggest_column_mappings never produces either shape by construction, but
    this file is user-supplied, so validate it explicitly rather than trust it.
    """
    chained = set(name_map.keys()) & set(name_map.values())
    if chained:
        return (
            "reconcile: --column-name-map contains a rename chain — "
            f"{sorted(chained)} appear as both a source and a target. "
            "Chained renames would corrupt formula rewriting; split them "
            "into independent mappings."
        )
    targets = list(name_map.values())
    convergent = {t for t in targets if targets.count(t) > 1}
    if convergent:
        return (
            "reconcile: --column-name-map maps multiple columns to the same "
            f"target: {sorted(convergent)} — map at most one source column "
            "to each target."
        )
    return None


# A formula cross-reference BEFORE `add_formula_prefix` runs: bare `[Name]`, not the
# `[formula_Name]` form `model_builder._cascade_drop_dependents` matches. Bracket
# contents are compared WHOLE and a `::`-qualified ref is skipped — the same test
# `add_formula_prefix` uses to decide what counts as a formula reference.
_BARE_REF = re.compile(r"\[([^\]]+)\]")


def _cascade_dropped_formulas(
    kept: list[dict], dropped: list[str]
) -> tuple[list[dict], list[str]]:
    """Drop every formula referencing a name already dropped, to a fixpoint.

    Keyed on WHICH names went, never on why, so it behaves identically whatever
    triggered the original drop. Without it the survivor keeps a bare `[Name]` that
    `add_formula_prefix` can no longer resolve — the dropped name is gone from its
    set by then — leaving a display-name reference, which invariant I9 records as
    failing on first import.
    """
    dropped_set = set(dropped)
    changed = True
    while changed:
        changed = False
        survivors: list[dict] = []
        for f in kept:
            refs = {r for r in _BARE_REF.findall(f.get("expr", "")) if "::" not in r}
            if refs & dropped_set:
                name = f.get("name", "?")
                dropped.append(name)
                dropped_set.add(name)
                changed = True
            else:
                survivors.append(f)
        kept = survivors
    return kept, dropped


def drop_junk_formulas(formulas: list[dict]) -> tuple[list[dict], list[str]]:
    """Drop any formula whose expr references a __tableau_internal_object_id__
    junk column, or any member of ``_PSEUDO_FIELDS`` (Tier-1 companion to
    clean_columns, which drops those COLUMNS but leaves formulas referencing
    them dangling)."""
    kept: list[dict] = []
    dropped: list[str] = []
    for f in formulas:
        if _references_internal_column(f.get("expr", "")):
            dropped.append(f["name"])
        else:
            kept.append(f)
    return _cascade_dropped_formulas(kept, dropped)


_CSQ_TAIL = r"\s+\(\s*Custom SQL Query\d*\)"


def rewrite_expr_refs(
    expr: str, name_map: dict[str, str], keep_suffixed: set[str] | None = None,
) -> str:
    """Rewrite bracketed column refs in a formula expression by ``name_map``.

    Rewrites ``[old]`` -> ``[new]`` and ``[table::old]`` -> ``[table::new]``.
    Whole-ref only: a mapping for ``DISCOUNT_RED_DOLLAR`` never touches
    ``DISCOUNT_RED_DOLLAR_PCT``, nor ``LEVEL`` a kept ``[T::LEVEL (Custom SQL
    Query8)]`` (both forms match up to the closing bracket; a word boundary
    matched inside the suffixed name, and never after a key ending in ``)``).
    Idempotent — applying an
    already-rewritten expression is a no-op because no ``old`` refs remain.
    Assumes ``name_map`` has no chained keys (validated by
    ``validate_name_map`` at load time).

    ``keep_suffixed`` (merge mode; upper-cased, see ``build_model.merge_csq_keep``)
    also renames the base of a table-prefixed ``[T::OLD (Custom SQL Query N)]``
    whose full name is not in it, as the ``\b`` match did before the suffix strip,
    so the stripped ref follows the map. An unprefixed suffixed ref is left alone.
    """
    for old, new in name_map.items():
        expr = re.sub(r"::" + re.escape(old) + r"(?=\])", lambda _m, new=new: "::" + new, expr)
        if keep_suffixed is not None:
            expr = re.sub(
                r"::" + re.escape(old) + r"(" + _CSQ_TAIL + r")(?=\])",
                lambda m, old=old, new=new: (
                    m.group(0) if (old + m.group(1)).upper() in keep_suffixed
                    else "::" + new + m.group(1)),
                expr,
            )
        expr = expr.replace("[" + old + "]", "[" + new + "]")
    return expr


def rewrite_formula_refs(
    formulas: list[dict], name_map: dict[str, str], keep_suffixed: set[str] | None = None,
) -> int:
    """Apply ``name_map`` to each formula's ``expr`` in place.

    Returns the number of formulas whose expression changed. Empty map is a
    no-op (returns 0). ``keep_suffixed``: see ``rewrite_expr_refs``.
    """
    if not name_map:
        return 0
    changed = 0
    for f in formulas:
        before = f.get("expr", "")
        after = rewrite_expr_refs(before, name_map, keep_suffixed)
        if after != before:
            f["expr"] = after
            changed += 1
    return changed


def apply_reconciliation(columns: list[dict], formulas: list[dict],
                         target_cols: set[str], name_map: dict[str, str]) -> tuple[list[dict], list[dict], dict]:
    kept_cols: list[dict] = []
    kept_origs: list[str] = []  # pre-mapping db_column_name, parallel to kept_cols
    dropped_cols: list[str] = []
    dropped_col_names: set[str] = set()
    renamed: dict[str, str] = {}
    for c in columns:
        orig = c.get("db_column_name")
        mapped = name_map.get(orig, orig)
        if mapped in target_cols:
            nc = dict(c)
            nc["db_column_name"] = mapped
            nc["name"] = mapped if c.get("name") == orig else c.get("name")
            kept_cols.append(nc)
            kept_origs.append(orig)
            if mapped != orig:
                renamed[orig] = mapped
        else:
            dropped_cols.append(orig)
            dropped_col_names.add(orig)

    # Post-condition dedupe: two different source columns can converge on the
    # same final db_column_name — either via name_map (two renames landing on
    # one target) or because a renamed column collides with an already-present
    # unmapped column. Either way, two kept columns sharing a db_column_name
    # would emit two columns with the same column_id, which ThoughtSpot's
    # import rejects. Keep the first occurrence; move later duplicates to the
    # dropped report (by their pre-mapping name, matching the convention used
    # for ordinary reconcile-drops above) and cascade-drop any formula that
    # referenced them via that pre-mapping name — formulas at this point still
    # reference original names; the `renamed` rewrite happens below.
    seen_final: set[str] = set()
    deduped_cols: list[dict] = []
    for nc, orig in zip(kept_cols, kept_origs):
        final = nc["db_column_name"]
        if final in seen_final:
            dropped_cols.append(orig)
            dropped_col_names.add(orig)
        else:
            seen_final.add(final)
            deduped_cols.append(nc)
    kept_cols = deduped_cols

    kept_formulas: list[dict] = []
    dropped_formulas: list[str] = []
    for f in formulas:
        expr = f.get("expr", "")
        if any(re.search(r"::" + re.escape(dc) + r"(?=\])", expr) or ("[" + dc + "]") in expr
               for dc in dropped_col_names):
            dropped_formulas.append(f["name"])
        else:
            if renamed:
                nf = dict(f)
                nf["expr"] = rewrite_expr_refs(expr, renamed)
                kept_formulas.append(nf)
            else:
                kept_formulas.append(f)

    return kept_cols, kept_formulas, {"columns": dropped_cols, "formulas": dropped_formulas}
