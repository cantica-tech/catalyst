"""Three versions of a criterion file merged part by part (phase 2 of ADR-000053): what one side alone changed lands, a
part both changed keeps the shared version and is given back as contested, for a person to settle (L4).

No role counts here, and nothing is written. The result depends on the three versions only: never on a clock, on how
close the changed lines are, or on what git would have blended. Except in a contested part, it is the same whichever
side landed first.

- A part is what `parts` names. The text between two parts (a table's header, a chapter's heading) is one too, named by
  what it is rather than by the part above it: a row added at the end of a table does not rename what follows it.
- A list field, and a field catalyst derives from other entities, takes both sides' additions and removals.
- A `Status` one side moved while the other changed what cites the entity is contested: its state's guard may no longer
  hold.
- What both sides added at one place stands in a fixed order, by name. One limit: when someone removes the part
  they were added after, all of it stands, but in an order that can depend on who landed first.
- A file that is no list of parts in one of its versions, or whose parts a side reordered, is one part.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass

from catalyst import parts
from catalyst.corpus import FIELD_ROW_RE, ref_values
from catalyst.deployment import Deployment

BOTH = "both"  # both sides changed the part, to different values
CITED = "cited"  # one side moved the Status, the other changed what cites the entity
ENTITY, RULES = "entity", "rules"
STATUS = parts.key(parts.FIELD + "Status")
_FIELDS_END = parts.AFTER + "fields"
_CHAPTER = "chapter:"
_SPLIT: dict[str, Callable[[str], list[parts.Part]]] = {ENTITY: parts.entity, RULES: parts.rules}


@dataclass(frozen=True)
class Contested:
    """A part a person settles: its three versions (None: the version does not have it), the shared one standing."""

    part: str
    base: str | None
    shared: str | None
    incoming: str | None
    why: str = BOTH

    def __str__(self) -> str:
        """The part as a message names it: `section Description`, `field Status`, `the whole file`."""
        name = "the whole file" if self.part == parts.WHOLE else self.part.replace(":", " ", 1)
        return f"{name} (and what cites it)" if self.why == CITED else name


@dataclass(frozen=True)
class Merged:
    """A merged file: its text, and the parts left to a person."""

    text: str
    contested: tuple[Contested, ...] = ()


@dataclass(frozen=True)
class _Version:
    """One version as its parts, in their order: each one's name as written, and its text without the blank lines
    that only set it apart from the next."""

    order: tuple[str, ...]
    names: dict[str, str]
    texts: dict[str, str]
    blank: dict[str, str]


def _spaced(name: str) -> bool:
    """Whether the blank lines at a part's end only separate it from the next: not so of a table's row."""
    return not name.startswith(parts.FIELD) and name != parts.TITLE


def _chapters(text: str) -> list[parts.Part]:
    """The text between two rules, a part for each heading in it: a chapter keeps its name when the rules around it
    come and go."""
    out: list[tuple[str, str]] = [(parts.BEFORE, "")]
    for raw, line, fenced in parts._lines(text):
        if not fenced and parts.HEADING_RE.match(line):
            out.append((_CHAPTER + line.strip(), ""))
        out[-1] = (out[-1][0], out[-1][1] + raw)
    return [parts.Part(name, body) for name, body in out if body]


def _named(kind: str, text: str) -> list[parts.Part]:
    """The parts of `text`, those between two others named by what they are."""
    found = _SPLIT[kind](text)
    if kind == RULES:
        between = (parts.BEFORE, parts.AFTER)
        return [q for p in found for q in (_chapters(p.text) if p.name.startswith(between) else [p])]
    out = []
    for i, part in enumerate(found):
        following = found[i + 1].name if i + 1 < len(found) else ""
        ends = part.name.startswith(parts.AFTER + parts.FIELD) and not following.startswith(parts.FIELD)
        out.append(parts.Part(_FIELDS_END, part.text) if ends else part)
    return out


def _version(kind: str, text: str) -> _Version | None:
    """`text` as named parts, or None when it is a single one, or empty."""
    order: list[str] = []
    names, texts, blank = {}, {}, {}
    for part in _named(kind, text):
        key = parts.key(part.name)
        if part.name == parts.WHOLE or key in names:
            return None  # the second: two chapters of one heading, which nothing tells apart
        body = part.text.rstrip("\n") if _spaced(part.name) else part.text
        order.append(key)
        names[key], texts[key], blank[key] = part.name, body, part.text[len(body) :]
    return _Version(tuple(order), names, texts, blank) if order else None


def _order(base: _Version, shared: _Version, incoming: _Version) -> list[str] | None:
    """Where every part of the three versions stands: the base's order, each addition after the part it was put
    after (the earlier one, when the sides disagree). None when a side reordered the parts it kept, or when both add
    chapters of several levels at one place."""
    known = {key: n for n, key in enumerate(base.order)}
    place: dict[str, int] = {}
    runs = []
    for side in (shared, incoming):
        if [k for k in side.order if k in known] != [k for k in base.order if k in side.names]:
            return None
        at = -1
        for key in side.order:
            at = known.get(key, at)
            if key not in known:
                place[key] = min(at, place.get(key, at))
        runs.append([k for k in side.order if k not in known])
    order = []
    for n in range(-1, len(base.order)):
        if n >= 0:
            order.append(base.order[n])
        added = {tuple(k for k in run if place[k] == n) for run in runs} - {()}
        if len(added) == 1:
            order += next(iter(added))
        elif added:
            together = _together(added)
            if together is None:
                return None
            order += together
    return order


def _together(runs: set[tuple[str, ...]]) -> list[str] | None:
    """What both sides added at one place, by name whoever landed first: what belongs to the chapter already there,
    then each new chapter with its rules."""
    owner: dict[str, str] = {}
    for run in runs:
        chapter = ""
        for key in run:
            chapter = key if key.startswith(_CHAPTER) else chapter
            owner[key] = min(chapter, owner.get(key, chapter))
    levels = {key.removeprefix(_CHAPTER).split(" ")[0] for key in owner if key.startswith(_CHAPTER)}
    return None if len(levels) > 1 else sorted(owner, key=lambda k: (owner[k], k != owner[k], k))


def _items(row: str | None) -> list[str]:
    """The values a list field's row holds."""
    m = FIELD_ROW_RE.match(row or "")
    return ref_values((row or "")[m.end() :].strip().removesuffix("|").strip()) if m else []


