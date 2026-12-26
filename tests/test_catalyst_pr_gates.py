"""Pull requests as gates (REQ-000125 Requirements 6 and 7, fw-STRUCTURE-000031): the modules' default rules,
the project's changes in `IAM/gates.json`, `check` on malformed rules, and `catalyst gate` over commits."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime

import pytest

import schema_check
from catalyst import check, gates, journal, pr_gates, signals
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, USERID, make_project, write
from test_catalyst_edit import _project as _templated

DEFAULTS = """
pull_requests:
  block:
    - id: cites-an-artifact
      check: cites
    - id: no-finished-item
      check: cited-state
      types: [ITEM]
      states: [Done]
  propose:
    - id: item-done
      type: ITEM
      to: Done
"""
ITEM = f"ITEM-000001-{USERID}"
RULE = f"br-AUTH-000001-{USERID}"


@pytest.fixture
def project(tmp_path):
    project = make_project(tmp_path, git=True)
    write(project / ".criterion" / "modules" / "example-process" / "module.yaml", MODULE_YAML + DEFAULTS)
    return project


def _gates_json(project, section):
    write(project / ".criterion" / gates.GATES, json.dumps({"pull_requests": section}))


def _commit(repo, message, name="f.txt", when=None):
    (repo / name).write_text(message, encoding="utf-8")
    env = {**os.environ, **({"GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when} if when else {})}
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", message], check=True, capture_output=True, env=env)


def test_the_modules_defaults_are_the_rules_with_no_file(project):
    found = pr_gates.rules(load(project))
    assert found.problems == []
    assert [(r.id, r.check, r.source) for r in found.block] == [
        ("cites-an-artifact", "cites", "module:example-process"),
        ("no-finished-item", "cited-state", "module:example-process"),
    ]
    assert [(r.type, r.to) for r in found.propose] == [("ITEM", "Done")]
    assert found.block[1].describe() == "no-finished-item: no cited artifact (ITEM) is Done (module:example-process)"


def test_the_project_replaces_adds_and_turns_off_defaults_and_keeps_only_its_changes(project):
    _gates_json(
        project,
        {
            "block": [{"id": "no-finished-item", "check": "cited-state", "states": ["Done"]}],
            "propose": [{"id": "item-reopened", "type": "ITEM", "to": "Open"}],
            "off": ["cites-an-artifact", "item-done"],
        },
    )
    dep = load(project)
    found = pr_gates.rules(dep)
    assert found.problems == [] and gates.problems(dep, load_corpus(dep)) == []
    assert [(r.id, r.types, r.source) for r in found.block] == [("no-finished-item", (), "project")]
    assert [(r.id, r.source) for r in found.propose] == [("item-reopened", "project")]


@pytest.mark.parametrize(
    ("section", "problem"),
    [
        ({"block": [{"id": "x", "check": "vibes"}]}, "`check` is one of cites, cited-state"),
        ({"block": [{"id": "x", "check": "cited-state", "types": ["NOPE"], "states": ["Done"]}]}, "NOPE not declared"),
        ({"block": [{"id": "x", "check": "cited-state", "states": ["Shipped"]}]}, "Shipped is not a state"),
        ({"block": [{"id": "x", "check": "cited-state"}]}, "names its `states`"),
        ({"block": [{"id": "x", "check": "cites", "states": ["Done"]}]}, "takes no `types` or `states`"),
        ({"propose": [{"id": "x", "type": "ITEM", "to": "Gone"}]}, "'Gone' is not a Item state"),
        ({"off": ["never-declared"]}, "never-declared is no module's default rule"),
        ({"block": [{"id": "a", "check": "cites"}, {"id": "a", "check": "cites"}]}, "`id` a is declared twice"),
        ({"merge": []}, "no merge (only block, propose, off)"),
    ],
)
def test_check_reports_malformed_rules(project, section, problem):
    _gates_json(project, section)
    errors = check.run(load(project)).errors
    assert any(e.startswith("pull-request gates: ") and problem in e for e in errors), errors


def test_a_modules_malformed_default_is_reported_too(project):
    write(
        project / ".criterion" / "modules" / "example-process" / "module.yaml",
        MODULE_YAML + "\npull_requests:\n  propose:\n    - id: odd\n      type: GHOST\n      to: Done\n",
    )
    assert pr_gates.problems(load(project)) == [
        "module example-process pull_requests.propose[1] odd: type 'GHOST' is not declared"
    ]


@pytest.fixture
def lived(tmp_path, monkeypatch, capsys):
    """The project with module defaults, an item created and then closed, both journaled."""
    project = _templated(tmp_path)
    write(project / ".criterion" / "modules" / "example-process" / "module.yaml", MODULE_YAML + DEFAULTS)
    subprocess.run(["git", "-C", str(project / ".criterion"), "add", "-A"], check=True, capture_output=True)
    monkeypatch.chdir(project)
    fields = ["--field", f"Targets={RULE}", "--field", "Domain=AUTH"]
    assert main(["new", "ITEM", "--title", "Second", "--as", "ada", *fields, "--intent", "a second item"]) == 0
    item = capsys.readouterr().out.split()[0]
    assert main(["status", "set", item, "Done", "--as", "ada", "--intent", "finished"]) == 0
    capsys.readouterr()
    return project, item


def test_gate_names_each_commit_and_rule_it_breaks(lived, capsys):
    project, item = lived
    _commit(project, f"feat({item[:11]}): before the item existed", when="2000-01-01T00:00:00Z")
    _commit(project, "chore: tidy", "g.txt")
    assert main(["--project", str(project), "gate", "HEAD~2..HEAD"]) == 0
    assert "2 commit(s) checked against cites-an-artifact, no-finished-item, 0 breach(es)" in capsys.readouterr().out

    _commit(project, f"feat({item[:11]}): after it was closed", "h.txt", when="2099-01-01T00:00:00Z")
    _commit(project, "no reference at all", "i.txt")
    assert main(["--project", str(project), "gate", "HEAD~4..HEAD"]) == 1
    out = capsys.readouterr().out
    assert f"after it was closed': no-finished-item: cites {item}, which was Done when the commit was made" in out
    assert "before the item existed" not in out  # judged by what it cited then: nothing was written yet
    assert "'no reference at all': cites-an-artifact: cites no artifact or rule ID" in out
    assert "'chore: tidy'" not in out  # a chore cites nothing, and breaks nothing
    assert "catalyst gate FAILED: 4 commit(s) checked" in out and "2 breach(es)" in out

    assert main(["--project", str(project), "gate", "HEAD~4..HEAD", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert schema_check.problems(report, schema_check.load("gate")) == []
    assert report["passed"] is False and report["checked"] == 4
    assert sorted(b["rule"] for b in report["breaches"]) == ["cites-an-artifact", "no-finished-item"]


def test_an_acknowledged_break_fails_until_a_holder_of_the_rule_grant_settles_it(lived, capsys):
    """BUG-000077: the gate reads a commit's `Catalyst-Ack:` but fails on it until the break is settled, and
    `signal settle` can settle a break only the commit's own message carries (no monitor ran)."""
    project, item = lived
    message = (
        f"feat({item}): after it was closed, again {item[:11]}\n\n"
        "Catalyst-Ack: closed before the commit\n"
        f"Catalyst-Break: 1 [no-finished-item] cites {item}, which was Done\n"
    )
    _commit(project, message, "h.txt", when="2099-01-01T00:00:00Z")
    sha = subprocess.run(
        ["git", "-C", str(project), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 1
    out = capsys.readouterr().out
    assert out.count("ERROR") == 1  # cited in full and by its short ID: one breach
    assert "acknowledged (closed before the commit)" in out and f"catalyst signal settle {sha[:10]}" in out

    settle = ["--project", str(project), "signal", "settle", sha[:10], "--as", "ada", "--intent", "closed first"]
    assert main([*settle, "--how", "dismiss"]) == 0
    capsys.readouterr()
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 0
    out = capsys.readouterr().out
    assert f"SETTLED {sha[:10]}" in out and "0 breach(es), 1 settled" in out
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert schema_check.problems(report, schema_check.load("gate")) == []
    assert report["passed"] is True
    assert report["breaches"][0]["settled"] == "dismiss"
    assert report["breaches"][0]["acknowledged"] == "closed before the commit"


def test_a_break_settled_by_code_still_fails_the_gate(lived, capsys):
    """Only a holder of the rule grant (`rule`, `dismiss`) clears a break for the gate: `code` says a later commit
    fixed it, which leaves the breaking commit in the pull request."""
    project, item = lived
    message = (
        f"feat({item}): after it was closed\n\nCatalyst-Break: 1 [no-finished-item] cites {item}, which was Done\n"
    )
    _commit(project, message, "h.txt", when="2099-01-01T00:00:00Z")
    settle = ["--project", str(project), "signal", "settle", "HEAD", "--as", "ada", "--intent", "fixed later"]
    assert main([*settle, "--how", "code", "--by", "abc1234"]) == 0
    capsys.readouterr()
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 1
    assert "1 breach(es)" in capsys.readouterr().out


def _signal_entries(project):
    return [e for _, e, _ in journal.read(load(project)) if e and e.get("action") in ("signal", "settle")]


def test_a_break_only_the_gate_finds_is_settled_by_a_holder_of_the_rule_grant(lived, capsys):
    """BUG-000105: a commit that breaks a gate rule and carries no trailer (no hook ran) could not be settled, so
    its pull request failed for good. `code` never clears a break for the gate, so it records nothing."""
    project, item = lived
    _commit(project, f"feat({item}): after it was closed", "h.txt", when="2099-01-01T00:00:00Z")
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 1
    settle = ["--project", str(project), "signal", "settle", "HEAD", "--as", "ada", "--intent", "closed first"]
    before = _signal_entries(project)
    assert main([*settle, "--how", "code", "--by", "abc1234"]) == 1
    assert "no warning or break waits" in capsys.readouterr().err
    assert _signal_entries(project) == before

    assert main([*settle, "--how", "dismiss"]) == 0
    assert "1 signal(s)" in capsys.readouterr().out
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 0
    assert "0 breach(es), 1 settled" in capsys.readouterr().out
    assert signals.waiting(load(project)) == []
    assert main([*settle, "--how", "dismiss"]) == 1  # settled once: nothing is recorded again
    assert len(_signal_entries(project)) == len(before) + 2


def test_a_commit_the_gate_passes_has_nothing_to_settle(lived, capsys):
    project, _ = lived
    _commit(project, f"feat({RULE}): fine", "h.txt")
    before = _signal_entries(project)
    settle = ["--project", str(project), "signal", "settle", "HEAD", "--as", "ada", "--intent", "none"]
    assert main([*settle, "--how", "dismiss"]) == 1
    assert "no warning or break waits" in capsys.readouterr().err
    assert _signal_entries(project) == before


def test_whoever_lacks_the_rule_grant_records_and_settles_nothing(lived, monkeypatch, capsys):
    project, item = lived
    _commit(project, f"feat({item}): after it was closed", "h.txt", when="2099-01-01T00:00:00Z")
    before = _signal_entries(project)
    monkeypatch.setattr(signals, "holds_rule_grant", lambda user: False)
    settle = ["--project", str(project), "signal", "settle", "HEAD", "--as", "ada", "--intent", "mine"]
    assert main([*settle, "--how", "dismiss"]) == 1
    assert "does not hold the rule grant" in capsys.readouterr().err
    assert _signal_entries(project) == before


def test_a_break_found_after_a_warning_was_settled_waits_for_its_own_decision(lived, capsys):
    """A signal is settled by its commit and index: a later record of the same commit starts after the earlier one,
    so settling the warning never settles the break (BUG-000105)."""
    project, item = lived
    message = f"feat({item}): after it was closed\n\nCatalyst-Warning: 0 [X] looks odd\n"
    _commit(project, message, "h.txt", when="2099-01-01T00:00:00Z")
    settle = ["--project", str(project), "signal", "settle", "HEAD", "--as", "ada", "--how", "dismiss"]
    assert main([*settle, "--intent", "the warning is fine"]) == 0
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 1  # the break is not the warning

    sha = signals.recorded(load(project))[-1].commit
    signals.add(load(project), load_corpus(load(project)), sha, "warning", "a review's", "Y", "ada")
    assert [(w.index, w.signal.subject) for w in signals.waiting(load(project))] == [(1, "Y")]
    assert main([*settle, "--intent", "the review's is fine too"]) == 0
    assert main([*settle, "--intent", "closed before its commit"]) == 0
    assert [(w.index, w.signal.subject) for w in signals.recorded(load(project))] == [
        (0, "X"),
        (1, "Y"),
        (2, "no-finished-item"),
    ]
    capsys.readouterr()
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 0


def test_an_artifact_is_judged_by_its_status_when_the_commit_was_made(project, monkeypatch):
    from catalyst import journal

    dep = load(project)
    art = load_corpus(dep).artifacts[ITEM][0]
    path = journal.WC + art.file.relative_to(dep.root).as_posix()
    blobs = {"open": b"| **Status** | Open |\n", "done": b"| **Status** | `Done` |\n"}
    entries = [
        {"timestamp": "2026-01-01T10:00:00Z", "files": [{"path": path, "after": "open"}]},
        {"timestamp": "2026-01-02T10:00:00Z", "files": [{"path": "other.md", "after": "x"}]},
        {"timestamp": "2026-01-03T10:00:00Z", "files": [{"path": path, "after": "done"}]},
    ]
    monkeypatch.setattr(journal, "read", lambda dep: [(None, e, None) for e in entries])
    at = pr_gates.StatusAt(dep, blob=blobs.get)
    moment = datetime.fromisoformat
    assert at.status(art, moment("2025-12-31T00:00:00+00:00")) is None  # not written yet
    assert at.status(art, moment("2026-01-02T00:00:00+00:00")) == "Open"
    assert at.status(art, moment("2026-01-03T10:00:00+00:00")) == "Done"  # the change's own second counts
    assert at.status(art, moment("2026-01-03T12:00:00+02:00")) == "Done"  # 10:00 UTC: time zones compare
    assert pr_gates.status_in("no table") is None


def test_gate_refuses_while_the_rules_are_malformed_and_lists_them(project, capsys):
    assert main(["--project", str(project), "gate", "--rules", "--json"]) == 0
    assert schema_check.problems(json.loads(capsys.readouterr().out), schema_check.load("gate-rules")) == []
    assert main(["--project", str(project), "gate", "--rules"]) == 0
    out = capsys.readouterr().out
    assert "item-done: a merge proposes ITEM → Done, for its owner to confirm (module:example-process)" in out
    _gates_json(project, {"off": ["nope"]})
    _commit(project, "chore: tidy")
    assert main(["--project", str(project), "gate", "HEAD~1..HEAD"]) == 1
    assert "pull-request rules are malformed" in capsys.readouterr().out
    assert main(["--project", str(project), "gate", "--rules", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["problems"] == [
        "IAM/gates.json pull_requests.off: nope is no module's default rule"
    ]


def test_a_gates_file_still_needs_one_of_its_sections(project):
    write(project / ".criterion" / gates.GATES, json.dumps({}))
    dep = load(project)
    assert gates.problems(dep, load_corpus(dep)) == ['IAM/gates.json: a "gates" list is expected']


def test_a_gates_file_of_both_sections_matches_the_schema():
    doc = {
        "gates": [{"id": "item-done", "covers": {"type": "ITEM", "to": "Done"}, "approvals": 1, "role": "Reviewer"}],
        "pull_requests": {
            "block": [{"id": "no-finished-item", "check": "cited-state", "types": ["ITEM"], "states": ["Done"]}],
            "propose": [{"id": "item-done", "type": "ITEM", "to": "Done"}],
            "off": ["cites-an-artifact"],
        },
    }
    kernel = json.loads(
        (schema_check.SPEC.parent / "framework" / "kernel" / "schemas" / "gates.schema.json").read_text()
    )
    assert schema_check.problems(doc, kernel) == []
    assert schema_check.problems({"pull_requests": {"block": [{"id": "x", "check": "vibes"}]}}, kernel) != []


def test_protect_makes_the_gate_a_required_check_after_the_owners_yes(project, monkeypatch, capsys):
    """REQ-000125 Requirement 6: the product's provider protects its main branch with `catalyst-gate` required."""
    from catalyst import providers
    from test_catalyst_providers import Recorded

    subprocess.run(["git", "-C", str(project), "branch", "-M", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(project), "remote", "add", "origin", "/srv/plain.git"], check=True)
    assert main(["--project", str(project), "gate", "--protect"]) == 1
    assert "the git provider cannot do branch-protection" in capsys.readouterr().err

    subprocess.run(["git", "-C", str(project), "remote", "set-url", "origin", "git@github.com:o/r.git"], check=True)
    rec = Recorded({("PUT", "/branches/main/protection"): (200, {})})
    real = providers.for_remote
    monkeypatch.setattr(
        providers, "for_remote", lambda url, *a, **kw: real(url, token="t", api="https://api", transport=rec)
    )
    assert main(["--project", str(project), "gate", "--protect"]) == 3  # the preview: nothing sent
    said = capsys.readouterr().out
    assert "protect the product's main on github (git@github.com:o/r.git)" in said and "'catalyst-gate'" in said
    assert "need not hold its tip (--up-to-date to require it)" in said and '"strict": false' in said
    assert rec.calls == []
    assert main(["--project", str(project), "gate", "--protect", "--yes"]) == 0
    assert capsys.readouterr().out.strip().endswith("status check 'catalyst-gate' required")
    # BUG-000076: an up-to-date branch is not required unless asked for
    assert rec.calls[0][2]["required_status_checks"] == {"strict": False, "contexts": [pr_gates.GATE_CHECK]}
    assert main(["--project", str(project), "gate", "--protect", "--up-to-date"]) == 3
    assert "must hold its tip (--up-to-date)" in capsys.readouterr().out
    assert main(["--project", str(project), "gate", "--protect", "--up-to-date", "--yes"]) == 0
    assert capsys.readouterr().out.strip().endswith("branches up to date")
    assert rec.calls[-1][2]["required_status_checks"]["strict"] is True
