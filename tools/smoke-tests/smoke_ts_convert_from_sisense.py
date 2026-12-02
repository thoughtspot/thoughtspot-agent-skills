#!/usr/bin/env python3
"""
smoke_ts_convert_from_sisense.py — offline smoke test for ts-convert-from-sisense.

Runs `ts sisense build-liveboard --target-model` over a small synthetic bundle (an "acme"
clinic: one fact, one dimension, three widgets, two dashboard filters) and a synthetic target
Model exported with its Tables (the `ts tml export --associated` JSON shape), then lints the
output and checks the migration report:
  1. `ts sisense build-liveboard --target-model` -> Liveboard TML + migration-report.json
  2. `ts tml lint`                                -> pre-import lint, offline
  3. the report carries what it must: a plain KPI on a plain Model is Migrated, a bottom-N
     ranking kept as `bottom N`, a disabled widget filter reported and not applied, a disabled
     dashboard filter reported Skipped, and a chip on a column the Model lacks reported NEEDS
     REVIEW rather than dropped.
  4. `render_report_html.py` renders that run: the hero counts only Migrated/Approximated/Merged
     widgets, NEEDS REVIEW is counted on its own, a value on a NEEDS REVIEW widget is a warning
     and not counted as bound, and a run with no read-back says preview.
  5. a variant where two widgets share a title (and two are untitled), one of each pair carried
     and one not: with a read-back, every such row and value is ambiguous, no tile is counted as
     returning rows, and no value is bound to the other widget's tile.
  6. the same bundle against the Model with a LEFT_OUTER join: the grouped tiles and a
     board-level join-type row are NEEDS REVIEW (Sisense relations are INNER by default).

Everything is synthetic and written to a temp dir. No live ThoughtSpot or Sisense connection.

Usage:
    python tools/smoke-tests/smoke_ts_convert_from_sisense.py
"""
from __future__ import annotations

import html
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import SmokeTestResult  # noqa: E402

RENDERER = (Path(__file__).resolve().parents[2] / "agents" / "cli" / "ts-convert-from-sisense"
            / "scripts" / "render_report_html.py")

MODEL_TML = """\
model:
  name: Acme Clinic
  model_tables:
  - name: fact_visit
    joins:
    - with: dim_case
      'on': "[fact_visit::case_id_] = [dim_case::id_]"
      type: {join_type}
      cardinality: MANY_TO_ONE
  - name: dim_case
  columns:
  - name: Case Status
    column_id: dim_case::status
    properties: {column_type: ATTRIBUTE}
  - name: Visit Cost
    column_id: fact_visit::cost
    properties: {column_type: MEASURE, aggregation: SUM}
  properties:
    join_progressive: true
"""

TABLES = [{"table": {"name": name, "db": "acme", "schema": "clinic", "db_table": name,
                     "columns": [{"name": c, "db_column_name": c} for c in cols]}}
          for name, cols in (("fact_visit", ("case_id_", "cost")), ("dim_case", ("id_", "status")))]


def _export(join_type: str) -> str:
    """The Model and its Tables as `ts tml export --associated --parse` prints them."""
    import yaml
    return json.dumps([{"edoc": yaml.safe_load(MODEL_TML.replace("{join_type}", join_type))}]
                      + [{"edoc": t} for t in TABLES])


def _item(dim, agg=None, title="", filt=None, disabled=None):
    jaql = {"dim": dim, "title": title or dim}
    if agg:
        jaql["agg"] = agg
    if filt is not None:
        jaql["filter"] = filt
    item = {"jaql": jaql}
    if disabled is not None:
        item["disabled"] = disabled
    return item


def _widget(oid, title, wtype, panels):
    return {"oid": oid, "title": title, "type": wtype, "subtype": wtype,
            "metadata": {"panels": [{"name": n, "items": items} for n, items in panels]}}


