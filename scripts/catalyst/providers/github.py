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
import urllib.error
import urllib.parse
import urllib.request
from typing import ClassVar

from catalyst import proc
from catalyst.providers import (
    ARCHIVE,
    BRANCH_PROTECTION,
    MERGE,
    PULL_REQUESTS,
    REQUIRED_CHECKS,
    REVIEWS,
    Opened,
    Provider,
    ProviderError,
)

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


def protection_payload(check: str = "catalyst") -> dict:
    """Branch protection catalyst asks for: the status check `check` required and up to date, pull requests
    required (no approval count: reviews are the landing policy's, design 33), no force push or deletion;
    admins keep their way around it."""
    return {
        "required_status_checks": {"strict": True, "contexts": [check]},
        "enforce_admins": False,
        "required_pull_request_reviews": {"required_approving_review_count": 0},
        "restrictions": None,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }


# --- the two ways in ---------------------------------------------------------------------------------------------
class TokenCall:
    """REST with a bearer token, over `http` (`(method, url, headers, body) -> (status, data)`, swappable in tests)."""

    def __init__(self, token: str, api: str | None = None, http=None):
        if not token:
            raise ProviderError("GitHub needs a token here: none was given")
        self._token = token
        #: The REST root calls go to.
        self.api = (api or os.environ.get("CATALYST_GITHUB_API") or DEFAULT_API).rstrip("/")
        self._http = http or _http

    def __call__(self, method: str, endpoint: str, body: dict | None) -> tuple[int, object]:
        """Send one request; `endpoint` is relative to the REST root."""
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
        }
        return self._http(method, f"{self.api}/{endpoint}", headers, body)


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


def _http(method: str, url: str, headers: dict, body: dict | None) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(  # noqa: S310 (the provider's own API URL)
        url, data=data, method=method, headers={**headers, "Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (the provider's own API URL)
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else {}
        except ValueError:
            return exc.code, {"message": raw.decode("utf-8", "replace")}
    except urllib.error.URLError as exc:
        return 0, {"message": f"{url} cannot be reached: {exc.reason}"}


# --- the provider ------------------------------------------------------------------------------------------------
class GitHub(Provider):
    """One GitHub repository, `owner/name`, reached through `call` (a `TokenCall` or a `GhCall`)."""

    name: ClassVar[str] = "github"
    group: ClassVar[str] = "full"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {PULL_REQUESTS, REVIEWS, REQUIRED_CHECKS, MERGE, BRANCH_PROTECTION, ARCHIVE}
    )

    def __init__(self, repo: str, call):
        #: `owner/name`.
        self.repo = repo
        self.owner = repo.split("/", 1)[0]
        self._call = call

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

    def call(self, method: str, path: str, body: dict | None = None) -> object:
        """One request on this repository (`path` relative to `repos/<owner>/<name>`); an HTTP error, or no
        response, is a `ProviderError` that names the request and what GitHub said."""
        status, data = self._call(method, f"repos/{self.repo}{path}", body)
        if 200 <= status < 300:
            return data
        message = data.get("message") if isinstance(data, dict) else data
        raise ProviderError(f"GitHub {method} {path}: {status} {message}" if status else str(message))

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
        if not runs:
            return "pending"
        if any(r.get("conclusion") in _FAILED for r in runs):
            return "failure"
        done = all(r.get("status") == "completed" and r.get("conclusion") in _PASSED for r in runs)
        return "success" if done else "pending"

    def merge(self, number: str, head: str) -> None:
        """Merge pull request `number` with a merge commit, refused by GitHub if its head moved past `head`."""
        self.call("PUT", f"/pulls/{number}/merge", {"merge_method": "merge", "sha": head})

    # protection, archiving
    def _protection(self, branch: str, check: str) -> tuple[str, str]:
        return f"/branches/{branch}/protection", json.dumps(protection_payload(check))

    def protection_plan(self, branch: str, check: str) -> str:
        """The request `protect` sends."""
        path, payload = self._protection(branch, check)
        return f"PUT repos/{self.repo}{path}:\n{payload}"

    def protect(self, branch: str, check: str) -> str:
        """Protect `branch` (`protection_payload`)."""
        path, payload = self._protection(branch, check)
        self.call("PUT", path, json.loads(payload))
        return f"protected {self.repo}:{branch} — pull requests required, status check '{check}' required"

    def archive(self) -> str:
        """Archive the repository, read only."""
        self.call("PATCH", "", {"archived": True})
        return f"archived {self.repo}"
