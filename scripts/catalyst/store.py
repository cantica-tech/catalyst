"""The criterion's store (roadmap R3.2): where its files live, and how it is
shared. Two seams, each behind a handful of verbs, so a driver can change
without the rest of catalyst knowing:

- `Store`, the working form: `read`, `read_bytes`, `list`, `append` (append-only files,
  such as the journal's shards), `archive` (zip a closed one) and `lock`. Driver `home`: the criterion's
  own directory (`$CATALYST_HOME/projects/<name>/criterion`, or a legacy
  working copy).
- `Share`, publishing the working form to others: `info`, `status`, `head`,
  `preview`, `pull` and `push` (never without the user's assent, INV-4:
  the CLI shows `preview` and publishes on `--yes`). Drivers: `local` (not shared), `git` (a criterion
  repository: today's `catalyst criterion` code) and `serve` (a `catalyst serve` server, `serve.py`). `catalyst.toml` may name
  the driver (`share = "git"`); without it, a criterion with a git remote, or
  a project file naming its repository, is `git`, any other `local`.
"""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from catalyst import by_hand, lock, shared_merge
from catalyst.deployment import Deployment

if TYPE_CHECKING:
    from catalyst.criterion import Preview
    from catalyst.serve import ServePreview

SHARE_KEY = "share"


class ShareError(Exception):
    pass


class UnansweredError(ShareError, shared_merge.UnansweredError):
    """Parts changed here and on the server, that the person whose copy this is has not answered for."""

    def __init__(self, questions: list[shared_merge.Question], what: str):
        shared_merge.UnansweredError.__init__(self, questions, what)


# --- the working form ---------------------------------------------------------
class Store(Protocol):
    driver: str

    def read(self, rel: str) -> str | None: ...
    def read_bytes(self, rel: str) -> bytes | None: ...
    def list(self, prefix: str, suffix: str = "") -> list[str]: ...
    def append(self, rel: str, line: str) -> None: ...
    def archive(self, rel: str) -> str: ...
    def lock(self, name: str, **options) -> contextlib.AbstractContextManager: ...


@dataclass
class HomeStore:
    """The criterion's files on this machine."""

    root: Path
    driver: str = "home"

    def read(self, rel: str) -> str | None:
        """A file's text, or None when it does not exist."""
        path = self.root / rel
        return path.read_text(encoding="utf-8") if path.is_file() else None

    def read_bytes(self, rel: str) -> bytes | None:
        """A file's bytes (a zipped journal shard), or None when it does not exist."""
        path = self.root / rel
        return path.read_bytes() if path.is_file() else None

    def list(self, prefix: str, suffix: str = "") -> list[str]:
        """Files at or under `prefix` ending in `suffix`, criterion-relative,
        sorted."""
        base = self.root / prefix
        if base.is_file():
            return [prefix] if prefix.endswith(suffix) else []
        if not base.is_dir():
            return []
        found = (p for p in base.rglob(f"*{suffix}") if p.is_file())
        return sorted(p.relative_to(self.root).as_posix() for p in found)

    def append(self, rel: str, line: str) -> None:
        """Add one line to an append-only file (created when missing)."""
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line.rstrip("\n") + "\n")

    def archive(self, rel: str) -> str:
        """Zip an append-only file that is closed (a journal shard of an ended period, fw-STRUCTURE-000040):
        `<rel>.zip` holds it byte for byte, then `rel` is removed. Returns the archive, criterion-relative."""
        from catalyst import rotation

        source = self.root / rel
        rotation.zip_file(source, source.with_name(source.name + ".zip"))
        source.unlink()
        return rel + ".zip"

    def lock(self, name: str, **options) -> contextlib.AbstractContextManager:
        """Hold the criterion's `<name>` lock (catalyst.lock) for a block."""
        return lock.held(self.root, name, **options)


def store_for(dep: Deployment) -> Store:
    return HomeStore(dep.root)


# --- sharing -------------------------------------------------------------------
@dataclass
class ShareStatus:
    driver: str
    location: str | None  # where the shared copy is (a URL), None when not shared
    branch: str | None
    dirty: list[str]  # local changes not yet published
    ahead: int | None  # published copy vs. this one, when known
    behind: int | None
    mode: str | None = None  # the driver's own detail (git: home, submodule, local)

    def as_dict(self) -> dict:
        return asdict(self)


class Share(Protocol):
    driver: str

    def info(self) -> dict: ...
    def status(self, fetch: bool = False) -> ShareStatus: ...
    def head(self) -> str | None: ...
    def preview(self, fetch: bool = True) -> Preview | ServePreview: ...  # what push would publish
    # who signs what the pull merges, and the person's answers for the parts both sides changed
    def by_hand(self, signer: dict) -> list[by_hand.Finding]: ...  # what it is, by the merge table in force

    def pull(self, signer: Callable[[], dict] | None = None, answers: Mapping[str, str] | None = None) -> str: ...
    def push(
        self, signer: dict, message: str, open_pr: bool = True, answers: Mapping[str, str] | None = None
    ) -> dict: ...


NOT_SHARED = "this criterion is not shared — `catalyst share create <url>` publishes it to a git repository"


