"""`ts formula translate --from snowflake|databricks`: a conditional that is an operand stays
grouped all the way to the formula shown to the user.

ThoughtSpot's `else` is greedy (BL-632): `if ( q != null ) then q else 0 * p` multiplies only
the else branch. Live-checked on ps-internal 26.11 (2026-12-03): that bare form summed to
14175 over a model where the bracketed `( if … else 0 ) * 2` summed to 28350. The translators
group every conditional (test_conditional_grouping.py); these tests pin the path through the
formula-translate adapter, whose `sqlf_unwrap_conditional` drops the group of a conditional
standing alone and must never drop one an operator touches.
"""
import pytest

from ts_cli.formula_translate import engine

SQL = pytest.mark.parametrize("dialect", ["snowflake", "databricks"])

COALESCE_Q = "( if ( [TABLE::q] != null ) then [TABLE::q] else 0 )"


def _formula(expr: str, dialect: str) -> str:
    out = engine.translate(expr, dialect)
    assert out["status"] == "TRANSLATED", out
    return out["formula"]


@SQL
@pytest.mark.parametrize("expr, expected", [
    ("COALESCE(q,0)*p", f"{COALESCE_Q} * [TABLE::p]"),
    ("p*COALESCE(q,0)", f"[TABLE::p] * {COALESCE_Q}"),
    ("CASE WHEN q>0 THEN 1 ELSE 0 END + 1", "( if ( [TABLE::q] > 0 ) then 1 else 0 ) + 1"),
    ("NVL(a,0)/b", "ifnull ( [TABLE::a] , 0 ) / [TABLE::b]"),
    ("b/NVL(a,0)", "[TABLE::b] / ifnull ( [TABLE::a] , 0 )"),
    ("p - COALESCE(q,0)", f"[TABLE::p] - {COALESCE_Q}"),
    ("COALESCE(q,0) * COALESCE(r,0)",
     f"{COALESCE_Q} * ( if ( [TABLE::r] != null ) then [TABLE::r] else 0 )"),
    ("p / CASE WHEN q>0 THEN q ELSE 1 END",
     "[TABLE::p] / ( if ( [TABLE::q] > 0 ) then [TABLE::q] else 1 )"),
])
def test_a_conditional_operand_keeps_its_group(dialect, expr, expected):
    assert _formula(expr, dialect) == expected


@pytest.mark.parametrize("dialect, expr", [
    ("snowflake", "IFF(q>0,q,0)*p"),
    ("databricks", "IF(q>0,q,0)*p"),
])
def test_iff_and_if_operands_keep_their_group(dialect, expr):
    assert _formula(expr, dialect) == \
        "( if ( [TABLE::q] > 0 ) then [TABLE::q] else 0 ) * [TABLE::p]"


@SQL
def test_a_conditional_standing_alone_is_shown_without_the_group(dialect):
    assert _formula("COALESCE(q,0)", dialect) == \
        "if ( [TABLE::q] != null ) then [TABLE::q] else 0"
