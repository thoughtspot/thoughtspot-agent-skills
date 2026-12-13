"""Finding the date-format argument of to_date / to_string calls in a formula expression."""
from __future__ import annotations

from ts_cli.date_formats import rules
from ts_cli.date_formats.detect import FORMAT_FUNCTIONS, find_format_calls


def test_literal():
    [c] = find_format_calls("to_date ( [Month] , 'yyyy-mm' )")
    assert (c.func, c.fmt, c.literal) == ("to_date", "yyyy-mm", "'yyyy-mm'")


def test_nested_and_case():
    calls = find_format_calls("concat ( TO_STRING ( [d] , 'yyyymm' ) , to_date ( [s] , '%Y' ) )")
    assert [(c.func, c.fmt) for c in calls] == [("to_string", "yyyymm"), ("to_date", "%Y")]


def test_non_literal():
    [c] = find_format_calls("to_date ( [s] , [fmt param] )")
    assert c.fmt is None and c.literal is None and c.arg_text.strip() == "[fmt param]"


def test_one_arg_to_string_ignored():
    assert find_format_calls("to_string ( [n] )") == []


def test_inside_literal_ignored():
    assert find_format_calls("concat ( 'to_date ( x , ''yyyy'' )' , [a] )") == []


def test_bracket_name_ignored():
    assert find_format_calls("[to_date ( x , 'yyyy' )] + 1") == []


def test_passthrough_ignored():
    assert find_format_calls("sql_string_op ( \"FORMAT_DATE('%Y', {0})\" , [d] )") == []


def test_format_call_inside_passthrough_sql_ignored():
    assert find_format_calls("sql_date_op ( \"to_date({0}, 'yyyy-mm')\" , [s] )") == []


def test_comma_inside_literal():
    [c] = find_format_calls("to_date ( [s] , 'dd, mm yyyy' )")
    assert c.fmt == "dd, mm yyyy"


def test_function_list_matches_rules():
    # rules.rate() raises for a function it has no direction for; the two lists must agree.
    assert set(FORMAT_FUNCTIONS) == rules._FORMATTING | rules._PARSING


def test_doubled_quote_stays_two_quotes():
    # ThoughtSpot reads a doubled quote in a single-quoted literal as two quotes (BL-365).
    [c] = find_format_calls("to_string ( [d] , 'yyyy''Q''q' )")
    assert (c.fmt, c.literal) == ("yyyy''Q''q", "'yyyy''Q''q'")


def test_backslash_escape_reads_as_the_character():
    [c] = find_format_calls(r"to_string ( [d] , 'yyyy\-mm' )")
    assert (c.fmt, c.literal) == ("yyyy-mm", r"'yyyy\-mm'")


def test_double_quoted_format():
    [c] = find_format_calls('to_date ( [s] , "yyyy-mm" )')
    assert (c.fmt, c.literal) == ("yyyy-mm", '"yyyy-mm"')


def test_position_locates_the_one_format_argument():
    expr = "if ( [f] = 'yyyy-mm' ) then to_string ( [d] , 'yyyy-mm' ) else 'yyyy-mm'"
    [c] = find_format_calls(expr)
    assert expr[c.start:c.end] == "'yyyy-mm'"
    assert c.start == expr.index("'yyyy-mm'", expr.index("to_string"))


def test_position_of_a_non_literal_argument():
    expr = "to_date ( [s] ,  concat ( 'yyyy' , '-mm' )  )"
    [c] = find_format_calls(expr)
    assert expr[c.start:c.end] == "concat ( 'yyyy' , '-mm' )"


def test_bracket_name_with_paren_and_comma_inside_args():
    [c] = find_format_calls("to_date ( [Order (raw), text] , 'yyyy' )")
    assert c.fmt == "yyyy"


def test_nested_call_in_value_argument():
    calls = find_format_calls("to_string ( to_date ( [s] , 'yyyy' ) , 'mm' )")
    assert [(c.func, c.fmt) for c in calls] == [("to_string", "mm"), ("to_date", "yyyy")]


def test_expression_argument_is_not_a_literal():
    [c] = find_format_calls("to_date ( [s] , concat ( 'yyyy' , '-mm' ) )")
    assert (c.fmt, c.literal) == (None, None)
    assert c.arg_text.strip() == "concat ( 'yyyy' , '-mm' )"


def test_identifier_ending_in_function_name_ignored():
    assert find_format_calls("my_to_date ( [s] , 'yyyy' )") == []


def test_unclosed_call_ignored():
    assert find_format_calls("to_date ( [s] , 'yyyy'") == []
