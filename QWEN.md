# Catalyst — Qwen Code (`qwen`) entry

You are running catalyst as **Qwen Code**. Qwen Code loads this file on its
own. Load `BOOTSTRAP.md` from catalyst's repository and follow it top to
bottom. It is the single source of truth; this file only records what Qwen
Code adds on top.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install qwen` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent qwen`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent qwen
```

`init` first prints its proposal (the repository providers and the three
pull-request gates) and exits `3`: show it to the user, then re-run with
`--yes` once they agree.

Once per machine, at user level, never in the project:

- `catalyst agent install qwen` registers the `catalyst mcp` server and two
  hooks in `~/.qwen/settings.json`, in Claude Code's shape: `SessionStart`
  runs `catalyst hook start --format json` and `Stop` runs `catalyst hook
  stop` (exit 2 keeps the turn going while the check fails on what the
  session broke).
- `catalyst open --agent qwen` records Qwen Code as this user's agent for
  a project, so `catalyst task` dispatches to `qwen -p`; `catalyst agent
  run` has no Qwen adapter yet.

Never write a `QWEN.md` or `.qwen/` settings into a deployed project: the
project holds `catalyst.toml` and nothing else of catalyst (law L5).

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** Qwen Code has them. Use them for the analysis passes of
  `ANALYSIS-PLAYBOOK.md`, launched together so no pass sees another's
  output before reconciliation; where they cannot run in parallel, run each
  in a fresh context, one after the other.
- **Persistent memory:** keep catalyst's state out of the agent's memory
  files; `catalyst where` and `catalyst open` read the record each session.
- **Slash commands:** Qwen Code offers the `catalyst mcp` server's prompts
  as slash commands, so a command of `CODE-OF-CONDUCT.md` §4 is typed by
  name. Where one is missing, call the server's `command` tool with the
  name for its procedure.

Everything else: `BOOTSTRAP.md`.
