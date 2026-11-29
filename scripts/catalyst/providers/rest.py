"""What the hosted providers share: one HTTP call, the REST base class, and how a commit's checks combine.

A call is any `(method, endpoint, body) -> (HTTP status, decoded JSON)` callable, `endpoint` relative to the
provider's REST root; status 0 means no response came. `Rest` is the one that sends a token over HTTP; a provider
may add its own (GitHub's `gh api`, GitLab's `glab api`) that authenticate as the person their CLI is logged in as.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable

from catalyst.providers import Provider, ProviderError

#: `(method, url, headers, body) -> (status, data)`: how a `Rest` call reaches the network (swappable in tests).
Http = Callable[[str, str, dict, "dict | None"], "tuple[int, object]"]


def http(method: str, url: str, headers: dict, body: dict | None) -> tuple[int, object]:
    """One JSON request; an HTTP error is returned with its status, an unreachable host as status 0."""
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


class Rest:
    """REST with a token: `headers` are sent on every request to `api` (the REST root), over `transport`."""

    def __init__(self, api: str, headers: dict, transport: Http | None = None):
        #: The REST root calls go to.
        self.api = api.rstrip("/")
        self._headers = headers
        self._http = transport or http

    def __call__(self, method: str, endpoint: str, body: dict | None) -> tuple[int, object]:
        """Send one request; `endpoint` is relative to the REST root."""
        return self._http(method, f"{self.api}/{endpoint}", dict(self._headers), body)


def env_token(*names: str) -> str | None:
    """The first of the environment variables `names` that is set: a token the person's shell or CI hands over,
    never one catalyst stores (REQ-000125, non-functional: security)."""
    for name in names:
        if os.environ.get(name):
            return os.environ[name]
    return None


def remote_parts(url: str) -> tuple[str, str, str] | None:
    """(scheme, host, path) of a git remote: `https://host/a/b.git`, `ssh://git@host:22/a/b.git`, `git@host:a/b`.
    The scheme is the web one the host's API is reached on (`https` for SSH remotes); the path has no `.git`."""
    m = re.match(r"^(https?)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+?)(?:\.git)?/?$", url)
    if m:
        return m.group(1), m.group(2), m.group(3)
    m = re.match(r"^(?:ssh://)?(?:[^@/]+@)?([^/:]+)(?::\d+)?[:/](.+?)(?:\.git)?/?$", url)
    if m and not url.startswith(("/", ".", "file:")) and "\\" not in url:
        return "https", m.group(1), m.group(2).lstrip("/")
    return None


def combine(states: Iterable[str], failed: Iterable[str], passed: Iterable[str]) -> str:
    """A commit's checks combined: any in `failed` is `failure`; all in `passed` is `success`; anything else,
    none registered yet included, is `pending` (never taken for a pass)."""
    states = list(states)
    if not states:
        return "pending"
    if any(s in set(failed) for s in states):
        return "failure"
    return "success" if all(s in set(passed) for s in states) else "pending"


class Hosted(Provider):
    """A provider reached over its REST API: `call` sends one request on this repository and turns an HTTP error,
    or no response, into a `ProviderError` that names the request and what the host said (L10)."""

    #: How errors name the host: `GitHub`, `GitLab`, `Forgejo`.
    label = "host"

    def __init__(self, repo: str, call):
        #: The repository as the host names it (`owner/name`, or a GitLab project's full path).
        self.repo = repo
        self._call = call

    def endpoint(self, path: str) -> str:
        """The REST endpoint of `path` on this repository."""
        return f"repos/{self.repo}{path}"

    def call(self, method: str, path: str, body: dict | None = None, ok: Iterable[int] = ()) -> object:
        """One request on this repository; a status in `ok` is returned rather than raised (e.g. 404 meaning
        "none")."""
        status, data = self._call(method, self.endpoint(path), body)
        if 200 <= status < 300 or status in set(ok):
            return data
        message = data.get("message") if isinstance(data, dict) else data
        if isinstance(message, (dict, list)):
            message = json.dumps(message)
        raise ProviderError(f"{self.label} {method} {path}: {status} {message}" if status else str(message))


def quote(value: str) -> str:
    """`value` as one URL path segment or query value."""
    return urllib.parse.quote(value, safe="")