@dataclass
class LocalShare:
    """Not shared: everything stays on this machine."""

    dep: Deployment
    driver: str = "local"

    def info(self) -> dict:
        return {"driver": self.driver, "location": None, "capabilities": []}

    def status(self, fetch: bool = False) -> ShareStatus:
        return ShareStatus(self.driver, None, None, [], None, None)

    def head(self) -> str | None:
        return None

    def by_hand(self, signer: dict) -> list[by_hand.Finding]:
        return []

    def preview(self, fetch: bool = True) -> Preview:
        raise ShareError(NOT_SHARED)

    def pull(self, signer: Callable[[], dict] | None = None, answers: Mapping[str, str] | None = None) -> str:
        raise ShareError(NOT_SHARED)

    def push(self, signer: dict, message: str, open_pr: bool = True, answers: Mapping[str, str] | None = None) -> dict:
        raise ShareError(NOT_SHARED)


@dataclass
class GitShare:
    """A criterion repository (Rules-of-Rules.md §13, INV-18): pull
    fast-forwards to the shared branch, push lands a topic branch through a
    pull request (`criterion.py`)."""

    dep: Deployment
    driver: str = "git"

    def info(self) -> dict:
        from catalyst import criterion as cr

        return {
            "driver": self.driver,
            "location": cr.remote_url(self.dep.root) or self.dep.pointer.get("catalyst_repo_url"),
            "branch": cr.shared_branch(self.dep),
            "capabilities": ["pull", "push", "pull-request", "integrity", "protect"],
        }

    def status(self, fetch: bool = False) -> ShareStatus:
        from catalyst import criterion as cr

        st = cr.status(self.dep, fetch=fetch)
        return ShareStatus(self.driver, st.remote, st.branch, st.dirty, st.ahead, st.behind, st.mode)

    def head(self) -> str | None:
        """The shared branch's last commit, as last fetched."""
        from catalyst import criterion as cr

        res = subprocess.run(
            ["git", "-C", str(self.dep.root), "rev-parse", "-q", "--verify", f"origin/{cr.shared_branch(self.dep)}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        return res.stdout.strip() or None

    def by_hand(self, signer: dict) -> list[by_hand.Finding]:
        """What `signer` would publish, by the merge table in force (`by_hand`)."""
        from catalyst import criterion as cr

        try:
            return cr.changes_by_hand(self.dep, signer)
        except by_hand.RefusedError as exc:
            raise ShareError(str(exc)) from None

    def preview(self, fetch: bool = True) -> Preview:
        from catalyst import criterion as cr

        if not cr.remote_url(self.dep.root):
            raise ShareError(NOT_SHARED)
        return cr.preview(self.dep, fetch=fetch)

    def pull(self, signer: Callable[[], dict] | None = None, answers: Mapping[str, str] | None = None) -> str:
        """Fast-forwards: it merges nothing, so `answers` have nothing to answer."""
        from catalyst import criterion as cr

        try:
            return cr.sync(self.dep)
        except cr.NeedsURL:
            raise ShareError(NOT_SHARED) from None

    def push(self, signer: dict, message: str, open_pr: bool = True, answers: Mapping[str, str] | None = None) -> dict:
        """`answers` are the person's for the parts both sides changed (`criterion.push`)."""
        from catalyst import criterion as cr

        try:
            res = cr.push(self.dep, signer, message, open_pr=open_pr, answers=answers)
        except cr.NeedsURL:
            raise ShareError(NOT_SHARED) from None
        return {
            "branch": res.branch,
            "commits": res.commits,
            "pull_request": res.pr,
            "pull_request_note": res.pr_note,
            "regenerated": res.regenerated,
            "cases": res.cases,
            "together": res.together,
            "proposed": res.proposed,
        }


DRIVERS: dict[str, type] = {"local": LocalShare, "git": GitShare}


def share_driver(dep: Deployment) -> str:
    """The driver the project file names, else the one the criterion implies."""
    named = dep.pointer.get(SHARE_KEY)
    if named is not None:
        return str(named)
    from catalyst import criterion as cr

    return "git" if dep.pointer.get("catalyst_repo_url") or cr.remote_url(dep.root) else "local"


def share_for(dep: Deployment) -> Share:
    name = share_driver(dep)
    if name == "serve":
        from catalyst.serve import ServeShare

        return ServeShare(dep)
    if name not in DRIVERS:
        raise ShareError(
            f"unknown share driver '{name}' in catalyst.toml (known: {', '.join(sorted([*DRIVERS, 'serve']))})"
        )
    return DRIVERS[name](dep)


def create(
    dep: Deployment, url: str, branch: str = "criterion", protect: bool = False, signer: dict | None = None
) -> list[str]:
    """Publish a local-only criterion for the first time, to a git
    repository (the git driver); `protect` also makes pull requests and the
    `catalyst` check required on the shared branch (GitHub). Call only with
    the user's assent (INV-4). `signer`, the verified identity, signs its
    journal entries (fw-IDENTITY-000002)."""
    from catalyst import criterion as cr
    from catalyst.deployment import load

    if cr.remote_url(dep.root):
        raise ShareError(f"this criterion is already shared ({cr.remote_url(dep.root)})")
    notes = cr.create(dep, url, branch, cr.CI_TEMPLATE, signer=signer)
    if protect:
        notes.append(cr.protect(load(dep.project_root), apply=True))
    return notes


def join(project: Path, url: str | None = None, runtime: bool = True) -> str:
    """Bring a shared criterion to this machine (`catalyst.toml` names it,
    or `url`); returns the commit it is at."""
    import project_file
    from catalyst import criterion as cr

    if project_file.read_dir(project).get(SHARE_KEY) == "serve":
        from catalyst import serve

        return serve.join(project, runtime=runtime)
    try:
        return cr.join(project, url, runtime=runtime)
    except cr.NeedsURL:
        raise ShareError("catalyst.toml names no criterion repository — pass its URL") from None
