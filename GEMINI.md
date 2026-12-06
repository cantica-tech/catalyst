# Catalyst — Gemini CLI entry

You are running catalyst as **Gemini CLI**. Load `BOOTSTRAP.md` from this
repository and follow it top to bottom. It is the single source of truth;
this file only records what Gemini CLI adds on top. Another agent reading
this file (Google Antigravity loads it): your entry is listed in
`AGENTS.md`.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install gemini` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent gemini`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent gemini
```

`init` first prints its proposal (the repository providers and the three
pull-request gates) and exits `3`: show it to the user, then re-run with
`--yes` once they agree.

Once per machine, at user level, never in the project:

- `catalyst agent install gemini` registers the `catalyst mcp` server and an
  `AfterAgent` hook (`catalyst hook stop --format gemini`, which denies the
  end of a turn while the check fails on what the session broke) in
  `~/.gemini/settings.json`. The server's instructions carry the laws.
- Gemini CLI connects to no MCP server in an untrusted folder: the user
  trusts the project folder.
- `catalyst open --agent gemini` records Gemini CLI as this user's agent for
  a project, so `catalyst task` and `catalyst agent run` dispatch to
  `gemini -p`.

Never write a `GEMINI.md`, `.gemini/` settings or commands into a deployed
project: the project holds `catalyst.toml` and nothing else of catalyst
(law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** none to rely on. Run the analysis passes of
  `ANALYSIS-PLAYBOOK.md` one after the other, each in a fresh context, and
  reconcile only when all are done.
- **Persistent memory:** do not use `save_memory` for catalyst's state: it
  writes to a `GEMINI.md`. `catalyst where` and `catalyst open` read the
  record each session.
- **Slash commands:** Gemini CLI offers the `catalyst mcp` server's prompts
  as slash commands, so `/check-rules` is the command of `CODE-OF-CONDUCT.md`
  §4. If it does not, call the server's `command` tool with the name.
- **Session start:** no session-start hook is wired. In a deployed project,
  run `catalyst hook start` at the start of a session.

Everything else: `BOOTSTRAP.md`.
