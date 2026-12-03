"""ThoughtSpot `sql_*_op` pass-throughs -> Databricks SQL (`ts databricks build-mv`).

Audit finding 9.1 (2026-12-03): the emitter accepted three names ThoughtSpot does not
have (`sql_str_op`, `sql_number_op`, `sql_datetime_op`), missed two it does
(`sql_double_op`, `sql_date_time_op`), and refused the `{n}` template form every
from-converter emits (`sql_string_op ( "UPPER({0})" , [T::region] )`, invariant PT2) —
so a Model built by ts-convert-from-databricks-mv carrying a pass-through could not
round-trip to a Metric View.
"""
import re
from pathlib import Path

import pytest

from ts_cli.databricks.mv_emit_expr import UntranslatableError, parse_formula
from ts_cli.databricks.mv_emit_sql import PASSTHROUGH_FN, emit_sql
from ts_cli.databricks.mv_sql import translate_sql_expr
from ts_cli.sql_passthrough import (
    AGGREGATE_PASSTHROUGH_OPS,
    SCALAR_PASSTHROUGH_OPS,
    bind_passthrough_template,
)

_PATTERNS_DOC = (Path(__file__).resolve().parents[3]
                 / "agents/shared/schemas/thoughtspot-formula-patterns.md")


def _res(node):
    return f"source.{node['column']}"


def e(expr):
    return emit_sql(parse_formula(expr), _res)


