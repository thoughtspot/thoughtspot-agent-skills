"""DAX -> ThoughtSpot formula translation (safe subset + cluster-verified extensions).

Ported from the standalone Power BI converter (generate_tml.py). Pure functions, no I/O.
translate_dax(dax, home_table, home_cols, date_cols, measure_dax) -> (expr|None, status, note);
expr is None for NEEDS REVIEW (caller preserves the original DAX). Verified on-cluster:
CALCULATE(<agg>, FILTER) -> sum_if; CALCULATE(m, ALL(col)) -> group_aggregate; measure/
calc-column refs -> [formula_<name>] id-refs (name-refs do not resolve on import);
ROUND-increment semantics; 2-arg CEILING/FLOOR; DATE subtraction -> diff_days.
"""
from __future__ import annotations

import bisect
import re

from ts_cli.formula_common import sql_digits_to_ts_increment, wrap_passthrough_calls
from ts_cli.formula_translate.refs import REF_GRAMMAR
from ts_cli.formula_text import sql_std_literal, ts_finalize_formula

# Presence of any of these makes the whole measure NEEDS REVIEW: they manipulate
# filter context / iterate / do time intelligence and have no 1:1 TS formula.
_DAX_REVIEW = {
    "calculate", "calculatetable", "filter", "all", "allexcept", "allselected",
    "removefilters", "keepfilters", "earlier", "earliest", "sumx", "averagex",
    "minx", "maxx", "countx", "rankx", "addcolumns", "summarize", "summarizecolumns",
    "topn", "values", "distinct", "related", "relatedtable", "userelationship",
    "totalytd", "totalqtd", "totalmtd", "datesytd", "datesqtd", "datesmtd",
    "sameperiodlastyear", "dateadd", "datediff", "parallelperiod", "previousmonth",
    "previousyear", "previousquarter", "previousday", "nextmonth", "nextyear",
    "lastdate", "firstdate", "startofyear", "endofyear", "startofmonth",
    "endofmonth", "var", "return", "switch",
}

# DAX function -> ThoughtSpot function (1:1, deterministic).
#
# BL-171: every value here must be a ThoughtSpot function that EXISTS, or a
# _PASSTHROUGH key (an intermediate marker rewritten before emission). The
# previous map emitted bare `trim`, `upper`, `lower`, `hour`, `minute`,
# `second` and `unique_count`, none of which the formula parser accepts — each
# is rejected with `Search did not find "<fn> ("`, error_code 14516
# (live-verified 2026-07-30, se-thoughtspot). `month` existed but returns the
# month NAME; DAX MONTH() is numeric, so the target is `month_number`.
_DAX_FUNC = {
    "sum": "sum", "average": "average", "min": "min", "max": "max",
    "count": "count", "counta": "count",
    # DISTINCTCOUNTNOBLANK skips BLANK, as `unique count` (SQL count(DISTINCT)) skips
    # NULL. DISTINCTCOUNT counts BLANK as one more value, so it is expanded first
    # (_distinctcount_repl) into this plus a has-blank term (BL-540).
    "distinctcountnoblank": "unique count",
    "abs": "abs", "round": "round", "int": "floor",  # DAX INT rounds toward -inf = floor.
    # NB: DAX TRUNC truncates toward zero (TRUNC(-2.5) = -2), which floor gets wrong for
    # negatives; there is no 1:1 ThoughtSpot equivalent, so TRUNC is left unmapped and flagged.
    "ceiling": "ceil", "floor": "floor",
    "sqrt": "sqrt", "exp": "exp", "power": "pow", "mod": "mod", "sign": "sign",
    "year": "year", "month": "month_number", "day": "day",
    "hour": "hour_of_day", "quarter": "quarter_number",
    # MINUTE / SECOND are deliberately absent: ThoughtSpot has no minute or
    # second extractor, and the warehouse dialect isn't known at this layer, so
    # a sql_int_op template would be a guess. They flag as unmapped instead.
    "upper": "upper", "lower": "lower", "len": "strlen", "trim": "trim",
    "isblank": "isnull",
}

# Functions with NO ThoughtSpot equivalent: marker (lowercase, as produced by
# _DAX_FUNC) -> (sql_*_op, SQL template, arity). Rewritten by
# wrap_passthrough_calls after name mapping, so the marker never reaches an
# emitted formula. Templates are double-quoted, per
# thoughtspot-formula-patterns.md § SQL Pass-Through.
_PASSTHROUGH = {
    "upper": ("sql_string_op", "UPPER({0})", 1),
    "lower": ("sql_string_op", "LOWER({0})", 1),
    "trim": ("sql_string_op", "TRIM({0})", 1),
}

