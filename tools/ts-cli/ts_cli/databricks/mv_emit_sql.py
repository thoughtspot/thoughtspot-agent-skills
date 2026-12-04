"""dict-AST -> Databricks-SQL string (reverse direction). Pure: stdlib only.

Authoritative mapping source:
  agents/shared/mappings/ts-databricks/ts-databricks-formula-translation.md
"""
from __future__ import annotations

import re
from typing import Callable

from ts_cli.databricks.mv_emit_expr import UntranslatableError
from ts_cli.formula_common import ts_increment_to_sql_digits
from ts_cli.sql_passthrough import (
    AGGREGATE_PASSTHROUGH_OPS,
    SCALAR_PASSTHROUGH_OPS,
    bind_passthrough_template,
)

# TS aggregate fn -> Databricks aggregate fn
AGG_MAP = {
    "sum": "SUM", "average": "AVG", "avg": "AVG", "count": "COUNT",
    "min": "MIN", "max": "MAX", "stddev": "STDDEV", "variance": "VARIANCE",
    "median": "MEDIAN",
}
# unique count -> COUNT(DISTINCT ...) handled specially (two-word fn tokenised as one ident "unique count")
# TS scalar fn -> Databricks scalar fn (direct rename, same arg order)
SCALAR_FN_MAP = {
    "concat": "CONCAT", "greatest": "GREATEST", "least": "LEAST",
    "upper": "UPPER", "lower": "LOWER", "abs": "ABS",
    "length": "LENGTH", "trim": "TRIM", "strlen": "LENGTH",
}
# TS row-level sql_*_op pass-throughs -> the template's SQL with each {n} bound to
# argument n's SQL. The names are thoughtspot-formula-patterns.md's (a test parses it).
PASSTHROUGH_FN = SCALAR_PASSTHROUGH_OPS
# TS conditional-aggregate fns -> (dbx agg, is_distinct)
COND_AGG = {
    "sum_if": ("SUM", False), "count_if": ("COUNT", False),
    "unique_count_if": ("COUNT", True), "average_if": ("AVG", False),
    "min_if": ("MIN", False), "max_if": ("MAX", False),
    "stddev_if": ("STDDEV", False), "variance_if": ("VARIANCE", False),
}
_OP_SQL = {"=": "=", "!=": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">=",
           "+": "+", "-": "-", "*": "*", "/": "/", "and": "AND", "or": "OR"}
# operator precedence, low -> high (used to decide when a child expression
# needs re-parenthesizing so the emitted SQL preserves the AST's semantics)
_PREC = {"or": 1, "and": 2,
         "=": 3, "!=": 3, "<": 3, "<=": 3, ">": 3, ">=": 3,
         "+": 4, "-": 4, "*": 5, "/": 5}
_UNARY_PREC = 6
# SQL's NOT binds LOOSER than a comparison (`NOT a = b` is `NOT (a = b)`) and tighter
# than AND, so a `not` operand of a comparison, IS NULL / IN / BETWEEN or a template
# placeholder must be bracketed: `isnull ( not [x] )` emitted `NOT x IS NULL` (audit 9.1 review)
_NOT_PREC = 2.5
_ATOMIC_PREC = 7  # col/ref/lit/call/ifelse: self-delimiting, never wrapped


def emit_sql(node: dict, resolver: Callable[[dict], str]) -> str:
    kind = node["node"]
    if kind == "col":
        return resolver(node)
    if kind == "ref":
        raise UntranslatableError(f"unresolved reference [{node['name']}]")
    if kind == "lit":
        return _emit_lit(node)
    if kind == "unop":
        return _emit_unop(node, resolver)
    if kind == "binop":
        return _emit_binop(node, resolver)
    if kind == "ifelse":
        return _emit_case(node, resolver)
    if kind == "call":
        return _emit_call(node, resolver)
    raise UntranslatableError(f"cannot emit node {kind!r}")


# calls whose emitted SQL is NOT itself a self-delimiting call: a pass-through
# unwraps to arbitrary raw SQL (`sql_double_op ( 'x + y' )` -> `x + y`), and these
# render as predicates (`x IS NULL`, `x IN (...)`, `x BETWEEN a AND b`)
_UNDELIMITED_CALLS = PASSTHROUGH_FN | {"isnull", "in", "between"}
_OPAQUE_PREC = 0  # always bracketed as an operand


