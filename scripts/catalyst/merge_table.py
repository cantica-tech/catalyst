"""The merge table: which role decides each part of an entity, and which may write it (ADR-000053, REQ-000145).

A module declares the lines of its own types with its own roles, in `module.yaml` `merge`:

    merge:
      ITEM:
        title: { decides: [some-role], writes: [another-role] }
        fields:
          Targets: { decides: [some-role], how: list }
        sections:
          Summary: { decides: [some-role] }

A criterion replaces a line, or adds one, in `IAM/merge.json`, where any installed role may be named. The kernel holds
the rest: rules and domains, `IAM/`, an entity's `Status` (its workflow's), and every part no line covers (an admin
decides, everyone else proposes).

The table decides nothing until an admin turns it on (`merge on`, REQ-000149). What they agreed to is kept line by line
in `IAM/merge.json` `in_force`: a line that differs from it, by a module's new version or by hand, waits for a new yes.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from catalyst import parts, roles
from catalyst.corpus import norm_field
from catalyst.deployment import Deployment

MERGE = Path("IAM") / "merge.json"
REST = "*"  # every part no other line of the type covers
ADMINS = ("catalyst-admin", "criterion-admin")
RULE, DOMAIN, ACCESS = "rule", "domain", "IAM"  # what the kernel's own lines cover, beside the types
OPEN = (RULE, DOMAIN)  # of these, what a criterion may change: who decides `IAM/` is never its own to give
ONE, LIST, WORKFLOW = "one", "list", "workflow"
HOWS = (ONE, LIST)
KEYS = {"decides", "writes", "how"}
AGREED = "in_force"  # in `IAM/merge.json`: the lines an admin agreed to; absent while the table is off
KINDS = {"fields": parts.FIELD, "sections": parts.SECTION}
EDITS = {"*", "/create"}  # the actions that let a role run `catalyst edit` (rr-META-011)


class MergeTableError(Exception):
    """`IAM/merge.json` cannot be read, or the table cannot be turned on or off."""


@dataclass(frozen=True)
class Line:
    """Who decides one part of a type, who may write it, and how two changes of it combine: one value stands
    (`one`), both sides' additions and removals apply (`list`), or the type's workflow moves it (`workflow`)."""

    type: str
    part: str
    decides: tuple[str, ...]
    writes: tuple[str, ...]
    how: str
    source: str

    def terms(self) -> tuple:
        """What an admin agrees to: everything but where the line is from. The order of the roles says nothing."""
        return self.type, parts.key(self.part), frozenset(self.decides), frozenset(self.writes), self.how


def _kernel() -> list[Line]:
    return [
        Line(RULE, REST, ("rule-steward",), (), ONE, "kernel"),
        Line(DOMAIN, REST, ("rule-steward",), (), ONE, "kernel"),
        Line(ACCESS, REST, ADMINS, (), ONE, "kernel"),
    ]


def _names(value: Any) -> list[str] | None:
    """A list of role ids, or None when `value` is not one."""
    ok = isinstance(value, list) and all(isinstance(v, str) and v for v in value)
    return list(value) if ok else None


def _module_lines(declared: Any) -> Iterator[tuple[str, str, Any]]:
    """(type, part, what is declared for it) for each line of a module's `merge`; a part that is no part is given
    as written, for `_shape` to refuse."""
    for prefix, block in declared.items() if isinstance(declared, dict) else ():
        if not isinstance(block, dict):
            yield str(prefix), "", block
            continue
        for name, value in block.items():
            if name in KINDS and isinstance(value, dict):
                for item, line in value.items():
                    yield str(prefix), KINDS[name] + str(item), line
            else:
                yield str(prefix), str(name), value


def _shape(part: str, value: Any) -> list[str]:
    """What is wrong with one line whatever the deployment: its part's name, its keys, its role lists."""
    if part not in (parts.TITLE, REST) and not (part.startswith(tuple(KINDS.values())) and part.split(":", 1)[1]):
        return ["a part is `title`, a field, a section or `*`"]
    if not isinstance(value, dict):
        return ["a line is `decides`, and optionally `writes` and `how`"]
    out = []
    if extra := set(value) - KEYS:
        out.append(f"no key {', '.join(sorted(map(str, extra)))} (it takes {', '.join(sorted(KEYS))})")
    decides, writes = _names(value.get("decides")), _names(value.get("writes", []))
    if not decides:
        out.append("`decides` is a non-empty list of role ids")
    if writes is None:
        out.append("`writes` is a list of role ids")
    if both := set(decides or ()) & set(writes or ()):
        out.append(f"{', '.join(sorted(both))} both decides and writes: deciding includes writing")
    if value.get("how", ONE) not in HOWS:
        out.append(f"`how` is one of {', '.join(HOWS)}")
    return out


