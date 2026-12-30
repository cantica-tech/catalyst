"""`catalyst query`: which items of a deployment meet some conditions (REQ-000151).

A question names one source (an entity type, `rule` or `gates`) and any number of conditions, all of which must hold,
in the language guards, gates and workflows use (`catalyst.conditions`). Two things are the query's own:

- a field holding several values is compared value by value: `is`, `in`, `at least` and `at most` hold when one of
  them does, `is not` and `not in` when none is the value refused;
- `<Reference field>.<field>` reads a field of every item the reference cites, one step away. A cited item this
  criterion does not hold adds no value.

What cannot be answered is refused with a `QueryError` naming what is allowed (a source, a field, a value), never
answered with nothing. Read-only. Types, fields and states come from the installed modules (L9).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from catalyst import conditions, views
from catalyst.corpus import Corpus, is_unset, norm_field, ref_values
from catalyst.deployment import Deployment

#: The source of rules, and the one of gates, beside the entity types.
RULE, GATES = "rule", "gates"
#: What a reference field's `target_type` calls a domain: read through a link only, never a source.
DOMAIN = "domain"
#: The kinds of gate, as `catalyst gate --list` groups them.
GATE_KINDS = ("approval", "block", "propose", "landing")
REFS = ("ref", "ref-list")


class QueryError(Exception):
    """A question that cannot be answered, and why."""


@dataclass(frozen=True)
class Field:
    """A field a source has. `kind` is the type definition's (`text`, `enum`, `ref`, `user-list`, …), `id` for an ID
    or `flag` for a yes or no. `allowed` holds its values, in order, when they are listed; `targets` the sources a
    reference may cite."""

    name: str
    kind: str = "text"
    allowed: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()

    def values(self, raw: str | None) -> list[str]:
        """The values the raw text of a cell holds, unset ones left out."""
        if raw is None or is_unset(raw, self.allowed if self.kind == "enum" else ()):
            return []
        if self.kind in REFS:
            return ref_values(raw)
        parts = raw.split(",") if self.kind == "user-list" else [raw]
        return [v for v in (conditions._clean(p) for p in parts) if v]

    @property
    def several(self) -> bool:
        """Whether it may hold more than one value."""
        return self.kind in ("ref-list", "user-list")


@dataclass
class Source:
    """The items of one kind, the fields they have (by normalized name), and those printed when none is chosen."""

    name: str
    fields: dict[str, Field]
    rows: list[dict[str, str | None]]  # normalized field name -> raw text
    shown: list[str] = field(default_factory=list)


class Reader:
    """The sources of one deployment, each read once, when a question first needs it."""

    def __init__(self, dep: Deployment, corpus: Corpus):
        self.dep, self.corpus = dep, corpus
        self._sources: dict[str, Source] = {}
        self._by_id: dict[str, dict[str, dict[str, str | None]]] = {}
        self._full: dict[str, str | None] = {}

    def named(self, name: str) -> Source:
        """The source a question names: a type by its prefix, name or folder, `rule` or `gates`."""
        kind = views.kinds(self.dep).get(name.lower())
        if kind not in self.dep.etds and kind != RULE:
            kind = GATES if name.lower() in (GATES, "gate") else None
        if kind is None:
            known = ", ".join([*sorted(self.dep.etds), RULE, GATES])
            raise QueryError(f"no source '{name}' to query: one of {known}")
        return self.source(kind)

    def source(self, kind: str) -> Source:
        """The source of a canonical kind: a type's prefix, `rule`, `gates` or `domain`."""
        if kind not in self._sources:
            read = {RULE: self._rules, GATES: self._gates, DOMAIN: self._domains}.get(kind)
            found = read() if read else self._type(kind)
            found.rows.sort(key=lambda row: str(row["id"]))
            self._sources[kind] = found
        return self._sources[kind]

    def item(self, kind: str, item_id: str) -> dict[str, str | None] | None:
        """The item of a source an ID names, None when the source does not hold it."""
        if kind not in self._by_id:
            self._by_id[kind] = {str(row["id"]): row for row in self.source(kind).rows}
        return self._by_id[kind].get(item_id)

    def resolve(self, value: str) -> str | None:
        """The full ID an ID as people write it names (a short one too), or a domain's code; None when unknown."""
        if value not in self._full:
            try:
                known = value in self.corpus.domains
                self._full[value] = value if known else views.resolve(self.corpus, value)
            except views.ViewError as exc:
                raise QueryError(str(exc)) from None
        return self._full[value]

    def _type(self, prefix: str) -> Source:
        """An entity type: its declared fields, and any other its items carry (`Opened`), as text."""
        etd = self.dep.etds[prefix]
        fields = {"id": Field("id", "id")}
        for fd in etd.fields:
            allowed = tuple(fd.allowed_values or ())
            if norm_field(fd.name) == norm_field("Status"):
                allowed = tuple(etd.workflow.states) or allowed
            targets = tuple(t for t in (fd.target_type or "").split("|") if t) or (*sorted(self.dep.etds), RULE)
            fields.setdefault(norm_field(fd.name), Field(fd.name, fd.kind, allowed, targets if fd.kind in REFS else ()))
        if etd.workflow.states:
            fields.setdefault(norm_field("Status"), Field("Status", "enum", tuple(etd.workflow.states)))
        items = [
            (a.id, {**a.fields, "title": a.title, "file": views._rel(self.dep, a.file)})
            for a in self.corpus.by_prefix.get(prefix, [])
        ]
        cells = {
            i: {"file": views._rel(self.dep, f), **c}
            for i, p, f, _, _, c in views._rows(self.dep, self.corpus)
            if p == prefix
        }
        items += [(i, cells.get(i, {})) for i in sorted(self.corpus.row_items.get(prefix, ()))]
        rows = []
        for item_id, raw in items:
            row: dict[str, str | None] = {}
            for name, value in raw.items():
                fields.setdefault(norm_field(name), Field(name))
                row[norm_field(name)] = value
            rows.append({**row, "id": item_id})
        for name in ("title", "file"):  # a type with no item yet still has them
            fields.setdefault(name, Field(name))
        shown = [n for n in ("id", norm_field("Status"), "title") if n in fields]
        return Source(prefix, fields, rows, shown)

    def _rules(self) -> Source:
        """The rules, a workspace's included, as `graph` reads them."""
        index_file = self.dep.root / "rules" / "rules.md"
        index = index_file.read_text(encoding="utf-8").splitlines() if index_file.is_file() else []
        rows = []
        for rid, defs in self.corpus.rules.items():
            rule = defs[0]
            rows.append(
                {
                    "id": rid,
                    "title": views._rule_title(rule, views._rule_text(rule), index),
                    "domain": views._rule_domain(rid),
                    "strength": rule.strength,
                    "retired": "true" if rule.retired else "false",
                    "file": views._rel(self.dep, rule.file),
                }
            )
        fields = {
            "id": Field("id", "id"),
            "title": Field("title"),
            "domain": Field("domain", "ref", (), (DOMAIN,)),
            "strength": Field("strength"),
            "retired": Field("retired", "flag", ("false", "true")),
            "file": Field("file"),
        }
        return Source(RULE, fields, rows, ["id", "title"])

    def _domains(self) -> Source:
        rows = [
            {"id": d["code"], "title": d["title"], "file": d["file"]} for d in views._domain_docs(self.dep, self.corpus)
        ]
        return Source(DOMAIN, {"id": Field("id", "id"), "title": Field("title"), "file": Field("file")}, rows)

    def _gates(self) -> Source:
        """Every gate in force (`catalyst.gate_list`); refused while a declaration is malformed, since some may be
        missing from the answer."""
        from catalyst import gate_list

        found = gate_list.listing(self.dep, self.corpus)
        if found["problems"]:
            raise QueryError("the gates cannot all be read: " + "; ".join(found["problems"]))
        policy = found["landing"]
        groups = {
            "approval": found["approval"],
            "block": found["pull_requests"]["block"],
            "propose": found["pull_requests"]["propose"],
            "landing": [
                {"id": r["id"], "source": policy["source"]} for r in [*policy["policy"]["rules"], {"id": "default"}]
            ],
        }
        rows = [{"id": g["id"], "kind": kind, "source": g["source"]} for kind in GATE_KINDS for g in groups[kind]]
        # a gate's ID is a name of its own, never an artifact's: plain text
        fields = {"id": Field("id"), "kind": Field("kind", "enum", GATE_KINDS), "source": Field("source")}
        return Source(GATES, fields, rows, ["id", "kind", "source"])


