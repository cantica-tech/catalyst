"""Guards on entering a state (rr-META-021, module v3 M2): a type's
`workflow.guards` maps a state to conditions — `children_closed: <field>`
(every artifact the field cites is closed), `children_status: <field> /
<status>[, <status>]` (every artifact it cites has one of these statuses,
where closed is not enough), `nonempty: <field>`,
`section_written: <heading>` (the section's text differs from the type's
template's), `holds: <condition>` (a field condition, `catalyst.conditions`:
`Classification at least Confidential`), `subsections_have: <section> /
<label>` (every `###` subsection of `## <section>` has a `- **<label>**:`
item that links something, REQ-000135). `status set` refuses to enter a
guarded state while one fails; `check` warns about an artifact already in
one.

Any guard may end with ` since <YYYY-MM-DD>`: `status set` applies it as
without, and `check` skips it for an artifact that entered its state
before that date, or whose journal never records entering it, so a guard
added to a module does not flag work closed before it existed."""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable

from catalyst.corpus import Artifact, Corpus, is_unset, norm_field, ref_values
from catalyst.deployment import Deployment
from module_loader import ETD


def _section(text: str, heading: str) -> str:
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    if not m:
        return ""
    return "\n".join(line.strip() for line in m.group(1).strip().splitlines() if line.strip())


def _template_section(dep: Deployment, prefix: str, heading: str) -> str:
    from catalyst.edit import EditError, latest_template

    try:
        return _section(latest_template(dep, dep.etds[prefix]).read_text(encoding="utf-8"), heading)
    except (EditError, OSError, KeyError):
        return ""


CONDITIONS = ("children_closed", "children_status", "nonempty", "section_written", "holds", "subsections_have")
_SINCE = re.compile(r"^(.*?)\s+since\s+(\S+)\s*$", re.S)
# A link, an autolink or a code span: what a `- **<label>**:` item must hold to name something.
_NAMES_SOMETHING = re.compile(r"\[[^\]]+\]\([^)]+\)|<[a-z]+://[^>]+>|`[^`]+`")


def split_since(arg: str) -> tuple[str, datetime.date | None]:
    """A guard's argument and the date it applies from (None: always).
    Raises ValueError on a `since` that is not a YYYY-MM-DD date."""
    m = _SINCE.match(arg)
    if not m:
        return arg, None
    try:
        return m.group(1).strip(), datetime.date.fromisoformat(m.group(2))
    except ValueError:
        raise ValueError(f"`since {m.group(2)}` is not a date (YYYY-MM-DD)") from None


def split_subsections(arg: str) -> tuple[str, str]:
    """`<section> / <label>` of a `subsections_have` guard. Raises ValueError."""
    section, sep, label = arg.partition(" / ")
    if not sep or not section.strip() or not label.strip():
        raise ValueError(f"`subsections_have: {arg}` is not `<section> / <label>`")
    return section.strip(), label.strip()


def split_children_status(arg: str) -> tuple[str, list[str]]:
    """`<field> / <status>[, <status>]` of a `children_status` guard. Raises ValueError."""
    name, sep, rest = arg.partition(" / ")
    statuses = [s.strip() for s in rest.split(",")]
    if not sep or not name.strip() or not all(statuses):
        raise ValueError(f"`children_status: {arg}` is not `<field> / <status>[, <status>]`")
    return name.strip(), statuses


def children_status_problems(dep: Deployment, etd: ETD, arg: str) -> list[str]:
    """What a well-formed `children_status` names that does not exist: a
    reference field of `etd`, and statuses of the type that field cites."""
    name, statuses = split_children_status(split_since(arg)[0])
    fd = next((f for f in etd.fields if norm_field(f.name) == norm_field(name)), None)
    if fd is None:
        return [f"`children_status` names `{name}`, which is not one of its fields"]
    if fd.kind not in ("ref", "ref-list"):
        return [f"`children_status` names `{name}`, a field of kind `{fd.kind}`, not a reference"]
    child = dep.etds.get(fd.target_type or "")
    known = _statuses(child) if child is not None else []
    return [
        f"`children_status`: `{s}` is not a status of {fd.target_type}" for s in statuses if known and s not in known
    ]


def _statuses(etd: ETD) -> list[str]:
    """The statuses a type allows (empty: it lists none)."""
    fd = next((f for f in etd.fields if norm_field(f.name) == norm_field("Status")), None)
    return list(fd.allowed_values) if fd is not None else []


def _children(corpus: Corpus, art: Artifact, name: str) -> list[Artifact]:
    """The artifacts `art`'s field `name` cites; an ID without its userid finds the one it begins."""
    return [
        child
        for token in ref_values(art.get(name) or "")
        for child in corpus.artifacts.get(token, [])
        or [a for i, defs in corpus.artifacts.items() if i.startswith(token + "-") for a in defs][:1]
    ]


