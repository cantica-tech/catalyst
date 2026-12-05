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
    with pytest.raises(providers.ProviderError, match="one of github, gitlab, forgejo, git"):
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
        "protected o/r:criterion — pull requests required, status check 'catalyst' required, branches up to date"
    )
    assert rec.calls[0][2]["required_status_checks"] == {"strict": True, "contexts": ["catalyst"]}


def test_each_provider_requires_an_up_to_date_branch_only_when_asked():
    """BUG-000076: whether a pull request's branch must hold the protected branch's tip is the caller's choice."""
    from catalyst.providers.forgejo import protection
    from catalyst.providers.gitlab import UP_TO_DATE_ELSEWHERE

    assert github.protection_payload("c", up_to_date=False)["required_status_checks"] == {
        "strict": False,
        "contexts": ["c"],
    }
    gh, rec = provider({("PUT", "/branches/main/protection"): (200, {})})
    assert '"strict": false' in gh.protection_plan("main", "c", up_to_date=False)
    assert gh.protect("main", "c", up_to_date=False).endswith("status check 'c' required")
    assert rec.calls[0][2]["required_status_checks"]["strict"] is False

    assert protection("main", "c", up_to_date=False)["block_on_outdated_branch"] is False
    assert protection("main", "c")["block_on_outdated_branch"] is True

    gl, _ = gitlab({})
    assert UP_TO_DATE_ELSEWHERE in gl.protection_plan("main", "c", up_to_date=True)
    assert UP_TO_DATE_ELSEWHERE not in gl.protection_plan("main", "c", up_to_date=False)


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


# --- GitLab ------------------------------------------------------------------------------------------------------
class RecordedAt(Recorded):
    """A recorded REST server whose repository endpoints sit below `prefix`."""

    def __init__(self, prefix: str, answers: dict):
        super().__init__(answers)
        self.prefix = prefix

    def __call__(self, method, url, headers, body):
        path = url.split(self.prefix, 1)[1]
        self.calls.append((method, path, body, headers))
        return self.answers.get((method, path), (404, {"message": "404 Not Found"}))


GROUP = "/projects/g%2Fsub%2Fr"


def gitlab(answers: dict, url: str = "git@gitlab.com:g/sub/r.git", api: str | None = None):
    rec = RecordedAt(GROUP, answers)
    gl = providers.for_remote(url, "gitlab", token="glpat", api=api, transport=rec)
    from catalyst.providers.gitlab import GitLab

    assert isinstance(gl, GitLab)
    return gl, rec


def test_gitlab_is_read_from_its_host_and_a_self_hosted_one_is_named(monkeypatch):
    from catalyst.providers import gitlab as gitlab_mod

    assert providers.detect("git@gitlab.com:g/sub/r.git") == "gitlab"
    assert providers.detect("https://gitlab.com/g/r") == "gitlab"
    assert gitlab_mod.project_of("ssh://git@git.corp:2222/g/sub/r.git", "git.corp") == "g/sub/r"
    answers = {("GET", "/merge_requests/1"): (200, {"state": "locked"})}
    gl, rec = gitlab(answers, "https://git.corp/g/sub/r.git", "https://git.corp/api/v4")
    assert gl.pull_request_state("1") == "closed"
    assert rec.calls[0][3]["PRIVATE-TOKEN"] == "glpat"
    with pytest.raises(providers.ProviderError, match=r"not a GitLab project on gitlab\.com"):
        providers.for_remote("https://git.corp/g/r.git", "gitlab", token="t")
    monkeypatch.delenv("GITLAB_TOKEN", raising=False)
    monkeypatch.setattr(gitlab_mod.shutil, "which", lambda name: None)
    no_login = providers.for_remote("git@gitlab.com:g/r.git")
    with pytest.raises(providers.ProviderError, match=r"GITLAB_TOKEN.*`glab`"):
        no_login.find_pull_request("t")


def test_gitlab_merge_requests_reviews_checks_and_merge():
    gl, rec = gitlab(
        {
            ("GET", "/merge_requests?state=opened&source_branch=landing%2Fx"): (200, []),
            ("POST", "/merge_requests"): (201, {"iid": 9, "web_url": "https://gitlab.com/g/sub/r/-/merge_requests/9"}),
            ("GET", "/merge_requests/9"): (200, {"state": "merged"}),
            ("GET", "/merge_requests/9/approvals"): (200, {"approved_by": [{"user": {"username": "ada"}}]}),
            ("GET", "/repository/commits/abc/statuses"): (200, [{"status": "success"}, {"status": "running"}]),
            ("GET", "/repository/commits/bad/statuses"): (200, [{"status": "success"}, {"status": "failed"}]),
            ("PUT", "/merge_requests/9/merge"): (200, {}),
        }
    )
    assert gl.find_pull_request("landing/x") is None
    opened = gl.open_pull_request("criterion", "landing/x", "t", "b")
    assert opened == providers.Opened("9", "https://gitlab.com/g/sub/r/-/merge_requests/9")
    assert rec.calls[-1][2] == {
        "source_branch": "landing/x",
        "target_branch": "criterion",
        "title": "t",
        "description": "b",
    }
    assert gl.pull_request_state("9") == "merged"
    assert gl.reviews("9") == [{"user": "ada", "state": "APPROVED"}]
    assert gl.checks("abc") == "pending" and gl.checks("bad") == "failure"
    gl.merge("9", "abc")
    assert rec.calls[-1][:3] == ("PUT", "/merge_requests/9/merge", {"sha": "abc"})


