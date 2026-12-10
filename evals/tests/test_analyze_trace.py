import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from evals.analyze_trace import analyze_trace


def item_event(phase, item_id, **fields):
    return {"type": f"item.{phase}", "item": {"id": item_id, **fields}}


class AnalyzeTraceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.trace = Path(directory.name) / "trace.jsonl"

    def write_trace(self, *events):
        self.trace.write_text(
            "\n".join(json.dumps(event) for event in events), encoding="utf-8"
        )

    def test_completed_trace_counts_distinct_items_and_exact_commands(self):
        self.write_trace(
            {"type": "thread.started", "thread_id": "thread-1"},
            {"type": "turn.started"},
            item_event("started", "1", type="command_execution", command="ls"),
            item_event("updated", "1", status="in_progress"),
            item_event("completed", "1", status="completed", exit_code=1),
            item_event("completed", "1", status="completed", exit_code=1),
            item_event("completed", "2", type="command_execution", command="ls", exit_code=0),
            item_event("completed", "3", type="command_execution", command="ls ", status="failed"),
            item_event("completed", "4", type="command_execution", status="declined"),
            item_event("started", "5", type="mcp_tool_call"),
            item_event("completed", "5", status="completed"),
            item_event("completed", "6", type="file_change"),
            item_event("completed", "7", type="future_tool"),
            item_event("updated", "8", type="agent_message"),
            item_event("completed", "8", type="agent_message"),
            item_event("completed", "9", type="agent_message"),
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 80,
                    "cached_input_tokens": 20,
                    "cache_write_input_tokens": 10,
                    "output_tokens": 12,
                    "reasoning_output_tokens": 4,
                },
            },
        )

        self.assertEqual(
            analyze_trace(self.trace),
            {
                "thread_id": "thread-1",
                "turn_status": "completed",
                "tokens": {
                    "input_tokens": 80,
                    "cached_input_tokens": 20,
                    "uncached_input_tokens": 60,
                    "cache_write_input_tokens": 10,
                    "output_tokens": 12,
                    "reasoning_output_tokens": 4,
                },
                "cache_hit_ratio": 0.25,
                "shell_command_count": 4,
                "failed_command_count": 2,
                "nonzero_command_exit_count": 1,
                "unknown_command_outcome_count": 0,
                "repeated_commands": {"ls": 2},
                "agent_message_count": 2,
                "other_item_counts": {"mcp_tool_call": 1, "file_change": 1, "future_tool": 1},
                "malformed_line_count": 0,
            },
        )

    def test_missing_usage_fields_differ_from_zero(self):
        self.write_trace({
            "type": "turn.completed",
            "usage": {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0},
        })

        summary = analyze_trace(self.trace)
        self.assertEqual(summary["tokens"], {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "uncached_input_tokens": 0,
            "cache_write_input_tokens": None,
            "output_tokens": 0,
            "reasoning_output_tokens": None,
        })
        self.assertIsNone(summary["cache_hit_ratio"])
        self.assertEqual(summary["nonzero_command_exit_count"], 0)

    def test_nonzero_exits_use_the_last_integer_code_on_each_command(self):
        self.write_trace(
            item_event("started", "retry", type="command_execution", exit_code=1),
            item_event("completed", "retry", exit_code=0),
            item_event("updated", "signal", type="command_execution", exit_code=-2),
            item_event("completed", "signal", exit_code=True),
            item_event("completed", "failed", type="command_execution", status="failed"),
            item_event("completed", "other", type="file_change", exit_code=1),
            {"type": "turn.completed"},
        )

        summary = analyze_trace(self.trace)
        self.assertEqual(summary["failed_command_count"], 2)
        self.assertEqual(summary["nonzero_command_exit_count"], 1)

    def test_cache_metrics_require_consistent_input_counts(self):
        for cached, uncached, ratio in ((0, 10, 0.0), (None, None, None), (11, None, None)):
            with self.subTest(cached=cached):
                self.write_trace({
                    "type": "turn.completed",
                    "usage": {"input_tokens": 10, "cached_input_tokens": cached},
                })
                summary = analyze_trace(self.trace)
                self.assertEqual(summary["tokens"]["uncached_input_tokens"], uncached)
                self.assertEqual(summary["cache_hit_ratio"], ratio)

    def test_incomplete_trace_keeps_observed_items_and_skips_bad_lines(self):
        self.write_trace(
            {"type": "thread.started"},
            {"type": "turn.started"},
            {"type": "error", "message": "connection interrupted"},
            {"type": "future.event"},
            {"type": []},
            {"type": "item.completed"},
            item_event("completed", None, type="agent_message"),
            item_event("started", "1", type="command_execution"),
        )
        with self.trace.open("ab") as trace:
            trace.write(
                b'\n\n[]\n{"broken": NaN}\n\xff\n'
                b'{"type":"item.completed","item":{"id":"2","type":"agent_message"}}\n'
                b'{"type": "turn.comp'
            )

        summary = analyze_trace(self.trace)
        self.assertIsNone(summary["thread_id"])
        self.assertEqual(summary["turn_status"], "incomplete")
        self.assertTrue(all(value is None for value in summary["tokens"].values()))
        self.assertEqual(summary["shell_command_count"], 1)
        self.assertEqual(summary["failed_command_count"], 0)
        self.assertEqual(summary["unknown_command_outcome_count"], 1)
        self.assertEqual(summary["agent_message_count"], 1)
        self.assertEqual(summary["malformed_line_count"], 4)

    def test_cli_summarizes_failed_turn(self):
        self.write_trace({"type": "turn.failed", "error": {"message": "request failed"}})
        script = Path(__file__).resolve().parents[1] / "analyze_trace.py"
        result = subprocess.run(
            [sys.executable, str(script), str(self.trace)],
            check=True,
            capture_output=True,
            text=True,
        )

        summary = json.loads(result.stdout)
        self.assertEqual(summary["turn_status"], "failed")
        self.assertTrue(all(value is None for value in summary["tokens"].values()))
        self.assertEqual(summary["shell_command_count"], 0)
        self.assertEqual(result.stderr, "")

    def test_cli_rejects_multiple_turns(self):
        script = Path(__file__).resolve().parents[1] / "analyze_trace.py"
        for event_types in (
            ("turn.started", "turn.completed", "turn.started", "turn.failed"),
            ("turn.completed", "turn.started"),
            ("turn.started", "turn.started"),
            ("turn.completed", "turn.failed"),
        ):
            with self.subTest(event_types=event_types):
                self.write_trace(*({"type": event_type} for event_type in event_types))
                result = subprocess.run(
                    [sys.executable, str(script), str(self.trace)],
                    capture_output=True,
                    text=True,
                )

                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("Trace contains multiple turns", result.stderr)
