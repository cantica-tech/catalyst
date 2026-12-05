"""Forgejo and Gitea, cloud (Codeberg) or self-hosted, the local server included: the `full` group (design 35
§3, fw-STRUCTURE-000030), REST API v1, which both share.

Authentication is a token (`Authorization: token …`): the one given (the server's, read from its credential
command), else `FORGEJO_TOKEN` or `GITEA_TOKEN` from the environment, never one catalyst stores. Neither has a
CLI that sends arbitrary API requests, so without a token nothing is sent and the error says so.
"""

from __future__ import annotations

import json
import urllib.parse
from typing import ClassVar

from catalyst.providers import (
    ARCHIVE,
    BRANCH_PROTECTION,
    MERGE,
    PULL_REQUESTS,
    REQUIRED_CHECKS,
    REVIEWS,
    Merged,
    Opened,
    ProviderError,
    protected_with,
)
from catalyst.providers.rest import Hosted, Rest, combine, env_token, quote, remote_parts

#: The public Forgejo host whose remotes are Forgejo's without being named so.
CLOUD = "codeberg.org"
#: Commit status states that fail, and that pass (a `warning` does not block a merge on the host either).
_FAILED = ("failure", "error")
_PASSED = ("success", "warning")
#: Open pull requests read per page while looking for one from a branch, and the pages read at most.
PAGE, PAGES = 50, 20


def repo_of(url: str, host: str = CLOUD) -> str | None:
    """`owner/name` of a remote on `host`, else None."""
    parts = remote_parts(url)
    if parts is None or parts[1] != host or parts[2].count("/") != 1:
        return None
    return parts[2]


def protection(branch: str, check: str, up_to_date: bool = True) -> dict:
    """The branch protection rule catalyst asks for: no direct push or force push, the status check `check`
    required (and, with `up_to_date`, a pull request's branch up to date), no minimum approvals (reviews are the landing policy's, design 33). A
    protected branch cannot be deleted. `enable_force_push` is read by newer servers only; on Forgejo 11 (checked
    live, 2026-11-22) a branch closed to pushes refuses force pushes with them."""
    return {
        "rule_name": branch,
        "branch_name": branch,
        "enable_push": False,
        "enable_force_push": False,
        "enable_status_check": True,
        "status_check_contexts": [check],
        "required_approvals": 0,
        "block_on_outdated_branch": up_to_date,
    }


