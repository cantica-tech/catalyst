"""Work that is fine alone and wrong together (phase 2 of ADR-000053, FR-000630).

Two people's changes in different files never meet in a merge by part: one retires a rule, the other files a bug that
cites it. So the merged criterion is checked for the problems neither side had alone: those that are gone once either
side's changes are taken back. Both changes land; a `RECON-` case names them, and a person decides.

A problem is what `catalyst check` says of the chain, and one thing it says nothing of: new work that leads, through
what it is grounded on, to a rule the other side retired.

A side is given as an `Overlay`: the files that differ from the merged criterion when the other side's changes are
taken back. The same for a push through git (`criterion`), a push to a server (`serve`) and the shared branch a server
takes in (`serve_landing`)."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from catalyst.corpus import Corpus, load_corpus, ref_values
from catalyst.deployment import Deployment
from catalyst.validate import ERROR, WARNING, validate

Overlay = Mapping[str, bytes | None]  # path -> its content on that side; None: the side has no such file
LEADS = "leads-to-retired"  # the problem `validate` does not report
GENERATED = {"index-drift", "index-orphan", "derived"}  # what catalyst rewrites after a merge: nobody's work
UNSEEN = {"unverified"}  # what this machine cannot tell


@dataclass(frozen=True)
class Problem:
    """What is wrong with `entity` (an ID, or a file that holds none), and the other entities it is `about`."""

    level: str
    code: str
    entity: str
    about: tuple[str, ...]
    message: str

    def __str__(self) -> str:
        return f"{self.entity}: {self.message}"


@contextmanager
def _with(dep: Deployment, overlay: Overlay) -> Iterator[Deployment]:
    """The criterion with `overlay` over it, in a temporary folder; the criterion itself is only read."""
    if not overlay:
        yield dep
        return

    def link(src: str, dst: str) -> str:
        try:
            os.link(src, dst)
        except OSError:  # another volume, or one without links
            shutil.copyfile(src, dst)
        return dst

    with tempfile.TemporaryDirectory(prefix="catalyst-side-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "criterion"
        shutil.copytree(dep.root, root, ignore=shutil.ignore_patterns(".git"), copy_function=link)
        for path, data in overlay.items():
            target = root / path
            target.unlink(missing_ok=True)  # never written through: it may be a link to the criterion's own file
            if data is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        yield replace(dep, root=root)


@dataclass
class _State:
    """What is wrong in one version of the criterion, and what its entities are grounded on."""

    problems: set[Problem]
    retired: set[str]
    active: set[str]
    grounds: dict[str, set[str]]  # an entity -> what it is grounded on, directly
    files: dict[str, str]  # an entity or a rule -> its file

    def leads(self, entity: str) -> set[str]:
        """Every rule `entity` is grounded on, directly or through what it is grounded on."""
        seen, todo = set(), [entity]
        while todo:
            for up in self.grounds.get(todo.pop(), ()):
                if up not in seen:
                    seen.add(up)
                    todo.append(up)
        return seen

    def has(self, problem: Problem) -> bool:
        """Whether what was found in another version of the criterion is still so in this one."""
        if problem.code == LEADS:
            return problem.about[0] in self.retired & self.leads(problem.entity)
        return any((p.code, p.entity, p.about) == (problem.code, problem.entity, problem.about) for p in self.problems)


def read_state(dep: Deployment) -> _State:
    """What is wrong in the criterion `dep`, read from its files."""
    from catalyst.check import ENTITY_IN_TEXT

    corpus = load_corpus(dep)
    files = {i: d[0].file.relative_to(dep.root).as_posix() for i, d in corpus.artifacts.items()}
    held = {path: i for i, path in files.items()}
    files |= {i: d[0].file.relative_to(dep.root).as_posix() for i, d in corpus.rules.items() if not d[0].inherited}
    problems = set()
    for f in validate(dep, corpus):
        if f.code in GENERATED | UNSEEN:
            continue
        path = f.where.removeprefix(".criterion/").split(".md:")[0]
        path = path if path.endswith(".md") else path + ".md"
        named = [corpus.rule_id(m.group(0)) or m.group(0) for m in ENTITY_IN_TEXT.finditer(f.message)]
        known = [i for i in dict.fromkeys(named) if i in files]
        entity = held.get(path) or (known[0] if known else path)
        problems.add(Problem(f.level, f.code, entity, tuple(i for i in known if i != entity), f.message))
    return _State(
        problems,
        {i for i, d in corpus.rules.items() if d[0].retired},
        {i for i, d in corpus.rules.items() if not d[0].retired},
        _grounds(dep, corpus),
        files,
    )


def _grounds(dep: Deployment, corpus: Corpus) -> dict[str, set[str]]:
    out = {}
    for i, (art, *_) in corpus.artifacts.items():
        etd = dep.etds.get(art.prefix)
        if etd is not None and etd.grounding_field:
            out[i] = {corpus.rule_id(v) or v for v in ref_values(art.get(etd.grounding_field) or "")}
    return out


def _says_nothing(overlay: Overlay) -> bool:
    """Whether a side changed nothing the chain is made of."""
    return not any(p.endswith(".md") for p in overlay)


@dataclass
class Combination:
    """Two sides' work merged in the criterion `dep`: `theirs` alone, without this side's changes, and `ours` alone,
    without the changes of the others. The cases are written in `today`, when `dep` is an earlier version of it."""

    dep: Deployment
    theirs: Overlay
    ours: Overlay
    today: Deployment | None = None
    problems: list[Problem] = field(init=False)
    _files: dict[str, str] = field(init=False, default_factory=dict)
    _kept: dict[Problem, tuple[tuple[str, str], tuple[str, str]]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self.problems = [] if _says_nothing(self.theirs) or _says_nothing(self.ours) else self._found()

    def _found(self) -> list[Problem]:
        merged = read_state(self.dep)
        self._files = merged.files
        if not merged.problems and not merged.retired:
            return []
        with _with(self.dep, self.theirs) as alone:
            theirs = read_state(alone)
        with _with(self.dep, self.ours) as alone:
            ours = read_state(alone)
        found = merged.problems - theirs.problems - ours.problems
        cited = {(p.entity, i) for p in found for i in p.about}
        for rule in sorted(merged.retired):
            if (rule in theirs.active) == (rule in ours.active):
                continue  # neither side's doing, or both sides'
            retired_by = ours if rule in theirs.active else theirs
            # what leads to it, and did not for the side that retired it: the other side's work
            new = {e for e in merged.grounds if rule in merged.leads(e) and rule not in retired_by.leads(e)}
            for entity in sorted(new):
                above = merged.leads(entity) & new
                if (entity, rule) in cited or above:
                    continue  # said already, of this entity or of the new one it is grounded on
                said = f"is new work that leads to rule `{rule}`, retired meanwhile"
                found.add(Problem(WARNING, LEADS, entity, (rule,), said))
        return sorted(found, key=lambda p: (p.level != ERROR, p.entity, p.code, p.message))

    def _version(self, side: Overlay, path: str) -> str:
        """The object id of a file on one side, as git stores it and the journal records it: a checkout on Windows
        holds other line endings."""
        from catalyst import journal, serve

        if path in side:
            return serve.blob_sha(side[path] or b"")
        return journal.current_hashes(self.dep.root, [path])[path] or serve.blob_sha(b"")

    def _sides(self, problem: Problem) -> tuple[tuple[str, str], tuple[str, str]]:
        """The file each side brought to the problem, with its version there: the others', then ours."""
        paths = [self._files.get(i, i) for i in (problem.entity, *problem.about)]
        # a file the merge without us lacks, or holds otherwise, is one we changed
        us = next((p for p in paths if p in self.theirs), paths[0])
        them = next((p for p in paths if p in self.ours and p != us), next((p for p in paths if p != us), us))
        return (them, self._version(self.theirs, them)), (us, self._version(self.ours, us))

    def keep_versions(self, problem: Problem) -> None:
        """Read now what a case for the problem will name: `dep` is a temporary folder."""
        self._kept[problem] = self._sides(problem)

    def open_cases(
        self, signer: dict, who: str, write: Callable[[str, dict[str, str]], None], held: bool = True
    ) -> list:
        """Open a case for each problem: `write` keeps its files, given its ID. Each problem as `share push` prints it,
        `case` None when none could be opened, which never undoes the merge. An error is left out when the check that
        follows refuses the work for it (`held`)."""
        from catalyst import proposals, serve
        from catalyst.edit import EditError
        from catalyst.ids import IdError

        out = []
        for problem in self.problems:
            if held and problem.level == ERROR:
                continue
            told: dict = {"problem": str(problem), "entities": [problem.entity, *problem.about], "case": None}
            try:
                told["case"], files = self.case(load_corpus(self.today or self.dep), problem, signer, who)
                if files:
                    write(told["case"], files)
            except (proposals.ProposalError, EditError, IdError, serve.ServeError, KeyError, OSError) as exc:
                told.update(case=None, why=f"no case could be opened: {exc}")
            out.append(told)
        return out

    def case(self, corpus: Corpus, problem: Problem, signer: dict, who: str) -> tuple[str, dict[str, str]]:
        """The case that names both changes: its ID and the files to write; none to write when an open one names the
        same entities already. `who` did our side's work."""
        from catalyst import gates, journal, proposals

        home = self.today or self.dep
        named = " and ".join([problem.entity, *problem.about])
        case = proposals.open_about(corpus, named)
        if case is not None:
            return case.id, {}
        (there, theirs), (here, ours) = self._kept.get(problem) or self._sides(problem)
        shas = theirs, ours
        others = ", ".join(gates.authors(home, journal.WC + there, shas[0])) or "the shared branch"
        why = (
            f"Two changes landed that are each fine alone and wrong together: `{there}`, by {others}, and `{here}`, by "
            f"{who}. {problem.entity} {problem.message}.\n\nNeither side had this alone. Both changes stand; decide "
            "which one follows the other."
        )
        return proposals.new_case(
            home,
            corpus,
            f"{named} are wrong together",
            {
                "Entity": ", ".join(f"`{i}`" for i in (problem.entity, *problem.about)),
                "Trigger": f"`{proposals.CONFLICT}`",
                "Proposer": who,
                "Baseline": f"`{shas[0]}` — `{there}`, by {others}",
                "Proposed": f"`{shas[1]}` — `{here}`, by {who}",
            },
            why,
            f"| 1 | {who} | {journal.now()} | `{shas[1]}` | The change that met it |",
            signer,
        )