def _field_problems(etd: Any, part: str, value: dict, derived: set[str]) -> list[str]:
    """What is wrong with a line for the type `etd`: a field it does not have, one no one decides, a list that is
    not one."""
    fd = None
    if part.startswith(parts.FIELD):
        from catalyst.edit import NEVER_EDITED

        name = part[len(parts.FIELD) :]
        fd = next((f for f in etd.fields if norm_field(f.name) == norm_field(name)), None)
        if norm_field(name) in {norm_field(n) for n in (*NEVER_EDITED, *derived)}:
            return ["catalyst or the type's workflow writes this field: no role decides it"]
        if fd is None:
            return [f"{etd.name} has no such field"]
    if value.get("how") == LIST and (fd is None or not fd.kind.endswith("-list")):
        return ["`how: list` is for a field that holds a list"]
    return []


def module_problems(manifest: Any) -> list[str]:
    """What is wrong with a module's own `merge`, read alone: a line's shape, a type or a role that is not the
    module's (law L9), a field the type does not have."""
    declared = getattr(manifest, "merge", None)
    if declared is not None and not isinstance(declared, dict):
        return ["merge: a map of entity types is expected"]
    own, out, seen = {r.id for r in manifest.roles if r.declared}, [], set()
    for prefix, part, value in _module_lines(declared or {}):
        where = f"merge: {prefix} {part}".rstrip()
        etd = manifest.entity_types.get(prefix)
        if etd is None:
            out.append(f"{where}: {prefix} is not a type of this module")
            continue
        found = _shape(part, value)
        if not found:
            found = _field_problems(etd, part, value, set())
            named = [*value["decides"], *value.get("writes", [])]
            found += [f"{r!r} is not a role of this module" for r in named if r not in own]
        if (prefix, parts.key(part)) in seen:
            found.append("declared twice")
        seen.add((prefix, parts.key(part)))
        out += [f"{where}: {p}" for p in found]
    return out


def _data(dep: Deployment) -> dict:
    """`IAM/merge.json`, its fields checked; no rule and nothing agreed to without the file."""
    path, name = dep.root / MERGE, MERGE.as_posix()
    if not path.is_file():
        return {"format": 1, "rules": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise MergeTableError(f"{name}: not JSON ({exc})") from None
    if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("rules"), list):
        raise MergeTableError(f'{name}: {{"format": 1, "rules": [...]}} is expected')
    if extra := set(data) - {"$schema", "format", "rules", AGREED}:
        raise MergeTableError(f"{name}: no field {', '.join(sorted(extra))}")
    if AGREED in data and (not isinstance(data[AGREED], list) or None in map(_agreed_line, data[AGREED])):
        raise MergeTableError(f"{name}: `{AGREED}` is written by `catalyst merge on`, not by hand")
    return data


def _raw(dep: Deployment) -> list:
    """The rules of `IAM/merge.json`; none without the file."""
    return _data(dep)["rules"]


def _agreed_line(value: Any) -> Line | None:
    """A line of `in_force`, or None when it is not one `turn_on` wrote."""
    if not isinstance(value, dict) or set(value) != {"type", "part", *KEYS}:
        return None
    decides, writes = _names(value["decides"]), _names(value["writes"])
    if decides is None or writes is None or not all(isinstance(value[k], str) for k in ("type", "part", "how")):
        return None
    return Line(value["type"], value["part"], tuple(decides), tuple(writes), value["how"], MERGE.as_posix())


def known_roles(dep: Deployment) -> dict[str, dict]:
    """Every installed role by its id: the kernel's, then each module's own."""
    composed, _ = roles.compose(list(dep.installed()), roles.kernel_roles())
    return {str(r["id"]): r for r in composed}


