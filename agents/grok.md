# Catalyst — xAI Grok Build (`grok`) entry

You are running catalyst as **Grok Build**. Grok Build loads `AGENTS.md` and
also `CLAUDE.md`; `CLAUDE.md` is Claude Code's, not yours, so follow this file
instead. Load `BOOTSTRAP.md` from catalyst's repository and follow it top to
bottom. It is the single source of truth; this file only records what Grok
Build adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install grok` wires
(`framework/kernel/CLI.md`), partly from documentation that is still thin;
expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent grok`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent grok
```

Once per machine, at user level, never in the project:

- `catalyst agent install grok` adds `[mcp_servers.catalyst]` to
  `~/.grok/config.toml` and writes `~/.grok/hooks/catalyst.json` with
  `SessionStart` (`catalyst hook start --format json`) and `Stop`
  (`catalyst hook stop`, exiting 2 as Claude Code's does). How Grok Build
  blocks a stop is not documented yet: if a turn ends with `catalyst check`
  failing, run it yourself and fix what it reports.
- `catalyst open --agent grok` records Grok Build as this user's agent
  for a project.

Never write a `.grok/` folder or `.claude/settings.json` (Grok reads both)
into a deployed project: the project holds `catalyst.toml` and nothing else of
catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Grok Build has them. Use them for the analysis passes of
  `ANALYSIS-PLAYBOOK.md`, launched together so no pass sees another's
  output before reconciliation; where they cannot run in parallel, run each
  in a fresh context, one after the other.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** treat a `/name` the user types (for example
  `/check-rules`) as the command of `CODE-OF-CONDUCT.md` §4 and call the
  `catalyst mcp` server's `command` tool with that name for its procedure
  (or run `catalyst spec <name>`).

Everything else: `BOOTSTRAP.md`.
