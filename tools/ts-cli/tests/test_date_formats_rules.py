"""Format rules for the BigQuery 26.11 date-format change: the old translation, the
replacement it implies, the version a cluster reports, and the rating of a finding."""
from __future__ import annotations

import pytest

from ts_cli.date_formats.rules import (
    RATING_ORDER, boundary_note, is_bigquery, needs_attention, old_bigquery_rewrite,
    parse_version, propose, rate,
)


@pytest.mark.parametrize("fmt,want", [("yyyy-mm", "%Y-%m"), ("yyyymm", "%Y%m"), ("mm", "%m"),
                                      ("dd.mm.yyyy", "%d.%m.%Y"), ("yyyy-MM-dd", "%Y-MM-%d"),
                                      ("mmm", "%mm")])   # quirk reproduced, not fixed
def test_old_rewrite(fmt, want):
    assert old_bigquery_rewrite(fmt) == want


def test_propose_replaceable():
    assert propose("yyyymm") == ("%Y%m", "replaceable")
    assert propose("%Y-mm") == ("%Y-%m", "replaceable")


@pytest.mark.parametrize("fmt", ["yyyy-MM-dd", "YYYY", "yy", "HH:mm", "mmm"])
def test_propose_review(fmt):
    assert propose(fmt) == (None, "review-by-hand")


@pytest.mark.parametrize("fmt,want", [("%Y-%m", False), ("%Y-mm", True), ("yyyy", True),
                                      ("-", False), ("MM/dd", True)])
def test_needs_attention(fmt, want):
    assert needs_attention(fmt) is want


def test_parse_version():
    assert parse_version("26.11.0.cl-15") == (26, 11)
    assert parse_version("26.9.0.cl") == (26, 9)
    assert parse_version("10.5.0.sw") is None and parse_version(None) is None


@pytest.mark.parametrize("release", ["", "test", "   "])
def test_parse_version_unreadable(release):
    assert parse_version(release) is None


def test_rate_bigquery():
    assert rate("to_string", ["BIGQUERY"], (26, 11), "yyyymm") == "wrong-values"
    assert rate("to_date", ["BIGQUERY"], (26, 11), "yyyy-mm") == "query-fails"
    assert rate("to_date", ["BIGQUERY"], None, "yyyy-mm") == "query-fails"
    assert rate("to_string", ["BIGQUERY"], (26, 9), "yyyymm") == "breaks-on-upgrade"
    assert rate("to_date", ["SNOWFLAKE", "BIGQUERY"], (26, 11), "yyyy-mm") == "query-fails"
    assert rate("to_string", ["GOOGLE_BIGQUERY"], (25, 12), "yyyymm") == "breaks-on-upgrade"


def test_rate_others():
    assert rate("to_date", ["SNOWFLAKE"], (26, 11), "yyyy-MM-dd") == "works-by-luck"
    assert rate("to_string", ["SNOWFLAKE"], (26, 11), "yyyy-MM-dd") == "unverified"
    assert rate("to_date", ["DATABRICKS"], (26, 11), "yyyy-MM-dd") == "unverified"
    assert rate("to_date", [], (26, 11), "yyyy-MM-dd") == "unverified"


@pytest.mark.parametrize("fmt,want", [
    ("yyyy-MM-dd", "works-by-luck"), ("dd/MM/yyyy", "works-by-luck"),
    ("yyyyMM", "works-by-luck"),
    ("yyyy-MM-dd HH:mm", "unverified"),   # Snowflake: mm is month, minutes are MI
    ("yyyy-mm", "unverified"), ("YYYY-MM-DD", "unverified"), ("yyyyy-MM", "unverified"),
    ("MMM yyyy", "unverified"),
    ("MMMM yyyy", "unverified"), ("yyyyyyyy", "unverified"), ("MyyyyM", "unverified"),
    ("dMMd", "unverified"), ("dd MMMM yyyy", "unverified"), ("dddd", "unverified"),
    ("-", "unverified"),   # no letter: nothing probed
    ("%dd-MM-yyyy", "unverified"), ("yyyy-MM-dd%", "unverified"),   # a `%`: not the form
])
def test_rate_snowflake_only_probed_tokens(fmt, want):
    assert rate("to_date", ["SNOWFLAKE"], (26, 11), fmt) == want


