"""BUG-000098, BUG-000116: the Stop hook blocks a session on what it broke, not on what
another session broke while it ran (ADR-002 / ADR-000026). Each session's
edit hook (`catalyst hook edit`, Claude Code's PostToolUse) records the files
it writes; at stop, a new unjournaled file another session recorded, and this
one did not, is reported, not blocked on. A shell command's files are recorded
too; one in no record blocks only a session that was alone. BUG-000121: a
record of a write that was journaled since charges nobody."""

from __future__ import annotations

import io
import json
import os
import time

import pytest

from catalyst import check, journal
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import make_project, write


def _hook(project, monkeypatch, capsys, data: dict, *args: str) -> tuple[int, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(data)))
    capsys.readouterr()
    code = main(["--project", str(project), "hook", *args])
    return code, capsys.readouterr().err


def _journaled_source(tmp_path, monkeypatch, capsys):
    """A project whose `src/app.py` is journaled: changing it later is an
    unjournaled change `check` reports as an error."""
    project = make_project(tmp_path, git=True)
    monkeypatch.chdir(project)
    source = write(project / "src" / "app.py", "x = 1\n")
    _journal(project, source, capsys)
    return project, source


def _journal(project, source, capsys, *more: str) -> None:
    """Journal a file's current state."""
    args = ["--project", str(project), "journal", "append", "--command", "chore", "--action", "update"]
    args += ["--artifact", "app", "--intent", "the app", "--file", str(source), "--tier", "chore", "--as", "ada"]
    assert main([*args, *more]) == 0
    capsys.readouterr()


def _edit(project, session: str, path) -> str | None:
    """What Claude Code's PostToolUse hook hands `catalyst hook edit` after a Write."""
    return check.record_edit(load(project), {"session_id": session, "tool_input": {"file_path": str(path)}})


def _two_sessions(project, monkeypatch, capsys) -> None:
    for session in ("mine", "theirs"):
        assert _hook(project, monkeypatch, capsys, {"session_id": session}, "start", "--quiet")[0] == 0


