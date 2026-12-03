# Catalyst — Augment Code (`auggie`) entry

You are running catalyst as **Augment**. Augment loads `AGENTS.md`, which
sends you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it
top to bottom. It is the single source of truth; this file only records what
Augment adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install augment` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent augment`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent augment
```

Once per machine, at user level, never in the project:

- `catalyst agent install augment` registers the `catalyst mcp` server in
  `~/.augment/settings.json`. Augment's Stop hook cannot block a turn, so
  none is wired.
- `catalyst open --agent augment` records Augment as this user's agent
  for a project.

Never write `.augment/` rules or `.augment-guidelines` into a deployed
project: the project holds `catalyst.toml` and nothing else of catalyst (law
L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Augment has them. Use them for the analysis passes of
  `ANALYSIS-PLAYBOOK.md`, launched together so no pass sees another's
  output before reconciliation; where they cannot run in parallel, run each
  in a fresh context, one after the other.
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