def problems(cond: str, arg: str) -> list[str]:
    """What is wrong with one guard's declaration (the `holds` condition itself
    is checked against its type by `workflows.definition_problems`)."""
    if cond not in CONDITIONS:
        return [f"unknown guard `{cond}` ({', '.join(CONDITIONS)})"]
    try:
        bare, _ = split_since(arg)
        if cond == "subsections_have":
            split_subsections(bare)
        if cond == "children_status":
            split_children_status(bare)
    except ValueError as exc:
        return [str(exc)]
    return []


def _subsections_missing(text: str, section: str, label: str) -> list[str]:
    """The `###` subsections of `## <section>` with no `- **<label>**:` item naming something."""
    m = re.search(rf"^##\s+{re.escape(section)}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    if not m:
        return []
    parts = re.split(r"^(###\s+.*)$", m.group(1), flags=re.M)
    out = []
    for heading, body in zip(parts[1::2], parts[2::2], strict=True):
        item = re.search(
            rf"^([ \t]*)[-*][ \t]+\*\*{re.escape(label)}\*\*[ \t]*:?(.*(?:\n(?:\1[ \t]+.*|[ \t]*(?=\n)))*)",
            body,
            re.M,
        )
        if not item or not _NAMES_SOMETHING.search(item.group(2)):
            out.append(heading.strip())
    return out


def entered(dep: Deployment) -> Callable[[Artifact], datetime.date | None]:
    """When each artifact entered its current state: its latest journaled
    status change (None: the journal records none). Reads the journal once."""
    from catalyst import journal

    seen: dict[str, datetime.date] = {}
    for _, entry, _ in journal.read(dep):
        if entry and entry.get("action") == "status-change" and entry.get("artifact"):
            when = journal._entry_time(entry)
            if when is not None:
                seen[str(entry["artifact"])] = when.date()
    return lambda art: seen.get(art.id)


def _status(art: Artifact) -> str:
    return (art.get("Status") or "").strip().strip("`")


def failures(
    dep: Deployment,
    corpus: Corpus,
    art: Artifact,
    state: str,
    entered_at: Callable[[Artifact], datetime.date | None] | None = None,
) -> list[str]:
    """Why `art` may not enter `state` (empty: it may). With `entered_at`
    (`check`, about an artifact already in `state`), a guard `since` a date
    is skipped when the artifact entered `state` before it or at no
    journaled time; without it (a move made now) every guard applies."""
    etd = dep.etds.get(art.prefix)
    if etd is None:
        return []
    out = []
    for cond, raw in etd.workflow.guards.get(state, []):
        try:
            arg, since = split_since(raw)
        except ValueError as exc:
            out.append(str(exc))
            continue
        if since is not None and entered_at is not None:
            when = entered_at(art)
            if when is None or when < since:
                continue
        if cond == "nonempty":
            fd = next((f for f in etd.fields if norm_field(f.name) == norm_field(arg)), None)
            if is_unset(art.get(arg), fd.allowed_values if fd is not None and fd.kind == "enum" else ()):
                out.append(f"`{arg}` is empty")
        elif cond == "children_closed":
            for child in _children(corpus, art, arg):
                child_etd = dep.etds.get(child.prefix)
                closed = set(child_etd.workflow.closed_states) if child_etd else set()
                if _status(child) not in closed:
                    out.append(f"{child.id} (in `{arg}`) is {_status(child) or 'without a status'}, not closed")
        elif cond == "children_status":
            try:
                name, statuses = split_children_status(arg)
            except ValueError as exc:
                out.append(str(exc))
                continue
            for child in _children(corpus, art, name):
                if _status(child) not in statuses:
                    out.append(
                        f"{child.id} (in `{name}`) is {_status(child) or 'without a status'}, not {' or '.join(statuses)}"
                    )
        elif cond == "section_written":
            text = _section(art.file.read_text(encoding="utf-8"), arg)
            if not text or text == _template_section(dep, art.prefix, arg):
                out.append(f"`## {arg}` is not written")
        elif cond == "holds":
            from catalyst import conditions

            try:
                c = conditions.parse(arg)
            except conditions.ConditionError as exc:
                out.append(str(exc))
                continue
            wrong = conditions.problems(c, etd)
            if wrong:
                out.extend(wrong)
            elif not conditions.holds(c, art, etd):
                out.append(f"`{c}` does not hold (`{c.field}` is {conditions.value_of(art, c.field, etd) or 'empty'})")
        elif cond == "subsections_have":
            try:
                section, label = split_subsections(arg)
            except ValueError as exc:
                out.append(str(exc))
                continue
            for heading in _subsections_missing(art.file.read_text(encoding="utf-8"), section, label):
                out.append(f"`{heading}` (in `## {section}`) has no `{label}`")
        else:
            out.append(f"unknown guard `{cond}` ({', '.join(CONDITIONS)})")
    return out
