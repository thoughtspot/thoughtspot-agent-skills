"""Property resolution per master mode (design: "Master modes", "What counts as "no
value""). One parametrised test per row of the rules table, run for modes a, b and c,
with and without a base. Values are synthetic."""
import pytest
from ts_cli.semantic_sync.missing import MISSING
from ts_cli.semantic_sync.resolve import Resolution, resolve_property, resolve_synonyms

MODES = ("a", "b", "c")
PATH = "description"


def _expect(token, kw):
    """Turn an expectation token into the value: "P" proposed, "C" current."""
    return {"P": kw["proposed"], "C": kw["current"]}.get(token, token)


def _run(mode, kw):
    return resolve_property(PATH, mode=mode, **kw)


# --- Row 1: not supplied -> a MISSING, b C, c C --------------------------------------

NOT_SUPPLIED = [
    ("with base", dict(base="old", current="ts", proposed="src", has_base=True)),
    ("without base", dict(base=MISSING, current="ts", proposed="src", has_base=False)),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("label,kw", NOT_SUPPLIED, ids=[c[0] for c in NOT_SUPPLIED])
def test_row_not_supplied(mode, label, kw):
    r = _run(mode, dict(kw, supplied=False))
    if mode == "a":
        assert r.value is MISSING
    else:
        assert r.value == kw["current"]


# --- Row 2: P present -> a P, b P, c (base and C == B) P, else C if present, else P --

P_PRESENT = [
    ("base, C == B", dict(base="old", current="old", proposed="src", has_base=True), "P"),
    ("base, C != B", dict(base="old", current="ts", proposed="src", has_base=True), "C"),
    ("base, C missing", dict(base="old", current=None, proposed="src", has_base=True), "P"),
    ("no base, C present", dict(base=MISSING, current="ts", proposed="src", has_base=False),
     "C"),
    ("no base, C missing", dict(base=MISSING, current="", proposed="src", has_base=False),
     "P"),
    ("no base, C == stale B", dict(base="ts", current="ts", proposed="src", has_base=False),
     "C"),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("label,kw,c_expected", P_PRESENT, ids=[c[0] for c in P_PRESENT])
def test_row_p_present(mode, label, kw, c_expected):
    expected = {"a": "P", "b": "P", "c": c_expected}[mode]
    assert _run(mode, dict(kw, supplied=True)).value == _expect(expected, kw)


# --- Row 3: P missing, base, B present, C == B -> MISSING in every mode ---------------

@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("blank", [None, MISSING, "  "])
def test_row_source_cleared_and_ts_untouched(mode, blank):
    kw = dict(base="old", current=" old ", proposed=blank, has_base=True, supplied=True)
    assert _run(mode, kw).value is MISSING


# --- Row 4: P missing, otherwise -> a MISSING, b C, c C -------------------------------

P_MISSING_OTHERWISE = [
    ("base, C != B", dict(base="old", current="ts", proposed=None, has_base=True)),
    ("base, B missing", dict(base=MISSING, current="ts", proposed=None, has_base=True)),
    ("no base", dict(base=MISSING, current="ts", proposed=None, has_base=False)),
    ("no base, C == stale B", dict(base="ts", current="ts", proposed=None, has_base=False)),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("label,kw", P_MISSING_OTHERWISE,
                         ids=[c[0] for c in P_MISSING_OTHERWISE])
def test_row_p_missing_otherwise(mode, label, kw):
    r = _run(mode, dict(kw, supplied=True))
    if mode == "a":
        assert r.value is MISSING
    else:
        assert r.value == "ts"


# --- Row 5: synonyms -> a P; b/c base (C | P) - (B - P), no base C | P ----------------

SYN = "properties.synonyms"
SYNONYM_CASES = [
    ("base", dict(base=["x", "y"], current=["x", "y", "ts"], proposed=["x", "src"],
                  has_base=True), {"x", "ts", "src"}),
    ("base, P missing", dict(base=["x", "y"], current=["x", "ts"], proposed=None,
                             has_base=True), {"ts"}),
    ("no base", dict(base=MISSING, current=["x", "ts"], proposed=["x", "src"],
                     has_base=False), {"x", "ts", "src"}),
    ("no base, stale B ignored", dict(base=["ts"], current=["ts"], proposed=["src"],
                                      has_base=False), {"ts", "src"}),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("label,kw,merged", SYNONYM_CASES, ids=[c[0] for c in SYNONYM_CASES])
def test_row_synonyms(mode, label, kw, merged):
    r = resolve_synonyms(SYN, mode=mode, supplied=True, **kw)
    if mode == "a" and kw["proposed"] is None:
        assert r.value is MISSING
    elif mode == "a":
        assert r.value == kw["proposed"]
    else:
        assert isinstance(r.value, list) and set(r.value) == merged


@pytest.mark.parametrize("mode,expected", [("a", MISSING), ("b", ["ts"]), ("c", ["ts"])])
def test_synonyms_not_supplied(mode, expected):
    r = resolve_synonyms(SYN, mode=mode, supplied=False, base=MISSING, current=["ts"],
                         proposed=["src"], has_base=False)
    assert r.value == expected


def test_synonyms_keep_current_order_then_new_items():
    r = resolve_synonyms(SYN, mode="b", supplied=True, base=MISSING,
                         current=["z", "a"], proposed=["m", " a ", "b", "m"], has_base=False)
    assert r.value == ["z", "a", "m", "b"]


def test_synonyms_all_removed_is_missing():
    r = resolve_synonyms(SYN, mode="b", supplied=True, base=["x"], current=["x"],
                         proposed=[], has_base=True)
    assert r.value is MISSING


# --- Named cases from the brief ------------------------------------------------------

def test_first_resync_mode_b_overwrites_and_flags():
    r = resolve_property("description", mode="b", supplied=True, base=MISSING,
                         current="Edited in TS", proposed="From SV", has_base=False)
    assert r.value == "From SV" and r.overwrote_thoughtspot and r.origin == "unknown origin"


def test_source_clear_propagates_only_when_ts_untouched():
    kw = dict(mode="b", supplied=True, proposed=None, has_base=True, base="old")
    assert resolve_property("description", current="old", **kw).value is MISSING
    assert resolve_property("description", current="TS text", **kw).value == "TS text"


def test_unsupplied_ai_context_kept_in_b():
    r = resolve_property("properties.ai_context", mode="b", supplied=False,
                         base=MISSING, current="ctx", proposed=MISSING, has_base=False)
    assert r.value == "ctx"


def test_synonym_removed_by_source_is_removed_with_base():
    r = resolve_synonyms("properties.synonyms", mode="b", supplied=True,
                         base=["rev", "sales"], current=["rev", "sales", "ts-added"],
                         proposed=["rev"], has_base=True)
    assert sorted(r.value) == ["rev", "ts-added"]


@pytest.mark.parametrize("blank", [None, "", "  ", []])
def test_every_missing_form_is_no_opinion_in_b(blank):
    for has_base, base in [(False, MISSING), (True, "old")]:
        r = resolve_property("description", mode="b", supplied=True, base=base,
                             current="ts", proposed=blank, has_base=has_base)
        assert r.value == "ts"
        assert not r.overwrote_thoughtspot


@pytest.mark.parametrize("current,proposed", [("ts", 0), (True, False)])
def test_zero_and_false_are_values(current, proposed):
    r = resolve_property("properties.custom_value", mode="b", supplied=True, base=MISSING,
                         current=current, proposed=proposed, has_base=False)
    assert r.value == proposed and type(r.value) is type(proposed)
    assert r.overwrote_thoughtspot


def test_default_fills_proposed_before_rules():
    """An absent hidden flag is the default False, a value, so it is not "no opinion"."""
    r = resolve_property("properties.is_hidden", mode="b", supplied=True, base=MISSING,
                         current=True, proposed=MISSING, has_base=False)
    assert r.value is False


def test_value_is_normalised():
    r = resolve_property("description", mode="a", supplied=True, base=MISSING,
                         current=None, proposed=["", " k "], has_base=False)
    assert r.value == ["k"]


# --- Origin --------------------------------------------------------------------------

ORIGINS = [
    ("unchanged", dict(base="v", current="v", proposed="v", has_base=True)),
    ("unchanged", dict(base="old", current="new", proposed=" new", has_base=True)),
    ("unchanged", dict(base=MISSING, current="v", proposed="v", has_base=False)),
    ("source", dict(base="old", current="old", proposed="src", has_base=True)),
    ("thoughtspot", dict(base="old", current="ts", proposed="old", has_base=True)),
    ("both", dict(base="old", current="ts", proposed="src", has_base=True)),
    ("unknown origin", dict(base=MISSING, current="ts", proposed="src", has_base=False)),
    ("unknown origin", dict(base="ts", current="ts", proposed="src", has_base=False)),
]


@pytest.mark.parametrize("origin,kw", ORIGINS)
def test_origin(origin, kw):
    assert _run("b", dict(kw, supplied=True)).origin == origin


# --- overwrote_thoughtspot -----------------------------------------------------------

OVERWROTE = [
    # result differs from C, C present, C != B -> flagged
    (True, "b", dict(base="old", current="ts", proposed="src", has_base=True)),
    # C == B: ThoughtSpot never customised it, so nothing is overwritten
    (False, "b", dict(base="old", current="old", proposed="src", has_base=True)),
    # C missing: nothing to overwrite
    (False, "b", dict(base=MISSING, current=None, proposed="src", has_base=False)),
    # result equals C
    (False, "c", dict(base="old", current="ts", proposed="src", has_base=True)),
    # mode a clears a ThoughtSpot edit
    (True, "a", dict(base="old", current="ts", proposed=None, has_base=True)),
]


@pytest.mark.parametrize("flag,mode,kw", OVERWROTE)
def test_overwrote_thoughtspot(flag, mode, kw):
    assert _run(mode, dict(kw, supplied=True)).overwrote_thoughtspot is flag


def test_unsupplied_clear_in_a_is_an_overwrite():
    r = _run("a", dict(base=MISSING, current="ts", proposed=MISSING, has_base=False,
                       supplied=False))
    assert r.value is MISSING and r.overwrote_thoughtspot


def test_resolution_carries_a_reason():
    r = _run("b", dict(base=MISSING, current="ts", proposed="src", has_base=False,
                       supplied=True))
    assert isinstance(r, Resolution) and r.why.strip()


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        _run("d", dict(base=MISSING, current="ts", proposed="src", has_base=False,
                       supplied=True))
