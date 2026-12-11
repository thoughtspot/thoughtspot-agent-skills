"""Widget measures -> Answer formulas: measured values, ignored dashboard filters, tile
filters on a Liveboard filter column (tile excluded from that filter), KPI axis, pivot
flattening, disabled items.

Pure functions, synthetic bundles (an order-lines table). Each behaviour here was
verified by importing the generated TML on a cluster and reading every tile back
(numbers reconciled with direct SQL); these tests pin the emitted shapes.
"""
from ts_cli.sisense.answers import build_liveboard_result
from ts_cli.sisense.functions import translate_jaql
from ts_cli.sisense.parsing import parse_inventory
from ts_cli.sisense.scope import Scope, filter_condition

COLS = ["Order Id", "Status", "Region", "Amount", "Flag", "Customer", "Order Date"]
MEAS = {"Amount"}
ID = "[Orders.Order Id]"


def _ctx(**extra):
    ctx = {"[K]": {"dim": ID, "datatype": "numeric"}}
    ctx.update(extra)
    return ctx


def _status(members, key="[S]"):
    return {key: {"dim": "[Orders.Status]", "datatype": "text",
                  "filter": {"explicit": True, "multiSelection": True, "members": members}}}


# --------------------------------------------------------------------------- #
# Measured values (the 2026-11-19 "copied verbatim" bug)
# --------------------------------------------------------------------------- #
def test_measured_value_becomes_group_aggregate_over_conditional():
    out, status, note = translate_jaql("(count([K]),[S])", _ctx(**_status(["SHIPPED"])))
    assert out == ("group_aggregate ( unique_count_if ( [Status] = 'SHIPPED' , [Order Id] ) , "
                   "query_groups ( ) , query_filters ( ) - { [Status] } )")
    assert status == "Migrated" and "measured value" in note


def test_measured_value_ratio_keeps_plain_denominator():
    out, _, _ = translate_jaql("(count([K]),[S])/(count([K]))", _ctx(**_status(["A", "B"])),
                               Scope(groups="{ }"))
    assert out.startswith("group_aggregate ( unique_count_if ( [Status] in { 'A' , 'B' } ,")
    assert out.endswith("/(unique count([Order Id]))")
    assert "(count(" not in out                      # no Sisense tuple left behind


def test_measured_value_numeric_member_is_bare():
    ctx = _ctx(**{"[F]": {"dim": "[Orders.Flag]", "datatype": "numeric",
                          "filter": {"members": ["1"]}}},
               **{"[A]": {"dim": "[Orders.Amount]", "datatype": "numeric"}})
    out, _, _ = translate_jaql("(sum([A]),[F])", ctx, Scope(groups="{ }"))
    assert "sum_if ( [Flag] = 1 , [Amount] )" in out


def test_measured_value_on_date_members_needs_review():
    ctx = _ctx(**{"[D]": {"dim": "[Orders.Day]", "datatype": "datetime",
                          "filter": {"members": ["2026-01-01T00:00:00"]}}})
    out, status, note = translate_jaql("(count([K]),[D])", ctx)
    assert out is None and status == "NEEDS REVIEW" and "date" in note


def test_measured_value_with_no_filter_needs_review():
    ctx = _ctx(**{"[S]": {"dim": "[Orders.Status]", "datatype": "text"}})
    out, status, note = translate_jaql("(count([K]),[S])", ctx)
    assert out is None and status == "NEEDS REVIEW" and "no filter" in note


def test_measured_value_with_explicit_all_drops_the_column_filter():
    out, status, _ = translate_jaql("(count([K]),[S])", _ctx(**{"[S]": {
        "dim": "[Orders.Status]", "datatype": "text", "filter": {"all": True}}}))
    assert out == ("group_aggregate ( unique count ( [Order Id] ) , query_groups ( ) , "
                   "query_filters ( ) - { [Status] } )")
    assert status == "Migrated"


def test_count_in_formula_is_distinct():
    assert translate_jaql("count([K])", _ctx())[0] == "unique count([Order Id])"


# --------------------------------------------------------------------------- #
# Conditions and search tokens
# --------------------------------------------------------------------------- #
def test_filter_condition_shapes():
    assert filter_condition("[S]", {"members": ["a"]}) == ("[S] = 'a'", "")
    assert filter_condition("[S]", {"exclude": {"members": ["a", "b"]}}) == \
        ("not ( [S] in { 'a' , 'b' } )", "")
    assert filter_condition("[N]", {"from": 1, "toNotEqual": 5}) == ("[N] >= 1 and [N] < 5", "")
    assert filter_condition("[S]", {"all": True}) == (None, "")
    assert filter_condition("[S]", {"last": {"count": 1}})[1]