@dataclass(frozen=True)
class Path:
    """What a question reads of an item: one of its fields, or, through the reference `via`, a field of what it
    cites (`ends`: that field in each source the reference may cite)."""

    name: str
    ends: tuple[tuple[str, Field], ...]
    via: Field | None = None

    @property
    def allowed(self) -> list[str]:
        """The values it may hold, in order; empty when they are not listed, in one of its sources at least."""
        if not all(f.allowed for _, f in self.ends):
            return []
        return list(dict.fromkeys(v for _, f in self.ends for v in f.allowed))

    @property
    def ordered(self) -> bool:
        """Whether `at least` means one thing: a single order, never two types' orders joined."""
        return len({f.allowed for _, f in self.ends}) == 1

    @property
    def names_items(self) -> bool:
        """Whether its values are the IDs of artifacts, rules or domains."""
        return all(f.kind in (*REFS, "id") for _, f in self.ends)

    def read(self, reader: Reader, row: dict[str, str | None]) -> list[str]:
        """Its values for one item, each once, an ID in full whenever it resolves."""
        if self.via is None:
            field_ = self.ends[0][1]
            found = field_.values(row.get(norm_field(field_.name)))
        else:
            cited = [reader.resolve(i) or i for i in self.via.values(row.get(norm_field(self.via.name)))]
            found = []
            for item_id in cited:
                for kind, end in self.ends:
                    if (item := reader.item(kind, item_id)) is not None:
                        found += end.values(item.get(norm_field(end.name)))
        if self.names_items:
            found = [reader.resolve(v) or v for v in found]
        return list(dict.fromkeys(found))

    def shown(self, values: list[str]) -> str | bool | list[str] | None:
        """Its values as JSON gives them: a list where it may hold several, null when unset."""
        if self.via is not None or self.ends[0][1].several:
            return values
        if self.ends[0][1].kind == "flag":
            return values == ["true"]
        return values[0] if values else None


