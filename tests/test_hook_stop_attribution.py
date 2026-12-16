"""BUG-000098: the Stop hook blocks a session on what it broke, not on what
another session broke while it ran (ADR-002 / ADR-000026). Each session's
edit hook (`catalyst hook edit`, Claude Code's PostToolUse) records the files
it writes; at stop, a new unjournaled file another session recorded, and this
one did not, is reported, not blocked on."""

from __future__ import annotations

import io
import json

from catalyst import check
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
    args = ["--project", str(project), "journal", "append", "--command", "chore", "--action", "update"]
    args += ["--artifact", "app", "--intent", "the app", "--file", str(source), "--tier", "chore", "--as", "ada"]
    assert main(args) == 0
    capsys.readouterr()
    return project, source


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


def test_an_edit_no_session_recorded_still_blocks(tmp_path, monkeypatch, capsys):
    """A file written outside an edit tool (a shell command) is attributed to no one: it blocks, as before."""
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    _two_sessions(project, monkeypatch, capsys)
    write(source, "x = 2\n")
    code, err = _hook(project, monkeypatch, capsys, {"session_id": "mine"}, "stop")
    assert code == 2 and "src/app.py changed since its last journal entry" in err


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
    _edit(project, "s", source)
    _edit(project, "s", source)  # recorded once
    assert check.edits_of(dep, "s") == {"nb.ipynb", ".criterion/notes.md", "src/app.py"}
    assert check.others_edits(dep, "t") == check.edits_of(dep, "s") and check.others_edits(dep, "s") == set()


def test_hook_edit_records_what_the_agent_wrote_and_never_fails(tmp_path, monkeypatch, capsys):
    project, source = _journaled_source(tmp_path, monkeypatch, capsys)
    data = {"session_id": "s", "tool_name": "Write", "tool_input": {"file_path": str(source)}}
    assert _hook(project, monkeypatch, capsys, data, "edit") == (0, "")
    assert check.edits_of(load(project), "s") == {"src/app.py"}
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert main(["--project", str(project), "hook", "edit"]) == 0
