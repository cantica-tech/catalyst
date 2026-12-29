"""What someone publishes, checked against the merge table in force (REQ-000149, FR-000640): a part that others decide,
changed by hand, becomes a proposal for them, and the rest lands.

The verbs ask the table before they write (`edit._ask`). A file changed by hand and journaled does not, so publishing
looks at what differs from the shared copy, whatever command its entries name. What it finds is the publisher's: an
admin's changes are never held back, nor is an entity they create. Where the table is off, nothing is looked at.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from catalyst import merge_table, parts
from catalyst.deployment import Deployment

PROPOSE = "propose-the-rest"  # the answer (`shared_merge`'s) that agrees to turn what others decide into proposals
TABLE = merge_table.MERGE.as_posix()
STATUS = parts.FIELD + "Status"
OWN_VERBS = ("RECON", "ANALYSIS")  # their `Status` moves by their own verbs, each with its own right
Versions = Mapping[str, tuple[str | None, str | None]]  # by path: a file's text in the shared copy, and here


@dataclass
class Finding:
    """One entity or rule document someone changed: the parts others decide (`waits_for`, their roles; none for a
    `Status`, which its workflow moves), and those they changed by a role that decides them (`decided`)."""

    path: str
    was_path: str
    entity: str
    kind: str
    was: str
    now: str
    waits_for: dict[str, tuple[str, ...]] = field(default_factory=dict)
    decided: dict[str, tuple[str, ...]] = field(default_factory=dict)
    free: tuple[str, ...] = ()  # no line covers it

    def waiting(self) -> str:
        """What waits, and for whom, as a message says it."""
        return "; ".join(
            f"{_shown(self, part)}, " + (f"decided by {' or '.join(roles)}" if roles else "moved by its workflow")
            for part, roles in self.waits_for.items()
        )


class NotDecidedError(Exception):
    """Changes to parts that others decide, whose author has not said yet that they become proposals."""

    def __init__(self, findings: list[Finding]):
        super().__init__(
            "nothing was published: others decide "
            + "; ".join(f"{f.entity} ({f.waiting()})" for f in findings)
            + ". `--propose` turns these changes into proposals for them and publishes the rest"
        )
        self.findings = findings


class RefusedError(Exception):
    """A change that is not the publisher's to make and that no proposal can hold."""


def _shown(found: Finding, part: str) -> str:
    from catalyst.edit import shown

    return "the rule document" if found.kind == merge_table.RULE else shown(part)


def _entity(text: str | None) -> str | None:
    """The ID an entity's text gives itself."""
    from catalyst.proposals import _field_of

    return _field_of(text, "ID") or None if text else None


def judge(
    dep: Deployment,
    held: Collection[str],
    versions: Versions,
    shared: Callable[[str], str | None],
    may_move: Callable[[str], bool],
    every: bool = False,
) -> list[Finding]:
    """What the lines in force say of each change in `versions`, for someone who holds the roles `held` and is no
    admin. `shared(path)` is the shared copy's text now: a part that reads the same there is no change of theirs.
    `may_move(entity)`: whether its `Status` was moved as one is, by someone who may. Only what a line covers is given back, or `every` change,
    a new entity's too."""
    from catalyst.edit import touched_parts
    from catalyst.merge_report import kind_of

    lines = merge_table.in_force(dep)
    if not lines:
        return []
    gone = {_entity(was): path for path, (was, now) in versions.items() if was is not None and now is None}
    out = []
    for path, (before, now) in sorted(versions.items()):
        kind = kind_of(dep, path)
        if now is None or kind is None or kind == merge_table.ACCESS:
            continue
        was_path, was = path, before
        if was is None and kind in dep.etds:  # renamed: the same entity under another name
            was_path = gone.get(_entity(now)) or path
            was = versions[was_path][0]
        if was is None and every:
            out.append(Finding(path, path, _entity(now) or path, kind, "", now, free=(parts.WHOLE,)))
        if was is None or was == now:
            continue
        there = shared(was_path)
        if kind in dep.etds:
            touched = touched_parts(dep, kind, was, now)
            if there is not None and there != was:
                differ = {parts.key(p) for p in touched_parts(dep, kind, there, now)}
                touched = [p for p in touched if parts.key(p) in differ]
        else:
            touched = [merge_table.REST] if there is None or there != now else []
        said = merge_table.rule_on(lines, held, kind, touched)
        found = Finding(path, was_path, _entity(now) or path, kind, was, now)
        found.waits_for, found.decided = {**said.written, **said.barred}, said.decided
        moved = [p for p in said.free if parts.key(p) == parts.key(STATUS)]
        if moved and kind not in OWN_VERBS and not may_move(found.entity):
            found.waits_for |= dict.fromkeys(moved, ())
        found.free = said.free
        if found.waits_for or found.decided or (every and touched):
            out.append(found)
    return out