def _known(source: Source) -> str:
    return ", ".join(sorted((f.name for f in source.fields.values()), key=str.lower))


def path(reader: Reader, source: Source, text: str) -> Path:
    """The field `text` names in `source`, or one link away (`Targets.domain`); a QueryError naming those there are."""
    name = text.strip().strip("`")
    if not name:
        raise QueryError(f"an empty field name: {source.name} has {_known(source)}")
    if (own := source.fields.get(norm_field(name))) is not None and "." not in name:
        return Path(own.name, ((source.name, own),))
    head, dot, tail = name.partition(".")
    via = source.fields.get(norm_field(head))
    if via is None:
        raise QueryError(f"{source.name} has no field `{head}`: one of {_known(source)}")
    if not dot:
        raise QueryError(f"`{text}` names no field: one of {_known(source)}")
    if "." in tail:
        raise QueryError(f"`{name}` follows more than one link: `<Reference field>.<field>` is as far as a query goes")
    if via.kind not in REFS:
        refs = ", ".join(f.name for f in source.fields.values() if f.kind in REFS) or "none"
        raise QueryError(f"`{via.name}` cites nothing, so `{name}` has no meaning; {source.name}'s references: {refs}")
    kinds = [t for t in via.targets if t in reader.dep.etds or t in (RULE, DOMAIN)]
    cited = [reader.source(k) for k in kinds]
    ends = tuple((s.name, s.fields[norm_field(tail)]) for s in cited if norm_field(tail) in s.fields)
    if not ends:
        known = "; ".join(f"{s.name}: {_known(s)}" for s in cited)
        raise QueryError(f"what `{via.name}` cites has no field `{tail}` ({known})")
    return Path(f"{via.name}.{ends[0][1].name}", ends, via)


