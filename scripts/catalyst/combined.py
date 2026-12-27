"""Pull requests that landed side by side, and are wrong only together (phase 2 of ADR-000053, FR-000630).

A push looks for work that is fine alone and wrong together (`combination`), but only against what is published. Two
pull requests open at the same time were each checked without the other, and the host merges them one after the other.
So every merge on the shared branch whose two sides moved apart is looked at once it landed: as it was merged, and
without either side's changes.

What is still wrong today and named by no case yet is told to whoever syncs. Whoever landed second opens the case with
their next push, and anyone may with `catalyst criterion combined --open`. A squashed or rebased pull request leaves no
merge to look at."""

from __future__ import annotations

import io
import re
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from catalyst import criterion as cr, lock
from catalyst.combination import Combination, Problem, read_state
from catalyst.corpus import Corpus, load_corpus
from catalyst.deployment import Deployment

MOST = 10  # the merges looked at in one go, the latest first: each takes seconds on a large criterion
SEEN = "merges-looked-at"  # the shared commit up to which this machine's pushes have looked


@dataclass(frozen=True)
class Merge:
    """A merge on the shared branch whose sides moved apart: what was there, what was merged into it, and their start."""

    commit: str
    shared: str
    topic: str
    start: str


@dataclass(frozen=True)
class Clash:
    """What is wrong since `merge`, and the author of the work it brought."""

    merge: Merge
    problem: Problem
    author: str

    def told(self) -> dict:
        """The clash as `criterion combined --json` prints it."""
        entities = [self.problem.entity, *self.problem.about]
        return {"merge": self.merge.commit, "problem": str(self.problem), "entities": entities, "case": None}


def merges(wc: Path, new: str, old: str = "") -> list[Merge]:
    """The merges on the shared branch from `old` (its beginning, when unknown) to `new`, the latest first, leaving out
    those with nothing beside them."""
    known = old and cr.run(wc, "cat-file", "-e", f"{old}^{{commit}}", check=False).returncode == 0
    span = [f"{old}..{new}"] if known else [new]
    rows = cr.run(wc, "rev-list", "--first-parent", "--min-parents=2", "--max-parents=2", "--parents", *span).stdout
    if not rows:
        return []
    # read once: nearly every merge has nothing beside it, and a git process for each would take long
    parents = {c: up for c, *up in map(str.split, cr.run(wc, "rev-list", "--parents", new).stdout.splitlines())}
    out = []
    for row in rows.splitlines():
        commit, shared, topic = row.split()
        if _holds(parents, topic, shared):
            continue
        start = cr.run(wc, "merge-base", shared, topic, check=False).stdout.strip()
        if start and start != topic:
            out.append(Merge(commit, shared, topic, start))
    return out


def _holds(parents: dict[str, list[str]], commit: str, earlier: str) -> bool:
    """Whether `earlier` is in the history of `commit`."""
    seen, todo = {commit}, [commit]
    while todo:
        at = todo.pop()
        if at == earlier:
            return True
        new = [p for p in parents.get(at, ()) if p not in seen]
        seen.update(new)
        todo += new
    return False


@contextmanager
def _as_merged(dep: Deployment, commit: str) -> Iterator[Deployment]:
    """The criterion as `commit` holds it, in a temporary folder."""
    res = subprocess.run(
        ["git", "-C", str(dep.root), "archive", "--format=tar", commit], capture_output=True, check=False
    )
    if res.returncode:
        raise cr.CriterionError(f"git archive {commit[:10]}: {res.stderr.decode('utf-8', 'replace').strip()}")
    with tempfile.TemporaryDirectory(prefix="catalyst-merge-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "criterion"
        root.mkdir()
        with tarfile.open(fileobj=io.BytesIO(res.stdout)) as tar:
            tar.extractall(root, filter="data")
        yield replace(dep, root=root)


def _settled(corpus: Corpus, problem: Problem) -> bool:
    """Whether a case, open or decided, names these entities together already."""
    named = {problem.entity, *problem.about}
    return any(named <= set(re.findall(r"`([^`]+)`", c.get("Entity") or "")) for c in corpus.by_prefix.get("RECON", []))


@dataclass
class Look:
    """What the latest merges among `among` brought together that is still wrong in `dep` and named by no case."""

    dep: Deployment
    among: list[Merge]
    left_out: int = 0  # earlier merges not looked at

    def __post_init__(self) -> None:
        self.left_out = max(0, len(self.among) - MOST)
        self._met: list[tuple[Clash, Combination]] = []
        now, corpus, seen = None, None, set()
        for merge in self.among[:MOST]:
            with _as_merged(self.dep, merge.commit) as then:
                met = Combination(then, *cr.sides(self.dep.root, merge.start, merge.topic, merge.shared), self.dep)
                if not met.problems:
                    continue
                now, corpus = now or read_state(self.dep), corpus or load_corpus(self.dep)
                author = cr.out(self.dep.root, "log", "-1", "--format=%an", merge.topic)
                for problem in met.problems:
                    if problem in seen or not now.has(problem) or _settled(corpus, problem):
                        continue
                    seen.add(problem)
                    met.keep_versions(problem)  # the folder they are read from goes
                    self._met.append((Clash(merge, problem, author), met))

    @property
    def clashes(self) -> list[Clash]:
        return [clash for clash, _ in self._met]

    def open_cases(self, signer: dict, command: str) -> list[dict]:
        """A case for each clash, signed by `signer` and journaled; as `told`, with its case or why there is none."""
        out = []
        for clash, met in self._met:
            met.problems = [clash.problem]
            write = cr.case_writer(self.dep, signer, command)
            out += [{**clash.told(), **told} for told in met.open_cases(signer, clash.author, write, held=False)]
        return out


# --- when it is looked for


def _seen(dep: Deployment) -> Path:
    return lock.state_dir(dep.root) / SEEN


def _remember(dep: Deployment, commit: str) -> None:
    path = _seen(dep)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(commit + "\n", encoding="utf-8")


def on_sync(dep: Deployment, old: str) -> Look:
    """What the merges a sync brought in made wrong. The next push still looks at them, to open the cases."""
    if old and not _seen(dep).is_file():
        _remember(dep, old)
    return Look(dep, merges(dep.root, "HEAD", old) if old else [])


def on_push(dep: Deployment, start: str, shared: str, signer: dict) -> list[dict]:
    """The cases for what this person's own pull requests made wrong when they landed second, since their last push.

    `start` is where the work being pushed left the shared branch: from there when no push has looked yet."""
    wc = dep.root
    seen = _seen(dep).read_text(encoding="utf-8").strip() if _seen(dep).is_file() else ""
    if not seen or cr.run(wc, "merge-base", "--is-ancestor", seen, shared, check=False).returncode:
        seen = start
    user = str(signer.get("git_username") or signer.get("name"))
    own = [
        m
        for m in (merges(wc, shared, seen) if seen else [])
        if user in cr.run(wc, "log", "--format=%an", f"{m.shared}..{m.topic}").stdout.splitlines()
    ]
    cases = Look(dep, own).open_cases(signer, "catalyst criterion push")
    _remember(dep, cr.out(wc, "rev-parse", shared))
    return cases
