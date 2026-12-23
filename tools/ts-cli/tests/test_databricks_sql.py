# tools/ts-cli/tests/test_databricks_sql.py
"""Unit tests for ts_cli/databricks/mv_sql.py (BL-063 PR3).

One class per transform, mirroring test_tableau_translate.py. resolver is a
plain fake mapping bare/dotted paths onto a TRANSACTIONS table.
"""
from __future__ import annotations

import pytest

from ts_cli.databricks.mv_sql import UntranslatableError, translate_sql_expr


def _resolver(path: str) -> str:
    from ts_cli.databricks.mv_expr import split_dot_path
    segs = split_dot_path(path)
    return f"[TRANSACTIONS::{segs[-1]}]"


def t(sql: str) -> str:
    return translate_sql_expr(sql, _resolver)


class TestCore:
    def test_bare_column(self):
        assert t("unit_price") == "[TRANSACTIONS::unit_price]"

    def test_dotted_column(self):
        assert t("source.unit_price") == "[TRANSACTIONS::unit_price]"

    def test_arithmetic_spacing(self):
        assert t("unit_price * quantity * (1 - discount)") == \
            "[TRANSACTIONS::unit_price] * [TRANSACTIONS::quantity] * ( 1 - [TRANSACTIONS::discount] )"

    def test_comparison_and_string(self):
        assert t("status != 'cancelled'") == "[TRANSACTIONS::status] != 'cancelled'"

    def test_angle_neq_normalized(self):
        assert t("status <> 'x'") == "[TRANSACTIONS::status] != 'x'"

    def test_and_or_lowercased(self):
        assert t("a = 1 AND b = 2 OR c = 3") == \
            "[TRANSACTIONS::a] = 1 and [TRANSACTIONS::b] = 2 or [TRANSACTIONS::c] = 3"

    def test_true_false_null_lowercased(self):
        assert t("flag = TRUE") == "[TRANSACTIONS::flag] = true"
        assert t("flag = FALSE") == "[TRANSACTIONS::flag] = false"

    def test_date_literal_wrapped(self):
        assert t("d >= '2024-05-01'") == \
            "[TRANSACTIONS::d] >= to_date ( '2024-05-01' , 'yyyy-MM-dd' )"

    def test_plain_string_not_wrapped(self):
        assert t("s = 'Premium'") == "[TRANSACTIONS::s] = 'Premium'"

    def test_placeholder_passthrough(self):
        assert t("__MVREF_0__ / __MVREF_1__") == "__MVREF_0__ / __MVREF_1__"

    def test_number_decimal(self):
        assert t("x * 0.5") == "[TRANSACTIONS::x] * 0.5"

    def test_unknown_operator_raises(self):
        # `||` is concat since BL-362; an unknown keyword operator between two operands
        # must be refused, never read as a column (BL-360)
        with pytest.raises(UntranslatableError, match="no operator between"):
            t("a REGEXP b")

    def test_unresolvable_column_raises(self):
        def bad(_path):
            raise UntranslatableError("no table mapped")
        with pytest.raises(UntranslatableError, match="no table mapped"):
            translate_sql_expr("x + 1", bad)

    def test_comment_stripped_before_translation(self):
        assert t("unit_price -- the price") == "[TRANSACTIONS::unit_price]"

    def test_empty_expression_raises(self):
        with pytest.raises(UntranslatableError, match="empty"):
            t("   ")

    def test_current_date_bare_and_called(self):
        assert t("CURRENT_DATE") == "today ( )"
        assert t("d < CURRENT_DATE()") == "[TRANSACTIONS::d] < today ( )"


