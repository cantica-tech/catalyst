"""`catalyst agent install|uninstall|status <agent>`: wire catalyst into an
agent at user level (roadmap R3.1c, what-is-going-on 15) — never in a project.

Each agent gets the `catalyst mcp` server (commands, CLI, invariants) and,
where its hooks need it, the end-of-turn check (`catalyst hook stop`) and the
session-start invariants (`catalyst hook start`), in the agent's own format.
Only the agent's user-level files are touched; catalyst's entries are found
again by the launcher path, so uninstall leaves everything else as it was.
A file that holds something of the user's is backed up once
(`<file>.before-catalyst`) before catalyst first changes it; a file catalyst
created is never backed up, and uninstall removes it (and the directories it
leaves empty) once nothing of the user's is left in it. A file that is not
plain JSON is never rewritten: its snippet is printed for the user to add.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import project_file

# Wired in full (MCP server, session start, an end-of-turn check that blocks) or, where an
# agent's hooks cannot block or are not documented, its MCP server alone (MCP_ONLY).
AGENTS = (
    "claude-code",
    "copilot",
    "vscode",
    "cursor",
    "codex",
    "gemini",
    "vibe",
    "qwen",
    "junie",
    "grok",
    "devin",
    "kimi",
    "kiro",
    "antigravity",
    "amp",
    "cline",
    "augment",
    "zed",
)
MCP_ONLY = ("vscode", "kiro", "antigravity", "amp", "cline", "augment", "zed")
SERVER = "catalyst"


class AgentError(Exception):
    pass


def launcher() -> str:
    bin_dir = project_file.home() / "bin"
    return str(bin_dir / ("catalyst.cmd" if os.name == "nt" else "catalyst"))


def _cmd(*args: str) -> str:
    path = launcher()
    return " ".join([f'"{path}"' if " " in path else path, *args])


def vscode_user_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Code" / "User"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Code" / "User"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Code" / "User"


@dataclass
class Change:
    file: Path
    path: tuple[str, ...]  # where in the JSON
    value: object  # what catalyst puts there (a dict entry, or list items)


EDIT_TOOLS = "Edit|Write|MultiEdit|NotebookEdit"  # Claude Code's tools that write a file their input names
SHELL_TOOLS = "Bash|PowerShell"  # Claude Code's shells: the hook looks for the files a command names (BUG-000116)
COPILOT_WRITES = "edit|create|apply_patch|bash|powershell"  # Copilot's tools that write a file
VIBE_WRITES = "re:edit|write_file|bash|git_bash|windows_shell|powershell"  # Mistral Vibe's, the last three on Windows


def _hook(command: str, **extra) -> dict:
    return {"hooks": [{"type": "command", "command": command, **extra}]}


def _background(command: str) -> str:
    """A shell line that hands its stdin to `command` and does not wait for it."""
    return f"input=$(cat); (printf '%s' \"$input\" | {command}) >/dev/null 2>&1 &"


def changes(agent: str) -> list[Change]:
    """What `install` writes, per agent (JSON files; Codex's TOML aside)."""
    home = Path.home()
    server = {"command": launcher(), "args": ["mcp"]}
    if agent == "claude-code":  # the MCP server goes through `claude mcp add --scope user`
        settings = home / ".claude" / "settings.json"
        shell = {"matcher": SHELL_TOOLS, **_hook(_cmd("hook", "edit"), **{"async": True})}
        return [
            Change(settings, ("hooks", "Stop"), [_hook(_cmd("hook", "stop"))]),
            # the session's baseline (ADR-002); the MCP server already carries the laws, so it prints nothing
            Change(settings, ("hooks", "SessionStart"), [_hook(_cmd("hook", "start", "--quiet"))]),
            # the files the session's edit tools write, so its Stop hook knows another session's from its own
            # (BUG-000098), and those its shell commands do (BUG-000116): in the background, so no command waits for it;
            # one that exits non-zero is a separate event
            Change(
                settings,
                ("hooks", "PostToolUse"),
                [{"matcher": EDIT_TOOLS, **_hook(_cmd("hook", "edit"))}, shell],
            ),
            Change(settings, ("hooks", "PostToolUseFailure"), [shell]),
        ]
    if agent == "copilot":  # Copilot CLI; its hooks directory is read by VS Code's agent too
        return [
            Change(
                home / ".copilot" / "mcp-config.json",
                ("mcpServers", SERVER),
                {"type": "local", **server, "tools": ["*"]},
            ),
            Change(
                home / ".copilot" / "hooks" / "catalyst.json",
                (),
                {
                    "version": 1,
                    "hooks": {
                        "sessionStart": [
                            {
                                "type": "command",
                                "bash": _cmd("hook", "start", "--format", "json"),
                                "powershell": _cmd("hook", "start", "--format", "json"),
                                "timeoutSec": 30,
                            }
                        ],
                        # the files its tools write (BUG-000116); in the background, so no tool waits for it
                        "postToolUse": [
                            {
                                "type": "command",
                                "matcher": COPILOT_WRITES,
                                "bash": _background(_cmd("hook", "edit")),
                                "powershell": _cmd("hook", "edit"),
                                "timeoutSec": 30,
                            }
                        ],
                        "agentStop": [
                            {
                                "type": "command",
                                "bash": _cmd("hook", "stop", "--format", "json"),
                                "powershell": _cmd("hook", "stop", "--format", "json"),
                                "timeoutSec": 120,
                            }
                        ],
                    },
                },
            ),
        ]
    if agent == "vscode":
        return [Change(vscode_user_dir() / "mcp.json", ("servers", SERVER), {"type": "stdio", **server})]
    if agent == "cursor":
        return [
            Change(home / ".cursor" / "mcp.json", ("mcpServers", SERVER), {"type": "stdio", **server}),
            Change(
                home / ".cursor" / "hooks.json",
                ("hooks", "sessionStart"),
                [{"command": _cmd("hook", "start", "--format", "cursor")}],
            ),
            Change(
                home / ".cursor" / "hooks.json",
                ("hooks", "stop"),
                [{"command": _cmd("hook", "stop", "--format", "cursor")}],
            ),
        ]
    if agent == "codex":  # the MCP server is a TOML table in config.toml (see _codex_toml)
        hooks = codex_home() / "hooks.json"
        return [
            Change(hooks, ("hooks", "Stop"), [_hook(_cmd("hook", "stop", "--format", "json"))]),
            # the session's baseline (ADR-002); the MCP server already carries the laws, so it prints nothing
            Change(hooks, ("hooks", "SessionStart"), [_hook(_cmd("hook", "start", "--quiet"))]),
        ]
    if agent == "gemini":
        return [
            Change(home / ".gemini" / "settings.json", ("mcpServers", SERVER), server),
            Change(
                home / ".gemini" / "settings.json",
                ("hooks", "AfterAgent"),
                [_hook(_cmd("hook", "stop", "--format", "gemini"))],
            ),
        ]
    if agent in ("vibe", "kimi", "grok"):  # TOML mostly (see toml_blocks)
        return _toml_agent_json(agent)
    if agent in ("qwen", "junie", "devin"):  # hooks in Claude Code's shape: exit 2 blocks a stop
        mcp, hooks = {  # (the MCP servers' file, the hooks' file)
            "qwen": (home / ".qwen" / "settings.json", home / ".qwen" / "settings.json"),
            "junie": (home / ".junie" / "mcp" / "mcp.json", home / ".junie" / "config.json"),
            "devin": (home / ".config" / "devin" / "mcp_config.json", home / ".config" / "devin" / "config.json"),
        }[agent]
        return [
            Change(mcp, ("mcpServers", SERVER), server),
            Change(hooks, ("hooks", "SessionStart"), [_hook(_cmd("hook", "start", "--format", "json"))]),
            Change(hooks, ("hooks", "Stop"), [_hook(_cmd("hook", "stop"))]),
        ]
    mcp_only = {  # (file, key path) of the MCP server entry
        "kiro": (home / ".kiro" / "settings" / "mcp.json", ("mcpServers", SERVER)),
        "antigravity": (home / ".gemini" / "config" / "mcp_config.json", ("mcpServers", SERVER)),
        "amp": (home / ".config" / "amp" / "settings.json", ("amp.mcpServers", SERVER)),
        "cline": (cline_mcp_settings(), ("mcpServers", SERVER)),
        "augment": (home / ".augment" / "settings.json", ("mcpServers", SERVER)),
        "zed": (home / ".config" / "zed" / "settings.json", ("context_servers", SERVER)),
    }
    if agent in mcp_only:
        file, path = mcp_only[agent]
        return [Change(file, path, server)]
    raise AgentError(f"unknown agent '{agent}' (one of: {', '.join(AGENTS)})")


def _toml_agent_json(agent: str) -> list[Change]:
    """The JSON half of an agent whose main configuration is TOML (see `toml_blocks`)."""
    home = Path.home()
    if agent == "kimi":  # Kimi Code: the MCP server in mcp.json, the hooks in config.toml
        return [
            Change(home / ".kimi-code" / "mcp.json", ("mcpServers", SERVER), {"command": launcher(), "args": ["mcp"]})
        ]
    if agent == "grok":  # Grok Build: the MCP server in config.toml, a hooks file of catalyst's own
        return [
            Change(
                home / ".grok" / "hooks" / "catalyst.json",
                (),
                {
                    "hooks": {
                        "SessionStart": [_hook(_cmd("hook", "start", "--format", "json"))],
                        "Stop": [_hook(_cmd("hook", "stop"))],
                    }
                },
            )
        ]
    return []  # Mistral Vibe: TOML only


def cline_mcp_settings() -> Path:
    """Cline CLI's MCP settings: `$CLINE_MCP_SETTINGS_PATH`, else under `~/.cline/data/settings`."""
    override = os.environ.get("CLINE_MCP_SETTINGS_PATH")
    return Path(override) if override else Path.home() / ".cline" / "data" / "settings" / "cline_mcp_settings.json"


# --- text files of catalyst's own ------------------------------------------------
TEXT_MARK = "<!-- written by `catalyst agent install`; `catalyst agent uninstall` removes it -->"
"""In every text file catalyst writes for an agent: a file without it is the person's, never touched."""

COPILOT_SKILL = f"""---
name: catalyst
description: Run a catalyst command (such as sync-framework or check-rules) in a project that has a catalyst.toml.
disable-model-invocation: true
---
{TEXT_MARK}

Run a catalyst command. What the person typed after `/catalyst`:

$ARGUMENTS

1. The first word is the command, with or without a leading `/`; the rest are its arguments, passed on as typed.
2. Call the `command` tool of the `{SERVER}` MCP server with `name`, `arguments` and, as `cwd`, the folder you work in.
   It returns the project's own procedure for that command. Follow it.
3. When nothing was typed, call the tool without `name`, show the commands it lists, and ask which one to run.
4. When the tool says there is no catalyst project here, or no such command, say so and change nothing.

A tool that is refused stays refused: say which one, and do not get the same thing done another way.
"""
"""Copilot makes a personal skill a slash command: `/catalyst <command> [<arguments>]` (REQ-000148). One skill
for all, so it never clashes with Copilot's own `/help` or `/share`, and lists no project's commands."""


def text_files(agent: str) -> dict[Path, str]:
    """The text files `install` writes for an agent, each wholly catalyst's own (`TEXT_MARK`)."""
    if agent == "copilot":
        return {Path.home() / ".copilot" / "skills" / SERVER / "SKILL.md": COPILOT_SKILL}
    return {}


def _text_present(file: Path) -> bool:
    return file.is_file() and TEXT_MARK in file.read_text(encoding="utf-8", errors="replace")


def _text_apply(file: Path, text: str, install: bool) -> str:
    """Write or remove one of catalyst's text files; the person's own of that name is left alone, and said."""
    if os.path.lexists(file) and not _text_present(file):
        return f"{file}: left alone, it is not catalyst's" + (" (rename it, then install again)" if install else "")
    if install:
        _write(file, text, users=False)
    elif file.is_file():
        _remove(file)
    return f"{file}: {'set' if install else 'removed'} (catalyst's own file)"


# --- JSON files ---------------------------------------------------------------
def _ours(item) -> bool:
    # the launcher's path as it reads inside JSON text (a Windows path's backslashes are escaped)
    return json.dumps(launcher())[1:-1] in json.dumps(item)


def _load(file: Path) -> dict:
    if not file.is_file():
        return {}
    try:
        data = json.loads(file.read_text(encoding="utf-8") or "{}")
    except ValueError as exc:
        raise AgentError(f"{file} is not plain JSON (comments?): {exc}") from exc
    if not isinstance(data, dict):
        raise AgentError(f"{file} does not hold a JSON object")
    return data


def _backup_path(file: Path) -> Path:
    return file.with_name(file.name + ".before-catalyst")


def _write(file: Path, text: str, users: bool) -> None:
    """Write `text` to `file`, first backing the file up once — only when it
    holds something of the user's (`users`): a file catalyst created, or that
    holds nothing but catalyst's entries, is never backed up (BUG-000068)."""
    file.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_path(file)
    if users and file.is_file() and not backup.exists():
        shutil.copy2(file, backup)
    file.write_text(text, encoding="utf-8")


def _remove(file: Path) -> None:
    """Remove a file that holds nothing of the user's, then each parent
    directory it leaves empty, up to the home directory, so an install
    followed by an uninstall leaves the machine as it was (BUG-000068)."""
    file.unlink()
    home = Path.home().resolve()
    parent = file.parent.resolve()
    while parent != home and home in parent.parents and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent


def _settle(file: Path, text: str, users: bool, install: bool) -> str:
    """Install writes `text`; uninstall removes a file left with nothing of
    the user's and never backed up, else writes `text`. Returns the verb."""
    if not install and not users and file.is_file() and not _backup_path(file).exists():
        _remove(file)
        return "removed"
    if install or file.is_file():
        _write(file, text, users)
    return "set" if install else "cleared"


def _pruned(value):
    """`value` without the containers left empty (an empty object or list)."""
    if isinstance(value, dict):
        kept = {k: _pruned(v) for k, v in value.items()}
        return {k: v for k, v in kept.items() if v not in ({}, [])}
    if isinstance(value, list):
        return [v for v in (_pruned(i) for i in value) if v not in ({}, [])]
    return value


def _users_json(data: dict, group: list[Change]) -> bool:
    """Whether a JSON file holds anything besides catalyst's entries."""
    rest = copy.deepcopy(data)
    for change in group:
        rest = _apply(rest, change, False)
    return bool(_pruned(rest))


def _apply(data: dict, change: Change, install: bool) -> dict:
    if not change.path:  # a file of catalyst's own
        return change.value if install else {}
    node = data
    chain = []  # (container, key) down catalyst's path, to drop what uninstall empties
    for key in change.path[:-1]:
        chain.append((node, key))
        node = node.setdefault(key, {}) if install else node.get(key, {})
        if not isinstance(node, dict):
            raise AgentError(f"{change.file}: '{key}' is not an object")
    last = change.path[-1]
    removed = False
    if isinstance(change.value, list):  # hook entries: ours replaced, others kept
        kept = [item for item in node.get(last, []) if not _ours(item)]
        if install:
            node[last] = kept + change.value
        elif kept:
            removed = len(kept) != len(node.get(last, []))
            node[last] = kept
        else:
            removed = last in node
            node.pop(last, None)
    elif install:
        node[last] = change.value
    elif _ours(node.get(last)):
        removed = True
        node.pop(last, None)
    if removed:  # the objects catalyst's entry leaves empty go too, never one it did not empty (BUG-000068)
        for parent, key in reversed(chain):
            if parent.get(key) != {}:
                break
            parent.pop(key)
    return data


def _present(change: Change) -> bool:
    try:
        node = _load(change.file)
    except AgentError:
        return False
    for key in change.path:
        node = node.get(key) if isinstance(node, dict) else None
    return node is not None and _ours(node)


# --- Codex: a TOML table in config.toml ------------------------------------------
def codex_home() -> Path:
    """Codex's configuration directory: `$CODEX_HOME`, else `~/.codex` (both of its files live there)."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _codex_toml() -> Path:
    return codex_home() / "config.toml"


CODEX_TABLE = re.compile(r"^\[mcp_servers\.catalyst\]\n(?:(?!\[).*\n?)*", re.M)


def _codex(install: bool) -> str:
    file = _codex_toml()
    text = file.read_text(encoding="utf-8") if file.is_file() else ""
    table = f'[mcp_servers.catalyst]\ncommand = {json.dumps(launcher())}\nargs = ["mcp"]\n'
    stripped = CODEX_TABLE.sub("", text).rstrip("\n")
    new = (stripped + "\n\n" + table if stripped else table) if install else (stripped + "\n" if stripped else "")
    if new != text:
        _settle(file, new, bool(stripped.strip()), install)
    return f"{file}: [mcp_servers.catalyst] {'set' if install else 'removed'}"


# --- TOML files with arrays of tables (Mistral Vibe) --------------------------------
@dataclass
class TomlBlock:
    """One table catalyst owns in an agent's TOML file: its header (an array
    of tables, `[[hooks]]`) and its body lines. catalyst's blocks are found
    again by the launcher's path in their text, so the user's own blocks under
    the same header are never touched."""

    file: Path
    header: str
    body: str


def _toml_mark() -> str:
    """The launcher's path as it reads inside a TOML basic string (escaped as JSON escapes it)."""
    return json.dumps(launcher())[1:-1]