def test_rate_snowflake_needs_every_warehouse_snowflake():
    assert rate("to_date", ["SNOWFLAKE", "DATABRICKS"], (26, 11), "yyyy-MM-dd") == "unverified"
    assert rate("to_date", ["SNOWFLAKE", None], (26, 11), "yyyy-MM-dd") == "unverified"


@pytest.mark.parametrize("kind", ["GOOGLE_BIGQUERY", "RDBMS_GCP_BIGQUERY", "rdbms_bigquery",
                                  " BigQuery "])
def test_is_bigquery_spellings(kind):
    # GOOGLE_BIGQUERY: connection/search's data_warehouse_type enum (REST spec);
    # RDBMS_GCP_BIGQUERY: a Table header's dataSourceType (ts-audit open-items, 2026-11-18).
    assert is_bigquery([kind]) is True


def test_is_bigquery_negative():
    assert is_bigquery(["SNOWFLAKE", "RDBMS_SNOWFLAKE", "", None]) is False
    assert is_bigquery([]) is False


def test_rate_snowflake_prefixed():
    assert rate("to_date", ["RDBMS_SNOWFLAKE"], (26, 11), "yyyy-MM-dd") == "works-by-luck"


def test_rate_unknown_function_refused():
    with pytest.raises(ValueError):
        rate("format_date", ["BIGQUERY"], (26, 11), "yyyy")


def test_rating_order_covers_every_rating():
    seen = {rate(f, w, v, fmt) for f in ("to_date", "to_string")
            for w in (["BIGQUERY"], ["SNOWFLAKE"], ["DATABRICKS"])
            for v in ((26, 9), (26, 11))
            for fmt in ("yyyy-MM-dd", "yyyy-mm-dd", "FY yyyy")}
    assert seen == set(RATING_ORDER)
    assert RATING_ORDER == ("wrong-values", "query-fails",
                            "breaks-on-upgrade-maybe-wrong-today", "breaks-on-upgrade",
                            "works-by-luck", "unverified")


def test_rate_generator_of_warehouses_does_not_fail_open():
    gen = (w for w in ["DATABRICKS", "TERADATA"])
    assert rate("to_date", gen, (26, 11), "yyyy-MM-dd") == "unverified"


# `%%` is one token, a literal `%`. The old rewrite turned `%mm` into `%%m`, which prints
# the text `%m` on BigQuery: already wrong before 26.11, so no exact replacement.
@pytest.mark.parametrize("fmt", ["%Y-%mm", "%mm/%dd/%yyyy", "%dd", "%yyyy"])
def test_propose_a_letter_after_a_literal_percent_is_review(fmt):
    assert propose(fmt) == (None, "review-by-hand")


def test_propose_reads_a_literal_percent_as_one_token():
    assert propose("%%yyyy") == ("%%%Y", "replaceable")     # `%%` then `%Y`: `%2026`
    assert propose("yyyy%%") == ("%Y%%", "replaceable")
    assert propose("%%mm") == ("%%%m", "replaceable")       # `%%` then `%m`, as before


# A `%` with neither a letter nor a `%` after it is no code BigQuery documents.
@pytest.mark.parametrize("fmt", ["yyyy%", "%-yyyy", "yyyy-mm %"])
def test_propose_a_lone_percent_is_review(fmt):
    assert propose(fmt) == (None, "review-by-hand")


# After an hour, `mm` means minutes, but the old rewrite made it `%m`, the month.
@pytest.mark.parametrize("fmt", ["dd/mm/yyyy %H:mm", "%I:mm", "%k.mm", "%l mm", "%H:%mm",
                                 "HH:mm", "hh:mm", "yyyy-mm-dd %H mm"])
