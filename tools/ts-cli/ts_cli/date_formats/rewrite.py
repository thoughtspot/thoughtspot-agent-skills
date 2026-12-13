"""Rewrite formula expressions in exported TML text, leaving every other byte as exported.

A user imports the corrected file by hand, so it must differ from the export only in the
formulas the scan corrects. The text is therefore never parsed and dumped again (that would
reorder keys and requote values): each edited `expr` scalar is replaced in place, in the
YAML style it was written in, and the result is parsed back and compared with the original
parse. When a scalar cannot be written back faithfully, or the comparison finds any other
difference, the object is refused with a reason and no text is returned.

A site is a formula `locate.formula_sites` reads, identified by `(formula_id, viz_id,
cohort_name)`. Its span is taken from the YAML node that holds its `expr`, so an identical
expression anywhere else in the document is never touched.

How each style is written back:

- plain, single-quoted, double-quoted: on one line, however many lines the original took;
- literal (`|`) and folded (`>`) block scalars: the header line as exported, the content at
  the original indentation, and the blank lines after it kept.

Refused, with a reason: an anchor, alias or tag on the scalar; a block scalar with an
explicit indentation indicator (`|2`); a value the style cannot hold (a line break in a
plain or single-quoted scalar, a folded line that starts with white space, a block whose
first line starts with a space, trailing line breaks the chomping indicator cannot give);
and a mapping that repeats a key, anywhere in the document.
"""
from __future__ import annotations

import dataclasses
import difflib
import re
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import yaml

from ts_cli.date_formats.locate import FormulaSite, formula_sites
from ts_cli.date_formats.yaml_text import SafeLoader
from ts_cli.date_formats.yaml_text import load as load_yaml
from ts_cli.formula_translate.refs import split_literals

_CHANGED_MORE = "rewrite changed more than the formula"
_SHARED_NODE = ("its expression is one YAML node used in more than one place (an anchor, "
                "alias or merge key), so rewriting it would change every place")

# Characters a YAML scalar can hold as written on one line: tab and the printable set, less
# the line breaks NEL, LS and PS and the byte-order mark.
_ONE_LINE = re.compile(
    "[\t\x20-\x7E\xA0-\u2027\u202A-\uD7FF\uE000-\uFEFE\uFF00-\uFFFD\U00010000-\U0010FFFF]*")
_BLOCK_HEADER = re.compile(r"([|>])([+-]?)([0-9]?)([+-]?)")
_ANCHOR_OR_TAG = "its YAML value carries an anchor, alias or tag"


@dataclass(frozen=True)
class Edit:
    formula_id: str
    viz_id: Optional[str]
    cohort_name: Optional[str]
    old_expr: str
    new_expr: str


# ---------------------------------------------------------------------------
# Format literals inside one expression
# ---------------------------------------------------------------------------

def _segments(expr: str) -> List[Tuple[bool, int, int]]:
    """(is_literal, start, end) for each piece of ``expr``, as split_literals reads it."""
    out, offset = [], 0
    for is_literal, text in split_literals(expr):
        out.append((is_literal, offset, offset + len(text)))
        offset += len(text)
    return out


def replace_format_literals(expr: str, swaps: List[Tuple[int, int, str]]) -> str:
    """``expr`` with each ``(start, end, new_literal)`` swap applied.

    ``expr[start:end]`` must be one whole string literal of ``expr`` (a `FormatCall`'s
    ``start``/``end``), and ``new_literal`` one string literal as written, quotes included
    (``ts_string_literal(replacement)``). Swaps are applied by position, never by text, so
    another literal with the same text stays. Raises ValueError for overlapping spans, a
    span that is not a literal, a new value that is not one literal, or a new literal that
    would read as one with the text beside it."""
    ordered = sorted(swaps, key=lambda s: (s[0], s[1]))
    for (_, end, _), (start, _, _) in zip(ordered, ordered[1:]):
        if start < end:
            raise ValueError(f"format literal spans overlap at offset {start}")
    segments = _segments(expr)
    literal_spans = {(start, end) for is_literal, start, end in segments if is_literal}
    for start, end, new_literal in ordered:
        if (start, end) not in literal_spans:
            raise ValueError(f"expr[{start}:{end}] is not a quoted literal: {expr[start:end]!r}")
        if split_literals(new_literal) != [(True, new_literal)]:
            raise ValueError(f"{new_literal!r} is not one quoted literal")
    out = expr
    for start, end, new_literal in reversed(ordered):
        out = out[:start] + new_literal + out[end:]
    new = {(start, end): literal for start, end, literal in ordered}
    pieces = [(is_literal, new.get((start, end), expr[start:end]))
              for is_literal, start, end in segments]
    if split_literals(out) != pieces:
        raise ValueError("a new literal would run into the text beside it")
    return out


