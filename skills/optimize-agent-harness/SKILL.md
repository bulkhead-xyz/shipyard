---
name: optimize-agent-harness
description: Audit agent runs for latency, token use, and reliability. Implement and verify targeted harness improvements.
---

# Optimize the agent harness

## 1. Establish the baseline

Record the UTC window (last seven days by default), runner version, editable components, and recent changes.

- **Codex** — Resolve `scripts/analyze_runs.py` relative to this file. Run `python3 SCRIPT --since START --until END --output SUMMARY` with a private temporary file. Use `--no-index` to check suspect results.
- **Other runners** — Inspect native run logs.

## 2. Check coverage

Include in-window activity from older sessions. Deduplicate copied history and response, turn, and tool IDs.

Report root conversations, threads, completions, failures, interruptions, and recording gaps. Check hook and compaction coverage before comparing totals. Keep evidence private and share only aggregates.

## 3. Diagnose bottlenecks

Trace typical, expensive, and corrected runs through verified outcomes. Match tasks by scope.

- Compare median and tail latency, time to first token, cached and uncached input, output and reasoning tokens, calls, and visible bytes by task, turn, and conversation length.
- Inspect repeated work, oversized outputs, waits, handoffs, and compaction recovery. Attribute delays only when timestamps support it.
- Identify the cheapest test that could disprove each suspected cause.

## 4. Apply targeted changes

Rank fixes by measured exposure, expected benefit, effort, reversibility, and reliability risk. For audits, stop at recommendations and report findings. Otherwise, implement supported fixes within scope. For runtime limits, propose a patch target or experiment.

Retain full outputs behind previews. Keep hook trust checks enabled. Test long tasks for constraint retention and recovery before changing retrieval or compaction thresholds.

## 5. Verify and report

Compare matched tasks before and after each change on time, tokens, calls, and output quality. Report the window, coverage, sample sizes, evidence, checks, uncertainty, and remaining experiments. Separate measured savings from projections and byte reductions from token savings.
