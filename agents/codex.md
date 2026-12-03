# Catalyst — OpenAI Codex entry

You are running catalyst as **OpenAI Codex** (the Codex CLI or IDE
extension). Codex loads `AGENTS.md`, which sends you here. Load
`BOOTSTRAP.md` from this repository and follow it top to bottom. It is the
single source of truth; this file only records what Codex adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install codex` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent codex`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent codex
```

Once per machine, at user level, never in the project:

- `catalyst agent install codex` registers the `catalyst mcp` server as
  `[mcp_servers.catalyst]` in `config.toml`, and the `Stop` hook (`catalyst
  hook stop --format json`) and the silent `SessionStart` hook (`catalyst
  hook start --quiet`) in `hooks.json`, both in `$CODEX_HOME` (else
  `~/.codex`). The server's instructions carry the laws.
- `catalyst open --agent codex` records Codex as this user's agent for a
  project.

Never write an `AGENTS.md` or `.codex/` configuration into a deployed
project: the project holds `catalyst.toml` and nothing else of catalyst
(law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** none to rely on. Run the analysis passes of
  `ANALYSIS-PLAYBOOK.md` one after the other, each in a fresh context, and
  reconcile only when all are done.
- **Persistent memory:** none; `catalyst where` and `catalyst open` read
  the record each session.
- **Slash commands:** Codex shows no MCP prompts. Treat a `/name` the user
  types (for example `/check-rules`) as the command of `CODE-OF-CONDUCT.md`
  §4 and call the server's `command` tool with that name for its procedure.
- **Sandbox and approvals:** keep the user's approval mode. Never run with
  a mode that bypasses approvals on the user's behalf (laws L3, L4).

Everything else: `BOOTSTRAP.md`.
