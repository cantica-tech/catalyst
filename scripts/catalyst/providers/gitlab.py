"""GitLab, cloud or self-hosted: the `full` group (design 35 §3, fw-STRUCTURE-000030), REST API v4.

A pull request is a merge request, numbered by its `iid`; a project is named by its full path, subgroups included
(`group/sub/name`). Authentication, by who is calling:

- a token (`PRIVATE-TOKEN`): the one given (the server's, read from its credential command), else `GITLAB_TOKEN`
  from the environment (the variable `glab` itself reads), never one catalyst stores;
- else `glab api`, as whoever `glab` is logged in as.

What GitLab cannot do as GitHub does is said, not hidden (L10): it requires its whole pipeline to succeed before a
merge, never one named check, so `protect` says which.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import urllib.parse
from pathlib import Path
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
)
from catalyst.providers.rest import Hosted, Rest, combine, env_token, quote, remote_parts

#: The host whose remotes are GitLab's without being named so.
CLOUD = "gitlab.com"
#: Commit status states (`/repository/commits/:sha/statuses`) that fail, and that pass.
_FAILED = ("failed", "canceled")
_PASSED = ("success", "skipped")
#: Access levels: maintainers may push and merge on a protected branch, as GitHub's admins keep their override.
MAINTAINER = 40
DEVELOPER = 30


def project_of(url: str, host: str = CLOUD) -> str | None:
    """A GitLab remote's project path (`group/sub/name`) on `host`, else None."""
    parts = remote_parts(url)
    if parts is None or parts[1] != host or "/" not in parts[2]:
        return None
    return parts[2]


class GlabCall:
    """REST through `glab api`, as whoever `glab` is logged in as on `hostname`."""

    def __init__(self, hostname: str | None = None, run=None):
        #: A self-hosted GitLab's host name; None is gitlab.com.
        self.hostname = hostname
        self._run = run or proc.run

    def __call__(self, method: str, endpoint: str, body: dict | None) -> tuple[int, object]:
        """Send one request with `glab api` (a body goes through a temporary file); a missing `glab` is a
        `ProviderError`."""
        if shutil.which("glab") is None:
            raise ProviderError("GitLab needs a token (GITLAB_TOKEN) or the GitLab CLI `glab`, logged in")
        cmd = ["glab", "api", "--method", method, endpoint]
        if self.hostname:
            cmd += ["--hostname", self.hostname]
        with tempfile.TemporaryDirectory(prefix="catalyst-glab-") as tmp:
            if body is not None:
                sent = Path(tmp) / "body.json"
                sent.write_text(json.dumps(body), encoding="utf-8")
                cmd += ["--input", str(sent), "-H", "Content-Type: application/json"]
            res = self._run(cmd)
        try:
            data = json.loads(res.stdout) if res.stdout.strip() else {}
        except ValueError:
            data = {"message": res.stdout.strip()}
        if res.returncode == 0:
            return 200, data
        said = [line for line in (res.stderr or "").splitlines() if line.strip()]
        m = re.search(r"\(HTTP (\d{3})\)|\b(\d{3}) [A-Z][a-z]", res.stderr or "")
        if not (isinstance(data, dict) and data.get("message")):
            data = {"message": said[-1] if said else f"`glab api` exited {res.returncode}"}
        return (int(m.group(1) or m.group(2)) if m else 0), data


#: What GitLab's `protect` says when asked for an up-to-date branch it cannot require through a protection.
UP_TO_DATE_ELSEWHERE = (
    "(GitLab cannot require an up-to-date branch through its protection: set the project's merge method to "
    "fast-forward or semi-linear for that)"
)