class TestFunctions:
    def test_sum_arithmetic(self):
        assert t("SUM(unit_price * quantity * (1 - discount))") == \
            "sum ( [TRANSACTIONS::unit_price] * [TRANSACTIONS::quantity] * ( 1 - [TRANSACTIONS::discount] ) )"

    def test_count_star(self):
        assert t("COUNT(*)") == "count ( 1 )"

    def test_count_distinct(self):
        assert t("COUNT(DISTINCT customer_id)") == \
            "unique count ( [TRANSACTIONS::customer_id] )"

    def test_distinct_under_sum_raises(self):
        with pytest.raises(UntranslatableError, match="DISTINCT"):
            t("SUM(DISTINCT x)")

    def test_ratio_of_aggregates(self):
        assert t("SUM(unit_price * quantity) / COUNT(DISTINCT transaction_id)") == \
            "sum ( [TRANSACTIONS::unit_price] * [TRANSACTIONS::quantity] ) / unique count ( [TRANSACTIONS::transaction_id] )"

    def test_avg_renamed(self):
        assert t("AVG(tenure)") == "average ( [TRANSACTIONS::tenure] )"

    def test_date_trunc_month(self):
        assert t("DATE_TRUNC('MONTH', transaction_date)") == \
            "start_of_month ( [TRANSACTIONS::transaction_date] )"

    def test_date_trunc_day_is_date(self):
        assert t("date_trunc('day', ts_col)") == "date ( [TRANSACTIONS::ts_col] )"

    def test_date_trunc_hour_passthrough(self):
        assert t("DATE_TRUNC('HOUR', ts_col)") == \
            "sql_date_time_op ( \"DATE_TRUNC('HOUR', {0})\" , [TRANSACTIONS::ts_col] )"

    def test_date_trunc_minute_passthrough(self):
        assert t("DATE_TRUNC('minute', ts_col)") == \
            "sql_date_time_op ( \"DATE_TRUNC('MINUTE', {0})\" , [TRANSACTIONS::ts_col] )"

    def test_date_trunc_second_passthrough(self):
        assert t("DATE_TRUNC('SECOND', ts_col)") == \
            "sql_date_time_op ( \"DATE_TRUNC('SECOND', {0})\" , [TRANSACTIONS::ts_col] )"

    def test_date_trunc_unknown_unit_raises(self):
        with pytest.raises(UntranslatableError, match="microsecond"):
            t("DATE_TRUNC('microsecond', ts_col)")

    def test_extract_year(self):
        assert t("EXTRACT(YEAR FROM d)") == "year ( [TRANSACTIONS::d] )"

    def test_extract_month(self):
        assert t("EXTRACT(MONTH FROM d)") == "month_number ( [TRANSACTIONS::d] )"

    # BL-336: ThoughtSpot diff_*(end, start) takes the LATER date first
    # (diff_days(2026-10-10, 2026-10-04) = 6, live 2026-10-06). Emitting the
    # earlier date first flips the sign of every value.

    def test_datediff_2arg_keeps_end_first(self):
        # Databricks datediff(endDate, startDate) = days from start to end.
        assert t("DATEDIFF(end_d, start_d)") == \
            "diff_days ( [TRANSACTIONS::end_d] , [TRANSACTIONS::start_d] )"

    def test_datediff_2arg_lowercase(self):
        assert t("datediff(end_d, start_d)") == \
            "diff_days ( [TRANSACTIONS::end_d] , [TRANSACTIONS::start_d] )"

    def test_datediff_3arg_day_over_known_dates_is_native_end_first(self):
        # datediff(unit, start, end) = end - start; whole days == date boundaries
        # only when both are DATE (BL-345).
        def resolver(path):
            return _resolver(path)
        resolver.date_only_refs = {"[TRANSACTIONS::start_d]", "[TRANSACTIONS::end_d]"}
        assert translate_sql_expr("DATEDIFF(DAY, start_d, end_d)", resolver) == \
            "diff_days ( [TRANSACTIONS::end_d] , [TRANSACTIONS::start_d] )"

    def test_datediff_3arg_day_of_unknown_type_passes_through(self):
        # A TIMESTAMP pair counts whole elapsed 86400 s days; diff_days counts date
        # boundaries (23:00 -> 01:00 next day: 0 vs 1). Without types, pass through.
        assert t("DATEDIFF(DAY, start_d, end_d)") == (
            'sql_int_op ( "DATEDIFF(DAY, {0}, {1})" , '
            "[TRANSACTIONS::start_d] , [TRANSACTIONS::end_d] )")

    def test_datediff_3arg_day_with_one_date_one_unknown_passes_through(self):
        def resolver(path):
            return _resolver(path)
        resolver.date_only_refs = {"[TRANSACTIONS::start_d]"}
        assert translate_sql_expr("DATEDIFF(DAY, start_d, end_d)", resolver).startswith(
            'sql_int_op ( "DATEDIFF(DAY, {0}, {1})"')

    @pytest.mark.parametrize("unit", ["MONTH", "YEAR", "QUARTER", "WEEK", "HOUR",
                                      "MINUTE", "SECOND", "MILLISECOND", "MICROSECOND"])
    def test_datediff_3arg_other_units_pass_through(self, unit):
        # BL-345: complete months (Jan 31 -> Feb 1 = 0) vs diff_months boundaries (1).
        assert t(f"DATEDIFF({unit}, start_d, end_d)") == (
            f'sql_int_op ( "DATEDIFF({unit}, {{0}}, {{1}})" , '
            "[TRANSACTIONS::start_d] , [TRANSACTIONS::end_d] )")

    def test_datediff_3arg_month_even_over_dates_is_not_diff_months(self):
        def resolver(path):
            return _resolver(path)
        resolver.date_only_refs = {"[TRANSACTIONS::start_d]", "[TRANSACTIONS::end_d]"}
        assert "diff_months" not in translate_sql_expr(
            "DATEDIFF(MONTH, start_d, end_d)", resolver)

    def test_datediff_3arg_over_aggregate_refused(self):
        with pytest.raises(UntranslatableError):
            t("DATEDIFF(MONTH, MIN(start_d), MAX(end_d))")

    def test_datediff_2arg_nested_in_comparison(self):
        assert t("DATEDIFF(end_d, start_d) > 30") == \
            "diff_days ( [TRANSACTIONS::end_d] , [TRANSACTIONS::start_d] ) > 30"

    def test_datediff_3arg_nested_in_case(self):
        out = t("CASE WHEN DATEDIFF(DAY, start_d, end_d) > 30 "
                "THEN 'late' ELSE 'ok' END")
        assert ('sql_int_op ( "DATEDIFF(DAY, {0}, {1})" , [TRANSACTIONS::start_d] , '
                "[TRANSACTIONS::end_d] ) > 30") in out

    def test_months_between_keeps_order(self):
        # months_between(expr1, expr2) is positive when expr1 is later. BL-342: it is
        # fractional (8-digit rounding, month-end rule), so an exact pass-through.
        assert t("MONTHS_BETWEEN(end_d, start_d)") == (
            'sql_double_op ( "months_between({0}, {1})" , '
            "[TRANSACTIONS::end_d] , [TRANSACTIONS::start_d] )")

    def test_months_between_round_off_kept(self):
        assert t("months_between(end_d, start_d, false)") == (
            'sql_double_op ( "months_between({0}, {1}, FALSE)" , '
            "[TRANSACTIONS::end_d] , [TRANSACTIONS::start_d] )")

    def test_months_between_non_literal_round_off_refused(self):
        with pytest.raises(UntranslatableError):
            t("months_between(end_d, start_d, flag)")

    def test_months_between_over_aggregate_refused(self):
        with pytest.raises(UntranslatableError):
            t("months_between(MAX(end_d), MIN(start_d))")

    @pytest.mark.parametrize("src,out", [
        # BL-340: Databricks pos is 1-based; ThoughtSpot substr zero-based.
        ("SUBSTRING(s, 2, 3)", "substr ( [TRANSACTIONS::s] , 1 , 3 )"),
        ("SUBSTR(s, 2, 3)", "substr ( [TRANSACTIONS::s] , 1 , 3 )"),
        ("SUBSTRING(s, 4)", "substr ( [TRANSACTIONS::s] , 3 , strlen ( [TRANSACTIONS::s] ) )"),
        # a negative pos counts from the end — pass-through, never substr
        ("SUBSTRING(s, -3, 2)", 'sql_string_op ( "SUBSTRING({0}, -3, 2)" , [TRANSACTIONS::s] )'),
        ("SUBSTR(s, sub, 2)",
         'sql_string_op ( "SUBSTR({0}, {1}, 2)" , [TRANSACTIONS::s] , [TRANSACTIONS::sub] )'),
    ])
    def test_substring_one_based(self, src, out):
        assert t(src) == out

    def test_locate_swaps(self):
        assert t("LOCATE(sub, s)") == \
            "strpos ( [TRANSACTIONS::s] , [TRANSACTIONS::sub] )"

    def test_power_is_pow(self):
        assert t("POWER(x, 2)") == "pow ( [TRANSACTIONS::x] , 2 )"

    def test_if_then_else_form(self):
        assert t("IF(x > 1, 'a', 'b')") == \
            "( if ( [TRANSACTIONS::x] > 1 ) then 'a' else 'b' )"

    def test_median(self):
        assert t("MEDIAN(x)") == "median ( [TRANSACTIONS::x] )"

    def test_unknown_function_raises_with_doc_pointer(self):
        with pytest.raises(UntranslatableError,
                           match="PERCENTILE_CONT.*ts-databricks-formula-translation"):
            t("PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY x)")

    def test_passthrough_lower(self):
        assert t("LOWER(s)") == \
            'sql_string_op ( "LOWER({0})" , [TRANSACTIONS::s] )'

    def test_passthrough_upper(self):
        assert t("UPPER(s)") == \
            'sql_string_op ( "UPPER({0})" , [TRANSACTIONS::s] )'

    def test_passthrough_minute(self):
        assert t("MINUTE(ts_col)") == \
            'sql_int_op ( "MINUTE({0})" , [TRANSACTIONS::ts_col] )'

    def test_passthrough_second(self):
        assert t("SECOND(ts_col)") == \
            'sql_int_op ( "SECOND({0})" , [TRANSACTIONS::ts_col] )'

    def test_passthrough_date_format(self):
        assert t("DATE_FORMAT(dt, 'yyyy-MM')") == \
            "sql_string_op ( \"DATE_FORMAT({0}, 'yyyy-MM')\" , [TRANSACTIONS::dt] )"

    def test_to_date_args_not_double_wrapped(self):
        assert t("d >= TO_DATE('2024-05-01', 'yyyy-MM-dd')") == \
            "[TRANSACTIONS::d] >= to_date ( '2024-05-01' , 'yyyy-MM-dd' )"


