"""Repository providers: where a criterion's and a product's repositories are hosted (design 35 §3, fw-STRUCTURE-000030).

catalyst works from a provider's **capabilities**, never its name: pull requests, reviews, required checks,
branch protection, archiving. Every call to a host's tool or API goes through one `Provider`; nothing outside
this package calls `gh` or a host's REST API (REQ-000125 Requirement 1).

A capability a provider lacks is reported as such (`CapabilityError`, naming the provider and the capability),
never failed silently: a caller that can do without it says so (L10), and one that cannot stops.

Groups (design 35 §3):

- `full`: the host's pull requests, reviews, required checks and protection (GitHub, GitLab, Forgejo / Gitea;
  Bitbucket and Azure DevOps to come);
- `review`: changes and votes mapped onto the same gates (Gerrit, to come);
- `plain`: a bare repository on disk or over SSH; catalyst supplies what the host lacks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

#: Opening, finding and reading pull requests (or what stands in for them).
PULL_REQUESTS = "pull-requests"
#: Reading a pull request's reviews and approvals.
REVIEWS = "reviews"
#: Reading a commit's check runs, and requiring a named check before a merge.
REQUIRED_CHECKS = "required-checks"
#: Merging a pull request on the host.
MERGE = "merge"
#: Protecting a branch: pull requests and a status check required, no force push.
BRANCH_PROTECTION = "branch-protection"
#: Archiving a repository, read only (a merged-away criterion, design 35 §7).
ARCHIVE = "archive"
#: Every capability a provider may declare, in the order they are reported.
CAPABILITIES = (PULL_REQUESTS, REVIEWS, REQUIRED_CHECKS, MERGE, BRANCH_PROTECTION, ARCHIVE)

#: The capability groups of design 35 §3.
GROUPS = ("full", "review", "plain")


def protected_with(check: str, up_to_date: bool) -> str:
    """What a branch protected by `Provider.protect` requires now, as the providers report it."""
    return f"pull requests required, status check '{check}' required" + (", branches up to date" if up_to_date else "")


class ProviderError(Exception):
    """A provider's call failed: the host refused it, could not be reached, or its tool is missing."""


class CapabilityError(ProviderError):
    """The provider has no such capability: reported, never failed silently (REQ-000125 Requirement 1)."""

    def __init__(self, provider: str, capability: str):
        self.provider, self.capability = provider, capability
        super().__init__(f"the {provider} provider cannot do {capability}")


@dataclass(frozen=True)
class Merged:
    """A merged pull request: its `number`, `url`, `title`, the commit it landed as on its base (`merge`: a merge,
    squash or rebase commit) and its own commits' `messages`."""

    number: str
    url: str
    title: str
    merge: str
    messages: tuple[str, ...]


@dataclass(frozen=True)
class Opened:
    """A pull request as the provider names it: its `number` (or what stands in for one) and its `url`."""

    number: str
    url: str


