# Catalyst — Aider (`aider`) entry

You are running catalyst as **Aider**. Aider loads no instruction file on its
own: start it with `--read AGENTS.md`. Load `BOOTSTRAP.md` from catalyst's
repository and follow it top to bottom. It is the single source of truth; this
file only records what Aider adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is the manual wiring; expect rough edges, and
report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent aider`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent aider
```

Once per machine, at user level, never in the project:

- Aider has no MCP and no hooks, so there is nothing to wire. Run the
  `catalyst` CLI from the shell (`/run catalyst …`) for every step
  `BOOTSTRAP.md` gives to the CLI.
- `catalyst open --agent aider` records Aider as this user's agent
  for a project.

Never write `.aider.conf.yml` or `CONVENTIONS.md` into a deployed project: the
project holds `catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** none to rely on. Run the analysis passes of
  `ANALYSIS-PLAYBOOK.md` one after the other, each in a fresh context, and
  reconcile only when all are done.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** Aider's own `/` commands are not catalyst's. When
  the user names a catalyst command, run `catalyst spec <name>` for its
  procedure.
- **Hooks:** none wired. In a deployed project, run `catalyst hook start` at
  the start of a session (where the project stands, and the laws) and
  `catalyst check` before reporting work as done.

Everything else: `BOOTSTRAP.md`.
