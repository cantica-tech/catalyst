# Catalyst — Cline (VS Code extension and `cline` CLI) entry

You are running catalyst as **Cline**. Cline loads `AGENTS.md`, which sends
you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it top to
bottom. It is the single source of truth; this file only records what Cline
adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install cline` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent cline`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent cline
```

Once per machine, at user level, never in the project:

- `catalyst agent install cline` registers the `catalyst mcp` server in
  `$CLINE_MCP_SETTINGS_PATH`, else
  `~/.cline/data/settings/cline_mcp_settings.json` (the CLI's). Cline has
  no end-of-turn hook to wire. The VS Code extension keeps its own MCP
  settings: add the server there from Cline's MCP panel.
- `catalyst open --agent cline` records Cline as this user's agent
  for a project.

Never write `.clinerules` or `.cline/` into a deployed project: the project
holds `catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** none to rely on. Run the analysis passes of
  `ANALYSIS-PLAYBOOK.md` one after the other, each in a fresh context, and
  reconcile only when all are done.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** treat a `/name` the user types (for example
  `/check-rules`) as the command of `CODE-OF-CONDUCT.md` §4 and call the
  `catalyst mcp` server's `command` tool with that name for its procedure
  (or run `catalyst spec <name>`).
- **Hooks:** none wired. In a deployed project, run `catalyst hook start` at
  the start of a session (where the project stands, and the laws) and
  `catalyst check` before reporting work as done.

Everything else: `BOOTSTRAP.md`.
