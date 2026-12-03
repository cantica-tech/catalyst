# Catalyst — Google Antigravity (`agy`) entry

You are running catalyst as **Antigravity**. Antigravity loads `AGENTS.md` and
also `GEMINI.md`; `GEMINI.md` is Gemini CLI's, so follow this file instead.
Load `BOOTSTRAP.md` from catalyst's repository and follow it top to bottom. It
is the single source of truth; this file only records what Antigravity adds on
top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install antigravity` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent antigravity`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent antigravity
```

Once per machine, at user level, never in the project:

- `catalyst agent install antigravity` registers the `catalyst mcp` server
  in `~/.gemini/config/mcp_config.json`. Its hooks are not wired.
  Antigravity keeps the server's instructions (the laws) in a file you can
  read, not in your prompt: read them, or run `catalyst hook start`.
- `catalyst open --agent antigravity` records Antigravity as this user's agent
  for a project.

Never write `.agents/` or a `GEMINI.md` into a deployed project: the project
holds `catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Antigravity has them. Use them for the analysis passes of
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