# ---------------------------------------------------------------------------
# BL-171 — string functions that do NOT exist in ThoughtSpot
#
# `trim`, `ltrim`, `rtrim`, `replace`, `starts_with` and `ends_with` are all
# absent from the ThoughtSpot formula parser (live-verified 2026-07-29 and
# re-verified 2026-07-30 on se-thoughtspot; rejected with
# `Search did not find "<fn> ("`, error_code 14516). Replacement forms are the
# rows in ts-databricks-formula-translation.md + coverage-matrix #75/#76.
# ---------------------------------------------------------------------------

class TestNonExistentStringFunctions:
    def test_trim_pass_through(self):
        assert t("TRIM(s)") == \
            'sql_string_op ( "TRIM({0})" , [TRANSACTIONS::s] )'

    def test_ltrim_pass_through(self):
        assert t("LTRIM(s)") == \
            'sql_string_op ( "LTRIM({0})" , [TRANSACTIONS::s] )'

    def test_rtrim_pass_through(self):
        assert t("RTRIM(s)") == \
            'sql_string_op ( "RTRIM({0})" , [TRANSACTIONS::s] )'

    def test_replace_pass_through(self):
        assert t("REPLACE(s, 'a', 'b')") == (
            'sql_string_op ( "REPLACE({0}, {1}, {2})" , '
            "[TRANSACTIONS::s] , 'a' , 'b' )")

    def test_startswith_composition(self):
        assert t("STARTSWITH(s, 'A')") == \
            "( strpos ( [TRANSACTIONS::s] , 'A' ) = 1 )"

    def test_endswith_composition(self):
        # ENDSWITH had no _RENAME entry at all before BL-171 (unmapped).
        assert t("ENDSWITH(s, 'Z')") == (
            "( substr ( [TRANSACTIONS::s] , strlen ( [TRANSACTIONS::s] ) - "
            "strlen ( 'Z' ) , strlen ( 'Z' ) ) = 'Z' )")

    def test_two_arg_trim_is_flagged_not_narrowed(self):
        """TRIM(x, chars) has no 1-slot pass-through: emitting TRIM({0}) would
        silently drop the character set. Flag, don't narrow."""
        for src in ("TRIM(s, ' ')", "LTRIM(s, 'x')", "RTRIM(s, 'x')"):
            with pytest.raises(UntranslatableError, match="expects 1 argument"):
                t(src)

    def test_no_bare_non_existent_name_is_ever_emitted(self):
        for src in ("TRIM(s)", "LTRIM(s)", "RTRIM(s)",
                    "REPLACE(s, 'a', 'b')", "STARTSWITH(s, 'A')",
                    "ENDSWITH(s, 'Z')", "UPPER(TRIM(s))",
                    "CONCAT(TRIM(a), b)"):
            out = t(src)
            for bad in ("trim (", "ltrim (", "rtrim (", "replace (",
                        "starts_with (", "ends_with ("):
                assert bad not in out, f"{src} -> {out} emits {bad!r}"