def _documented_passthrough_ops() -> set[str]:
    """Every `sql_*_op` row of the SQL Pass-Through Functions table."""
    text = _PATTERNS_DOC.read_text(encoding="utf-8")
    section = text.split("## SQL Pass-Through Functions", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `(sql_\w+?_op)\(", section, re.MULTILINE))


class TestNamesMatchTheReference:
    def test_scalar_set_is_the_documented_set(self):
        documented = {n for n in _documented_passthrough_ops() if "aggregate" not in n}
        assert documented, "no sql_*_op rows parsed from thoughtspot-formula-patterns.md"
        assert PASSTHROUGH_FN == SCALAR_PASSTHROUGH_OPS == documented

    def test_aggregate_set_is_the_documented_set(self):
        documented = {n for n in _documented_passthrough_ops() if "aggregate" in n}
        assert documented
        assert AGGREGATE_PASSTHROUGH_OPS == documented

    @pytest.mark.parametrize("fn", ["sql_str_op", "sql_number_op", "sql_datetime_op"])
    def test_names_thoughtspot_does_not_have_are_refused(self, fn):
        with pytest.raises(UntranslatableError, match=r"no Databricks translation"):
            e(f"{fn} ( \"UPPER({{0}})\" , [T::s] )")

    @pytest.mark.parametrize("fn", sorted(AGGREGATE_PASSTHROUGH_OPS))
    def test_aggregate_passthrough_is_refused_loudly(self, fn):
        with pytest.raises(UntranslatableError, match=r"aggregate pass-through"):
            e(f"{fn} ( \"MAX({{0}})\" , [T::s] )")


class TestTemplateForm:
    @pytest.mark.parametrize("fn", sorted(SCALAR_PASSTHROUGH_OPS))
    def test_one_bound_argument(self, fn):
        assert e(f'{fn} ( "F({{0}})" , [T::a] )') == "F(source.a)"

    @pytest.mark.parametrize("fn", sorted(SCALAR_PASSTHROUGH_OPS))
    def test_two_bound_arguments(self, fn):
        assert e(f'{fn} ( "F({{0}}, {{1}})" , [T::a] , [T::b] )') == "F(source.a, source.b)"

    @pytest.mark.parametrize("fn", sorted(SCALAR_PASSTHROUGH_OPS))
    def test_literal_form_still_works(self, fn):
        assert e(f"{fn} ( 'x + y' )") == "x + y"

    def test_zero_argument_template(self):
        assert e('sql_double_op ( "PI()" )') == "PI()"

    def test_placeholders_out_of_order_and_repeated(self):
        assert e('sql_string_op ( "CONCAT({1}, {0}, {1})" , [T::a] , [T::b] )') == (
            "CONCAT(source.b, source.a, source.b)")

    def test_single_quoted_template(self):
        assert e("sql_string_op ( 'UPPER({0})' , [T::s] )") == "UPPER(source.s)"

    def test_template_literal_quoting_preserved(self):
        assert e('sql_string_op ( "get_json_object({0}, \'$.address\')" , [T::j] )') == (
            "get_json_object(source.j, '$.address')")
        assert e('sql_bool_op ( "{0} LIKE \'O\'\'B%\'" , [T::s] )') == "source.s LIKE 'O''B%'"

    def test_bound_string_literal_written_as_databricks_reads_it(self):
        # the from-direction binds a quote-bearing literal as {n} (BL-365); it is emitted
        # with Databricks' backslash escape, not ThoughtSpot's spelling
        assert e('sql_string_op ( "REPLACE({0}, {1}, {2})" , [T::n] , "it\'s" , \'b\' )') == (
            "REPLACE(source.n, 'it\\'s', 'b')")

    def test_bound_argument_holding_a_comma(self):
        assert e('sql_string_op ( "UPPER({0})" , concat ( [T::a] , \', \' ) )') == (
            "UPPER(CONCAT(source.a, ', '))")

    def test_bound_argument_holding_a_brace_is_not_rebound(self):
        assert e('sql_string_op ( "CONCAT({0}, {1})" , \'{1}\' , [T::b] )') == (
            "CONCAT('{1}', source.b)")

    def test_compound_bound_argument_is_bracketed(self):
        assert e('sql_double_op ( "{0} * 2" , [T::a] + [T::b] )') == "(source.a + source.b) * 2"

    def test_nested_passthrough(self):
        assert e('sql_string_op ( "UPPER({0})" , sql_string_op ( "TRIM({0})" , [T::s] ) )') == (
            "UPPER((TRIM(source.s)))")

    def test_template_form_is_bracketed_as_an_operand(self):
        assert e('sql_double_op ( "{0} + 1" , [T::a] ) * 2') == "(source.a + 1) * 2"


class TestTemplateRefusals:
    def test_placeholder_inside_a_string_literal_is_refused(self):
        # whether ThoughtSpot substitutes a {n} inside a quoted SQL literal is unverified
        with pytest.raises(UntranslatableError, match=r"inside a quoted"):
            e('sql_string_op ( "CONCAT({0}, \'{0}\')" , [T::a] )')

    def test_placeholder_out_of_range(self):
        with pytest.raises(UntranslatableError, match=r"\{1\}.*1 argument"):
            e('sql_string_op ( "CONCAT({0}, {1})" , [T::a] )')

    def test_placeholder_with_no_bound_arguments(self):
        with pytest.raises(UntranslatableError, match=r"\{0\}.*0 argument"):
            e('sql_string_op ( "UPPER({0})" )')

    def test_unreferenced_bound_argument(self):
        with pytest.raises(UntranslatableError, match=r"never references"):
            e('sql_string_op ( "UPPER({0})" , [T::a] , [T::b] )')

    def test_non_placeholder_brace(self):
        with pytest.raises(UntranslatableError, match=r"brace"):
            e('sql_string_op ( "F({x})" , [T::a] )')

    def test_template_must_be_a_string_literal(self):
        with pytest.raises(UntranslatableError, match=r"string-literal SQL template"):
            e("sql_string_op ( [T::a] )")

    def test_no_arguments(self):
        with pytest.raises(UntranslatableError, match=r"string-literal SQL template"):
            emit_sql({"node": "call", "fn": "sql_string_op", "args": []}, _res)

    def test_unterminated_literal_in_template(self):
        with pytest.raises(UntranslatableError, match=r"unterminated"):
            bind_passthrough_template("sql_string_op", "CONCAT({0}, 'x)", ["a"])


class TestRoundTripFromDatabricks:
    """The pass-throughs ts-convert-from-databricks-mv writes, read back by build-mv."""

    @staticmethod
    def _from_dbx(sql: str) -> str:
        return translate_sql_expr(sql, lambda name: f"[T::{name}]")

    @pytest.mark.parametrize("sql, ts_fn, back", [
        ("UPPER(region)", "sql_string_op", "UPPER(source.region)"),
        ("REPLACE(name, 'a', 'b')", "sql_string_op", "REPLACE(source.name, 'a', 'b')"),
        ("REPLACE(name, 'it\\'s', 'b')", "sql_string_op",
         "REPLACE(source.name, 'it\\'s', 'b')"),
        ("MONTHS_BETWEEN(a, b)", "sql_double_op", "months_between(source.a, source.b)"),
        ("ATAN2(y, x)", "sql_double_op", "ATAN2(source.y, source.x)"),
        ("PI()", "sql_double_op", "PI()"),
        ("INSTR(s, 'x')", "sql_int_op", "instr(source.s, 'x')"),
        ("CONCAT_WS('-', a, b)", "sql_string_op", "concat_ws('-', source.a, source.b)"),
        ("SUBSTR(s, -3, 2)", "sql_string_op", "SUBSTR(source.s, -3, 2)"),
        ("DATEDIFF(week, a, b)", "sql_int_op", "DATEDIFF(WEEK, source.a, source.b)"),
        ("CAST(x AS DECIMAL(10,2))", "sql_double_op", "CAST(source.x AS DECIMAL(10,2))"),
        ("s LIKE 'A%'", "sql_bool_op", "source.s LIKE 'A%'"),
    ])
    def test_round_trip(self, sql, ts_fn, back):
        ts = self._from_dbx(sql)
        assert ts.startswith(ts_fn), ts
        assert e(ts) == back

    def test_date_time_op_round_trip(self):
        # a sub-day DATE_TRUNC has no native bucket, so the from-direction emits
        # sql_date_time_op — one of the names the emitter used to refuse
        ts = self._from_dbx("DATE_TRUNC('HOUR', ts)")
        assert ts.startswith("sql_date_time_op"), ts
        assert e(ts) == "DATE_TRUNC('HOUR', source.ts)"