# ---------------------------------------------------------------------------
# Reading the text with node positions
# ---------------------------------------------------------------------------

class _Located(str):
    """A string scalar, with the span and style of the YAML node it was read from."""
    start: int
    end: int
    style: Optional[str]


class _Loader(SafeLoader):
    """The scan's safe loader (yaml_text.py: a plain `=` is a string), keeping each
    string's node span and refusing a repeated key."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise yaml.constructor.ConstructorError(
                None, None, "a mapping repeats a key", node.start_mark)
        return mapping


def _construct_str(loader: _Loader, node: yaml.ScalarNode) -> _Located:
    value = _Located(loader.construct_scalar(node))
    value.start, value.end, value.style = node.start_mark.index, node.end_mark.index, node.style
    return value


_Loader.add_constructor("tag:yaml.org,2002:str", _construct_str)


def _load(text: str) -> Any:
    loader = _Loader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _yaml_error(exc: yaml.YAMLError) -> str:
    problem = getattr(exc, "problem", None) or str(exc)
    mark = getattr(exc, "problem_mark", None)
    return f"{problem} (line {mark.line + 1})" if mark is not None else problem


def _lines(text: str) -> List[str]:
    """``text`` as lines split at `\\n` only, each keeping its line break."""
    return re.findall(r"[^\n]*\n|[^\n]+\Z", text)


# ---------------------------------------------------------------------------
# Writing one value back in its style
# ---------------------------------------------------------------------------

def _one_line(text: str) -> bool:
    return _ONE_LINE.fullmatch(text) is not None


def _plain(value: str) -> Tuple[Optional[str], Optional[str]]:
    why = "the corrected expression cannot be written as a plain YAML scalar"
    if not _one_line(value):
        return None, why
    try:
        reads_back = load_yaml("k: " + value) == {"k": value}
    except yaml.YAMLError:
        reads_back = False
    return (value, None) if reads_back else (None, why)


def _single(value: str) -> Tuple[Optional[str], Optional[str]]:
    if not _one_line(value):
        return None, ("a single-quoted YAML scalar cannot hold a line break or a control "
                      "character on one line")
    return "'" + value.replace("'", "''") + "'", None


def _double(value: str) -> Tuple[Optional[str], Optional[str]]:
    written = yaml.dump(str(value), Dumper=yaml.SafeDumper, default_style='"',
                        width=sys.maxsize, allow_unicode=True)
    written = written[:-1] if written.endswith("\n") else written
    if not written.startswith('"') or "\n" in written:
        return None, "the corrected expression cannot be written as one double-quoted line"
    return written, None


def _chomp(value: str, chomp: str) -> Tuple[Optional[str], int]:
    """(the value without the line breaks the chomping indicator adds, how many it adds);
    (None, 0) when the indicator cannot give the value's trailing line breaks."""
    body = value.rstrip("\n")
    trailing = len(value) - len(body)
    fits = {"-": trailing == 0, "": trailing == 1, "+": trailing >= 1}[chomp]
    return (body, trailing) if fits and body else (None, 0)


def _literal_lines(body: str) -> Tuple[Optional[List[str]], Optional[str]]:
    lines = body.split("\n")
    if not all(_one_line(line) for line in lines):
        return None, ("a literal block scalar (|) cannot hold a control character or a line "
                      "break other than \\n")
    if next(line for line in lines if line).startswith(" "):
        return None, "a literal block scalar (|) whose first line starts with a space"
    return lines, None


def _folded_lines(body: str) -> Tuple[Optional[List[str]], Optional[str]]:
    """Content lines that fold back to ``body``: n line breaks between two lines are
    written as n empty lines (one line break alone would fold into a space)."""
    lines: List[str] = []
    for i, part in enumerate(re.split(r"(\n+)", body)):
        if i % 2:
            lines.extend([""] * len(part))
        elif part:
            if part[0] in " \t":
                return None, ("a folded block scalar (>) cannot hold a line that starts "
                              "with white space")
            if not _one_line(part):
                return None, ("a folded block scalar (>) cannot hold a control character "
                              "or a line break other than \\n")
            lines.append(part)
    return lines, None


