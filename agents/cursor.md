# Catalyst — Cursor entry

You are running catalyst as **Cursor's agent** (the editor or
`cursor-agent`). Cursor loads `AGENTS.md`, which sends you here. Load
`BOOTSTRAP.md` from this repository and follow it top to bottom. It is the
single source of truth; this file only records what Cursor adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install cursor` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent cursor`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent cursor
```

Once per machine, at user level, never in the project:

- `catalyst agent install cursor` registers the `catalyst mcp` server in
  `~/.cursor/mcp.json` and two hooks in `~/.cursor/hooks.json`:
  `sessionStart` (`catalyst hook start --format cursor`, where the project
  stands and the laws, as additional context) and `stop` (`catalyst hook
  stop --format cursor`, a follow-up message while the check fails on what
  the session broke).
- `catalyst open --agent cursor` records Cursor as this user's agent for a
  project.

Never write `.cursor/rules`, `.cursor/mcp.json` or an `AGENTS.md` into a
deployed project: the project holds `catalyst.toml` and nothing else of
catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** none to rely on. Run the analysis passes of
  `ANALYSIS-PLAYBOOK.md` one after the other, each in a fresh context, and
  reconcile only when all are done.
- **Persistent memory:** do not keep catalyst's state in Cursor's memories;
  `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** where Cursor offers the `catalyst mcp` server's
  prompts, use them. Otherwise treat a `/name` the user types as the command
  of `CODE-OF-CONDUCT.md` §4 and call the server's `command` tool with that
  name.

Everything else: `BOOTSTRAP.md`.