class Provider:
    """One repository on one provider. Subclasses declare `name`, `group` and `capabilities`, and implement the
    methods their capabilities cover; every other method raises `CapabilityError`."""

    #: The provider's kind, as `catalyst.toml` and the profile record it (`github`, `git`, …).
    name: ClassVar[str] = "provider"
    #: Its capability group, one of `GROUPS`.
    group: ClassVar[str] = "plain"
    #: What it can do, a subset of `CAPABILITIES`.
    capabilities: ClassVar[frozenset[str]] = frozenset()

    def can(self, capability: str) -> bool:
        """Whether this provider has `capability`."""
        return capability in self.capabilities

    def require(self, capability: str) -> None:
        """Raise `CapabilityError` unless this provider has `capability`."""
        if not self.can(capability):
            raise CapabilityError(self.name, capability)

    # pull requests
    def find_pull_request(self, head: str) -> Opened | None:
        """The open pull request from branch `head`, if there is one."""
        raise CapabilityError(self.name, PULL_REQUESTS)

    def open_pull_request(self, base: str, head: str, title: str, body: str) -> Opened:
        """Open a pull request from `head` into `base`."""
        raise CapabilityError(self.name, PULL_REQUESTS)

    def pull_request_state(self, number: str) -> str:
        """`open`, `merged` or `closed`."""
        raise CapabilityError(self.name, PULL_REQUESTS)

    def merged_pull_requests(self, base: str, limit: int = 50) -> list[Merged]:
        """The pull requests merged into `base` most recently, newest first, at most `limit`."""
        raise CapabilityError(self.name, PULL_REQUESTS)

    def checks(self, head: str) -> str:
        """The combined state of commit `head`'s checks: `success`, `failure` or `pending` (none registered yet
        is `pending`, never a pass)."""
        raise CapabilityError(self.name, REQUIRED_CHECKS)

    def merge(self, number: str, head: str) -> None:
        """Merge pull request `number`, provided its head is still `head`."""
        raise CapabilityError(self.name, MERGE)

    # protection, archiving
    def protection_plan(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """What `protect` would do, for the owner's yes (L3)."""
        raise CapabilityError(self.name, BRANCH_PROTECTION)

    def protect(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """Protect `branch`: pull requests and the status check `check` required, no force push or deletion; with
        `up_to_date`, a pull request's branch must also hold the protected branch's tip before it merges."""
        raise CapabilityError(self.name, BRANCH_PROTECTION)

    def archive(self) -> str:
        """Archive the repository, read only."""
        raise CapabilityError(self.name, ARCHIVE)

    def describe(self) -> str:
        """One line for a proposal: the provider, its group and what it can do."""
        can = ", ".join(c for c in CAPABILITIES if self.can(c)) or "none of the host capabilities"
        return f"{self.name} ({self.group}): {can}"


#: The provider kinds catalyst knows, by name (`forgejo` serves Gitea too: they share one API).
KINDS = ("github", "gitlab", "forgejo", "git")
#: The kinds reached over a host's REST API: everything but plain git.
HOSTED = ("github", "gitlab", "forgejo")


def detect(url: str) -> str:
    """The provider kind a remote URL names by its public host: github.com, gitlab.com, codeberg.org (Forgejo),
    else `git` (plain git). A self-hosted server (GitHub Enterprise Server, a GitLab or Forgejo of one's own, the
    local server) is never guessed from its URL: it is named explicitly."""
    from catalyst.providers import forgejo, github, gitlab

    if github.repo_of(url):
        return "github"
    if gitlab.project_of(url):
        return "gitlab"
    return "forgejo" if forgejo.repo_of(url) else "git"


#: The sides of a deployment whose provider `catalyst.toml` may record (`<side>_provider`, `<side>_provider_api`).
SIDES = ("product", "criterion")


def chosen(pointer: dict, side: str) -> tuple[str | None, str | None]:
    """(kind, api) recorded in the project file for `side` (`product` or `criterion`), chosen at `catalyst init`
    (REQ-000125 Requirement 3); (None, None) when nothing is recorded, the URL then deciding."""
    if side not in SIDES:
        raise ValueError(f"side {side!r}: one of {', '.join(SIDES)}")
    kind = str(pointer.get(f"{side}_provider") or "").strip().lower() or None
    api = str(pointer.get(f"{side}_provider_api") or "").strip() or None
    return kind, api


def for_side(pointer: dict, side: str, url: str, *, token: str | None = None, transport=None):
    """The provider of the deployment's `side` repository at `url`: the kind and REST root its project file records,
    else what `detect` reads from the URL."""
    kind, api = chosen(pointer, side)
    return for_remote(url, kind, token=token, api=api, transport=transport)


def for_remote(url: str, kind: str | None = None, *, token: str | None = None, api: str | None = None, transport=None):
    """The provider for the repository at `url`: of `kind`, else the kind `detect` reads from the URL. A hosted
    provider authenticates with `token` when one is given (the server's), else as its module says (the person's
    CLI login or a token from the environment); `api` is a self-hosted server's REST root."""
    kind = kind or detect(url)
    if kind == "github":
        from catalyst.providers import github

        return github.GitHub.for_url(url, token=token, api=api, transport=transport)
    if kind == "gitlab":
        from catalyst.providers import gitlab

        return gitlab.GitLab.for_url(url, token=token, api=api, transport=transport)
    if kind == "forgejo":
        from catalyst.providers import forgejo

        return forgejo.Forgejo.for_url(url, token=token, api=api, transport=transport)
    if kind == "git":
        from catalyst.providers.git import PlainGit

        return PlainGit(url)
    raise ProviderError(f"provider {kind!r}: one of {', '.join(KINDS)}")
