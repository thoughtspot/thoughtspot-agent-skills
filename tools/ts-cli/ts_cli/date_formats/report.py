"""The Markdown report of a date-format scan (`report.md`), from its result (scan.py).

The header names the Org scanned (its session's `current_org`, or says it is unknown),
the run's scope (a full run or not: a scoped run is never proof), what a total of 0 needs
to be proof, whether the scan is complete: nothing skipped, no gap (scan.py), and every
row's warehouses read in full (`gap_count`), and what no run reads (`_NEVER_READ`). Then
a section per rating in `RATING_ORDER` holding the BigQuery findings that have a
replacement, worst first; then the findings to review by hand, the format arguments the
scan cannot check, the findings on other warehouses (information only), the objects it
skipped, and ThoughtSpot's own system objects it could not read (not a gap, as an
accepted cost: system objects run on ThoughtSpot's own data; a sample Model, which users
can edit, is the named exception). The last five always appear, "None." when empty, so a
reader can see what a rerun reporting zero findings left unread. Every value read from
the cluster goes through `_text` (sets.render's `_md`, with backslashes and brackets
escaped too): a name cannot form a Markdown link or image of its own (`[text](url)`), a
column break or raw HTML. A bare URL in a name still shows as itself, and some viewers
make that clickable.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ts_cli.date_formats.rules import RATING_ORDER
from ts_cli.sets.render import _md, _md_code, _s

_MEANING = {
    "wrong-values": "Returns wrong values with no error. From 26.11 (26.10 assumed too) "
                    "BigQuery receives the format as written, and `to_string` returns the "
                    "format's own text (`yyyymm`) on every row.",
    "query-fails": "The query fails. From 26.11 (26.10 assumed too) BigQuery receives the "
                   "format as written, and `to_date` cannot parse with it.",
    "breaks-on-upgrade-maybe-wrong-today": "Breaks on upgrade; wrong today too if its "
                                           "leftover letters were meant as date parts, "
                                           "or if the old rewrite cut into a word.",
    "breaks-on-upgrade": "Works on this cluster, which is older than 26.10, and breaks "
                         "when the cluster is upgraded.",
    "works-by-luck": "Works today only because the warehouse is forgiving.",
    "unverified": "Not observed on this warehouse, so not called safe.",
}
_KIND_LABEL = {"MODEL": "Model", "WORKSHEET": "Worksheet", "VIEW": "View",
               "ANSWER": "Answer", "LIVEBOARD": "Liveboard", "SET": "Set",
               "LOGICAL_TABLE": "Model, Worksheet or View"}


def _rows(result: dict) -> List[dict]:
    return [r for key in ("findings", "information_only", "not_checkable")
            for r in result.get(key) or []]


def unknown_warehouse(result: dict) -> int:
    """Rows whose warehouses are unknown, or read only in part."""
    return sum(not r.get("warehouses") or r.get("warehouses_complete") is False
               for r in _rows(result))


def gap_count(result: dict) -> int:
    """Why a total of 0 would not be proof: each object skipped, each row on an unknown
    warehouse, and each gap. The scan is complete when this is 0."""
    return (len(result.get("skipped") or []) + unknown_warehouse(result)
            + len(result.get("gaps") or []))


def _one_line(value: Any) -> str:
    """The value as text on one line. `_md` and `_md_code` replace `\\n` only, and
    CommonMark also ends a line at `\\r` and `\\r\\n`, so a carriage return in a value
    would split a table row or start a heading of its own."""
    return _s(value).replace("\r\n", " ").replace("\r", " ")


def _text(value: Any) -> str:
    """A value read from the cluster, safe in Markdown text, a table cell or a link label:
    on one line (`_one_line`), then `_md`, with each backslash escaped first (so it cannot
    undo an escape: `\\[` would leave a live `[`) and brackets after, so it cannot open a
    link or an image."""
    escaped = _md(_one_line(value).replace("\\", "\\\\"))
    return escaped.replace("[", "\\[").replace("]", "\\]")


def _code(value: Optional[str], quoted: bool = True) -> str:
    if value is None:
        return ""
    text = _md_code(_one_line(value)).replace("|", "\\|")
    return f"`'{text}'`" if quoted else f"`{text}`"


def _object(row: dict, objects: Dict[str, dict]) -> str:
    label = _text(row.get("name") or row.get("guid"))
    link = f"[{label}]({row['url']})" if row.get("url") else label
    out = f"{_KIND_LABEL.get(row.get('kind'), _text(row.get('kind')))}: {link}"
    entry = objects.get(row.get("guid")) or {}
    if row.get("kind") != "SET" or not entry.get("model_name"):
        return out
    parent = _KIND_LABEL.get(entry.get("model_kind"))
    return f"{out} (on {parent + ' ' if parent else ''}{_text(entry['model_name'])})"


def _formula(row: dict) -> str:
    name = _text(row.get("formula_name"))
    return f"{name} (in Set {_text(row['cohort_name'])})" if row.get("cohort_name") else name


def _tml(row: dict, objects: Dict[str, dict]) -> str:
    entry = objects.get(row.get("guid")) or {}
    if entry.get("rewrite_error"):
        return f"not written: {_text(entry['rewrite_error'])}"
    if not entry.get("tml_path"):
        return ""
    cell = _code(entry["tml_path"], quoted=False)
    validation = entry.get("validation")
    if validation == "ok":
        return f"{cell} (validated)"
    return f"{cell} (validation failed: {_text(validation)})" if validation else cell


def _table(headers: List[str], rows: List[List[str]]) -> List[str]:
    if not rows:
        return ["None.", ""]
    return (["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
            + ["| " + " | ".join(r) + " |" for r in rows] + [""])


def _complete(result: dict) -> List[str]:
    if not gap_count(result):
        assumed = result.get("assumed_warehouse")
        known = (f"every formula's warehouse was assumed to be {_text(assumed)}, not read"
                 if assumed else "every formula's warehouse is known")
        return [f"- Complete: yes. Every object in scope was read and {known}."]
    skipped, unknown = len(result.get("skipped") or []), unknown_warehouse(result)
    why = ([f"{skipped} object{'' if skipped == 1 else 's'} skipped (see Skipped)"]
           if skipped else []) \
        + ([f"{unknown} formula{'' if unknown == 1 else 's'} on a warehouse the scan could "
            "not read in full"] if unknown else []) \
        + [_text(g) for g in result.get("gaps") or []]
    return ["- Complete: no, so a total of 0 would not prove the clean-up is done:"] \
        + [f"  - {w}" for w in why]


def _org(org: Optional[dict]) -> str:
    if not org:
        return "- Org: unknown (the session user did not name its Org)"
    name = _text(org.get("name")) if org.get("name") else "unnamed"
    return f"- Org: {name} (id {_text(org.get('id'))})"


def _counts(result: dict) -> str:
    n = {k: len(result.get(k) or []) for k in
         ("not_checkable", "information_only", "skipped", "system_unreadable")}
    return (f"- Not checkable: {n['not_checkable']}; information only: "
            f"{n['information_only']}; skipped: {n['skipped']}; system objects not read "
            f"(export or Set listing failed): {n['system_unreadable']}")


# What no run reads, so what no count in the report covers (scan.py's module docstring).
_NEVER_READ = ("- Never read, so in no count here: hidden and auto-created objects, Table "
               "row-level-security rule expressions (BL-724), Liveboard visualizations with "
               "no `id`, and SQL pass-through formulas (`sql_*_op`).")

_PROOF = ("A total of 0 proves the clean-up is done only with all of: a full run (every "
          "type, no GUID), one such run in every Org that has BigQuery connections (a run "
          "reads one Org), Complete yes, and every not-checkable row checked by hand.")


def _scope(result: dict) -> str:
    scope = result.get("scope")
    if not scope:
        return "- Scope: unknown, so this run is not proof that the clean-up is done"
    if scope.get("full_run"):
        return "- Scope: a full run (every object type, no GUID given)"
    types = ", ".join(_KIND_LABEL.get(k, _text(k)) for k in scope.get("types") or [])
    guids = len(scope.get("guids") or [])
    asked = (f"{guids} object{'' if guids == 1 else 's'} given by GUID, of type {types}"
             if guids else f"only the types {types}")
    return (f"- Scope: {asked}. Not a full run, so a total of 0 here is not proof that "
            "the clean-up is done")


def _header(result: dict) -> List[str]:
    findings = result.get("findings") or []
    review = sum(f.get("status") == "review-by-hand" for f in findings)
    version = result.get("cluster_version") or "unknown"
    lines = ["# Formula date-format scan", "",
             f"- Cluster version: {_text(version)}", _org(result.get("org")),
             f"- BigQuery findings: {len(findings)} ({len(findings) - review} with a "
             f"replacement, {review} to review by hand). Only these count toward the "
             f"total. {_PROOF}",
             _scope(result), *_complete(result), _counts(result)]
    scanned = result.get("scanned") or {}
    if scanned:
        lines.append("- Objects scanned: " + ", ".join(
            f"{n} {_KIND_LABEL.get(k, _text(k))}{'' if n == 1 else 's'}"
            for k, n in scanned.items()))
    lines.append(_NEVER_READ)
    notes = ([result["version_note"]] if result.get("version_note") else []) \
        + list(result.get("notes") or [])
    return lines + [""] + [f"> Note: {_text(n)}" for n in notes] + ([""] if notes else [])


def _rating_sections(result: dict) -> List[str]:
    objects = result.get("objects") or {}
    fixable = [f for f in result.get("findings") or [] if f.get("status") == "replaceable"]
    lines: List[str] = []
    for rating in RATING_ORDER:
        rows = [f for f in fixable if f.get("rating") == rating]
        if rows:
            lines += [f"## {rating} ({len(rows)})", "", _MEANING[rating], ""]
            lines += _table(
                ["Object", "Formula", "Visualization", "Format", "Replacement",
                 "Corrected TML"],
                [[_object(f, objects), _formula(f), _text(f.get("viz_name")),
                  _code(f.get("format")), _code(f.get("replacement")), _tml(f, objects)]
                 for f in rows])
    return lines


def _section(title: str, intro: str, headers: List[str], rows: List[List[str]]) -> List[str]:
    return [f"## {title}", "", intro, ""] + _table(headers, rows)


def _warehouse(row: dict) -> str:
    """The warehouses read, with "unknown" for a source the scan could not read."""
    names = list(row.get("warehouses") or [])
    if row.get("warehouses_complete") is False or not names:
        names.append("unknown")
    return _text(", ".join(names))


def _other_sections(result: dict) -> List[str]:
    objects = result.get("objects") or {}
    review = [f for f in result.get("findings") or [] if f.get("status") == "review-by-hand"]
    lines = _section(
        "Review by hand",
        "The old BigQuery rewrite did not map the format exactly: a letter is left outside "
        "a `%` code (`MM`, `HH`, the `m` of `%%m`, a literal `%` then `m`, or literal text "
        "such as `FY`), a lone `%` is left, or an `mm` follows an hour, where it means "
        "minutes but the rewrite made it the month. No replacement is proposed; the "
        "formula is left as it is in the corrected TML. From 26.10, or on a version the "
        "scan could not read, the rating is `wrong-values` or `query-fails`. On an older "
        "cluster it is the same when the format was wrong before the change whatever its "
        "letters mean (a run such as `MM`, `HH` or `yy`, the `m` of `%%m`, a lone `%`, "
        "minutes made the month), or when the rewrite left it as it was. Otherwise its "
        "leftover letters may be literal text (`'FY yyyy'` became `'FY %Y'`), and it is "
        "`breaks-on-upgrade-maybe-wrong-today`: breaks on upgrade; wrong today too if its "
        "leftover letters were meant as date parts, or if the old rewrite cut into a word "
        "(`'Summer'` became `'Su%mer'`).",
        ["Object", "Formula", "Visualization", "Format", "Rating", "Corrected TML"],
        [[_object(f, objects), _formula(f), _text(f.get("viz_name")), _code(f.get("format")),
          _text(f.get("rating")), _tml(f, objects)] for f in review])
    lines += _section(
        "Not checkable",
        "The format argument is not one string literal (a parameter, a column, an "
        "expression), so the scan cannot read it.",
        ["Object", "Formula", "Visualization", "Format argument", "Warehouse"],
        [[_object(r, objects), _formula(r), _text(r.get("viz_name")),
          _code(r.get("format"), quoted=False), _warehouse(r)]
         for r in result.get("not_checkable") or []])
    lines += _section(
        "Information only",
        "Findings on warehouses other than BigQuery, or on an unknown one. No replacement "
        "is proposed and none counts toward the total.",
        ["Object", "Formula", "Visualization", "Format", "Warehouse", "Rating"],
        [[_object(r, objects), _formula(r), _text(r.get("viz_name")), _code(r.get("format")),
          _warehouse(r), _text(r.get("rating"))] for r in result.get("information_only") or []])
    lines += _section(
        "Skipped", "Objects the scan could not read; their formulas were not checked. A "
        "Set listing row names the object whose Sets could not be listed: none of the "
        "Sets on it was scanned.",
        ["Type", "Name", "GUID", "Reason"],
        [_unread_row(s) for s in result.get("skipped") or []])
    lines += _section(
        "System objects not read",
        "ThoughtSpot's own system objects (author `system`, such as the `TS: …` Models) "
        "whose export failed (most answer FORBIDDEN even to an administrator), and system "
        "objects whose Sets could not be listed (a Set listing row: none of the Sets on "
        "that object was scanned). They do not leave the scan incomplete: system objects "
        "run on ThoughtSpot's own data, not on a BigQuery connection, and not reading "
        "them is an accepted cost. The exception is a sample Model, such as "
        "`(Sample) Retail - Apparel`: users can edit one, so check a sample Model listed "
        "here in the UI. Each row keeps its reason.",
        ["Type", "Name", "GUID", "Reason"],
        [_unread_row(s) for s in result.get("system_unreadable") or []])
    return lines


def _unread_row(row: dict) -> List[str]:
    """A skipped or system row; a refused Set listing names the object the Sets are on."""
    if row.get("set_listing"):
        kind, name = "Set listing", f"Sets on {_text(row.get('name') or row.get('guid'))}"
    else:
        kind = _text(_KIND_LABEL.get(row.get("kind"), row.get("kind")))
        name = _text(row.get("name"))
    return [kind, name, _text(row.get("guid")), _text(row.get("reason"))]


def render_report(result: dict) -> str:
    """The report of a scan result, as Markdown."""
    lines = _header(result)
    rating = _rating_sections(result)
    lines += rating or ["No BigQuery finding has a replacement to apply.", ""]
    lines += _other_sections(result)
    return "\n".join(lines).rstrip("\n") + "\n"
