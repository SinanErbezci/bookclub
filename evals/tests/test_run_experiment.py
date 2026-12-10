import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import Mock, patch

from evals import run_experiment

if os.name == "posix":
    import fcntl


RUNNER = Path(__file__).resolve().parents[1] / "run_experiment.py"
PROMPT = b"--shared prompt\r\nDescribe this repository.\n"
REVISIONS = {"baseline": "a" * 40, "experimental": "b" * 40}
CLI_TIMEOUT = 60
READY_TIMEOUT = 30
CLEANUP_TIMEOUT = 25


@unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
class RunExperimentTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repos = {condition: self.root / condition for condition in REVISIONS}
        for condition, repo in self.repos.items():
            repo.mkdir()
            (repo / "revision").write_text(REVISIONS[condition])
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.output = self.root / "results" / "paired experiment"
        self.prompt = self.root / "original prompt.txt"
        self.prompt.write_bytes(PROMPT)
        self.log = self.root / "order.jsonl"
        self.ready = self.root / "ready"
        self.env = dict(os.environ, PATH=str(self.bin))
        self.write_executable("git", """
            import sys
            from pathlib import Path

            repo = Path.cwd()
            command = sys.argv[2:]
            if command == ["rev-parse", "--show-toplevel"]:
                while not (repo / "revision").is_file() and repo != repo.parent:
                    repo = repo.parent
                assert (repo / "revision").is_file()
                print(repo)
            elif command[0] == "status":
                assert command[1:] in (
                    ["--porcelain=v1", "--untracked-files=all"],
                    ["--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"],
                )
                if Path("dirty").exists():
                    print("?? untracked.txt")
            elif command[0] == "rev-parse":
                print(Path("revision").read_text())
            else:
                raise SystemExit(f"Unexpected Git arguments: {command!r}")
        """)

    def write_executable(self, name, source):
        executable = self.bin / name
        executable.write_text(f"#!{sys.executable}\n" + dedent(source), encoding="utf-8")
        executable.chmod(0o700)

    def fake_codex(self, behavior=""):
        header = dedent(f"""
            import fcntl
            import json
            import signal
            import sys
            import time
            from pathlib import Path

            args = sys.argv[1:]
            if args == ["--version"]:
                print("codex-cli fake")
                raise SystemExit(0)
            assert args[:-2] == [
                "-c", 'approval_policy="never"', "-c", 'model_reasoning_effort="high"',
                "exec", "--json", "--ephemeral", "--sandbox", "read-only",
                "--model=test-model", "--output-last-message",
            ], args
            assert args[-1] == "-"
            answer = Path(args[-2])
            assert sys.stdin.buffer.read() == {PROMPT!r}
            log = Path({str(self.log)!r})
            with log.open("a") as records:
                records.write(json.dumps([Path.cwd().name, answer.parent.parent.name]) + "\\n")
            attempt = len(log.read_text().splitlines())
            print('{{"type":"turn.started"}}', flush=True)
        """)
        footer = dedent("""
            answer.write_text("A final answer\\n")
            print('{"type":"turn.completed","usage":{"input_tokens":8}}')
        """)
        self.write_executable("codex", header + dedent(behavior) + footer)

    def command(self, trials=2, timeout=15, baseline=None):
        return [
            sys.executable, str(RUNNER), "--baseline", str(baseline or self.repos["baseline"]),
            "--experimental", str(self.repos["experimental"]), "--prompt", str(self.prompt),
            "--output-dir", str(self.output), "--trials", str(trials),
            "--model", "test-model", "--reasoning-effort", "high", "--timeout", str(timeout),
        ]

    def run_cli(self, **kwargs):
        return subprocess.run(
            self.command(**kwargs), env=self.env, capture_output=True, text=True, timeout=CLI_TIMEOUT,
        )

    def read_json(self, filename):
        return json.loads((self.output / filename).read_text(encoding="utf-8"))

    def test_alternates_pairs_with_one_prompt_snapshot_and_shared_settings(self):
        self.fake_codex(f"""
            Path({str(self.prompt)!r}).write_bytes(b"changed after setup")
        """)
        nested_repo_path = self.repos["baseline"] / "nested"
        nested_repo_path.mkdir()
        result = self.run_cli(trials=3, baseline=nested_repo_path)

        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.output / "experiment.log").read_text(encoding="utf-8")
        self.assertEqual(result.stderr, log)
        self.assertEqual(result.stdout, "")
        self.assertRegex(log, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} INFO Experiment started")
        self.assertIn("total_runs=6 model='test-model' reasoning_effort='high' timeout=15.0s", log)
        self.assertIn("Trial 1/3 experimental (run 2/6) started", log)
        self.assertRegex(log, r"Trial 3/3 experimental \(run 6/6\) finished in \d+\.\d+s: successful")
        self.assertIn(f"Experiment completed (exit code 0). Comparison report: {self.output / 'comparison.json'}", log)
        for private_text in ("Describe this repository.", "A final answer", '"turn.started"'):
            self.assertNotIn(private_text, log)
        self.assertEqual((self.output / "prompt.txt").read_bytes(), PROMPT)
        experiment = self.read_json("experiment.json")
        self.assertEqual(experiment["status"], "completed")
        self.assertEqual(experiment["trial_count"], 3)
        self.assertEqual(experiment["prompt_file"], str(self.prompt))
        self.assertEqual(experiment["prompt_snapshot"], "prompt.txt")
        self.assertEqual([trial["order"] for trial in experiment["trials"]], ["AB", "BA", "AB"])
        self.assertTrue(all(not trial["repository_issues"] for trial in experiment["trials"]))
        self.assertEqual(
            [json.loads(line) for line in self.log.read_text().splitlines()],
            [
                ["baseline", "trial-000001"], ["experimental", "trial-000001"],
                ["experimental", "trial-000002"], ["baseline", "trial-000002"],
                ["baseline", "trial-000003"], ["experimental", "trial-000003"],
            ],
        )
        directories = set()
        for trial in experiment["trials"]:
            self.assertEqual(len(trial["runs"]), 2)
            for run in trial["runs"]:
                condition = run["condition"]
                self.assertEqual(experiment["repositories"][condition], {
                    "path": str(self.repos[condition]), "git_revision": REVISIONS[condition],
                })
                self.assertEqual((run["status"], run["exit_code"]), ("successful", 0))
                directory = self.output / run["directory"]
                directories.add(directory)
                self.assertEqual((directory / "prompt.txt").read_bytes(), PROMPT)
                metadata = self.read_json(directory / "metadata.json")
                self.assertEqual(metadata["git_revision"], REVISIONS[condition])
                for field in ("model", "reasoning_effort", "timeout_seconds"):
                    self.assertEqual(metadata[field], experiment[field])
        self.assertEqual(len(directories), 6)
        comparison = self.read_json("comparison.json")
        self.assertEqual(comparison["configuration_mismatches"], {})
        for condition in REVISIONS:
            self.assertEqual(comparison[condition]["counts"]["successful"], 3)

    def test_heartbeat_uses_monotonic_time_while_process_is_active(self):
        clock = iter([100, 100, 129.9, 130, 130.1, 159.9, 160])
        process = Mock(returncode=0)
        process.poll.side_effect = [None] * 6 + [0]
        with patch.object(run_experiment.time, "monotonic", side_effect=clock) as monotonic, \
             patch.object(run_experiment, "clean_revision", return_value=REVISIONS["baseline"]), \
             patch.object(run_experiment.subprocess, "Popen") as popen:
            popen.return_value.__enter__.return_value = process
            logger = Mock()
            label = "Trial 1/1 baseline (run 1/2)"
            outcome = run_experiment.run_trial(
                self.repos["baseline"], REVISIONS["baseline"], self.prompt,
                self.root / "trial-000001" / "baseline",
                SimpleNamespace(model="test-model", reasoning_effort="high", timeout=120),
                lambda: None, logger=logger, label=label,
            )

        self.assertEqual(outcome, {"status": "successful", "exit_code": 0})
        self.assertEqual(monotonic.call_count, 7)
        self.assertEqual([entry.args[1:] for entry in logger.info.call_args_list], [
            (label, 30), (label, 60),
        ])

    def test_failures_and_timeouts_keep_artifacts_and_do_not_retry(self):
        self.fake_codex("""
            if attempt == 1:
                raise SystemExit(7)
            if attempt == 2:
                time.sleep(30)
            if attempt == 3:
                raise SystemExit(124)
        """)
        result = self.run_cli(timeout=3)

        self.assertEqual(result.returncode, 1, result.stderr)
        log = (self.output / "experiment.log").read_text(encoding="utf-8")
        self.assertRegex(log, r"ERROR Trial 1/2 baseline .*: failed \(exit code 7\)")
        self.assertRegex(log, r"WARNING Trial 1/2 experimental .*: timed_out \(exit code 124\)")
        experiment = self.read_json("experiment.json")
        runs = [run for trial in experiment["trials"] for run in trial["runs"]]
        self.assertEqual([(run["status"], run["exit_code"]) for run in runs], [
            ("failed", 7), ("timed_out", 124), ("failed", 124), ("successful", 0),
        ], result.stderr)
        self.assertEqual(len(self.log.read_text().splitlines()), 4)
        for run in runs[:3]:
            directory = self.output / run["directory"]
            self.assertIn(b"turn.started", (directory / "trace.jsonl").read_bytes())
            self.assertEqual(self.read_json(directory / "summary.json")["turn_status"], "incomplete")
        comparison = self.read_json("comparison.json")
        self.assertEqual(comparison["baseline"]["counts"]["failed"], 1)
        self.assertEqual(comparison["baseline"]["counts"]["successful"], 1)
        self.assertEqual(comparison["experimental"]["counts"]["timed_out"], 1)
        self.assertEqual(comparison["experimental"]["counts"]["failed"], 1)

    def test_cleanup_failure_stops_dispatch_and_counts_attempt(self):
        self.write_executable("fake_run_eval.py", """
            import json
            import sys
            from pathlib import Path

            output = Path(sys.argv[sys.argv.index("--output-dir") + 1])
            output.mkdir()
            (output / "metadata.json").write_text(json.dumps({
                "exit_code": 0, "timed_out": False, "cleanup_error": "synthetic failure",
            }))
            raise SystemExit(1)
        """)
        args = SimpleNamespace(
            baseline=self.repos["baseline"], experimental=self.repos["experimental"],
            prompt=self.prompt, output_dir=self.output, trials=2, model="test-model",
            reasoning_effort="high", timeout=5,
        )
        with patch.dict(os.environ, self.env), \
             patch.object(run_experiment, "RUN_EVAL", self.bin / "fake_run_eval.py"):
            self.assertEqual(run_experiment.run_experiment(args), 1)

        manifest = self.read_json("experiment.json")
        self.assertEqual(manifest["status"], "aborted")
        self.assertEqual([len(trial["runs"]) for trial in manifest["trials"]], [1, 0])
        self.assertEqual(manifest["trials"][0]["runs"][0]["cleanup_error"], "synthetic failure")
        comparison = self.read_json("comparison.json")
        self.assertEqual(comparison["baseline"]["counts"]["failed"], 1)
        self.assertEqual(comparison["baseline"]["rate_denominator"], 1)
        self.assertEqual(comparison["experimental"]["rate_denominator"], 0)

    def test_revision_change_blocks_later_execution_of_that_condition(self):
        revision = "c" * 40
        self.fake_codex(f"""
            if attempt == 1:
                Path("revision").write_text({revision!r})
        """)
        result = self.run_cli()

        self.assertEqual(result.returncode, 1, result.stderr)
        first, second = self.read_json("experiment.json")["trials"]
        self.assertEqual(first["runs"][0]["status"], "successful")
        self.assertEqual(first["repository_issues"][0], {
            "condition": "baseline", "after_condition": "baseline",
            "git_status": "", "git_revision": revision,
        })
        run = second["runs"][1]
        self.assertEqual(run["condition"], "baseline")
        self.assertEqual(run["status"], "failed")
        self.assertIn("Git revision changed", run["error"])
        self.assertIsNone(run["exit_code"])
        self.assertEqual(len(self.log.read_text().splitlines()), 3)
        comparison = self.read_json("comparison.json")
        for condition in REVISIONS:
            self.assertEqual(comparison[condition]["counts"]["total"], 2)
            self.assertEqual(comparison[condition]["counts"]["unknown"], 2)
            self.assertEqual(comparison[condition]["rates"]["success"], 0)

    def test_dirty_repository_invalidates_only_affected_pair_and_keeps_artifacts(self):
        self.fake_codex(f"""
            if attempt == 4:
                Path({str(self.repos["experimental"] / "dirty")!r}).touch()
        """)
        result = self.run_cli()

        self.assertEqual(result.returncode, 1, result.stderr)
        first, second = self.read_json("experiment.json")["trials"]
        self.assertEqual(first["repository_issues"], [])
        self.assertEqual(second["repository_issues"], [{
            "condition": "experimental", "after_condition": "baseline",
            "git_status": "?? untracked.txt", "git_revision": REVISIONS["experimental"],
        }])
        for run in second["runs"]:
            self.assertEqual(run["status"], "successful")
            self.assertTrue((self.output / run["directory"] / "final_answer.txt").is_file())
        comparison = self.read_json("comparison.json")
        for condition in REVISIONS:
            report = comparison[condition]
            self.assertEqual(report["statistics"]["duration_seconds"]["observations"], 1)
            self.assertEqual(report["rate_denominator"], 2)
            self.assertEqual(report["rates"]["success"], 0.5)
            valid, invalid = report["runs"]
            self.assertEqual(valid["evaluation_status"], "successful")
            self.assertTrue(invalid["repository_invalidated"])
            self.assertEqual(invalid["evaluation_status"], "unknown")

    def test_preflight_rejects_dirty_tree_for_either_condition(self):
        for repo in self.repos.values():
            with self.subTest(repo=repo):
                dirty = repo / "dirty"
                dirty.touch()
                try:
                    result = self.run_cli()
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(f"Git working tree is dirty: {repo}", result.stderr)
                    self.assertFalse(self.output.parent.exists())
                finally:
                    dirty.unlink()

    def test_rejects_output_inside_either_repository_through_a_symlink(self):
        for condition, repo in self.repos.items():
            with self.subTest(condition=condition):
                alias = self.root / f"{condition}-alias"
                alias.symlink_to(repo, target_is_directory=True)
                self.output = alias / "results" / "experiment"
                result = self.run_cli()
                self.assertEqual(result.returncode, 1)
                self.assertIn("outside both Git working trees", result.stderr)
                self.assertFalse((repo / "results").exists())

    def test_refuses_to_overwrite_existing_results(self):
        self.output.mkdir(parents=True)
        (self.output / "experiment.json").write_text("existing manifest")
        (self.output / "comparison.json").write_text("existing comparison")
        (self.output / "experiment.log").write_text("existing log")

        result = self.run_cli()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Output directory already exists", result.stderr)
        self.assertEqual((self.output / "experiment.json").read_text(), "existing manifest")
        self.assertEqual((self.output / "comparison.json").read_text(), "existing comparison")
        self.assertEqual((self.output / "experiment.log").read_text(), "existing log")
        self.assertEqual(len(list(self.output.iterdir())), 3)

    def test_sigint_keeps_completed_and_interrupted_runs_and_skips_remaining_pair(self):
        self.fake_codex(f"""
            if attempt == 2:
                with Path({str(self.ready)!r}).with_suffix(".lock").open("w") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    signal.signal(signal.SIGTERM, signal.SIG_IGN)
                    Path({str(self.ready)!r}).touch()
                    time.sleep(90)
        """)
        with subprocess.Popen(self.command(timeout=45), env=self.env, stderr=subprocess.PIPE) as runner:
            try:
                deadline = time.monotonic() + READY_TIMEOUT
                while not self.ready.exists():
                    if runner.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Fake Codex execution did not become ready")
                    time.sleep(0.02)
                runner.send_signal(signal.SIGINT)
                _, stderr = runner.communicate(timeout=CLEANUP_TIMEOUT)
            finally:
                if runner.poll() is None:
                    runner.terminate()
                    try:
                        runner.wait(timeout=CLEANUP_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        runner.kill()

        self.assertEqual(runner.returncode, 130, stderr)
        log = (self.output / "experiment.log").read_text(encoding="utf-8")
        self.assertRegex(log, r"WARNING Trial 1/2 experimental .*: interrupted \(exit code 130\)")
        self.assertIn(f"Experiment interrupted by SIGINT. Comparison report: {self.output / 'comparison.json'}", log)
        with self.ready.with_suffix(".lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        experiment = self.read_json("experiment.json")
        self.assertEqual(experiment["status"], "interrupted")
        self.assertEqual(experiment["interrupt_signal"], signal.SIGINT)
        first, second = experiment["trials"]
        self.assertEqual([run["status"] for run in first["runs"]], ["successful", "interrupted"])
        self.assertEqual(second["runs"], [])
        self.assertFalse((self.output / "trial-000002").exists())
        interrupted = first["runs"][1]["directory"]
        metadata = self.read_json(f"{interrupted}/metadata.json")
        self.assertEqual(metadata["interrupt_signal"], signal.SIGINT)
        self.assertEqual(self.read_json(f"{interrupted}/summary.json")["turn_status"], "incomplete")
        comparison = self.read_json("comparison.json")
        self.assertEqual(comparison["baseline"]["counts"]["successful"], 1)
        self.assertEqual(comparison["experimental"]["counts"]["failed"], 1)
        for condition in REVISIONS:
            self.assertEqual(comparison[condition]["counts"]["total"], 1)