def test_propose_mm_after_an_hour_is_review(fmt):
    assert propose(fmt) == (None, "review-by-hand")


def test_propose_mm_before_an_hour_is_the_month():
    assert propose("mm/dd/yyyy %H") == ("%m/%d/%Y %H", "replaceable")
    assert propose("yyyy-mm-dd %H:%M") == ("%Y-%m-%d %H:%M", "replaceable")


# A format the old rewrite left unchanged is skipped unless it can only be wrong; `%%`
# then a letter prints the code's text (`%%m` prints `%m`), so a rerun still flags it.
@pytest.mark.parametrize("fmt,want", [("%Y-%%m", True), ("%%d", True), ("%%Y", True),
                                      ("%%%m", False), ("100%%", False), ("FY%Y", False),
                                      ("%Y-%m", False)])
def test_needs_attention_reads_a_literal_percent_as_one_token(fmt, want):
    assert needs_attention(fmt) is want


def test_every_replacement_is_clean_on_a_rerun():
    for fmt in ("yyyymm", "%Y-mm", "%%yyyy", "dd.mm.yyyy", "mm/dd/yyyy %H", "yyyy%%"):
        replacement, status = propose(fmt)
        assert status == "replaceable" and not needs_attention(replacement), fmt


# The change was seen on one 26.9 -> 26.11 upgrade, so 26.10 may have it: it is rated as
# if it did, the worse case, and the scan says so.
def test_rate_26_10_as_if_the_change_were_in_it():
    assert rate("to_string", ["GOOGLE_BIGQUERY"], (26, 10), "yyyymm") == "wrong-values"
    assert rate("to_date", ["BIGQUERY"], (26, 10), "yyyy-mm") == "query-fails"
    assert rate("to_string", ["BIGQUERY"], (26, 9), "yyyymm") == "breaks-on-upgrade"
    assert rate("to_string", ["BIGQUERY"], (27, 1), "yyyymm") == "wrong-values"


def test_boundary_note_only_for_a_release_between_the_two_seen():
    note = boundary_note((26, 10))
    assert "between 26.9 and 26.11" in note and "26.10 is assumed affected" in note
    assert all(boundary_note(v) is None for v in [(26, 9), (26, 11), (25, 12), (27, 0),
                                                  None])


# A format the old rewrite did not map exactly (review-by-hand) was already wrong before
# the change, so an older cluster does not make it "works today".
@pytest.mark.parametrize("fmt", ["yyyy-MM", "%Y-%mm", "%H:mm", "yyyy%", "HH"])
@pytest.mark.parametrize("version", [(26, 9), (25, 1), (26, 11), None])
def test_rate_an_already_wrong_format_keeps_its_rating_on_any_release(fmt, version):
    assert propose(fmt)[1] == "review-by-hand"
    assert rate("to_string", ["BIGQUERY"], version, fmt) == "wrong-values"
    assert rate("to_date", ["BIGQUERY"], version, fmt) == "query-fails"


def test_rate_an_already_wrong_format_off_bigquery_is_unchanged():
    assert rate("to_string", ["SNOWFLAKE"], (26, 9), "yyyy-MM") == "unverified"
    assert rate("to_date", ["DATABRICKS"], (26, 9), "%H:mm") == "unverified"


def test_every_replacement_is_final_for_every_short_format():
    # Every format of up to four characters over the letters and marks that matter: a
    # replacement is clean on a rerun, maps to itself, and leaves no letter or lone `%`.
    import itertools
    import re
    alphabet = "ymdHM%-"
    for n in range(1, 5):
        for fmt in map("".join, itertools.product(alphabet, repeat=n)):
            replacement, status = propose(fmt)
            if status != "replaceable":
                continue
            assert not needs_attention(replacement), fmt
            assert propose(replacement) == (replacement, "replaceable"), fmt
            bare = re.sub(r"%[%A-Za-z]", "", replacement)
            assert "%" not in bare and not re.search("[A-Za-z]", bare), fmt


