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
means what the formula meant before the upgrade. Where a letter survives outside a `%`
code (`MM`, `HH`, `yy`, `YYYY`), the old translation passed it through too, so the formula
was likely already wrong before the upgrade; `propose` leaves it for review by hand.

Ratings, and the evidence for each:

    wrong-values       to_string on BigQuery, 26.11 or later: the incident above.
    query-fails        to_date on BigQuery, 26.11 or later: the incident above.
    breaks-on-upgrade  either function on BigQuery, on a cluster older than 26.11: the
                       old replacements still run there, so the formula keeps its current
                       behaviour until the cluster is upgraded.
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
from typing import Iterable, Optional, Tuple

from ts_cli.audit.connection_facts import warehouse_type

RATING_ORDER = ("wrong-values", "query-fails", "breaks-on-upgrade", "works-by-luck",
                "unverified")

# The release whose BigQuery translation stopped rewriting formats (SCAL-328128).
PASS_THROUGH_FROM = (26, 11)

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

_PERCENT_CODE = re.compile(r"%[A-Za-z]")
_ASCII_LETTER = re.compile(r"[A-Za-z]")
_LETTER_RUN = re.compile(r"([A-Za-z])\1*")
_VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.|$)")


def old_bigquery_rewrite(fmt: str) -> str:
    """The format as BigQuery's translation rewrote it before 26.11, with `%Y` for `%E4Y`."""
    return fmt.replace("yyyy", "%Y").replace("mm", "%m").replace("dd", "%d")


def needs_attention(fmt: str) -> bool:
    """True for a format with a letter and no `%`, or one the old rewrite would change."""
    if "%" not in fmt and _ASCII_LETTER.search(fmt):
        return True
    return old_bigquery_rewrite(fmt) != fmt


def propose(fmt: str) -> Tuple[Optional[str], str]:
    """`(replacement, "replaceable")`, or `(None, "review-by-hand")` when an ASCII letter
    is left outside a `%<letter>` code after the old rewrite."""
    rewritten = old_bigquery_rewrite(fmt)
    if _ASCII_LETTER.search(_PERCENT_CODE.sub("", rewritten)):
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


def is_bigquery(warehouses: Iterable[Optional[str]]) -> bool:
    """True when any of the warehouses is BigQuery, in any spelling ThoughtSpot uses."""
    return any(warehouse_type(w) in _BIGQUERY_TYPES for w in warehouses)


def _all_snowflake(warehouses: list[str]) -> bool:
    """True when there is at least one warehouse and every one is Snowflake."""
    return bool(warehouses) and all(warehouse_type(w) in _SNOWFLAKE_TYPES
                                    for w in warehouses)


def _only_probed_snowflake_tokens(fmt: str) -> bool:
    """True when the format has at least one letter and each maximal run of one letter
    is exactly `yyyy`, `MM` or `dd` (case-sensitive), the tokens of the one probed
    Snowflake form. `MMMM` (month name), `yyyyyyyy` or `dMMd` are other elements, never
    probed. A format with no letter is False: nothing about it was probed."""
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
            return "breaks-on-upgrade"
        return "wrong-values" if name in _FORMATTING else "query-fails"
    if (name in _PARSING and _all_snowflake(warehouses)
            and _only_probed_snowflake_tokens(fmt)):
        return "works-by-luck"
    return "unverified"
