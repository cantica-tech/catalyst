"""Merging what catalyst generates (REQ-000144, ADR-000053): two people's concurrent work changes the same index, the
same back-reference field or the signers ledger without either having written in it. Each such file merges by what
each side added and removed since the version both started from, whatever the order they land in.

Nothing a person wrote is ever merged here (L4): when both sides changed that, or one side moved an entity's Status
while the other changed what cites it (a state's guard may no longer hold), the answer is None and a human settles
it."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from catalyst.corpus import FIELD_ROW_RE, norm_field, ref_values
from catalyst.deployment import Deployment

SIGNERS = "IAM/signers.jsonl"
_LINK = re.compile(r"\]\(([^)]*)\)")


def _pick(base: Any, ours: Any, theirs: Any) -> tuple[bool, Any]:
    """(settled, value) of a three-way choice: the side that changed, or the change both made."""
    if theirs in (ours, base):
        return True, ours
    return (True, theirs) if ours == base else (False, base)


def merge_set(base: list[str], ours: list[str], theirs: list[str]) -> list[str]:
    """What both sides kept and what either added, sorted: the same whichever side is `ours`."""
    kept = {i for i in base if i in ours and i in theirs}
    return sorted(kept | (set(ours) - set(base)) | (set(theirs) - set(base)))


def merge_lines(base: str, ours: str, theirs: str) -> str | None:
    """An append-only file: the lines of `base`, then what each side appended, in a fixed order. None when a side
    did more than append."""
    if not ours.startswith(base) or not theirs.startswith(base) or (base and not base.endswith("\n")):
        return None
    added = [set(side[len(base) :].splitlines()) for side in (ours, theirs)]
    return base + "".join(f"{line}\n" for line in sorted(added[0] | added[1]))


def merge_index(base: str, ours: str, theirs: str) -> str | None:
    """A type's index, row by row: its prose and columns as either side changed them, its rows as either side added,
    changed or removed them, in the order `indexes.render` gives. None when both changed the same row or the text
    around the table."""
    from catalyst import indexes

    parts = [indexes._split(text) for text in (base, ours, theirs)]
    if parts[1][1] is None or parts[1][1] != parts[2][1]:
        return None
    header = parts[1][1]
    if base and parts[0][1] is not None and parts[0][1] != header:
        return None
    id_col = next(i for i, c in enumerate(header) if c.strip().lower() == "id")
    tables: list[dict[str, str]] = []
    for _, _, lines, _ in parts:
        rows = {}
        for line in lines:
            rid = indexes._row_id(indexes.cells(line), id_col)
            if rid is None or rid in rows:
                return None
            rows[rid] = line
        tables.append(rows)

    def around(i: int) -> list[str]:
        """The text before or after the table, blank lines at its edges and the empty index's placeholder left out."""
        drop = indexes.PLACEHOLDER_RE.match if i == 3 else (lambda _line: None)
        texts = ["\n".join(line for line in p[i] or [] if not drop(line.strip())).strip("\n") for p in parts]
        texts[0] = texts[0] if base else texts[1]
        settled, text = _pick(*texts)
        return [text] if settled else ["", ""]

    before, after = around(0), around(3)
    if len(before) > 1 or len(after) > 1:
        return None
    merged = {}
    for rid in {*tables[0], *tables[1], *tables[2]}:
        settled, row = _pick(*(t.get(rid) for t in tables))
        if not settled:
            return None
        if row is not None:
            merged[rid] = row

    def order(rid: str) -> tuple[int, str]:
        link = _LINK.search(merged[rid])
        return indexes._number(rid), link.group(1) if link else rid

    table = [f"| {' | '.join(header)} |", f"|{'|'.join('---' for _ in header)}|"]
    out = [before[0], "", *table, *(merged[r] for r in sorted(merged, key=order))]
    if after[0]:
        out += ["", after[0]]
    return "\n".join(out).rstrip() + "\n"


def merge_entity(base: str, ours: str, theirs: str, derived: set[str]) -> str | None:
    """An entity's file when at most one side changed what a person writes in it: that side's text, with each field
    in `derived` (what other entities' citations make of it) merged as a set."""
    from catalyst.edit import _ticked, set_or_add_field

    names = {norm_field(n): n for n in derived}

    def cut(text: str) -> tuple[str, dict[str, str], str | None]:
        """(the text without its derived rows, each one's value, its Status row)."""
        kept: list[str] = []
        found: dict[str, str] = {}
        status = None
        for line in text.split("\n"):
            m = FIELD_ROW_RE.match(line)
            key = norm_field(m.group(1)) if m else None
            if key in names and key not in found:
                found[key] = line[m.end() :].strip().removesuffix("|").strip() if m else ""
                continue
            if key == norm_field("Status") and status is None:
                status = line
            kept.append(line)
        return "\n".join(kept), found, status

    (b, bd, bs), (o, od, os_), (t, td, ts) = cut(base), cut(ours), cut(theirs)
    settled, _ = _pick(b, o, t)
    if not settled:
        return None

    def ids(side: dict[str, str], key: str) -> list[str]:
        return ref_values(side.get(key) or "")

    moved = [any(set(ids(side, k)) != set(ids(bd, k)) for k in names) for side in (od, td)]
    if (os_ != bs and moved[1]) or (ts != bs and moved[0]):
        return None
    text = theirs if o == b else ours
    for key, name in sorted(names.items()):
        if od.get(key) != td.get(key):
            text = set_or_add_field(text, name, _ticked(merge_set(ids(bd, key), ids(od, key), ids(td, key))))
    return text


def merger(dep: Deployment, rel: str) -> Callable[[str, str, str], str | None] | None:
    """How the criterion file `rel` merges, or None when nothing in it is generated."""
    from catalyst import derived

    if rel == SIGNERS:
        return merge_lines
    path = Path(rel)
    for prefix, etd in dep.etds.items():
        folder = dep.folder(etd)
        if folder is None or etd.naming == "free-form" or path.parent != folder.relative_to(dep.root):
            continue
        if path.name == f"{folder.name}.md":
            return merge_index
        fields = {name for (target, name) in derived.sources(dep) if target == prefix}
        if fields and path.name.startswith(f"{prefix}-"):
            return lambda b, o, t: merge_entity(b, o, t, fields)
    return None


def merge(dep: Deployment, rel: str, base: bytes | None, ours: bytes | None, theirs: bytes | None) -> bytes | None:
    """The merge of three versions of the criterion file `rel`, or None when a human settles it: a file nothing
    generates, one a side deleted, one that is not text, or a change both sides wrote. Line endings are no change: an
    editor on Windows saves CRLF on every line of a file git stores with LF. The merge has LF."""
    how = merger(dep, rel)
    if how is None or ours is None or theirs is None:
        return None
    try:
        merged = how(*((v or b"").decode("utf-8").replace("\r\n", "\n") for v in (base, ours, theirs)))
    except UnicodeDecodeError:
        return None
    return None if merged is None else merged.encode("utf-8")
