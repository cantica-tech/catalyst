# Catalyst — agent entry (AGENTS.md)

You are running catalyst as a coding agent. Load `BOOTSTRAP.md` from this
repository and follow it top to bottom. It is the single source of truth;
this file only routes you to your agent's entry and records the generic
posture.

`AGENTS.md` is the cross-agent convention: most agents load it on their own.
Find yours below and read its entry as well; it adds what is specific to
it. An agent that is not listed follows the generic posture in the next
section. Some agents also load another agent's file (`CLAUDE.md`,
`GEMINI.md`, `.github/copilot-instructions.md`): only your own entry
applies to you.

| Agent | Entry | `catalyst agent install` |
|---|---|---|
| Claude Code | `CLAUDE.md` | `claude-code`: MCP, hooks |
| GitHub Copilot | `COPILOT.md` | `copilot`, `vscode`: MCP, hooks |
| Gemini CLI | `GEMINI.md` | `gemini`: MCP, stop hook |
| Qwen Code | `QWEN.md` | `qwen`: MCP, hooks |
| OpenAI Codex | `agents/codex.md` | `codex`: MCP, hooks |
| Cursor | `agents/cursor.md` | `cursor`: MCP, hooks |
| Mistral Vibe | `agents/vibe.md` | `vibe`: MCP, hooks |
| JetBrains Junie | `agents/junie.md` | `junie`: MCP, hooks |
| xAI Grok Build | `agents/grok.md` | `grok`: MCP, hooks |
| Devin (formerly Windsurf) | `agents/devin.md` | `devin`: MCP, hooks |
| Kimi Code | `agents/kimi.md` | `kimi`: MCP, hooks |
| Kiro (formerly Amazon Q CLI) | `agents/kiro.md` | `kiro`: MCP only |
| Google Antigravity | `agents/antigravity.md` | `antigravity`: MCP only |
| Amp | `agents/amp.md` | `amp`: MCP only |
| Cline | `agents/cline.md` | `cline`: MCP only |
| Augment | `agents/augment.md` | `augment`: MCP only |
| Zed | `agents/zed.md` | `zed`: MCP only |
| Goose | `agents/goose.md` | none: manual MCP |
| OpenCode | `agents/opencode.md` | none: manual MCP |
| Aider | `agents/aider.md` | none: no MCP |
| Google Jules, others | this file | none: run the CLI from a shell |
| A system prompt | `SYSTEM.md` | — |

Only Claude Code is **tested**. The other entries describe what `catalyst
agent install` wires for each agent (`framework/kernel/CLI.md`), checked
against each agent's documentation, but none has been run end to end: expect
rough edges, and report them. The `catalyst` CLI runs from any shell, so its
mechanical steps behave the same under any agent.

## Generic posture

Assume nothing beyond repository file read/write. Work through
`BOOTSTRAP.md §1` and pick a fallback for every capability you cannot
confirm:

- No parallel sub-agents → run analysis passes sequentially, context-isolated.
- No persistent memory tool → no problem: `catalyst.toml` (project root,
  always tracked) and the criterion's `DEPLOYMENT.md` (`catalyst where`
  finds it) are the durable record regardless — read them fresh each
  session instead of relying on a memory-tool cache.
- No slash-command UI → expose the framework commands as named procedures you
  recognize when the user types the same token in plain text (the
  `catalyst mcp` server's `command` tool returns each one's procedure, and
  `catalyst spec <name>` prints it without MCP).
- No session-start hook → run `catalyst hook start` yourself at the start
  of a session in a deployed project; it prints where the project stands and
  the laws.
- No end-of-turn hook → run `catalyst check` before you report work as done.

Install only when the user asks (law L8): `catalyst init` from the project
root, per `BOOTSTRAP.md` §2. Wiring an agent is per machine, at user level
(`catalyst agent install <agent>`), never in the project: in a deployed
project, catalyst writes none of these files, only `catalyst.toml`.

Everything else: `BOOTSTRAP.md`.
