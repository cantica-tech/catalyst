"""What both sides changed since they parted, merged part by part, and what is asked about it (phase 2 of ADR-000053,
FR-000626, FR-000628).

`part_merge` says which parts are contested; here each one becomes a question for the second author, before anything is
published: take the shared version, or dispute it, which opens a `RECON-` case holding both. Either way the first
version to land stands until a person decides. No answer is ever assumed (law L4).

The same for every way to share (FR-000627): a push through git (`criterion`), a pull from a server (`serve`) and a
server's landing (`serve_landing`) each give a `Meeting` the versions they met. Nothing here calls a remote."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from catalyst import merge_table, part_merge, parts
from catalyst.corpus import Corpus
from catalyst.deployment import Deployment

if TYPE_CHECKING:  # it reads the journal, which reads the store, which imports this module
    from catalyst.merge_record import Found

Versions = dict[str, tuple[str | None, str | None, str | None]]  # path -> its base, shared and incoming blobs
Changes = dict[str, tuple[str | None, str | None]]  # path -> its blob before and after
SHARED, DISPUTED = "shared", "disputed"  # the two answers
ID_ROW = re.compile(r"^\|\s*\*\*ID\*\*\s*\|\s*`?([^`|\s]+)", re.M)
_FOLLOW_TITLE = {parts.key(parts.FIELD + n) for n in ("Name", "Filename")}  # `catalyst rename` writes them with it


@dataclass(frozen=True)
class Question:
    """A contested part, asked of the person whose version has not landed."""

    path: str
    entity: str  # the entity's ID, or the document's path
    contested: part_merge.Contested

    @property
    def code(self) -> str:
        """What an answer names. It holds the two versions: once either changes, the question is another one, and an
        answer given to this one no longer counts."""
        c = self.contested
        said = "\0".join([self.path, c.part, c.why, *("-" if v is None else f"+{v}" for v in (c.shared, c.incoming))])
        return hashlib.sha256(said.encode("utf-8")).hexdigest()[:8]

    @property
    def title(self) -> str:
        """The part, and the entity it is in."""
        return f"{self.entity}, {self.contested}"

    def show(self, yours: str = "yours") -> str:
        """Both versions, whole."""
        return "\n".join(
            f"  {label}:\n"
            + "\n".join(f"    {line}".rstrip() for line in (text or "(removed)").strip("\n").split("\n"))
            for label, text in (("on the shared branch", self.contested.shared), (yours, self.contested.incoming))
        )


def plan(dep: Deployment, found: Found, read: Callable[[str], bytes]) -> dict[str, part_merge.Merged]:
    """The merge of each entity and rule document of `found` (its base, shared and incoming blobs, `read` by their
    name) that both sides still have. Any other file is left to its driver: an index, `IAM/`, one a side removed, one
    that is not text, one with a version `read` cannot find (LookupError)."""
    from catalyst.merge_report import kind_of

    out = {}
    for path, (base, shared, incoming) in found.items():
        kind = kind_of(dep, path)
        if shared is None or incoming is None or not (kind in dep.etds or kind in merge_table.OPEN):
            continue
        try:
            texts = [read(sha).decode("utf-8") if sha else "" for sha in (base, shared, incoming)]
        except (UnicodeDecodeError, LookupError):
            continue
        out[path] = part_merge.merge_file(dep, path, *texts)
    return out


def questions(planned: Mapping[str, part_merge.Merged]) -> list[Question]:
    """What to ask, file by file. A title both changed is one question: its `Name` and `Filename` follow it."""
    out = []
    for path, merged in sorted(planned.items()):
        row = ID_ROW.search(merged.text) if not path.startswith("rules/") else None
        titled = any(c.part == parts.TITLE for c in merged.contested)
        out += [
            Question(path, row.group(1) if row else path, c)
            for c in merged.contested
            if not (titled and parts.key(c.part) in _FOLLOW_TITLE)
        ]
    return out


def answered(asked: Iterable[Question], answers: Mapping[str, str], cases: Mapping[str, str]) -> dict:
    """The `contested` field of the merge's entry: for each file, each contested part with `shared`, or the case that
    disputes it (`cases`, by path)."""
    from catalyst import journal

    out: dict[str, dict[str, str]] = {}
    for q in asked:
        answer = cases[q.path] if answers[q.code] == DISPUTED else SHARED
        out.setdefault(journal.WC + q.path, {})[q.contested.part] = answer
    return {"contested": out} if out else {}


def dispute(
    dep: Deployment,
    corpus: Corpus,
    path: str,
    found: Found,
    disputed: list[Question],
    signer: dict,
    who: str = "",
    why: str = "who disputes the shared version",
) -> tuple[str, dict[str, str], bool]:
    """The case holding both versions of `path`: its ID, the files to write, and whether it is a new one. An open case
    about the same document takes the second version as a revision instead, once. `who` wrote that version (the
    signer, when not given), and `why` says how the two met."""
    from catalyst import proposals
    from catalyst.edit import _append_revision

    _, shared, incoming = found[path]
    who = who or str(signer.get("name") or signer.get("git_username"))
    named = ", ".join(str(q.contested) for q in disputed)
    case = proposals.open_conflict(dep, corpus, path)
    if case is not None:
        if str(incoming) in case.file.read_text(encoding="utf-8"):
            return case.id, {}, False
        text = _append_revision(
            case.file.read_text(encoding="utf-8"), who, f"Another version, disputed: {named}", incoming
        )
        return case.id, {case.file.relative_to(dep.root).as_posix(): text}, False
    fence = "~~~~~~"
    both = "\n\n".join(f"**{q.contested}**\n\n{fence}text\n{q.show(f'as {who} wrote it')}\n{fence}" for q in disputed)
    said = (
        f"`{path}` changed on the shared branch and in the work of {who}, {why}. In question: {named}. The shared "
        f"version stands until this case is decided; everything else in the file is merged.\n\n{both}"
    )
    versions = (str(shared), str(incoming))
    made = proposals.conflict_case(
        dep, corpus, path, versions, signer, who, said, waiting=f"as {who} wrote it", note="The version not landed"
    )
    if made is None:
        raise proposals.ProposalError(f"an open case names {path} already")
    return made[0], made[1], True


def follow_renames(
    ours: Changes, shared: Changes, found: Versions, read: Callable[[str], bytes]
) -> dict[str, set[str]]:
    """Make one file of each entity a side renamed (its file gone, another with its ID there) and the other changed:
    `found` gets it under the shared side's new name, else ours. Returns its other names, by that one."""

    def entity_id(sha: str) -> str | None:
        m = ID_ROW.search(read(sha).decode("utf-8", "replace"))
        return m.group(1) if m else None

    def renamed(side: Changes) -> dict[str, str]:
        gone = {p: before for p, (before, after) in side.items() if before and not after and p.endswith(".md")}
        out = {}
        for old, before in gone.items():
            number = "-".join(Path(old).name.split("-")[:2]) + "-"
            for new, (was, now) in side.items():
                beside = Path(new).parent == Path(old).parent and Path(new).name.startswith(number)
                if beside and was is None and now and entity_id(before) == entity_id(now) is not None:
                    out[old] = new
        return out

    mine, theirs = renamed(ours), renamed(shared)
    names = {}
    for old in {*mine, *theirs}:
        if old not in found:
            continue  # the other side left it alone
        here, there = mine.get(old, old), theirs.get(old, old)
        final = there if old in theirs else here
        before = found.pop(old)[0]
        found[final] = (before, shared[there][1], ours[here][1])
        names[final] = {old, here, there} - {final}
    return names


