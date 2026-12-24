"""Random estates with failures injected, against a truth worked out without the report.

SAFE_TO_DROP must never appear when a check was incomplete or a use exists, and must appear on a
clean estate. `REPORT_RANDOM_ESTATES=20000 pytest tests/test_report_random_estates.py` runs more.

Not represented here, so not proved: a security rule more than one join away on a Table that no
export brings, a Table that ThoughtSpot leaves out of an associated export without an error, what a
View holds, a Model column with another name than the source column, an alert that does not filter
on the column, the Sets of a Model, and what uses a published Table in the other Orgs (only that it
is published).
"""
from __future__ import annotations

import copy
import os
import random

from ts_cli.report.wording import COLUMN_LIMITS

from report_estate import DOES_NOT_EXIST, RLS, UNABLE_TO_FIND, Estate, asked, report, rls_through

ESTATES = int(os.environ.get("REPORT_RANDOM_ESTATES", "400"))
CONTENT = ("Answer", "Liveboard")
RANK = {"SAFE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "UNVERIFIED": 4, "STOP": 4}
HOWS = (400, 401, 403, 404, 500, "network", "shape", "silent")
STEPS = ("tml", "schedules", "sql list", "sql export", "csr", "actions", "dependents",
         "details", "neighbours", "session",
         # Twice, since many estates have no Model or Liveboard to ask about.
         *("alerts", "variables", "terms", "memory", "column") * 2)


def make(rng) -> Estate:
    """Column REGION of ORDERS, up to three layers above it, and objects that have nothing to do
    with it. Half of the estates use the column nowhere."""
    e = Estate().add("t", "Table", name="ORDERS", **(RLS if rng.random() < 0.08 else {}))
    e.add("c", "Column", name="REGION", owner="t", db=rng.choice(("REGION", "RGN_CD")))
    e.add("d", "Column", name="AMOUNT", owner="t",
          currency="REGION" if rng.random() < 0.05 else None)
    e.admin = rng.random() < 0.85
    add_orgs(e, rng)
    add_tables(e, rng)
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
    for i in range(rng.choice((0,) * 8 + (12, 30))):    # more than one alert export holds
        e.add(f"b{i}", "Liveboard", [rng.choice(layer)], name=f"Board {i}")
    if used and rng.random() < 0.15:
        e.add("fb", "Feedback", ["c"])
    for i in range(rng.choice((0, 0, 1, 3, 12))):
        named = rng.choice(("REGION", e.db["c"].lower())) if rng.random() < 0.1 else "AMOUNT"
        e.add(f"q{i}", "SQL View", sql_query=f"select {named} from x")
        if rng.random() < 0.1:
            rng.choice((e.concealed, e.unseen)).add(f"q{i}")
        if rng.random() < 0.3:
            e.add(f"qa{i}", "Answer", [f"q{i}"])
    if rng.random() < 0.06:
        e.csr = ["REGION"]
    if rng.random() < 0.3:
        e.actions = [{"id": "x", "name": "Export", "metadata_association": [],
                      "default_action_config": {"visibility": True}}]
    return e


def add_orgs(e, rng) -> None:
    """The Orgs that have ORDERS, and the one signed in to: the owner or one it is published to."""
    kind = rng.random()
    if kind < 0.1:
        e.org_header, e.here = {}, None             # a cluster without Orgs
    elif kind < 0.4:
        orgs = rng.sample(range(100), 1 if kind < 0.25 else rng.randint(2, 4))
        e.org_header, e.here = {"orgIds": orgs, "ownerOrgId": rng.choice(orgs)}, rng.choice(orgs)


def other_orgs(e) -> int:
    return len(set(e.org_header.get("orgIds", ())) - {e.here})


def add_tables(e, rng) -> None:
    """Up to three Tables joined to ORDERS, by a join declared on either of the two. Few of the
    joins are on REGION. A rule on such a Table may reach either column of ORDERS."""
    for i in range(rng.choice((0, 0, 1, 3))):
        far, near = f"n{i}", "c" if rng.random() < 0.1 else "d"
        rule = rng.random()
        e.add(far, "Table", name=f"TABLE {i}", **(
            rls_through(f"j{i}", "REGION" if rule < 0.05 else "AMOUNT") if rule < 0.2 else {}))
        e.add(f"k{i}", "Column", name=rng.choice(("REGION", "ID")), owner=far)
        if rng.random() < 0.5:
            e.join(f"j{i}", "t", far, (near, f"k{i}"))
        else:
            e.join(f"j{i}", far, "t", (f"k{i}", near))


def fill_model(e, rng, guid) -> None:
    """What a Model holds. Only one that reaches REGION names it."""
    names_it = "c" in e.under(guid)
    column = "REGION" if names_it else "AMOUNT"
    if rng.random() < 0.15:
        e.tml[guid]["filters"] = [{"column": [column], "oper": "=", "values": ["x"]}]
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


def spoil(e, rng) -> Estate:
    """One to three faults of random kinds, some of which touch nothing the report asks for."""
    objects = [g for g, k in e.kind.items() if k not in ("Column", "Feedback")] + ["c"]
    boards = [g for g, k in e.kind.items() if k == "Liveboard"]
    exported = [g for g in objects if e.kind[g] not in ("Column", "Set")]
    for _ in range(rng.randint(1, 3)):
        guid = rng.choice(objects)
        fault = rng.choice(("unlisted", "hidden", "contradicted", "locked", "absent", "refused",
                            "ghost", "headless", *["step"] * 6))
        if fault == "headless":
            e.org_header = None
        elif fault == "ghost":
            # Up to all of them, listed among the dependents or not, in either form.
            gone = rng.sample(boards, rng.randint(0, len(boards)))
            half = rng.randint(0, len(gone))
            e.ghosts.update(gone[:half])
            e.vanished.update(gone[half:])
        elif fault == "step":
            step, how = rng.choice(STEPS), rng.choice(HOWS)
            if (step, how) != ("dependents", 401):      # that ends the command
                e.breaks(step, how, *([guid] if rng.random() < 0.2 else []))
        elif fault == "refused":
            guid = rng.choice(exported)
            e.refused[guid] = rng.choice((
                "No accessible metadata objects found", DOES_NOT_EXIST.format(guid),
                UNABLE_TO_FIND.format(guid), UNABLE_TO_FIND.format("another")))
        else:
            getattr(e, fault).add(guid)
            if fault == "hidden" and e.users(guid):
                e.withheld.add(rng.choice(e.users(guid)))
    return e


def expected_tag(e, source) -> str:
    """The verdict on a clean estate."""
    seen_from = {"c": ["REGION"], "t": ["REGION", "AMOUNT"]}[source]
    rules = [path["column"] for g, k in e.kind.items() if k == "Table"
             for path in e.tml[g].get("rls_rules", {}).get("table_paths", ())]
    if e.csr or any(set(seen_from) & set(columns) for columns in rules):
        return "STOP"
    if source == "t":
        return "MEDIUM" if "fb" in e.kind else "LOW"
    above = [g for g in e.kind if "c" in e.under(g)]
    if (any("filters" in e.tml[g] for g in above)
            or any("c" in pair for *_, pairs in e.joins for pair in pairs)):
        return "HIGH"
    if ("fb" in e.kind or e.currency or any("model_instructions" in e.tml[g] for g in above)
            or matching_views(e)):
        return "MEDIUM"
    return "LOW" if above or not e.admin or other_orgs(e) else "SAFE"


def matching_views(e) -> list:
    """The SQL Views this user is shown whose text holds either name of the column."""
    names = ("region", e.db["c"].lower())
    return [g for g, k in e.kind.items() if k == "SQL View" and (e.admin or g not in e.unseen)
            and any(n in e.tml[g]["sql_query"].lower() for n in names)]


def expected_warnings(e, tag, source) -> list:
    """What a complete report says besides its rows."""
    views = len(matching_views(e)) if source == "c" else 0
    return ([f"{views} SQL View(s)"] if views else []) + (
        [published(e)] if other_orgs(e) else []) + (
        [COLUMN_LIMITS] if source == "c" and tag in ("LOW", "MEDIUM", "HIGH") else [])


def published(e) -> str:
    return f"Table 'ORDERS' is published, so {other_orgs(e)} other Org(s)"


def incomplete(e) -> tuple:
    """`(blocks at any risk, blocks SAFE and LOW)`: which faults changed an answer. A failed
    session read only means the user is not shown to be an administrator."""
    hard, soft = set(), set()
    for fault in e.fired - {"session"}:
        step, _, guid = fault.partition(":")
        if step in ("tml", "neighbours") and ({guid} if guid else asked_of(e, step)) <= e.given:
            continue        # refused, but a Model over the same Table brought it
        if step == "alerts" and e.refused.get(guid) in (DOES_NOT_EXIST.format(guid),
                                                        UNABLE_TO_FIND.format(guid)):
            continue        # ThoughtSpot says the Liveboard is gone
        if step == "schedules" or (step == "dependents" and e.kind.get(guid) in CONTENT
                                   and guid in e.unlisted):
            continue        # informational, or a Liveboard or Answer that may have been deleted
        (soft if step in ("alerts", "variables", "terms", "memory", "actions") else hard).add(fault)
    return hard, soft


def asked_of(e, step) -> set:
    return {guid for guids in asked(e, step) for guid in guids}


def check(e, source, clean_tag, warning=None) -> str:
    """One report over an estate with faults. Returns its tag. `warning` is what it says about the
    Orgs, if anything: only a failed read of the Table's details may leave that out."""
    out = report(e, source)
    told = [w for w in out["warnings"] if "is published" in w]
    if warning is None or not told:
        assert not told and (warning is None or "details" in e.fired), (warning, out["warnings"])
    else:
        assert len(told) == 1 and told[0].startswith(warning), (warning, told)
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
    elif "session" in e.fired and clean_tag == "SAFE":
        assert tag == "LOW", told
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
            expected = expected_warnings(clean, tag, source)
            assert len(out["warnings"]) == len(expected) and all(
                told.startswith(text) for told, text in zip(out["warnings"], expected)), out["warnings"]
            warning = published(estate) if other_orgs(estate) else None
            spoiled = spoil(estate, rng)
            check(spoiled, source, tag, warning)
        except AssertionError as exc:
            raise AssertionError(f"seed {seed}, source {source}: {exc}") from None
        seen["clean safe" if tag == "SAFE" else "clean used"] += 1
        seen["incomplete" if any(incomplete(spoiled)) else "untouched"] += 1
    assert all(seen.values()), seen     # every kind of estate was met
