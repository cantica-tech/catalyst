"""What both sides changed since they parted, merged part by part, and what is asked about it (phase 2 of ADR-000053,
FR-000626, FR-000628).

`part_merge` says which parts are contested; here each one becomes a question for the second author, before anything is
published: take the shared version, or dispute it, which opens a `RECON-` case holding both. Either way the first
version to land stands until a person decides. No answer is ever assumed (law L4). Nothing here writes a file or calls
a remote: a sharing driver does, with what these functions give it."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from catalyst import merge_table, part_merge, parts
from catalyst.corpus import Corpus
from catalyst.deployment import Deployment
from catalyst.merge_record import Found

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
    that is not text."""
    from catalyst.merge_report import kind_of

    out = {}
    for path, (base, shared, incoming) in found.items():
        kind = kind_of(dep, path)
        if shared is None or incoming is None or not (kind in dep.etds or kind in merge_table.OPEN):
            continue
        try:
            texts = [read(sha).decode("utf-8") if sha else "" for sha in (base, shared, incoming)]
        except UnicodeDecodeError:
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
    dep: Deployment, corpus: Corpus, path: str, found: Found, disputed: list[Question], signer: dict
) -> tuple[str, dict[str, str], bool]:
    """The case holding both versions of `path`: its ID, the files to write, and whether it is a new one. An open case
    about the same document takes the second version as a revision instead."""
    from catalyst import proposals
    from catalyst.edit import _append_revision

    _, shared, incoming = found[path]
    who = str(signer.get("name") or signer.get("git_username"))
    named = ", ".join(str(q.contested) for q in disputed)
    case = proposals.open_conflict(dep, corpus, path)
    if case is not None:
        text = _append_revision(
            case.file.read_text(encoding="utf-8"), who, f"Another version, disputed: {named}", incoming
        )
        return case.id, {case.file.relative_to(dep.root).as_posix(): text}, False
    fence = "~~~~~~"
    both = "\n\n".join(f"**{q.contested}**\n\n{fence}text\n{q.show(f'as {who} wrote it')}\n{fence}" for q in disputed)
    why = (
        f"`{path}` changed on the shared branch and in {who}'s work, who disputes the shared version of: {named}. The "
        f"shared version stands until this case is decided; everything else in the file landed.\n\n{both}"
    )
    versions = (str(shared), str(incoming))
    made = proposals.conflict_case(
        dep, corpus, path, versions, signer, who, why, waiting=f"as {who} wrote it", note="The version not landed"
    )
    if made is None:
        raise proposals.ProposalError(f"an open case names {path} already")
    return made[0], made[1], True