def test_another_sessions_unjournaled_edit_does_not_block_this_one(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")  # the other session's work in progress, not journaled yet
    assert _edit(project, "theirs", source) == "src/app.py"
    code, err = _hook(project, monkeypatch, capsys, {"session_id": "mine"}, "stop")
    assert code == 0 and "about files another session wrote; not blocking" in err and "src/app.py" in err
    code, err = _hook(project, monkeypatch, capsys, {"session_id": "theirs"}, "stop")
    assert code == 2 and "src/app.py changed since its last journal entry" in err  # its own: it blocks


def _stop(project, monkeypatch, capsys, session: str = "mine") -> tuple[int, str]:
    return _hook(project, monkeypatch, capsys, {"session_id": session}, "stop")


def _shell(project, session: str, command: str, **extra) -> None:
    """What Claude Code hands the hook after a Bash call."""
    data = {"session_id": session, "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(project)}
    assert check.record_edit(load(project), {**data, **extra}) is None


def test_a_file_no_session_recorded_blocks_a_session_that_was_alone(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    assert _hook(project, monkeypatch, capsys, {"session_id": "mine"}, "start", "--quiet")[0] == 0
    write(source, "x = 2\n")
    code, err = _stop(project, monkeypatch, capsys)
    assert code == 2 and "src/app.py changed since its last journal entry" in err


def test_a_file_no_session_recorded_blocks_no_one_when_two_were_at_work(tmp_path, monkeypatch, capsys):
    """BUG-000116: nobody can be named for it, so nobody is told to fix it, and it is said."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    for session in ("mine", "theirs"):
        code, err = _stop(project, monkeypatch, capsys, session)
        assert code == 0 and "no session is recorded as writing" in err and "src/app.py" in err


def test_a_session_gone_before_this_one_started_is_no_company(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    _edit(project, "theirs", source)
    long_ago = time.time() - 2 * check.ACTIVE_SECONDS
    for record in check._baselines(load(project)).glob("theirs*"):
        os.utime(record, (long_ago, long_ago))
    write(source, "x = 2\n")
    assert _stop(project, monkeypatch, capsys)[0] == 2


def test_a_hook_call_marks_its_session_as_at_work(tmp_path, monkeypatch, capsys):
    project, _ = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    dep, now = load(project), time.time()
    for call in (lambda: _shell(project, "theirs", "ls"), lambda: _stop(project, monkeypatch, capsys, "theirs")):
        os.utime(check._baselines(dep) / "theirs.json", (now - 9999, now - 9999))
        assert check.others_at_work(dep, "mine", now - 60) == set()
        call()
        assert check.others_at_work(dep, "mine", now - 60) == {"theirs"}


def test_a_shell_write_blocks_the_session_that_ran_it_only(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    _shell(project, "theirs", "sed -i '' s/1/2/ src/app.py")
    code, err = _stop(project, monkeypatch, capsys)
    assert code == 0 and "about files another session wrote; not blocking" in err
    assert _stop(project, monkeypatch, capsys, "theirs")[0] == 2


def test_an_edit_tools_record_outweighs_a_shells(tmp_path, monkeypatch, capsys):
    """Reading a file another session is editing names it too: the one whose edit tool wrote it is charged."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    _edit(project, "theirs", source)
    _shell(project, "mine", "cat src/app.py")
    assert _stop(project, monkeypatch, capsys)[0] == 0
    assert _stop(project, monkeypatch, capsys, "theirs")[0] == 2


def test_a_mixed_stop_blocks_on_its_own_and_names_the_rest(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    _shell(project, "mine", "echo > src/app.py")
    who = check.writers(load(project), "mine", {})
    line = "ERROR   journal unjournaled: j.jsonl:1: {} changed since its last journal entry"
    assert who.of(line.format("src/app.py")) == "mine" and who.of(line.format("src/b.py")) == "unknown"
    assert who.of("ERROR   structure: something else") == "mine"  # only an unjournaled file can be another's
    assert _stop(project, monkeypatch, capsys)[0] == 2


@pytest.mark.parametrize(
    "command",
    [
        "echo 2 > src/app.py",
        "cd src && echo 2 > app.py",
        "python3 - <<'E'\nPath('src/app.py').write_text('2')\nE",
        "sed -i s/1/2/ {root}/src/app.py",
    ],
)
def test_a_shell_commands_files_are_found_however_it_names_them(tmp_path, monkeypatch, capsys, command):
    project, _ = _journaled_source(tmp_path, monkeypatch, capsys)
    _shell(project, "s", command.replace("{root}", str(project)))
    assert check.shell_writes_of(load(project), "s") == {"src/app.py"}
    records = [f.read_text(encoding="utf-8") for f in check._baselines(load(project)).glob("s.*")]
    path, at, blob = "".join(records).removesuffix("\n").split("\t")  # never the command: it may hold a secret
    assert path == "src/app.py" and int(at) == int((project / path).stat().st_mtime)
    assert blob == journal.current_hashes(project, [path])[path]


def test_a_windows_path_is_read_whole_on_windows_only():
    mixed = r"sed -i s/1/2/ D:\a\RUNNER~1\project/src/app.py"
    assert r"D:\a\RUNNER~1\project/src/app.py" in check._words(mixed, windows=True)
    assert r"src\app.py" in check._words(r"echo 2 > src\app.py", windows=True)
    assert "src/app.py" in check._words("cat src/app.py:12", windows=True)  # the plain form is still read
    assert "src/app.py" in check._words(r"printf 'src/app.py\n'", windows=False)


def test_a_file_a_command_named_but_did_not_change_is_not_its(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    old = time.time() - 200
    os.utime(source, (old, old))
    _shell(project, "s", "cat src/app.py missing.py /etc/hosts")
    assert check.shell_writes_of(load(project), "s") == set()
    _shell(project, "s", "long.sh src/app.py", duration_ms=300_000)  # it changed while a long command ran
    assert check.shell_writes_of(load(project), "s") == {"src/app.py"}


def test_copilots_tool_input_is_read_and_a_sub_agents_work_is_its_parents(tmp_path, monkeypatch, capsys):
    """The shapes Copilot CLI 1.0.129 sent on 2026-12-31."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    dep = load(project)
    base = {"sessionId": "p", "cwd": str(project)}
    view = {**base, "toolName": "view", "toolArgs": {"path": str(source)}}
    assert check.record_edit(dep, view) is None and check.edits_of(dep, "p") == set()
    edit = {**base, "toolName": "edit", "toolArgs": {"path": str(source), "old_str": "1", "new_str": "2"}}
    assert check.record_edit(dep, edit) == "src/app.py"
    child = {**base, "sessionId": "c", "agentId": "c", "parentAgentId": "p"}
    write(project / "b.txt", "b")
    check.record_edit(dep, {**child, "toolName": "bash", "toolArgs": {"command": "echo b > b.txt"}})
    assert check.shell_writes_of(dep, "p") == {"b.txt"} and check.shell_writes_of(dep, "c") == set()
    write(project / "c.txt", "c")
    check.record_edit(dep, {**base, "toolName": "apply_patch", "toolArgs": "*** Update File: c.txt\n+c"})
    assert check.shell_writes_of(dep, "p") == {"b.txt", "c.txt"}


def _vibe(project, session: str, tool: str, tool_input: dict, parent: str | None = None, **extra) -> dict:
    """What Mistral Vibe 3.2.10 hands a `post_tool` hook."""
    data = {"session_id": session, "parent_session_id": parent, "cwd": str(project), "hook_event_name": "post_tool"}
    call = {"tool_name": f"file_system.{tool}", "tool_call_id": "1", "tool_input": tool_input, "duration_ms": 0}
    return {**data, **call, "tool_status": "success", **extra}


def test_a_vibe_session_is_blocked_on_its_own_file_beside_another(tmp_path, monkeypatch, capsys):
    """BUG-000120: in no record, its file was nobody's and its turn ended."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    _hook(project, monkeypatch, capsys, _vibe(project, "mine", "write_file", {"file_path": str(source)}), "edit")
    code, err = _stop(project, monkeypatch, capsys)
    assert code == 2 and "src/app.py changed since its last journal entry" in err
    assert _stop(project, monkeypatch, capsys, "theirs")[0] == 0


def test_a_vibe_sub_agents_work_is_its_parents(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    dep = load(project)
    assert check.record_edit(dep, _vibe(project, "c", "edit", {"file_path": str(source)}, "p")) == "src/app.py"
    write(project / "b.txt", "b")
    check.record_edit(dep, _vibe(project, "c", "bash", {"command": "echo b > b.txt"}, "p"))
    assert check.edits_of(dep, "p") == {"src/app.py"} and check.shell_writes_of(dep, "p") == {"b.txt"}
    assert check.edits_of(dep, "c") == set() == check.shell_writes_of(dep, "c")


def test_a_forked_vibe_session_is_not_taken_for_its_parent():
    """Outside a tool's hook, a fork names the session it came from as its parent."""
    fork = {"session_id": "fork", "parent_session_id": "first"}
    assert check.session_of({**fork, "hook_event_name": "post_agent"}) == "fork"
    assert check.writer_of({**fork, "hook_event_name": "session_start"}) == "fork"
    assert check.writer_of({**fork, "hook_event_name": "post_tool"}) == "first"  # a sub-agent
    assert check.writer_of({**fork, "hook_event_name": "post_tool", "parent_session_id": None}) == "fork"


def test_a_file_both_sessions_wrote_blocks_both(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    _edit(project, "theirs", source)
    _edit(project, "mine", source)
    assert _hook(project, monkeypatch, capsys, {"session_id": "mine"}, "stop")[0] == 2
    assert _hook(project, monkeypatch, capsys, {"session_id": "theirs"}, "stop")[0] == 2


def test_record_edit_needs_a_session_and_a_file_of_the_project(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    dep = load(project)
    assert check.record_edit(dep, {"tool_input": {"file_path": str(source)}}) is None  # no session id
    assert check.record_edit(dep, {"session_id": "s", "tool_input": {}}) is None  # no file
    assert check.record_edit(dep, {"session_id": "s", "tool_input": {"file_path": str(tmp_path.parent)}}) is None
    notebook = {"session_id": "s", "tool_input": {"notebook_path": str(project / "nb.ipynb")}}
    assert check.record_edit(dep, notebook) == "nb.ipynb"
    criterion_file = project / ".criterion" / "notes.md"
    assert check.record_edit(dep, {"session_id": "s", "tool_input": {"file_path": str(criterion_file)}}) == (
        ".criterion/notes.md"
    )
    write(source, "x = 2\n")
    _edit(project, "s", source)
    _edit(project, "s", source)  # the same write: recorded once
    record = (check._baselines(dep) / f"s{check.EDITS}").read_text(encoding="utf-8")
    assert record.count("src/app.py") == 1
    assert check.edits_of(dep, "s") == {"nb.ipynb", ".criterion/notes.md", "src/app.py"}
    assert (
        check.writers(dep, "t", {}).theirs == check.edits_of(dep, "s") and check.writers(dep, "s", {}).theirs == set()
    )


def test_hook_edit_records_what_the_agent_wrote_and_never_fails(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    data = {"session_id": "s", "tool_name": "Write", "tool_input": {"file_path": str(source)}}
    assert _hook(project, monkeypatch, capsys, data, "edit") == (0, "")
    assert check.edits_of(load(project), "s") == {"src/app.py"}
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert main(["--project", str(project), "hook", "edit"]) == 0


# --- a session in a project it did not start in (BUG-000118) ---------------------


@pytest.fixture
def only_unjournaled(monkeypatch):
    """The fixture project's own structural errors aside: with no baseline they block whoever stops."""
    real = check.run

    def run(dep):
        return check.Report(errors=[e for e in real(dep).errors if "unjournaled" in e])

    monkeypatch.setattr(check, "run", run)


def test_with_no_baseline_what_is_not_about_a_file_still_blocks(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    _edit(project, "theirs", source)
    code, err = _stop(project, monkeypatch, capsys, "visitor")
    assert code == 2 and "ERROR   structure:" in err and "src/app.py" not in err
    assert "1 more are about files another session wrote" in err


def test_with_no_baseline_another_sessions_files_do_not_block(tmp_path, monkeypatch, capsys, only_unjournaled):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    assert _hook(project, monkeypatch, capsys, {"session_id": "theirs"}, "start", "--quiet")[0] == 0
    write(source, "x = 2\n")
    _edit(project, "theirs", source)
    code, err = _stop(project, monkeypatch, capsys, "visitor")
    assert code == 0 and "about files another session wrote; not blocking" in err
    _edit(project, "visitor", source)
    code, err = _stop(project, monkeypatch, capsys, "visitor")
    assert code == 2 and "it started in another project" in err


def test_with_no_baseline_and_no_company_every_failure_blocks(tmp_path, monkeypatch, capsys, only_unjournaled):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    write(source, "x = 2\n")
    assert _stop(project, monkeypatch, capsys, "visitor")[0] == 2
    _two_sessions(project, monkeypatch, capsys)  # both seen, then long gone
    long_ago = time.time() - 2 * check.ACTIVE_SECONDS
    for session in ("mine", "theirs"):
        os.utime(check._baselines(load(project)) / f"{session}.json", (long_ago, long_ago))
    assert _stop(project, monkeypatch, capsys, "visitor")[0] == 2


def test_a_visiting_session_is_company_to_the_one_that_started_here(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    assert _hook(project, monkeypatch, capsys, {"session_id": "mine"}, "start", "--quiet")[0] == 0
    _shell(project, "visitor", "ls")
    assert check.others_at_work(load(project), "mine") == {"visitor"}
    write(source, "x = 2\n")
    assert _stop(project, monkeypatch, capsys)[0] == 0


@pytest.mark.parametrize("by_shell", [False, True])
def test_a_file_of_another_project_is_recorded_in_that_one(tmp_path, monkeypatch, capsys, only_unjournaled, by_shell):
    """Written from the project the session is in, it still blocks the session once it moves there."""
    other, source = _journaled_source(tmp_path / "b", monkeypatch, capsys)
    here = make_project(tmp_path / "a", git=True)
    assert _hook(other, monkeypatch, capsys, {"session_id": "theirs"}, "start", "--quiet")[0] == 0
    write(source, "x = 2\n")
    if by_shell:
        _shell(here, "s", "echo 2 > ../../b/app/src/app.py")
    else:
        assert _edit(here, "s", source) == "src/app.py"
    read = check.shell_writes_of if by_shell else check.edits_of
    assert read(load(other), "s") == {"src/app.py"} and read(load(here), "s") == set()
    assert _stop(other, monkeypatch, capsys, "s")[0] == 2


# --- a write journaled since (BUG-000121) ---------------------------------------


def _write_as(project, source, session: str, tool: str, text: str) -> None:
    """Change the source with an agent's edit tool or its shell, or with nothing a hook sees (`nobody`)."""
    write(source, text)
    if tool == "edit":
        assert _edit(project, session, source) == "src/app.py"
    elif tool == "shell":
        _shell(project, session, "echo > src/app.py")


@pytest.mark.parametrize("apart", [0, 30], ids=["same-second", "later"])
@pytest.mark.parametrize("then", ["edit", "shell", "nobody"])
@pytest.mark.parametrize("first", ["edit", "shell"])
def test_a_journaled_write_no_longer_charges_its_session(
    tmp_path, monkeypatch, capsys, only_unjournaled, first, then, apart
):
    """What changes the file afterwards is charged to the session that did it, or to nobody."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    _write_as(project, source, "mine", first, "x = 2\n")
    assert _stop(project, monkeypatch, capsys)[0] == 2
    _journal(project, source, capsys)
    assert _stop(project, monkeypatch, capsys)[0] == 0
    write(source, "x = 3\n")
    later = time.time() + apart
    monkeypatch.setattr(check, "write_time", lambda file: int(later))
    _write_as(project, source, "theirs", then, "x = 3\n")
    code, err = _stop(project, monkeypatch, capsys)
    assert code == 0 and "src/app.py" in err
    assert ("no session is recorded as writing" if then == "nobody" else "another session wrote") in err
    assert _stop(project, monkeypatch, capsys, "theirs")[0] == (0 if then == "nobody" else 2)


@pytest.mark.parametrize("again", ["edit", "shell"])
@pytest.mark.parametrize("first", ["edit", "shell"])
def test_a_session_that_writes_again_after_journaling_is_charged(
    tmp_path, monkeypatch, capsys, only_unjournaled, first, again
):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    _write_as(project, source, "mine", first, "x = 2\n")
    _journal(project, source, capsys)
    _write_as(project, source, "mine", again, "x = 3\n")
    assert _stop(project, monkeypatch, capsys)[0] == 2
    assert _stop(project, monkeypatch, capsys, "theirs")[0] == 0


def test_a_write_older_than_the_last_entry_is_over_whatever_it_held(tmp_path, monkeypatch, capsys, only_unjournaled):
    """Changed by another session before the entry: the journal has both writes, and its blob is the second's."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    earlier = time.time() - 30
    os.utime(source, (earlier, earlier))
    _edit(project, "mine", source)
    _write_as(project, source, "theirs", "edit", "x = 3\n")
    _journal(project, source, capsys)
    _write_as(project, source, "theirs", "edit", "x = 4\n")
    assert _stop(project, monkeypatch, capsys)[0] == 0
    assert _stop(project, monkeypatch, capsys, "theirs")[0] == 2


def test_a_hook_that_runs_after_the_entry_records_the_write_not_itself(tmp_path, monkeypatch, capsys, only_unjournaled):
    """After a shell command the hook runs in the background: the same command may have journaled the file."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    _journal(project, source, capsys)
    _shell(project, "mine", "echo > src/app.py && catalyst journal append")
    write(source, "x = 3\n")
    assert _stop(project, monkeypatch, capsys)[0] == 0


def test_many_files_of_one_command_take_one_git_call(tmp_path, monkeypatch, capsys):
    project, _ = _journaled_source(tmp_path, monkeypatch, capsys)
    names = [f"f{i}.txt" for i in range(5)]
    for name in names:
        write(project / name, name)
    asked, real = [], journal.current_hashes
    monkeypatch.setattr(journal, "current_hashes", lambda repo, rels, **k: asked.append(rels) or real(repo, rels, **k))
    _shell(project, "s", f"touch {' '.join(names)}")
    assert asked == [names] and check.shell_writes_of(load(project), "s") == set(names)


def test_a_record_of_an_older_catalyst_still_charges_its_session(tmp_path, monkeypatch, capsys, only_unjournaled):
    """It is the path alone, so nothing says it is over, until the session writes the file again."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    dep = load(project)
    (check._baselines(dep) / f"mine{check.EDITS}").write_text("src/app.py\n", encoding="utf-8")
    write(source, "x = 2\n")
    assert check.edits_of(dep, "mine") == {"src/app.py"}
    assert _stop(project, monkeypatch, capsys)[0] == 2
    _edit(project, "mine", source)
    _journal(project, source, capsys)
    write(source, "x = 3\n")
    assert _stop(project, monkeypatch, capsys)[0] == 0


def test_an_unreadable_journal_keeps_every_record(tmp_path, monkeypatch, capsys):
    """Fail closed: what cannot be compared still counts."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _edit(project, "s", source)
    assert check.writers(load(project), "s", {}).mine == set()  # as journaled

    def broken(dep):
        raise journal.JournalError("unreadable")

    monkeypatch.setattr(journal, "last_entries", broken)
    assert check.writers(load(project), "s", {}).mine == {"src/app.py"}
