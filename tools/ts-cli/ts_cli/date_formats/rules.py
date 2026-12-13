"""Format rules for the BigQuery date-format change in ThoughtSpot 26.11 (SCAL-328128).

A ThoughtSpot formula names a date format in strftime form (`'%Y-%m-%d'`), and each
warehouse's SQL generator translates it. Before 26.11, BigQuery's translation also rewrote
`yyyy` → `%E4Y`, `mm` → `%m`, `dd` → `%d` in the format (case-sensitive, in that order),
so a formula written with a Java-style format (`to_date ( x , 'yyyy-mm' )`) worked on
BigQuery by accident. SCAL-328128 (26.11) made the translation a pass-through. On 26.11 and
later such a format reaches BigQuery verbatim, and:

- the parsing direction, `to_date ( text , fmt )`, makes BigQuery fail the query;
- the formatting direction, `to_string ( date , fmt )`, returns the literal text of the
  format (`to_string ( d , 'yyyymm' )` yields 'yyyymm') with no error.

`old_bigquery_rewrite` reproduces the old replacements with `%Y` in place of `%E4Y` (they
agree on four-digit years), quirks included (`'mmm'` becomes `'%mm'`), so a replacement
means what the formula meant before the upgrade. A format is read as tokens: `%%` (a
literal `%`), a `%` code (`%Y`), a lone `%`, or one other character; so `%%m` is a literal
`%` and the letter `m`, never the code `%m`. `propose` leaves a format for review by hand
when the old rewrite's result cannot be mapped exactly: a letter survives outside a `%`
code (`MM`, `HH`, `yy`, `YYYY`, the `m` of `%%m`, which is what the old rewrite made of
`%mm`, or literal text such as `FY`), a lone `%` is left, or an `mm` follows an hour
(`%H`, `%I`, `%k`, `%l`, `HH`, `hh`), where it means minutes but the old rewrite made it
`%m`, the month. Whether such a format was wrong before the change too depends on what
its leftover letters were meant as, which the scan can tell only in some cases
(`wrong_whatever_its_letters_mean`).

Which release made the change is known only to lie between 26.9 and 26.11: the evidence
is one 26.9 -> 26.11 upgrade. So a 26.10 cluster is rated as if it had the change, the
worse case, and `boundary_note` says so (the result's `version_note`).

Ratings, and the evidence for each:

    wrong-values       to_string on BigQuery, 26.10 or later: the incident above. On an
                       older cluster too, for a format with no replacement (`propose`:
                       review-by-hand) that was wrong before the change whatever its
                       letters mean (`wrong_whatever_its_letters_mean`), or that the old
                       rewrite left as it was, so the change alters nothing.
    query-fails        to_date on BigQuery, the same way.
    breaks-on-upgrade-maybe-wrong-today
                       either function on BigQuery, on a cluster older than 26.10, with a
                       review-by-hand format the old rewrite changed, whose leftover
                       letters may be literal text (`'FY yyyy'` became `'FY %Y'`): it
                       breaks on upgrade, and is wrong today too if its leftover letters
                       were meant as date parts, or if the old rewrite cut into a word
                       (`'Summer'` became `'Su%mer'`). The scan cannot tell which.
    breaks-on-upgrade  either function on BigQuery, on a cluster older than 26.10, with a
                       format the old rewrite mapped exactly: the old replacements still
                       run there, so the formula keeps its current behaviour until the
                       cluster is upgraded.
    works-by-luck      to_date on an object whose every warehouse is Snowflake, with a
                       format whose letters are only the probed tokens `yyyy`, `MM` and
                       `dd`. One form was probed: `to_date ( '2001-03-31' , 'yyyy-MM-dd' )`
                       passed through verbatim and parsed, because Snowflake's format
                       elements are case-insensitive (probe record
                       docs/reviews/2026-10-06-formula-semantics-probes.md). Other
                       tokens are not covered: on Snowflake `mm` is month and minutes
                       are `MI`, so `'yyyy-MM-dd HH:mm'` cannot mean what it says.
    unverified         anything else: not observed, so not called safe.

A version the scan cannot read is rated as 26.11 or later: the scan says what goes wrong
after the change rather than staying silent.
"""
from __future__ import annotations

import re
from typing import Iterable, List, Optional, Tuple

from ts_cli.audit.connection_facts import warehouse_type

RATING_ORDER = ("wrong-values", "query-fails", "breaks-on-upgrade-maybe-wrong-today",
                "breaks-on-upgrade", "works-by-luck", "unverified")

