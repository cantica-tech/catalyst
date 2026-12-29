"""Proposals (owner decision P; design `docs/design/26`): a change offered
for review before it lands. A proposal is a reconciliation case
(`Trigger: proposal`) naming its entity, the entity's file as it was when
the proposal was made (its base, a blob) and the proposed content, kept
beside the case as `reconciliations/<RECON-id>.proposed`. `catalyst
propose` opens it; `catalyst reconcile … accept` writes the proposed
content to the entity, merged part by part with what others changed there
since (`part_merge`); it is refused when a part the proposal changes has
changed too, and for the proposed version's own author (law L4).
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Collection
from pathlib import Path

from catalyst import journal
from catalyst.corpus import Artifact, Corpus
from catalyst.deployment import Deployment
from catalyst.merge_table import Ruling

TRIGGER = "proposal"
CONFLICT = "merge-conflict"  # a case opened for a landing the shared branch conflicts with
SUFFIX = ".proposed"
RECONCILIATION = "RECON"
OPEN = ("Open", "Under Review")
BLOB = re.compile(r"\b[0-9a-f]{40}\b")


class ProposalError(Exception):
    pass


def _clean(value: str | None) -> str:
    return (value or "").strip().strip("`").strip()


def is_proposal(art: Artifact) -> bool:
    return art.prefix == RECONCILIATION and _clean(art.get("Trigger")) == TRIGGER


def is_open(art: Artifact) -> bool:
    return _clean(art.get("Status")) in OPEN


def proposed_path(dep: Deployment, case_id: str) -> Path:
    folder = dep.folder(dep.etds[RECONCILIATION])
    if folder is None:
        raise ProposalError("this deployment has no reconciliations folder")
    return folder / f"{case_id}{SUFFIX}"


def case_file(case_id: str, title: str) -> str:
    """A case's file name. It ends with its signer's `userid`: the title is catalyst's, and two people who each propose
    a change to one entity before either's lands take the same number."""
    from catalyst.edit import slug

    _, number, userid = case_id.split("-", 2)
    return f"{RECONCILIATION}-{number}-{slug(title)}-{userid.lower()}.md"


def _blob_in(value: str | None) -> str | None:
    m = BLOB.search(value or "")
    return m.group(0) if m else None


def info(dep: Deployment, corpus: Corpus, art: Artifact) -> dict:
    """What a proposal case records: its entity, the entity's file, the base and
    the proposed blob, the proposed file, and who wrote the proposed version."""
    entity = _clean(art.get("Entity"))
    target = _target_file(corpus, entity)
    proposed = proposed_path(dep, art.id)
    rel = proposed.relative_to(dep.root).as_posix()
    blob = _blob_in(art.get("Proposed"))
    from catalyst import gates

    return {
        "case": art.id,
        "entity": entity,
        "path": target.relative_to(dep.root).as_posix() if target else None,
        "base": _blob_in(art.get("Baseline")),
        "proposed": blob,
        "file": rel,
        "author": gates.author(dep, journal.WC + rel, blob) if blob else None,
        "status": _clean(art.get("Status")),
    }


def ruling(dep: Deployment, corpus: Corpus, art: Artifact, held: Collection[str], edited: str | None = None) -> Ruling:
    """What the merge table in force says, for someone who holds the roles `held`, of the parts a proposal changes,
    and of those `edited`, content to land in its place, does."""
    from catalyst import history, merge_table

    lines = merge_table.in_force(dep)
    p = info(dep, corpus, art)
    if not lines or p["path"] is None:
        return merge_table.rule_on([], held, "", [])
    base = history.git_blob(dep)(p["base"]) if p["base"] else None
    was = (dep.root / p["path"]).read_text(encoding="utf-8") if base is None else base.decode("utf-8", "replace")
    offered = dep.root / p["file"]
    texts = [offered.read_text(encoding="utf-8")] if offered.is_file() else []
    texts += [edited] if edited is not None else []
    found = corpus.artifacts.get(p["entity"])
    return rule_on_texts(dep, held, found[0].prefix if found else None, was, texts)


