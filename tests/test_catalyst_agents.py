"""`catalyst agent`: catalyst in an agent's user-level configuration, never in
a project (roadmap R3.1c)."""

import json
import os
import re
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

import schema_check
from catalyst import agents
from catalyst.__main__ import main

PLUGIN = Path(__file__).resolve().parent.parent / "agents" / "claude-code" / "plugin" / ".claude-plugin" / "plugin.json"


@pytest.fixture
def home(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))  # Path.home() on Windows
    monkeypatch.setenv("APPDATA", str(user / "AppData"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user / ".config"))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("VIBE_HOME", raising=False)
    monkeypatch.delenv("CLINE_MCP_SETTINGS_PATH", raising=False)
    monkeypatch.setenv("PATH", "")  # never the real `claude`
    launcher = Path(agents.launcher())
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    return user


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_install_and_uninstall_keep_everything_else(home):
    settings = home / ".gemini" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {"other": {"command": "x"}},
                "hooks": {"AfterAgent": [{"hooks": [{"type": "command", "command": "mine"}]}]},
            }
        ),
        encoding="utf-8",
    )
    agents.run("gemini", install=True)
    agents.run("gemini", install=True)  # idempotent
    data = _json(settings)
    assert data["mcpServers"]["catalyst"] == {"command": agents.launcher(), "args": ["mcp"]}
    assert [h["hooks"][0]["command"] for h in data["hooks"]["AfterAgent"]] == [
        "mine",
        f"{agents.launcher()} hook stop --format gemini",
    ]
    assert (home / ".gemini" / "settings.json.before-catalyst").is_file()
    assert [r for r in agents.status() if r["agent"] == "gemini"][0]["installed"]
    agents.run("gemini", install=False)
    assert _json(settings) == {
        "theme": "dark",
        "mcpServers": {"other": {"command": "x"}},
        "hooks": {"AfterAgent": [{"hooks": [{"type": "command", "command": "mine"}]}]},
    }


def test_every_agent_installs_at_user_level(home):
    for agent in agents.AGENTS:
        agents.run(agent, install=True)
    rows = {r["agent"]: r for r in agents.status()}
    assert all(r["installed"] for r in rows.values()), rows
    assert rows["claude-code"]["parts"]["mcp (user scope)"] is None  # no `claude` on PATH
    hooks = _json(home / ".copilot" / "hooks" / "catalyst.json")["hooks"]
    assert "--format json" in hooks["agentStop"][0]["bash"]
    toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert toml.count("[mcp_servers.catalyst]") == 1 and '"mcp"' in toml
    for agent in agents.AGENTS:
        agents.run(agent, install=False)
    assert not (home / ".copilot" / "hooks" / "catalyst.json").exists()
    assert not (home / ".codex" / "config.toml").exists()  # catalyst created it: removed (BUG-000068)
    assert not any(r["installed"] for r in agents.status() if r["agent"] != "claude-code")


def _tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


@pytest.mark.parametrize("agent", agents.AGENTS)
def test_install_then_uninstall_leaves_a_machine_without_the_agent_as_it_was(home, agent):
    """BUG-000068: a file catalyst created is never backed up, and uninstall
    removes it and the directories it leaves empty."""
    before = _tree(home)
    agents.run(agent, install=True)
    agents.run(agent, install=True)  # a second install rewrites catalyst's own files: still no backup
    assert not [p for p in _tree(home) if p.endswith(".before-catalyst")], agent
    agents.run(agent, install=False)
    assert _tree(home) == before


def test_a_users_file_is_backed_up_once_with_the_users_content_and_kept_on_uninstall(home):
    mine = {"theme": "dark"}
    config = home / ".qwen" / "settings.json"
    config.parent.mkdir()
    config.write_text(json.dumps(mine), encoding="utf-8")
    agents.run("qwen", install=True)
    agents.run("qwen", install=True)
    assert _json(home / ".qwen" / "settings.json.before-catalyst") == mine
    agents.run("qwen", install=False)
    assert _json(config) == mine


