"""`catalyst agent run` (roadmap R5.5; REQ-000048): a command dispatched to
the project's agent, its output normalized to events. The agent here is a
recorded Claude Code stream replayed by a script: no network, no agent."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

import schema_check
from catalyst import run as runs, sync
from catalyst.__main__ import main
from catalyst.deployment import load
from catalyst_fixtures import make_project, write

SECTION4 = """# Rules of Development

## 4. Slash-command entry points

- `/alpha <x>` — do alpha.

When the user enters `/alpha <x>`, run `catalyst check`.

## 5. Next
"""

STREAM = [
    {"type": "system", "subtype": "hook_started", "hook_id": "h"},
    {"type": "system", "subtype": "init", "model": "claude-opus-5-5", "session_id": "s-1", "tools": []},
    {"type": "rate_limit_event", "rate_limit_info": {}},
    {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "text", "text": "Checking the rules."},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "catalyst  check\n --json"}},
                {"type": "tool_use", "id": "t2", "name": "Write", "input": {"file_path": "/x/y.md", "content": "…"}},
            ]
        },
    },
    {
        "type": "user",
        "message": {
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "ok"},
                {"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": "denied"},
            ]
        },
    },
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "No errors."}]}},
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "No errors.",
        "num_turns": 2,
        "duration_ms": 4200,
        "total_cost_usd": 0.0123,
        "usage": {
            "input_tokens": 12,
            "output_tokens": 34,
            "cache_read_input_tokens": 5000,
            "cache_creation_input_tokens": 600,
        },
        "permission_denials": [{"tool_name": "Write", "tool_use_id": "t2", "tool_input": {}}],
    },
]

AGENT = """import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]), encoding="utf-8")
for line in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines():
    print(line, flush=True)
print(sys.argv[3], file=sys.stderr)
sys.exit(int(sys.argv[4]))
"""


def lines(stream: list[dict]) -> list[str]:
    return [json.dumps(item) for item in stream] + ["not json", "[]"]


def test_a_claude_code_stream_becomes_catalyst_events_each_as_its_schema_says():
    events = list(runs.stream(runs.ClaudeCode(), lines(STREAM)))
    assert [e["event"] for e in events] == [
        "session",
        "text",
        "tool",
        "tool",
        "tool_result",
        "tool_result",
        "text",
        "end",
    ]
    assert events[0] == {"event": "session", "model": "claude-opus-5-5", "session": "s-1"}
    assert events[2] == {"event": "tool", "name": "Bash", "input": "catalyst check --json"}  # one line
    assert events[3]["input"] == "/x/y.md"
    assert events[4:6] == [
        {"event": "tool_result", "name": "Bash", "ok": True},
        {"event": "tool_result", "name": "Write", "ok": False},
    ]
    end = events[-1]
    assert end["ok"] is False and end["turns"] == 2 and end["denied"] == ["Write"]  # stopped by the settings
    assert end["usage"] == {"input": 12, "output": 34, "cache_read": 5000, "cache_write": 600}
    assert end["cost_usd"] == 0.0123 and end["result"] == "No errors."
    schema = schema_check.load("run-event")
    start = {"event": "start", "agent": "claude-code", "command": "alpha", "arguments": "x"}
    for event in [start, *events]:
        assert schema_check.problems(event, schema) == [], event


def test_an_agent_without_an_adapter_or_without_its_cli_is_said():
    with pytest.raises(runs.RunError, match="no run adapter for agent 'codex'"):
        runs.adapter_for("codex")
    with pytest.raises(runs.RunError, match="`claude`\\) is not on PATH"):
        runs.adapter_for("claude-code", which=lambda _name: None)
    assert runs.adapter_for("claude-code", which=lambda name: f"/bin/{name}").binary == "/bin/claude"


class Replay(runs.ClaudeCode):
    """Claude Code's parsing, the process a script that replays a stream."""

    def __init__(self, tmp: Path, stream: list[dict], code: int = 0, stderr: str = ""):
        super().__init__()
        self.seen = tmp / "argv.json"
        self.recording = tmp / "stream.jsonl"
        self.recording.write_text("\n".join(lines(stream)), encoding="utf-8")
        self.script = tmp / "agent.py"
        self.script.write_text(AGENT, encoding="utf-8")
        self.code, self.stderr = code, stderr

    def argv(self, prompt: str) -> list[str]:
        real = super().argv(prompt)
        return [
            sys.executable,
            str(self.script),
            str(self.seen),
            str(self.recording),
            self.stderr,
            str(self.code),
            *real,
        ]


