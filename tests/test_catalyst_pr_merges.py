"""Gate (ii) of design 35 §4 (REQ-000125 Requirement 5, fw-STRUCTURE-000031): a merge on the product's main branch
proposes, for each artifact its commits cite, the move the propose rules give; the inbox lists it for the artifact's
owner, who confirms it with `status set` or declines it, journaled, and nothing moves without them."""

from __future__ import annotations

import json
import subprocess

import pytest

import schema_check
from catalyst import inbox, pr_merges
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, USERID, journal_entries, write
from test_catalyst_edit import _project as _templated
from test_catalyst_pr_gates import DEFAULTS

RULE = f"br-AUTH-000001-{USERID}"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _merge(project, item, message):
    """A pull request's branch with one commit citing `item`, merged into main with a merge commit."""
    branch = f"topic-{len(_git(project, 'log', '--format=%H').split())}"
    _git(project, "checkout", "-q", "-b", branch)
    (project / f"{branch}.txt").write_text(message, encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", f"feat({item}): {message}")
    _git(project, "checkout", "-q", "main")
    _git(project, "merge", "-q", "--no-ff", "-m", f"Merge {branch}", branch)
    return _git(project, "rev-parse", "HEAD")


@pytest.fixture
def merged(tmp_path, monkeypatch, capsys):
    """A project reading its whole history (`journal_since: ""`), an open item, and one merge citing it."""
    project = _templated(tmp_path)
    crit = project / ".criterion"
    write(crit / "modules" / "example-process" / "module.yaml", MODULE_YAML + DEFAULTS)
    pointer = json.loads((project / "app.catalyst").read_text())
    write(project / "app.catalyst", json.dumps({**pointer, "journal_since": ""}))
    users = json.loads((crit / "IAM" / "users" / "users.json").read_text())
    users["users"].append(
        {"name": "Bob", "git_username": "bob", "roles": ["Admin"], "active": True, "userid": "Bb12Cd34"}
    )
    write(crit / "IAM" / "users" / "users.json", json.dumps(users))
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "chore: setup")
    _git(project, "branch", "-M", "main")
    monkeypatch.chdir(project)
    fields = ["--field", f"Targets={RULE}", "--field", "Domain=AUTH"]
    assert main(["new", "ITEM", "--title", "Second", "--as", "ada", *fields, "--intent", "a second item"]) == 0
    item = capsys.readouterr().out.split()[0]
    merge = _merge(project, item, "the work")
    return project, item, merge


def _proposals(project):
    dep = load(project)
    return pr_merges.proposals(dep, load_corpus(dep))


def test_a_merge_proposes_the_move_and_the_inbox_lists_it_for_the_owner(merged, capsys):
    project, item, merge = merged
    (p,) = _proposals(project)
    assert (p.merge, p.artifact, p.status, p.to, p.rule, p.owner) == (
        merge,
        item,
        "Open",
        "Done",
        "item-done",
        "Ada Lovelace",
    )
    assert p.settle() == [
        f"catalyst status set {item} Done --intent <why>",
        f"catalyst gate --decline {merge[:10]} {item} --intent <why>",
    ]
    dep = load(project)
    found = inbox.inbox(dep, load_corpus(dep))
    assert schema_check.problems(found, schema_check.load("inbox")) == []
    (listed,) = [i for i in found["items"] if i["kind"] == "merge-proposal"]
    assert (
        listed["id"] == item
        and listed["evidence"]["owner"] == "Ada Lovelace"
        and found["counts"]["merge-proposal"] == 1
    )
    assert main(["gate", "--proposals", "--json"]) == 0
    listing = json.loads(capsys.readouterr().out)
    assert schema_check.problems(listing, schema_check.load("gate-proposals")) == []
    assert listing["proposals"][0]["artifact"] == item
    assert load_corpus(load(project)).artifacts[item][0].get("Status") == "Open"  # nothing moved


def test_the_owner_confirms_and_the_proposal_is_gone(merged, capsys):
    project, item, _ = merged
    assert main(["status", "set", item, "Done", "--as", "ada", "--intent", "the merge finished it"]) == 0
    assert _proposals(project) == []


def test_only_the_owner_declines_once_journaled_and_another_merge_proposes_again(merged, capsys):
    project, item, merge = merged
    assert main(["gate", "--decline", merge[:10], item, "--as", "bob", "--intent", "not mine to decline"]) == 1
    assert "only they confirm or decline" in capsys.readouterr().err
    assert main(["gate", "--decline", merge[:10], item, "--intent", "not done yet"]) == 1
    capsys.readouterr()
    assert main(["gate", "--decline", merge[:10], item, "--as", "ada", "--intent", "more work follows"]) == 0
    assert "proposes" in capsys.readouterr().out
    entry = journal_entries(project / ".criterion")[-1]
    assert (entry["merge"], entry["merge_rule"], entry["merge_decision"]) == (merge, "item-done", "declined")
    assert entry["artifact"] == item and entry["command"] == pr_merges.DECLINE_COMMAND
    assert _proposals(project) == []  # that merge never proposes it again
    assert main(["gate", "--decline", merge[:10], item, "--as", "ada", "--intent", "again"]) == 1
    capsys.readouterr()
    second = _merge(project, item, "the rest")
    assert [p.merge for p in _proposals(project)] == [second]


def test_no_baseline_no_proposal_and_a_bad_branch_says_why(merged, capsys):
    project, _, _ = merged
    pointer = json.loads((project / "app.catalyst").read_text())
    pointer.pop("journal_since")
    write(project / "app.catalyst", json.dumps(pointer))
    assert _proposals(project) == []
    write(project / "app.catalyst", json.dumps({**pointer, "journal_since": ""}))
    assert main(["gate", "--proposals", "--branch", "no-such-branch"]) == 1
    assert "catalyst:" in capsys.readouterr().err


class FakeProvider:
    """A provider listing merged pull requests, as `merged_pull_requests` returns them."""

    def __init__(self, merged):
        self.merged, self.asked = merged, []

    def merged_pull_requests(self, base, limit=50):
        self.asked.append(base)
        return self.merged


def test_a_squash_merge_the_provider_lists_proposes_too_and_only_once(merged):
    from catalyst.providers import Merged

    project, item, merge = merged
    (project / "squash.txt").write_text("squashed", encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "Squashed work (#7)")  # a squash commit: its message cites nothing
    squash = _git(project, "rev-parse", "HEAD")
    fake = FakeProvider(
        [
            Merged("7", "u7", "Squashed work", squash, (f"feat({item}): the squashed commit",)),
            Merged("8", "u8", "Not fetched", "0" * 40, (f"feat({item}): unseen",)),
            Merged("9", "u9", "Also a merge commit", merge, (f"feat({item}): counted once",)),
        ]
    )
    dep = load(project)
    found = pr_merges.proposals(dep, load_corpus(dep), provider=fake)
    assert fake.asked == ["main"]
    assert [p.merge for p in found] == [merge, squash]  # the merge commit once, then the squash
    assert found[1].subject == "Squashed work (#7)"
    assert pr_merges.proposals(dep, load_corpus(dep)) == found[:1]  # without the provider: the history alone