def _precedence(node: dict) -> int:
    kind = node["node"]
    if kind == "binop":
        return _PREC[node["op"]]
    if kind == "unop":
        return _UNARY_PREC if node["op"] == "-" else _NOT_PREC
    if kind == "call" and node["fn"] in _UNDELIMITED_CALLS:
        return _OPAQUE_PREC
    return _ATOMIC_PREC  # col, ref, lit, other calls, ifelse are atomic


def _needs_parens(node: dict) -> bool:
    """True when `node`'s SQL must be bracketed to be used as an operand of an
    arithmetic or comparison operator: a binop, a pass-through or a predicate call.
    Columns, MEASURE()/ANY_VALUE() refs, literals, ordinary calls and CASE are
    self-delimiting; a unary minus binds tighter than any binary operator."""
    return _precedence(node) < _UNARY_PREC


def _wrap(node: dict, resolver) -> str:
    """`node`'s SQL, bracketed when `_needs_parens`."""
    sql = emit_sql(node, resolver)
    return f"({sql})" if _needs_parens(node) else sql


def _wrap_pred(node: dict, resolver) -> str:
    """`node`'s SQL as an operand of IS NULL / IN / BETWEEN. Arithmetic binds tighter
    than those, so only a comparison or logical binop, a pass-through or a predicate
    call is bracketed (`(a OR b) IS NULL`, not `a OR b IS NULL`)."""
    sql = emit_sql(node, resolver)
    return f"({sql})" if _precedence(node) <= _PREC["="] else sql


def _emit_unop(node: dict, resolver) -> str:
    inner = _wrap(node["operand"], resolver)
    if node["op"] == "not":
        return f"NOT {inner}"
    # Nested unary minus (double negation, e.g. `-(-[T::x])` or `- -[T::x]`)
    # would otherwise concatenate to `--source.x`, which Databricks SQL parses
    # as a line comment and silently corrupts the expression. Separate with a
    # space so it reads as `- -source.x` instead.
    if inner.startswith("-"):
        return f"- {inner}"
    return f"-{inner}"


def _ast_string_text(value: str) -> str:
    """The text of an AST string literal (quote spelled '', backslash doubled)."""
    return re.sub(r"\\(.)|''", lambda m: m.group(1) if m.group(1) is not None else "'",
                  value[1:-1])


def _emit_lit(node: dict) -> str:
    if node["kind"] == "null":
        return "NULL"
    if node["kind"] == "bool":
        return node["value"].upper()
    if node["kind"] == "raw":
        return node["value"]
    if node["kind"] == "string":
        # the AST spells a quote '' and a backslash \\ (mv_emit_expr._canonical_string);
        # Databricks reads '' as two adjacent literals ('it''s' = its, live 2026-10-07),
        # so a quote is backslash-escaped instead (BL-365)
        text = _ast_string_text(node["value"])
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return node["value"]  # number verbatim


def _emit_binop(node: dict, resolver) -> str:
    op = node["op"]
    # null comparison -> IS [NOT] NULL
    if op in ("=", "!=") and node["right"].get("node") == "lit" and node["right"]["kind"] == "null":
        left = _wrap_pred(node["left"], resolver)
        return f"{left} IS NULL" if op == "=" else f"{left} IS NOT NULL"
    parent_prec = _PREC[op]
    left = _emit_child(node["left"], resolver, parent_prec, is_right=False)
    right = _emit_child(node["right"], resolver, parent_prec, is_right=True, parent_op=op)
    return f"{left} {_OP_SQL[op]} {right}"


def _emit_child(node: dict, resolver, parent_prec: int, is_right: bool, parent_op: str = "") -> str:
    sql = emit_sql(node, resolver)
    child_prec = _precedence(node)
    needs_wrap = child_prec < parent_prec
    if is_right and not needs_wrap:
        # left-associative, non-commutative parent ops (- and /) must
        # re-parenthesize an equal-precedence right child: a - (b - c) != a - b - c
        needs_wrap = child_prec == parent_prec and parent_op in ("-", "/")
    return f"({sql})" if needs_wrap else sql