def rule_on_texts(dep: Deployment, held: Collection[str], prefix: str | None, was: str, texts: list[str]) -> Ruling:
    """What the merge table in force says of the changes from `was` to each of `texts`, for an entity of type
    `prefix`; None for a rule, whose document is decided whole."""
    from catalyst import merge_table
    from catalyst.edit import touched_parts

    lines = merge_table.in_force(dep)
    if prefix is None:
        return merge_table.rule_on(lines, held, merge_table.RULE, [merge_table.REST])
    touched = [part for text in texts for part in touched_parts(dep, prefix, was, text)]
    return merge_table.rule_on(lines, held, prefix, list(dict.fromkeys(touched)))


def decided_by(dep: Deployment, corpus: Corpus, art: Artifact) -> dict[str, list[str]]:
    """The roles that decide each part a proposal changes, where the merge table is on and covers it."""
    from catalyst.edit import shown

    return {shown(part): list(roles) for part, roles in ruling(dep, corpus, art, ()).covered().items()}


def _target_file(corpus: Corpus, entity: str) -> Path | None:
    if entity in corpus.artifacts:
        return corpus.artifacts[entity][0].file
    if entity in corpus.rules:
        return corpus.rules[entity][0].file
    return None


def _hash(dep: Deployment, path: Path) -> str:
    return journal.git(dep.root, "hash-object", "--", path.relative_to(dep.root).as_posix())


def _signer_label(dep: Deployment, signer: dict) -> tuple[str, str]:
    from catalyst.edit import reconciliation_level

    level, role = reconciliation_level(dep, signer)
    return f"{signer.get('name')} ({role or 'no role'})", level


def case_text(
    dep: Deployment, case_id: str, title: str, filename: str, fields: dict[str, str], description: str, revision: str
) -> str:
    """A new, open case from the latest template: its fields, its description and its first revision's row."""
    from catalyst.edit import latest_template, set_field, set_or_add_field, slug

    text = latest_template(dep, dep.etds[RECONCILIATION]).read_text(encoding="utf-8")
    text = re.sub(r"^#\s+.*$", lambda _m: f"# `{case_id}` — {title}", text, count=1, flags=re.M)
    text = set_field(text, "ID", f"`{case_id}`")
    for name, value in {
        "Name": f"`{slug(title)}`",
        "Filename": f"`{filename}`",
        "Workflow": "",
        "Status": "Open",
        "Opened": datetime.date.today().isoformat(),
        "Resolved": "",
        "Resolver": "",
        **fields,
    }.items():
        text = set_or_add_field(text, name, value)
    text = _section(text, "Description", description)
    return re.sub(r"^\|\s*1\s*\|\s*\{\{proposer\}\}.*$", lambda _m: revision, text, count=1, flags=re.M)


def _entity_of(dep: Deployment, corpus: Corpus, rel: str) -> str:
    """What a case for the criterion file `rel` names: the entity it holds, else the file."""
    return next((a.id for defs in corpus.artifacts.values() for a in defs if a.file == dep.root / rel), rel)


def open_conflict(dep: Deployment, corpus: Corpus, rel: str) -> Artifact | None:
    """The open case for a merge conflict that names the criterion file `rel`."""
    entity = _entity_of(dep, corpus, rel)
    for art in corpus.by_prefix.get(RECONCILIATION, []):
        if is_open(art) and _clean(art.get("Trigger")) == CONFLICT and _clean(art.get("Entity")) == entity:
            return art
    return None


