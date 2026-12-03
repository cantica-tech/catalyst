# Catalyst — OpenCode (`opencode`) entry

You are running catalyst as **OpenCode**. OpenCode loads `AGENTS.md`, which
sends you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it
top to bottom. It is the single source of truth; this file only records what
OpenCode adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is the manual wiring; expect rough edges, and
report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent opencode`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent opencode
```

Once per machine, at user level, never in the project:

- `catalyst agent install` does not wire OpenCode yet. Add a local MCP
  server running `<launcher> mcp` (the launcher is
  `~/.catalyst/bin/catalyst`) to `~/.config/opencode/opencode.json`, as
  OpenCode's MCP documentation shows. OpenCode puts the server's
  instructions (the laws) in your prompt.
- `catalyst open --agent opencode` records OpenCode as this user's agent
  for a project.

Never write `opencode.json` or `.opencode/` into a deployed project: the
project holds `catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** none to rely on. Run the analysis passes of
  `ANALYSIS-PLAYBOOK.md` one after the other, each in a fresh context, and
  reconcile only when all are done.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** OpenCode offers the `catalyst mcp` server's prompts
  as slash commands, so a command of `CODE-OF-CONDUCT.md` §4 is typed by
  name. Where one is missing, call the server's `command` tool with the
  name for its procedure.
- **Hooks:** none wired. In a deployed project, run `catalyst hook start` at
  the start of a session (where the project stands, and the laws) and
  `catalyst check` before reporting work as done.

Everything else: `BOOTSTRAP.md`.