class TestCaseWhen:
    def test_single_branch_golden(self):
        # ts-from-databricks.md Measure 6
        assert t("SUM(CASE WHEN status = 'returned' THEN 1 ELSE 0 END)") == \
            "sum ( if ( [TRANSACTIONS::status] = 'returned' ) then 1 else 0 )"

    def test_multi_branch_golden(self):
        # ts-from-databricks-sql-view.md Customer Segment
        assert t("CASE WHEN total_amount > 1000 THEN 'Premium' "
                 "WHEN total_amount > 100 THEN 'Standard' ELSE 'Basic' END") == \
            ("( if ( [TRANSACTIONS::total_amount] > 1000 ) then 'Premium' "
             "else if ( [TRANSACTIONS::total_amount] > 100 ) then 'Standard' else 'Basic' )")

    def test_no_else_defaults_null(self):
        assert t("CASE WHEN x = 1 THEN 'y' END") == \
            "( if ( [TRANSACTIONS::x] = 1 ) then 'y' else null )"


class TestPostfixConstructs:
    def test_not_column_equals_false(self):
        assert t("NOT is_return AND status = 'Completed'") == \
            "[TRANSACTIONS::is_return] = false and [TRANSACTIONS::status] = 'Completed'"

    def test_not_group(self):
        assert t("NOT (a = 1)") == "not ( ( [TRANSACTIONS::a] = 1 ) )"

    def test_in_expands_to_ors(self):
        assert t("status IN ('Completed', 'Shipped')") == \
            "( [TRANSACTIONS::status] = 'Completed' or [TRANSACTIONS::status] = 'Shipped' )"

    def test_between(self):
        assert t("churn_date BETWEEN '2024-05-01' AND '2025-04-30'") == \
            ("[TRANSACTIONS::churn_date] >= to_date ( '2024-05-01' , 'yyyy-MM-dd' ) "
             "and [TRANSACTIONS::churn_date] <= to_date ( '2025-04-30' , 'yyyy-MM-dd' )")

    def test_is_null(self):
        assert t("x IS NULL") == "isnull ( [TRANSACTIONS::x] )"

    def test_is_not_null(self):
        assert t("x IS NOT NULL") == "not ( isnull ( [TRANSACTIONS::x] ) )"

    def test_cast_unwraps_golden(self):
        # ts-from-databricks.md Measure 6 (full shape covered in golden task)
        assert t("CAST(SUM(x) AS DOUBLE) / COUNT(*)") == \
            "sum ( [TRANSACTIONS::x] ) / count ( 1 )"

    def test_like_is_a_bool_passthrough(self):
        # BL-362: the warehouse's own case-sensitive LIKE, exact by construction
        assert t("s LIKE 'a%'") == \
            'sql_bool_op ( "{0} LIKE \'a%\'" , [TRANSACTIONS::s] )'

    def test_like_escape_raises(self):
        with pytest.raises(UntranslatableError, match="ESCAPE"):
            t("s LIKE 'a!%' ESCAPE '!'")

    def test_not_in_becomes_and_chain(self):
        # BL-316 item 3 (was a documented gap until 2026-09-28)
        assert t("x NOT IN (1, 2)") == \
            "( [TRANSACTIONS::x] != 1 and [TRANSACTIONS::x] != 2 )"

    def test_not_in_after_and(self):
        assert t("a = 'c' AND v NOT IN ('Media', 'Data Services')") == (
            "[TRANSACTIONS::a] = 'c' and ( [TRANSACTIONS::v] != 'Media' and "
            "[TRANSACTIONS::v] != 'Data Services' )")

    def test_not_in_with_null_raises(self):
        with pytest.raises(UntranslatableError, match="NULL"):
            t("x NOT IN ('a', NULL)")

    def test_not_between_still_raises(self):
        with pytest.raises(UntranslatableError, match="NOT BETWEEN"):
            t("x NOT BETWEEN 1 AND 2")

    def test_not_comparison_wraps(self):
        assert t("NOT status = 'Completed'") == \
            "not ( [TRANSACTIONS::status] = 'Completed' )"

    def test_not_is_null_wraps(self):
        assert t("NOT x IS NULL") == "not ( isnull ( [TRANSACTIONS::x] ) )"

    def test_nullif_marker_never_leaks_through_is(self):
        assert t("NULLIF(x, 0) IS NULL") == \
            "isnull ( ( if ( [TRANSACTIONS::x] = 0 ) then null else [TRANSACTIONS::x] ) )"  # BL-344

    def test_not_ident_in_translates_via_expr(self):
        # NOT x IN (…) with the ident before IN routes through _expr:
        assert t("NOT x IN (1, 2)") == \
            "not ( ( [TRANSACTIONS::x] = 1 or [TRANSACTIONS::x] = 2 ) )"

    def test_not_flag_inside_case(self):
        assert t("CASE WHEN NOT is_return THEN 1 ELSE 0 END") == \
            "( if ( [TRANSACTIONS::is_return] = false ) then 1 else 0 )"

    def test_not_comparison_inside_case(self):
        assert t("CASE WHEN NOT status = 'x' THEN 1 ELSE 0 END") == \
            "( if ( not ( [TRANSACTIONS::status] = 'x' ) ) then 1 else 0 )"

    def test_between_compound_left_operand_raises(self):
        with pytest.raises(UntranslatableError, match="parenthesize"):
            t("price * qty BETWEEN 10 AND 20")

    def test_is_compound_left_operand_raises(self):
        with pytest.raises(UntranslatableError, match="parenthesize"):
            t("a + b IS NULL")

    def test_between_parenthesized_compound_translates(self):
        assert t("(price * qty) BETWEEN 10 AND 20") == (
            "( [TRANSACTIONS::price] * [TRANSACTIONS::qty] ) >= 10 and "
            "( [TRANSACTIONS::price] * [TRANSACTIONS::qty] ) <= 20")

    def test_and_in_guard_rail_still_translates(self):
        # 'and'/'or' are deliberately excluded from the compound-operand
        # guard — b IN (...) after 'a = 1 AND' must still pop b, not raise.
        assert t("a = 1 AND status IN ('x', 'y')") == (
            "[TRANSACTIONS::a] = 1 and "
            "( [TRANSACTIONS::status] = 'x' or [TRANSACTIONS::status] = 'y' )")