def take_back(was: str, now: str, names: Collection[str]) -> str:
    """`now` with the parts `names` as `was` has them: one it changed put back, one it added taken out, one it removed
    put where it stood."""
    keys = {parts.key(n) for n in names}
    before, after = parts.entity(was), parts.entity(now)
    if parts.WHOLE in keys or parts.WHOLE in {p.name for p in (*before, *after)}:
        return was
    old = {parts.key(p.name): p for p in before}
    present = {parts.key(p.name) for p in after}
    out: list[parts.Part] = []
    for part in after:
        key = parts.key(part.name)
        if key not in keys:
            out.append(part)
        elif key in old:
            out.append(old[key])
    order = [p for p in before if not p.name.startswith(parts.AFTER)]
    for n, part in enumerate(order):
        if parts.key(part.name) not in keys or parts.key(part.name) in present:
            continue
        above, below = ({parts.key(p.name) for p in side} for side in (order[:n], order[n + 1 :]))
        at = next((i for i, p in enumerate(out) if parts.key(p.name) in below), len(out))
        if part.name.startswith(parts.FIELD):  # in the table, under the row it followed
            at = max((i for i, p in enumerate(out) if parts.key(p.name) in above), default=at - 1) + 1
        elif at == len(out) and out:
            out[-1] = parts.Part(out[-1].name, out[-1].text.rstrip("\n") + "\n\n")
        out.insert(at, part)
    if out and out[-1].name != after[-1].name:  # another part ends the file now
        out[-1] = parts.Part(out[-1].name, out[-1].text.rstrip("\n") + was[len(was.rstrip("\n")) :])
    return parts.join(out)


def text_of(data: bytes) -> str:
    """A file's text, its line endings as git keeps them."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


def read_text(path: Path) -> str | None:
    """The text of a file here, None without the file."""
    return text_of(path.read_bytes()) if path.is_file() else None


def settle(
    dep: Deployment, signer: dict, findings: list[Finding], answers: Mapping[str, str], command: str
) -> list[str]:
    """`offer` for what waits in `findings`, once `answers` say so (NotDecidedError before). The cases."""
    waiting = [f for f in findings if f.waits_for]
    if waiting and PROPOSE not in answers:
        raise NotDecidedError(waiting)
    return offer(dep, signer, waiting, command) if waiting else []


def look(
    dep: Deployment,
    signer: dict,
    versions: Versions,
    shared: Callable[[str], str | None],
    pushed: tuple[str | None, Iterable[dict], Callable[[str], bytes | None]] | None = None,
) -> list[Finding]:
    """`judge` for the signer of a push; refused when they changed what the table itself says, which only an admin
    does (RefusedError). A server gives what it was `pushed`: the criterion it serves, the new entries, and how to
    read a blob; here, all three are `dep`'s."""
    from catalyst import history, journal, permissions, provider

    if permissions.is_admin(signer):
        return []
    was, now = versions.get(TABLE, (None, None))
    if was != now and (merge_table.agreed(dep) is not None or '"in_force"' in f"{was}{now}"):
        raise RefusedError(
            f"nothing was published: {TABLE} changed, and {signer.get('name')} is no admin: what the merge table says "
            "is an admin's (`catalyst merge on`). Put it back as the shared copy has it"
        )
    if not merge_table.in_force(dep):
        return []
    name, entries, fetch = pushed or ((dep.pointer or {}).get("project_name"), None, None)
    if entries is None or fetch is None:
        entries, fetch = [e for _, e, _ in journal.read(dep) if e], history.git_blob(dep)
    entries = list(entries)
    moves = permissions.refusal(dep, signer, "status") is None
    held = provider.held_role_ids(signer, name)
    return judge(dep, held, versions, shared, lambda entity: _moved(entries, fetch, versions, entity, moves))


def _moved(
    entries: list[dict], fetch: Callable[[str], bytes | None], versions: Versions, entity: str, may: bool
) -> bool:
    """Whether the entity has its `Status` from what moves one: `status set`, run by someone who `may`, or a proposal
    accepted by someone who had the right to. The last of `entries` (oldest first) that changed it says so; a file
    changed by hand passed neither its workflow nor its guards."""
    from catalyst import journal
    from catalyst.proposals import _status_of

    def status(sha: str | None) -> str | None:
        data = fetch(sha) if sha else None
        return None if data is None else _status_of(text_of(data))

    path, now = next((p, now) for p, (_, now) in versions.items() if now is not None and _entity(now) == entity)
    for entry in reversed(entries):
        for f in entry.get("files") or []:
            if f.get("path") != journal.WC + path:
                continue
            before, after = status(f.get("before")), status(f.get("after"))
            if after is None or before == after:
                continue
            by_verb = may and entry.get("action") == "status-change"
            return after == _status_of(now or "") and (by_verb or bool(entry.get("proposal")))
    return False