# On a cluster older than the change, a review-by-hand format whose leftover letters may be
# literal text ('FY', 'Week of', 'at', the `h` of '%Hh') printed or parsed correctly if
# they were text: the old rewrite sent 'Week of %d/%m/%Y'. The scan cannot tell, so it
# says the format breaks on upgrade and may be wrong today, never that it is wrong today.
MAYBE = "breaks-on-upgrade-maybe-wrong-today"
LITERAL_TEXT = ["Week of dd/mm/yyyy", "FY yyyy", "FYyyyy", "yyyy-mm-dd at %H:%M",
                "dd/mm/yyyy %Hh", "Q yyyy", "Day dd"]


@pytest.mark.parametrize("fmt", LITERAL_TEXT)
@pytest.mark.parametrize("func", ["to_string", "to_date"])
def test_rate_literal_text_left_on_an_older_cluster_may_be_wrong_today(fmt, func):
    assert propose(fmt)[1] == "review-by-hand"
    assert rate(func, ["BIGQUERY"], (26, 9), fmt) == MAYBE
    assert rate(func, ["GOOGLE_BIGQUERY", "SNOWFLAKE"], (25, 12), fmt) == MAYBE


@pytest.mark.parametrize("fmt", LITERAL_TEXT)
@pytest.mark.parametrize("version", [(26, 10), (26, 11), (27, 1), None])
def test_rate_literal_text_left_from_the_change_is_unchanged(fmt, version):
    assert rate("to_string", ["BIGQUERY"], version, fmt) == "wrong-values"
    assert rate("to_date", ["BIGQUERY"], version, fmt) == "query-fails"


@pytest.mark.parametrize("fmt", LITERAL_TEXT)
def test_rate_literal_text_off_bigquery_is_unchanged(fmt):
    assert rate("to_string", ["SNOWFLAKE"], (26, 9), fmt) == "unverified"
    assert rate("to_date", ["DATABRICKS"], (26, 9), fmt) == "unverified"


# Wrong before the change whatever its letters mean: a run of a date letter left over
# (`MM`, `HH`, `yy`, `YYYY`, `DD`, `SSS`, `EEE`), the `m` of `%%m`, a lone `%`, minutes
# after an hour made the month; or a format the change leaves as it was ('Week', 'HH'),
# which BigQuery received as written before the change too. Literal text beside one of
# these does not lift it.
@pytest.mark.parametrize("fmt", [
    "Week of yyyy-MM", "FY yy", "yyyyyy", "YYYY-mm-dd", "DD/mm/yyyy", "yyyymmdd SSS",
    "EEE dd/mm/yyyy", "hh dd/mm", "%%m yyyy", "FY %Y-%mm", "at dd/mm/yyyy %H:mm",
    "FY yyyy%", "Week", "yyyy-MM-dd",
])
@pytest.mark.parametrize("version", [(26, 9), (25, 1)])
def test_rate_a_format_wrong_whatever_its_letters_mean_keeps_its_rating(fmt, version):
    assert propose(fmt)[1] == "review-by-hand"
    assert rate("to_string", ["BIGQUERY"], version, fmt) == "wrong-values"
    assert rate("to_date", ["BIGQUERY"], version, fmt) == "query-fails"


def test_the_maybe_rating_never_goes_to_a_format_with_a_replacement():
    import itertools
    for n in range(1, 4):
        for fmt in map("".join, itertools.product("ymdHMF %-", repeat=n)):
            if not needs_attention(fmt):
                continue
            for version in ((26, 9), (26, 10), (26, 11), None):
                rating = rate("to_string", ["BIGQUERY"], version, fmt)
                if version in ((26, 10), (26, 11), None):
                    assert rating == "wrong-values", (fmt, version)
                elif propose(fmt)[1] == "replaceable":
                    assert rating == "breaks-on-upgrade", fmt
                else:
                    assert rating in ("wrong-values", MAYBE), fmt
