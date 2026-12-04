"""ThoughtSpot ``sql_*_op`` pass-throughs read in the to-direction (ThoughtSpot -> SQL).

The inverse of ``formula_common.sql_passthrough_call``, which writes them. A pass-through
is ``op ( "<template>" , arg0 , arg1 , … )``: the template is warehouse SQL whose ``{n}``
placeholders ThoughtSpot replaces with argument ``n``. The from-converters emit that form
(invariant PT2); a template with no arguments (``sql_double_op ( "PI()" )``) is the same
form with nothing bound.

The op names are the ones ``agents/shared/schemas/thoughtspot-formula-patterns.md``
("SQL Pass-Through Functions") documents; a test parses that table so the two cannot
drift. ``sql_number_op`` / ``sql_number_aggregate_op`` were rejected live (BL-335);
``sql_str_op`` / ``sql_datetime_op`` are not in the documented catalogue (audit 2026-12-03, 9.1).

Pure functions, stdlib only.
"""
from __future__ import annotations

import re

from ts_cli.formula_common import UntranslatableError

#: Row-level pass-throughs (PT1: reliable).
SCALAR_PASSTHROUGH_OPS = frozenset({
    "sql_string_op", "sql_int_op", "sql_double_op", "sql_bool_op",
    "sql_date_op", "sql_date_time_op",
})
#: Aggregate pass-throughs (PT1: interact with ThoughtSpot's query-time grouping).
AGGREGATE_PASSTHROUGH_OPS = frozenset({
    "sql_string_aggregate_op", "sql_int_aggregate_op", "sql_double_aggregate_op",
    "sql_date_aggregate_op", "sql_date_time_aggregate_op", "sql_bool_aggregate_op",
})

# no leading zero: how ThoughtSpot reads `{01}` is unverified
_PLACEHOLDER = re.compile(r"\{(0|[1-9][0-9]*)\}")
_QUOTES = "'\"`"


def bind_passthrough_template(fn: str, template: str, bound: list[str]) -> str:
    """``template`` with each ``{n}`` replaced by ``bound[n]``, the argument's SQL text.

    ``template`` is the text ThoughtSpot reads from the template literal. The scan is
    quote aware: text inside a ``'…'``, ``"…"`` or backtick span is copied unchanged
    (a backslash escapes the next character inside ``'…'`` and ``"…"``, as Databricks
    reads its string literals; inside backticks it is literal), and a bound argument is
    inserted verbatim, never re-scanned,
    so an argument holding a comma or a ``{1}`` stays as written.

    Refused (UntranslatableError) rather than guessed:

    * a brace inside a quoted span — whether ThoughtSpot substitutes a placeholder
      inside a SQL literal is unverified, and the from-direction never writes one
      (``sql_passthrough_call`` refuses a brace in a literal);
    * a brace outside a quoted span that is not a ``{n}`` placeholder (``{01}`` included —
      how ThoughtSpot reads a leading zero is unverified);
    * a placeholder with no bound argument, or a bound argument no placeholder uses;
    * an unterminated quoted span.
    """
    out: list[str] = []
    used: set[int] = set()
    quote: str | None = None
    i, n = 0, len(template)
    while i < n:
        ch = template[i]
        if quote:
            if ch in "{}":
                raise UntranslatableError(
                    f"{fn}: template {template!r} has a brace inside a quoted SQL literal "
                    "or identifier — whether ThoughtSpot substitutes a placeholder there "
                    "is unverified")
            out.append(ch)
            if ch == "\\" and quote != "`" and i + 1 < n:
                out.append(template[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in _QUOTES:
            quote = ch
        elif ch == "{":
            m = _PLACEHOLDER.match(template, i)
            if not m:
                raise UntranslatableError(
                    f"{fn}: template {template!r} has a brace that is not a {{n}} placeholder")
            k = int(m.group(1))
            if k >= len(bound):
                raise UntranslatableError(
                    f"{fn}: template {template!r} references {{{k}}} but binds "
                    f"{len(bound)} argument(s)")
            out.append(bound[k])
            used.add(k)
            i = m.end()
            continue
        elif ch == "}":
            raise UntranslatableError(
                f"{fn}: template {template!r} has a brace that is not a {{n}} placeholder")
        out.append(ch)
        i += 1
    if quote:
        raise UntranslatableError(f"{fn}: template {template!r} has an unterminated {quote}")
    unused = sorted(set(range(len(bound))) - used)
    if unused:
        raise UntranslatableError(
            f"{fn}: binds argument(s) {unused} the template {template!r} never references")
    return "".join(out)