def _test(reader: Reader, source: Source, text: str) -> Callable[[dict[str, str | None]], bool]:
    """The test one `--where` asks of an item; a QueryError when it cannot be asked of this source."""
    try:
        cond = conditions.parse(text)
    except conditions.ConditionError as exc:
        raise QueryError(str(exc)) from None
    where = path(reader, source, cond.field)
    if cond.test in ("at least", "at most") and not where.ordered:
        raise QueryError(f"`{cond}`: what `{where.name}` reads has several orders, one per type it may cite")
    if where.names_items and cond.values:
        cond = conditions.Condition(cond.field, cond.test, tuple(_id(reader, source, where, v) for v in cond.values))
    if wrong := conditions.value_problems(cond, where.allowed):
        raise QueryError("; ".join(wrong))
    return lambda row: conditions.meets(cond, where.read(reader, row), where.allowed)


def _id(reader: Reader, source: Source, where: Path, value: str) -> str:
    """The full ID a condition's value names. One that names nothing is refused as a slip, unless an item cites it
    all the same (a dangling or another criterion's reference), which is worth finding."""
    if (full := reader.resolve(value)) is not None:
        return full
    if any(value in where.read(reader, row) for row in source.rows):
        return value
    raise QueryError(f"`{value}` names no artifact, rule or domain of this criterion, and no `{where.name}` cites it")


def query(
    dep: Deployment,
    corpus: Corpus,
    name: str,
    where: list[str] | None = None,
    select: list[str] | None = None,
    count_by: str | None = None,
    limit: int | None = None,
) -> dict:
    """The items of source `name` that meet every condition of `where`, as `spec/query.schema.json` describes them.

    `select` chooses the fields given for each item (default: its ID, its status and its title, or a gate's kind and
    source); `limit` gives only the first ones, `found` staying the number there are. `count_by` gives, instead of the
    items, how many have each value of a field; an item with several values counts once under each.
    """
    reader = Reader(dep, corpus)
    source = reader.named(name)
    tests = [_test(reader, source, text) for text in where or []]
    chosen = (
        [path(reader, source, f) for f in select]
        if select
        else [Path(source.fields[n].name, ((source.name, source.fields[n]),)) for n in source.shown]
    )
    by = path(reader, source, count_by) if count_by else None
    rows = [row for row in source.rows if all(test(row) for test in tests)]
    out: dict = {"source": source.name, "where": list(where or []), "found": len(rows)}
    if by is not None:
        counts: dict[str | None, int] = {}
        for row in rows:
            for value in by.read(reader, row) or [None]:
                counts[value] = counts.get(value, 0) + 1
        order = {v: i for i, v in enumerate(by.allowed)}
        ranked = sorted(counts, key=lambda v: (v is None, order.get(v or "", len(order)), v or ""))
        return {**out, "count_by": by.name, "counts": [{"value": v, "count": counts[v]} for v in ranked]}
    out["items"] = [{p.name: p.shown(p.read(reader, row)) for p in chosen} for row in rows[:limit]]
    return out


def render(answer: dict) -> str:
    """`query`'s answer as text: a line per item or per value, then how many were found; `(none)` when none was."""
    if "counts" in answer:
        lines = [f"{c['count']:>6}  {'(unset)' if c['value'] is None else c['value']}" for c in answer["counts"]]
    else:
        lines = ["  ".join(_text(v) for v in item.values()) for item in answer["items"]]
    if not answer["found"]:
        return "(none)"
    given = len(answer.get("items", ()))
    cut = f", the first {given} shown" if "items" in answer and given < answer["found"] else ""
    return "\n".join([*lines, f"{answer['found']} item(s){cut}"])


def _text(value: str | bool | list[str] | None) -> str:
    """One value as a line of text shows it, `-` when unset."""
    if isinstance(value, bool):
        return str(value).lower()
    return (", ".join(value) if isinstance(value, list) else value) or "-"