def conflict_case(
    dep: Deployment,
    corpus: Corpus,
    rel: str,
    versions: tuple[str, str],
    signer: dict,
    proposer: str,
    why: str,
    waiting: str = "as accepted by the server",
    note: str = "The version waiting to land",
) -> tuple[str, dict[str, str]] | None:
    """An open case for the criterion file `rel`, changed on the shared branch and in work that has not landed
    (`versions`, their blobs; `waiting` and `note` say whose the second is): its ID and the files to write (the case,
    its index), nothing written here. None when an open case for a merge conflict already names it."""
    if open_conflict(dep, corpus, rel) is not None:
        return None
    entity = _entity_of(dep, corpus, rel)
    fields = {
        "Entity": f"`{entity}`",
        "Trigger": f"`{CONFLICT}`",
        "Proposer": proposer,
        "Baseline": f"`{versions[0]}` — `{rel}` on the shared branch",
        "Proposed": f"`{versions[1]}` — `{rel}` {waiting}",
    }
    row = f"| 1 | {proposer} | {journal.now()} | `{versions[1]}` | {note} |"
    return new_case(dep, corpus, f"Two versions of {entity} to settle", fields, why, row, signer)


def open_about(corpus: Corpus, named: str) -> Artifact | None:
    """The open case for two changes that are wrong together, about the entities `named` (`A and B`)."""
    for art in corpus.by_prefix.get(RECONCILIATION, []):
        about = " and ".join(re.findall(r"`([^`]+)`", art.get("Entity") or ""))
        if is_open(art) and _clean(art.get("Trigger")) == CONFLICT and about == named:
            return art
    return None


def new_case(
    dep: Deployment, corpus: Corpus, title: str, fields: dict[str, str], why: str, row: str, signer: dict
) -> tuple[str, dict[str, str]]:
    """An open case signed by `signer`: its ID and the files to write (the case, its index), nothing written here."""
    from catalyst import indexes
    from catalyst.ids import next_entity_id

    etd = dep.etds[RECONCILIATION]
    folder = dep.folder(etd)
    if folder is None:
        raise ProposalError("this deployment has no reconciliations folder")
    cases = corpus.by_prefix.get(RECONCILIATION, [])
    case_id = next_entity_id(dep, corpus, RECONCILIATION, signer)
    path = folder / case_file(case_id, title)
    fields = {**fields, "Signed-off-by": str(signer.get("name"))}
    text = case_text(dep, case_id, title, path.name, fields, why, row)
    index = folder / f"{folder.name}.md"
    listed = Artifact(case_id, RECONCILIATION, path, title, {"Status": "Open", **fields})
    old = index.read_text(encoding="utf-8") if index.is_file() else ""
    rows = indexes.render(old, etd.plural_name, [*cases, listed], etd)
    return case_id, {path.relative_to(dep.root).as_posix(): text, index.relative_to(dep.root).as_posix(): rows}


