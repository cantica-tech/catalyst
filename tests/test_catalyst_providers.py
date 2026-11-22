"""Repository providers (REQ-000125 Requirement 1, fw-STRUCTURE-000030): one interface, capabilities per provider,
a capability a provider lacks reported and never failed silently; no network (recorded responses)."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from catalyst import providers
from catalyst.providers import github
from catalyst.providers.git import PlainGit

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


class Recorded:
    """A GitHub REST server answering from recorded responses, keyed by (method, path below the repository)."""

    def __init__(self, answers: dict):
        self.answers, self.calls = answers, []

    def __call__(self, method, url, headers, body):
        path = url.split("/repos/o/r", 1)[1]
        self.calls.append((method, path, body, headers))
        return self.answers.get((method, path), (404, {"message": "Not Found"}))


def provider(answers: dict) -> tuple[github.GitHub, Recorded]:
    rec = Recorded(answers)
    gh = providers.for_remote("git@github.com:o/r.git", token="t0k", api="https://api", transport=rec)
    assert isinstance(gh, github.GitHub)
    return gh, rec


def test_the_kind_is_read_from_the_remote_and_a_self_hosted_one_is_named():
    assert providers.detect("git@github.com:o/r.git") == "github"
    assert providers.detect("https://github.com/o/r") == "github"
    assert providers.detect("ssh://git@git.example.org/o/r.git") == "git"
    assert providers.detect("/srv/r.git") == "git"
    assert github.repo_of("https://ghe.example.org/o/r.git", "ghe.example.org") == "o/r"
    ghe = providers.for_remote("https://ghe.example.org/o/r.git", "github", api="https://ghe.example.org/api/v3")
    assert isinstance(ghe, github.GitHub) and ghe.repo == "o/r"
    with pytest.raises(providers.ProviderError, match="not a GitHub repository"):
        providers.for_remote("/srv/r.git", "github")
    with pytest.raises(providers.ProviderError, match="one of github, git"):
        providers.for_remote("/srv/r.git", "svn")


def test_a_capability_the_provider_lacks_is_reported_never_skipped():
    plain = providers.for_remote("/srv/r.git")
    assert isinstance(plain, PlainGit) and plain.group == "plain" and not plain.capabilities
    assert plain.describe() == "git (plain): none of the host capabilities"
    for call, capability in (
        (lambda: plain.open_pull_request("main", "t", "t", "b"), providers.PULL_REQUESTS),
        (lambda: plain.find_pull_request("t"), providers.PULL_REQUESTS),
        (lambda: plain.checks("abc"), providers.REQUIRED_CHECKS),
        (lambda: plain.merge("1", "abc"), providers.MERGE),
        (lambda: plain.protect("main", "catalyst"), providers.BRANCH_PROTECTION),
        (plain.archive, providers.ARCHIVE),
        (lambda: plain.require(providers.REVIEWS), providers.REVIEWS),
    ):
        with pytest.raises(providers.CapabilityError) as caught:
            call()
        assert (caught.value.provider, caught.value.capability) == ("git", capability)


def test_github_declares_every_capability_and_sends_its_token():
    gh, rec = provider({("GET", "/pulls/3"): (200, {"merged": False, "state": "open"})})
    assert gh.group == "full" and all(gh.can(c) for c in providers.CAPABILITIES)
    assert gh.pull_request_state("3") == "open"
    headers = rec.calls[0][3]
    assert headers["Authorization"] == "Bearer t0k" and headers["X-GitHub-Api-Version"] == github.API_VERSION


def test_github_opens_finds_reads_and_merges_pull_requests():
    gh, rec = provider(
        {
            ("GET", "/pulls?state=open&head=o:topic"): (200, [{"number": 4, "html_url": "https://h/pull/4"}]),
            ("GET", "/pulls?state=open&head=o:other"): (200, []),
            ("POST", "/pulls"): (201, {"number": 5, "html_url": "https://h/pull/5"}),
            ("GET", "/pulls/5/reviews"): (200, [{"user": {"login": "ada"}, "state": "APPROVED"}]),
            ("PUT", "/pulls/5/merge"): (200, {"merged": True}),
        }
    )
    assert gh.find_pull_request("topic") == providers.Opened("4", "https://h/pull/4")
    assert gh.find_pull_request("other") is None
    assert gh.open_pull_request("criterion", "other", "t", "b") == providers.Opened("5", "https://h/pull/5")
    assert rec.calls[-1][2] == {"title": "t", "head": "other", "base": "criterion", "body": "b"}
    assert gh.reviews("5") == [{"user": "ada", "state": "APPROVED"}]
    gh.merge("5", "abc")
    assert rec.calls[-1][:3] == ("PUT", "/pulls/5/merge", {"merge_method": "merge", "sha": "abc"})


@pytest.mark.parametrize(
    ("runs", "state"),
    [
        ([], "pending"),
        ([{"status": "in_progress", "conclusion": None}], "pending"),
        (
            [{"status": "completed", "conclusion": "success"}, {"status": "completed", "conclusion": "timed_out"}],
            "failure",
        ),
        (
            [{"status": "completed", "conclusion": "success"}, {"status": "completed", "conclusion": "skipped"}],
            "success",
        ),
    ],
)
def test_github_combines_a_commits_checks_and_none_is_never_a_pass(runs, state):
    gh, _ = provider({("GET", "/commits/abc/check-runs"): (200, {"check_runs": runs})})
    assert gh.checks("abc") == state


def test_github_protects_a_branch_after_saying_what_it_will_send():
    gh, rec = provider({("PUT", "/branches/criterion/protection"): (200, {})})
    plan = gh.protection_plan("criterion", "catalyst")
    assert plan.startswith("PUT repos/o/r/branches/criterion/protection:\n") and not rec.calls
    assert json.loads(plan.split("\n", 1)[1]) == github.protection_payload("catalyst")
    assert gh.protect("criterion", "catalyst") == (
        "protected o/r:criterion — pull requests required, status check 'catalyst' required"
    )
    assert rec.calls[0][2]["required_status_checks"]["contexts"] == ["catalyst"]


def test_a_refusal_names_the_request_and_what_github_said():
    gh, _ = provider({("POST", "/pulls"): (422, {"message": "Validation Failed"})})
    with pytest.raises(providers.ProviderError, match=r"GitHub POST /pulls: 422 Validation Failed"):
        gh.open_pull_request("criterion", "t", "t", "b")
    with pytest.raises(providers.ProviderError, match="needs a token"):
        github.TokenCall("")


def test_gh_api_carries_the_persons_login_and_its_errors(monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda name: "/usr/bin/gh")
    seen = []

    def run(cmd, input=None):
        seen.append((cmd, input))
        if cmd[3] == "PATCH":
            return subprocess.CompletedProcess(cmd, 1, '{"message": "Must have admin rights"}', "gh: (HTTP 403)\n")
        return subprocess.CompletedProcess(cmd, 0, '{"merged": true}', "")

    gh = github.GitHub("o/r", github.GhCall("ghe.example.org", run=run))
    assert gh.pull_request_state("1") == "merged"
    cmd, sent = seen[0]
    assert cmd[:5] == ["gh", "api", "--method", "GET", "repos/o/r/pulls/1"] and sent is None
    assert cmd[-2:] == ["--hostname", "ghe.example.org"]
    with pytest.raises(providers.ProviderError, match="GitHub PATCH : 403 Must have admin rights"):
        gh.archive()
    assert json.loads(seen[-1][1]) == {"archived": True} and "--input" in seen[-1][0]
    monkeypatch.setattr(github.shutil, "which", lambda name: None)
    with pytest.raises(providers.ProviderError, match="`gh` is not installed"):
        gh.pull_request_state("1")


def test_nothing_outside_the_providers_calls_a_hosts_tool_or_api():
    """REQ-000125 Requirement 1: no code outside `catalyst.providers` runs `gh` or calls a host's REST API."""
    host_call = re.compile(r"""\[\s*["']gh["']|api\.github\.com|gitlab\.com/api|api\.bitbucket\.org""")
    offenders = [
        str(path.relative_to(SCRIPTS))
        for path in (SCRIPTS / "catalyst").rglob("*.py")
        if "providers" not in path.parts and host_call.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
