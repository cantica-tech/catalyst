"""GitHub, cloud or Enterprise Server: the `full` group (design 35 §3, fw-STRUCTURE-000030).

One REST client, two ways to authenticate, chosen by who is calling:

- `TokenCall`: a bearer token, read by the caller from its credential command and never stored (`catalyst
  serve`'s landing, decision 33.4: a GitHub App's installation token is the recommended one);
- `GhCall`: the `gh` CLI's own login (a person at the command line: `catalyst criterion push`, `protect`).

Both take `(method, endpoint, body)` and return `(HTTP status, decoded JSON)`; status 0 means no response came.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import urllib.parse
from typing import ClassVar

from catalyst import proc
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
from catalyst.providers.rest import Hosted, Rest, combine, quote

#: github.com's REST root; `CATALYST_GITHUB_API` overrides it (a test server, an Enterprise Server's `/api/v3`).
DEFAULT_API = "https://api.github.com"
#: The REST API version catalyst is written against.
API_VERSION = "2022-11-28"
_FAILED = ("failure", "cancelled", "timed_out", "action_required")
_PASSED = ("success", "neutral", "skipped")


def repo_of(url: str, host: str = "github.com") -> str | None:
    """`owner/name` of a GitHub remote on `host` (https or ssh form), else None."""
    m = re.search(rf"{re.escape(host)}[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def protection_payload(check: str = "catalyst", up_to_date: bool = True) -> dict:
    """Branch protection catalyst asks for: the status check `check` required (and, with `up_to_date`, GitHub's
    strict mode: a pull request's branch holds the protected branch's tip), pull requests required (no approval
    count: reviews are the landing policy's, design 33), no force push or deletion; admins keep their way around
    it."""
    return {
        "required_status_checks": {"strict": up_to_date, "contexts": [check]},
        "enforce_admins": False,
        "required_pull_request_reviews": {"required_approving_review_count": 0},
        "restrictions": None,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }


# --- the two ways in ---------------------------------------------------------------------------------------------
class TokenCall(Rest):
    """REST with a bearer token, over `http` (`(method, url, headers, body) -> (status, data)`, swappable in tests)."""

    def __init__(self, token: str, api: str | None = None, http=None):
        if not token:
            raise ProviderError("GitHub needs a token here: none was given")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
        }
        super().__init__(api or os.environ.get("CATALYST_GITHUB_API") or DEFAULT_API, headers, http)


class GhCall:
    """REST through `gh api`, authenticated as whoever `gh` is logged in as on `hostname`."""

    def __init__(self, hostname: str | None = None, run=None):
        #: An Enterprise Server's host name; None is github.com.
        self.hostname = hostname
        self._run = run or proc.run

    def __call__(self, method: str, endpoint: str, body: dict | None) -> tuple[int, object]:
        """Send one request with `gh api`; a missing `gh` is a `ProviderError`."""
        if shutil.which("gh") is None:
            raise ProviderError("the GitHub CLI `gh` is not installed")
        cmd = ["gh", "api", "--method", method, endpoint, "-H", f"X-GitHub-Api-Version: {API_VERSION}"]
        if self.hostname:
            cmd += ["--hostname", self.hostname]
        if body is not None:
            cmd += ["--input", "-"]
        res = self._run(cmd, input=None if body is None else json.dumps(body))
        try:
            data = json.loads(res.stdout) if res.stdout.strip() else {}
        except ValueError:
            data = {"message": res.stdout.strip()}
        if res.returncode == 0:
            return 200, data
        said = [line for line in (res.stderr or "").splitlines() if line.strip()]
        m = re.search(r"\(HTTP (\d{3})\)", res.stderr or "")
        if not (isinstance(data, dict) and data.get("message")):
            data = {"message": said[-1] if said else f"`gh api` exited {res.returncode}"}
        return (int(m.group(1)) if m else 0), data


# --- the provider ------------------------------------------------------------------------------------------------
class GitHub(Hosted):
    """One GitHub repository, `owner/name`, reached through `call` (a `TokenCall` or a `GhCall`)."""

    name: ClassVar[str] = "github"
    group: ClassVar[str] = "full"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {PULL_REQUESTS, REVIEWS, REQUIRED_CHECKS, MERGE, BRANCH_PROTECTION, ARCHIVE}
    )

    label = "GitHub"

    def __init__(self, repo: str, call):
        super().__init__(repo, call)
        #: The repository's owner, which a pull request's `head` is qualified with.
        self.owner = repo.split("/", 1)[0]

    @classmethod
    def for_url(cls, url: str, token: str | None = None, api: str | None = None, transport=None, host=None):
        """The repository at remote `url` on `host` (github.com by default). With `token`, REST with that token
        (over `transport`, an `(method, url, headers, body)` callable); else `gh`'s own login."""
        if host is None:
            named = urllib.parse.urlparse(api).hostname if api else None
            host = "github.com" if named in (None, "api.github.com") else named
        repo = repo_of(url, host) or repo_of(url)
        if repo is None:
            raise ProviderError(f"{url} is not a GitHub repository")
        if token is not None or transport is not None:
            return cls(repo, TokenCall(token or "", api, transport))
        return cls(repo, GhCall(None if host == "github.com" else host))

    # pull requests
    def find_pull_request(self, head: str) -> Opened | None:
        """The open pull request from `head` on this repository, if any."""
        found = self.call("GET", f"/pulls?state=open&head={self.owner}:{head}")
        for pr in found if isinstance(found, list) else []:
            return Opened(str(pr["number"]), str(pr["html_url"]))
        return None

    def open_pull_request(self, base: str, head: str, title: str, body: str) -> Opened:
        """Open a pull request from `head` into `base`."""
        data = self.call("POST", "/pulls", {"title": title, "head": head, "base": base, "body": body})
        return Opened(str(data["number"]), str(data["html_url"]))  # type: ignore[index]

    def merged_pull_requests(self, base: str, limit: int = 50) -> list[Merged]:
        """The pull requests merged into `base` most recently (closed ones never merged left out), newest first."""
        found = self.call("GET", f"/pulls?state=closed&base={quote(base)}&sort=updated&direction=desc&per_page={limit}")
        out = []
        for pr in found if isinstance(found, list) else []:
            if not pr.get("merged_at") or not pr.get("merge_commit_sha"):
                continue
            commits = self.call("GET", f"/pulls/{pr['number']}/commits?per_page=100")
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
        """Commit `head`'s check runs combined: any failed is `failure`, all passed is `success`, else (none
        registered yet included) `pending`."""
        runs = self.call("GET", f"/commits/{head}/check-runs").get("check_runs") or []  # type: ignore[union-attr]
        states = [r.get("conclusion") if r.get("status") == "completed" else "running" for r in runs]
        return combine(states, _FAILED, _PASSED)

    def merge(self, number: str, head: str) -> None:
        """Merge pull request `number` with a merge commit, refused by GitHub if its head moved past `head`."""
        self.call("PUT", f"/pulls/{number}/merge", {"merge_method": "merge", "sha": head})

    # protection, archiving
    def _protection(self, branch: str, check: str, up_to_date: bool) -> tuple[str, str]:
        return f"/branches/{branch}/protection", json.dumps(protection_payload(check, up_to_date))

    def protection_plan(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """The request `protect` sends."""
        path, payload = self._protection(branch, check, up_to_date)
        return f"PUT repos/{self.repo}{path}:\n{payload}"

    def protect(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """Protect `branch` (`protection_payload`)."""
        path, payload = self._protection(branch, check, up_to_date)
        self.call("PUT", path, json.loads(payload))
        return f"protected {self.repo}:{branch} — {protected_with(check, up_to_date)}"

    def archive(self) -> str:
        """Archive the repository, read only."""
        self.call("PATCH", "", {"archived": True})
        return f"archived {self.repo}"