@pytest.fixture
def project(tmp_path, monkeypatch):
    p = make_project(tmp_path / "app")
    write(p / ".criterion" / "CODE-OF-CONDUCT.md", SECTION4)
    monkeypatch.chdir(p)
    return p


def _run(monkeypatch, capsys, adapter: Replay, *argv: str) -> tuple[int, str]:
    monkeypatch.setattr(runs, "adapter_for", lambda agent, which=None, command="", criterion=None: adapter)
    capsys.readouterr()
    code = main(["agent", "run", *argv])
    return code, capsys.readouterr().out


CLEAN = [*STREAM[:-1], {**STREAM[-1], "permission_denials": []}]


def test_the_cli_sends_the_procedure_from_the_project_root_and_streams_json(project, tmp_path, monkeypatch, capsys):
    adapter = Replay(tmp_path, CLEAN)
    code, out = _run(monkeypatch, capsys, adapter, "alpha", "x", "y", "--json")
    assert code == 0
    events = [json.loads(line) for line in out.splitlines()]
    assert events[0] == {"event": "start", "agent": "claude-code", "command": "alpha", "arguments": "x y"}
    assert events[-1]["event"] == "end" and events[-1]["ok"] is True
    sent = json.loads(adapter.seen.read_text(encoding="utf-8"))
    claude = sent[sent.index("-p") - 1 :]
    assert claude[1:2] == ["-p"] and claude[3:] == ["--output-format", "stream-json", "--verbose"]
    prompt = claude[2]
    assert "Run the catalyst command /alpha with the arguments: x y" in prompt and "run `catalyst check`" in prompt
    assert not any("dangerously" in a or "permission" in a for a in sent)  # nothing widens the agent's permissions


def test_the_cli_reads_for_a_person_and_says_what_was_denied(project, tmp_path, monkeypatch, capsys):
    code, out = _run(monkeypatch, capsys, Replay(tmp_path, CLEAN), "alpha", "x")
    assert code == 0
    assert "catalyst: /alpha x → claude-code" in out and "⚙ Bash: catalyst check --json" in out
    assert "✕ Write failed" in out and "No errors." in out
    assert "done in 2 turn(s); tokens 12 in, 34 out, cache 5000 read, 600 written; $0.0123" in out
    # a tool the user's settings refused: the run did not do its work
    code, out = _run(monkeypatch, capsys, Replay(tmp_path, STREAM), "alpha", "x")
    assert code == 1 and "FAILED in 2 turn(s)" in out
    assert "denied by your agent settings: Write — allow them there" in out


def test_a_failed_run_exits_1_and_one_without_a_result_says_why(project, tmp_path, monkeypatch, capsys):
    failed = [*STREAM[:-1], {**STREAM[-1], "subtype": "error_max_turns", "is_error": True, "result": "too many turns"}]
    code, out = _run(monkeypatch, capsys, Replay(tmp_path, failed), "alpha", "x")
    assert code == 1 and "FAILED" in out and "too many turns" in out
    code, out = _run(
        monkeypatch, capsys, Replay(tmp_path, STREAM[:3], code=3, stderr="auth expired"), "alpha", "--json"
    )
    end = json.loads(out.splitlines()[-1])
    assert code == 1 and end["event"] == "end" and end["ok"] is False and end["result"] == "auth expired"


