# Catalyst — GitHub Copilot entry

You are running catalyst as **GitHub Copilot**: Copilot CLI (`copilot`) or
VS Code's Copilot Chat in agent mode. Load `BOOTSTRAP.md` from this
repository and follow it top to bottom. It is the single source of truth;
this file only records what Copilot adds on top. Copilot reaches this file
through `.github/copilot-instructions.md`, and `AGENTS.md` lists it.

This path is **untested**: only Claude Code (`CLAUDE.md`) is supported and
tested today. What follows is what `catalyst agent install copilot` wires
(`framework/kernel/CLI.md`); expect rough edges, and report them.

Install only when the user asks (law L8), from the target project's root,
per `BOOTSTRAP.md` §2, with `--agent copilot`:

```sh
catalyst init --kernel <catalyst>/framework/kernel --name <name> \
    --module <module-id> --git-username <u> --rule-doc <file>:<prefix> \
    --agent copilot
```

Once per machine, at user level, never in the project:

- `catalyst agent install copilot` registers the `catalyst mcp` server in
  `~/.copilot/mcp-config.json` and the hooks in
  `~/.copilot/hooks/catalyst.json`: `sessionStart` runs `catalyst hook start
  --format json` (where the project stands, and the laws, as additional
  context) and `agentStop` runs `catalyst hook stop --format json` (blocks
  the end of a turn while the check fails on what the session broke). VS
  Code's agent reads the same hooks directory.
- For VS Code, also run `catalyst agent install vscode`: it registers the MCP
  server in the user profile's `mcp.json`. Copilot CLI does not need it.
- `catalyst open --agent copilot` records Copilot as this user's agent for a
  project, so `catalyst task` and `catalyst agent run` dispatch to `copilot
  -p`.

Never write `.github/copilot-instructions.md`, `.vscode/mcp.json`, hooks or
prompt files into a deployed project: the project holds `catalyst.toml` and
nothing else of catalyst (law L5). This repository's own
`.github/copilot-instructions.md` only points here.

Capabilities (use them per `BOOTSTRAP.md §1`):

- **Sub-agents:** none of catalyst's kind. Run the analysis passes of
  `ANALYSIS-PLAYBOOK.md` one after the other, each in a fresh context, and
  reconcile only when all are done. Tell the user this mode in one line.
- **Persistent memory:** none to rely on; `catalyst where` and `catalyst
  open` read the record each session.
- **Slash commands:** in Copilot CLI, `/catalyst <command> [<arguments>]`
  (`/catalyst check-rules`), a personal skill that `catalyst agent install
  copilot` writes to `~/.copilot/skills/catalyst/`. The commands of
  `CODE-OF-CONDUCT.md` §4 come from the `catalyst mcp` server. Where the client offers MCP prompts, use them; where
  it does not, treat a `/name` the user types as the command and call the
  server's `command` tool with that name for its procedure (or run `catalyst
  spec <name>`). Run the CLI through the server's `catalyst` tool, or from
  the terminal.
- **Tool approval:** Copilot asks before it runs a tool unless the user
  allowed it; run by `catalyst agent run` it cannot ask, and denies. There,
  catalyst allows its own MCP server, and the files of the project's
  criterion, for an upgrade (`/sync-framework`) only, and hides the shell from it.
  Never pass `--allow-all-tools` or widen permissions for the user; a refused
  tool is reported as denied (laws L3, L4).

Everything else: `BOOTSTRAP.md`.
