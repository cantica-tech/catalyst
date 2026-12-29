"""A criterion file as named parts, and back (REQ-000145): the unit in which concurrent work is compared.

A part is a run of whole lines with a name that is unique in its file. Joining the parts in order gives back the
file, character for character, so nothing is lost or reformatted by looking at a file this way.

- An entity: `title` (its first heading), `field:<Name>` (one row of its table), `section:<Heading>` (a `##` heading
  with everything below it).
- A rule document: `rule:<ID>` (a rule's heading with everything below it).
- `before` and `after:<part>`: what stands before the first part, and between a part and the next one (blank lines,
  the table's header, a chapter's introduction).

A file whose parts cannot be named one by one (two sections with one heading, or nothing to name) is a single part,
`file`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from catalyst.corpus import FIELD_ROW_RE, norm_field
from check_deployment import RULE_HEADING_RE

WHOLE = "file"
BEFORE = "before"
AFTER = "after:"
TITLE = "title"
FIELD = "field:"
SECTION = "section:"
RULE = "rule:"
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$")


@dataclass(frozen=True)
class Part:
    """One named run of lines of a file."""

    name: str
    text: str


def join(parts: list[Part]) -> str:
    """The file its parts make: what `entity` or `rules` split, character for character."""
    return "".join(p.text for p in parts)


def key(name: str) -> str:
    """What two parts' names are compared by: a field's as catalyst compares field names everywhere (case,
    punctuation and a plural `s` aside), any other as it is."""
    for lead in (AFTER, ""):
        if name.startswith(lead + FIELD):
            return lead + FIELD + norm_field(name[len(lead + FIELD) :])
    return name


def changed(before: str, after: str) -> list[str]:
    """The named parts of an entity's file that differ between two versions of it: changed, added or removed; the
    whole file (`file`) when either cannot be split, or when only the text between two parts differs."""
    old, new = entity(before), entity(after)
    if WHOLE in {p.name for p in (*old, *new)}:
        return [WHOLE] if before != after else []

    def split(found: list[Part]) -> tuple[dict[str, Part], list[str]]:
        between = [p for p in found if p.name == BEFORE or p.name.startswith(AFTER)]
        return {key(p.name): p for p in found if p not in between}, [p.text for p in between]

    (was, around), (now, beside) = split(old), split(new)
    names = [p.name for k, p in {**was, **now}.items() if k not in was or k not in now or was[k].text != now[k].text]
    return names if around == beside else [*names, WHOLE]


def _lines(text: str) -> list[tuple[str, str, bool]]:
    """(the line as it is, the line without its ending, whether it is inside a code fence) for each line. Only a
    line feed ends a line: `str.splitlines` also breaks at characters a table cell may hold."""
    out, fence = [], ""
    for raw in re.findall(r"[^\n]*\n|[^\n]+\Z", text):
        line = raw.rstrip("\r\n")
        m = FENCE_RE.match(line)
        if fence:
            out.append((raw, line, True))
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = ""
        else:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):  # a backtick after it makes it inline code
                fence = m.group(1)
            out.append((raw, line, bool(fence)))
    return out


def _split(text: str, name_of: Callable[[str, str], tuple[str | None, bool]]) -> list[Part]:
    """The parts of `text`. `name_of(line, open part's name)` gives, for a line outside a code fence, the name of the
    part it starts or None, and whether a line starting none ends the open part."""
    found: list[tuple[str, list[str]]] = [(BEFORE, [])]
    for raw, line, fenced in _lines(text):
        started, ends = (None, False) if fenced else name_of(line, found[-1][0])
        if started:
            found.append((started, []))
        elif ends:
            found.append((AFTER + found[-1][0], []))
        found[-1][1].append(raw)
    parts = [Part(name, "".join(lines)) for name, lines in found if lines]
    names = [key(p.name) for p in parts]
    return parts if names != [BEFORE] and len(set(names)) == len(names) else [Part(WHOLE, text)]


def entity(text: str) -> list[Part]:
    """An entity's file as its title, its fields and its sections."""
    seen_title = False

    def name_of(line: str, current: str) -> tuple[str | None, bool]:
        nonlocal seen_title
        if m := HEADING_RE.match(line):
            if len(m.group(1)) == 2:
                return SECTION + m.group(2), False
            if len(m.group(1)) == 1 and not seen_title:
                seen_title = True
                return TITLE, False
        if current.startswith(SECTION):
            return None, False  # a section runs to the next one, the tables in it included
        if m := FIELD_ROW_RE.match(line):
            return FIELD + m.group(1).strip(), False
        return None, current == TITLE or current.startswith(FIELD)

    return _split(text, name_of)


def rules(text: str) -> list[Part]:
    """A rule document as its rules, each to the next heading of its own level or above."""
    level = 0

    def name_of(line: str, current: str) -> tuple[str | None, bool]:
        nonlocal level
        heading = HEADING_RE.match(line)
        if heading and (m := RULE_HEADING_RE.match(line)):
            level = len(heading.group(1))
            return RULE + m.group(1), False
        return None, bool(heading) and current.startswith(RULE) and len(heading.group(1)) <= level

    return _split(text, name_of)
