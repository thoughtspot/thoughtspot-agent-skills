"""How the merge compares two formula expressions (design: "Matching"; review finding C2).
Pure functions, stdlib plus two ts_cli helpers.

`snowflake_ops.normalise_expr` collapses spacing and lowercases everything outside `[...]`,
`{...}` and double-quoted text. ThoughtSpot writes string literals in single quotes, so on
its own it reads `'Open'` and `'OPEN'`, or `'New  York'` and `'New York'`, as the same
expression, while the warehouse compares them as different strings. Here every string
literal (`formula_translate.refs.split_literals`: either quote, `''` and backslash escapes,
and no literal opened by a quote inside a `[...]` reference) is kept verbatim, then the rest
goes through `normalise_expr` unchanged.
"""
from __future__ import annotations

import re

from ts_cli.formula_translate.refs import split_literals
from ts_cli.snowflake_ops import normalise_expr

# A `{...}` token, which normalise_expr keeps verbatim; NUL never occurs in formula text.
_SLOT = "{\x00%d\x00}"
_SLOT_RE = re.compile("\\{\x00(\\d+)\x00\\}")


def normalise_formula_expr(value) -> str | None:
    """The text two expressions are compared on, or None when `value` is not a non-blank
    string. Equal results mean the same expression; the result is never formula text."""
    if not isinstance(value, str) or not value.strip():
        return None
    literals: list[str] = []
    parts = []
    for is_literal, text in split_literals(value):
        if is_literal:
            parts.append(_SLOT % len(literals))
            literals.append(text)
        else:
            parts.append(text)
    out = normalise_expr("".join(parts))
    return _SLOT_RE.sub(lambda m: literals[int(m.group(1))], out)