def _content_indent(body: str) -> Optional[int]:
    """The indentation of a block scalar's first content line."""
    for line in _lines(body):
        text = line.rstrip("\r\n")
        if text.strip(" "):
            return len(text) - len(text.lstrip(" "))
    return None


def _trailer(body: str, indent: int) -> str:
    """The empty lines that end a block scalar's span: not content unless kept (`+`)."""
    lines = _lines(body)
    empty = re.compile(" {0,%d}\r?\n" % indent)
    k = len(lines)
    while k and empty.fullmatch(lines[k - 1]):
        k -= 1
    return "".join(lines[k:])


def _block_header(header: str) -> Tuple[Optional[str], Optional[str]]:
    """(the chomping indicator: "-", "+" or "", None) from a block scalar's header line;
    or (None, why)."""
    match = _BLOCK_HEADER.match(header)
    if not header or match is None:
        return None, "its block scalar header could not be read"
    if match.group(3) or (match.group(2) and match.group(4)):
        return None, "a block scalar with an explicit indentation indicator is not rewritten"
    return match.group(2) or match.group(4), None


def _block(span: str, style: str, value: str) -> Tuple[Optional[str], Optional[str]]:
    header_end = span.find("\n") + 1
    header, body = span[:header_end], span[header_end:]
    chomp, why = _block_header(header)
    if chomp is None:
        return None, why
    indent = _content_indent(body)
    if indent is None:
        return None, "its block scalar has no content line"
    content, trailing = _chomp(value, chomp)
    if content is None:
        return None, ("the block scalar's chomping indicator cannot give the corrected "
                      "expression's trailing line break")
    lines, why = (_literal_lines if style == "|" else _folded_lines)(content)
    if lines is None:
        return None, why
    brk = "\r\n" if header.endswith("\r\n") else "\n"
    written = header + "".join((" " * indent + line if line else "") + brk for line in lines)
    if chomp == "+":
        return written + brk * (trailing - 1), None
    return written + _trailer(body, indent), None


def _emit(text: str, expr: _Located, value: str) -> Tuple[Optional[str], Optional[str]]:
    """``value`` written in the style of the scalar ``expr``, to replace
    ``text[expr.start:expr.end]``; or (None, why)."""
    span = text[expr.start:expr.end]
    if span[:1] in ("&", "!", "*") or (expr.style is not None and span[:1] != expr.style):
        return None, _ANCHOR_OR_TAG
    if expr.style is None:
        return _plain(value)
    if expr.style == "'":
        return _single(value)
    if expr.style == '"':
        return _double(value)
    return _block(span, expr.style, value)


# ---------------------------------------------------------------------------
# Applying edits
# ---------------------------------------------------------------------------

def _key(site: FormulaSite) -> Tuple[str, Optional[str], Optional[str]]:
    return site.formula_id, site.viz_id, site.cohort_name


def _label(formula_id: str, viz_id: Optional[str], cohort_name: Optional[str]) -> str:
    out = f"formula {formula_id!r}"
    if cohort_name is not None:
        out += f" in Set {cohort_name!r}"
    if viz_id is not None:
        out += f" in visualization {viz_id!r}"
    return out


# One planned replacement: (the expr scalar, its new text, the edit).
_Planned = Tuple[_Located, str, Edit]


def _site_for(edit: Edit, sites: List[FormulaSite]) -> Tuple[Optional[FormulaSite], str]:
    label = _label(edit.formula_id, edit.viz_id, edit.cohort_name)
    if edit.old_expr == edit.new_expr:
        return None, f"the edit to {label} changes nothing"
    matches = [s for s in sites if _key(s) == (edit.formula_id, edit.viz_id, edit.cohort_name)]
    if not matches:
        return None, f"{label} not found in the exported text"
    if len(matches) > 1:
        return None, f"{label} occurs {len(matches)} times in the exported text"
    if matches[0].expr != edit.old_expr:
        return None, f"{label} not found in the exported text with the expression scanned"
    return matches[0], label


