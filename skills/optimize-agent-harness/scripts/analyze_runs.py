#!/usr/bin/env python3
"""Measure local agent activity in a fixed UTC window without emitting transcript text."""

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile


ROLLOUT = re.compile(r"rollout-(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)-([a-z0-9-]{36})(?:_([a-z0-9-]{36}))?\.jsonl(?:\.zst)?$")
NESTED_TOOL = re.compile(r"tools\.([A-Za-z_][A-Za-z_0-9]*)\s*\(")
WAIT_INPUT = re.compile(r"tools\.write_stdin\s*\(\s*\{([^}]{0,600})\}")
YIELD = re.compile(r"yield_time_ms\s*:\s*(\d+)")
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                "output_tokens", "reasoning_output_tokens", "total_tokens")


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise argparse.ArgumentTypeError("expected an ISO 8601 date-time with timezone") from None
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("date-time must include timezone")
    return parsed.astimezone(timezone.utc)


def valid_token_count(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def distribution(values):
    values = sorted(value for value in values if isinstance(value, (int, float)) and not isinstance(value, bool))
    if not values:
        return {"n": 0, "p50": None, "p90": None}
    return {"n": len(values), "p50": round(statistics.median(values), 2),
            "p90": round(values[round((len(values) - 1) * .9)], 2)}


def candidate_files(log_root, start, end):
    for directory in (log_root / "sessions", log_root / "archived_sessions"):
        if not directory.is_dir():
            continue
        for path in directory.rglob("rollout-*.jsonl*"):
            match = ROLLOUT.fullmatch(path.name)
            if not match:
                continue
            created = datetime.strptime(match[1], "%Y-%m-%dT%H-%M-%S").replace(tzinfo=timezone.utc)
            # A copied rollout can preserve an old mtime while containing newer rows.
            # Only row timestamps can establish exact window membership.
            if created < end:
                # The optional second UUID is a turn suffix, not a new session.
                yield path, match[2]


def signature(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def content_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_index(path):
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("files", {}) if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("files"), dict) else {}


def save_index(path, entries):
    if path is None:
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".rollout-index-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "files": entries}, stream, separators=(",", ":"))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def rollout_lines(path):
    if path.suffix != ".zst":
        with path.open(encoding="utf-8", errors="replace") as stream:
            yield stream
        return
    if shutil.which("zstd") is None:
        raise RuntimeError("zstd is required to read archived .jsonl.zst rollouts")
    process = subprocess.Popen(["zstd", "-dc", "--", str(path)], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        yield process.stdout
    finally:
        process.stdout.close()
        error = process.stderr.read()
        process.stderr.close()
        if process.wait() != 0:
            raise OSError(f"cannot decompress {path}: {error[:200]}")


def output_size(value):
    if isinstance(value, str):
        return len(value.encode())
    if isinstance(value, list):
        return sum(len(part.get("text", "").encode()) for part in value if isinstance(part, dict)
                   and isinstance(part.get("text"), str))
    return 0


def analyze(log_root, metric_root, start, end, index_path=None):
    start_s, end_s = start.timestamp(), end.timestamp()
    index = load_index(index_path)
    responses, tasks, failures, starts, aborts, calls, outputs, compactions = {}, {}, {}, {}, {}, {}, {}, {}
    turn_times, turn_owners, turn_conversations = {}, {}, {}
    file_count = compressed_count = files_with_events = malformed = indexed_skips = scanned_files = 0
    event_counts = Counter()
    for path, session in sorted(candidate_files(log_root, start, end)):
        file_count += 1
        compressed_count += path.suffix == ".zst"
        index_key = str(path.resolve())
        file_signature = signature(path)
        cached = index.get(index_key)
        if (isinstance(cached, dict) and cached.get("signature") == file_signature
                and isinstance(cached.get("max_event_epoch"), (int, float))
                and cached["max_event_epoch"] < start_s
                and cached.get("sha256") == content_digest(path)):
            indexed_skips += 1
            continue
        scanned_files += 1
        max_event_epoch = -1
        model = "unknown"
        conversation = session
        current_turn = None
        file_has_events = False
        with rollout_lines(path) as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    malformed += 1
                    continue
                if not isinstance(row, dict):
                    malformed += 1
                    continue
                try:
                    when = parse_time(row.get("timestamp")).timestamp()
                except argparse.ArgumentTypeError:
                    continue
                max_event_epoch = max(max_event_epoch, when)
                payload = row.get("payload")
                if not isinstance(payload, dict):
                    continue
                if row.get("type") == "session_meta" and payload.get("id") == session:
                    conversation = payload.get("session_id") or conversation
                if not start_s <= when < end_s:
                    continue
                file_has_events = True
                kind, inner = row.get("type"), payload.get("type")
                if kind == "turn_context":
                    model = payload.get("model") or model
                    turn = payload.get("turn_id")
                    if turn:
                        current_turn = turn
                        turn_times.setdefault(turn, when)
                elif kind == "token_usage_record":
                    rid, turn, usage = payload.get("response_id"), payload.get("turn_id"), payload.get("usage")
                    if not rid or not isinstance(usage, dict):
                        continue
                    owner = payload.get("thread_id") or session
                    root = payload.get("session_id") or conversation
                    if turn:
                        turn_owners.setdefault(turn, owner)
                        turn_conversations.setdefault(turn, root)
                    old = responses.get(rid)
                    if old is None or usage.get("total_tokens", 0) > old["usage"].get("total_tokens", 0):
                        responses[rid] = {"usage": usage, "turn": turn, "session": owner,
                                          "conversation": root, "model": model}
                elif kind == "event_msg":
                    event_counts[inner] += 1
                    turn = payload.get("turn_id")
                    if inner == "item_completed" and turn and payload.get("thread_id"):
                        turn_owners.setdefault(turn, payload["thread_id"])
                    if inner == "task_started" and turn:
                        starts.setdefault(turn, {"session": session, "conversation": conversation})
                        current_turn = turn
                        turn_times.setdefault(turn, when)
                    elif inner == "turn_aborted" and turn:
                        aborts.setdefault(turn, {"session": session, "conversation": conversation})
                        turn_times.setdefault(turn, when)
                    elif inner == "task_complete" and turn:
                        completed = payload.get("completed_at")
                        if isinstance(completed, (int, float)) and abs(completed - when) <= 2:
                            if payload.get("error") is not None:
                                failures.setdefault(turn, {"session": session, "conversation": conversation})
                            else:
                                duration = payload.get("duration_ms")
                                ttft = payload.get("time_to_first_token_ms")
                                tasks[turn] = {"session": session, "conversation": conversation,
                                               "wall": duration / 1000 if isinstance(duration, (int, float)) else None,
                                               "ttft": ttft / 1000 if isinstance(ttft, (int, float)) else None,
                                               "path": str(path)}
                elif kind == "response_item" and inner in ("custom_tool_call", "function_call"):
                    call = payload.get("call_id")
                    if not call or call in calls:
                        continue
                    name = payload.get("name") or "unknown"
                    namespace = None
                    waits = []
                    if inner == "function_call":
                        namespace = payload.get("namespace")
                        repeat_input = payload.get("arguments") or ""
                        nested = [name]
                        if name == "write_stdin" and namespace in (None, "functions"):
                            try:
                                args = json.loads(repeat_input)
                            except ValueError:
                                args = None
                            delay = args.get("yield_time_ms") if isinstance(args, dict) else None
                            waits.append(delay if type(delay) is int and delay >= 0 else None)
                    else:
                        source = payload.get("input") or ""
                        repeat_input = " ".join(source.split())
                        nested = NESTED_TOOL.findall(source) or [name]
                        for match in WAIT_INPUT.finditer(source):
                            yield_match = YIELD.search(match[1])
                            waits.append(int(yield_match[1]) if yield_match else None)
                    digest = hashlib.sha256(repeat_input.encode()).hexdigest()
                    calls[call] = {"session": session, "conversation": conversation,
                                   "turn": current_turn,
                                   "kind": inner, "namespace": namespace, "when": when, "digest": digest, "nested": nested, "waits": waits}
                elif kind == "response_item" and inner in ("custom_tool_call_output", "function_call_output"):
                    call = payload.get("call_id")
                    if call and call not in outputs:
                        outputs[call] = output_size(payload.get("output"))
                elif kind == "compacted":
                    latest = payload.get("latest_token_usage_record") or {}
                    if not isinstance(latest, dict):
                        latest = {}
                    key = payload.get("window_id") or payload.get("compaction_response_id") or latest.get("response_id")
                    if not key:
                        key = (session, row.get("timestamp"))
                    usage = latest.get("usage") or {}
                    genuine = "retained_context" in payload and isinstance(usage, dict) and usage.get("input_tokens") is not None
                    compactions[str(key)] = compactions.get(str(key), False) or genuine
        files_with_events += file_has_events
        index[index_key] = {"signature": file_signature, "max_event_epoch": max_event_epoch,
                            "sha256": content_digest(path) if max_event_epoch < start_s else None}

    save_index(index_path, index)

    for turn, task in tasks.items():
        task["session"] = turn_owners.get(turn, task["session"])
        task["conversation"] = turn_conversations.get(turn, task["conversation"])
    for record_set in (failures, starts, aborts):
        for turn, record in record_set.items():
            record["session"] = turn_owners.get(turn, record["session"])
            record["conversation"] = turn_conversations.get(turn, record["conversation"])
    turns = defaultdict(dict)
    for turn, when in turn_times.items():
        owner = (turn_owners.get(turn) or (tasks.get(turn) or {}).get("session")
                 or (failures.get(turn) or {}).get("session")
                 or (starts.get(turn) or {}).get("session") or (aborts.get(turn) or {}).get("session"))
        if owner:
            turns[owner][turn] = when
    for call in calls.values():
        call["session"] = turn_owners.get(call["turn"], call["session"])
        call["conversation"] = turn_conversations.get(call["turn"], call["conversation"])
    active_sessions = ({record["session"] for record in responses.values()}
                       | {task["session"] for task in tasks.values()}
                       | {record["session"] for record in failures.values()}
                       | {record["session"] for record in starts.values()}
                       | {record["session"] for record in aborts.values()}
                       | {call["session"] for call in calls.values()})
    active_conversations = ({record["conversation"] for record in responses.values()}
                            | {task["conversation"] for task in tasks.values()}
                            | {record["conversation"] for record in failures.values()}
                            | {record["conversation"] for record in starts.values()}
                            | {record["conversation"] for record in aborts.values()}
                            | {call["conversation"] for call in calls.values()})
    recent_inputs = {}
    repeated_inputs = Counter()
    for call in sorted(calls.values(), key=lambda item: item["when"]):
        key = (call["session"], call["kind"], call["namespace"], call["nested"][0], call["digest"])
        previous = recent_inputs.get(key)
        if previous is not None and 0 <= call["when"] - previous <= 600:
            repeated_inputs[call["nested"][0]] += 1
        recent_inputs[key] = call["when"]

    token_totals = Counter()
    session_tokens = defaultdict(Counter)
    long_turns = {}
    for session, order in turns.items():
        if len(order) >= 8:
            ordered = sorted(order, key=order.get)
            long_turns[session] = ordered[0], set(ordered[7:])

    first_inputs = defaultdict(list)
    late_inputs = defaultdict(list)
    for record in responses.values():
        session, usage = record["session"], record["usage"]
        for key in TOKEN_FIELDS:
            value = usage.get(key)
            if valid_token_count(value):
                token_totals[key] += value
                session_tokens[session][key] += value
        selected_turns = long_turns.get(session)
        if selected_turns is None:
            continue
        input_tokens = usage.get("input_tokens")
        if not valid_token_count(input_tokens):
            continue
        first_turn, late_turns = selected_turns
        turn = record["turn"]
        if turn == first_turn:
            first_inputs[session].append(input_tokens)
        elif not isinstance(turn, (list, dict)) and turn in late_turns:
            late_inputs[session].append(input_tokens)
    token_totals["uncached_input_tokens"] = token_totals["input_tokens"] - token_totals["cached_input_tokens"]
    nested_counts, wait_values = Counter(), []
    for record in calls.values():
        nested_counts.update(record["nested"])
        wait_values.extend(record["waits"])
    output_values = [outputs[call] for call in calls if call in outputs]
    calls_by_thread = Counter(call["session"] for call in calls.values())
    long_ratios = []
    for session in long_turns:
        first, late = first_inputs.get(session), late_inputs.get(session)
        if not first or not late:
            continue
        first_median = statistics.median(first)
        if first_median > 0:
            long_ratios.append(statistics.median(late) / first_median)

    hook = Counter()
    hook_sessions = set()
    for path in metric_root.glob("*/metrics.jsonl") if metric_root and metric_root.is_dir() else ():
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                at = row.get("at_ns")
                if not isinstance(at, (int, float)) or not start_s <= at / 1e9 < end_s:
                    continue
                hook_sessions.add(path.parent.name)
                event = row.get("event")
                hook[event] += 1
                if event == "capture":
                    hook["capture_raw_bytes"] += row.get("raw_bytes", 0)
                    hook["capture_visible_bytes"] += row.get("visible_bytes", 0)
                    hook["shaped_captures"] += bool(row.get("shaped"))
    output_large = [value for value in output_values if value > 10_000]
    return {
        "window_utc": {"since_inclusive": start.isoformat(), "until_exclusive": end.isoformat()},
        "coverage": {"candidate_files": file_count, "compressed_files": compressed_count,
                     "scanned_files": scanned_files, "indexed_skips": indexed_skips,
                     "files_with_window_events": files_with_events,
                     "agent_threads_with_activity": len(active_sessions),
                     "root_conversations_with_activity": len(active_conversations),
                     "malformed_rows_scanned": malformed,
                     "unique_started_turns": len(starts),
                     "successful_completed_turns": len(tasks),
                     "failed_completed_turns": len(failures.keys() - tasks.keys()),
                     "unique_aborted_turns": len(aborts),
                     "raw_task_complete_records": event_counts["task_complete"],
                     "raw_turn_aborted_records": event_counts["turn_aborted"]},
        "tokens": {"unique_responses": len(responses), **dict(token_totals)},
        "latency_seconds": {"task_wall": distribution(t["wall"] for t in tasks.values()),
                            "time_to_first_token": distribution(t["ttft"] for t in tasks.values())},
        "context": {"long_sessions_measured": len(long_ratios),
                    "late_vs_first_response_input_ratio": distribution(long_ratios),
                    "sessions_with_growth": sum(ratio > 1 for ratio in long_ratios),
                    "genuine_compactions": sum(compactions.values())},
        "tools": {"unique_calls": len(calls), "unique_outputs": len(output_values),
                  "nested_calls_by_name": dict(nested_counts.most_common(20)),
                  "repeated_identical_call_candidates_within_10m": dict(repeated_inputs.most_common(10)),
                  "output_bytes": sum(output_values), "outputs_over_10k": len(output_large),
                  "bytes_in_outputs_over_10k": sum(output_large),
                  "process_waits": len(wait_values),
                  "process_waits_with_explicit_yield": sum(value is not None for value in wait_values),
                  "process_waits_5s_or_less": sum(value is not None and value <= 5000 for value in wait_values),
                  "process_waits_1s": sum(value == 1000 for value in wait_values)},
        "hooks": {"sessions": len(hook_sessions), **dict(hook)},
        "top_agent_threads_by_input_tokens": [
            {"session": session, "input_tokens": counts["input_tokens"]}
            for session, counts in sorted(session_tokens.items(), key=lambda item: -item[1]["input_tokens"])[:10]],
        "top_agent_threads_by_tool_calls": [
            {"session": session, "calls": count}
            for session, count in calls_by_thread.most_common(10)],
    }


def message_rows(path, skipped):
    """Read recorded activity, including work later rewound in the conversation."""
    with path.open(encoding="utf-8", errors="replace") as stream:
        lines = [stream.read()] if path.suffix == ".json" else stream
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                skipped["invalid_json"] += 1
                continue
            if not isinstance(row, dict):
                skipped["unsupported_rows"] += 1
                continue
            if "$patch" in row or "$rewindTo" in row or "$set" in row:
                skipped["history_updates_ignored"] += 1
                continue
            if isinstance(row.get("messages"), list):
                yield from row["messages"]
            else:
                yield row


def analyze_messages(root, start, end):
    """Count recorded responses and calls without inferring turn outcomes."""
    paths = [root] if root.is_file() else root.rglob("*.json*")
    responses, calls, sessions = {}, {}, set()
    skipped = Counter()
    files = 0
    for path in paths:
        if path.suffix not in (".json", ".jsonl") or not path.is_file() or path.is_symlink():
            continue
        files += 1
        for row in message_rows(path, skipped):
            if not isinstance(row, dict):
                skipped["unsupported_rows"] += 1
                continue
            kind = row.get("type") or row.get("role")
            if kind not in ("assistant", "gemini"):
                if kind != "user":
                    skipped["other_rows"] += 1
                continue
            try:
                at = parse_time(row.get("timestamp"))
            except (argparse.ArgumentTypeError, TypeError):
                skipped["invalid_timestamps"] += 1
                continue
            if not start <= at < end:
                continue
            msg = row.get("message", row)
            if not isinstance(msg, dict):
                skipped["unsupported_rows"] += 1
                continue
            rid = msg.get("id") or row.get("uuid")
            if not isinstance(rid, str) or not rid:
                skipped["missing_response_ids"] += 1
                continue
            sessions.add(str(row.get("sessionId") or path))
            if kind == "gemini":
                usage = row.get("tokens")
                fields = {"input": "input_tokens", "cached": "cached_input_tokens",
                          "output": "output_tokens", "thoughts": "reasoning_output_tokens",
                          "total": "total_tokens"}
                blocks = row.get("toolCalls")
            else:
                usage = msg.get("usage")
                # Preserve native cache semantics. Some APIs exclude cache reads from input.
                fields = {k: k for k in TOKEN_FIELDS + ("cache_read_input_tokens",
                                                        "cache_creation_input_tokens")}
                blocks = msg.get("content")
            # A single response may be split across several tool or text blocks.
            counts = responses.setdefault(rid, {})
            if isinstance(usage, dict):
                for key, label in fields.items():
                    value = usage.get(key)
                    if valid_token_count(value):
                        counts[label] = max(counts.get(label, 0), value)
            for block in blocks if isinstance(blocks, list) else ():
                if not isinstance(block, dict) or (kind == "assistant" and block.get("type") != "tool_use"):
                    continue
                cid = block.get("id")
                if isinstance(cid, str) and cid:
                    calls[cid] = str(block.get("name") or "unknown")
                else:
                    skipped["missing_call_ids"] += 1

    totals = Counter()
    for counts in responses.values():
        totals.update(counts)
    return {
        "window_utc": {"since_inclusive": start.isoformat(), "until_exclusive": end.isoformat()},
        "coverage": {"files_scanned": files, "session_or_file_count": len(sessions),
                     "tool_call_window": "Calls use the parent response timestamp, regardless of call time.",
                     "responses_with_usage": sum(bool(c) for c in responses.values()), **skipped},
        "tokens": {"unique_responses": len(responses), **totals},
        "tools": {"unique_calls": len(calls), "calls_by_name": dict(Counter(calls.values()))},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-root", type=Path, required=True,
                        help="dedicated session directory or single message file")
    parser.add_argument("--format", choices=("messages", "rollouts"), required=True)
    parser.add_argument("--metric-root", type=Path, help="optional rollout hook metrics directory")
    parser.add_argument("--days", type=float, default=7)
    parser.add_argument("--since", type=parse_time)
    parser.add_argument("--until", type=parse_time)
    parser.add_argument("--output", type=Path, help="save full aggregate JSON to this path")
    parser.add_argument("--index", type=Path,
                        default=None,
                        help="private per-file freshness index; use --no-index for a full scan")
    parser.add_argument("--no-index", action="store_true", help="scan every eligible rollout")
    args = parser.parse_args(argv)
    end = args.until or datetime.now(timezone.utc)
    start = args.since or end - timedelta(days=args.days)
    if args.days <= 0 or start >= end:
        parser.error("use a positive --days and an increasing time window")
    if not args.log_root.exists():
        parser.error("log source does not exist")
    if args.format == "messages":
        if args.metric_root or args.index:
            parser.error("hook metrics and indexing apply only to rollouts")
        result = analyze_messages(args.log_root, start, end)
        if not result["tokens"]["unique_responses"]:
            parser.error("no supported assistant messages in the window; "
                         "tool calls use the parent response timestamp")
    else:
        result = analyze(args.log_root, args.metric_root, start, end,
                         index_path=None if args.no_index else args.index)
        if not result["coverage"]["files_with_window_events"]:
            parser.error("no rollout events in the window; check log root and timestamps")
    if args.output:
        args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({key: result[key] for key in ("window_utc", "coverage", "tokens", "latency_seconds", "context") if key in result}))
    else:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