class UnansweredError(Exception):
    """Parts both sides changed, that the person whose version has not landed has not answered for. `what` says what
    was not done."""

    def __init__(self, questions: list[Question], what: str):
        super().__init__(
            f"{what}: both the shared copy and this work changed "
            + "; ".join(f"{q.title} ({q.path}) [{q.code}]" for q in questions)
            + ". The person whose work this is answers for each (law L4): `--take-shared <code>` keeps the shared "
            "version, `--dispute <code>` opens a RECON- case holding both, the shared one standing until it is decided"
        )
        self.questions = questions


class DisputeRefusedError(Exception):
    """A dispute whose case could not be written."""


@dataclass
class Meeting:
    """The files two sides changed (`found`; `other_names` of a renamed one), and what comes of them: each entity and
    rule document merged (`planned`), and what is `asked` about it."""

    dep: Deployment
    found: Versions
    other_names: dict[str, set[str]]
    read: Callable[[str], bytes]
    answers: Mapping[str, str] = field(default_factory=dict)
    planned: dict[str, part_merge.Merged] = field(init=False)
    asked: list[Question] = field(init=False)

    def __post_init__(self) -> None:
        self.planned = plan(self.dep, self.found, self.read)
        self.asked = questions(self.planned)

    @property
    def names(self) -> set[str]:
        """Every name a merged file has or had."""
        return {*self.planned, *(name for path in self.planned for name in self.other_names.get(path, ()))}

    @property
    def unanswered(self) -> list[Question]:
        """What is still to ask."""
        return [q for q in self.asked if q.code not in self.answers]

    @property
    def disputed(self) -> dict[str, list[Question]]:
        """What the answers dispute, by file."""
        out: dict[str, list[Question]] = {}
        for q in self.asked:
            if self.answers.get(q.code) == DISPUTED:
                out.setdefault(q.path, []).append(q)
        return out

    def content(self, path: str) -> bytes:
        """What the merged file `path` holds: the very bytes of a side when the merge is that side's text, so that its
        line endings are no change of ours."""
        text = self.planned[path].text
        for sha in self.found[path][1:]:
            data = self.read(sha) if sha else b""
            if data.replace(b"\r\n", b"\n") == text.encode("utf-8"):
                return data
        return text.encode("utf-8")

    def check(self, signer: dict) -> None:
        """Refuse a dispute whose case could not be written, while nothing has moved yet."""
        from catalyst.corpus import load_corpus
        from catalyst.edit import EditError
        from catalyst.ids import IdError
        from catalyst.proposals import ProposalError

        for path, asked in self.disputed.items():
            try:
                dispute(self.dep, load_corpus(self.dep), path, self.found, asked, signer)
            except (EditError, IdError, ProposalError, KeyError) as exc:
                raise DisputeRefusedError(f"no case can be opened for {path}: {exc}") from None

    def write(self, dep: Deployment, signer: dict, command: str) -> dict[str, str]:
        """Write in the criterion `dep` each merged file, under one name, and the case of each disputed one, journaled
        as `command`'s. Returns the cases' IDs by file."""
        from catalyst import journal
        from catalyst.corpus import load_corpus

        root = dep.root
        for path in self.planned:
            for name in self.other_names.get(path, ()):
                (root / name).unlink(missing_ok=True)
            (root / path).write_bytes(self.content(path))
        cases = {}
        for path, asked in self.disputed.items():
            case, files, new = dispute(dep, load_corpus(dep), path, self.found, asked, signer)
            cases[path] = case
            if not files:
                continue  # an open case holds this version already
            for name, text in files.items():
                (root / name).write_bytes(text.encode("utf-8"))
            journal.pin(root, {sha for sha in self.found[path] if sha})
            journal.append(
                dep,
                journal.AppendRequest(
                    command=command,
                    action="create" if new else "update",
                    artifact=case,
                    targets=[],
                    intent=[f"Dispute the shared version of {', '.join(q.title for q in asked)}"],
                    files=[str(root / name) for name in files],
                    actor=str(signer.get("git_username") or signer.get("name")),
                    allow_unchanged=True,
                ),
            )
        return cases

    def record(self, cases: Mapping[str, str]) -> dict:
        """The `contested` field of the merge's entry."""
        return answered(self.asked, self.answers, cases)
