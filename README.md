# Shipyard

## [Optimize Agent Harness](skills/optimize-agent-harness/SKILL.md)

Find slow turns, repeated tool calls, and oversized outputs in recent agent runs. Compare fixes on similar tasks to check latency, token use, and output quality.

### Install

Run from your project and select your agent when prompted.

```sh
npx skills add bulkhead-xyz/shipyard --skill optimize-agent-harness
```

For manual installation, copy the entire [skill folder](skills/optimize-agent-harness) into your agent’s skills directory.

### Try a read-only audit in Codex

```text
$optimize-agent-harness Audit the last seven days. Rank the top three bottlenecks by impact, show the evidence, and suggest one test for each. Leave the harness unchanged.
```

The [analyzer](skills/optimize-agent-harness/scripts/analyze_runs.py) reads local Codex history under `$CODEX_HOME` (default `~/.codex`). It requires Python 3 and, for compressed logs, `zstd`. Other runners require separate log inspection. Review reports before sharing them as they can include thread IDs and tool names.