# SCAL-328128 stopped BigQuery's translation rewriting formats. It was seen only on one
# 26.9 -> 26.11 upgrade: 26.9 rewrote, 26.11 did not. A release between them is rated as
# if it had the change (PASS_THROUGH_FROM), the worse case, with a note.
LAST_SEEN_REWRITING = (26, 9)
FIRST_SEEN_PASS_THROUGH = (26, 11)
PASS_THROUGH_FROM = (26, 10)

# BigQuery as warehouse_type() returns it: `BIGQUERY`; a connection's
# `data_warehouse_type` (`GOOGLE_BIGQUERY`, the connection/search REST spec); a Table
# header's `dataSourceType` (`RDBMS_GCP_BIGQUERY`, seen live: ts-audit open-items,
# 2026-11-18).
_BIGQUERY_TYPES = frozenset({"BIGQUERY", "GOOGLE_BIGQUERY", "GCP_BIGQUERY"})
_SNOWFLAKE_TYPES = frozenset({"SNOWFLAKE"})
# The tokens of the one Snowflake form probed (`'yyyy-MM-dd'`, 2026-10-06).
_SNOWFLAKE_PROBED_TOKENS = frozenset({"yyyy", "MM", "dd"})

# Functions whose format argument the scan rates, by direction.
_FORMATTING = frozenset({"to_string"})
_PARSING = frozenset({"to_date"})

# One token of a format, read left to right: `%%` (a literal `%`), a `%` code, a lone `%`
# (neither a letter nor `%` after it), or one other character.
_TOKEN = re.compile(r"%[%A-Za-z]?|[^%]")
# An hour: a `%` code (BigQuery's `%H`, `%I`, `%k`, `%l`), or a letter of Java's `HH`/`hh`.
_HOUR = frozenset({"%H", "%I", "%k", "%l", "H", "h"})
_ASCII_LETTER = re.compile(r"[A-Za-z]")
# Two or more of one letter that can only be a date part, never literal text: Java's
# year (`yy`, `YYYY`), month (`MM`), day (`DD`), hour (`HH`, `hh`), fraction (`SSS`) and
# day name (`EEE`). `ss` is left out (`'Class of yyyy'`), and so is any single letter:
# either may be literal text, so it proves nothing.
_DATE_PART_RUN = re.compile(r"([yYMdDHhSE])\1+")
_LETTER_RUN = re.compile(r"([A-Za-z])\1*")
_VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.|$)")


def old_bigquery_rewrite(fmt: str) -> str:
    """The format as BigQuery's translation rewrote it before 26.11, with `%Y` for `%E4Y`."""
    return fmt.replace("yyyy", "%Y").replace("mm", "%m").replace("dd", "%d")


def _tokens(fmt: str) -> List[str]:
    return _TOKEN.findall(fmt)


def _is_letter(token: str) -> bool:
    return len(token) == 1 and bool(_ASCII_LETTER.match(token))


def _letter_after_literal_percent(fmt: str) -> bool:
    """True when a `%%` is followed by a letter: it prints the code's text (`%%m` prints
    `%m`), which is what the old rewrite made of `%mm`."""
    tokens = _tokens(fmt)
    return any(t == "%%" and _is_letter(n) for t, n in zip(tokens, tokens[1:]))


def needs_attention(fmt: str) -> bool:
    """True for a format with a letter and no `%`, one the old rewrite would change, or
    one with a `%%` followed by a letter. A literal letter beside a `%` code (`'FY%Y'`)
    is not flagged: it prints as written, before the change and after."""
    if "%" not in fmt and _ASCII_LETTER.search(fmt):
        return True
    return old_bigquery_rewrite(fmt) != fmt or _letter_after_literal_percent(fmt)


def _minutes_made_month(fmt: str) -> bool:
    """True when the old rewrite turned an `mm` that follows an hour into `%m`. It
    replaced `yyyy` first, then each `mm`, left to right, as `str.replace` does."""
    text = fmt.replace("yyyy", "%Y")
    return any(_HOUR.intersection(_tokens(text[:m.start()]))
               for m in re.finditer("mm", text))


def wrong_whatever_its_letters_mean(fmt: str) -> bool:
    """True when the old rewrite's result was wrong before the change whatever the letters
    left in it mean: a run of letters that can only be a date part (`MM`, `HH`, `yy`;
    `_DATE_PART_RUN`), a `%%` then a letter, a lone `%`, or an `mm` after an hour made the
    month. Literal text beside one of these does not change it."""
    rewritten = old_bigquery_rewrite(fmt)
    tokens = _tokens(rewritten)
    letters = "".join(t if _is_letter(t) else " " for t in tokens)
    return ("%" in tokens or _letter_after_literal_percent(rewritten)
            or _minutes_made_month(fmt) or bool(_DATE_PART_RUN.search(letters)))


