# Catalyst — Goose (`goose`) entry

You are running catalyst as **Goose**. Goose loads `AGENTS.md`, which sends
you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it top to
bottom. It is the single source of truth; this file only records what Goose
adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is the manual wiring; expect rough edges, and
report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent goose`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent goose
```

Once per machine, at user level, never in the project:

- `catalyst agent install` does not wire Goose: its configuration is YAML,
  which catalyst does not rewrite. Add a stdio extension running
  `<launcher> mcp` (the launcher is `~/.catalyst/bin/catalyst`) with `goose
  configure`, in `~/.config/goose/config.yaml`.
- Goose's hooks (in a plugin's `hooks/hooks.json`, Claude Code's shape)
  can carry `catalyst hook start --format json` on `SessionStart` and
  `catalyst hook stop` on `Stop`; catalyst ships no such plugin yet.
- `catalyst open --agent goose` records Goose as this user's agent
  for a project.

Never write `.goosehints` into a deployed project: the project holds
`catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Goose has them. Use them for the analysis passes of
  `ANALYSIS-PLAYBOOK.md`, launched together so no pass sees another's
  output before reconciliation; where they cannot run in parallel, run each
  in a fresh context, one after the other.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** Goose offers the `catalyst mcp` server's prompts
  as slash commands, so a command of `CODE-OF-CONDUCT.md` §4 is typed by
  name. Where one is missing, call the server's `command` tool with the
  name for its procedure.
- **Hooks:** none wired. In a deployed project, run `catalyst hook start` at
  the start of a session (where the project stands, and the laws) and
  `catalyst check` before reporting work as done.

Everything else: `BOOTSTRAP.md`.