def _emit_case(node: dict, resolver) -> str:
    parts = ["CASE"]
    for cond, val in node["branches"]:
        parts.append(f"WHEN {emit_sql(cond, resolver)} THEN {emit_sql(val, resolver)}")
    if node["else"] is not None:
        parts.append(f"ELSE {emit_sql(node['else'], resolver)}")
    parts.append("END")
    return " ".join(parts)


def _emit_call(node: dict, resolver) -> str:
    fn = node["fn"]
    args = node["args"]
    if fn == "unique count":
        return f"COUNT(DISTINCT {emit_sql(args[0], resolver)})"
    if fn == "count" and _is_count_star(args):
        return "COUNT(*)"
    if fn in AGG_MAP:
        return f"{AGG_MAP[fn]}({emit_sql(args[0], resolver)})"
    if fn in COND_AGG:
        return _emit_cond_agg(fn, args, resolver)
    if fn in PASSTHROUGH_FN:
        return _emit_passthrough(fn, args, resolver)
    if fn in SCALAR_FN_MAP:
        inner = ", ".join(emit_sql(a, resolver) for a in args)
        return f"{SCALAR_FN_MAP[fn]}({inner})"
    handler = _SIMPLE_FN.get(fn)
    if handler is not None:
        return handler(args, resolver)
    raise UntranslatableError(f"no Databricks translation for function {fn!r}")


def _is_count_star(args: list) -> bool:
    return len(args) == 1 and args[0].get("node") == "lit" and args[0]["value"] == "1"


def _emit_cond_agg(fn: str, args: list, resolver) -> str:
    agg, distinct = COND_AGG[fn]
    cond, measure = args[0], args[1]
    inner = emit_sql(measure, resolver)
    body = f"DISTINCT {inner}" if distinct else inner
    return f"{agg}({body}) FILTER (WHERE {emit_sql(cond, resolver)})"


def _emit_passthrough(fn: str, args: list, resolver) -> str:
    """``fn ( "<template>" , a0 , a1 , … )`` -> the template with ``{n}`` bound to
    ``an``'s SQL (bracketed when not self-delimiting). With no bound arguments the
    template is emitted as written. Binding rules: ``sql_passthrough.bind_passthrough_template``."""
    raw = args[0] if args else {}
    if raw.get("node") != "lit" or raw.get("kind") != "string":
        raise UntranslatableError(
            f"{fn} pass-through expects a string-literal SQL template as its first argument")
    template = _ast_string_text(raw["value"])
    bound = [_wrap_bound(a, resolver) for a in args[1:]]
    return bind_passthrough_template(fn, template, bound)


def _wrap_bound(node: dict, resolver) -> str:
    """A bound argument's SQL, bracketed unless atomic (column, literal, call, CASE).

    The template places it next to arbitrary SQL, so even a unary operand is bracketed:
    ``"{0}-{1}"`` over ``- [b]`` would otherwise read ``a--b``, a line comment in
    Databricks. This is build-mv's rule, not a recorded ThoughtSpot behaviour."""
    sql = emit_sql(node, resolver)
    return f"({sql})" if _precedence(node) < _ATOMIC_PREC else sql


def _refuse_aggregate_passthrough(fn: str):
    def handler(args: list, resolver) -> str:
        raise UntranslatableError(
            f"{fn}: aggregate pass-through deliberately not translated by build-mv "
            "(PT1, a from-direction rule, translates and flags these) — write the "
            "measure's Databricks SQL by hand")
    return handler