def propose(
    dep: Deployment,
    corpus: Corpus,
    item_id: str,
    content: str,
    signer: dict,
    title: str | None = None,
    intent: list[str] | None = None,
    tier: str | None = None,
    standing: bool = False,
):
    """Open a proposal: a case naming the entity and the base, the proposed
    content beside it; one journal entry, the entity's own file untouched.
    `standing`: the merge table gives the signer the right to propose this
    change, whatever their reconciliation level (REQ-000149)."""
    from catalyst import views
    from catalyst.edit import Result, _finish
    from catalyst.ids import next_entity_id

    found = views.resolve(corpus, item_id)
    if found is None:
        raise ProposalError(f"no artifact or rule '{item_id}' in this deployment")
    if found in corpus.artifacts and corpus.artifacts[found][0].prefix == RECONCILIATION:
        raise ProposalError(f"{found} is a reconciliation case: a case is decided, never proposed")
    target = _target_file(corpus, found)
    if target is None:
        raise ProposalError(f"no file holds {found} in this deployment")
    if not target.is_relative_to(dep.root):
        raise ProposalError(
            f"{found} is inherited from the workspace criterion, read-only here: propose the change there "
            "(`catalyst --project <its root> propose …`)"
        )
    if target.read_text(encoding="utf-8") == content:
        raise ProposalError(f"{found} already has this content: nothing to propose")
    label, level = _signer_label(dep, signer)
    if level == "none" and not standing:
        raise ProposalError(
            f"{signer.get('name')} has no reconciliation rights (no role grants `propose` or `full`): "
            "a proposal is a reconciliation case"
        )
    rel = target.relative_to(dep.root).as_posix()
    base = _hash(dep, target)
    etd = dep.etds[RECONCILIATION]
    case_id = next_entity_id(dep, corpus, RECONCILIATION, signer, reserve=True)
    what = title or f"Proposed change to {found}"
    folder = dep.folder(etd)
    if folder is None:
        raise ProposalError("this deployment has no reconciliations folder")
    path = folder / case_file(case_id, what)
    proposed = proposed_path(dep, case_id)
    proposed.write_text(content, encoding="utf-8")
    blob = _hash(dep, proposed)
    stamp = journal.now()
    who = str(signer.get("name"))
    why = "; ".join(intent or []) or what
    text = case_text(
        dep,
        case_id,
        what,
        path.name,
        {
            "Entity": f"`{found}`",
            "Trigger": f"`{TRIGGER}`",
            "Proposer": label,
            "Baseline": f"`{base}` — `{rel}` when the proposal was made",
            "Proposed": f"`{blob}` — `{proposed.relative_to(dep.root).as_posix()}`",
            "Signed-off-by": who,
        },
        f"{why}\n\nThe proposed content of `{rel}` is `{proposed.name}`, beside this case.",
        f"| 1 | {who} | {stamp} | `{blob}` | Initial proposal |",
    )
    path.write_text(text, encoding="utf-8")
    _finish(
        dep,
        "catalyst propose",
        "create",
        case_id,
        [found],
        intent or [f"Propose a change to {found}"],
        [path, proposed],
        str(signer.get("git_username") or who),
        tier,
    )
    return Result(case_id, path, [path, proposed])


def _section(text: str, heading: str, body: str) -> str:
    """Replace a `## heading` section's body (the template's guidance) with `body`."""
    lines = text.split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip() == f"## {heading}"), None)
    if start is None:
        return text + f"\n## {heading}\n\n{body}\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join([*lines[: start + 1], "", body, "", *lines[end:]])


def revise(dep: Deployment, corpus: Corpus, art: Artifact, content: str) -> tuple[str, Path, str]:
    """A new proposed content (`reconcile <case> propose --from <file>`),
    against the entity as it is now: the proposed file rewritten; returns its
    blob, its path and the new base (the entity's file now). The caller sets
    `Proposed` and `Baseline`, adds the revision row and journals both files."""
    if not is_open(art):
        raise ProposalError(f"{art.id} is {_clean(art.get('Status'))}: a decided proposal is not revised")
    target = _target_file(corpus, _clean(art.get("Entity")))
    if target is None:
        raise ProposalError(
            f"{art.id} proposes a change to {_clean(art.get('Entity'))}, which is not in this deployment"
        )
    proposed = proposed_path(dep, art.id)
    if proposed.is_file() and proposed.read_text(encoding="utf-8") == content:
        raise ProposalError(f"{art.id} already proposes this content")
    proposed.write_text(content, encoding="utf-8")
    return _hash(dep, proposed), proposed, _hash(dep, target)