class Forgejo(Hosted):
    """One Forgejo or Gitea repository, `owner/name`, reached with a token."""

    name: ClassVar[str] = "forgejo"
    group: ClassVar[str] = "full"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {PULL_REQUESTS, REVIEWS, REQUIRED_CHECKS, MERGE, BRANCH_PROTECTION, ARCHIVE}
    )
    label = "Forgejo"

    @classmethod
    def for_url(cls, url: str, token: str | None = None, api: str | None = None, transport=None):
        """The repository at remote `url`, on Codeberg or the self-hosted server `api` names
        (`http://localhost:3000/api/v1`); `token`, else `FORGEJO_TOKEN` or `GITEA_TOKEN`, is required."""
        host = urllib.parse.urlparse(api).hostname if api else CLOUD
        repo = repo_of(url, host or CLOUD)
        if repo is None:
            raise ProviderError(f"{url} is not a Forgejo repository on {host}")
        token = token or env_token("FORGEJO_TOKEN", "GITEA_TOKEN")
        if not token:
            raise ProviderError("Forgejo needs a token: none was given, and FORGEJO_TOKEN and GITEA_TOKEN are unset")
        parts = remote_parts(url)
        root = api or f"{parts[0] if parts else 'https'}://{host}/api/v1"
        return cls(repo, Rest(root, {"Authorization": f"token {token}", "Accept": "application/json"}, transport))

    # pull requests
    def find_pull_request(self, head: str) -> Opened | None:
        """The open pull request from `head` on this repository (not a fork), if any."""
        for page in range(1, PAGES + 1):
            found = self.call("GET", f"/pulls?state=open&limit={PAGE}&page={page}")
            pulls = found if isinstance(found, list) else []
            for pr in pulls:
                from_branch = pr.get("head") or {}
                same_repo = (from_branch.get("repo") or {}).get("full_name") in (None, self.repo)
                if from_branch.get("ref") == head and same_repo:
                    return Opened(str(pr["number"]), str(pr["html_url"]))
            if len(pulls) < PAGE:
                break
        return None

    def open_pull_request(self, base: str, head: str, title: str, body: str) -> Opened:
        """Open a pull request from `head` into `base`."""
        data = self.call("POST", "/pulls", {"title": title, "head": head, "base": base, "body": body})
        return Opened(str(data["number"]), str(data["html_url"]))  # type: ignore[index]

    def merged_pull_requests(self, base: str, limit: int = 50) -> list[Merged]:
        """The pull requests merged into `base` most recently, newest first."""
        found = self.call("GET", f"/pulls?state=closed&sort=recentupdate&limit={limit}")
        out = []
        for pr in found if isinstance(found, list) else []:
            if not pr.get("merged") or (pr.get("base") or {}).get("ref") != base or not pr.get("merge_commit_sha"):
                continue
            commits = self.call("GET", f"/pulls/{pr['number']}/commits?limit=100")
            messages = tuple(
                str((c.get("commit") or {}).get("message") or "")
                for c in (commits if isinstance(commits, list) else [])
            )
            out.append(
                Merged(
                    str(pr["number"]),
                    str(pr["html_url"]),
                    str(pr.get("title") or ""),
                    str(pr["merge_commit_sha"]),
                    messages,
                )
            )
        return out

    def pull_request_state(self, number: str) -> str:
        """`merged`, `closed` or `open`."""
        data = self.call("GET", f"/pulls/{number}")
        if data.get("merged"):  # type: ignore[union-attr]
            return "merged"
        return "closed" if data.get("state") == "closed" else "open"  # type: ignore[union-attr]

    def reviews(self, number: str) -> list[dict]:
        """Each review of pull request `number`: who (`user`) and its `state` (`APPROVED`, …)."""
        data = self.call("GET", f"/pulls/{number}/reviews")
        return [
            {"user": (r.get("user") or {}).get("login"), "state": r.get("state")}
            for r in (data if isinstance(data, list) else [])
        ]

    def checks(self, head: str) -> str:
        """Commit `head`'s latest status per check, combined."""
        data = self.call("GET", f"/commits/{head}/status")
        statuses = (data.get("statuses") if isinstance(data, dict) else None) or []
        return combine([s.get("status") for s in statuses if isinstance(s, dict)], _FAILED, _PASSED)

    def merge(self, number: str, head: str) -> None:
        """Merge pull request `number` with a merge commit, refused by the host if its head moved past `head`."""
        self.call("POST", f"/pulls/{number}/merge", {"Do": "merge", "head_commit_id": head})

    # protection, archiving
    def protection_plan(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """The request `protect` sends (a `PATCH` instead when the branch has a rule already)."""
        return f"POST {self.endpoint('/branch_protections')}:\n{json.dumps(protection(branch, check, up_to_date))}"

    def protect(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """Protect `branch` (`protection`): a rule it has already is updated, never doubled."""
        rule = f"/branch_protections/{quote(branch)}"
        body = protection(branch, check, up_to_date)
        already = self.call("GET", rule, ok=(404,))
        if isinstance(already, dict) and already.get("rule_name", already.get("branch_name")):
            self.call("PATCH", rule, body)
        else:
            self.call("POST", "/branch_protections", body)
        return f"protected {self.repo}:{branch} — {protected_with(check, up_to_date)}"

    def archive(self) -> str:
        """Archive the repository, read only."""
        self.call("PATCH", "", {"archived": True})
        return f"archived {self.repo}"