# --------------------------------------------------------------------------- #
# Whole-widget behaviour through build_liveboard_result
# --------------------------------------------------------------------------- #
def _count_item(title, **jaql):
    return {"jaql": dict({"title": title, "formula": "count([K])",
                          "context": {"[K]": {"dim": ID, "datatype": "numeric"}}}, **jaql)}


def _indicator(title, ignore=None, filters=()):
    return {"oid": title, "type": "indicator", "title": "", "metadata": {
        "ignore": ignore or {"dimensions": [], "ids": [], "all": False},
        "panels": [{"name": "value", "items": [_count_item(title)]},
                   {"name": "secondary", "items": []},
                   {"name": "filters", "items": list(filters)}]}}


def _bundle(widgets, status_filter=None):
    return {"dashboard": {"title": "Orders", "filters": [
        {"instanceid": "F-STATUS", "jaql": {"dim": "[Orders.Status]", "datatype": "text",
                                            "filter": status_filter or {"all": True}}},
        {"instanceid": "F-REGION", "jaql": {"dim": "[Orders.Region]", "datatype": "text",
                                            "filter": {"all": True}}}]},
        "widgets": widgets}


def _result(widgets, status_filter=None):
    inv = parse_inventory(_bundle(widgets, status_filter))
    return build_liveboard_result(inv, "Orders Model", None, COLS, MEAS, {})


def _answers(widgets, status_filter=None):
    res = _result(widgets, status_filter)
    return {a["answer"]["name"]: a["answer"] for a in res["answers"]}, res["visual_rows"]


def _excluded(res) -> dict:
    """Liveboard filter column -> the tile ids excluded from it."""
    return {c["column"][0]: c.get("excluded_visualizations", []) for c in res["filters"]}


def _column_chart(title, by, filters=(), ignore=None):
    return {"oid": title, "type": "chart/column", "title": title, "metadata": {
        "ignore": ignore or {"dimensions": [], "ids": [], "all": False},
        "panels": [{"name": "categories", "items": [
            {"jaql": {"dim": f"[Orders.{by}]", "datatype": "text", "title": by}}]},
            {"name": "values", "items": [_count_item("Orders")]},
            {"name": "filters", "items": list(filters)}]}}


_SHIPPED = {"jaql": {"dim": "[Orders.Status]", "datatype": "text", "title": "Status",
                     "filter": {"members": ["SHIPPED"]}}}


def test_indicator_formula_is_a_kpi_with_y_axis():
    ans, rows = _answers([_indicator("Total Orders")])
    a = ans["Total Orders"]                          # untitled widget named after its value
    assert a["chart"]["type"] == "KPI"
    assert a["chart"]["axis_configs"] == [{"y": ["Total Orders"]}]   # "Index: 0" without it
    assert a["formulas"] == [{"id": "formula_Total Orders", "name": "Total Orders",
                              "expr": "unique count([Order Id])"}]
    assert rows[0]["status"] == "Migrated"


def test_ignored_dashboard_filter_excludes_the_tile_from_it():
    res = _result([_indicator("All Statuses",
                              {"dimensions": [], "ids": ["F-STATUS"], "all": False})])
    assert res["answers"][0]["answer"]["formulas"][0]["expr"] == "unique count([Order Id])"
    assert _excluded(res) == {"Status": ["Viz_1"], "Region": []}
    assert "excluded from that Liveboard filter" in res["visual_rows"][0]["note"]


def test_ignore_all_excludes_the_tile_from_every_liveboard_filter():
    res = _result([_indicator("Everything", {"dimensions": [], "ids": [], "all": True})])
    assert res["answers"][0]["answer"]["formulas"][0]["expr"] == "unique count([Order Id])"
    assert _excluded(res) == {"Status": ["Viz_1"], "Region": ["Viz_1"]}


def test_widget_filter_wins_over_liveboard_filter_on_same_column():
    # Sisense (production instance, 2026-12-05): a widget filter and a dashboard filter on
    # the same field -> the widget's filter wins and the dashboard one is dropped for that
    # widget. The filter stays in the search and the tile leaves the Status filter.
    res = _result([_indicator("Shipped", filters=[_SHIPPED])], {"members": ["OPEN"]})
    a, row = res["answers"][0]["answer"], res["visual_rows"][0]
    assert a["formulas"][0]["expr"] == "unique count([Order Id])"
    assert a["search_query"] == "[Shipped] [Status] = 'SHIPPED'"
    assert _excluded(res)["Status"] == ["Viz_1"]
    assert "widget's own filter wins" in row["note"]
    assert row["status"] == "Migrated"