def problems(dep: Deployment) -> list[str]:
    """What is wrong with the merge table, one line each (`check` reports them as errors)."""
    from catalyst.edit import _derived_fields

    out = [f"module {m.id}: {p}" for m in dep.installed() for p in module_problems(m)]
    for m in dep.installed():
        for prefix, part, value in _module_lines(getattr(m, "merge", None) or {}):
            etd = dep.etds.get(prefix)
            if etd is not None and prefix in m.entity_types and not _shape(part, value):
                derived = _derived_fields(dep, prefix)
                if _field_problems(etd, part, value, derived) and not _field_problems(etd, part, value, set()):
                    out.append(
                        f"module {m.id}: merge: {prefix} {part}: catalyst derives this field: no role decides it"
                    )
    try:
        rules = _raw(dep)
    except MergeTableError as exc:
        return [*out, str(exc)]
    known, seen = known_roles(dep), set()
    for i, rule in enumerate(rules):
        where = f"{MERGE.as_posix()} rule {i + 1}"
        if not isinstance(rule, dict) or not isinstance(rule.get("type"), str) or not isinstance(rule.get("part"), str):
            out.append(f"{where}: `type` and `part` name what the line covers")
            continue
        prefix, part = rule["type"], rule["part"]
        line = {k: v for k, v in rule.items() if k not in ("type", "part")}
        found, etd = _shape(part, line), dep.etds.get(prefix)
        if prefix in OPEN:
            found += [] if part == REST else [f"{prefix} is decided whole: its part is `*`"]
        elif etd is None:
            found.append(f"{prefix!r} is not a declared type (nor {' or '.join(OPEN)})")
        elif not found:
            found += _field_problems(etd, part, line, _derived_fields(dep, prefix))
        named = [*(_names(line.get("decides")) or []), *(_names(line.get("writes")) or [])]
        found += [f"{r!r} is not an installed role" for r in named if r not in known]
        if (prefix, parts.key(part)) in seen:
            found.append("this part has a rule already")
        seen.add((prefix, parts.key(part)))
        out += [f"{where} ({prefix} {part}): {p}" for p in found]
    return out


def warnings(dep: Deployment) -> list[str]:
    """Lines that would never apply: a section the type's template does not have (a criterion may own its template);
    and, where the table is on, a line no admin has agreed to as it is now."""
    from catalyst.edit import EditError, latest_template

    out = []
    for line in table(dep):
        etd = dep.etds.get(line.type)
        if etd is None or not line.part.startswith(parts.SECTION):
            continue
        try:
            text = latest_template(dep, etd).read_text(encoding="utf-8")
        except (EditError, OSError):
            continue
        if line.part not in {p.name for p in parts.entity(text)}:
            out.append(f"{line.source}: {line.type} {line.part}: the type's template has no such section")
    out += [f"{x.source}: {x.type} {x.part}: waits for an admin's yes (`catalyst merge on`)" for x in waiting(dep)]
    out += [f"{x.type} {x.part}: agreed to, and no line covers it now (`catalyst merge on`)" for x in gone(dep)]
    return out


def _line(prefix: str, part: str, value: dict, etd: Any, source: str) -> Line:
    """The line declared by `value`; without `how`, a field that holds a list combines as one."""
    how = value.get("how")
    if how is None and etd is not None and part.startswith(parts.FIELD):
        name = norm_field(part[len(parts.FIELD) :])
        how = next((LIST for f in etd.fields if norm_field(f.name) == name and f.kind.endswith("-list")), None)
    return Line(prefix, part, tuple(value["decides"]), tuple(value.get("writes", [])), how or ONE, source)


