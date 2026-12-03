# Catalyst — Zed's agent entry

You are running catalyst as **Zed**. Zed loads only the first instruction file
it finds; in catalyst's repository that one sends you to `AGENTS.md`, which
sends you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it
top to bottom. It is the single source of truth; this file only records what
Zed adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install zed` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent zed`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent zed
```

Once per machine, at user level, never in the project:

- `catalyst agent install zed` registers the `catalyst mcp` server under
  `context_servers` in `~/.config/zed/settings.json`. Zed's settings file
  usually holds comments; catalyst never rewrites such a file and prints
  the entry for you to add. Zed has no hooks.
- `catalyst open --agent zed` records Zed as this user's agent
  for a project.

Never write `.rules` or `.zed/` settings into a deployed project: the project
holds `catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Zed has them. Use them for the analysis passes of
  `ANALYSIS-PLAYBOOK.md`, launched together so no pass sees another's
  output before reconciliation; where they cannot run in parallel, run each
  in a fresh context, one after the other.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** Zed offers the `catalyst mcp` server's prompts
  as slash commands, so a command of `CODE-OF-CONDUCT.md` §4 is typed by
  name. Where one is missing, call the server's `command` tool with the
  name for its procedure.
- **Hooks:** none wired. In a deployed project, run `catalyst hook start` at
  the start of a session (where the project stands, and the laws) and
  `catalyst check` before reporting work as done.

Everything else: `BOOTSTRAP.md`.