def _plan(text: str, edits: List[Edit],
          sites: List[FormulaSite]) -> Tuple[Optional[List[_Planned]], Optional[str]]:
    planned: List[_Planned] = []
    seen = set()
    for edit in edits:
        key = (edit.formula_id, edit.viz_id, edit.cohort_name)
        if key in seen:
            return None, f"{_label(*key)} has more than one edit"
        seen.add(key)
        site, label = _site_for(edit, sites)
        if site is None:
            return None, label
        expr = site.expr
        assert isinstance(expr, _Located), "every string _Loader builds carries its span"
        written, why = _emit(text, expr, edit.new_expr)
        if written is None:
            return None, f"{label}: {why}"
        planned.append((expr, written, edit))
    planned.sort(key=lambda p: p[0].start)
    for (before, _, _), (after, _, edit) in zip(planned, planned[1:]):
        if after is before:
            return None, (f"{_label(edit.formula_id, edit.viz_id, edit.cohort_name)}: "
                          f"{_SHARED_NODE}")
        if after.start < before.end:
            return None, _CHANGED_MORE
    return planned, None


def _substitute(value: Any, intended: Dict[int, str]) -> Tuple[Any, int]:
    """``value`` with each intended expr object replaced by its new expression, and how
    many replacements were made."""
    if isinstance(value, _Located) and id(value) in intended:
        return intended[id(value)], 1
    if isinstance(value, dict):
        out, hits = {}, 0
        for k, v in value.items():
            out[k], n = _substitute(v, intended)
            hits += n
        return out, hits
    if isinstance(value, list):
        items = [_substitute(v, intended) for v in value]
        return [v for v, _ in items], sum(n for _, n in items)
    return value, 0


def _verify(doc: Any, sites: List[FormulaSite], new_text: str,
            intended: Dict[int, str]) -> Optional[str]:
    """None when ``new_text`` parses to ``doc`` with exactly the intended exprs changed."""
    try:
        new_doc = _load(new_text)
    except yaml.YAMLError as exc:
        return f"the rewritten TML does not parse: {_yaml_error(exc)}"
    new_sites = formula_sites(new_doc)
    if len(new_sites) != len(sites):
        return _CHANGED_MORE
    for old, new in zip(sites, new_sites):
        edited = id(old.expr) in intended
        want = intended[id(old.expr)] if edited else old.expr
        if edited and new.expr != want:
            return (f"{_label(*_key(old))}: the rewritten expression does not read back as "
                    "the corrected one")
        if dataclasses.replace(old, expr=want) != new:
            return _CHANGED_MORE
    expected, hits = _substitute(doc, intended)
    if hits != len(intended):
        # More hits than edits: an edited expr object also sits elsewhere, at another
        # site (which the per-site check above reads as edited too) or outside any
        # formula. Only this count catches it.
        return f"an edited formula: {_SHARED_NODE}"
    if expected != new_doc:
        return _CHANGED_MORE
    return None


def apply_edits(tml_text: str, edits: List[Edit]) -> Tuple[Optional[str], Optional[str]]:
    """``(new_text, None)``: ``tml_text`` with each edit's formula expression replaced and
    nothing else changed; or ``(None, reason)``, and no text, when any edit cannot be made
    exactly so. Every edit must name one formula site whose expression is its ``old_expr``,
    and change it."""
    if not edits:
        return None, "no formula edits to apply"
    try:
        doc = _load(tml_text)
    except yaml.YAMLError as exc:
        return None, f"the exported TML does not parse: {_yaml_error(exc)}"
    sites = formula_sites(doc)
    planned, reason = _plan(tml_text, edits, sites)
    if planned is None:
        return None, reason
    new_text = tml_text
    for expr, written, _ in reversed(planned):
        new_text = new_text[:expr.start] + written + new_text[expr.end:]
    reason = _verify(doc, sites, new_text, {id(e): edit.new_expr for e, _, edit in planned})
    return (None, reason) if reason else (new_text, None)


def unified_diff(old: str, new: str, name: str) -> str:
    """A unified diff from ``old`` to ``new``, with ``a/<name>`` and ``b/<name>`` headers;
    empty when the texts are equal."""
    out = []
    for line in difflib.unified_diff(_lines(old), _lines(new),
                                     fromfile=f"a/{name}", tofile=f"b/{name}"):
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)
