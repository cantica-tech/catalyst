# Catalyst — Devin Desktop and Devin CLI (formerly Windsurf) entry

You are running catalyst as **Devin**. Devin loads `AGENTS.md`, which sends
you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it top to
bottom. It is the single source of truth; this file only records what Devin
adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install devin` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent devin`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent devin
```

Once per machine, at user level, never in the project:

- `catalyst agent install devin` registers the `catalyst mcp` server in
  `~/.config/devin/mcp_config.json`, and `SessionStart` (`catalyst hook
  start --format json`) and `Stop` (`catalyst hook stop`, exit 2 blocks)
  in `~/.config/devin/config.json`.
- Devin also runs the hooks in `~/.claude/settings.json`: with
  `claude-code` wired on the same machine, catalyst's hooks run twice.
  That is harmless, only slower.
- `catalyst open --agent devin` records Devin as this user's agent
  for a project.

Never write `.devin/`, `.windsurf/` or `.windsurfrules` into a deployed
project: the project holds `catalyst.toml` and nothing else of catalyst (law
L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Devin has them. Use them for the analysis passes of
  `ANALYSIS-PLAYBOOK.md`, launched together so no pass sees another's
  output before reconciliation; where they cannot run in parallel, run each
  in a fresh context, one after the other.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** Devin offers the `catalyst mcp` server's prompts
  as slash commands, so a command of `CODE-OF-CONDUCT.md` §4 is typed by
  name. Where one is missing, call the server's `command` tool with the
  name for its procedure.

Everything else: `BOOTSTRAP.md`.
