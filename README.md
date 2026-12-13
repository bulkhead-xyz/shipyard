# Shipyard

## [Optimize Agent Harness](skills/optimize-agent-harness/SKILL.md)

Find slow turns, repeated tool calls, and oversized outputs in recent agent runs. Compare fixes on similar tasks to check latency, token use, and output quality.

### Install

Run from your project and select your agent when prompted.

```sh
npx skills add bulkhead-xyz/shipyard --skill optimize-agent-harness
```

For manual installation, copy the entire [skill folder](skills/optimize-agent-harness) into your agent’s skills directory.

### Try a read-only audit

Ask your agent to run the skill in plain language.

```text
Use optimize-agent-harness to audit this project's last seven days. Rank up to three bottlenecks by impact, show the evidence, and suggest one test for each. Leave the harness unchanged.
```

### Log support

The [Python 3 analyzer](skills/optimize-agent-harness/scripts/analyze_runs.py) measures recorded token usage and tool calls in Claude Code and Gemini CLI message logs. It also handles timestamped rollout logs (`zstd` required for compressed files).

For other agents, the skill uses native history or an export. Available metrics depend on what the runner records. Keep raw logs private and review reports for identifiers before sharing.