def table(dep: Deployment) -> list[Line]:
    """The merge table in force: each type's lines (the module's, then the criterion's own), its `Status` and its
    rest, then the kernel's. A malformed line is left out (`problems` says which), so that part is an admin's."""
    found: dict[tuple[str, str], Line] = {}

    def put(line: Line) -> None:
        found[(line.type, parts.key(line.part))] = line

    for m in dep.installed():
        own = {r.id for r in m.roles if r.declared}
        for prefix, part, value in _module_lines(getattr(m, "merge", None) or {}):
            if prefix not in m.entity_types or _shape(part, value):
                continue
            if set(value["decides"]) | set(value.get("writes", [])) <= own:
                put(_line(prefix, part, value, dep.etds.get(prefix), f"module {m.id}"))
    kernel = _kernel()
    for line in kernel:
        put(line)
    try:
        rules = _raw(dep)
    except MergeTableError:
        rules = []
    known = set(known_roles(dep))
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        prefix, part = str(rule.get("type")), str(rule.get("part"))
        value = {k: v for k, v in rule.items() if k not in ("type", "part")}
        allowed = prefix in dep.etds or (prefix in OPEN and part == REST)
        if allowed and not _shape(part, value) and set(value["decides"]) | set(value.get("writes", [])) <= known:
            put(_line(prefix, part, value, dep.etds.get(prefix), MERGE.as_posix()))
    out = []
    for prefix, etd in dep.etds.items():
        if any(norm_field(f.name) == norm_field("Status") for f in etd.fields):
            put(Line(prefix, f"{parts.FIELD}Status", (), (), WORKFLOW, "kernel"))
        rest = found.pop((prefix, REST), Line(prefix, REST, ADMINS, (), ONE, "kernel"))
        out += [line for (t, _), line in found.items() if t == prefix] + [rest]
    return out + [found[(line.type, REST)] for line in kernel]


def decidable(line: Line) -> bool:
    """Whether the line gives a role a right of its own: not `IAM/` (always an admin's), not a type's workflow, not
    the rest no one declared a line for, which keeps the rules it had."""
    return line.type != ACCESS and line.how != WORKFLOW and (line.part != REST or line.decides != ADMINS)


def agreed(dep: Deployment) -> list[Line] | None:
    """The lines an admin agreed to, as they were then; None while the table is off, or cannot be read."""
    try:
        data = _data(dep)
    except MergeTableError:
        return None
    return [line for v in data[AGREED] if (line := _agreed_line(v))] if AGREED in data else None


def in_force(dep: Deployment) -> list[Line]:
    """The lines that decide: those an admin agreed to, and that still say the same. None while the table is off."""
    terms = {line.terms() for line in agreed(dep) or ()}
    return [line for line in table(dep) if decidable(line) and line.terms() in terms] if terms else []


def waiting(dep: Deployment) -> list[Line]:
    """Where the table is on, its lines no admin has agreed to: new, or changed since."""
    known = agreed(dep)
    if known is None:
        return []
    terms = {line.terms() for line in known}
    return [line for line in table(dep) if decidable(line) and line.terms() not in terms]


def gone(dep: Deployment) -> list[Line]:
    """Where the table is on, the lines an admin agreed to for a part that no line covers now."""
    now = {(line.type, parts.key(line.part)) for line in table(dep) if decidable(line)}
    return [line for line in agreed(dep) or () if (line.type, parts.key(line.part)) not in now]