def test_a_users_toml_file_with_only_catalysts_blocks_left_is_not_removed_when_backed_up(home):
    hooks = home / ".vibe" / "hooks.toml"
    hooks.parent.mkdir()
    hooks.write_text('[[hooks]]\nname = "mine"\ntype = "post_agent"\ncommand = "y"\n', encoding="utf-8")
    agents.run("vibe", install=True)
    assert (home / ".vibe" / "hooks.toml.before-catalyst").is_file()
    assert not (home / ".vibe" / "config.toml.before-catalyst").exists()  # created by catalyst
    agents.run("vibe", install=False)
    assert 'name = "mine"' in hooks.read_text(encoding="utf-8")
    assert not (home / ".vibe" / "config.toml").exists()


def test_a_file_that_is_not_plain_json_is_never_rewritten(home, capsys):
    mcp = home / ".cursor" / "mcp.json"
    mcp.parent.mkdir()
    mcp.write_text('{\n  // mine\n  "mcpServers": {}\n}\n', encoding="utf-8")
    assert main(["agent", "install", "cursor"]) == 1
    assert "add this yourself" in capsys.readouterr().err
    assert "// mine" in mcp.read_text(encoding="utf-8")


def test_the_claude_code_plugin_runs_what_the_installer_writes(home):
    plugin = _json(PLUGIN)
    launcher = '"${CATALYST_HOME:-$HOME/.catalyst}/bin/catalyst"'  # CATALYST_HOME honoured (BUG-000048)
    assert plugin["mcpServers"]["catalyst"] == {"command": "sh", "args": ["-c", f"exec {launcher} mcp"]}
    stop = plugin["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert stop == f"{launcher} hook stop"
    assert agents.changes("claude-code")[0].value[0]["hooks"][0]["command"].endswith("hook stop")
    start = plugin["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert start == f"{launcher} hook start --quiet"
    session_start = agents.changes("claude-code")[1].value
    assert isinstance(session_start, list) and session_start[0]["hooks"][0]["command"].endswith("hook start --quiet")


def test_status_prints_each_agents_parts(home, capsys):
    agents.run("codex", install=True)
    assert main(["agent", "status", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["agent"] for r in rows} == set(agents.AGENTS)
    assert [r["installed"] for r in rows if r["agent"] == "codex"] == [True]
    assert schema_check.problems(rows, schema_check.load("agent-status")) == []


def test_codex_gets_both_hooks_where_codex_home_says(home, tmp_path, monkeypatch):
    """BUG-000048: a session-start hook as Claude Code has, in $CODEX_HOME/hooks.json beside config.toml."""
    agents.run("codex", install=True)
    hooks = _json(home / ".codex" / "hooks.json")["hooks"]
    assert hooks["Stop"][0]["hooks"][0]["command"].endswith("hook stop --format json")
    assert hooks["SessionStart"][0]["hooks"][0]["command"].endswith("hook start --quiet")
    agents.run("codex", install=False)
    codex = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex))
    agents.run("codex", install=True)
    assert set(_json(codex / "hooks.json")["hooks"]) == {"Stop", "SessionStart"}
    assert "[mcp_servers.catalyst]" in (codex / "config.toml").read_text(encoding="utf-8")
    assert [r["installed"] for r in agents.status() if r["agent"] == "codex"] == [True]
    agents.run("codex", install=False)
    assert not (codex / "hooks.json").exists()  # catalyst created it: removed (BUG-000068)


def test_vibe_gets_its_server_and_hooks_in_toml_and_keeps_the_users_own(home):
    """Mistral Vibe: `[[mcp_servers]]` in config.toml, `[[hooks]]` in hooks.toml; catalyst's
    blocks are found by the launcher's path, so the user's blocks under the same headers stay."""
    vibe = home / ".vibe"
    vibe.mkdir()
    mine = 'model = "devstral"\n\n[[mcp_servers]]\nname = "other"\ntransport = "stdio"\ncommand = "x"\n'
    (vibe / "config.toml").write_text(mine, encoding="utf-8")
    (vibe / "hooks.toml").write_text('[[hooks]]\nname = "mine"\ntype = "post_agent"\ncommand = "y"\n', encoding="utf-8")
    agents.run("vibe", install=True)
    agents.run("vibe", install=True)  # idempotent
    config = (vibe / "config.toml").read_text(encoding="utf-8")
    hooks = (vibe / "hooks.toml").read_text(encoding="utf-8")
    assert config.count("[[mcp_servers]]") == 2 and config.count('name = "catalyst"') == 1
    assert config.startswith(mine.rstrip("\n"))
    assert hooks.count("[[hooks]]") == 4 and 'name = "mine"' in hooks
    assert "hook start --format vibe" in hooks and "hook stop --format gemini" in hooks
    edit = next(h for h in tomllib.loads(hooks)["hooks"] if h["type"] == "post_tool")  # BUG-000120
    assert edit["command"] == f"{agents.launcher()} hook edit"
    pattern = re.compile(edit["match"].removeprefix("re:"))  # Vibe matches the whole name
    writes = ("edit", "write_file", "bash", "git_bash", "windows_shell", "powershell")
    assert all(pattern.fullmatch(name) for name in writes)
    assert not any(pattern.fullmatch(name) for name in ("read_file", "grep", "bash_output", "mcp_catalyst.catalyst"))
    assert (vibe / "config.toml.before-catalyst").read_text(encoding="utf-8") == mine
    assert [r["installed"] for r in agents.status() if r["agent"] == "vibe"] == [True]
    agents.run("vibe", install=False)
    assert (vibe / "config.toml").read_text(encoding="utf-8") == mine
    assert "catalyst" not in (vibe / "hooks.toml").read_text(encoding="utf-8")
    assert [r["installed"] for r in agents.status() if r["agent"] == "vibe"] == [False]


def test_vibe_wired_before_the_edit_hook_is_reported_as_incomplete(home):
    """BUG-000120: one of catalyst's hooks missing, and `agent status` says to install again."""
    agents.run("vibe", install=True)
    file = home / ".vibe" / "hooks.toml"
    chunks = agents._toml_chunks(file.read_text(encoding="utf-8"))
    file.write_text("".join(c for c in chunks if "post_tool" not in c), encoding="utf-8")
    parts = next(r for r in agents.status() if r["agent"] == "vibe")["parts"]
    assert parts == {"config.toml [[mcp_servers]]": True, "hooks.toml [[hooks]]": False}
    agents.run("vibe", install=True)
    assert next(r for r in agents.status() if r["agent"] == "vibe")["installed"]


def test_vibe_home_is_honoured(home, tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_HOME", str(tmp_path / "vibe-home"))
    agents.run("vibe", install=True)
    assert "[[mcp_servers]]" in (tmp_path / "vibe-home" / "config.toml").read_text(encoding="utf-8")
    assert not (home / ".vibe").exists()


@pytest.mark.parametrize(
    ("agent", "mcp", "hooks"),
    [
        ("qwen", ".qwen/settings.json", ".qwen/settings.json"),
        ("junie", ".junie/mcp/mcp.json", ".junie/config.json"),
        ("devin", ".config/devin/mcp_config.json", ".config/devin/config.json"),
    ],
)
def test_agents_with_claude_shaped_hooks_get_a_blocking_stop(home, agent, mcp, hooks):
    """Qwen Code, Junie and Devin read Claude Code's hook shape: exit 2 on Stop keeps the agent working."""
    agents.run(agent, install=True)
    assert _json(home / mcp)["mcpServers"]["catalyst"] == {"command": agents.launcher(), "args": ["mcp"]}
    wired = _json(home / hooks)["hooks"]
    assert wired["Stop"][0]["hooks"][0]["command"].endswith("hook stop")
    assert wired["SessionStart"][0]["hooks"][0]["command"].endswith("hook start --format json")
    agents.run(agent, install=False)
    assert not (home / hooks).exists() and not (home / mcp).exists()  # catalyst created them (BUG-000068)


def test_grok_gets_its_server_in_toml_and_a_hooks_file_of_its_own(home):
    grok = home / ".grok"
    grok.mkdir()
    (grok / "config.toml").write_text('model = "grok-code"\n', encoding="utf-8")
    agents.run("grok", install=True)
    toml = (grok / "config.toml").read_text(encoding="utf-8")
    assert toml.startswith('model = "grok-code"') and toml.count("[mcp_servers.catalyst]") == 1
    assert set(_json(grok / "hooks" / "catalyst.json")["hooks"]) == {"SessionStart", "Stop"}
    agents.run("grok", install=False)
    assert (grok / "config.toml").read_text(encoding="utf-8") == 'model = "grok-code"\n'
    assert not (grok / "hooks" / "catalyst.json").exists()


def test_kimi_gets_its_hooks_in_toml_and_its_server_in_json(home):
    agents.run("kimi", install=True)
    toml = (home / ".kimi-code" / "config.toml").read_text(encoding="utf-8")
    assert toml.count("[[hooks]]") == 2 and 'event = "Stop"' in toml and "hook start --quiet" in toml
    assert "catalyst" in _json(home / ".kimi-code" / "mcp.json")["mcpServers"]
    agents.run("kimi", install=False)
    assert not (home / ".kimi-code").exists()  # catalyst created it all (BUG-000068)


def test_mcp_only_agents_get_the_server_under_their_own_key(home, tmp_path, monkeypatch):
    agents.run("amp", install=True)
    assert "catalyst" in _json(home / ".config" / "amp" / "settings.json")["amp.mcpServers"]
    agents.run("zed", install=True)
    assert "catalyst" in _json(home / ".config" / "zed" / "settings.json")["context_servers"]
    override = tmp_path / "cline.json"
    monkeypatch.setenv("CLINE_MCP_SETTINGS_PATH", str(override))
    agents.run("cline", install=True)
    assert "catalyst" in _json(override)["mcpServers"]
    assert set(agents.MCP_ONLY) <= set(agents.AGENTS)
    assert all(len(agents.changes(a)) == 1 for a in agents.MCP_ONLY)


def test_status_says_which_agents_agent_run_can_drive(home, capsys):
    """REQ-000138 (TEST-000587): `binary` from the run adapter, `runnable` when it is on PATH."""
    found = {"claude": "/usr/local/bin/claude"}
    rows = {r["agent"]: r for r in agents.status(which=found.get)}
    assert (rows["claude-code"]["binary"], rows["claude-code"]["runnable"]) == ("claude", True)
    assert (rows["gemini"]["binary"], rows["gemini"]["runnable"]) == ("gemini", False)
    assert (rows["codex"]["binary"], rows["codex"]["runnable"]) == (None, False)
    assert (rows["vscode"]["binary"], rows["vscode"]["runnable"]) == (None, False)
    assert schema_check.problems(list(rows.values()), schema_check.load("agent-status")) == []


# --- Copilot's slash command (REQ-000148) ----------------------------------------
def test_the_after_tool_hooks_see_shell_commands_without_making_them_wait(home):
    """BUG-000116: Claude Code's run in the background, a failing command is its own event, and the plugin agrees."""
    agents.run("claude-code", install=True)
    hooks = _json(home / ".claude" / "settings.json")["hooks"]
    edit, shell = hooks["PostToolUse"]
    assert edit["matcher"] == agents.EDIT_TOOLS and "async" not in edit["hooks"][0]
    assert shell["matcher"] == agents.SHELL_TOOLS and shell["hooks"][0]["async"] is True
    assert hooks["PostToolUseFailure"] == [shell]
    plugin = _json(PLUGIN)["hooks"]
    for event in ("PostToolUse", "PostToolUseFailure"):
        assert [(e["matcher"], e["hooks"][0].get("async")) for e in plugin[event]] == [
            (e["matcher"], e["hooks"][0].get("async")) for e in hooks[event]
        ]
    agents.run("claude-code", install=False)
    assert not (home / ".claude" / "settings.json").exists()  # it held nothing else


def test_copilot_gets_an_after_tool_hook_for_the_tools_that_write(home):
    agents.run("copilot", install=True)
    (entry,) = _json(home / ".copilot" / "hooks" / "catalyst.json")["hooks"]["postToolUse"]
    assert set(entry["matcher"].split("|")) >= {"edit", "create", "bash", "powershell"}
    assert entry["bash"] == agents._background(agents._cmd("hook", "edit"))


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell line")
def test_a_background_hook_line_hands_its_input_on_and_returns_at_once(tmp_path):
    """The command waits for `go`, which is made only after the line returned: it cannot have been waited for."""
    go, part, got = tmp_path / "go", tmp_path / "part", tmp_path / "got"
    line = agents._background(f"(until [ -e '{go}' ]; do sleep 0.1; done; cat > '{part}'; mv '{part}' '{got}')")
    data = '{"a": "it\'s 100%"}'
    done = subprocess.run(["bash", "-c", line], input=data, text=True, capture_output=True, check=True, timeout=60)
    assert done.stdout == "" and not got.exists()
    go.touch()
    deadline = time.monotonic() + 60
    while not got.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert got.read_text(encoding="utf-8") == data


def test_copilot_gets_one_slash_command_at_user_level(home, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    skill = home / ".copilot" / "skills" / "catalyst" / "SKILL.md"
    agents.run("copilot", install=True)
    first = skill.read_bytes()
    agents.run("copilot", install=True)
    assert skill.read_bytes() == first and not list(project.iterdir())
    assert [p.name for p in (home / ".copilot" / "skills").iterdir()] == ["catalyst"]  # none of Copilot's own names
    (row,) = [r for r in agents.status() if r["agent"] == "copilot"]
    assert row["installed"] and row["parts"]["catalyst/SKILL.md"]
    skill.unlink()
    (row,) = [r for r in agents.status() if r["agent"] == "copilot"]
    assert not row["installed"] and not row["parts"]["catalyst/SKILL.md"]


def test_copilots_slash_command_asks_the_server_and_allows_no_tool():
    _, front, body = agents.COPILOT_SKILL.split("---\n", 2)
    fields = {key: value for key, _, value in (line.partition(": ") for line in front.splitlines())}
    assert fields.keys() == {"name", "description", "disable-model-invocation"}  # no `allowed-tools`
    assert fields["name"] == "catalyst" and len(fields["description"]) <= 1024
    assert body.count("$ARGUMENTS") == 1
    for said in ("`command` tool", "`catalyst` MCP server", "`name`", "`arguments`", "`cwd`", "no catalyst project"):
        assert said in body


def test_a_persons_own_copilot_skills_are_never_touched(home):
    skills = home / ".copilot" / "skills"
    for name in ("catalyst", "mine"):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"my own {name}\n", encoding="utf-8")
    before = {p: p.read_bytes() for p in skills.rglob("*") if p.is_file()}
    assert any("left alone" in line for line in agents.run("copilot", install=True))
    agents.run("copilot", install=False)
    assert {p: p.read_bytes() for p in skills.rglob("*") if p.is_file()} == before

    (skills / "catalyst" / "SKILL.md").unlink()
    (skills / "catalyst").rmdir()
    agents.run("copilot", install=True)
    agents.run("copilot", install=False)
    assert sorted(p.name for p in skills.iterdir()) == ["mine"]
