import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from evals.compare_runs import compare_runs


class CompareRunsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def make_run(self, name, *, metadata=None, summary=None, tokens=None):
        run = self.root / name
        run.mkdir()
        self.write_json(run / "metadata.json", {
            "model": "test-model", "reasoning_effort": "high", "codex_version": "test-version",
            "timeout_seconds": 60, "sandbox": "read-only", "git_status": "",
            "duration_seconds": 2, "timed_out": False, "exit_code": 0,
            "interrupt_signal": None, "launch_error": None, **(metadata or {}),
        })
        self.write_json(run / "summary.json", {
            "turn_status": "completed", "shell_command_count": 0, "failed_command_count": 0,
            "nonzero_command_exit_count": 0,
            "tokens": {
                "input_tokens": 10, "cached_input_tokens": 0, "uncached_input_tokens": 10,
                "output_tokens": 5, **(tokens or {}),
            },
            **(summary or {}),
        })
        (run / "trace.jsonl").write_text('{"type":"turn.completed"}\n', encoding="utf-8")
        (run / "prompt.txt").write_text("Prompt", encoding="utf-8")
        (run / "stderr.txt").touch()
        (run / "final_answer.txt").write_text("Answer", encoding="utf-8")
        return run

    def write_json(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_statistics_and_differences_use_only_successful_runs(self):
        runs = [self.make_run(f"baseline-{duration}", metadata={"duration_seconds": duration})
                for duration in (2, 4, 9)]
        failed = self.make_run("failed", metadata={"exit_code": 1, "duration_seconds": 1000})
        timeout = self.make_run("timeout", metadata={"timed_out": True, "duration_seconds": 2000})
        experimental = self.make_run("experimental", metadata={"duration_seconds": 4},
                                     tokens={"cached_input_tokens": 2, "uncached_input_tokens": 8})

        report = compare_runs([*runs, failed, timeout], [experimental])

        baseline = report["baseline"]
        self.assertEqual(baseline["counts"], {
            "total": 5, "successful": 3, "failed": 1, "timed_out": 1, "unknown": 0, "incomplete": 0,
        })
        self.assertEqual(baseline["rates"], {
            "success": 0.6, "failure": 0.2, "timeout": 0.2, "incomplete": 0, "unknown": 0, "unsuccessful": 0.4,
        })
        stats = baseline["statistics"]["duration_seconds"]
        self.assertAlmostEqual(stats["sample_stdev"], 13 ** 0.5)
        self.assertEqual({key: value for key, value in stats.items() if key != "sample_stdev"},
                         {"observations": 3, "mean": 5, "median": 4, "min": 2, "max": 9})
        deltas = report["differences"]["statistics"]
        self.assertEqual(deltas["duration_seconds"]["mean"], {"absolute": -1, "percentage": -20})
        self.assertEqual(deltas["duration_seconds"]["sample_stdev"], {"absolute": None, "percentage": None})
        self.assertEqual(deltas["cached_input_tokens"]["mean"], {"absolute": 2, "percentage": None})
        self.assertEqual(report["differences"]["rates"]["unsuccessful"],
                         {"absolute": -0.4, "percentage": -100})

    def test_missing_invalid_and_zero_metrics_are_distinct(self):
        first = self.make_run("first", metadata={"duration_seconds": -1},
                              tokens={"input_tokens": None, "cached_input_tokens": 0, "output_tokens": True})
        second = self.make_run("second", metadata={"duration_seconds": float("inf")},
                               summary={"shell_command_count": "2"},
                               tokens={"input_tokens": 8, "cached_input_tokens": None,
                                       "uncached_input_tokens": 8, "output_tokens": 3.0})
        report = compare_runs([first, second], [second])["baseline"]

        self.assertEqual(report["counts"]["successful"], 2)
        self.assertEqual(report["rates"]["success"], 1)
        self.assertEqual(report["runs"][0]["metric_issues"], {
            "duration_seconds": "invalid", "input_tokens": "missing", "output_tokens": "invalid",
        })
        self.assertEqual(report["runs"][1]["metric_issues"], {
            "duration_seconds": "invalid", "cached_input_tokens": "missing",
            "output_tokens": "invalid", "shell_command_count": "invalid",
        })
        stats = report["statistics"]
        self.assertEqual(stats["duration_seconds"], {
            "observations": 0, "mean": None, "median": None, "sample_stdev": None, "min": None, "max": None,
        })
        self.assertEqual(stats["cached_input_tokens"], {
            "observations": 1, "mean": 0, "median": 0, "sample_stdev": None, "min": 0, "max": 0,
        })
        self.assertEqual(stats["input_tokens"]["mean"], 8)

    def test_inconsistent_input_token_counts_are_excluded(self):
        cases = (
            ({"cached_input_tokens": 11}, {"cached_input_tokens", "uncached_input_tokens"}),
            ({"cached_input_tokens": None, "uncached_input_tokens": 11}, {"uncached_input_tokens"}),
            ({"cached_input_tokens": 4, "uncached_input_tokens": 5}, {"uncached_input_tokens"}),
            ({"cached_input_tokens": 4, "uncached_input_tokens": 6}, set()),
            ({"cached_input_tokens": 11, "uncached_input_tokens": None}, {"cached_input_tokens"}),
        )
        for index, (tokens, expected) in enumerate(cases):
            with self.subTest(tokens=tokens):
                run = self.make_run(f"token-run-{index}", tokens=tokens)
                condition = compare_runs([run], [run])["baseline"]
                issues = condition["runs"][0]["metric_issues"]
                self.assertEqual({field for field, issue in issues.items() if issue == "inconsistent"}, expected)
                for field in expected:
                    self.assertEqual(condition["statistics"][field]["observations"], 0)
                self.assertEqual(condition["statistics"]["input_tokens"]["mean"], 10)
                self.assertEqual(condition["statistics"]["output_tokens"]["mean"], 5)

    def test_execution_status_is_independent_of_evaluation_evidence(self):
        missing = self.make_run("missing")
        (missing / "metadata.json").unlink()
        (missing / "prompt.txt").unlink()
        invalid = self.make_run("invalid")
        (invalid / "summary.json").write_text("[]", encoding="utf-8")
        missing_summary = self.make_run("missing-summary")
        (missing_summary / "summary.json").unlink()
        analysis_error = self.make_run("analysis-error", summary={"error": "bad trace"})
        no_answer = self.make_run("no-answer")
        (no_answer / "final_answer.txt").unlink()
        empty_answer = self.make_run("empty-answer")
        (empty_answer / "final_answer.txt").write_bytes(b"")
        interrupted = self.make_run("interrupted", metadata={"interrupt_signal": 2})
        incomplete = self.make_run("incomplete", summary={"turn_status": "incomplete"})
        timeout = self.make_run("timeout", metadata={"timed_out": True})
        (timeout / "summary.json").unlink()

        report = compare_runs([missing, invalid, missing_summary, analysis_error, no_answer,
                               empty_answer, interrupted, incomplete], [timeout])

        baseline = report["baseline"]
        self.assertEqual(baseline["execution_counts"], {
            "total": 8, "successful": 6, "failed": 1, "timed_out": 0, "unknown": 1,
        })
        self.assertEqual(baseline["counts"], {
            "total": 8, "successful": 0, "failed": 1, "timed_out": 0, "unknown": 5, "incomplete": 2,
        })
        self.assertEqual(baseline["rate_denominator"], 8)
        self.assertEqual(baseline["rates"]["failure"], 1 / 8)
        self.assertTrue(all(stats["observations"] == 0 for stats in baseline["statistics"].values()))
        runs = {Path(run["directory"]).name: run for run in baseline["runs"]}
        issues = {name: run["artifact_issues"] for name, run in runs.items()}
        self.assertEqual(issues["missing"], {"metadata.json": "missing", "prompt.txt": "missing"})
        self.assertEqual(issues["invalid"], {"summary.json": "invalid"})
        self.assertEqual(issues["missing-summary"], {"summary.json": "missing"})
        self.assertEqual(issues["analysis-error"], {"summary.json": "analysis_error"})
        self.assertEqual(issues["no-answer"], {"final_answer.txt": "missing"})
        self.assertEqual(issues["empty-answer"], {"final_answer.txt": "empty"})
        self.assertEqual(runs["missing"]["status"], "unknown")
        self.assertEqual(runs["invalid"]["status"], "successful")
        self.assertEqual(runs["invalid"]["evaluation_status"], "unknown")
        self.assertIsNone(runs["invalid"]["turn_status"])
        self.assertIsNone(runs["analysis-error"]["turn_status"])
        self.assertEqual(runs["analysis-error"]["metric_issues"]["input_tokens"], "missing")
        self.assertEqual(runs["no-answer"]["turn_status"], "completed")
        self.assertEqual(runs["no-answer"]["evaluation_status"], "unknown")
        self.assertEqual(runs["empty-answer"]["evaluation_status"], "incomplete")
        self.assertEqual(runs["incomplete"]["turn_status"], "incomplete")
        self.assertEqual(runs["incomplete"]["evaluation_status"], "incomplete")
        self.assertEqual(report["experimental"]["counts"]["timed_out"], 1)
        self.assertEqual(report["experimental"]["runs"][0]["artifact_issues"], {"summary.json": "missing"})

    def test_rates_include_all_attempts_and_are_null_only_for_empty_conditions(self):
        success = self.make_run("success", metadata={"duration_seconds": 5})
        failed = self.make_run("failed-turn", summary={"turn_status": "failed"})
        incomplete = self.make_run("incomplete", summary={"turn_status": "incomplete"})
        unknown = self.make_run("unknown", metadata={"exit_code": None})
        timeout = self.make_run("timeout", metadata={"timed_out": True})

        attempted = [success, failed, incomplete, unknown, timeout]
        report = compare_runs(attempted, [incomplete, unknown])

        baseline = report["baseline"]
        self.assertEqual(baseline["rate_denominator"], 5)
        self.assertEqual(baseline["rates"], {
            "success": 0.2, "failure": 0.2, "timeout": 0.2, "incomplete": 0.2, "unknown": 0.2,
            "unsuccessful": 0.8,
        })
        failed_run = baseline["runs"][0]
        self.assertEqual(failed_run["status"], "successful")
        self.assertEqual(failed_run["evaluation_status"], "failed")
        self.assertEqual(baseline["statistics"]["duration_seconds"]["observations"], 1)
        self.assertEqual(baseline["statistics"]["duration_seconds"]["mean"], 5)
        self.assertEqual(report["experimental"]["rate_denominator"], 2)
        self.assertEqual(report["experimental"]["rates"]["success"], 0)
        self.assertEqual(report["differences"]["rates"]["success"], {"absolute": -0.2, "percentage": -100})
        empty = compare_runs(attempted, [])["experimental"]
        self.assertEqual(empty["rate_denominator"], 0)
        self.assertEqual(empty["rates"], dict.fromkeys(baseline["rates"]))

    def test_cleanup_failure_prevents_success_in_saved_runs(self):
        run = self.make_run("cleanup-error", metadata={"cleanup_error": "synthetic failure"})
        baseline = compare_runs([run], [])["baseline"]
        self.assertEqual(baseline["execution_counts"]["failed"], 1)
        self.assertEqual(baseline["counts"]["failed"], 1)
        self.assertEqual(baseline["rates"]["success"], 0)

    def test_nonzero_exits_come_from_the_summary_and_legacy_value_is_unavailable(self):
        current = self.make_run("current", summary={
            "shell_command_count": 2, "failed_command_count": 2, "nonzero_command_exit_count": 2,
        })
        (current / "trace.jsonl").unlink()
        legacy = self.make_run("legacy")
        path = legacy / "summary.json"
        summary = json.loads(path.read_text(encoding="utf-8"))
        del summary["nonzero_command_exit_count"]
        self.write_json(path, summary)
        invalid = self.make_run("invalid", summary={"nonzero_command_exit_count": True})

        report = compare_runs([current, legacy, invalid], [legacy])

        baseline = report["baseline"]
        self.assertEqual(baseline["statistics"]["nonzero_command_exit_count"]["observations"], 1)
        self.assertEqual(baseline["statistics"]["nonzero_command_exit_count"]["mean"], 2)
        self.assertEqual(baseline["runs"][0]["artifact_issues"], {"trace.jsonl": "missing"})
        self.assertEqual(baseline["runs"][1]["metric_issues"], {"nonzero_command_exit_count": "invalid"})
        self.assertEqual(baseline["runs"][2]["metric_issues"], {"nonzero_command_exit_count": "missing"})
        self.assertIsNone(report["experimental"]["statistics"]["nonzero_command_exit_count"]["mean"])

    def test_duplicate_run_directories_are_rejected_per_condition(self):
        run = self.make_run("one")
        with self.assertRaisesRegex(ValueError, "Duplicate run directory in baseline"):
            compare_runs([run, run], [run])

        script = Path(__file__).resolve().parents[1] / "compare_runs.py"
        result = subprocess.run(
            [sys.executable, "-B", str(script), "--baseline", run, "--experimental", "one", run],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("Duplicate run directory in experimental", result.stderr)
        self.assertEqual(compare_runs([run], [run])["experimental"]["counts"]["total"], 1)

    def test_cli_reports_configuration_and_is_independent_of_directory_order(self):
        first = self.make_run("baseline 1", metadata={"model": "other-model", "git_status": "?? new.txt"})
        second = self.make_run("baseline 2", metadata={"sandbox": None})
        experiment = self.make_run("experiment", metadata={
            "reasoning_effort": "low", "codex_version": "different-version",
            "timeout_seconds": 120, "sandbox": "workspace-write",
        })
        script = Path(__file__).resolve().parents[1] / "compare_runs.py"

        def invoke(baseline):
            result = subprocess.run(
                [sys.executable, "-B", str(script), "--baseline", *baseline, "--experimental", experiment],
                check=True, capture_output=True, text=True,
            )
            self.assertEqual(result.stderr, "")
            return result.stdout

        forward = invoke([first, second])
        self.assertEqual(forward, invoke([second, first]))
        report = json.loads(forward)
        self.assertEqual(report["configuration_mismatches"], {
            "model": {"baseline": ["other-model", "test-model"], "experimental": ["test-model"]},
            "reasoning_effort": {"baseline": ["high"], "experimental": ["low"]},
            "codex_version": {"baseline": ["test-version"], "experimental": ["different-version"]},
            "timeout_seconds": {"baseline": [60], "experimental": [120]},
            "sandbox": {"baseline": ["read-only"], "experimental": ["workspace-write"]},
        })
        first_run, second_run = report["baseline"]["runs"]
        self.assertTrue(first_run["dirty_working_tree"])
        self.assertFalse(second_run["dirty_working_tree"])
        self.assertEqual(second_run["configuration_issues"], {"sandbox": "missing"})