def _switch(dep: Deployment, signer: dict, lines: list[Line] | None, intent: list[str] | None) -> Path:
    """Write what the admin agreed to (None: off) and journal it as theirs."""
    from catalyst import journal, permissions

    verb = "off" if lines is None else "on"
    if not permissions.is_admin(signer):
        who = signer.get("name") or signer.get("git_username") or "the signer"
        raise MergeTableError(f"{who} may not turn the merge table {verb}: an admin does")
    data, path = _data(dep), dep.root / MERGE
    existed = path.is_file()
    data.pop(AGREED, None)
    if lines is not None:
        data[AGREED] = [
            {"type": x.type, "part": x.part, "decides": list(x.decides), "writes": list(x.writes), "how": x.how}
            for x in lines
        ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    actor = str(signer.get("git_username") or signer.get("name"))
    said = f"{actor} agreed to {len(lines)} line(s) of the merge table" if lines is not None else "no role decides"
    journal.append(
        dep,
        journal.AppendRequest(
            command=f"catalyst merge {verb}",
            action="update" if existed else "create",
            artifact="merge table",
            targets=[],
            intent=[f"The merge table is {verb}: {said}", *(intent or [])],
            files=[str(path)],
            actor=actor,
            tier="chore",
        ),
    )
    return path


def turn_on(dep: Deployment, signer: dict, intent: list[str] | None = None) -> list[Line]:
    """An admin agrees to the table as it is now: its lines decide from here on. Returns them."""
    if found := problems(dep):
        raise MergeTableError("the merge table has errors: " + "; ".join(found))
    lines = [line for line in table(dep) if decidable(line)]
    _switch(dep, signer, lines, intent)
    return lines


def turn_off(dep: Deployment, signer: dict, intent: list[str] | None = None) -> None:
    """An admin turns the table off: its lines stay declared and decide nothing."""
    _switch(dep, signer, None, intent)


def line_for(lines: list[Line], prefix: str, part: str) -> Line:
    """The line of `lines` that covers `part` of an entity of type `prefix` (or of a rule, a domain, `IAM`)."""
    own = [line for line in lines if line.type == prefix]
    rest = next((line for line in own if line.part == REST), Line(prefix, REST, ADMINS, (), ONE, "kernel"))
    return next((line for line in own if parts.key(line.part) == parts.key(part)), rest)


@dataclass(frozen=True)
class Ruling:
    """What the lines in force say of someone's change to one entity, part by part. Each part it touches is in one of
    the four."""

    decided: dict[str, tuple[str, ...]]  # they decide it: the roles they do it with
    written: dict[str, tuple[str, ...]]  # they may write it: the roles that decide it
    barred: dict[str, tuple[str, ...]]  # it is others': the roles that decide it
    free: tuple[str, ...]  # no line in force covers it: the rules it had before the table

    def covered(self) -> dict[str, tuple[str, ...]]:
        """The parts a line in force covers, each with the roles that decide it."""
        return {**self.decided, **self.written, **self.barred}

    def roles(self) -> list[str]:
        """The roles they decide with."""
        return sorted({r for roles in self.decided.values() for r in roles})


def rule_on(lines: list[Line], held: Collection[str], prefix: str, touched: list[str]) -> Ruling:
    """What `lines` (those in force) say when someone who holds the roles `held` changes the parts `touched` of an
    entity of type `prefix`."""
    decided, written, barred, free = {}, {}, {}, []
    for part in touched:
        line = line_for(lines, prefix, part)
        if line not in lines:
            free.append(part)
        elif mine := tuple(r for r in line.decides if r in held):
            decided[part] = mine
        else:
            (written if set(line.writes) & set(held) else barred)[part] = line.decides
    return Ruling(decided, written, barred, tuple(free))


def cannot_edit(dep: Deployment, lines: list[Line]) -> list[str]:
    """The roles `lines` name that let nobody run `catalyst edit` by themselves: they change only the parts a
    line in force gives them (REQ-000149)."""
    known = known_roles(dep)
    named = dict.fromkeys(r for line in lines for r in (*line.decides, *line.writes))
    return [r for r in named if r in known and not EDITS & set(known[r].get("actions") or [])]


def show(dep: Deployment, prefix: str | None = None) -> dict:
    """What `catalyst merge table` prints (`spec/merge-table.schema.json`)."""
    lines = [line for line in table(dep) if prefix is None or line.type == prefix]
    if not lines:
        raise MergeTableError(f"{prefix!r} is not a declared type (nor {RULE}, {DOMAIN} or {ACCESS})")
    if prefix is None:  # every type an admin decides whole is one line at the end of the text, not thirty
        covered = {
            line.type for line in lines if line.part not in (REST, f"{parts.FIELD}Status") or line.source != "kernel"
        }
        undeclared = [t for t in dict.fromkeys(line.type for line in lines) if t in dep.etds and t not in covered]
        lines = [line for line in lines if line.type not in undeclared]
    else:
        undeclared = []
    on = {line.terms() for line in in_force(dep)}
    return {
        "on": agreed(dep) is not None,
        "lines": [
            {
                **asdict(line),
                "decides": list(line.decides),
                "writes": list(line.writes),
                "in_force": decidable(line) and line.terms() in on,
            }
            for line in lines
        ],
        "undeclared": undeclared,
        "cannot_edit": cannot_edit(dep, lines),
        "problems": problems(dep),
    }
