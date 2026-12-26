"""Hand-made source changes onboarded on their own (fw-STRUCTURE-000035, 000036, fw-IDENTITY-000017; ADR-000051,
REQ-000129): catalyst's signals in a source commit's message — a commit-note always, its warnings and breaks — a
break stopping only a holder of the rule grant, the source's monitor (a Criterion Admin, an Admin or the jōshi)
onboarding new commits, and the warnings and breaks waiting until someone settles them."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

import schema_check
from catalyst import gates, inbox, provider, signals, trace
from catalyst.__main__ import main
from catalyst.corpus import load_corpus
from catalyst.deployment import load
from catalyst_fixtures import MODULE_YAML, USERID, journal_entries, make_project, write

ITEM = f"ITEM-000001-{USERID}"
BLOCK = {"block": [{"id": "no-finished-item", "check": "cited-state", "types": ["ITEM"], "states": ["Done"]}]}
ADMIN = {"name": "Ada", "git_username": "ada", "userid": USERID, "grants": ["cmd:*"], "roles": ["Admin"]}
DEV = {"name": "Dev", "git_username": "dev", "userid": "Dv12Cd34", "grants": ["cmd:create", "cmd:journal"], "roles": []}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A git-tracked project, its baseline the fixture's first commit, and a switch for who signs."""
    project = make_project(tmp_path, git=True)
    write(project / ".criterion" / "modules" / "example-process" / "module.yaml", MODULE_YAML)
    pointer = project / "app.catalyst"
    data = json.loads(pointer.read_text(encoding="utf-8"))
    data["journal_since"] = git(project, "rev-parse", "HEAD")
    pointer.write_text(json.dumps(data), encoding="utf-8")
    git(project, "add", "-A")
    git(project, "commit", "-q", "--no-verify", "-m", "chore: baseline")
    data["journal_since"] = git(project, "rev-parse", "HEAD")
    pointer.write_text(json.dumps(data), encoding="utf-8")
    git(project, "update-index", "--assume-unchanged", "app.catalyst")
    monkeypatch.chdir(project)
    who = {"now": ADMIN}
    monkeypatch.setattr(provider, "signer", lambda dep, as_user=None, transport=None: dict(who["now"]))
    return project, who


def _stage(project, name, text):
    write(project / name, text)
    git(project, "add", name)


def _hook(project, message):
    path = project / ".git" / "COMMIT_EDITMSG"
    path.write_text(message, encoding="utf-8")
    code = main(["--project", str(project), "hook", "commit-msg", str(path)])
    return code, path.read_text(encoding="utf-8")


# --- the trailers --------------------------------------------------------------------------------------------
def test_trailers_are_parsed_written_and_rewritten_without_touching_the_persons_text():
    sigs = [
        signals.Signal("note", "onboards 1 file(s): +a.py"),
        signals.Signal("break", "cites X, which was Done", "no-item"),
    ]
    message = signals.with_signals("Fix the login\n\nBody text.\n# git comment\n", sigs)
    assert message.splitlines()[:5] == [
        "Fix the login",
        "",
        "Body text.",
        "",
        "Catalyst-Note: -1 onboards 1 file(s): +a.py",
    ]
    assert "Catalyst-Break: 1 [no-item] cites X, which was Done" in message
    assert message.rstrip().endswith("# git comment")
    assert signals.parse(message) == sigs
    again = signals.with_signals(message, sigs[:1])  # catalyst rewrites only its own trailers
    assert signals.parse(again) == sigs[:1] and "Body text." in again
    assert signals.acknowledged("x\n\nCatalyst-Ack: known, fixed next sprint\n") == "known, fixed next sprint"


def test_a_commit_note_traces_a_commit_without_an_id():
    corpus = load_corpus(load(make_project_tmp()))
    assert trace.check_message("Tidy the README", corpus) is not None
    assert trace.check_message("Tidy the README\n\nCatalyst-Note: -1 onboards 1 file(s): ~README.md\n", corpus) is None