def test_gitlab_protects_with_the_whole_pipeline_and_says_so():
    gl, rec = gitlab(
        {
            ("PUT", ""): (200, {}),
            ("GET", "/protected_branches/criterion"): (200, {"name": "criterion"}),
            ("DELETE", "/protected_branches/criterion"): (204, {}),
            ("POST", "/protected_branches"): (201, {}),
            ("POST", "/archive"): (201, {}),
        }
    )
    assert "not the check 'catalyst' alone" in gl.protection_plan("criterion", "catalyst") and not rec.calls
    assert "the pipeline must succeed" in gl.protect("criterion", "catalyst")
    assert [c[:2] for c in rec.calls] == [
        ("PUT", ""),
        ("GET", "/protected_branches/criterion"),
        ("DELETE", "/protected_branches/criterion"),
        ("POST", "/protected_branches"),
    ]
    assert rec.calls[0][2] == {"only_allow_merge_if_pipeline_succeeds": True}
    assert rec.calls[-1][2]["allow_force_push"] is False
    assert gl.archive() == "archived g/sub/r"


def test_glab_api_carries_the_persons_login(monkeypatch):
    from catalyst.providers import gitlab as gitlab_mod

    monkeypatch.setattr(gitlab_mod.shutil, "which", lambda name: "/usr/bin/glab")
    seen = []

    def run(cmd):
        body = Path(cmd[cmd.index("--input") + 1]).read_text() if "--input" in cmd else None
        seen.append((cmd, body))
        if cmd[3] == "POST":
            return subprocess.CompletedProcess(cmd, 1, '{"message": {"base": ["exists"]}}', "glab: 409 Conflict\n")
        return subprocess.CompletedProcess(cmd, 0, '{"state": "opened"}', "")

    gl = gitlab_mod.GitLab("g/r", gitlab_mod.GlabCall("git.corp", run=run))
    assert gl.pull_request_state("3") == "open"
    assert seen[0][0][:5] == ["glab", "api", "--method", "GET", "projects/g%2Fr/merge_requests/3"]
    assert seen[0][0][5:] == ["--hostname", "git.corp"] and seen[0][1] is None
    with pytest.raises(providers.ProviderError, match=r'GitLab POST /merge_requests: 409 \{"base": \["exists"\]\}'):
        gl.open_pull_request("main", "t", "t", "b")
    assert json.loads(seen[-1][1])["source_branch"] == "t"


# --- Forgejo / Gitea ---------------------------------------------------------------------------------------------
def forgejo(answers: dict, url: str = "http://localhost:3000/o/r.git", api: str = "http://localhost:3000/api/v1"):
    rec = RecordedAt("/repos/o/r", answers)
    fj = providers.for_remote(url, "forgejo", token="fj", api=api, transport=rec)
    from catalyst.providers.forgejo import Forgejo

    assert isinstance(fj, Forgejo)
    return fj, rec


def test_forgejo_is_read_from_codeberg_and_needs_a_token(monkeypatch):
    assert providers.detect("git@codeberg.org:o/r.git") == "forgejo"
    assert providers.detect("http://localhost:3000/o/r.git") == "git"  # self-hosted: named, never guessed
    fj, rec = forgejo({("GET", "/pulls/2"): (200, {"merged": False, "state": "closed"})})
    assert fj.pull_request_state("2") == "closed"
    assert rec.calls[0][3]["Authorization"] == "token fj"
    monkeypatch.delenv("FORGEJO_TOKEN", raising=False)
    monkeypatch.delenv("GITEA_TOKEN", raising=False)
    with pytest.raises(providers.ProviderError, match="Forgejo needs a token"):
        providers.for_remote("git@codeberg.org:o/r.git")
    monkeypatch.setenv("GITEA_TOKEN", "from-env")
    assert providers.for_remote("git@codeberg.org:o/r.git").can(providers.MERGE)


