"""The merge's change report (design: Part 3 "Change report"). Pure, stdlib only.

One row per property the merge changed or found changed, and one row per item added,
removed, kept against the source or not re-added; each row carries base, current,
proposed, result and why. A row needing a decision (a removal, a formula expression
change, a change to the Model's filters, a ThoughtSpot value the mode overwrites) leads
the report; the user can override any row before import. A row about a whole item has
the property `ITEM`, and its values are `PRESENT` or `ABSENT`.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field, fields

from .missing import MISSING

ITEM = "item"
PRESENT = "present"
ABSENT = "absent"


@dataclass
class Row:
    item_key: str
    item_name: str
    property: str
    base: object
    current: object
    proposed: object
    result: object
    origin: str
    why: str
    needs_decision: bool
    # Mode a keeps this value until confirm_clear (merge.py); the report lists these rows
    # once, as Report.pending_clears, so the row's JSON leaves the flag out.
    pending_clear: bool = False

    def to_json(self) -> dict:
        """Every field but `pending_clear`, with MISSING as None, deep-copied so it shares
        nothing with the bundles."""
        return {f.name: _json_value(getattr(self, f.name)) for f in fields(self)
                if f.name != "pending_clear"}


@dataclass
class Report:
    mode: str
    has_base: bool
    rows: list[Row] = field(default_factory=list)
    # current item keys not merged, and `table:{key}` for each table mode a dropped
    removals: list[str] = field(default_factory=list)
    # what must be fixed before import: a formula id no formula has, which the import
    # rejects, or a Table object kept at another location than the source's
    errors: list[str] = field(default_factory=list)
    # why the merge is two-way when a base was asked for, i.e. a stale last-sync record
    warnings: list[str] = field(default_factory=list)

    def needs_decision(self) -> list[Row]:
        return [r for r in self.rows if r.needs_decision]

    def changes(self) -> list[Row]:
        return [r for r in self.rows if not r.needs_decision]

    def pending_clears(self) -> list[dict]:
        """`{item_key, property}` for each value mode a keeps until confirm_clear."""
        return [{"item_key": r.item_key, "property": r.property}
                for r in self.rows if r.pending_clear]

    def to_json(self) -> dict:
        decisions, changes = self.needs_decision(), self.changes()
        return {
            "mode": self.mode,
            "has_base": self.has_base,
            "needs_decision": [r.to_json() for r in decisions],
            "changes": [r.to_json() for r in changes],
            "removals": list(self.removals),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "summary": {"needs_decision": len(decisions), "changes": len(changes),
                        "removals": len(self.removals), "errors": len(self.errors)},
        }

    def render_console(self) -> str:
        """Warnings, if any, then Needs a decision, then the other changes, each grouped
        by item; then removals and errors."""
        base = "with a base" if self.has_base else (
            "no base: who changed what cannot be told, so differences read "
            "\"unknown origin\"")
        lines = [f"Semantic merge: mode {self.mode}, {base}", ""]
        if self.warnings:
            lines += _list_section("Warnings", self.warnings)
        lines += _section("Needs a decision", self.needs_decision())
        lines += _section("Changes", self.changes())
        lines += _list_section("Removals", self.removals)
        lines += _list_section("Errors", self.errors)
        return "\n".join(lines).rstrip() + "\n"


def _json_value(v):
    return None if v is MISSING else copy.deepcopy(v)


def _show(v, *, plain: bool = False) -> str:
    """A value as JSON, so a string's edges show; `plain` for an item row's words."""
    if v is MISSING or v is None:
        return "(none)"
    return str(v) if plain else json.dumps(v, ensure_ascii=False, sort_keys=True)


def _section(title: str, rows: list[Row]) -> list[str]:
    lines = [f"{title} ({len(rows)})"]
    if not rows:
        return lines + ["  none", ""]
    groups: dict[str, list[Row]] = {}
    for row in rows:
        groups.setdefault(row.item_key, []).append(row)
    for key, group in groups.items():
        lines.append(f"  {group[0].item_name}  [{key}]")
        for row in group:
            lines += _row_lines(row)
    return lines + [""]


def _row_lines(row: Row) -> list[str]:
    plain = row.property == ITEM
    return [
        f"    {row.property}  ({row.origin})",
        f"      base:      {_show(row.base, plain=plain)}",
        f"      current:   {_show(row.current, plain=plain)}",
        f"      proposed:  {_show(row.proposed, plain=plain)}",
        f"      result:    {_show(row.result, plain=plain)}",
        f"      why:       {row.why}",
    ]


def _list_section(title: str, entries: list[str]) -> list[str]:
    lines = [f"{title} ({len(entries)})"]
    lines += [f"  - {e}" for e in entries] or ["  none"]
    return lines + [""]
