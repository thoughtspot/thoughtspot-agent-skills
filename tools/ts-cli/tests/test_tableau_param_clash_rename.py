"""BL-668 — a calculation named like a parameter is renamed `<name> Selection` BEFORE
Tableau references resolve, so a reference to the calculation follows the rename and a
reference to the parameter stays on the parameter.

Before the fix the rename happened after translation, when calc and parameter refs had
both become `[QTY]`: `QTY Doubled = [QTY] * 2` then bound to the parameter (the constant
10, not SUM(QUANTITY) x 10) and lint passed it.
"""
from __future__ import annotations

import json

import yaml
from typer.testing import CliRunner

from ts_cli.cli import app
from ts_cli.tableau.params import rename_param_clashing_calcs
from ts_cli.tableau.verify import verify_conversion

runner = CliRunner()

_TWB = """<?xml version='1.0'?>
<workbook><datasources>
  <datasource name='Parameters'>
    <column caption='QTY' datatype='integer' name='[{pname}]' param-domain-type='any'
            role='measure' type='quantitative' value='5'>
      <calculation class='tableau' formula='5'/>
    </column>
  </datasource>
  <datasource name='federated.a' caption='Orders'>
    <relation name='Orders' type='table' table='[db].[s].[Orders]'/>
    <column name='[QUANTITY]' datatype='real' role='measure' caption='Quantity'/>
    <column name='[{cname}]' caption='QTY' datatype='real' role='measure' type='quantitative'>
      <calculation class='tableau' formula='SUM([QUANTITY]) * [Parameters].[{pname}]'/>
    </column>
    <column name='[Calculation_2]' caption='QTY Doubled' datatype='real' role='measure'
            type='quantitative'>
      <calculation class='tableau' formula='[{cname}] * 2'/>
    </column>
    <column name='[Calculation_3]' caption='Param Plus' datatype='real' role='measure'
            type='quantitative'>
      <calculation class='tableau' formula='SUM([QUANTITY]) + [Parameters].[{pname}]'/>
    </column>
  </datasource>
</datasources></workbook>
"""


def _build(tmp_path, pname="Parameter 1", cname="Calculation_1"):
    twb = tmp_path / "wb.twb"
    twb.write_text(_TWB.format(pname=pname, cname=cname))
    out = tmp_path / "out"
    out.mkdir()
    res = runner.invoke(app, ["tableau", "build-model", str(twb), "--connection", "CONN",
                              "--output-dir", str(out), "--database", "DB",
                              "--schema", "PUBLIC"])
    assert res.exit_code == 0, res.stdout + res.stderr
    model = yaml.safe_load((out / "orders.model.tml").read_text())
    return twb, json.loads(res.stdout), model


def _exprs(model):
    return {f["name"]: f["expr"] for f in model["model"]["formulas"]}


def test_reference_to_renamed_calc_follows_the_rename(tmp_path):
    _, result, model = _build(tmp_path)
    exprs = _exprs(model)
    assert exprs["QTY Doubled"] == "[formula_QTY Selection] * 2"
    assert exprs["QTY Selection"].endswith("* [QTY]")   # the parameter
    assert exprs["Param Plus"].endswith("+ [QTY]")      # still the parameter
    assert result[0]["name_renames"] == {"QTY": "QTY Selection"}


def test_named_calc_and_caption_parameter_ref(tmp_path):
    """Calc `[QTY]` (not Calculation_N) referenced as `[QTY]`, parameter referenced as
    `[Parameters].[QTY]`: the parameter ref must not be rewritten to the calc."""
    _, _, model = _build(tmp_path, pname="QTY", cname="QTY")
    exprs = _exprs(model)
    assert exprs["QTY Doubled"] == "[formula_QTY Selection] * 2"
    assert exprs["Param Plus"].endswith("+ [QTY]")


def test_verify_replays_the_rename_and_still_fires_on_a_real_drop(tmp_path):
    twb, _, model = _build(tmp_path)
    parsed_path = tmp_path / "parsed.json"
    res = runner.invoke(app, ["tableau", "parse", str(twb), "-o", str(parsed_path)])
    assert res.exit_code == 0, res.stdout + res.stderr
    parsed = json.loads(parsed_path.read_text())

    assert verify_conversion(json.loads(json.dumps(parsed)), model)["ok"] is True

    model["model"]["formulas"] = [f for f in model["model"]["formulas"]
                                  if f["name"] != "QTY Selection"]
    report = verify_conversion(json.loads(json.dumps(parsed)), model)
    assert report["ok"] is False
    assert "QTY Selection" in json.dumps(report)