class TestTruncatedInput:
    def test_dangling_is_raises(self):
        with pytest.raises(UntranslatableError, match="end of expression"):
            t("x IS")

    def test_dangling_cast_raises(self):
        with pytest.raises(UntranslatableError, match="end of expression"):
            t("CAST(x AS")


class TestSafeDivide:
    def test_divide_by_nullif(self):
        # BL-357: ThoughtSpot `/` is already NULL on a zero divisor; safe_divide was 0
        assert t("SUM(a) / NULLIF(SUM(b), 0)") == \
            "sum ( [TRANSACTIONS::a] ) / sum ( [TRANSACTIONS::b] )"

    def test_coalesce_safe_divide_zero(self):
        # BL-357: 0 on a zero divisor AND on a NULL operand — safe_divide alone is NULL there
        assert t("COALESCE(SUM(a) / NULLIF(SUM(b), 0), 0)") == (
            "ifnull ( safe_divide ( sum ( [TRANSACTIONS::a] ) , sum ( [TRANSACTIONS::b] ) ) , 0 )")
        assert t("COALESCE(a / NULLIF(b, 0), -1)") == \
            "ifnull ( [TRANSACTIONS::a] / [TRANSACTIONS::b] , - 1 )"

    def test_standalone_nullif_zero(self):
        assert t("NULLIF(x, 0)") == "( if ( [TRANSACTIONS::x] = 0 ) then null else [TRANSACTIONS::x] )"  # BL-344

    def test_nullif_nonzero_raises(self):
        with pytest.raises(UntranslatableError, match="NULLIF"):
            t("NULLIF(x, 5)")

    def test_coalesce_two_args(self):
        assert t("COALESCE(a, b)") == \
            "( if ( [TRANSACTIONS::a] != null ) then [TRANSACTIONS::a] else [TRANSACTIONS::b] )"

    def test_coalesce_three_args(self):
        # BL-362: n-ary COALESCE, as sv_sql
        assert t("COALESCE(a, b, c)") == (
            "( if ( [TRANSACTIONS::a] != null ) then [TRANSACTIONS::a] else "
            "if ( [TRANSACTIONS::b] != null ) then [TRANSACTIONS::b] else [TRANSACTIONS::c] )")


