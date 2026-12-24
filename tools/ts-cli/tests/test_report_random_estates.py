"""Random estates with failures injected, against a truth worked out without the report.

SAFE_TO_DROP must never appear when a check was incomplete or a use exists, and must appear on a
clean estate. `REPORT_RANDOM_ESTATES=20000 pytest tests/test_report_random_estates.py` runs more.
"""
from __future__ import annotations

import copy
import os
import random

from report_estate import RLS, Estate, report

ESTATES = int(os.environ.get("REPORT_RANDOM_ESTATES", "400"))
CONTENT = ("Answer", "Liveboard")
RANK = {"SAFE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "UNVERIFIED": 4, "STOP": 4}
HOWS = (400, 401, 403, 500, "network", "shape")
STEPS = ("tml", "schedules", "sql list", "sql export", "csr", "actions", "dependents",
         # Twice, since many estates have no Model or Liveboard to ask about.
         *("alerts", "variables", "terms", "memory", "column") * 2)


def make(rng) -> Estate:
    """Column REGION of ORDERS, up to three layers above it, and objects that have nothing to do
    with it. Half of the estates use the column nowhere."""
    e = Estate().add("t", "Table", name="ORDERS", **(RLS if rng.random() < 0.08 else {}))
    e.add("c", "Column", name="REGION", owner="t").add("d", "Column", name="AMOUNT", owner="t")
    used = rng.random() < 0.5
    layer = ["c"] if used else ["d"]
    for depth in range(rng.randint(0, 3)):
        above = []
        for i in range(rng.randint(1, 3)):
            guid = f"o{depth}{i}"
            kind = rng.choice(CONTENT if depth == 2 else CONTENT + ("Model", "Model", "View", "Set"))
            e.add(guid, kind, rng.sample(layer, rng.randint(1, len(layer))), name=f"Object {guid}")
            if kind == "Model":
                fill_model(e, rng, guid)
            if kind == "Liveboard" and rng.random() < 0.3:
                e.alerts[guid] = ["REGION" if used else "AMOUNT"]
            if kind not in CONTENT:
                above.append(guid)
        layer = above or layer
    if used and rng.random() < 0.15:
        e.add("fb", "Feedback", ["c"])
    for i in range(rng.choice((0, 0, 1, 3, 12))):
        named = "REGION" if rng.random() < 0.1 else "AMOUNT"
        e.add(f"q{i}", "SQL View", sql_query=f"select {named} from x")
        if rng.random() < 0.3:
            e.add(f"qa{i}", "Answer", [f"q{i}"])
    if rng.random() < 0.06:
        e.csr = ["REGION"]
    if rng.random() < 0.3:
        e.actions = [{"id": "x", "name": "Export", "metadata_association": [],
                      "default_action_config": {"visibility": True}}]
    return e


def fill_model(e, rng, guid) -> None:
    """What a Model holds. Only one that reaches REGION names it."""
    names_it = "c" in reach(e, guid)
    column = "REGION" if names_it else "AMOUNT"
    if rng.random() < 0.15:
        e.tml[guid]["filters"] = [{"column": column}]
    if rng.random() < 0.15:
        e.tml[guid]["model_instructions"] = {"data_model_instructions": f"use [{column}]"}
    if rng.random() < 0.2:
        e.variables[guid] = [{"id": "v", "name": f"by {column}", "values": []}]
    if rng.random() < 0.2:
        e.terms[guid] = [{"search_tokens": f"[{column}]", "feedback_phrase": "area"}]
    if rng.random() < 0.2:
        e.memories[guid] = [{"type": "RULE", "content": {"rule_definition": f"group by {column}"}}]
    if rng.random() < 0.3:
        formula, column_guid = f"Net {guid}", f"f{guid}"
        e.tml[guid]["formulas"] = [{"id": "f", "name": formula, "expr": f"sum ( [{column}] )"}]
        e.add(column_guid, "Column", name=formula, owner=guid)
        e.add(f"a{column_guid}", rng.choice(CONTENT), [column_guid])


def reach(e, guid) -> set:
    out, todo = set(), list(e.on.get(guid, ()))
    while todo:
        g = todo.pop()
        if g not in out:
            out.add(g)
            todo += e.on.get(g, ())
    return out


def spoil(e, rng) -> Estate:
    """One to three faults of random kinds, some of which touch nothing the report asks for."""
    objects = [g for g, k in e.kind.items() if k not in ("Column", "Feedback")] + ["c"]
    boards = [g for g, k in e.kind.items() if k == "Liveboard"]
    for _ in range(rng.randint(1, 3)):
        guid = rng.choice(objects)
        fault = rng.choice(("unlisted", "hidden", "locked", "absent", "ghost", *["step"] * 5))
        if fault == "ghost":
            e.ghosts.update(rng.sample(boards, min(len(boards), rng.randint(1, 2))))
        elif fault == "step":
            step = rng.choice(STEPS)
            how = "shape" if step == "dependents" else rng.choice(HOWS)
            if (step, how) != ("memory", "shape"):      # that answer cannot be told from "none"
                e.breaks(step, how, *([guid] if rng.random() < 0.2 else []))
        else:
            getattr(e, fault).add(guid)
            if fault == "hidden" and e.users(guid):
                e.withheld.add(rng.choice(e.users(guid)))
    return e


def expected_tag(e, source) -> str:
    """The verdict on a clean estate."""
    if "rls_rules" in e.tml["t"] or e.csr:
        return "STOP"
    if source == "t":
        return "MEDIUM" if "fb" in e.kind else "LOW"
    above = [g for g in e.kind if "c" in reach(e, g)]
    if any("filters" in e.tml[g] for g in above):
        return "HIGH"
    if ("fb" in e.kind or any("model_instructions" in e.tml[g] for g in above)
            or any("REGION" in e.tml[g].get("sql_query", "") for g in e.kind)):
        return "MEDIUM"
    return "LOW" if above else "SAFE"


def incomplete(e) -> tuple:
    """`(blocks at any risk, blocks SAFE and LOW)`: which faults changed an answer."""
    hard, soft = set(), set()
    for fault in e.fired:
        step, _, guid = fault.partition(":")
        if step == "schedules" or (step == "dependents" and e.kind.get(guid) in CONTENT):
            continue        # informational, or a Liveboard or Answer that may have been deleted
        (soft if step in ("alerts", "variables", "terms", "memory", "actions") else hard).add(fault)
    return hard, soft


def check(e, source, clean_tag) -> str:
    """One report over an estate with faults. Returns its tag."""
    out = report(e, source)
    tag, does = out["classification"]["aggregate"]["tag"], out["classification"]["recommendation"]
    hard, soft = incomplete(e)
    told = f"{tag} {does}, fired {sorted(e.fired)}, warnings {out['warnings']}"
    assert RANK[tag] >= RANK[clean_tag], f"less strict than the clean {clean_tag}: {told}"
    if hard:
        assert does.startswith("BLOCKED"), told
    if soft:
        assert tag not in ("SAFE", "LOW"), told
    if hard or soft:
        assert out["warnings"], told
    else:
        assert tag == clean_tag, f"blocks more than the clean {clean_tag}: {told}"
    return tag


def test_random_estates():
    seen = {"clean safe": 0, "clean used": 0, "incomplete": 0, "untouched": 0}
    for seed in range(ESTATES):
        rng = random.Random(seed)
        estate = make(rng)
        source = "t" if rng.random() < 0.2 else "c"
        clean = copy.deepcopy(estate)
        tag = expected_tag(estate, source)
        try:
            out = report(clean, source)
            assert out["classification"]["aggregate"]["tag"] == tag, out["classification"]["aggregate"]
            assert (out["classification"]["recommendation"] == "SAFE_TO_DROP") == (tag == "SAFE")
            assert out["warnings"] == []
            spoiled = spoil(estate, rng)
            check(spoiled, source, tag)
        except AssertionError as exc:
            raise AssertionError(f"seed {seed}, source {source}: {exc}") from None
        seen["clean safe" if tag == "SAFE" else "clean used"] += 1
        seen["incomplete" if any(incomplete(spoiled)) else "untouched"] += 1
    assert all(seen.values()), seen     # every kind of estate was met