def test_an_unknown_command_exits_2_and_an_agent_that_cannot_start_1(project, capsys):
    """REQ-000110: a command §4 does not have is a usage error (2); no adapter for the agent is a failure (1)."""
    assert main(["agent", "run", "nope"]) == 2
    assert "/nope is not in CODE-OF-CONDUCT.md" in capsys.readouterr().err
    assert main(["agent", "run", "--agent", "codex", "alpha"]) == 1
    assert "no run adapter for agent 'codex'" in capsys.readouterr().err


def test_each_run_is_logged_for_this_user_and_listed_with_its_cost(project, tmp_path, monkeypatch, capsys):
    """REQ-000050: the run log in catalyst's home, never in the criterion or the project."""
    home = tmp_path / "home"
    monkeypatch.setenv("CATALYST_HOME", str(home))
    assert _run(monkeypatch, capsys, Replay(tmp_path, CLEAN), "alpha", "x")[0] == 0
    assert _run(monkeypatch, capsys, Replay(tmp_path, STREAM), "alpha", "y")[0] == 1
    logged = list(home.glob("projects/*/runs.jsonl"))
    assert len(logged) == 1 and not list(project.rglob("runs.jsonl"))
    capsys.readouterr()
    assert main(["agent", "runs", "--json"]) == 0
    items = json.loads(capsys.readouterr().out)
    assert [(r["command"], r["arguments"], r["ok"]) for r in items] == [("alpha", "x", True), ("alpha", "y", False)]
    assert items[0]["usage"] == {"input": 12, "output": 34, "cache_read": 5000, "cache_write": 600}
    assert items[1]["denied"] == ["Write"]
    assert schema_check.problems(items, schema_check.load("runs")) == []
    assert main(["agent", "runs"]) == 0
    assert "2 run(s), $0.0246 in all" in capsys.readouterr().out
    assert main(["agent", "runs", "--limit", "1", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1


class Talker(runs.PlainText):
    """A plain-text agent, the process a script that prints and exits."""

    def __init__(self, text: str, code: int = 0, stderr: str = ""):
        super().__init__("talker")
        self.script = f"import sys; print({text!r}); sys.stderr.write({stderr!r}); sys.exit({code})"

    def argv(self, prompt: str) -> list[str]:
        assert super().argv(prompt) == ["talker", "-p", prompt]  # how a real one is called
        return [sys.executable, "-c", self.script]


def test_a_plain_text_agent_runs_from_its_exit_and_measures_nothing(tmp_path):
    """The fallback for an agent without a stream: its output as text; `ok` from the exit; no usage claimed."""
    assert runs.adapter_for("copilot", which=lambda name: f"/bin/{name}").binary == "/bin/copilot"
    assert runs.adapter_for("gemini", which=lambda name: f"/bin/{name}").binary == "/bin/gemini"
    seen: list[dict] = []
    end = runs.run(Talker("checked: no errors\nall good"), "copilot", "/check-rules", "", "p", tmp_path, seen.append)
    assert [e["event"] for e in seen] == ["start", "text", "text", "end"]
    assert end["ok"] is True and end["measured"] is False and end["result"] == "checked: no errors\nall good"
    schema = schema_check.load("run-event")
    for event in seen:
        assert schema_check.problems(event, schema) == [], event
    failed = runs.run(
        Talker("", code=3, stderr="quota exceeded"), "gemini", "/check-rules", "", "p", tmp_path, seen.append
    )
    assert failed["ok"] is False and failed["result"] == "quota exceeded"


# --- REQ-000120: Gemini CLI's stream-json and Copilot CLI's JSONL --------------
GEMINI = [
    {"type": "init", "timestamp": "t", "session_id": "g-1", "model": "gemini-3-pro"},
    {"type": "message", "timestamp": "t", "role": "user", "content": "the procedure"},
    {"type": "message", "timestamp": "t", "role": "assistant", "content": "Checking ", "delta": True},
    {"type": "message", "timestamp": "t", "role": "assistant", "content": "the rules.", "delta": True},
    {
        "type": "tool_use",
        "timestamp": "t",
        "tool_name": "run_shell_command",
        "tool_id": "a",
        "parameters": {"command": "catalyst check"},
    },
    {"type": "tool_result", "timestamp": "t", "tool_id": "a", "status": "success", "output": "ok"},
    {
        "type": "tool_use",
        "timestamp": "t",
        "tool_name": "write_file",
        "tool_id": "b",
        "parameters": {"file_path": "/x"},
    },
    {
        "type": "tool_result",
        "timestamp": "t",
        "tool_id": "b",
        "status": "error",
        "error": {"type": "policy_violation", "message": "not allowed"},
    },
    {"type": "message", "timestamp": "t", "role": "assistant", "content": "No errors.", "delta": True},
    {
        "type": "result",
        "timestamp": "t",
        "status": "success",
        "stats": {
            "total_tokens": 1660,
            "input_tokens": 1500,
            "output_tokens": 160,
            "cached": 1200,
            "input": 300,
            "duration_ms": 3100,
            "tool_calls": 2,
            "models": {},
        },
    },
]


def test_a_gemini_stream_joins_replies_counts_its_tokens_and_names_a_policy_denial():
    adapter = runs.Gemini()
    assert adapter.argv("p") == ["gemini", "-p", "p", "--output-format", "stream-json"]
    events = list(runs.stream(adapter, lines(GEMINI))) + list(adapter.close(0, ""))
    assert [e["event"] for e in events] == [
        "session",
        "text",
        "tool",
        "tool_result",
        "tool",
        "tool_result",
        "text",
        "end",
    ]
    assert events[0] == {"event": "session", "model": "gemini-3-pro", "session": "g-1"}
    assert events[1] == {"event": "text", "text": "Checking the rules."}  # chunks joined, one reply
    assert events[2] == {"event": "tool", "name": "run_shell_command", "input": "catalyst check"}
    assert events[5] == {"event": "tool_result", "name": "write_file", "ok": False}
    end = events[-1]
    assert end["ok"] is False and end["denied"] == ["write_file"]  # refused by its policy: not done
    assert end["usage"] == {"input": 300, "output": 160, "cache_read": 1200, "cache_write": 0}
    assert end["cost_usd"] is None and end["duration_ms"] == 3100 and end["turns"] == 2
    assert "measured" not in end and end["result"] == "No errors."
    clean = [g for g in GEMINI if g.get("tool_id") != "b"]
    assert list(runs.stream(runs.Gemini(), lines(clean)))[-1]["ok"] is True
    schema = schema_check.load("run-event")
    for event in events:
        assert schema_check.problems(event, schema) == [], event


def test_a_gemini_stream_cut_short_ends_from_its_error_and_exit():
    adapter = runs.Gemini()
    cut = [GEMINI[0], GEMINI[2], {"type": "error", "timestamp": "t", "severity": "error", "message": "quota exceeded"}]
    events = list(runs.stream(adapter, lines(cut))) + list(adapter.close(1, "stderr text"))
    assert [e["event"] for e in events] == ["session", "text", "end"]
    assert events[-1]["ok"] is False and events[-1]["result"] == "quota exceeded"


COPILOT = [
    {
        "type": "session.start",
        "id": "1",
        "timestamp": "t",
        "parentId": None,
        "data": {"sessionId": "c-1", "selectedModel": "claude-sonnet-5-5"},
    },
    {"type": "assistant.turn_start", "data": {}},
    {"type": "assistant.message_delta", "ephemeral": True, "data": {"messageId": "m", "deltaContent": "Check"}},
    {"type": "assistant.message", "data": {"messageId": "m", "content": "Checking the rules."}},
    {
        "type": "tool.execution_start",
        "data": {"toolCallId": "a", "toolName": "bash", "arguments": {"command": "catalyst check"}},
    },
    {"type": "tool.execution_complete", "data": {"toolCallId": "a", "success": True, "result": {"content": "ok"}}},
    {"type": "assistant.turn_end", "data": {}},
    {"type": "assistant.message", "data": {"messageId": "n", "content": "No errors."}},
    {"type": "assistant.turn_end", "data": {}},
    {"type": "result", "usage": {"premiumRequests": 1, "sessionDurationMs": 5200, "totalApiDurationMs": 4000}},
]


def test_a_copilot_stream_names_its_tools_and_measures_nothing_it_does_not_report():
    adapter = runs.Copilot()
    assert adapter.argv("p") == ["copilot", "-p", "p", "--output-format", "json"]
    events = list(runs.stream(adapter, lines(COPILOT))) + list(adapter.close(0, ""))
    assert [e["event"] for e in events] == ["session", "text", "tool", "tool_result", "text", "end"]
    assert events[0] == {"event": "session", "model": "claude-sonnet-5-5", "session": "c-1"}
    assert events[2] == {"event": "tool", "name": "bash", "input": "catalyst check"}
    end = events[-1]
    assert end["ok"] is True and end["turns"] == 2 and end["duration_ms"] == 5200
    assert end["measured"] is False and end["cost_usd"] is None and end["result"] == "No errors."
    schema = schema_check.load("run-event")
    for event in events:
        assert schema_check.problems(event, schema) == [], event


def test_a_copilot_denial_usage_and_exit_decide_its_end():
    denied = [
        *COPILOT[:4],
        {"type": "permission.requested", "data": {"requestId": "r", "permissionRequest": {"kind": "write"}}},
        {
            "type": "permission.completed",
            "data": {"requestId": "r", "result": {"kind": "denied-no-approval-rule-and-could-not-request-from-user"}},
        },
        {
            "type": "assistant.usage",
            "data": {
                "model": "m",
                "inputTokens": 1000,
                "outputTokens": 50,
                "cacheReadTokens": 700,
                "cacheWriteTokens": 100,
            },
        },
    ]
    adapter = runs.Copilot()
    end = [*runs.stream(adapter, lines(denied)), *adapter.close(0, "")][-1]
    assert end["ok"] is False and end["denied"] == ["write"]
    assert end["measured"] is True
    assert end["usage"] == {"input": 200, "output": 50, "cache_read": 700, "cache_write": 100}
    failed = runs.Copilot()
    list(
        runs.stream(
            failed,
            lines(
                [*COPILOT[:2], {"type": "session.error", "data": {"errorType": "quota", "message": "quota exceeded"}}]
            ),
        )
    )
    end = list(failed.close(1, ""))[-1]
    assert end["ok"] is False and end["result"] == "quota exceeded"
    assert list(runs.Copilot().close(2, "bad flag"))[-1]["result"] == "bad flag"


def test_a_copilot_denial_told_only_by_the_tools_result_is_a_denial():
    """The CLI's own output has no `permission.*` event: a refused call is a result whose error code is `denied`."""
    start = {"type": "tool.execution_start", "data": {"toolCallId": "b", "toolName": "catalyst-catalyst"}}
    refused = {"toolCallId": "b", "success": False, "error": {"message": "Permission denied", "code": "denied"}}
    adapter = runs.Copilot()
    told = [*COPILOT, start, {"type": "tool.execution_complete", "data": refused}]
    end = [*runs.stream(adapter, lines(told)), *adapter.close(0, "")][-1]
    assert end["ok"] is False and end["denied"] == ["catalyst-catalyst"]

    failed = {**refused, "error": {"message": "exit 1", "code": "failure"}}  # a tool that ran and failed
    adapter = runs.Copilot()
    told = [*COPILOT, start, {"type": "tool.execution_complete", "data": failed}]
    end = [*runs.stream(adapter, lines(told)), *adapter.close(0, "")][-1]
    assert end["ok"] is True and end["denied"] == []


def test_a_copilot_denial_told_twice_is_counted_once():
    """Its session file has both the permission event and the result, for one call."""
    told = [
        {"type": "tool.execution_start", "data": {"toolCallId": "b", "toolName": "bash"}},
        {
            "type": "permission.requested",
            "data": {"requestId": "r", "permissionRequest": {"kind": "shell", "toolCallId": "b"}},
        },
        {"type": "permission.completed", "data": {"requestId": "r", "result": {"kind": "denied-by-rules"}}},
        {
            "type": "tool.execution_complete",
            "data": {"toolCallId": "b", "success": False, "error": {"code": "denied"}},
        },
    ]
    adapter = runs.Copilot()
    end = [*runs.stream(adapter, lines(told)), *adapter.close(0, "")][-1]
    assert end["ok"] is False and end["denied"] == ["shell"]


def test_only_a_copilot_upgrade_adds_permissions(tmp_path):
    """This command, this agent: catalyst's server and the criterion's files, never the shell, `.git` or `.venv`."""
    criterion = tmp_path / "a [b]" / "criterion"

    def argv(agent: str, command: str) -> list[str]:
        make = runs.adapter_for(agent, which=lambda name: f"/bin/{name}", command=command, criterion=criterion)
        return make.argv("p")

    plain = ["/bin/copilot", "-p", "p", "--output-format", "json"]
    real = Path(os.path.realpath(criterion))
    folder = real.as_posix().replace("[", "[[]")
    assert argv("copilot", "/sync-framework") == argv("copilot", "sync-framework")
    assert argv("copilot", "sync-framework") == [
        "/bin/copilot",
        "-p",
        f"p\n\n{runs.UPGRADE_NOTE} The project's criterion, `.criterion/` in what catalyst prints, is the folder "
        f"{criterion}: `DEPLOYMENT.md` and the framework's documents are there.",
        *plain[3:],
        "--allow-tool=catalyst",
        "--excluded-tools=bash",
        "--excluded-tools=powershell",
        f"--add-dir={real}",
        f"--allow-tool=write({folder}/**)",
        f"--deny-tool=write({folder}/.git/**)",
        f"--deny-tool=write({folder}/.venv/**)",
    ]
    assert runs.upgrade_permissions(None) == (
        "--allow-tool=catalyst",
        "--excluded-tools=bash",
        "--excluded-tools=powershell",
    )
    assert argv("copilot", "/check-rules") == argv("copilot", "") == plain
    for agent in ("claude-code", "gemini"):
        assert argv(agent, "sync-framework") == argv(agent, "check-rules")


def test_gemini_and_copilot_are_their_agents_adapters():
    assert isinstance(runs.adapter_for("gemini", which=lambda n: f"/bin/{n}"), runs.Gemini)
    assert isinstance(runs.adapter_for("copilot", which=lambda n: f"/bin/{n}"), runs.Copilot)


def test_an_unmeasured_run_is_logged_and_shown_as_unmeasured(tmp_path, monkeypatch):
    """REQ-000120: a run whose agent reported no tokens keeps `measured: false` in the log, and a person reads
    "not reported", not zeros."""
    end = list(runs.Copilot().close(0, ""))[-1]
    assert "tokens not reported by the agent" in (runs.render(end) or "")
    log = tmp_path / "runs.jsonl"
    monkeypatch.setattr(runs, "log_path", lambda project: log)
    runs.record(tmp_path, "me", "copilot", "/check-rules", "", end)
    measured = list(runs.ClaudeCode().close(1, "x"))[-1]
    runs.record(tmp_path, "me", "claude-code", "/check-rules", "", measured)
    items = runs.runs(tmp_path)
    assert items[0]["measured"] is False and "measured" not in items[1]
    assert schema_check.problems(items, schema_check.load("runs")) == []


# --- an upgrade is judged by its outcome (BUG-000114) ---------------------------
UPGRADE_SECTION4 = SECTION4.replace("## 5. Next", "- `/sync-framework [<version>]` — upgrade.\n\n## 5. Next")


def _entry(artifact: str, **extra) -> dict:
    return {"command": "/sync-framework", "action": "sync", "artifact": artifact, "files": [], **extra}


@pytest.mark.parametrize(
    ("left", "entries", "lacks"),
    [
        ("9.9.9", [_entry("kernel 9.9.9", verification="waived")], None),
        ("9.9.9", [_entry("kernel 9.9.9")], None),  # an older catalyst's entry says nothing of it
        ("1.0.0", [], "is on kernel 1.0.0, not 9.9.9"),
        ("9.9.9", [], "no journal entry records a sync"),
        ("9.9.9", [_entry("kernel 9.9.9, module m 2.0.0", verification="required")], "not recorded as approved"),
        (
            "9.9.9",
            [_entry("kernel 9.9.9", verification="required"), _entry(sync.approval("9.9.9"))],
            None,
        ),
        (  # a later sync asks for its own; a waived one after it does not answer for it
            "9.9.9",
            [
                _entry(sync.approval("9.9.9")),
                _entry("kernel 9.9.9", verification="required"),
                _entry("kernel 9.9.9", verification="waived"),
            ],
            "not recorded as approved",
        ),
    ],
)
def test_an_upgrade_is_judged_by_what_it_left_not_by_a_refused_tool(
    project, tmp_path, monkeypatch, capsys, left, entries, lacks
):
    root = project / ".criterion"
    write(root / "CODE-OF-CONDUCT.md", UPGRADE_SECTION4)
    write(root / "version.txt", "1.0.0\n")
    monkeypatch.setattr(sync.journal, "read", lambda dep: [("j:1", e, "") for e in entries])
    adapter = Replay(tmp_path, STREAM)  # its Write was refused
    adapter.denial_fails = False
    began = runs.run

    def upgraded(*args, **kwargs):
        write(root / "version.txt", f"{left}\n")
        return began(*args, **kwargs)

    monkeypatch.setattr(runs, "run", upgraded)
    code, out = _run(monkeypatch, capsys, adapter, "sync-framework", "9.9.9", "--confirmed", "--json")
    end = json.loads(out.splitlines()[-1])
    assert end["denied"] == ["Write"] and schema_check.problems(end, schema_check.load("run-event")) == []
    assert (code, end["ok"]) == ((0, True) if lacks is None else (1, False))
    assert lacks is None or lacks in end["result"].splitlines()[0]


def test_an_upgrade_the_project_was_already_at_needs_no_sync_entry(tmp_path, monkeypatch):
    dep = load(make_project(tmp_path))
    write(dep.root / "version.txt", "9.9.9\n")
    monkeypatch.setattr(sync.journal, "read", lambda dep: [])
    assert sync.unfinished(dep, "9.9.9", "9.9.9") is None
    assert sync.unfinished(dep, None, "9.9.9") is None
    assert "no journal entry" in (sync.unfinished(dep, None, "1.0.0") or "")


def test_only_an_upgrade_forgives_a_refused_tool_and_an_agents_own_failure_still_fails():
    def end(agent: str, command: str, stream: list[dict], code: int = 0) -> dict:
        adapter = runs.adapter_for(agent, which=lambda n: f"/bin/{n}", command=command)
        return [*runs.stream(adapter, lines(stream)), *adapter.close(code, "")][-1]

    refused = [
        {"type": "tool.execution_start", "data": {"toolCallId": "b", "toolName": "bash"}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "b", "success": False, "error": {"code": "denied"}}},
    ]
    for agent, stream in (("claude-code", STREAM), ("gemini", GEMINI), ("copilot", refused)):
        assert end(agent, "/sync-framework", stream)["ok"] is True
        assert end(agent, "check-rules", stream)["ok"] is False
    assert end("copilot", "sync-framework", refused, code=1)["ok"] is False


def test_what_was_refused_is_still_named_on_an_upgrade_that_worked():
    end = {**[*runs.Copilot().close(0, "")][-1], "denied": ["bash"]}
    assert "denied by your agent settings: bash — the run was completed without them" in (runs.render(end) or "")
