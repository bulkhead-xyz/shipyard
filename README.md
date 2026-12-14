# Shipyard

## [Optimize Agent Harness](skills/optimize-agent-harness/SKILL.md)

This skill reads local coding-agent logs to show where tasks slow down, which tools run repeatedly, and how many tokens they use.

A read-only audit leaves your logs, code, and agent settings unchanged. The [analyzer](skills/optimize-agent-harness/scripts/analyze_runs.py) only reads the logs you select and writes a report or index when requested. Applying fixes is a separate task for your agent.

### Supported agents and default log locations

| Agent | Local logs |
| --- | --- |
| OpenAI Codex | `~/.codex/sessions/` and `~/.codex/archived_sessions/` (or under `$CODEX_HOME`) |
| [Claude Code](https://code.claude.com/docs/en/how-claude-code-works) | `~/.claude/projects/<project>/` |
| [Gemini CLI](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/session-management.md) | `~/.gemini/tmp/<project_hash>/chats/` |

Use only the selected project’s logs. If Codex stores multiple projects together, copy the relevant rollouts into a separate directory under `sessions/` or `archived_sessions/`. Available metrics depend on what the agent records.

**Privacy** — Reports omit prompts and message text. They can include session IDs and tool names that reveal internal services. Check each report before sharing it.

### Install

The analyzer requires Python 3.7 or later and `zstd` for compressed logs. For project installs, OpenAI Codex requires [Codex CLI 0.94.0 or later](https://github.com/openai/codex/releases/tag/rust-v0.94.0) to discover skills in `.agents/skills/`.

Run from your project and select your agent when prompted.

```sh
npx skills add bulkhead-xyz/shipyard --skill optimize-agent-harness
```

For manual installation, copy the entire [skill folder](skills/optimize-agent-harness) into your agent’s skills directory.

### Try a read-only audit

```text
Use optimize-agent-harness to audit this project's last seven days. Rank up to three bottlenecks by impact, show the evidence, and suggest one test for each. Leave the harness unchanged.
```