def make_project_tmp():
    import tempfile
    from pathlib import Path

    return make_project(Path(tempfile.mkdtemp()))


# --- the commit hook ---------------------------------------------------------------------------------------------
def test_the_hook_always_writes_a_note_for_a_source_change_and_lets_it_through(project):
    project, _ = project
    _stage(project, "src/app.py", "print('hi')\n")
    git(project, "rm", "-q", "--cached", "--ignore-unmatch", "nothing")
    code, message = _hook(project, "Add the app, by hand\n")
    assert code == 0
    assert "Catalyst-Note: -1 onboards 1 file(s): +src/app.py" in message
    assert signals.parse(message)[0].kind == "note"


def test_an_id_that_resolves_to_nothing_is_a_warning(project):
    project, _ = project
    _stage(project, "src/a.py", "x = 1\n")
    code, message = _hook(project, "Work on ITEM-000999\n")
    assert code == 0
    assert "Catalyst-Warning: 0 [ITEM-000999] is cited, but resolves to nothing in this deployment" in message


def test_a_break_stops_a_holder_of_the_rule_grant_until_acknowledged(project, capsys):
    project, _ = project
    write(project / ".criterion" / gates.GATES, json.dumps({"pull_requests": BLOCK}))
    item = project / ".criterion" / "items" / "ITEM-000001-first-item.md"
    item.write_text(item.read_text(encoding="utf-8").replace("| Open |", "| Done |"), encoding="utf-8")
    _stage(project, "src/b.py", "y = 2\n")
    code, message = _hook(project, f"More work on {ITEM}\n")
    assert code == 1
    assert f"Catalyst-Break: 1 [no-finished-item] cites {ITEM}, which was Done" in message
    err = capsys.readouterr().err
    assert "change the code" in err and "/rule" in err and "Catalyst-Ack" in err
    code, _ = _hook(project, message + "Catalyst-Ack: shipping the hotfix first\n")
    assert code == 0


def test_an_artifact_cited_in_full_and_by_its_short_id_is_one_break(project):
    """BUG-000077: the hook wrote one break per spelling of the same artifact."""
    project, _ = project
    write(project / ".criterion" / gates.GATES, json.dumps({"pull_requests": BLOCK}))
    item = project / ".criterion" / "items" / "ITEM-000001-first-item.md"
    item.write_text(item.read_text(encoding="utf-8").replace("| Open |", "| Done |"), encoding="utf-8")
    _stage(project, "src/b.py", "y = 2\n")
    _, message = _hook(project, f"More work on {ITEM}\n\nCatalyst-Ack: ITEM-000001 closed first\n")
    assert message.count("Catalyst-Break:") == 1


def test_a_break_goes_through_for_someone_who_cannot_settle_it_recorded_in_the_message(project, capsys):
    project, who = project
    who["now"] = DEV
    write(project / ".criterion" / gates.GATES, json.dumps({"pull_requests": BLOCK}))
    item = project / ".criterion" / "items" / "ITEM-000001-first-item.md"
    item.write_text(item.read_text(encoding="utf-8").replace("| Open |", "| Done |"), encoding="utf-8")
    _stage(project, "src/c.py", "z = 3\n")
    code, message = _hook(project, f"Touch {ITEM}\n")
    assert code == 0
    assert "Catalyst-Break: 1 [no-finished-item]" in message
    assert "for the holders of the rule grant to settle" in capsys.readouterr().err


# --- the monitor, and settling ----------------------------------------------------------------------------------
def _branch(project):
    """The source's branch the monitor reads: the one checked out in these tests."""
    return git(project, "branch", "--show-current")


def _commit_by_hand(project, name, text, message):
    _stage(project, name, text)
    _, written = _hook(project, message)
    git(project, "commit", "-q", "--no-verify", "-F", str(project / ".git" / "COMMIT_EDITMSG"))
    return git(project, "rev-parse", "HEAD"), written