_FUNC_CALL = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\(")  # incl. dotted names (PERCENTILE.INC)
# Table[Column] or 'Table Name'[Column] -> capture (table, column). Unquoted
# DAX table names have no spaces (only the quoted form may), so the bare branch
# is \w-only: this stops it from swallowing a preceding keyword (e.g. "then x[c]").
# A quoted table name escapes an apostrophe by doubling it ('Bob''s Sales'[x]), so it is
# read by a linear scanner (dax_col_refs), not a regex: a regex quoted branch is either
# blind to '' (BL-369) or quadratic on a long run of apostrophes (#583 review).
_IDENT = re.compile(r"[A-Za-z_]\w*")
# DAX keywords and operator words: `NOT [Flag]` is NOT applied to a measure, never a table
# named NOT (BL-375 -- read as one, it dropped the NOT and flipped the boolean).
_DAX_KEYWORDS = frozenset({"not", "and", "or", "in", "var", "return", "true", "false",
                           "then", "else"})
_COL_AFTER = re.compile(r"\s*\[([^\]]+)\]")
# A bare measure reference: [Measure Name] not preceded by a table token.
_MEASURE_REF = re.compile(r"(?<![\w'\]])\[([^\]]+)\]")


def _quote_end(src: str, i: int) -> int:
    """Index of the quote closing the one at ``i`` (a doubled quote is an escape), or
    ``len(src)`` when unterminated."""
    q, j, n = src[i], i + 1, len(src)
    while j < n:
        if src[j] == q:
            if j + 1 < n and src[j + 1] == q:
                j += 2
                continue
            return j
        j += 1
    return n


def dax_col_refs(src: str) -> list[tuple[int, int, str, str]]:
    """Every qualified column reference in DAX ``src``: ``(start, end, table, column)``
    for ``Table[Col]`` and ``'Table Name'[Col]`` (``''`` unescaped to ``'``). Linear:
    one pass, skipping "string" literals and bare ``[Col]`` brackets. The single reader of
    DAX table qualifiers, shared with the ``ts formula translate`` adapter (BL-369)."""
    refs: list[tuple[int, int, str, str]] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == '"':
            ref, i = None, _quote_end(src, i) + 1
        elif c == "'":
            ref, i = _quoted_table_ref(src, i)
        elif c == "[":
            k = src.find("]", i)
            ref, i = None, (n if k < 0 else k + 1)
        elif _ident_start(src, i):
            ref, i = _bare_table_ref(src, i)
        else:
            ref, i = None, i + 1
        if ref:
            refs.append(ref)
    return refs


def _ident_start(src: str, i: int) -> bool:
    c = src[i]
    return (c.isalpha() or c == "_") and not (i and (src[i - 1].isalnum() or src[i - 1] == "_"))


def _quoted_table_ref(src: str, i: int):
    """(ref or None, next index) for the ``'…'`` at ``i``."""
    j = _quote_end(src, i)
    name = src[i + 1:j].replace("''", "'")
    m = _COL_AFTER.match(src, j + 1) if j < len(src) and name else None
    if m:
        return (i, m.end(), name, m.group(1)), m.end()
    return None, j + 1


def _bare_table_ref(src: str, i: int):
    """(ref or None, next index) for the identifier starting at ``i``."""
    ident = _IDENT.match(src, i)
    if ident is None:              # a non-ASCII letter: not a DAX table name start
        return None, i + 1
    if ident.group(0).lower() in _DAX_KEYWORDS:
        return None, ident.end()
    m = _COL_AFTER.match(src, ident.end())
    if m:
        return (i, m.end(), ident.group(0), m.group(1)), m.end()
    return None, ident.end()


def _sub_col_refs(src: str, repl) -> str:
    """Replace each ``dax_col_refs`` span with ``repl(table, column)`` (None keeps it)."""
    out, pos = [], 0
    for start, end, table, col in dax_col_refs(src):
        new = repl(table, col)
        if new is not None:
            out.append(src[pos:start])
            out.append(new)
            pos = end
    out.append(src[pos:])
    return "".join(out)


def _opaque_end(s: str, i: int) -> int:
    """Index just past the "string", 'table name' or [column] opening at ``i``: text the
    argument splitter and paren matcher must not read as structure. DAX doubles the
    closing character to escape it (``""``, ``''``, ``]]``); brackets do not nest."""
    if s[i] != "[":
        return _quote_end(s, i) + 1
    j, n = i + 1, len(s)
    while j < n:
        if s[j] == "]":
            if j + 1 < n and s[j + 1] == "]":
                j += 2
                continue
            return j + 1
        j += 1
    return n


def _opaque_spans(s: str, protect: str = "\"'["):
    """``(start, end)`` of each span in ``s`` opened by a character in ``protect``: a
    "string", a 'table name' or a [column]/[reference].

    The scan always steps over all three openings (so a ``'`` inside ``[Bob's col]`` is
    not read as a quote) and reports only the ones asked for, because the passes below
    protect different subsets: a bare-``[name]`` rewrite has to see brackets while
    skipping literals, and an operator rewrite has to skip both."""
    spans, i, n = [], 0, len(s)
    while i < n:
        if s[i] in "\"'[":
            j = _opaque_end(s, i)
            if s[i] in protect:
                spans.append((i, j))
            i = j
        else:
            i += 1
    return spans


def _span_end_holding(spans, starts, pos: int):
    """The end of the ``_opaque_spans`` span holding ``pos``, or None when ``pos`` is
    outside every span (``starts`` is their start offsets). Bisected, not scanned.

    The lookup is cheap; the search around it is not always linear. ``_finditer_outside``
    resumes at a span's end, so a pattern that can start inside a span and run far
    (``_BRACKET_REF`` over many ``'['`` literals and no ``]``) rescans the text after it:
    16,000 such literals take about 0.1s, four times as long per doubling. Harmless at the
    size of a real measure."""
    k = bisect.bisect_right(starts, pos) - 1
    return spans[k][1] if k >= 0 and pos < spans[k][1] else None


def _finditer_outside(pattern, s: str, protect: str = "\"'["):
    """Every ``pattern`` match in ``s``, left to right, that starts outside the
    ``_opaque_spans`` spans. Offsets are into ``s``, so a caller can slice around them.

    A match that starts inside a span is dropped and the search RESUMES AT THE SPAN'S END,
    not at the match's. A match can run out of a span: ``\\[([^\\]]+)\\]`` from the ``[``
    inside ``'['`` reaches the ``]`` of the ``[Amount]`` after it, and ``DAX_STRING`` from
    the ``"`` inside ``T[a"b]`` reaches the opening quote of the next literal. Skipping the
    whole match left that real reference or literal unrewritten (BL-611 review). The
    pattern still runs against the whole string, so a lookaround sees the character on the
    other side of a span's edge."""
    spans = _opaque_spans(s, protect)
    starts = [a for a, _b in spans]
    out, pos, n = [], 0, len(s)
    while pos <= n:
        m = pattern.search(s, pos)
        if m is None:
            break
        end = _span_end_holding(spans, starts, m.start())
        if end is not None:
            pos = end
            continue
        out.append(m)
        pos = m.end() if m.end() > m.start() else m.end() + 1
    return out


def _sub_outside(pattern, repl, s: str, protect: str = "\"'["):
    """``pattern.sub(repl, s)`` over the matches ``_finditer_outside`` keeps: text inside
    an ``_opaque_spans`` span is left as written.

    A regex run over the whole expression reaches inside a string literal and a column
    name, and each such rewrite changes what the formula MEANS: ``"a && b"`` compared as
    ``'a and b'``, ``"[Amount]"`` as ``'[Fact::Amount]'``, ``T[NOT]`` read as ``[T::not]``
    (BL-611). So the regex passes in ``translate_dax`` go through this or
    ``_finditer_outside``. Passes with scanners of their own (``_sub_col_refs``,
    ``_split_args``, ``wrap_passthrough_calls``, ``in_set_reason``, the gated parser,
    ``ts_finalize_formula``) skip quoted text their own way. The CALCULATE rewrites'
    locator does not skip it; ``_split_reads_differently`` guards it instead (BL-675).
    ``_opaque_spans`` does not know DAX comments, so ``translate_dax`` refuses a measure
    that carries one (``_comment_reason``)."""
    out, pos = [], 0
    for m in _finditer_outside(pattern, s, protect):
        out.append(s[pos:m.start()])
        out.append(repl(m) if callable(repl) else m.expand(repl))
        pos = m.end()
    out.append(s[pos:])
    return "".join(out)


def _split_args(s):
    """Split a function-call argument string on top-level commas (respecting
    nested parens, brackets and braces, and skipping quoted text). Returns the list of
    trimmed arg strings.

    Braces matter: DAX writes a value set as `T[Status] IN {"x","y"}`, and
    without tracking them the commas inside the set split it into arguments that are not
    arguments, so any CALCULATE carrying an IN-set is read wrongly. Quoted text matters
    for the same reason the other way round: a `{`, `)` or `,` inside a "string", a
    'table name' or a [column name] is not structure, and counting it mis-split
    `IF(T[c] = 1, "{", "b")`.
    """
    args, depth, cur, i, n = [], 0, [], 0, len(s)
    while i < n:
        ch = s[i]
        if ch in "\"'[":
            j = _opaque_end(s, i)
            cur.append(s[i:j])
            i = j
            continue
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        if ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    if cur or args:
        args.append("".join(cur).strip())
    return args


def _match_paren(s, open_idx):
    """Given index of a '(', return index of its matching ')' (or -1). A paren inside a
    "string", a 'table name' or a [column] is skipped, as in _split_args."""
    depth, i, n = 0, open_idx, len(s)
    while i < n:
        ch = s[i]
        if ch in "\"'[":
            i = _opaque_end(s, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parens_nest(body: str) -> bool:
    """True when every ``)`` in ``body`` closes an earlier ``(`` and none is left open.
    Equal counts are not enough: the earlier splitter read the ``)`` in ``T[a),(b]`` as
    closing, so the ``,`` after it split the call."""
    depth = 0
    for c in body:
        depth += (c == "(") - (c == ")")
        if depth < 0:
            return False
    return depth == 0


def _split_reads_differently(s: str) -> bool:
    """True when ``s`` holds something the quote-aware ``_split_args`` / ``_match_paren``
    read differently from the earlier splitter, which tracked neither braces nor quoted
    text and counted ``[`` and ``]`` as depth everywhere: a ``{`` ``}`` or a stray ``]``
    outside quotes, a ``,`` ``(`` ``)`` ``[`` or ``]`` inside a "string" or a 'table name',
    or a [column] whose parens do not nest, that holds a ``[`` or that uses a ``]]`` escape.
    A conservative superset: it may refuse a few inputs the old splitter also read
    correctly.

    The CALCULATE rewrites below were written against the old splitter, and a CALCULATE
    holding such text used to fail to split and fall to NEEDS REVIEW. Reading it correctly
    let ``_calc_approx`` see it, and that rewrite keeps only the first aggregate's argument,
    so ``CALCULATE(SUM(a) / SUM(b), T[s] IN {"x","y"})`` became ``sum_if(..., a)``. Such a
    CALCULATE stays NEEDS REVIEW, as before; the same loss on `=` filters, which the old
    splitter already let through, is BL-609."""
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch in "\"'[":
            j = _opaque_end(s, i)
            body = s[i + 1:j - 1]
            if ch == "[":
                if "]]" in s[i:j + 1] or "[" in body or not _parens_nest(body):
                    return True
            elif any(c in body for c in ",()[]"):
                return True
            i = j
            continue
        if ch in "{}]":
            return True
        i += 1
    return False


def _string_literals(src: str) -> list[str]:
    """Every "string" literal in ``src``, in order, skipping 'table names' and [columns]
    (a ``"`` inside ``T[a"b]`` is part of the name, which a bare regex would misread)."""
    out, i, n = [], 0, len(src)
    while i < n:
        if src[i] in "\"'[":
            j = _opaque_end(src, i)
            if src[i] == '"':
                out.append(src[i:j])
            i = j
        else:
            i += 1
    return out


def _calc_approx(args):
    """Approximate a 2-arg CALCULATE(<agg>, <filter>) as a conditional aggregation.
    Returns a DAX-ish `sum_if(cond, expr)` string (re-processed downstream) or None
    when the pattern isn't a simple agg+filter (e.g. wraps another measure)."""
    if len(args) != 2:
        return None                       # multiple filters / context transition: defer
    inner, filt = args[0].strip(), args[1].strip()
    if inner.startswith("(") and _match_paren(inner, 0) == len(inner) - 1:
        inner = inner[1:-1].strip()       # unwrap a paren added by reference inlining
    fm = re.match(r"(?i)FILTER\s*\(", filt)         # CALCULATE(agg, FILTER(table, cond))
    if fm:
        fc = _match_paren(filt, fm.end() - 1)
        fa = _split_args(filt[fm.end():fc]) if fc > 0 else []
        if len(fa) != 2:
            return None
        cond = fa[1]
    else:
        cond = filt                                  # CALCULATE(agg, <boolean>)
    sm = re.match(r"(?i)SUM\s*\(", inner)
    if sm:
        return f"sum_if({cond}, {inner[sm.end():_match_paren(inner, sm.end() - 1)]})"
    if re.match(r"(?i)COUNTROWS\s*\(", inner) or re.match(r"(?i)COUNTA?\s*\(", inner):
        return f"sum_if({cond}, 1)"                    # COUNT/COUNTA/COUNTROWS -> count rows meeting cond
    return None      # AVERAGE/MIN/MAX/measure-ref: not a safe 1-line approximation


def _refs_to_ids(dax, names, physical_cols=None):
    """Rewrite a DAX reference to another measure/calc-column as a ThoughtSpot
    formula-ID reference: [formula_<name>].

    ThoughtSpot resolves a sibling formula by its column id (formula_<name>), NOT by
    its display name -- a bare [Display Name] in a formula expression does not resolve
    (and a leading reserved word like 'Sum' is even mis-parsed as the agg keyword).
    Using the id keeps the measure dependency graph intact instead of inlining every
    definition: DIVIDE([Seps],[Actives]) -> [formula_Seps] / [formula_Actives], and
    SUM(Employee[isNewHire]) -> sum([formula_isNewHire]). Physical column refs
    ('Table'[Col] / Table[Col]) are NOT in `names`, so they fall through to dax_col_refs
    which qualifies them to [Table::Col]. Verified on-cluster 2026-06-29.

    A reference to a measure that itself fails to translate would dangle; build_model_tml
    cascades a NEEDS-REVIEW to dependents (see _cascade_flag) so the report stays honest."""
    physical_cols = physical_cols or set()
    out = dax
    for name in sorted((n for n in names if n), key=len, reverse=True):
        if name in physical_cols:
            # `name` collides with a physical column: only an UNqualified `[name]` is the
            # formula (a measure ref). A qualified `Table[name]` is the physical column and
            # is left for the dax_col_refs pass to qualify to [Table::name] -- so a physical
            # `Fact[Sales]` is not hijacked into `[formula_Sales]` when a measure `Sales` exists.
            pat = re.compile(r"(?<![\w'])\[" + re.escape(name) + r"\]")
        else:
            # a table-qualified 'T'[name] / T[name], then any bare [name]
            out = _sub_col_refs(out, lambda _t, c, name=name:
                                f"[formula_{name}]" if c == name else None)
            pat = re.compile(r"\[" + re.escape(name) + r"\]")
        out = _sub_outside(pat, lambda _m, name=name: "[formula_" + name + "]", out,
                           protect="\"'")
    return out


def _calc_all_to_group_agg(s):
    """Rewrite CALCULATE(m, ALL(col), ALL(col), ...) -> group_aggregate(m,
    query_groups() - {cols}, query_filters() - {cols}) -- ThoughtSpot's equivalent of
    DAX removing specific dimensions from filter context (verified on-cluster; it's how
    a "normalized" measure like TO % Norm = CALCULATE([TO %], ALL(Gender), ALL(Ethnicity))
    ports). Only fires when EVERY filter arg is ALL/REMOVEFILTERS/ALLSELECTED of a single
    column; otherwise returns s unchanged so other CALCULATE shapes are handled/flagged.
    The raw column refs (Table[Col]) are left for the later dax_col_refs pass to qualify."""
    out, guard = s, 0
    while guard < 50:
        guard += 1
        m = re.search(r"\bCALCULATE\s*\(", out, re.I)
        if not m:
            return out
        close = _match_paren(out, m.end() - 1)
        if close < 0 or _split_reads_differently(out[m.end():close]):
            return out
        args = _split_args(out[m.end():close])
        if len(args) < 2:
            return out
        cols, ok = [], True
        for a in args[1:]:
            am = re.match(r"(?i)\s*(ALL|REMOVEFILTERS|ALLSELECTED)\s*\(", a)
            fc = _match_paren(a, am.end() - 1) if am else -1
            inner = a[am.end():fc].strip() if fc > 0 else ""
            # only a single COLUMN ref (Table[Col]); ALL(<whole table>) has no "[" and is
            # a different semantic (remove all that table's cols) -> defer/flag, don't rewrite
            if not am or not inner or "," in inner or "[" not in inner:
                ok = False
                break
            cols.append(inner)
        if not ok:
            return out
        cset = ", ".join(cols)
        repl = ("group_aggregate(%s, query_groups() - {%s}, query_filters() - {%s})"
                % (args[0].strip(), cset, cset))
        out = out[:m.start()] + repl + out[close + 1:]
    return out


def _approx_calculate(s):
    """Rewrite every approximable CALCULATE in `s` to a conditional sum_if. Returns
    the rewritten string, or None if any CALCULATE is present but not approximable
    (so the caller leaves it to be flagged NEEDS REVIEW)."""
    out, guard = s, 0
    while guard < 50:
        guard += 1
        m = re.search(r"\bCALCULATE\s*\(", out, re.I)
        if not m:
            return out
        close = _match_paren(out, m.end() - 1)
        if close < 0 or _split_reads_differently(out[m.end():close]):
            return None
        repl = _calc_approx(_split_args(out[m.end():close]))
        if repl is None:
            return None
        out = out[:m.start()] + repl + out[close + 1:]
    return None


def _apply_calculate_rewrites(src, measure_dax, physical_cols=None):
    """id-refs + group_aggregate + sum_if rewrites, run before the review check.
    Returns (src, note_bits). See _refs_to_ids / _calc_all_to_group_agg / _approx_calculate."""
    note_bits = []
    # Both CALCULATE rewrites below are lossy by construction (BL-609), and were written
    # against a splitter that could not read a measure holding an IN set or a , ( ) inside
    # quoted text, which main therefore refused. Read over the WHOLE measure, not only the
    # CALCULATE body: an IN set beside the CALCULATE (`IF(x IN {...}, CALCULATE(a / b, ...))`)
    # otherwise let the rewrite keep only the numerator.
    unreadable = _split_reads_differently(src)
    # Sibling measure/calc-column refs -> [formula_<name>] id-refs (keeps the dependency
    # graph; TS resolves siblings by id, not display name).
    if measure_dax:
        src = _refs_to_ids(src, set(measure_dax), physical_cols)
    if unreadable:
        return src, note_bits
    # CALCULATE(m, ALL(col), ...) -> group_aggregate removing those dims (cluster-verified).
    ga = _calc_all_to_group_agg(src)
    if ga != src:
        src = ga
        note_bits.append("CALCULATE(ALL(dims)) -> group_aggregate removing those dims; verify vs Power BI")
    # CALCULATE(<agg>, FILTER(table, cond)) -> conditional sum_if.
    approx = _approx_calculate(src)
    if approx is not None and approx != src:
        src = approx
        note_bits.append("CALCULATE+FILTER approximated as a conditional sum_if; verify vs Power BI")
    return src, note_bits


_VAR_KEYWORD = re.compile(r"\bvar\b", re.I)
_RETURN_KEYWORD = re.compile(r"\breturn\b", re.I)


def _review_reason(src):
    """A NEEDS-REVIEW reason if src still holds a filter-context / time-intelligence /
    iterator construct (no 1:1 ThoughtSpot formula), else None."""
    funcs = [m.group(1).lower() for m in _finditer_outside(_FUNC_CALL, src)]
    bad = sorted({f for f in funcs if f in _DAX_REVIEW})
    if _finditer_outside(_VAR_KEYWORD, src) and _finditer_outside(_RETURN_KEYWORD, src):
        bad.append("VAR/RETURN")
    if bad:
        return ("contains " + ", ".join(sorted(set(bad))) +
                " (filter-context / time-intelligence / iterator) - rebuild by hand")
    return None


def _expand_functions(expr):
    """Expand argument-aware calls (OR/AND before IF; DIVIDE/ROUND/CEILING/FLOOR anywhere).
    Returns expr, or None if any call is unbalanced/unconvertible."""
    for fname, repl in (("DISTINCTCOUNT", _distinctcount_repl),
                        ("DIVIDE", _divide_repl), ("OR", _or_repl),
                        ("AND", _and_repl), ("IF", _if_repl), ("ROUND", _round_repl),
                        ("CEILING", _ceiling_repl), ("FLOOR", _floor_repl)):
        expr = _expand_calls(expr, fname, repl)
        if expr is None:
            return None
    return expr


# A DAX "double" string literal: no backslash escapes, "" is one embedded quote.
DAX_STRING = re.compile(r'"((?:[^"]|"")*)"')


def dax_string_value(m: re.Match) -> str:
    """The text a ``DAX_STRING`` match denotes. The single DAX literal decoder, shared
    with the gated-measure parser so neither invents its own escapes (BL-365)."""
    return m.group(1).replace('""', '"')


_PLAIN_INT = re.compile(r"0|-?[1-9]\d*")


def plain_int64(text: str) -> bool:
    """True when ``text`` is a plain integer DAX would print the same way as text (no
    sign but ``-``, no leading zero, no decimal point) and that fits DAX's 64-bit integer.
    DAX compares a mixed value set as text, converting each number to its own canonical
    form: ``1.50`` compares as ``"1.5"``, ``1.0`` and ``01`` as ``"1"``. Only a plain
    integer's text is the digits as written. Shared with the gated parser."""
    t = text.strip()
    return (len(t) <= 20 and bool(_PLAIN_INT.fullmatch(t))
            and -2 ** 63 <= int(t) <= 2 ** 63 - 1)


_DAX_OPERATORS = re.compile(r"<>|&&|\|\||\bNOT\b")
_DAX_OPERATOR_TEXT = {"<>": "!=", "&&": " and ", "||": " or ", "NOT": "not"}
_LONE_AMP = re.compile(r"(?<![&])&(?![&])")
_CONCATENATE = re.compile(r"\bCONCATENATE\s*\(", re.I)


def _normalize_operators(expr):
    """DAX string literals + operators -> ThoughtSpot. Returns (expr, concat_note|None)."""
    # DAX "double" string literals ("" is an embedded quote) -> SQL-standard 'single',
    # printed in ThoughtSpot's exact form at the end by ts_finalize_formula (BL-365).
    # Every rewrite here skips quoted text and [names] (BL-611): `"a && b"` is a value,
    # and `T[NOT]` names a column. A `"` inside a [name] or a 'table' opens no literal.
    expr = _sub_outside(DAX_STRING, lambda m: sql_std_literal(dax_string_value(m)), expr,
                        protect="'[")
    expr = _sub_outside(_DAX_OPERATORS, lambda m: _DAX_OPERATOR_TEXT[m.group(0)], expr)
    # a & b string concat is non-trivial; flag if a lone & remains.
    concat_note = ("string '&' concatenation left as-is; verify (use concat())"
                   if _finditer_outside(_LONE_AMP, expr) else None)
    expr = _sub_outside(_CONCATENATE, lambda _m: "concat(", expr)
    return expr, concat_note


def _map_known_functions(expr):
    """Rename known DAX functions to TS names, keep logical keywords / passthroughs, and
    flag any unknown function. Restores synthesized sentinels. Returns (expr|None, reason|None)."""
    # Logical keywords sit before '(' but are operators -> keep a space ("else (x)").
    _LOGICAL_KW = {"if", "then", "else", "and", "or", "not", "in"}
    # Synthesized fns (sum_if, diff_days, ...) + TS targets of _DAX_FUNC -> never flag.
    _PASS_FUNCS = ({"concat", "safe_divide", "sum_if", "count_if", "diff_days",
                    "group_aggregate", "query_groups", "query_filters"}
                   | set(_DAX_FUNC.values()))
    unknown = []

    def _rename(m):
        low = m.group(1).lower()
        if low in _DAX_FUNC:
            return _DAX_FUNC[low] + "("
        if low in _LOGICAL_KW:
            return m.group(1) + " ("
        if low in _PASS_FUNCS:
            return m.group(1) + "("
        unknown.append(m.group(1))
        return m.group(1) + "("

    expr = _sub_outside(_FUNC_CALL, _rename, expr)
    if unknown:
        return None, "unmapped function(s): " + ", ".join(sorted(set(unknown)))
    for sent, kw in _SENTINELS:              # restore synthesized keywords/functions
        expr = expr.replace(sent, kw)
    return expr, None


_BRACKET_REF = re.compile(r"\[([^\]]+)\]")


def _qualify_home_and_dates(expr, home_table, home_cols, date_cols):
    """Qualify bare home-table column refs ([HireDate] -> [Employee::HireDate]) and rewrite
    DATE subtraction ([a]-[b]) to diff_days([a],[b]) (TS has no date '-' operator)."""
    if home_table and home_cols:
        def _qual(m):
            inner = m.group(1)
            if "::" in inner or inner not in home_cols:
                return m.group(0)
            return f"[{home_table}::{inner}]"
        expr = _sub_outside(_BRACKET_REF, _qual, expr, protect="\"'")
    if date_cols:
        dpat = re.compile(r"\[([^\]]+)\]\s*-\s*\[([^\]]+)\]")
        def _diff(m):
            a, b = m.group(1), m.group(2)
            return f"diff_days([{a}], [{b}])" if a in date_cols and b in date_cols else m.group(0)
        for _ in range(6):
            new = _sub_outside(dpat, _diff, expr, protect="\"'")
            if new == expr:
                break
            expr = new
    return expr


_RUN_OF_SPACE = re.compile(r"\s+")
_DISTINCTCOUNT_CALL = re.compile(r"\bDISTINCTCOUNT\s*\(", re.I)


def _bracket_name_reason(src: str):
    """A NEEDS-REVIEW reason when a [column] or 'table' name holds a bracket (``T[a]]b]``,
    ``T[a[b]``, ``'T]'[c]``), else None. ThoughtSpot's ``[Table::Column]`` has no escape
    for one, so the reference would be emitted broken; main refused these too, because its
    splitter misread them."""
    for a, b in _opaque_spans(src, "'["):
        body = src[a + 1:b - 1]
        if "[" in body or "]" in body:
            return "a column or table name holds a [ or ]; rebuild by hand"
    return None


# A DAX comment start outside quoted text. One left-to-right scan consumes a "string"
# ("" doubled), a 'table name' ('' doubled) or a [name] (REF_GRAMMAR: ]] doubled, shared
# with the formula_translate comment strippers) whole, so `"a//b"`, `'a--b'[c]` and
# `T[http://x]` hold no comment. An unterminated one matches nothing and is read as code,
# so a marker inside it still counts: the scan errs towards refusing.
_DAX_COMMENT_START = re.compile(
    rf"(?P<keep>{REF_GRAMMAR}|\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*')|(?P<comment>//|--|/\*)")


def _comment_reason(src: str):
    """A NEEDS-REVIEW reason when ``src`` carries a ``//``, ``--`` or ``/* */`` comment
    outside quoted text, else None.

    The rewrites skip the quoted text ``_opaque_spans`` finds, and it does not know
    comments: an apostrophe in one comment and another in the next pair up into one
    'table name', which hides the text between them. ``ROUND(x /* customer's */, 2 /*
    don't */)`` kept DAX's ROUND, whose 2 ThoughtSpot reads as an increment, labelled
    Migrated. Stripping comments first waits on a live probe of how ThoughtSpot reads the
    result (BL-661 item 1), so the measure is refused, as the gated parser and the IN-set
    check already do (BL-675)."""
    for m in _DAX_COMMENT_START.finditer(src):
        if m.group("comment"):
            return ("carries a DAX comment (//, -- or /* */), which the translator does not "
                    "read yet (BL-675); remove the comment and convert again, or rebuild by "
                    "hand")
    return None


def _unread_reason(src: str):
    """Why ``src`` is refused before any rewrite reads it, or None: it is empty, or it
    carries a DAX comment (``_comment_reason``)."""
    if not src:
        return "empty measure expression"
    return _comment_reason(src)


def translate_dax(dax, home_table=None, home_cols=None, date_cols=None, measure_dax=None,
                  physical_cols=None, is_measure=True):
    """Translate a DAX measure/calc-column expression to a ThoughtSpot formula.

    home_table / home_cols qualify bare refs like [HireDate] to [Employee::HireDate];
    date_cols turns DATE subtraction into diff_days(); measure_dax lets sibling measure
    refs become [formula_<name>] id-references; is_measure=False (a calculated column)
    keeps the gated distinct-count shapes NEEDS REVIEW, because DAX evaluates a calculated
    column per row and the emitted aggregate would not. Returns (expr, status, note); expr is
    None for NEEDS REVIEW (the caller preserves the original DAX). The pipeline runs as
    phase helpers so each stays simple: calculate-rewrites -> review gate -> qualify ->
    expand -> normalize -> map -> home/date qualify."""
    src = (dax or "").strip()
    reason = _unread_reason(src)
    if reason:
        return None, "NEEDS REVIEW", reason
    literals = _string_literals(src)

    src, note_bits = _apply_calculate_rewrites(src, measure_dax, physical_cols)
    if _finditer_outside(_DISTINCTCOUNT_CALL, src):       # not inside text (BL-611)
        note_bits.append(DISTINCTCOUNT_NOTE)

    reason = _review_reason(src)
    if reason:
        # Two of the shapes the gate rejects are mechanical and fully described by the
        # DAX: a gated distinct count and a gated ratio over the same grain. Recognising
        # them here is the difference between a migrated measure and a human retyping
        # what the expression already says. Anything still unrecognised keeps its
        # NEEDS REVIEW, so nothing is ever guessed.
        from ts_cli.powerbi.gated import translate as _translate_gated
        g_expr, g_status, g_note = (_translate_gated(src, home_table) if is_measure
                                    else (None, None, None))
        # Guard: a literal the rewrites above changed ("[Revenue]" -> "[formula_Revenue]")
        # would be emitted as the wrong value. They skip quoted text since BL-611; this
        # keeps the gated path safe should one stop doing so.
        if g_expr and _string_literals(src) == literals:
            return g_expr, g_status, g_note
        return None, "NEEDS REVIEW", reason
    from ts_cli.powerbi.in_sets import in_set_reason
    reason = in_set_reason(src) or _bracket_name_reason(src)
    if reason:
        return None, "NEEDS REVIEW", reason

    # Qualify Table[Col] -> [Table::Col] BEFORE expanding IF/DIVIDE/... so the "then"/
    # "else" keywords those introduce are never mistaken for a table name.
    expr = _sub_col_refs(src, lambda t, c: f"[{t.strip()}::{c.strip()}]")

    expr = _expand_functions(expr)
    if expr is None:
        return None, "NEEDS REVIEW", "could not expand a DIVIDE/IF/OR/AND/ROUND/CEILING/FLOOR call"

    expr, concat_note = _normalize_operators(expr)
    if concat_note:
        note_bits.append(concat_note)
        status_floor = "Approximated"
    else:
        status_floor = "Migrated"

    expr, reason = _map_known_functions(expr)
    if reason:
        return None, "NEEDS REVIEW", reason

    # BL-171: rewrite the no-equivalent markers (trim/upper/lower) into
    # sql_string_op pass-throughs. An unresolved marker means the call arity
    # didn't match the template, so flag it rather than emit a bare name the
    # ThoughtSpot parser rejects.
    expr, unresolved = wrap_passthrough_calls(expr, _PASSTHROUGH, quote='"')
    if unresolved:
        return None, "NEEDS REVIEW", (
            "unmapped call arity for " + ", ".join(sorted(unresolved))
            + " (no native ThoughtSpot equivalent; needs a sql_*_op "
              "pass-through)")

    expr = _qualify_home_and_dates(expr, home_table, home_cols, date_cols)
    expr = _sub_outside(_RUN_OF_SPACE, lambda _m: " ", expr).strip()   # not inside text (BL-611)
    # string literals into ThoughtSpot's exact form; `a * b / c` bracketed (BL-365)
    expr = ts_finalize_formula(expr)
    status = "Approximated" if note_bits else status_floor
    return expr, status, "; ".join(note_bits)


def _expand_calls(expr, fname, repl_fn):
    """Replace every FNAME(...) call (case-insensitive) using repl_fn(args)->str.
    Works inside-out so nested calls of the same function expand correctly.
    Returns None on an unbalanced/invalid call."""
    pat = re.compile(r"\b" + fname + r"\s*\(", re.I)
    guard = 0
    while True:
        guard += 1
        if guard > 1000:
            return None
        # find the LAST occurrence so inner calls (later in string for same-name
        # nesting) resolve first when we go right-to-left.
        matches = _finditer_outside(pat, expr)
        if not matches:
            return expr
        m = matches[-1]
        close = _match_paren(expr, m.end() - 1)
        if close < 0:
            return None
        args = _split_args(expr[m.end():close])
        repl = repl_fn(args)
        if repl is None:
            return None
        expr = expr[:m.start()] + repl + expr[close + 1:]


# Synthesized keywords/functions are emitted as sentinels so the case-insensitive
# expanders don't re-match (and choke on) the `if`/`or`/`and`/`round` they just
# produced. translate_dax swaps the sentinels back once all expansion is done.
_IF = "\x00IF\x00"
_OR = "\x00OR\x00"
_AND = "\x00AND\x00"
_RND = "\x00ROUND\x00"
_FLR = "\x00FLOOR\x00"   # FLOOR->floor collides with the case-insensitive expander re-match
_SENTINELS = ((_IF, "if"), (_OR, "or"), (_AND, "and"), (_RND, "round"), (_FLR, "floor"))


def _divide_repl(args):
    if len(args) == 2:
        return f"safe_divide({args[0]}, {args[1]})"
    if len(args) == 3:
        return f"({_IF} ({args[1]} = 0) then {args[2]} else ({args[0]}) / ({args[1]}))"
    return None


# Why DISTINCTCOUNT is Approximated, not exact (BL-540 review). Shared with the
# summarizeBy distinctCount column's mapping row in build_model.
DISTINCTCOUNT_NOTE = (
    "DISTINCTCOUNT counts a blank key as one value; translated as unique count plus 1 when "
    "the group holds a NULL. Differs from Power BI where a dimension row has no matching "
    "facts (DAX: blank, here: 1) and for the blank row Power BI adds for unmatched "
    "relationship keys; unprobed inside group_aggregate")


def _distinctcount_repl(args):
    """DAX DISTINCTCOUNT(x) counts BLANK as a value; `unique count` compiles to SQL
    count(DISTINCT x), which ignores NULL, so a column with blanks came out one lower,
    labelled Migrated (BL-540). Exact form: the NOBLANK count plus 1 when any row in the
    group is blank — formula_common.unique_count_formula(null_is_a_value=True), written
    here in DAX so the IF/ISBLANK/MAX rewrites below translate it. Live-probed 2026-11-08:
    4 on keys a, a, b, NULL, NULL, c (`unique count` alone: 3), 1 for a NULL-only group."""
    if len(args) != 1:
        return None
    x = args[0]
    return f"(DISTINCTCOUNTNOBLANK({x}) + MAX(IF(ISBLANK({x}), 1, 0)))"


def _if_repl(args):
    if len(args) == 2:
        return f"({_IF} ({args[0]}) then {args[1]} else 0)"
    if len(args) == 3:
        return f"({_IF} ({args[0]}) then {args[1]} else {args[2]})"
    return None


def _or_repl(args):    # DAX OR(a, b ...) -> (a) or (b) ...
    return "(" + f" {_OR} ".join(f"({a})" for a in args) + ")" if len(args) >= 2 else None


def _and_repl(args):   # DAX AND(a, b ...) -> (a) and (b) ...
    return "(" + f" {_AND} ".join(f"({a})" for a in args) + ")" if len(args) >= 2 else None


def _round_repl(args):
    # DAX ROUND(x, n): n = decimal places. ThoughtSpot round(x, inc): inc = rounding
    # increment. So ROUND(x, 0) -> round(x, 1); ROUND(x, 2) -> round(x, 0.01).
    if len(args) == 1:
        return f"{_RND}({args[0]})"
    inc = sql_digits_to_ts_increment(args[1]) if len(args) == 2 else None
    if inc is not None:  # shared conversion (BL-331) — never re-implement it
        return f"{_RND}({args[0]}, {inc})"
    return None      # non-literal precision -> can't convert reliably; NEEDS REVIEW


def _ceiling_repl(args):
    # DAX CEILING(x[, sig]): round UP. TS ceil(y) rounds up to the nearest integer, so
    # CEILING(x) -> ceil(x); CEILING(x, sig) -> ceil(x/sig)*sig (sig=1 collapses to ceil(x)).
    if len(args) == 1:
        return f"ceil({args[0]})"
    if len(args) == 2:
        x, sig = args[0].strip(), args[1].strip()
        return f"ceil({x})" if sig in ("1", "1.0") else f"(ceil(({x})/({sig}))*({sig}))"
    return None


def _floor_repl(args):
    # DAX FLOOR(x[, sig]): round DOWN, mirror of CEILING. Emit via the _FLR sentinel so
    # the generated floor() isn't re-matched by this same case-insensitive expander.
    if len(args) == 1:
        return f"{_FLR}({args[0]})"
    if len(args) == 2:
        x, sig = args[0].strip(), args[1].strip()
        return f"{_FLR}({x})" if sig in ("1", "1.0") else f"({_FLR}(({x})/({sig}))*({sig}))"
    return None