def _list_row(base: str | None, shared: str, incoming: str) -> str:
    """The row both sides' additions and removals make of a list field, labelled as the base labels it."""
    from catalyst.edit import NONE_YET
    from catalyst.generated import merge_set

    row = base if base is not None else min(shared, incoming)
    m = FIELD_ROW_RE.match(row)
    values = merge_set(*(_items(v) for v in (base, shared, incoming)))
    tick = "`" if any("`" in (v or "") for v in (base, shared, incoming)) else ""
    cell = ", ".join(f"{tick}{v}{tick}" for v in values) or NONE_YET
    return f"{row[: m.end()].rstrip() if m else ''} {cell} |\n"


def _whole(base: str, shared: str, incoming: str) -> Merged:
    """The merge of a file that is a single part."""
    if incoming in (shared, base):
        return Merged(shared)
    if shared == base:
        return Merged(incoming)
    return Merged(shared, (Contested(parts.WHOLE, base or None, shared, incoming),))


def merge(
    kind: str,
    base: str,
    shared: str,
    incoming: str,
    lists: Collection[str] = (),
    derived: Collection[str] = (),
) -> Merged:
    """The merge of three versions of an entity's file (`ENTITY`) or a rule document (`RULES`); an empty version
    is one that has no such file. `lists` names the fields that combine as lists, `derived` those catalyst computes from
    other entities. Line endings are no change: the merge has LF."""
    base, shared, incoming = (v.replace("\r\n", "\n") for v in (base, shared, incoming))
    if shared == incoming or base in (shared, incoming):
        return _whole(base, shared, incoming)
    versions = [_version(kind, v) for v in (base, shared, incoming)]
    b, s, i = versions
    if b is None or s is None or i is None:
        return _whole(base, shared, incoming)
    order = _order(b, s, i)
    if order is None:
        return _whole(base, shared, incoming)
    computed = {parts.key(parts.FIELD + n) for n in derived}
    combined = computed | {parts.key(parts.FIELD + n) for n in lists}
    cited = [any(set(_items(v.texts.get(k))) != set(_items(b.texts.get(k))) for k in computed) for v in (s, i)]
    texts: dict[str, str] = {}
    contested = []
    for key in order:
        was, theirs, ours = (v.texts.get(key) for v in (b, s, i))
        why = BOTH
        if key == STATUS and ((theirs != was and cited[1]) or (ours != was and cited[0])):
            value, settled, why = theirs, False, CITED
        elif ours in (theirs, was):
            value, settled = theirs, True
        elif theirs == was:
            value, settled = ours, True
        elif key in combined and theirs is not None and ours is not None:
            value, settled = _list_row(was, theirs, ours), True
        else:
            value, settled = theirs, False
        if not settled:
            name = next(v.names[key] for v in (s, i, b) if key in v.names)
            contested.append(Contested(name, was, theirs, ours, why))
        if value is not None:
            texts[key] = value
    return Merged(_join([k for k in order if k in texts], texts, (b, s, i)), tuple(contested))


def merge_file(dep: Deployment, rel: str, base: str, shared: str, incoming: str) -> Merged:
    """`merge` for the entity file or rule document `rel` of a criterion: its type says which fields catalyst derives
    and which hold a list. A list field the merge table declares `how: one` is one value."""
    from catalyst import derived, merge_report, merge_table

    kind = merge_report.kind_of(dep, rel)
    if kind not in dep.etds:
        return merge(RULES, base, shared, incoming)
    how = {parts.key(line.part): line.how for line in merge_table.table(dep) if line.type == kind}
    lists = [
        f.name
        for f in dep.etds[kind].fields
        if f.kind.endswith("-list") and how.get(parts.key(parts.FIELD + f.name)) != merge_table.ONE
    ]
    computed = [name for (target, name) in derived.sources(dep) if target == kind]
    return merge(ENTITY, base, shared, incoming, lists=lists, derived=computed)


def _join(order: list[str], texts: dict[str, str], versions: tuple[_Version, _Version, _Version]) -> str:
    """The merged parts as one text, each set apart as in a version where it has the same place: last in the file, or
    followed by another part."""
    out = []
    for n, key in enumerate(order):
        last = n == len(order) - 1
        body = texts[key]
        if not _spaced(key):
            out.append(body if last or body.endswith("\n") else body + "\n")
            continue
        base, *sides = (v.blank[key] if key in v.blank and (v.order[-1] == key) == last else None for v in versions)
        changed = [b for b in sides if b is not None and b != base]
        kept = max(changed, key=len) if changed else base
        out.append(body + (kept if kept is not None else "\n" if last else "\n\n"))
    return "".join(out)