def _toml_chunks(text: str) -> list[str]:
    """The file cut before each table header: the preamble, then one chunk per table."""
    return re.split(r"(?m)^(?=\[)", text)


def _toml_ours(chunk: str, headers: set[str]) -> bool:
    return chunk.split("\n", 1)[0].strip() in headers and _toml_mark() in chunk


def toml_blocks(agent: str) -> list[TomlBlock]:
    """What `install` writes into an agent's TOML files."""
    if agent == "kimi":  # Kimi Code: exit 2 on Stop starts another turn; SessionStart only observes
        config = Path.home() / ".kimi-code" / "config.toml"
        return [
            TomlBlock(
                config,
                "[[hooks]]",
                f'event = "SessionStart"\ncommand = {json.dumps(_cmd("hook", "start", "--quiet"))}\ntimeout = 60\n',
            ),
            TomlBlock(
                config, "[[hooks]]", f'event = "Stop"\ncommand = {json.dumps(_cmd("hook", "stop"))}\ntimeout = 180\n'
            ),
        ]
    if agent == "grok":
        return [
            TomlBlock(
                Path.home() / ".grok" / "config.toml",
                f"[mcp_servers.{SERVER}]",
                f'command = {json.dumps(launcher())}\nargs = ["mcp"]\n',
            )
        ]
    if agent == "vibe":
        home = vibe_home()
        launcher_str = json.dumps(launcher())
        return [
            TomlBlock(
                home / "config.toml",
                "[[mcp_servers]]",
                f'name = "{SERVER}"\ntransport = "stdio"\ncommand = {launcher_str}\nargs = ["mcp"]\n'
                # the first start after an upgrade can be slow, and `catalyst check` on a large criterion too
                "startup_timeout_sec = 30\ntool_timeout_sec = 300\n",
            ),
            TomlBlock(
                home / "hooks.toml",
                "[[hooks]]",
                'name = "catalyst-session-start"\ntype = "session_start"\n'
                f"command = {json.dumps(_cmd('hook', 'start', '--format', 'vibe'))}\ntimeout = 60\n"
                'description = "catalyst: record the session baseline, inject the project state and the laws"\n',
            ),
            # the files its tools write (BUG-000120); Vibe stops what a hook leaves in the background, so it waits
            TomlBlock(
                home / "hooks.toml",
                "[[hooks]]",
                f'name = "catalyst-edit"\ntype = "post_tool"\nmatch = "{VIBE_WRITES}"\n'
                f"command = {json.dumps(_cmd('hook', 'edit'))}\ntimeout = 30\n"
                'description = "catalyst: record the files the session writes"\n',
            ),
            TomlBlock(
                home / "hooks.toml",
                "[[hooks]]",
                'name = "catalyst-stop"\ntype = "post_agent"\n'
                f"command = {json.dumps(_cmd('hook', 'stop', '--format', 'gemini'))}\ntimeout = 180\n"
                'description = "catalyst: keep the turn going while it leaves new catalyst check failures"\n',
            ),
        ]
    return []


