"""Which properties each item kind carries, and which of them each source supplies
(design: "What a source can supply"). A property a source does not supply is
ThoughtSpot's to keep in modes b and c, however the source's build leaves it. Pure data,
stdlib only."""
from __future__ import annotations

_COLUMN_PROPERTIES = (
    "name",
    "description",
    "properties.synonyms",
    "properties.column_type",
    "properties.aggregation",
    "properties.index_type",
    "properties.is_hidden",
    "properties.ai_context",
    "properties.format_pattern",
    "properties.currency_type",
)

# Dotted property paths per item kind, read and written with bundle.get_path / set_path.
ITEM_PROPERTIES: dict[str, tuple[str, ...]] = {
    "column": _COLUMN_PROPERTIES,
    "formula": _COLUMN_PROPERTIES + ("expr",),
    # A second or later column surfacing one formula: column paths, no expr.
    "formula_column": _COLUMN_PROPERTIES,
    "join": ("on", "type", "cardinality"),
    # `filters` is the whole Model filter list, compared on its canonical form (missing.py).
    # The Spotter setting (`properties.spotter_config`) is deliberately not here: a sync
    # never modifies it, in any mode (user decision, 2026-12-10). Left out of the item, it
    # is a Model key the rebuild keeps as ThoughtSpot exported it, absent stays absent, and
    # a source's value is never read. Clearing it would not be neutral: an import without
    # it turns Spotter on.
    "model": ("description", "filters", "properties.join_progressive"),
    # Spotter instructions are carried from the current Model in every mode, as the
    # Spotter setting is (PR #804 review, should-fix 4): with no property, the merged item
    # is ThoughtSpot's as exported, no row lists it and an override naming it names no row.
    # Mode a once cleared them as a value the source cannot supply.
    "instructions": (),
}

_DATABRICKS_COLUMN = frozenset({
    "name",
    "description",
    "properties.synonyms",
    "properties.column_type",
    "properties.aggregation",
    "properties.currency_type",
})

# source -> item kind -> the property paths that source supplies. Every kind is present
# for every source, so a lookup never needs a default. Phase 2 adds "snowflake".
SUPPLIES: dict[str, dict[str, frozenset[str]]] = {
    "databricks": {
        "column": _DATABRICKS_COLUMN,
        # build-model writes index_type DONT_INDEX on every formula measure and leaves a
        # formula attribute at the default (databricks/mv_build_model.py, _column_props)
        "formula": _DATABRICKS_COLUMN | {"expr", "properties.index_type"},
        "formula_column": frozenset(),
        "join": frozenset({"on", "type", "cardinality"}),
        # build-model writes the Metric View's filter and always sets join_progressive
        "model": frozenset({"description", "filters", "properties.join_progressive"}),
        "instructions": frozenset(),
    },
}