def test_forgejo_finds_its_own_branch_not_a_forks_and_merges():
    fj, rec = forgejo(
        {
            ("GET", "/pulls?state=open&limit=50&page=1"): (
                200,
                [
                    {"number": 1, "html_url": "u1", "head": {"ref": "topic", "repo": {"full_name": "fork/r"}}},
                    {"number": 2, "html_url": "u2", "head": {"ref": "topic", "repo": {"full_name": "o/r"}}},
                ],
            ),
            ("POST", "/pulls"): (201, {"number": 3, "html_url": "u3"}),
            ("GET", "/pulls/3/reviews"): (200, [{"user": {"login": "bob"}, "state": "REQUEST_CHANGES"}]),
            ("GET", "/commits/abc/status"): (200, {"statuses": [{"status": "success"}, {"status": "warning"}]}),
            ("GET", "/commits/new/status"): (200, {"state": "", "statuses": None}),
            ("POST", "/pulls/3/merge"): (200, {}),
        }
    )
    assert fj.find_pull_request("topic") == providers.Opened("2", "u2")
    assert fj.find_pull_request("other") is None
    assert fj.open_pull_request("criterion", "other", "t", "b") == providers.Opened("3", "u3")
    assert fj.reviews("3") == [{"user": "bob", "state": "REQUEST_CHANGES"}]
    assert fj.checks("abc") == "success" and fj.checks("new") == "pending"
    fj.merge("3", "abc")
    assert rec.calls[-1][:3] == ("POST", "/pulls/3/merge", {"Do": "merge", "head_commit_id": "abc"})


def test_forgejo_protects_by_creating_or_updating_its_rule():
    from catalyst.providers.forgejo import protection

    fj, rec = forgejo(
        {
            ("POST", "/branch_protections"): (201, {}),
            ("GET", "/branch_protections/main"): (200, {"rule_name": "main"}),
            ("PATCH", "/branch_protections/main"): (200, {}),
            ("PATCH", ""): (200, {}),
        }
    )
    assert fj.protection_plan("criterion", "catalyst").startswith("POST repos/o/r/branch_protections:")
    fj.protect("criterion", "catalyst")
    assert [c[:2] for c in rec.calls] == [("GET", "/branch_protections/criterion"), ("POST", "/branch_protections")]
    assert rec.calls[-1][2] == protection("criterion", "catalyst") and rec.calls[-1][2]["enable_push"] is False
    fj.protect("main", "catalyst")
    assert rec.calls[-1][:2] == ("PATCH", "/branch_protections/main")
    assert fj.archive() == "archived o/r" and rec.calls[-1][2] == {"archived": True}


def test_each_hosted_provider_lists_its_merged_pull_requests_with_their_commits():
    gh, _ = provider(
        {
            ("GET", "/pulls?state=closed&base=release%2F1&sort=updated&direction=desc&per_page=50"): (
                200,
                [
                    {"number": 3, "html_url": "u3", "title": "Squashed", "merged_at": "t", "merge_commit_sha": "s3"},
                    {"number": 4, "html_url": "u4", "title": "Closed unmerged", "merged_at": None},
                ],
            ),
            ("GET", "/pulls/3/commits?per_page=100"): (200, [{"commit": {"message": "feat(REQ-000001): a"}}]),
        }
    )
    assert gh.merged_pull_requests("release/1") == [
        providers.Merged("3", "u3", "Squashed", "s3", ("feat(REQ-000001): a",))
    ]
    gl, _ = gitlab(
        {
            ("GET", "/merge_requests?state=merged&target_branch=main&order_by=updated_at&sort=desc&per_page=50"): (
                200,
                [{"iid": 5, "web_url": "w5", "title": "MR", "squash_commit_sha": "q5", "merge_commit_sha": None}],
            ),
            ("GET", "/merge_requests/5/commits?per_page=100"): (200, [{"message": "fix(BUG-000002): b"}]),
        }
    )
    assert gl.merged_pull_requests("main") == [providers.Merged("5", "w5", "MR", "q5", ("fix(BUG-000002): b",))]
    fj, _ = forgejo(
        {
            ("GET", "/pulls?state=closed&sort=recentupdate&limit=50"): (
                200,
                [
                    {
                        "number": 6,
                        "html_url": "u6",
                        "title": "On main",
                        "merged": True,
                        "base": {"ref": "main"},
                        "merge_commit_sha": "m6",
                    },
                    {"number": 7, "html_url": "u7", "merged": True, "base": {"ref": "other"}, "merge_commit_sha": "m7"},
                ],
            ),
            ("GET", "/pulls/6/commits?limit=100"): (200, [{"commit": {"message": "c"}}]),
        }
    )
    assert fj.merged_pull_requests("main") == [providers.Merged("6", "u6", "On main", "m6", ("c",))]
    with pytest.raises(providers.CapabilityError):
        PlainGit("/srv/r.git").merged_pull_requests("main")
