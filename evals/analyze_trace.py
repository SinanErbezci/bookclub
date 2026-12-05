"""Summarize a single-turn Codex exec JSONL trace."""

import argparse
import json
from collections import Counter


ITEM_EVENTS = ("item.started", "item.updated", "item.completed")
TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
MULTIPLE_TURNS_ERROR = "Trace contains multiple turns. Only single-turn traces are supported."


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def analyze_trace(path):
    thread_id = None
    turn_started = False
    turn_status = "incomplete"
    usage = {}
    items = {}
    malformed_line_count = 0

    with open(path, "rb") as trace:
        for line in trace:
            if not line.strip():
                continue
            try:
                event = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
            except (ValueError, RecursionError):
                malformed_line_count += 1
                continue
            if not isinstance(event, dict):
                malformed_line_count += 1
                continue

            event_type = event.get("type")
            if event_type == "thread.started":
                identifier = event.get("thread_id")
                if isinstance(identifier, str) and identifier:
                    thread_id = identifier
            elif event_type == "turn.started":
                if turn_started or turn_status != "incomplete":
                    raise ValueError(MULTIPLE_TURNS_ERROR)
                turn_started = True
            elif event_type in ("turn.completed", "turn.failed"):
                if turn_status != "incomplete":
                    raise ValueError(MULTIPLE_TURNS_ERROR)
                turn_status = event_type.removeprefix("turn.")
                reported_usage = event.get("usage")
                usage = reported_usage if isinstance(reported_usage, dict) else {}
            elif event_type in ITEM_EVENTS:
                item = event.get("item")
                if not isinstance(item, dict):
                    continue
                item_id = item.get("id")
                if not isinstance(item_id, str) or not item_id:
                    continue
                details = items.setdefault(item_id, {})
                for field in ("type", "command", "status"):
                    value = item.get(field)
                    if isinstance(value, str) and (value or field == "command"):
                        details[field] = value
                if type(item.get("exit_code")) is int:
                    details["exit_code"] = item["exit_code"]

    tokens = {}
    for field in TOKEN_FIELDS:
        value = usage.get(field)
        tokens[field] = value if type(value) is int and value >= 0 else None

    input_tokens = tokens["input_tokens"]
    cached_tokens = tokens["cached_input_tokens"]
    tokens["uncached_input_tokens"] = None
    cache_hit_ratio = None
    if input_tokens is not None and cached_tokens is not None and cached_tokens <= input_tokens:
        tokens["uncached_input_tokens"] = input_tokens - cached_tokens
        if input_tokens > 0:
            cache_hit_ratio = cached_tokens / input_tokens

    item_counts = Counter()
    commands = Counter()
    failed_command_count = 0
    nonzero_command_exit_count = 0
    unknown_command_outcome_count = 0
    for item in items.values():
        item_type = item.get("type")
        if item_type is None:
            continue
        item_counts[item_type] += 1
        if item_type == "command_execution":
            command = item.get("command")
            if command is not None:
                commands[command] += 1
            status = item.get("status")
            exit_code = item.get("exit_code")
            nonzero_exit = exit_code not in (None, 0)
            if nonzero_exit:
                nonzero_command_exit_count += 1
            if status == "failed" or nonzero_exit:
                failed_command_count += 1
            elif exit_code is None and status not in ("completed", "declined"):
                unknown_command_outcome_count += 1

    return {
        "thread_id": thread_id,
        "turn_status": turn_status,
        "tokens": tokens,
        "cache_hit_ratio": cache_hit_ratio,
        "shell_command_count": item_counts.pop("command_execution", 0),
        "failed_command_count": failed_command_count,
        "nonzero_command_exit_count": nonzero_command_exit_count,
        "unknown_command_outcome_count": unknown_command_outcome_count,
        "repeated_commands": {command: count for command, count in commands.items() if count > 1},
        "agent_message_count": item_counts.pop("agent_message", 0),
        "other_item_counts": dict(item_counts),
        "malformed_line_count": malformed_line_count,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", help="path to a Codex exec JSONL trace")
    args = parser.parse_args()
    try:
        summary = analyze_trace(args.trace)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