def by_right(dep: Deployment, held: Collection[str], entry: dict, fetch: Callable[[str], bytes | None]) -> bool:
    """Whether the lines in force give someone who holds `held` the right to all the change a journal entry records:
    it then needs no command's grant (`decided_as`)."""
    from catalyst import journal

    versions = {}
    for f in entry.get("files") or []:
        path = str(f.get("path") or "")
        if path.startswith(journal.WC):
            old, new = (fetch(f[k]) if f.get(k) else b"" for k in ("before", "after"))
            if old is None or new is None:
                return False
            sides = (text_of(old) if f.get("before") else None, text_of(new) if f.get("after") else None)
            versions[path[len(journal.WC) :]] = sides
    found = judge(dep, held, versions, lambda path: versions.get(path, (None, None))[0], lambda _: False, every=True)
    return bool(found) and all(f.decided and not f.waits_for and not f.free for f in found)


def _put(
    dep: Deployment, found: Finding, old: tuple[Path, str], new: tuple[Path, str], command: str, why: str, actor: str
) -> None:
    """Replace a file's text, and its name, by another (`old`, `new`: path and text), with what follows from it: the
    back-references of what it cites, the indexes and the journal entry."""
    from catalyst import indexes, journal
    from catalyst.corpus import load_corpus
    from catalyst.proposals import _cite_back

    (here, was), (target, text) = old, new
    target.write_text(text, encoding="utf-8")
    if target != here:
        here.unlink()
    written: list[Path] = [target, here]
    if found.kind != merge_table.RULE:
        written += _cite_back(dep, found.entity, was, text)
    regenerated = [str(c.path) for c in indexes.regenerate(dep, load_corpus(dep))]
    journal.append(
        dep,
        journal.AppendRequest(
            command=command,
            action="update",
            artifact=found.entity,
            targets=[],
            intent=[why],
            files=[str(p) for p in dict.fromkeys(written)],
            actor=actor,
            allow_unchanged=True,
            derived=regenerated,
        ),
    )


def offer(dep: Deployment, signer: dict, findings: list[Finding], command: str) -> list[str]:
    """Turn what waits in `findings` into proposals: each file keeps, of its author's changes, what is theirs to make,
    and a proposal holds the text they wrote. Returns the cases."""
    from catalyst.corpus import load_corpus
    from catalyst.proposals import ProposalError, propose

    waiting = [f for f in findings if f.waits_for]
    if alone := [f for f in waiting if f.kind == merge_table.DOMAIN]:
        raise RefusedError(
            f"nothing was published: {', '.join(f.path for f in alone)} is decided by "
            f"{' or '.join(next(iter(alone[0].waits_for.values())))}, and a domain takes no proposal: ask them to "
            "change it, and put it back as the shared copy has it"
        )
    actor, cases = str(signer.get("git_username") or signer.get("name")), []
    for found in waiting:
        whole = found.kind == merge_table.RULE
        names = set(found.waits_for)
        if parts.TITLE in names:  # its file follows
            names |= {parts.FIELD + "Name", parts.FIELD + "Filename"}
        landing = found.was if whole else take_back(found.was, found.now, names)
        path = found.was_path if parts.TITLE in names else found.path
        target, here = dep.root / path, dep.root / found.path
        _put(dep, found, (here, found.now), (target, landing), command, f"Kept as a proposal: {found.waiting()}", actor)
        corpus = load_corpus(dep)
        entity = found.entity
        if whole:
            named = [r for r, defs in corpus.rules.items() if any(d.file == target for d in defs)]
            changed = {p.removeprefix(parts.RULE) for p in _rules_changed(found.was, found.now)}
            entity = next((r for r in named if r in changed), named[0] if named else "")
        try:
            res = propose(
                dep,
                corpus,
                entity,
                found.now,
                signer,
                intent=[f"Changed by hand, and decided by others: {found.waiting()}"],
                standing=True,
            )
        except ProposalError as exc:
            why = f"Put back: no proposal could hold it ({exc})"
            _put(dep, found, (target, landing), (here, found.now), command, why, actor)
            raise RefusedError(f"nothing was published: {found.path}: {exc}") from None
        cases.append(res.id)
    return cases


def _rules_changed(was: str, now: str) -> list[str]:
    """The names of the rules whose text differs between two versions of a rule document."""
    old, new = ({p.name: p.text for p in parts.rules(t) if p.name.startswith(parts.RULE)} for t in (was, now))
    return [n for n in {**old, **new} if old.get(n) != new.get(n)]