class TestAggregateFilterClause:
    """BL-316 item 4 — FILTER (WHERE …) anywhere in an expression, not only as
    the whole measure (the `FILTER … / NULLIF(…)` shape used to fail)."""

    def test_filter_then_divide(self):
        assert t("SUM(r) FILTER (WHERE o = 'current') / NULLIF(SUM(s), 0)") == (
            "sum_if ( [TRANSACTIONS::o] = 'current' , "
            "[TRANSACTIONS::r] ) / sum ( [TRANSACTIONS::s] )")

    def test_filter_both_sides_of_minus(self):
        assert t("SUM(r) FILTER (WHERE o = 'a') - SUM(r) FILTER (WHERE o = 'b')") == (
            "sum_if ( [TRANSACTIONS::o] = 'a' , [TRANSACTIONS::r] ) - "
            "sum_if ( [TRANSACTIONS::o] = 'b' , [TRANSACTIONS::r] )")

    def test_count_distinct_filter(self):
        assert t("COUNT(DISTINCT c) FILTER (WHERE o = 'a') * 1") == (
            "unique_count_if ( [TRANSACTIONS::o] = 'a' , [TRANSACTIONS::c] ) * 1")

    def test_median_filter_raises(self):
        with pytest.raises(UntranslatableError, match="no native"):
            t("MEDIAN(x) FILTER (WHERE o = 'a') + 1")

    def test_filter_without_where_raises(self):
        with pytest.raises(UntranslatableError, match="FILTER expects"):
            t("SUM(x) FILTER (o = 'a') + 1")


class TestEmptyOverWindow:
    """BL-316 item 5 — SUM(SUM(x)) OVER () share-of-total denominator."""

    def test_sum_of_sum(self):
        # x / NULLIF(y, 0) is plain division (BL-357), left-associative as in SQL: the
        # product is bracketed, since ThoughtSpot reads `a * b / c` as `a * ( b / c )`
        # (BL-365)
        assert t("SUM(x) * 100.0 / NULLIF(SUM(SUM(x)) OVER (), 0)") == (
            "( sum ( [TRANSACTIONS::x] ) * 100.0 ) / group_aggregate "
            "( sum ( [TRANSACTIONS::x] ) , { } , query_filters ( ) )")

    def test_sum_of_count(self):
        assert t("SUM(COUNT(x)) OVER ()") == \
            "group_aggregate ( count ( [TRANSACTIONS::x] ) , { } , query_filters ( ) )"

    def test_sum_of_avg_raises(self):
        # a sum of per-group averages is not an average — no LOD equivalent
        with pytest.raises(UntranslatableError, match="roll-up"):
            t("SUM(AVG(x)) OVER ()")

    def test_sum_of_ratio_raises(self):
        # review finding A: a sum of per-group ratios is not a ratio of totals
        with pytest.raises(UntranslatableError, match="roll-up"):
            t("SUM(SUM(a) / SUM(b)) OVER ()")
        with pytest.raises(UntranslatableError, match="roll-up"):
            t("SUM(SUM(a) * 2) OVER ()")

    def test_partitioned_over_raises(self):
        with pytest.raises(UntranslatableError, match="empty OVER"):
            t("SUM(SUM(x)) OVER (PARTITION BY r)")


