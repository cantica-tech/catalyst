# Catalyst — Mistral Vibe (`vibe`) entry

You are running catalyst as **Mistral Vibe**. Vibe loads `AGENTS.md`, which
sends you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it
top to bottom. It is the single source of truth; this file only records what
Mistral Vibe adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install vibe` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent vibe`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent vibe
```

Once per machine, at user level, never in the project:

- `catalyst agent install vibe` adds a `[[mcp_servers]]` table named
  `catalyst` to `config.toml` and three `[[hooks]]` tables to `hooks.toml`,
  in `$VIBE_HOME`, else `~/.vibe`: `session_start` runs `catalyst hook
  start --format vibe` (where the project stands, and the laws, as
  additional context), `post_tool` runs `catalyst hook edit` after a tool
  that writes a file (which session wrote it) and `post_agent` runs
  `catalyst hook stop --format gemini` (denies the end of a turn while the
  check fails on what the session broke; Vibe retries with the reason).
- `catalyst open --agent vibe` records Mistral Vibe as this user's agent
  for a project.

Never write a `.vibe/` folder into a deployed project: the project holds
`catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Vibe has them. Use them for the analysis passes of
  `ANALYSIS-PLAYBOOK.md`, launched together so no pass sees another's
  output before reconciliation; where they cannot run in parallel, run each
  in a fresh context, one after the other.
  Vibe's sub-agents get no MCP tools: they run `catalyst` from the shell.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** Vibe shows MCP tools, not prompts. Treat a `/name`
  the user types as the command of `CODE-OF-CONDUCT.md` §4 and call
  `catalyst_command` (the server's `command` tool, as Vibe names it); run
  the CLI with `catalyst_catalyst`.

Everything else: `BOOTSTRAP.md`.