def test_grouped_tile_under_a_valued_liveboard_filter_keeps_only_its_rows():
    # "Orders by Status" filtered to SHIPPED under a dashboard Status filter set to OPEN:
    # Sisense shows one bar, SHIPPED. A condition inside the measure would also return an
    # OPEN row at 0, so the filter must restrict the rows (search) and the chip must not
    # reach the tile. A second tile without its own filter keeps the chip.
    res = _result([_column_chart("By Status", "Status", [_SHIPPED]),
                   _column_chart("By Region", "Region")], {"members": ["OPEN"]})
    by_status = res["answers"][0]["answer"]
    assert "[Status] = 'SHIPPED'" in by_status["search_query"]
    assert by_status["formulas"][0]["expr"] == "unique count([Order Id])"
    assert "group_aggregate" not in str(res["answers"])
    assert _excluded(res)["Status"] == ["Viz_1"]
    chip = next(c for c in res["filters"] if c["column"] == ["Status"])
    assert chip["values"] == ["OPEN"]                     # the chip still filters Viz_2


def test_grouped_tile_ignoring_every_filter_keeps_its_own_filter_in_search():
    # ignore.all + Customer = Acme, grouped by Region: only Acme's regions, every chip off.
    f = {"jaql": {"dim": "[Orders.Customer]", "datatype": "text", "title": "Customer",
                  "filter": {"members": ["Acme"]}}}
    res = _result([_column_chart("Acme by Region", "Region", [f],
                                 {"dimensions": [], "ids": [], "all": True})])
    assert "[Customer] = 'Acme'" in res["answers"][0]["answer"]["search_query"]
    assert _excluded(res) == {"Status": ["Viz_1"], "Region": ["Viz_1"]}


def test_measureless_widget_with_filter_on_liveboard_column_keeps_it():
    w = {"oid": "t", "type": "tablewidget", "title": "Shipped Orders", "metadata": {"panels": [
        {"name": "columns", "items": [
            {"jaql": {"dim": "[Orders.Customer]", "datatype": "text", "title": "Customer"}}]},
        {"name": "filters", "items": [_SHIPPED]}]}}
    res = _result([w])
    assert "[Status] = 'SHIPPED'" in res["answers"][0]["answer"]["search_query"]
    assert _excluded(res)["Status"] == ["Viz_1"]
    assert res["visual_rows"][0]["status"] == "Migrated"


def test_ignored_column_with_the_widgets_own_filter_on_it():
    f = {"jaql": {"dim": "[Orders.Region]", "datatype": "text", "title": "Region",
                  "filter": {"members": ["West"]}}}
    res = _result([_indicator("West", {"dimensions": ["[Orders.Region]"], "ids": [],
                                       "all": False}, filters=[f])])
    assert res["answers"][0]["answer"]["search_query"] == "[West] [Region] = 'West'"
    assert _excluded(res) == {"Status": [], "Region": ["Viz_1"]}


def test_measured_value_in_a_nested_formula_takes_the_widget_grouping():
    # A nested formula is translated with the widget's scope, so an indicator's measured
    # value groups by { } there as it does at the top level.
    inner = {"formula": "(count([K]),[S])", "context": _ctx(**_status(["SHIPPED"]))}
    out, _, _ = translate_jaql("[N] / count([K])", _ctx(**{"[N]": inner}), Scope(groups="{ }"))
    assert out.startswith("(group_aggregate ( unique_count_if ( [Status] = 'SHIPPED' , "
                          "[Order Id] ) , { } , query_filters ( ) - { [Status] } ))")


def test_measured_value_under_a_widget_filter_on_its_column_drops_only_that_filter():
    # The widget filter sits in the search; the measured value replaces it on its own
    # column (query_filters ( ) - { [Status] }), as Sisense does.
    w = _indicator("Shipped Share", filters=[_SHIPPED])
    w["metadata"]["panels"][0]["items"] = [{"jaql": {
        "title": "Shipped Share", "formula": "(count([K]),[S]) / count([K])",
        "context": dict(_ctx(), **_status(["SHIPPED"]))}}]
    res = _result([w])
    a = res["answers"][0]["answer"]
    assert a["formulas"][0]["expr"].startswith(
        "group_aggregate ( unique_count_if ( [Status] = 'SHIPPED' , [Order Id] ) , { } , "
        "query_filters ( ) - { [Status] } )")
    assert "[Status] = 'SHIPPED'" in a["search_query"]


def test_tile_filter_on_other_column_stays_in_search():
    f = {"jaql": {"dim": "[Orders.Customer]", "datatype": "text", "title": "Customer",
                  "filter": {"members": ["Acme"]}}}
    ans, _ = _answers([_indicator("Acme Orders", filters=[f])])
    a = ans["Acme Orders"]
    assert a["search_query"] == "[Acme Orders] [Customer] = 'Acme'"
    assert a["formulas"][0]["expr"] == "unique count([Order Id])"


def _pivot(columns_item=None, rows=("Customer",)):
    panels = [{"name": "rows", "items": [
        {"jaql": {"dim": f"[Orders.{r}]", "datatype": "text", "title": r}} for r in rows]},
        {"name": "values", "items": [_count_item("Orders")]}]
    if columns_item:
        panels.append({"name": "columns", "items": [columns_item]})
    return {"oid": "p", "type": "pivot2", "title": "Pivot", "metadata": {"panels": panels}}