class TestAggregateHook:
    """BL-316 item 7 — the window hook wraps every aggregate."""

    @staticmethod
    def hook(agg, inner):
        return f"W{agg} ( {inner} )"

    def test_each_side_of_ratio_wrapped(self):
        assert translate_sql_expr("SUM(a) / NULLIF(SUM(b), 0)", _resolver,
                                  agg_hook=self.hook) == (
            "WSUM ( [TRANSACTIONS::a] ) / WSUM ( [TRANSACTIONS::b] )")

    def test_filter_becomes_null_else_under_hook(self):
        assert translate_sql_expr("SUM(a) FILTER (WHERE o = 'x')", _resolver,
                                  agg_hook=self.hook) == (
            "WSUM ( if ( [TRANSACTIONS::o] = 'x' ) then [TRANSACTIONS::a] else null )")

    def test_count_distinct_under_hook_raises(self):
        with pytest.raises(UntranslatableError, match="DISTINCT"):
            translate_sql_expr("COUNT(DISTINCT a)", _resolver, agg_hook=self.hook)


class TestTranslatorTraps8b:
    """Task 8b (translator-traps audit): a construct with no exact ThoughtSpot form is
    refused, never translated to the nearest function."""

    @pytest.mark.parametrize("target", ["TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ"])
    def test_cast_to_timestamp_is_refused(self, target):
        # trap 11: it was to_date, which drops the time of day
        with pytest.raises(UntranslatableError, match="time of day"):
            t(f"CAST(order_ts AS {target})")

    def test_cast_to_date_still_translates(self):
        assert t("CAST(order_ts AS DATE)") == "to_date ( [TRANSACTIONS::order_ts] )"


class TestRowPassThroughOverAggregate8b:
    """Task 8b, trap 14: a row-level sql_*_op pass-through cannot wrap an aggregate. The
    audit's reproductions; SUBSTRING already refused this shape."""

    @pytest.mark.parametrize("sql", [
        "UPPER(MAX(s))", "LOWER(MIN(s))", "TRIM(MAX(s))",
        "MINUTE(MAX(d))", "SECOND(MAX(d))",
        "DATE_FORMAT(MAX(d), 'yyyy-MM')",
        "DATE_TRUNC('hour', MAX(d))",
        "REPLACE(MAX(s), 'a', 'b')",
        "MAX(s) LIKE 'A%'",
        "SUBSTRING(MAX(s), 0, 3)",
    ])
    def test_refused(self, sql):
        with pytest.raises(UntranslatableError,
                           match="over an aggregate has no exact ThoughtSpot form"):
            t(sql)

    def test_measure_reference_counts_as_an_aggregate(self):
        from ts_cli.databricks.mv_parse import parse_metric_view
        from ts_cli.databricks.mv_translate import translate_metric_view
        mv = """
version: 1.1
source: cat.sch.orders
dimensions:
  - name: region
    expr: source.REGION
measures:
  - name: top_name
    expr: MAX(source.CUSTOMER_NAME)
  - name: top_name_upper
    expr: UPPER(MEASURE(top_name))
  - name: revenue
    expr: SUM(source.AMOUNT)
  - name: revenue_whole
    expr: CAST(MEASURE(revenue) AS BIGINT)
"""
        out = translate_metric_view(parse_metric_view(mv), {"source": "ORDERS"})
        skipped = {s["name"]: s["reason"] for s in out["skipped"]}
        assert "over an aggregate" in skipped["top_name_upper"]
        # native, as CAST(SUM(x) AS BIGINT) is (fix round 1, Important 2)
        whole = {e["name"]: e["ts_expr"] for e in out["translated"]}["revenue_whole"]
        assert whole.startswith("( if ( ( sum ( [ORDERS::AMOUNT] ) ) >= 0 ) then floor")

    @pytest.mark.parametrize("sql,ts", [
        ("UPPER(s)", 'sql_string_op ( "UPPER({0})" , [TRANSACTIONS::s] )'),
        ("MAX(UPPER(s))", 'max ( sql_string_op ( "UPPER({0})" , [TRANSACTIONS::s] ) )'),
        ("CAST(SUM(x) AS BIGINT)",
         "( if ( sum ( [TRANSACTIONS::x] ) >= 0 ) then floor ( sum ( [TRANSACTIONS::x] ) ) "
         "else ceil ( sum ( [TRANSACTIONS::x] ) ) )"),
    ])
    def test_row_level_or_native_still_translates(self, sql, ts):
        assert t(sql) == ts


def _date_resolver(path: str) -> str:
    return _resolver(path)


_date_resolver.date_only_refs = {"[TRANSACTIONS::order_date]"}  # type: ignore[attr-defined]