def _bundle() -> dict:
    cost, status = "[fact_visit.cost]", "[dim_case.status]"
    widgets = [
        _widget("w1", "Total Cost", "indicator", [("value", [_item(cost, "sum")])]),
        _widget("w2", "Cheapest Statuses", "chart/bar", [
            ("categories", [_item(status)]), ("values", [_item(cost, "sum")]),
            ("filters", [_item(status, filt={"bottom": 3, "by": {"dim": cost, "agg": "sum"}})])]),
        _widget("w3", "Cost by Status", "chart/column", [
            ("categories", [_item(status)]), ("values", [_item(cost, "sum")]),
            ("filters", [_item(status, filt={"members": ["Test"]}, disabled=True)])]),
    ]
    tables = [{"id": "fact_visit", "name": "fact_visit", "schemaName": "clinic", "columns": [
                  {"id": "case_id_", "name": "case_id_", "oid": "c1", "type": 8},
                  {"id": "cost", "name": "cost", "oid": "c2", "type": 40}]},
              {"id": "dim_case", "name": "dim_case", "schemaName": "clinic", "columns": [
                  {"id": "id_", "name": "id_", "oid": "c3", "type": 8},
                  {"id": "status", "name": "status", "oid": "c4", "type": 18}]}]
    return {
        "dashboard": {"title": "Acme Visits", "filters": [
            {"jaql": {"dim": "[dim_case.status]", "filter": {"members": ["Open"]}}, "disabled": True},
            {"jaql": {"dim": "[dim_case.priority]", "filter": {"members": ["High"]}}}]},
        "widgets": widgets,
        "datamodel": {"title": "acme", "datasets": [{"database": "acme", "schemaName": "clinic",
                                                     "schema": {"tables": tables}}],
                      "relations": [{"columns": [{"table": "fact_visit", "column": "c1"},
                                                 {"table": "dim_case", "column": "c3"}]}]},
    }


def _shared_title_bundle() -> dict:
    """Two widgets titled 'Total Cost' and two untitled ones (both rows 'Visual'): in each pair one
    plots a column the Model has, so it gets a tile, and one a column the Model lacks, so it gets
    none (one tile, two widgets that could own it). Two 'Visit Spend' widgets both get a tile (two
    tiles, one name). 'Clinic Cost' is the only widget with its title. No dashboard filters, so the
    carried widgets are Migrated and a wrong match would show as bound."""
    cost, discount = "[fact_visit.cost]", "[fact_visit.discount]"
    b = _bundle()
    b["dashboard"]["filters"] = []
    b["widgets"] = [_widget(oid, title, "indicator", [("value", [_item(dim, "sum", title="Cost")])])
                    for oid, title, dim in (("w1", "Total Cost", cost), ("w2", "Total Cost", discount),
                                            ("w3", "", cost), ("w4", "", discount),
                                            ("w5", "Visit Spend", cost), ("w6", "Visit Spend", cost),
                                            ("w7", "Clinic Cost", cost))]
    return b


def _render_page(bundle: Path, out: Path, model: Path, page: Path, extra: list[str] | None = None) -> str:
    res = subprocess.run([sys.executable, str(RENDERER), "--bundle", str(bundle), "--out-dir", str(out),
                          "--target-model", str(model), "--html", str(page), *(extra or [])],
                         capture_output=True, text=True, timeout=120)
    _check(res, "render_report_html.py")
    return page.read_text(encoding="utf-8")


