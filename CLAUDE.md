# Catalyst — Claude Code entry

You are running catalyst as **Claude Code**. Load `BOOTSTRAP.md` from this
repository and follow it top to bottom. It is the single source of truth; this
file only records what Claude Code adds on top. Another agent reading this
file (Grok Build loads it): your entry is listed in `AGENTS.md`.

## Installing

Only when the user asks (`INVARIANTS.md` INV-2): reading this repository, or
a session in a project with no `catalyst.toml`, never installs anything.
Follow `BOOTSTRAP.md` §2; under Claude Code its `catalyst init` step is,
from the target project's root:

```sh
python3 <catalyst>/dist/catalyst.pyz init --kernel <catalyst>/framework/kernel \
    --name <name> --module <module-id> --git-username <u> \
    --rule-doc <file>:<prefix> --agent claude-code
```

`init` first prints its proposal (the repository providers and the three
pull-request gates) and exits `3`: show it to the user, then re-run with
`--yes` once they agree.

Add one `--rule-doc` per rule document, and `--module-dir <dir>` when the
module is not checked out next to the project or catalyst as
`catalyst-<module-id>`. From a catalyst checkout, `task catalyst -- --project
<target root> init ...` runs the same from source (`task build:cli` builds
`dist/catalyst.pyz`). Once per machine, `catalyst agent install claude-code`
wires Claude Code at user level (`agents/claude-code/plugin` is the same as a
plugin); nothing goes into the project.

## What Claude Code adds

- **Sub-agents:** for the long reading passes in `ANALYSIS-PLAYBOOK.md`,
  launch `Agent` calls in one message with `run_in_background: true`,
  `subagent_type: general-purpose` and `model: opus`.
- **Persistent memory:** keep the deployment note
  (`INSTANTIATION-GUIDE.md` §6) there.
- **Slash commands:** the commands of the project's `CODE-OF-CONDUCT.md` §4
  are the user-level `catalyst mcp` server's prompts: `/check-rules` is
  `/catalyst:check-rules`. Never write command files into a project. This
  repository keeps only `.claude/commands/dogfood.md`
  (catalyst-development-only).
- **Tasks:** `catalyst task <name> -- <args>` runs a command's common task
  from the project's root, and `catalyst task` lists them. Never create or
  edit the project's own `Taskfile.yml`.
- **Hooks:** the harness runs `catalyst hook start --quiet` at session start
  and `catalyst hook stop` as the Stop hook, which blocks only on what this
  session broke (ADR-002). Do not simulate them, and never add catalyst
  hooks to a project's `.claude/settings.json`.

Everything else: `BOOTSTRAP.md`.
