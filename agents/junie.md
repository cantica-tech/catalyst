# Catalyst — JetBrains Junie entry

You are running catalyst as **Junie**. Junie loads `AGENTS.md`, which sends
you here. Load `BOOTSTRAP.md` from catalyst's repository and follow it top to
bottom. It is the single source of truth; this file only records what Junie
adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install junie` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent junie`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent junie
```

Once per machine, at user level, never in the project:

- `catalyst agent install junie` registers the `catalyst mcp` server in
  `~/.junie/mcp/mcp.json`, and `SessionStart` (`catalyst hook start
  --format json`) and `Stop` (`catalyst hook stop`, exit 2 blocks) in
  `~/.junie/config.json`.
- `catalyst open --agent junie` records Junie as this user's agent
  for a project.

Never write a `.junie/` folder or `AGENTS.md` into a deployed project: the
project holds `catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Junie has them. Use them for the analysis passes of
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