def _emit_safe_divide(args: list, resolver) -> str:
    """TS ``safe_divide ( a , b )`` -> ``CASE WHEN b = 0 THEN 0 ELSE a / NULLIF(b, 0) END``.

    That is what ThoughtSpot itself compiles ``safe_divide`` to (probe record §7, M2
    compiled SQL): 0 on a zero divisor even when ``a`` is NULL, NULL on a NULL divisor,
    NULL on a NULL dividend over a non-zero divisor. The former
    ``COALESCE(a / NULLIF(b, 0), 0)`` was 0 on any NULL operand (BL-366).

    ``b`` appears twice, so it is emitted once and the same text reused; a binop ``b``
    is bracketed (``b = 0`` would otherwise bind to its last operand), and so is a
    binop ``a`` (it sits left of ``/``) — as is a pass-through or predicate operand,
    whose SQL is not self-delimiting (``_needs_parens``).
    """
    numerator = _wrap(args[0], resolver)
    divisor = _wrap(args[1], resolver)
    return f"CASE WHEN {divisor} = 0 THEN 0 ELSE {numerator} / NULLIF({divisor}, 0) END"


def _emit_if_null(args: list, resolver) -> str:
    return f"COALESCE({emit_sql(args[0], resolver)}, {emit_sql(args[1], resolver)})"


def _emit_zero_if_null(args: list, resolver) -> str:
    return f"COALESCE({emit_sql(args[0], resolver)}, 0)"


def _emit_null_if_zero(args: list, resolver) -> str:
    return f"NULLIF({emit_sql(args[0], resolver)}, 0)"


def _emit_isnull(args: list, resolver) -> str:
    return f"{_wrap_pred(args[0], resolver)} IS NULL"


def _emit_if_fn(args: list, resolver) -> str:
    # if(cond, then, else) function form
    return _emit_case({"node": "ifelse", "branches": [[args[0], args[1]]],
                       "else": args[2] if len(args) > 2 else None}, resolver)


def _emit_in(args: list, resolver) -> str:
    head = _wrap_pred(args[0], resolver)
    vals = ", ".join(emit_sql(a, resolver) for a in args[1:])
    return f"{head} IN ({vals})"


def _emit_between(args: list, resolver) -> str:
    x, lo, hi = (_wrap_pred(a, resolver) for a in args[:3])
    return f"{x} BETWEEN {lo} AND {hi}"


def _emit_round(args: list, resolver) -> str:
    """TS round(x[, inc]) -> Databricks SQL (BL-331).

    ThoughtSpot's 2nd arg is a rounding INCREMENT (compiled as
    `inc * round(x / NULLIF(inc, 0))`), SQL ROUND's is a digit count. A literal
    power-of-ten increment maps to ROUND(x, d); any other literal to
    `inc * ROUND(x / inc)` (ThoughtSpot's own compilation); a non-literal keeps ThoughtSpot's NULLIF guard. A
    literal 0 evaluates to NULL in ThoughtSpot — almost certainly an authoring
    mistake — so it is refused rather than silently emitted as ROUND(x, 0).
    """
    if len(args) not in (1, 2):
        raise UntranslatableError(f"round expects 1 or 2 arguments, got {len(args)}")
    x = emit_sql(args[0], resolver)
    if len(args) == 1:
        return f"ROUND({x})"
    inc_node = args[1]
    xw = _wrap(args[0], resolver)
    if inc_node.get("node") == "lit" and inc_node.get("kind") == "number":
        try:
            digits = ts_increment_to_sql_digits(inc_node["value"])
        except ValueError as exc:
            raise UntranslatableError(f"{exc} — refusing to emit ROUND(x, 0)") from exc
        if digits is not None:
            return f"ROUND({x}, {digits})"
        inc = inc_node["value"]
        return f"({inc} * ROUND({xw} / {inc}))"
    inc = _wrap(inc_node, resolver)  # used left of `*`: a binop must be bracketed
    return f"({inc} * ROUND({xw} / NULLIF({inc}, 0)))"


# fns with a single fixed-shape translation, dispatched by name (keeps
# _emit_call's cyclomatic complexity under the repo's module-health CAP)
_SIMPLE_FN: dict = {
    "safe_divide": _emit_safe_divide,
    "if_null": _emit_if_null,
    "ifnull": _emit_if_null,
    "zero_if_null": _emit_zero_if_null,
    "null_if_zero": _emit_null_if_zero,
    "isnull": _emit_isnull,
    "if": _emit_if_fn,
    "in": _emit_in,
    "between": _emit_between,
    "round": _emit_round,
    **{fn: _refuse_aggregate_passthrough(fn) for fn in AGGREGATE_PASSTHROUGH_OPS},
}