class TestDateAddUnitForm8b:
    """Task 8b side finding: DATE_ADD(unit, n, d) read the unit as a column —
    add_days ( [TRANSACTIONS::day] , 1 , [TRANSACTIONS::d] )."""

    @pytest.mark.parametrize("sql,ts", [
        ("DATE_ADD(DAY, 7, order_date)", "add_days ( [TRANSACTIONS::order_date] , 7 )"),
        ("DATE_ADD(day, -1, order_date)", "add_days ( [TRANSACTIONS::order_date] , - 1 )"),
        ("DATE_ADD(MONTH, 1, order_date)", "add_months ( [TRANSACTIONS::order_date] , 1 )"),
    ])
    def test_day_and_month_over_a_date_column(self, sql, ts):
        assert translate_sql_expr(sql, _date_resolver) == ts

    @pytest.mark.parametrize("sql", [
        "DATE_ADD(day, 1, d)",             # the audit's reproduction: d's type is unknown
        "DATE_ADD(MONTH, 1, order_ts)",
        "DATE_ADD(QUARTER, 1, order_date)",
        "DATE_ADD(HOUR, 1, order_date)",
        "DATE_ADD(WEEK, 1, order_date)",
        "DATE_ADD(YEAR, 1, order_date)",
        "DATE_ADD(DAYOFYEAR, 1, order_date)",
    ])
    def test_other_units_or_unknown_types_are_refused(self, sql):
        with pytest.raises(UntranslatableError, match="DATE_ADD"):
            translate_sql_expr(sql, _date_resolver)

    def test_unit_is_never_resolved_as_a_column(self):
        with pytest.raises(UntranslatableError):
            t("DATE_ADD(day, 1, d)")

    def test_two_argument_form_reads_a_column_named_like_a_unit(self):
        # its type is unknown, so it is cut to a date (fix round 1, Critical 1)
        assert t("DATE_ADD(day, 30)") == "add_days ( date ( [TRANSACTIONS::day] ) , 30 )"

    def test_unknown_unit_is_refused(self):
        with pytest.raises(UntranslatableError, match="DATE_ADD"):
            t("DATE_ADD(fortnight, 1, order_date)")


class TestTwoArgumentDateArithmetic8bR1:
    """Task 8b fix round 1, Critical 1. Databricks DATE_ADD(d, n) and ADD_MONTHS(d, n)
    return a DATE: a TIMESTAMP argument is cast to DATE first. ThoughtSpot's add_days /
    add_months compile to CAST(d as TIMESTAMP) + n * INTERVAL '1 DAY' / '1 MONTH' (M2
    dbx-date-006/007), which keeps the time of day, so a d not known to be a DATE is cut to
    a date first: date ( d ) is CAST(… AS date) on a DATETIME and nothing on a DATE
    (thoughtspot-formula-patterns.md, `date`)."""

    @pytest.mark.parametrize("sql,ts", [
        ("DATE_ADD(order_ts, 1)", "add_days ( date ( [TRANSACTIONS::order_ts] ) , 1 )"),
        ("ADD_MONTHS(order_ts, 1)", "add_months ( date ( [TRANSACTIONS::order_ts] ) , 1 )"),
        ("DATE_ADD(order_ts, -7)", "add_days ( date ( [TRANSACTIONS::order_ts] ) , - 7 )"),
        ("DATE_ADD(CURRENT_TIMESTAMP(), 1)", "add_days ( date ( now ( ) ) , 1 )"),
    ])
    def test_a_value_of_unknown_type_is_cut_to_a_date(self, sql, ts):
        assert t(sql) == ts

    @pytest.mark.parametrize("sql,ts", [
        ("DATE_ADD(CURRENT_DATE(), 1)", "add_days ( today ( ) , 1 )"),
        ("DATE_ADD(DATE_ADD(order_ts, 1), 1)",
         "add_days ( add_days ( date ( [TRANSACTIONS::order_ts] ) , 1 ) , 1 )"),
        ("ADD_MONTHS(DATE_TRUNC('MONTH', order_ts), 1)",
         "add_months ( start_of_month ( [TRANSACTIONS::order_ts] ) , 1 )"),
    ])
    def test_a_date_only_value_is_not_cut_again(self, sql, ts):
        assert t(sql) == ts

    @pytest.mark.parametrize("sql,ts", [
        ("DATE_ADD(order_date, 30)", "add_days ( [TRANSACTIONS::order_date] , 30 )"),
        ("ADD_MONTHS(order_date, 1)", "add_months ( [TRANSACTIONS::order_date] , 1 )"),
    ])
    def test_a_known_date_column_keeps_the_number_matched_form(self, sql, ts):
        assert translate_sql_expr(sql, _date_resolver) == ts

    def test_a_timestamp_column_is_cut_to_a_date_even_with_column_types(self):
        assert translate_sql_expr("ADD_MONTHS(order_ts, 2)", _date_resolver) == (
            "add_months ( date ( [TRANSACTIONS::order_ts] ) , 2 )")

