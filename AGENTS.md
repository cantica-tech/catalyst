# Catalyst — agent entry (AGENTS.md)

You are running catalyst as a coding agent. Load `BOOTSTRAP.md` from this
repository and follow it top to bottom: it is the single source of truth.
This file only routes you to your agent's entry and covers the hooks
`BOOTSTRAP.md` leaves to the agent.

Find your agent below and read its entry too; an agent that is not listed
follows the next section. Some agents also load another agent's file
(`CLAUDE.md`, `GEMINI.md`, `.github/copilot-instructions.md`): only your
own entry applies to you.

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

Only Claude Code is tested end to end; the other entries are checked
against each agent's documentation only, so report any rough edge you hit.

## Without hooks

If your agent runs no catalyst hooks (the table's last column):

- At the start of a session in a deployed project, run `catalyst hook
  start`: it prints where the project stands and the laws.
- Before you report work as done, run `catalyst check`: no end-of-turn hook
  runs it for you.