def test_pass_through_calc_is_not_renamed():
    ds = {"calculated_fields": [{"name": "Calculation_1", "caption": "QTY",
                                 "formula": "[Parameters].[QTY]"}],
          "calc_map": {"Calculation_1": "QTY"}}
    assert rename_param_clashing_calcs(ds, [{"name": "QTY"}]) == {}
    assert ds["calculated_fields"][0]["caption"] == "QTY"


def test_rename_skips_a_name_in_use_and_is_idempotent():
    ds = {"calculated_fields": [
              {"name": "Calculation_1", "caption": "QTY", "formula": "SUM([Q]) * 2"},
              {"name": "Calculation_2", "caption": "qty selection", "formula": "1"}],
          "calc_map": {"Calculation_1": "QTY", "[Calculation_1]": "QTY",
                       "Calculation_2": "qty selection"},
          "columns": []}
    assert rename_param_clashing_calcs(ds, [{"name": "QTY"}]) == {"QTY": "QTY Selection 2"}
    assert ds["calc_map"]["[Calculation_1]"] == "QTY Selection 2"
    assert rename_param_clashing_calcs(ds, [{"name": "QTY"}]) == {}


def test_orphan_calc_rename_keeps_it_an_orphan():
    ds = {"calculated_fields": [{"name": "Calculation_1", "caption": "QTY",
                                 "formula": "SUM([Returns::Amount]) * [Parameters].[Parameter 1]"}],
          "calc_map": {"Calculation_1": "QTY"}, "orphan_calcs": ["QTY", "Other"]}
    rename_param_clashing_calcs(ds, [{"name": "QTY"}])
    assert ds["orphan_calcs"] == ["QTY Selection", "Other"]


def test_merge_flow_receives_the_followed_reference(tmp_path, monkeypatch):
    from ts_cli.commands import tableau as tableau_cmd
    seen = {}
    monkeypatch.setattr(tableau_cmd, "_export_model_tml",
                        lambda guid, profile: {"model": {"model_tables": [], "columns": []}})

    def fake_merge_flow(*, cleaned_formulas, ds, **kwargs):
        seen["formulas"] = {f["name"]: f["expr"] for f in cleaned_formulas}
        return {"datasource": ds["name"], "formulas_added": 0}

    monkeypatch.setattr(tableau_cmd, "_merge_flow", fake_merge_flow)
    twb = tmp_path / "wb.twb"
    twb.write_text(_TWB.format(pname="Parameter 1", cname="Calculation_1"))
    res = runner.invoke(app, ["tableau", "build-model", str(twb), "--existing-guid", "G",
                              "--profile", "p", "--output-dir", str(tmp_path / "o"),
                              "--dry-run"])
    assert res.exit_code == 0, res.stdout + res.stderr
    assert "QTY Selection" in seen["formulas"]["QTY Doubled"]
    assert seen["formulas"]["Param Plus"].rstrip().endswith("[QTY]")


def test_verify_dir_two_models_on_one_datasource_map_and_orphan_rename():
    # Two models resolving to one datasource, with a --table-name-map and a renamed
    # orphan calc. With the map applied first, the rename ran on the map's shallow
    # copy: the parse's caption changed, its orphan list did not, and the second
    # model read `QTY Selection` as a translatable formula missing from the Model.
    from ts_cli.tableau.build_model import resolve_table_name_maps
    from ts_cli.tableau.verify import verify_conversion_dir
    parsed = {"parameters": [{"name": "[Parameter 1]", "caption": "QTY"}],
              "datasources": [{
                  "name": "Orders", "joins": [],
                  "tables": [{"name": "sqlproxy", "db_table": "sqlproxy"}],
                  "columns": [{"name": "AMOUNT", "caption": "Amount", "table": "sqlproxy"}],
                  "calculated_fields": [{"name": "Calculation_1", "caption": "QTY", "formula":
                                         "SUM([Returns::Amount]) * [Parameters].[Parameter 1]"}],
                  "calc_map": {"Calculation_1": "QTY"}, "orphan_calcs": ["QTY"]}]}
    model = {"model": {"name": "Orders", "model_tables": [{"name": "ORDERS_T"}],
                       "columns": [{"name": "Amount", "column_id": "ORDERS_T::AMOUNT"}],
                       "formulas": []}}
    maps = resolve_table_name_maps({"sqlproxy": "ORDERS_T"}, ["Orders"])
    report = verify_conversion_dir(parsed, [("a", model), ("b", model)], name_maps=maps)
    assert report["ok"] is True, json.dumps(report["models"])