def _toml_apply(file: Path, blocks: list[TomlBlock], install: bool) -> str:
    text = file.read_text(encoding="utf-8") if file.is_file() else ""
    headers = {b.header for b in blocks}
    stripped = "".join(c for c in _toml_chunks(text) if not _toml_ours(c, headers)).rstrip("\n")
    ours = "\n".join(f"{b.header}\n{b.body}" for b in blocks)
    new = (stripped + "\n\n" + ours if stripped else ours) if install else (stripped + "\n" if stripped else "")
    if new != text:
        _settle(file, new, bool(stripped.strip()), install)
    return f"{file}: {'set' if install else 'removed'} " + ", ".join(sorted(headers))


def _toml_present(file: Path, header: str, wanted: int) -> bool:
    """Whether the file holds all of catalyst's blocks under a header: one wired before a hook was added does not."""
    if not file.is_file():
        return False
    return sum(_toml_ours(c, {header}) for c in _toml_chunks(file.read_text(encoding="utf-8"))) >= wanted


def vibe_home() -> Path:
    """Mistral Vibe's configuration directory: `$VIBE_HOME`, else `~/.vibe`."""
    return Path(os.environ.get("VIBE_HOME") or Path.home() / ".vibe")


# --- Claude Code: the MCP server through its own CLI -------------------------------
def _claude_mcp(install: bool) -> str:
    claude = shutil.which("claude")
    if claude is None:
        return (
            f"claude is not on PATH — add the server yourself: claude mcp add --scope user catalyst -- {launcher()} mcp"
        )
    subprocess.run([claude, "mcp", "remove", "--scope", "user", SERVER], capture_output=True, check=False)
    if not install:
        return "claude mcp: catalyst removed (user scope)"
    done = subprocess.run(
        [claude, "mcp", "add", "--scope", "user", SERVER, "--", launcher(), "mcp"],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise AgentError(f"claude mcp add failed: {done.stderr.strip() or done.stdout.strip()}")
    return "claude mcp: catalyst added (user scope, ~/.claude.json)"


def _claude_mcp_present() -> bool | None:
    claude = shutil.which("claude")
    if claude is None:
        return None
    done = subprocess.run([claude, "mcp", "get", SERVER], capture_output=True, text=True, check=False)
    return done.returncode == 0 and launcher() in done.stdout


# --- the verbs ---------------------------------------------------------------------
NOTES = {
    "copilot": "In Copilot CLI, type `/catalyst <command>`, e.g. `/catalyst check-rules`. VS Code's agent reads ~/.copilot/hooks too; register its MCP server with `catalyst agent install vscode`.",
    "gemini": "Gemini CLI connects to no MCP server in an untrusted folder: trust the project folder.",
    "codex": "Codex shows no MCP prompts: ask for a command by name, the agent uses the `command` tool.",
    "vibe": "Vibe shows MCP tools, not prompts: ask for a command by name, Vibe calls `catalyst_command`.",
    "devin": "Devin also runs the hooks in ~/.claude/settings.json: with claude-code wired too, catalyst's run twice.",
    "grok": "Grok Build's way of blocking a stop is not documented: its Stop hook exits 2, as Claude Code's does.",
    "kiro": "MCP server only: Kiro's hooks are not wired; run `catalyst hook start` and `catalyst check` yourself.",
    "antigravity": "MCP server only: Antigravity's hooks are not wired; run `catalyst hook start` and `catalyst check` yourself.",
    "amp": "MCP server only: Amp's hooks are plugins; run `catalyst hook start` and `catalyst check` yourself.",
    "cline": "MCP server only: Cline has no end-of-turn hook; run `catalyst hook start` and `catalyst check` yourself.",
    "augment": "MCP server only: Augment's Stop hook cannot block; run `catalyst hook start` and `catalyst check` yourself.",
    "zed": "MCP server only: Zed has no hooks; run `catalyst hook start` and `catalyst check` yourself.",
}


def run(agent: str, install: bool) -> list[str]:
    if not Path(launcher()).is_file() and install:
        raise AgentError(f"no launcher at {launcher()} — run `catalyst runtime install` first")
    lines = []
    grouped: dict[Path, list[Change]] = {}
    for change in changes(agent):
        grouped.setdefault(change.file, []).append(change)
    for file, group in grouped.items():
        try:
            data = _load(file)
        except AgentError:
            if install:
                snippet = {}
                for change in group:
                    _apply(snippet, change, True)
                raise AgentError(
                    f"{file} cannot be rewritten (not plain JSON); add this yourself:\n" + json.dumps(snippet, indent=2)
                ) from None
            raise
        users = _users_json(data, group)
        for change in group:
            data = _apply(data, change, install)
        verb = _settle(file, json.dumps(data, indent=2) + "\n", users, install)
        lines.append(f"{file}: {verb} " + ", ".join(".".join(c.path) or "(catalyst's own file)" for c in group))
    if agent == "codex":
        lines.append(_codex(install))
    by_file: dict[Path, list[TomlBlock]] = {}
    for block in toml_blocks(agent):
        by_file.setdefault(block.file, []).append(block)
    for file, blocks in by_file.items():
        lines.append(_toml_apply(file, blocks, install))
    lines += [_text_apply(file, text, install) for file, text in text_files(agent).items()]
    if agent == "claude-code":
        lines.append(_claude_mcp(install))
    if install and agent in NOTES:
        lines.append(f"note: {NOTES[agent]}")
    return lines


def status(which: Callable[[str], str | None] = shutil.which) -> list[dict]:
    """Each agent catalyst can wire: whether each part of its user-level wiring
    is in place (`installed`, `parts`), and the CLI `catalyst agent run` would
    start for it (`binary`, null with no run adapter) and whether that CLI is on
    PATH (`runnable`, REQ-000138). `which` finds a binary; tests pass a fake."""
    from catalyst import run as runs  # run imports journal; keep agents' import light

    rows = []
    for agent in AGENTS:
        parts = {".".join(c.path) or c.file.name: _present(c) for c in changes(agent)}
        if agent == "codex":
            file = _codex_toml()
            parts["mcp_servers.catalyst"] = file.is_file() and bool(
                CODEX_TABLE.search(file.read_text(encoding="utf-8"))
            )
        blocks = [(b.file, b.header) for b in toml_blocks(agent)]
        for file, header in blocks:
            parts[f"{file.name} {header}"] = _toml_present(file, header, blocks.count((file, header)))
        for file in text_files(agent):
            parts[f"{file.parent.name}/{file.name}"] = _text_present(file)
        if agent == "claude-code":
            parts["mcp (user scope)"] = _claude_mcp_present()
        binary, can_run = runs.runnable(agent, which)
        rows.append(
            {
                "agent": agent,
                "installed": all(v for v in parts.values() if v is not None),
                "parts": parts,
                "binary": binary,
                "runnable": can_run,
            }
        )
    return rows