def test_the_monitor_onboards_new_commits_with_their_signals(project, capsys):
    project, _ = project
    sha, _ = _commit_by_hand(project, "src/d.py", "d = 4\n", "Work on ITEM-000999\n")
    assert main(["--project", str(project), "monitor", "--branch", _branch(project), "--json"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert [d["commit"] for d in done] == [sha]
    assert [s["kind"] for s in done[0]["signals"]] == ["note", "warning"]
    assert schema_check.problems(done, schema_check.load("monitor")) == []
    entries = journal_entries(project / ".criterion")
    adopted = [e for e in entries if e.get("commit") == sha and e.get("command") == "/adopt"]
    recorded = [e for e in entries if e.get("action") == "signal"]
    assert adopted and adopted[0]["origin"] == "manual"
    assert recorded and recorded[-1]["signals"][1]["subject"] == "ITEM-000999"
    assert main(["--project", str(project), "monitor", "--branch", _branch(project)]) == 0
    assert "nothing to onboard" in capsys.readouterr().out


def test_the_monitor_judges_a_cited_artifact_as_it_was_when_the_commit_was_made(project, capsys, monkeypatch):
    """BUG-000108: as the pull-request gate does, the monitor judges a cited item by its Status at the commit's date,
    so a commit made before the item was done gets no break; one made after it still does."""
    project, _ = project
    write(project / ".criterion" / gates.GATES, json.dumps({"pull_requests": BLOCK}))
    assert main(["--project", str(project), "status", "set", ITEM, "Done", "--as", "ada", "--intent", "done"]) == 0
    capsys.readouterr()
    branch = ["--project", str(project), "monitor", "--branch", _branch(project), "--json"]

    def commit(text, message, when):
        """A commit made with no hook, so no trailer judged now: only the monitor judges it."""
        monkeypatch.setenv("GIT_COMMITTER_DATE", when)
        _stage(project, "src/e.py", text)
        git(project, "commit", "-q", "--no-verify", "-m", message)
        return git(project, "rev-parse", "HEAD")

    before = commit("e = 5\n", f"Work on {ITEM}", "2000-01-01T00:00:00Z")
    assert main(branch) == 0
    done = json.loads(capsys.readouterr().out)
    assert [d["commit"] for d in done] == [before]
    assert [s for s in done[0]["signals"] if s["kind"] == "break"] == []

    after = commit("e = 6\n", f"More work on {ITEM}", "2099-01-01T00:00:00Z")
    assert main(branch) == 0
    done = json.loads(capsys.readouterr().out)
    breaks = [s for d in done if d["commit"] == after for s in d["signals"] if s["kind"] == "break"]
    assert [b["subject"] for b in breaks] == ["no-finished-item"]
    assert "when the commit was made (2099-01-01T00:00:00+00:00)" in breaks[0]["text"]


def test_only_an_admin_monitors_a_multi_user_criterion(project, capsys):
    project, who = project
    _commit_by_hand(project, "src/e.py", "e = 5\n", "Tidy\n")
    who["now"] = DEV
    assert main(["--project", str(project), "monitor", "--branch", _branch(project)]) == 1
    assert "only a Criterion Admin" in capsys.readouterr().err
    who["now"] = {**DEV, "administers": ["app"]}  # a Criterion Admin of this criterion
    assert main(["--project", str(project), "monitor", "--branch", _branch(project)]) == 0


def test_warnings_and_breaks_wait_for_a_holder_of_the_rule_grant_who_settles_them(project, capsys):
    project, who = project
    sha, _ = _commit_by_hand(project, "src/f.py", "f = 6\n", "Work on ITEM-000999\n")
    assert main(["--project", str(project), "monitor", "--branch", _branch(project)]) == 0
    dep = load(project)
    corpus = load_corpus(dep)
    kinds = lambda grants: [i["kind"] for i in inbox.inbox(dep, corpus, grants)["items"]]  # noqa: E731
    assert "commit-warning" in kinds(["cmd:rule"])
    assert "commit-warning" not in kinds(["cmd:create"])  # the Tech Leads receive them; others do not
    who["now"] = DEV
    assert main(["--project", str(project), "signal", "settle", sha[:10], "--how", "dismiss", "--intent", "noise"]) == 1
    assert "does not hold the rule grant" in capsys.readouterr().err
    who["now"] = ADMIN
    assert (
        main(["--project", str(project), "signal", "settle", sha[:10], "--how", "dismiss", "--intent", "a typo"]) == 0
    )
    assert signals.waiting(load(project)) == []
    assert "commit-warning" not in kinds(["cmd:rule"])


def _journal_then_commit(project, name, text, message):
    """The ordinary path: the change journaled first, then committed through the hook."""
    from catalyst import journal

    write(project / name, text)
    journal.append(
        load(project),
        journal.AppendRequest(
            command="/create",
            action="update",
            artifact="work",
            targets=[],
            intent=["journaled as it was made"],
            files=[str(project / name)],
            actor="ada",
            tier="chore",
        ),
    )
    return _commit_by_hand(project, name, text, message)


def test_the_monitor_records_the_signals_of_a_commit_journaled_before_it_was_made(project, capsys):
    """BUG-000070: a commit whose changes were journaled first is never onboarded, so its warnings and breaks were
    message text only: no inbox listed them (fw-STRUCTURE-000036, amended)."""
    project, _ = project
    sha, written = _journal_then_commit(project, "src/g.py", "g = 7\n", "Work on ITEM-000999\n")
    assert "Catalyst-Warning: 0 [ITEM-000999]" in written
    quiet, _ = _journal_then_commit(project, "src/h.py", "h = 8\n", "Tidy\n")  # a note only: nothing waits
    adopted = len([e for e in journal_entries(project / ".criterion") if e.get("command") == "/adopt"])
    assert main(["--project", str(project), "monitor", "--branch", _branch(project), "--json"]) == 0
    done = json.loads(capsys.readouterr().out)
    assert schema_check.problems(done, schema_check.load("monitor")) == []
    assert [(d["commit"], d["entries"]) for d in done] == [(sha, 0)]
    assert [s["kind"] for s in done[0]["signals"]] == ["warning"]
    entries = journal_entries(project / ".criterion")
    assert len([e for e in entries if e.get("command") == "/adopt"]) == adopted  # its files are not onboarded again
    assert [e["commit"] for e in entries if e.get("action") == "signal"] == [sha]
    assert quiet not in {w.commit for w in signals.waiting(load(project))}
    dep = load(project)
    items = inbox.inbox(dep, load_corpus(dep), ["cmd:rule"])["items"]
    assert "commit-warning" in [i["kind"] for i in items]
    assert main(["--project", str(project), "signal", "list"]) == 0
    assert sha[:10] in capsys.readouterr().out
    assert main(["--project", str(project), "monitor", "--branch", _branch(project)]) == 0  # recorded once
    assert "nothing to onboard" in capsys.readouterr().out
    assert len([e for e in journal_entries(project / ".criterion") if e.get("action") == "signal"]) == 1


def test_the_monitor_says_which_commits_it_only_recorded_and_reviews_only_those_it_onboarded(project, capsys):
    project, _ = project
    sha, _ = _journal_then_commit(project, "src/i.py", "i = 9\n", "Work on ITEM-000999\n")
    assert main(["--project", str(project), "monitor", "--branch", _branch(project), "--review"]) == 0
    out = capsys.readouterr().out
    assert f"recorded the signals of {sha[:10]}" in out and "reviewed" not in out


# --- phase 2: the agent review ----------------------------------------------------------------------------------
def _journal_with_rule(project, path):
    """A journal entry that changed `path` serving the fixture's rule: the file's history names the rule."""
    from catalyst import journal

    journal.append(
        load(project),
        journal.AppendRequest(
            command="/create",
            action="update",
            artifact="login",
            targets=[RULE],
            intent=["the login flow lives here"],
            files=[str(project / path)],
            actor="ada",
            tier="feature",
        ),
    )


RULE = f"br-AUTH-000001-{USERID}"


def test_a_review_request_carries_the_diff_and_the_rules_the_files_serve(project, capsys):
    project, _ = project
    write(project / "src" / "login.py", "def login(): ...\n")
    _journal_with_rule(project, "src/login.py")
    sha, _ = _commit_by_hand(project, "src/login.py", "def login(): return True\n", "Simplify the login\n")
    assert main(["--project", str(project), "review", sha[:10], "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["commit"] == sha and found["changes"] == [{"status": "A", "path": "src/login.py"}]
    assert "return True" in found["diff"]
    assert [r["id"] for r in found["rules"]] == [RULE] and found["domains"] == []
    assert found["signals"][0]["kind"] == "note"
    assert schema_check.problems(found, schema_check.load("review")) == []


def test_a_review_with_no_rule_known_points_at_the_domains(project, capsys):
    project, _ = project
    sha, _ = _commit_by_hand(project, "src/other.py", "o = 1\n", "Something new\n")
    assert main(["--project", str(project), "review", sha, "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["rules"] == [] and found["domains"] == ["AUTH"]


def test_the_monitors_review_records_what_a_commit_breaks(project, capsys):
    project, who = project
    sha, _ = _commit_by_hand(project, "src/g.py", "g = 7\n", "Tidy\n")
    args = ["--project", str(project), "signal", "add", sha[:10], "--kind", "break", "--subject", RULE]
    who["now"] = DEV
    assert main([*args, "--text", "skips the login check, src/g.py:1"]) == 1
    assert "only a Criterion Admin" in capsys.readouterr().err
    who["now"] = ADMIN
    assert main([*args, "--text", "skips the login check, src/g.py:1"]) == 0
    waiting = signals.waiting(load(project))
    assert [(w.signal.kind, w.signal.subject) for w in waiting] == [("break", RULE)]
    assert journal_entries(project / ".criterion")[-1]["command"] == "/review-changes"


def test_monitor_review_runs_the_agent_on_each_commit_onboarded(project, capsys, monkeypatch):
    import catalyst.__main__ as cli

    project, _ = project
    first, _ = _commit_by_hand(project, "src/h.py", "h = 8\n", "One\n")
    second, _ = _commit_by_hand(project, "src/i.py", "i = 9\n", "Two\n")
    asked = []
    monkeypatch.setattr(cli, "cmd_agent_run", lambda a: asked.append((a.command, a.arguments)) or 0)
    assert main(["--project", str(project), "monitor", "--branch", _branch(project), "--review"]) == 0
    assert asked == [("review-changes", [first]), ("review-changes", [second])]
    assert "reviewed 2 of 2 commit(s)" in capsys.readouterr().out


# --- phase 2: telling the others ---------------------------------------------------------------------------------
def test_the_inbox_says_the_criterion_is_behind_and_which_rules_changed(project):
    project, _ = project
    wc = project / ".criterion"
    branch = "criterion"
    entry = {
        "timestamp": "2026-11-29T10:00:00Z",
        "actor": "tl",
        "command": "/rule",
        "action": "update",
        "artifact": RULE,
        "targets": [RULE],
        "intent": ["amended after a commit-break"],
        "files": [],
    }
    settle = {
        **entry,
        "command": "catalyst signal settle",
        "action": "settle",
        "settles": [{"commit": "abc1234567", "index": 0, "how": "rule"}],
    }
    head = git(wc, "rev-parse", "HEAD")
    write(wc / "development" / "journal.jsonl", json.dumps(entry) + "\n" + json.dumps(settle) + "\n")
    git(wc, "add", "-A")
    git(wc, "commit", "-q", "--no-verify", "-m", "a teammate amends the rule")
    git(wc, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")  # as last fetched
    git(wc, "reset", "-q", "--hard", head)
    dep = load(project)
    behind = signals.incoming(dep)
    assert behind == {
        "behind": 1,
        "branch": branch,
        "rules": [{"id": RULE, "change": "amended"}],
        "settled": ["abc1234567"],
    }
    items = [i for i in inbox.inbox(dep, load_corpus(dep))["items"] if i["kind"] == "criterion-behind"]
    assert len(items) == 1 and f"rules {RULE} amended" in items[0]["title"]
    assert items[0]["settle"][0] == "catalyst share pull"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="drives git with POSIX shell scripts as editor and hook; a real commit through the installed hook runs on "
    "Windows in test_catalyst_scope",
)
def test_a_message_typed_in_the_editor_gets_catalysts_trailers_in_its_body(project, tmp_path):
    """End to end through git: the commit-msg hook runs on the message the person wrote in their editor (git's `#`
    comment lines included) and git keeps what the hook added (fw-STRUCTURE-000036)."""
    import os
    import sys
    from pathlib import Path

    project, _ = project
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "commit-msg"
    hook.write_text(
        f"#!/bin/sh\nPYTHONPATH={scripts} CATALYST_ALLOW_STATIC_IDENTITY=1 exec {sys.executable} -m catalyst "
        f'--project {project} hook commit-msg "$1"\n',
        encoding="utf-8",
    )
    hook.chmod(0o755)
    editor = tmp_path / "editor.sh"  # the person types a subject and a body, git's comments stay below
    editor.write_text(
        '#!/bin/sh\nprintf "Rework the parser by hand\\n\\nIt reads tabs now.\\n\\n$(cat "$1")\\n" > "$1.new" '
        '&& mv "$1.new" "$1"\n',
        encoding="utf-8",
    )
    editor.chmod(0o755)
    _stage(project, "src/parser.py", "TAB = '\\t'\n")
    env = {**os.environ, "GIT_EDITOR": str(editor)}
    done = subprocess.run(
        ["git", "-C", str(project), "-c", f"core.hooksPath={hooks}", "commit", "-q"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert done.returncode == 0, done.stderr
    message = git(project, "log", "-1", "--format=%B")
    assert message.splitlines()[:3] == ["Rework the parser by hand", "", "It reads tabs now."]
    assert "Catalyst-Note: -1 onboards 1 file(s): +src/parser.py" in message
    assert "#" not in message  # git's comment lines are still cleaned up


def test_the_monitor_reads_the_branch_it_is_given_not_the_one_checked_out(project, capsys):
    project, _ = project
    here = _branch(project)
    git(project, "checkout", "-q", "-b", "feature")
    sha, _ = _commit_by_hand(project, "src/j.py", "j = 10\n", "On the feature branch\n")
    git(project, "checkout", "-q", here)
    assert main(["--project", str(project), "monitor", "--branch", here, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []  # nothing new on the branch checked out
    assert main(["--project", str(project), "monitor", "--branch", "feature", "--json"]) == 0
    assert [d["commit"] for d in json.loads(capsys.readouterr().out)] == [sha]


def test_the_monitor_needs_a_branch_that_exists(project, capsys):
    project, _ = project
    with pytest.raises(SystemExit) as exit_:
        main(["--project", str(project), "monitor"])
    assert exit_.value.code == 2  # --branch is required: a usage error
    assert main(["--project", str(project), "monitor", "--branch", "nope"]) == 1
    assert "no branch nope in the source" in capsys.readouterr().err
    assert main(["--project", str(project), "monitor", "--branch", "main..evil"]) == 1  # never a range
    assert "is not a branch name" in capsys.readouterr().err