def _merged(dep: Deployment, p: dict, shared: str, content: str) -> str:
    """`content`, written against the proposal's base, with what others changed in the entity's file since (`shared`,
    its text now). Refused when both changed one part: choosing is a person's (law L4)."""
    from catalyst import history, part_merge

    base = history.git_blob(dep)(p["base"]) if p["base"] else None
    if base is None:
        what = "changed"
        why = "the version it was proposed against is not in this criterion's git, so the two cannot be compared"
    else:
        merged = part_merge.merge_file(dep, p["path"], base.decode("utf-8", "replace"), shared, content)
        if not merged.contested:
            return merged.text
        what = f"changed in {', '.join(map(str, merged.contested))}"
        why = "the proposal changes that too"
    raise ProposalError(
        f"{p['entity']} {what} since {p['case']} was proposed, and {why}: revise the proposal against the current "
        f"text (`reconcile {p['case']} propose --from <file>`)"
    )


def apply(
    dep: Deployment, corpus: Corpus, art: Artifact, signer: dict, edited: str | None
) -> tuple[Path, list[Path], dict]:
    """Write an accepted proposal to its entity (or the acceptor's edited
    content), keeping what others changed in other parts since: refused when a
    part it changes has changed too, for the proposed version's own author,
    and for a move into a gated state the version that would land lacks the
    approvals of. A new title moves the file, and a reference added or
    dropped is added to or dropped from what it cites, as `rename`, `link`
    and `unlink` do. Returns the entity's file, every file written or moved,
    and the fields its journal entry adds: `authors` when the version is
    merged from two."""
    from catalyst import gates
    from catalyst.edit import recompute_derived

    p = info(dep, corpus, art)
    if p["path"] is None:
        raise ProposalError(f"{art.id} proposes a change to {p['entity']}, which is not in this deployment")
    target = dep.root / p["path"]
    proposed = dep.root / p["file"]
    if not proposed.is_file():
        raise ProposalError(f"{art.id}: its proposed content {p['file']} is missing")
    offered = proposed.read_text(encoding="utf-8")
    content = offered if edited is None else edited
    current = _hash(dep, target)
    moved = current != p["base"]
    was = target.read_text(encoding="utf-8")
    if moved:
        content = _merged(dep, p, was, content)
    from catalyst import joshi

    alone = joshi.assent(dep, signer)  # law L4's single-user exception (fw-IDENTITY-000016)
    if edited is None:
        if gates._same(signer, p["author"]) and not alone:
            raise ProposalError(
                f"{signer.get('name')} wrote this proposal's version of {p['entity']}: an author never accepts "
                "their own proposal"
            )
        _check_gated_move(dep, corpus, p, content, merged=content != offered)
    before = gates.authors(dep, journal.WC + p["path"], current) if moved else []
    old, target = target, _renamed(p["entity"], target, was, content)
    target.write_text(content, encoding="utf-8")
    if target != old:
        old.unlink()
    recompute_derived(dep, p["entity"], target)
    written = [*dict.fromkeys((target, old)), *_cite_back(dep, p["entity"], was, content)]
    rel = journal.WC + target.relative_to(dep.root).as_posix()
    extra: dict = {"proposal": art.id}
    if alone and gates._same(signer, p["author"]):
        extra[joshi.ASSENT] = True
    writer = p["author"] if edited is None else str(signer.get("git_username") or signer.get("name"))
    if edited is None and writer:
        extra["proposed_by"] = writer  # the version's author, for the gates: not the acceptor
    if moved and _hash(dep, target) not in (current, p["proposed"]):
        extra["authors"] = {rel: list(dict.fromkeys(n for n in (writer, *before) if n))}  # none of them approves it
    return target, written, extra


def _renamed(entity: str, target: Path, was: str, content: str) -> Path:
    """The entity's file once `content` lands: where the change renames it, as `rename` would, the file its new
    `Filename` names; else the one it has. Refused when that file exists."""
    name = _field_of(content, "Filename")
    ours = re.fullmatch(rf"{re.escape('-'.join(entity.split('-')[:2]))}-[a-z0-9-]+\.md", name)
    if not ours or name in (target.name, _field_of(was, "Filename")):
        return target
    path = target.parent / name
    if path.exists():
        raise ProposalError(f"{path} already exists: revise the proposal's title")
    return path