class GitLab(Hosted):
    """One GitLab project, reached through `call` (a token's `Rest`, or a `GlabCall`)."""

    name: ClassVar[str] = "gitlab"
    group: ClassVar[str] = "full"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {PULL_REQUESTS, REVIEWS, REQUIRED_CHECKS, MERGE, BRANCH_PROTECTION, ARCHIVE}
    )
    label = "GitLab"

    @classmethod
    def for_url(cls, url: str, token: str | None = None, api: str | None = None, transport=None):
        """The project at remote `url`. Its host is gitlab.com, or the self-hosted one `api` names
        (`https://host/api/v4`); `token` (else `GITLAB_TOKEN`) is sent over `transport`, else `glab` is used."""
        host = urllib.parse.urlparse(api).hostname if api else CLOUD
        project = project_of(url, host or CLOUD)
        if project is None:
            raise ProviderError(f"{url} is not a GitLab project on {host}")
        token = token or env_token("GITLAB_TOKEN")
        if token or transport is not None:
            parts = remote_parts(url)
            root = api or f"{parts[0] if parts else 'https'}://{host}/api/v4"
            return cls(project, Rest(root, {"PRIVATE-TOKEN": token or ""}, transport))
        return cls(project, GlabCall(None if host == CLOUD else host))

    def endpoint(self, path: str) -> str:
        """The REST endpoint of `path` on this project (its full path, encoded, names it)."""
        return f"projects/{quote(self.repo)}{path}"

    # merge requests
    def find_pull_request(self, head: str) -> Opened | None:
        """The open merge request from `head`, if any."""
        found = self.call("GET", f"/merge_requests?state=opened&source_branch={quote(head)}")
        for mr in found if isinstance(found, list) else []:
            return Opened(str(mr["iid"]), str(mr["web_url"]))
        return None

    def open_pull_request(self, base: str, head: str, title: str, body: str) -> Opened:
        """Open a merge request from `head` into `base`."""
        sent = {"source_branch": head, "target_branch": base, "title": title, "description": body}
        data = self.call("POST", "/merge_requests", sent)
        return Opened(str(data["iid"]), str(data["web_url"]))  # type: ignore[index]

    def merged_pull_requests(self, base: str, limit: int = 50) -> list[Merged]:
        """The merge requests merged into `base` most recently, newest first; one squashed lands as its squash
        commit, one merged as its merge commit, one fast-forwarded as its head."""
        query = f"state=merged&target_branch={quote(base)}&order_by=updated_at&sort=desc&per_page={limit}"
        found = self.call("GET", f"/merge_requests?{query}")
        out = []
        for mr in found if isinstance(found, list) else []:
            landed = mr.get("squash_commit_sha") or mr.get("merge_commit_sha") or mr.get("sha")
            if not landed:
                continue
            commits = self.call("GET", f"/merge_requests/{mr['iid']}/commits?per_page=100")
            messages = tuple(str(c.get("message") or "") for c in (commits if isinstance(commits, list) else []))
            out.append(Merged(str(mr["iid"]), str(mr["web_url"]), str(mr.get("title") or ""), str(landed), messages))
        return out

    def pull_request_state(self, number: str) -> str:
        """`merged`, `closed` (closed or locked) or `open`."""
        state = self.call("GET", f"/merge_requests/{number}").get("state")  # type: ignore[union-attr]
        if state == "merged":
            return "merged"
        return "closed" if state in ("closed", "locked") else "open"

    def reviews(self, number: str) -> list[dict]:
        """Who approved merge request `number`, each as an `APPROVED` review (GitLab records approvals only)."""
        data = self.call("GET", f"/merge_requests/{number}/approvals")
        approved = data.get("approved_by") if isinstance(data, dict) else None
        return [{"user": (a.get("user") or {}).get("username"), "state": "APPROVED"} for a in approved or []]

    def checks(self, head: str) -> str:
        """Commit `head`'s statuses (its pipeline's jobs and external checks) combined."""
        found = self.call("GET", f"/repository/commits/{head}/statuses")
        statuses = [s.get("status") for s in found if isinstance(s, dict)] if isinstance(found, list) else []
        return combine(statuses, _FAILED, _PASSED)

    def merge(self, number: str, head: str) -> None:
        """Merge merge request `number`, refused by GitLab if its head moved past `head`."""
        self.call("PUT", f"/merge_requests/{number}/merge", {"sha": head})

    # protection, archiving
    def _protection(self, branch: str) -> list[tuple[str, str, dict]]:
        return [
            ("PUT", "", {"only_allow_merge_if_pipeline_succeeds": True}),
            (
                "POST",
                "/protected_branches",
                {
                    "name": branch,
                    "push_access_level": MAINTAINER,
                    "merge_access_level": DEVELOPER,
                    "allow_force_push": False,
                },
            ),
        ]

    def protection_plan(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """The requests `protect` sends, and that GitLab requires the whole pipeline rather than `check` alone. A
        branch's protection cannot require an up-to-date branch on GitLab (the project's merge method does), so
        `up_to_date` is said, never silently dropped."""
        lines = [f"{m} {self.endpoint(p)}:\n{json.dumps(b)}" for m, p, b in self._protection(branch)]
        plan = "\n".join(lines) + f"\n(GitLab requires the whole pipeline to succeed, not the check {check!r} alone)"
        return plan + (f"\n{UP_TO_DATE_ELSEWHERE}" if up_to_date else "")

    def protect(self, branch: str, check: str, up_to_date: bool = True) -> str:
        """Protect `branch`: merges only through merge requests whose pipeline succeeded, pushes by maintainers
        only, no force push; GitLab's protected branches cannot be deleted. A branch protected already is
        protected anew with these settings."""
        protected = f"/protected_branches/{quote(branch)}"
        for method, path, body in self._protection(branch):
            if method == "POST":
                already = self.call("GET", protected, ok=(404,))
                if isinstance(already, dict) and already.get("name"):
                    self.call("DELETE", protected)
            self.call(method, path, body)
        said = (
            f"protected {self.repo}:{branch} — merge requests required, the pipeline must succeed "
            f"(GitLab requires the whole pipeline, not the check {check!r} alone)"
        )
        return said + (f"\n{UP_TO_DATE_ELSEWHERE}" if up_to_date else "")

    def archive(self) -> str:
        """Archive the project, read only."""
        self.call("POST", "/archive")
        return f"archived {self.repo}"