def _text(cell: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", cell))


def _fold_rows(page: str, summary: str) -> list[list[str]]:
    """The body rows (cell HTML) of the table in the fold whose summary starts with `summary`."""
    start = page.index(f"<summary>{summary}")
    table = page[page.index("<table>", start):page.index("</table>", start)]
    return [re.findall(r"<td>(.*?)</td>", tr) for tr in re.findall(r"<tr>(.*?)</tr>", table) if "<td>" in tr]


def _pill(cell: str) -> tuple:
    """(kind, wording) of the one pill in a cell."""
    m = re.fullmatch(r'<span class="pill pill-(\w+)"><span>[^<]*</span>([^<]*)</span>', cell)
    assert m, f"no single pill in {cell!r}"
    return m.group(1), html.unescape(m.group(2))


def _stat(page: str, label: str) -> str:
    m = re.search(rf'<div class="stat-label">{re.escape(label)}</div><div class="stat-value">(.*?)</div>', page)
    assert m, f"no stat {label!r}"
    return _text(m.group(1))


def _only_the_uncarried_chip(row: dict) -> bool:
    """The plain KPI's one reason is the dashboard filter on a column the Model lacks (which
    flags every tile, since that chip cannot be built)."""
    parts = [p for p in (row.get("note") or "").split("; ") if p]
    return bool(parts) and all(p.startswith("dashboard filter on [dim_case.priority] is not carried") for p in parts)


def _run_ts(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["ts", *args], capture_output=True, text=True, timeout=120)


def _check(res: subprocess.CompletedProcess, what: str) -> None:
    if res.returncode != 0:
        raise RuntimeError(f"{what} failed (exit {res.returncode}): {res.stderr.strip() or res.stdout.strip()}")


def main() -> int:
    r = SmokeTestResult()
    print("\nSmoke test: ts-convert-from-sisense (--target-model, offline)\n")
    with tempfile.TemporaryDirectory(prefix="smoke_ts_sisense_") as tmp:
        tmp_path = Path(tmp)
        bundle, model, out = tmp_path / "bundle.json", tmp_path / "model.json", tmp_path / "out"
        bundle.write_text(json.dumps(_bundle()), encoding="utf-8")
        model.write_text(_export("INNER"), encoding="utf-8")

        def _build():
            _check(_run_ts(["sisense", "build-liveboard", "--input", str(bundle), "--target-model", str(model),
                            "--out", str(out)]), "ts sisense build-liveboard")
            lbs = list(out.glob("*.liveboard.tml"))
            assert lbs, "no liveboard TML produced"
            return json.loads((out / "migration-report.json").read_text(encoding="utf-8"))

        ok, report = r.step("ts sisense build-liveboard --target-model", _build)
        if not ok:
            return r.summary()

        def _lint():
            _check(_run_ts(["tml", "lint", "--dir", str(out)]), "ts tml lint")
            return len(list(out.glob("*.tml")))

        ok, n = r.step("ts tml lint (offline)", _lint)
        if ok:
            r.info(f"linted {n} TML file(s) clean")

        def _report():
            rows = {row["visual"]: row for row in report["visuals"]}
            lb = next(out.glob("*.liveboard.tml")).read_text(encoding="utf-8")
            assert "bottom 3" in lb and "top 3" not in lb, "bottom-N not carried as bottom N"
            assert "ranking" not in (rows["Cheapest Statuses"].get("note") or ""), "bottom-N flagged as not carried"
            assert "Test" not in lb, "a disabled widget filter was applied"
            assert "disabled widget filter" in (rows["Cost by Status"].get("note") or ""), "disabled filter not reported"
            chips = [row for row in report["visuals"] if row["visual"].startswith("filter chip")]
            assert any(c["status"] == "Skipped" for c in chips), "disabled dashboard filter not reported Skipped"
            assert any(c["status"] == "NEEDS REVIEW" for c in chips), "unexposed chip not reported NEEDS REVIEW"
            assert _only_the_uncarried_chip(rows["Total Cost"]), rows["Total Cost"]
            return {k: v["status"] for k, v in rows.items()}

        ok, statuses = r.step("migration report carries every decision", _report)
        if ok:
            r.info(f"statuses: {json.dumps(statuses)}")

        def _render():
            html = _render_page(bundle, out, model, tmp_path / "report.html")
            review = sum(1 for k in ("Total Cost", "Cheapest Statuses", "Cost by Status") if statuses[k] == "NEEDS REVIEW")
            done = 3 - review
            assert f'<div class="hero-figure">{done}<small>/3</small></div>' in html, "hero counts a NEEDS REVIEW widget as done"
            assert f'Needs review</div><div class="stat-value">{review}</div>' in html, "NEEDS REVIEW count is wrong"
            assert "Preview" in html and "read back off the cluster after import" not in html, "preview run claims live data"
            assert "Migrated</span>" not in html, "a NEEDS REVIEW widget is shown as Migrated"
            # each widget plots one value, bound on its tile; on a NEEDS REVIEW widget it is a warning, not bound
            values = {_text(r[0]): r[4] for r in _fold_rows(html, "Every value")}
            assert len(values) == 3, values
            for widget, outcome in values.items():
                if statuses[widget] == "NEEDS REVIEW":
                    assert _pill(outcome) == ("warning", "On a widget that needs review"), (widget, outcome)
                else:
                    assert _pill(outcome) == ("good", "Bound to a model column"), (widget, outcome)
            assert _stat(html, "Values bound") == f"{done}/3", "a value on a NEEDS REVIEW widget is counted as bound"
            return review

        ok, n = r.step("render_report_html.py shows NEEDS REVIEW as not done, in preview", _render)
        if ok:
            r.info(f"report page: {3 - n} of 3 widgets done, {n} need review, preview")

        def _shared_titles():
            dup = tmp_path / "dup"
            dup.mkdir()
            (dup / "bundle.json").write_text(json.dumps(_shared_title_bundle()), encoding="utf-8")
            (dup / "readback.json").write_text(json.dumps([["Total Cost", 5], ["Visual", 7], ["Visit Spend", 3],
                                                           ["Clinic Cost", 9]]), encoding="utf-8")
            _check(_run_ts(["sisense", "build-liveboard", "--input", str(dup / "bundle.json"), "--target-model",
                            str(model), "--out", str(dup / "out")]), "ts sisense build-liveboard (shared titles)")
            rows = json.loads((dup / "out" / "migration-report.json").read_text(encoding="utf-8"))["visuals"]
            # the fixture must carry what its docstring says, or it tests nothing
            assert [(x["visual"], x["status"]) for x in rows[:7]] == [
                ("Total Cost", "Migrated"), ("Total Cost", "NEEDS REVIEW"),
                ("Visual", "Migrated"), ("Visual", "NEEDS REVIEW"),
                ("Visit Spend", "Migrated"), ("Visit Spend", "Migrated"), ("Clinic Cost", "Migrated")], rows
            html = _render_page(dup / "bundle.json", dup / "out", model, dup / "report.html",
                                ["--readback", str(dup / "readback.json")])
            tiles = [_pill(row[4]) for row in _fold_rows(html, "Every data widget")]
            assert tiles == [("warning", "ambiguous: title shared, match by hand")] * 6 + [("good", "9 row(s)")], tiles
            outcomes = [_pill(row[4]) for row in _fold_rows(html, "Every value")]
            assert outcomes == [("serious", "Ambiguous: title shared with another widget, needs a person")] * 6 + [
                ("good", "Bound to a model column")], outcomes
            # five tiles (Total Cost, Visual, Visit Spend twice, Clinic Cost); only Clinic Cost is checked
            assert _stat(html, "Tiles returning rows") == "1/5", "a tile with a shared title left out of the count"
            assert 'stat tone-good"><div class="stat-label">Tiles returning rows' not in html, "shared titles shown green"
            assert _stat(html, "Values bound") == "1/7", "a value bound to another widget's tile"
            return len(rows)

        ok, _ = r.step("render_report_html.py never matches a title two widgets share", _shared_titles)
        if ok:
            r.info("shared titles: 1 of 5 tiles checked, 1 of 7 values bound, six rows ambiguous")

        def _left_outer():
            model.write_text(_export("LEFT_OUTER"), encoding="utf-8")
            rows = {row["visual"]: row for row in _build()["visuals"]}
            assert "join not INNER" in (rows["Cost by Status"].get("note") or ""), rows["Cost by Status"]
            assert rows["(join types)"]["status"] == "NEEDS REVIEW"
            assert _only_the_uncarried_chip(rows["Total Cost"]), "a KPI with no join on its path was flagged"
            return rows["Cost by Status"]["status"]

        ok, status = r.step("a LEFT_OUTER join on a grouped path is flagged", _left_outer)
        if ok:
            r.info(f"Cost by Status: {status}")
    return r.summary()


if __name__ == "__main__":
    sys.exit(main())
