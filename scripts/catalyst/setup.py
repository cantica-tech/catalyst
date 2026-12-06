"""`catalyst setup`: ready this machine, once, safe to re-run (design 34 §3).

Today it readies one part, the repository provider (design 35 §3, REQ-000125 Requirement 3): it asks hosted, local
server (Forgejo in Docker on this machine) or plain git, and records the answer in the profile
(`$CATALYST_HOME/profile.toml`) as the default every `catalyst init` proposes. The local choice starts the server,
idempotently. The other parts of design 34 §3 (launcher, agent, identity, git access) are REQ-000123's.

Each run checks first and does only what is missing. Under an agent, a change is proposed (exit 3) and applied only
with `--yes` (L3); nothing to do is said and exits 0.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from catalyst import local_server, profile

#: The question, as design 35 §3 words it: what each answer means.
MENU = (
    "repository: which provider?\n"
    "  hosted   GitHub, GitLab, Gitea/Forgejo: read from each remote's URL; a self-hosted one is named at "
    "`catalyst init` (--provider, --provider-api)\n"
    f"  local    Forgejo in Docker on this machine ({local_server.API}): pull requests, reviews, checks: every "
    "gate works\n"
    "  git      plain git, a bare repository on disk or over SSH (catalyst's own review and push hook)\n"
    "  → catalyst setup --repository hosted|local|git"
)


class SetupError(Exception):
    """A choice setup cannot make: none was given and the profile holds none."""


@dataclass
class Plan:
    """What `catalyst setup` found and would do."""

    repository: str
    source: str  # "--repository" or "profile"
    profile: dict[str, Any]  # the profile as it would be written
    actions: list[str] = field(default_factory=list)  # what applying does, in order; [] when nothing is missing
    write_profile: bool = False
    start_server: bool = False


def plan(repository: str | None, run: Callable[..., Any] = subprocess.run) -> Plan:
    """What setup would do for `repository` (None: the profile's), checking the machine first."""
    current = profile.read()
    choice, source = (repository, "--repository") if repository else (current.get("repository"), "profile")
    if not choice:
        raise SetupError("no repository provider chosen yet")
    if choice not in profile.REPOSITORIES:
        raise SetupError(f"repository {choice!r}: one of {', '.join(profile.REPOSITORIES)}")
    wanted = {k: v for k, v in current.items() if k not in ("repository", "provider_api")}
    wanted["repository"] = choice
    if choice == "local":
        wanted["provider_api"] = local_server.API
    out = Plan(choice, source, wanted)
    if wanted != current:
        out.write_profile = True
        out.actions.append(f"write {profile.path()}: repository = {choice!r}, the default `catalyst init` proposes")
    if choice == "local":
        todo = local_server.plan(run)
        if todo:
            out.start_server = True
            out.actions.append(todo)
    return out


def apply(found: Plan, run: Callable[..., Any] = subprocess.run, wait: float = local_server.DEFAULT_WAIT) -> list[str]:
    """Do what `found` lists; each line says what was done."""
    done: list[str] = []
    if found.write_profile:
        done.append(f"wrote {profile.write(found.profile)}")
    if found.start_server:
        done.append(local_server.ensure(run, wait))
    return done


def status_line(found: Plan) -> str:
    """The repository part's ✓ line once nothing is missing."""
    where = {
        "hosted": "read from each remote's URL",
        "local": f"Forgejo in Docker, {local_server.API}",
        "git": "plain git",
    }[found.repository]
    return f"✓ repository   {found.repository} ({where}), the profile's default for `catalyst init`"


NEXT_LOCAL = (
    f"next: open {local_server.API.removesuffix('/api/v1')} to register your account, create the repositories "
    "there, then `catalyst init` in a project whose origin is on it"
)
