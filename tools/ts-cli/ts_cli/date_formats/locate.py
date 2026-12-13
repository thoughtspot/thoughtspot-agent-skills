"""Where the formulas are in each TML type the date-format scan covers.

A parsed TML document names its type by its root key: `model`, `worksheet` (the legacy
shape, read only), `view`, `answer`, `liveboard`, or `cohort` (a reusable Set). The
formulas sit in:

- `<root>.formulas[]` for a Model, Worksheet, View or Answer;
- `liveboard.visualizations[].answer.formulas[]` for a Liveboard;
- `cohort.answer.formulas[]` for a reusable query Set (a column Set has no `answer`);
- `cohorts[].answer.formulas[]` of a saved Answer and of each Liveboard visualization's
  answer: an answer-level query Set has the full `cohort:` body
  (thoughtspot-sets-tml.md, "Answer-Level Set"). These sites carry the Set's name in
  `cohort_name`, since a nested formula may share its `id` with a top-level one.

See agents/shared/schemas/thoughtspot-{model,view,answer,liveboard,sets}-tml.md.

A site needs only a string `expr`. PyYAML reads some unquoted names and ids as other
scalars (`2024` an int, `Yes` a bool, `2024-01-31` a date, `12:30` the base-60 int 750),
so a scalar `name`, `id` or visualization `id` is turned into text with `str()`. That is
the parsed value's text, which is not always the text as written. When one of `name`
and `id` is missing the other stands in for it, for every object type; with neither,
both are empty.

Nothing here raises on a malformed document: a part that does not have the documented
shape (a `formulas` that is not a list, an `expr` that is not a string, a visualization
without an `id`) yields nothing, and the rest of the document is still read.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Tuple

# Root key -> object kind, in the order a document is checked.
_KINDS = {
    "model": "MODEL",
    "worksheet": "WORKSHEET",
    "view": "VIEW",
    "answer": "ANSWER",
    "liveboard": "LIVEBOARD",
    "cohort": "SET",
}
_ROOT_KEY = {kind: key for key, kind in _KINDS.items()}
_REF_KEYS = ("id", "name", "fqn", "obj_id")


@dataclass(frozen=True)
class FormulaSite:
    object_kind: str
    formula_id: str
    name: str
    expr: str
    viz_id: Optional[str]       # the Liveboard visualization's `id`; None outside a Liveboard
    viz_name: Optional[str]     # that visualization's `answer.name`
    cohort_name: Optional[str]  # the answer-level Set's `name`; None for a top-level formula
    viz_guid: Optional[str]     # the visualization's `viz_guid`, when the export carries one


def object_kind(doc: Any) -> Optional[str]:
    """The kind of a parsed TML document, from its root key; None for any other document."""
    if not isinstance(doc, dict):
        return None
    for key, kind in _KINDS.items():
        if key in doc:
            return kind
    return None


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> Optional[str]:
    """A scalar as text; None for a missing value, a list or a mapping."""
    if value is None or isinstance(value, (dict, list)):
        return None
    return value if isinstance(value, str) else str(value)


# One answer body to read, with the visualization it belongs to: (body, viz id, viz name,
# viz guid). The three are None for a saved Answer.
_Answer = Tuple[Dict[str, Any], Optional[str], Optional[str], Optional[str]]


def _answers(doc: Dict[str, Any], kind: str) -> Iterator[_Answer]:
    """The answer bodies a saved Answer or a Liveboard holds."""
    if kind == "ANSWER":
        yield _dict(doc.get("answer")), None, None, None
    elif kind == "LIVEBOARD":
        for viz in _list(_dict(doc.get("liveboard")).get("visualizations")):
            viz = _dict(viz)
            viz_id = _text(viz.get("id"))
            answer = viz.get("answer")
            if viz_id is not None and isinstance(answer, dict):
                yield (answer, viz_id, _text(answer.get("name")),
                       _text(viz.get("viz_guid")))


def _cohort_answers(answer: Dict[str, Any]) -> Iterator[Tuple[Dict[str, Any], Optional[str]]]:
    """(the Set's embedded answer, the Set's name) for each answer-level query Set."""
    for cohort in _list(answer.get("cohorts")):
        cohort = _dict(cohort)
        inner = cohort.get("answer")
        if isinstance(inner, dict):
            yield inner, _text(cohort.get("name"))


def _sites(kind: str, body: Dict[str, Any], viz_id: Optional[str], viz_name: Optional[str],
           cohort_name: Optional[str], viz_guid: Optional[str]) -> List[FormulaSite]:
    out: List[FormulaSite] = []
    for f in _list(body.get("formulas")):
        f = _dict(f)
        expr = f.get("expr")
        if not isinstance(expr, str):
            continue
        name, formula_id = _text(f.get("name")), _text(f.get("id"))
        if name is None:
            name = formula_id or ""
        if formula_id is None:
            formula_id = name
        out.append(FormulaSite(kind, formula_id, name, expr, viz_id, viz_name,
                               cohort_name, viz_guid))
    return out


def formula_sites(doc: Any) -> List[FormulaSite]:
    """Every formula in the document, in document order; an answer's own formulas come
    before those of its answer-level Sets."""
    kind = object_kind(doc)
    if kind is None:
        return []
    if kind == "SET":
        return _sites(kind, _dict(_dict(doc.get("cohort")).get("answer")),
                      None, None, None, None)
    if kind in ("ANSWER", "LIVEBOARD"):
        out: List[FormulaSite] = []
        for answer, viz_id, viz_name, viz_guid in _answers(doc, kind):
            out.extend(_sites(kind, answer, viz_id, viz_name, None, viz_guid))
            for inner, cohort_name in _cohort_answers(answer):
                out.extend(_sites(kind, inner, viz_id, viz_name, cohort_name, viz_guid))
        return out
    return _sites(kind, _dict(doc.get(_ROOT_KEY[kind])), None, None, None, None)


def _refs(tables: Any, viz_id: Optional[str]) -> List[Dict[str, Optional[str]]]:
    out = []
    for t in _list(tables):
        t = _dict(t)
        ref = {k: _text(t.get(k)) for k in _REF_KEYS}
        if any(v is not None for v in ref.values()):
            out.append({**ref, "viz_id": viz_id})
    return out


def source_model_refs(doc: Any) -> List[Dict[str, Optional[str]]]:
    """The `tables[]` entries that tie a document to the Model it reads, as
    `{id, name, fqn, obj_id, viz_id}`: a View's `view.tables[]` (a View sits on a Model);
    the `answer.tables[]` of an Answer, of each Liveboard visualization and of a query Set;
    and the `cohorts[].answer.tables[]` of their answer-level query Sets.

    A missing or non-scalar value is None, and an entry with none of id, name, fqn and
    obj_id is dropped. `viz_id` is the visualization's `id` for a Liveboard and None
    otherwise, so a caller can resolve each visualization to its own Model. A Model or a
    Worksheet is its own Model: it has none.
    """
    kind = object_kind(doc)
    if kind == "VIEW":
        return _refs(_dict(doc.get("view")).get("tables"), None)
    if kind == "SET":
        return _refs(_dict(_dict(doc.get("cohort")).get("answer")).get("tables"), None)
    out: List[Dict[str, Optional[str]]] = []
    if kind in ("ANSWER", "LIVEBOARD"):
        for answer, viz_id, _viz_name, _viz_guid in _answers(doc, kind):
            out.extend(_refs(answer.get("tables"), viz_id))
            for inner, _cohort_name in _cohort_answers(answer):
                out.extend(_refs(inner.get("tables"), viz_id))
    return out