def _cite_back(dep: Deployment, entity: str, was: str, content: str) -> list[Path]:
    """Add the entity to what its references now cite, and drop it from what they no longer do; the files changed."""
    from catalyst.corpus import load_corpus, ref_values
    from catalyst.edit import REF_KINDS, _add_backrefs, _drop_backrefs

    found = load_corpus(dep).artifacts.get(entity)
    out: list[Path] = []
    for fd in dep.etds[found[0].prefix].fields if found else ():
        if fd.kind not in REF_KINDS or not fd.backref:
            continue
        old, new = (ref_values(_field_of(text, fd.name)) for text in (was, content))
        corpus = load_corpus(dep)
        out += _add_backrefs(dep, corpus, fd, entity, [i for i in new if i not in old and i in corpus.artifacts])
        out += _drop_backrefs(dep, load_corpus(dep), fd, entity, [i for i in old if i not in new])
    return out


def _status_of(content: str) -> str:
    return _field_of(content, "Status")


def _field_of(content: str, name: str) -> str:
    """The value of the field `name` in an entity's text, without the backticks around it; "" without the field."""
    from catalyst.corpus import FIELD_ROW_RE, norm_field

    for line in content.splitlines():
        m = FIELD_ROW_RE.match(line)
        if m and norm_field(m.group(1)) == norm_field(name):
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            return (cells[1] if len(cells) > 1 else "").strip("`")
    return ""


def _check_gated_move(dep: Deployment, corpus: Corpus, p: dict, content: str, merged: bool) -> None:
    """A proposal that moves its entity into a gated state needs that gate's
    approvals of the version that would land, its author not counting. A
    `merged` one differs from the version proposed: nobody approved it yet."""
    from catalyst import gates

    if p["entity"] not in corpus.artifacts:
        return
    art = corpus.artifacts[p["entity"]][0]
    then, now = _status_of(content), _clean(art.get("Status"))
    if not then or then == now:
        return
    try:
        entering = gates.entering(dep, corpus, art.prefix, then, art)
    except gates.GateError as exc:
        raise ProposalError(str(exc)) from None
    short = []
    blob = "" if merged else p["proposed"]
    for g in entering:
        _, missing = gates.counted(
            dep, corpus, g, p["entity"], current=(journal.WC + p["path"], blob), wrote=p["author"]
        )
        if missing:
            short.append(f"gate {g.id} lacks {missing} of {g.approvals} approval(s) from {g.role}")
    if short:
        if merged:
            raise ProposalError(
                f"{p['case']} moves {p['entity']} to {then}, and {p['entity']} changed elsewhere since: approvals of "
                f"the proposed version do not count for the two together ({'; '.join(short)}). Revise the proposal "
                f"against the current text (`reconcile {p['case']} propose --from <file>`), then have it approved"
            )
        raise ProposalError(
            f"{p['case']} moves {p['entity']} to {then}: {'; '.join(short)} for the proposed version "
            f"(`catalyst approve {p['case']} --gate <gate>`)"
        )


def problems(dep: Deployment, corpus: Corpus) -> list[str]:
    """What is wrong with the open proposals (`check` reports each as an error)."""
    out = []
    for art in corpus.by_prefix.get(RECONCILIATION, []):
        if not is_proposal(art) or not is_open(art):
            continue
        p = info(dep, corpus, art)
        if p["path"] is None:
            out.append(
                f"{art.id}: proposes a change to {p['entity'] or '(no Entity)'}, which is not in this deployment"
            )
        if not p["base"]:
            out.append(f"{art.id}: its `Baseline` names no blob")
        proposed = dep.root / p["file"]
        if not proposed.is_file():
            out.append(f"{art.id}: its proposed content {p['file']} is missing")
        elif _hash(dep, proposed) != p["proposed"]:
            out.append(f"{art.id}: {p['file']} is not the version its `Proposed` names (changed outside catalyst)")
    return out