def test_pivot_without_columns_panel_is_a_table_mode_grid():
    ans, rows = _answers([_pivot()])
    a = ans["Pivot"]
    assert a["chart"]["type"] == "GRID_TABLE"
    assert a["display_mode"] == "TABLE_MODE"   # CHART_MODE grid returns no data on a Liveboard
    assert "flat GRID_TABLE" in rows[0]["note"]


def test_pivot_columns_with_members_flattened_to_conditional_measures():
    col = {"jaql": {"dim": "[Orders.Status]", "datatype": "text", "title": "Status",
                    "filter": {"members": ["OPEN", "SHIPPED"]}}}
    ans, _ = _answers([_pivot(col)])
    a = ans["Pivot"]
    assert a["chart"]["type"] == "GRID_TABLE"
    assert [f["name"] for f in a["formulas"]] == ["OPEN", "SHIPPED"]
    # The widget's member list restricts the rows in the search (and the tile leaves the
    # Liveboard Status filter); each column's measure is restricted to its own member.
    assert a["formulas"][1]["expr"] == "unique_count_if ( [Status] = 'SHIPPED' , [Order Id] )"
    assert a["formulas"][0]["expr"] != a["formulas"][1]["expr"]   # one per member
    assert a["search_query"] == "[Customer] [OPEN] [SHIPPED] [Status] = 'OPEN' [Status] = 'SHIPPED'"


def test_pivot_date_members_not_flattened():
    col = {"jaql": {"dim": "[Orders.Order Date]", "datatype": "datetime", "level": "years",
                    "title": "Year", "filter": {"members": ["2024-01-01T00:00:00"]}}}
    ans, rows = _answers([_pivot(col)])
    assert ans["Pivot"]["chart"]["type"] == "PIVOT_TABLE"
    assert "not flattened" in rows[0]["note"]


def test_pivot_columns_without_members_kept_and_flagged():
    col = {"jaql": {"dim": "[Orders.Status]", "datatype": "text", "title": "Status"}}
    ans, rows = _answers([_pivot(col)])
    assert ans["Pivot"]["chart"]["type"] == "PIVOT_TABLE"
    assert "too many results" in rows[0]["note"]


def test_disabled_items_are_not_converted():
    w = _pivot(rows=("Customer", "Order Id"))
    w["metadata"]["panels"][0]["items"][1]["disabled"] = True   # hidden row changes grain
    ans, _ = _answers([w])
    assert "Order Id" not in ans["Pivot"]["search_query"].replace("[Order Id])", "")
    assert ans["Pivot"]["search_query"].startswith("[Customer]")


def test_disabled_items_stay_in_the_inventory_for_target_model():
    # parse keeps a disabled plotted item, flagged, so --target-model can report it
    w = _pivot(rows=("Customer", "Order Id"))
    w["metadata"]["panels"][0]["items"][1]["disabled"] = True
    inv = parse_inventory(_bundle([w]))
    hidden = [f for f in inv["widgets"][0]["fields"] if f.get("disabled")]
    assert [f["title"] for f in hidden] == ["Order Id"]


def test_formula_named_like_model_column_is_renamed():
    ans, _ = _answers([_indicator("Status")])
    assert ans["Status"]["formulas"][0]["name"] == "Status Value"


def test_date_value_widget_filter_is_flagged_not_searched():
    f = {"jaql": {"dim": "[Orders.Order Date]", "datatype": "datetime", "level": "days",
                  "title": "Day", "filter": {"from": "2026-01-01", "to": "2026-01-31"}}}
    ans, rows = _answers([_indicator("January", filters=[f])])
    assert "Order Date" not in ans["January"]["search_query"]
    assert rows[0]["status"] == "NEEDS REVIEW"
    assert "date" in rows[0]["note"]


def test_aggregate_widget_filter_is_flagged_not_a_row_filter():
    f = {"jaql": {"dim": "[Orders.Amount]", "datatype": "numeric", "agg": "sum",
                  "title": "Amount", "filter": {"from": 100}}}
    ans, rows = _answers([_indicator("Big", filters=[f])])
    assert "Amount" not in ans["Big"]["search_query"]
    assert rows[0]["status"] == "NEEDS REVIEW"
    assert "aggregate" in rows[0]["note"]


def test_widget_filter_quote_uses_verified_escape():
    f = {"jaql": {"dim": "[Orders.Customer]", "datatype": "text", "title": "Customer",
                  "filter": {"members": ["O'Neil"]}}}
    ans, _ = _answers([_indicator("ONeil", filters=[f])])
    assert "[Customer] = 'O\\'Neil'" in ans["ONeil"]["search_query"]
