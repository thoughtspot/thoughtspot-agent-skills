"""Find the date-format argument of each format call in a ThoughtSpot formula expression.

A call is a function name from FORMAT_FUNCTIONS, in any letter case, followed by `(`, in
formula code: text inside a string literal (`'to_date ( x , ''yyyy'' )'`, the SQL of a
`sql_string_op`) or inside a `[column]` reference is not code, so a name there is not a
call. Arguments are split at commas outside nested parentheses, literals and references.

Literals and references come from `refs.split_literals` and `refs.REF_GRAMMAR`, the
grammar the formula scanners share. `fmt` is the text ThoughtSpot reads from the literal
(`formula_text.ts_literal_token_text`, live-verified, BL-365): a doubled quote inside a
single-quoted literal stays two quotes, and a backslash followed by a character reads as
that character, in either quote style. `start` and `end` locate the argument in the
expression, so a caller can rewrite that one occurrence and no other.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from ts_cli.formula_text import ts_literal_token_text
from ts_cli.formula_translate.refs import REF_GRAMMAR, split_literals

# Function -> 0-based index of its format argument. Must name the same functions as
# rules._FORMATTING | rules._PARSING: rules.rate() has no direction for any other.
FORMAT_FUNCTIONS = {"to_date": 1, "to_string": 1}

_CALL = re.compile(r"\b(" + "|".join(FORMAT_FUNCTIONS) + r")\s*\(", re.IGNORECASE)
_REF = re.compile(REF_GRAMMAR)

_CODE, _LITERAL, _REFERENCE = "code", "literal", "reference"

# One piece of an expression: (kind, text, offset of the text in the expression).
_Piece = Tuple[str, str, int]


@dataclass
class FormatCall:
    func: str                 # lower case, a key of FORMAT_FUNCTIONS
    fmt: Optional[str]        # the text ThoughtSpot reads from the literal, when the
                              # argument is exactly one string literal
    literal: Optional[str]    # that literal as written, quotes included
    arg_text: str             # the format argument as written
    start: int                # offsets in the expression of the literal; when the argument
    end: int                  # is not a literal, of the argument without outer whitespace


def _pieces(expr: str) -> List[_Piece]:
    """``expr`` as pieces: code, a string literal, or a `[column]` reference."""
    out: List[_Piece] = []
    offset = 0
    for is_literal, seg in split_literals(expr):
        if is_literal:
            out.append((_LITERAL, seg, offset))
        else:
            pos = 0
            for m in _REF.finditer(seg):
                if m.start() > pos:
                    out.append((_CODE, seg[pos:m.start()], offset + pos))
                out.append((_REFERENCE, m.group(0), offset + m.start()))
                pos = m.end()
            if pos < len(seg):
                out.append((_CODE, seg[pos:], offset + pos))
        offset += len(seg)
    return out


def _arguments(pieces: List[_Piece], index: int,
               start: int) -> Optional[List[List[_Piece]]]:
    """The arguments of the call whose `(` ends at ``start`` in code piece ``index``,
    each as its pieces; None when the call is never closed."""
    args: List[List[_Piece]] = [[]]
    depth = 1
    for i in range(index, len(pieces)):
        kind, text, offset = pieces[i]
        if kind != _CODE:
            args[-1].append(pieces[i])
            continue
        chunk_start = start if i == index else 0
        for j in range(chunk_start, len(text)):
            ch = text[j]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args[-1].append((_CODE, text[chunk_start:j], offset + chunk_start))
                    return args
            elif ch == "," and depth == 1:
                args[-1].append((_CODE, text[chunk_start:j], offset + chunk_start))
                args.append([])
                chunk_start = j + 1
        args[-1].append((_CODE, text[chunk_start:], offset + chunk_start))
    return None


def _format_call(func: str, arg: List[_Piece]) -> FormatCall:
    arg_text = "".join(text for _, text, _ in arg)
    meaningful = [p for p in arg if not (p[0] == _CODE and not p[1].strip())]
    if len(meaningful) == 1 and meaningful[0][0] == _LITERAL:
        _, literal, offset = meaningful[0]
        return FormatCall(func, ts_literal_token_text(literal), literal, arg_text,
                          offset, offset + len(literal))
    stripped = arg_text.strip()
    start = arg[0][2] + len(arg_text) - len(arg_text.lstrip()) if stripped else arg[0][2]
    return FormatCall(func, None, None, arg_text, start, start + len(stripped))


def find_format_calls(expr: str) -> List[FormatCall]:
    """Every format call in ``expr`` that has a format argument, in order of appearance.
    A call without one (`to_string ( [n] )`) or never closed is skipped."""
    pieces = _pieces(expr)
    calls: List[FormatCall] = []
    for index, (kind, text, _) in enumerate(pieces):
        if kind != _CODE:
            continue
        for m in _CALL.finditer(text):
            func = m.group(1).lower()
            args = _arguments(pieces, index, m.end())
            position = FORMAT_FUNCTIONS[func]
            if args is None or len(args) <= position:
                continue
            calls.append(_format_call(func, args[position]))
    return calls