def propose(fmt: str) -> Tuple[Optional[str], str]:
    """`(replacement, "replaceable")`, or `(None, "review-by-hand")` when the old
    rewrite's result leaves a letter outside a `%` code or a lone `%`, or turned minutes
    after an hour into the month (module docstring)."""
    rewritten = old_bigquery_rewrite(fmt)
    if (any(t == "%" or _is_letter(t) for t in _tokens(rewritten))
            or _minutes_made_month(fmt)):
        return None, "review-by-hand"
    return rewritten, "replaceable"


def parse_version(release: Optional[str]) -> Optional[Tuple[int, int]]:
    """`(major, minor)` of a cloud release (`"26.11.0.cl-15"` -> `(26, 11)`); None for a
    blank or unreadable release, and for a software (`.sw`) release, whose numbering is
    not comparable to the cloud release that carries the change."""
    if not isinstance(release, str):
        return None
    text = release.strip()
    if re.search(r"\.sw\b", text, re.IGNORECASE):
        return None
    match = _VERSION.match(text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def boundary_note(version: Optional[Tuple[int, int]]) -> Optional[str]:
    """The note for a release between the last seen rewriting formats and the first seen
    passing them through (26.10), which is rated as if it had the change; else None."""
    if version is None or not LAST_SEEN_REWRITING < version < FIRST_SEEN_PASS_THROUGH:
        return None
    seen = "%d.%d and %d.%d" % (LAST_SEEN_REWRITING + FIRST_SEEN_PASS_THROUGH)
    return (f"the BigQuery change was seen between {seen} (one upgrade), so which release "
            f"made it is not known; {version[0]}.{version[1]} is assumed affected and rated "
            "as 26.11 or later")


def is_bigquery(warehouses: Iterable[Optional[str]]) -> bool:
    """True when any of the warehouses is BigQuery, in any spelling ThoughtSpot uses."""
    return any(warehouse_type(w) in _BIGQUERY_TYPES for w in warehouses)


def _all_snowflake(warehouses: list[str]) -> bool:
    """True when there is at least one warehouse and every one is Snowflake."""
    return bool(warehouses) and all(warehouse_type(w) in _SNOWFLAKE_TYPES
                                    for w in warehouses)


def _only_probed_snowflake_tokens(fmt: str) -> bool:
    """True when the format has at least one letter, no `%`, and each maximal run of one
    letter is exactly `yyyy`, `MM` or `dd` (case-sensitive), the tokens of the one probed
    Snowflake form. `MMMM` (month name), `yyyyyyyy` or `dMMd` are other elements, never
    probed, and the probed form held no `%` (`'%dd-MM-yyyy'` is the code `%d` and a
    letter). A format with no letter is False: nothing about it was probed."""
    if "%" in fmt:
        return False
    runs = [m.group(0) for m in _LETTER_RUN.finditer(fmt)]
    return bool(runs) and all(run in _SNOWFLAKE_PROBED_TOKENS for run in runs)


def rate(func: str, warehouses: list[str], version: Optional[Tuple[int, int]],
         fmt: str) -> str:
    """The rating of a format `fmt` in `func` on an object over `warehouses`, on a
    cluster at `version` (module docstring). BigQuery decides when any warehouse is
    BigQuery, being the worst case. Raises ValueError for a function not rated here."""
    warehouses = list(warehouses)   # read twice below; a generator would fail open
    name = func.strip().lower()
    if name not in _FORMATTING and name not in _PARSING:
        raise ValueError(f"no date-format rating for function {func!r}")
    if is_bigquery(warehouses):
        if version is not None and version < PASS_THROUGH_FROM:
            if propose(fmt)[1] == "replaceable":
                return "breaks-on-upgrade"
            if (old_bigquery_rewrite(fmt) != fmt
                    and not wrong_whatever_its_letters_mean(fmt)):
                return "breaks-on-upgrade-maybe-wrong-today"
        return "wrong-values" if name in _FORMATTING else "query-fails"
    if (name in _PARSING and _all_snowflake(warehouses)
            and _only_probed_snowflake_tokens(fmt)):
        return "works-by-luck"
    return "unverified"