# --- Raw-measure aggregation wrapper (Task 18 Finding 1 fix) ---------------
# A formula-backed MEASURE whose translated SQL contains no aggregate at all
# (e.g. safe_divide over two RAW physical-column refs) is what
# `ts agentql classify-columns` calls a "raw_measure": ThoughtSpot itself
# treats it as an unaggregated per-row expression and applies the column's
# declared aggregation (SUM by default) at query time. Databricks has no such
# implicit behavior -- CREATE VIEW rejects the un-aggregated expression with
# MISSING_AGGREGATION. mv_emit.emit_measure calls these two helpers to match
# ThoughtSpot's own semantics; kept here (not in mv_emit.py) because this
# module already owns AGG_MAP/the aggregate-keyword knowledge.
_AGG_PRESENCE_TOKENS = (
    "SUM(", "COUNT(", "AVG(", "MIN(", "MAX(", "STDDEV(", "VARIANCE(",
    "MEDIAN(", "MEASURE(", "ANY_VALUE(",
)


def is_aggregate_present(sql: str) -> bool:
    """True if an aggregate function call or window `OVER` clause appears
    ANYWHERE in `sql` -- presence-based, not "the outermost AST node is an
    aggregate call". A cross-measure ref like
    `CASE WHEN ANY_VALUE(category_quantity) = 0 THEN 0 ELSE MEASURE(quantity) /
    NULLIF(ANY_VALUE(category_quantity), 0) END` already aggregates via its
    resolved MEASURE()/ANY_VALUE() refs even
    though its own outermost node is `safe_divide`/`CASE`, neither of
    which is itself an aggregate function -- this distinguishes that case
    (already aggregated, leave as-is) from a bare `safe_divide` over two
    RAW physical-column refs (no aggregate anywhere, must be wrapped).
    """
    if not sql:
        return False
    if " OVER " in sql or "OVER(" in sql:
        return True
    return any(token in sql for token in _AGG_PRESENCE_TOKENS)


# aggregation property -> Databricks aggregate keyword, for wrapping a
# no-aggregate formula-measure expr. Mirrors mv_emit.py's own
# `_PROP_AGG_TO_DBX` (kept as a separate copy here, not imported, to avoid a
# mv_emit_sql.py -> mv_emit.py dependency; both derive from this module's own
# AGG_MAP, the shared source of truth).
_WRAP_AGG_TO_DBX = {
    "SUM": AGG_MAP["sum"], "COUNT": AGG_MAP["count"], "AVERAGE": AGG_MAP["average"],
    "AVG": AGG_MAP["avg"], "MIN": AGG_MAP["min"], "MAX": AGG_MAP["max"],
    "STD_DEVIATION": AGG_MAP["stddev"], "STDDEV": AGG_MAP["stddev"],
    "VARIANCE": AGG_MAP["variance"],
}


def wrap_in_aggregation(sql: str, aggregation: str | None) -> str:
    """Wrap `sql` in the Databricks aggregate keyword for `aggregation`
    (ThoughtSpot's `properties.aggregation`, default SUM) -- the same AGG
    semantics `mv_emit._physical_measure_expr` applies to a physical column's
    dot-path, generalized here to any already-translated SQL string.
    """
    agg = (aggregation or "SUM").upper()
    if agg == "COUNT_DISTINCT":
        return f"COUNT(DISTINCT {sql})"
    dbx_agg = _WRAP_AGG_TO_DBX.get(agg)
    if dbx_agg is None:
        raise UntranslatableError(f"unknown aggregation {aggregation!r} on formula measure")
    return f"{dbx_agg}({sql})"


def wrap_measure_if_needed(sql: str, aggregation: str | None) -> str:
    """Convenience combinator over the two helpers above: wrap `sql` in
    `aggregation` only when it has no aggregate present already; otherwise
    return it unchanged. Lets mv_emit.emit_measure's formula branch stay a
    single call while `is_aggregate_present`/`wrap_in_aggregation` remain
    independently unit-testable.
    """
    return sql if is_aggregate_present(sql) else wrap_in_aggregation(sql, aggregation)
