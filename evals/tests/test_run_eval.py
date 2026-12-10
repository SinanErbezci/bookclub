import json
import os
import signal
import subprocess
import sys
import time
import unittest
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import patch

from evals import run_eval

if os.name == "posix":
    import fcntl


RUNNER = Path(__file__).resolve().parents[1] / "run_eval.py"
GIT_REVISION = "a" * 40
PROMPT = b"--looks-like-an-argument\r\nDescribe the repository.\n"


@unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
class RunEvalTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.output = self.root / "results" / "run 1"
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_bytes(PROMPT)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=str(self.bin))
        self.write_executable("git", f"""
            import sys

            args = sys.argv[1:]
            if args == ["--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all"]:
                print(" M tracked.txt")
                print("?? untracked.txt")
            elif args == ["--no-optional-locks", "rev-parse", "--verify", "--quiet", "HEAD"]:
                print({GIT_REVISION!r})
            else:
                raise SystemExit(f"Unexpected Git arguments: {{args!r}}")
        """)

    def write_executable(self, name, source):
        executable = self.bin / name
        executable.write_text(f"#!{sys.executable}\n" + dedent(source), encoding="utf-8")
        executable.chmod(0o700)

    def fake_codex(self, body):
        header = dedent(f"""
            import json
            import subprocess
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            if args == ["--version"]:
                print("codex-cli 0.174.0-fake")
                raise SystemExit(0)
            assert args == [
                "-c", 'approval_policy="never"', "-c", 'model_reasoning_effort="high"',
                "exec", "--json", "--ephemeral", "--sandbox", "read-only",
                "--model=test-model", "--output-last-message",
                {str(self.output / "final_answer.txt")!r}, "-",
            ], args
            assert Path.cwd() == Path({str(self.repo)!r})
            assert sys.stdin.buffer.read() == {PROMPT!r}
            print("diagnostic", file=sys.stderr, flush=True)
            print(json.dumps({{"type": "thread.started", "thread_id": "test-thread"}}), flush=True)
            print('{{"type":"turn.started"}}', flush=True)
        """)
        self.write_executable("codex", header + dedent(body))

    def command(self, timeout=5):
        return [
            sys.executable, "-B", str(RUNNER), "--repo", str(self.repo),
            "--prompt", str(self.prompt), "--output-dir", str(self.output),
            "--model", "test-model", "--reasoning-effort", "high", "--timeout", str(timeout),
        ]

    def run_cli(self, timeout=5):
        return subprocess.run(
            self.command(timeout), env=self.env, timeout=10, capture_output=True, text=True,
        )

    def read_json(self, filename):
        return json.loads((self.output / filename).read_text(encoding="utf-8"))

    def test_success_saves_metadata_answer_and_analyzer_summary(self):
        self.fake_codex(r"""
            Path(args[-2]).write_text("A final answer\n", encoding="utf-8")
            print('{"type":"turn.completed","usage":{"input_tokens":10,"cached_input_tokens":2}}')
        """)

        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.output / "prompt.txt").read_bytes(), PROMPT)
        self.assertEqual((self.output / "stderr.txt").read_text(), "diagnostic\n")
        self.assertEqual((self.output / "final_answer.txt").read_text(), "A final answer\n")
        metadata = self.read_json("metadata.json")
        self.assertEqual(metadata["git_revision"], GIT_REVISION)
        self.assertEqual(metadata["git_status"], " M tracked.txt\n?? untracked.txt")
        self.assertEqual(metadata["codex_version"], "codex-cli 0.174.0-fake")
        self.assertEqual(metadata["model"], "test-model")
        self.assertEqual(metadata["reasoning_effort"], "high")
        self.assertEqual(metadata["timeout_seconds"], 5)
        self.assertGreater(metadata["duration_seconds"], 0)
        self.assertEqual(metadata["exit_code"], 0)
        self.assertFalse(metadata["timed_out"])
        self.assertIsNone(metadata["cleanup_error"])
        summary = self.read_json("summary.json")
        self.assertEqual(summary["thread_id"], "test-thread")
        self.assertEqual(summary["turn_status"], "completed")
        self.assertEqual(summary["tokens"]["uncached_input_tokens"], 8)
        self.assertEqual(summary["cache_hit_ratio"], 0.2)
        self.assertEqual(summary["nonzero_command_exit_count"], 0)

    def test_completed_turn_requires_nonempty_final_answer(self):
        for create_empty_answer in (False, True):
            with self.subTest(create_empty_answer=create_empty_answer):
                self.output = self.root / f"results-{create_empty_answer}"
                self.fake_codex(f"""
                    if {create_empty_answer!r}:
                        Path(args[-2]).touch()
                    print('{{"type":"turn.completed"}}')
                """)

                result = self.run_cli()
                self.assertEqual(result.returncode, 1)
                self.assertIn("nonempty final answer", result.stderr)
                self.assertEqual(self.read_json("metadata.json")["exit_code"], 0)
                self.assertEqual(self.read_json("summary.json")["turn_status"], "completed")
                self.assertEqual((self.output / "prompt.txt").read_bytes(), PROMPT)
                self.assertIn(b"turn.completed", (self.output / "trace.jsonl").read_bytes())
                self.assertEqual((self.output / "stderr.txt").read_text(), "diagnostic\n")
                answer = self.output / "final_answer.txt"
                self.assertEqual(answer.exists(), create_empty_answer)
                if create_empty_answer:
                    self.assertEqual(answer.read_bytes(), b"")

    def test_failed_execution_keeps_partial_trace_and_refuses_overwrite(self):
        self.fake_codex("""
            print('{"type": "cut off"')
            raise SystemExit(7)
        """)

        result = self.run_cli()
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.read_json("metadata.json")["exit_code"], 7)
        summary = self.read_json("summary.json")
        self.assertEqual(summary["turn_status"], "incomplete")
        self.assertEqual(summary["malformed_line_count"], 1)
        self.assertFalse((self.output / "final_answer.txt").exists())
        artifacts = {path.name: path.read_bytes() for path in self.output.iterdir()}

        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Output directory already exists", result.stderr)
        self.assertEqual({path.name: path.read_bytes() for path in self.output.iterdir()}, artifacts)

    def test_launch_error_keeps_artifacts(self):
        self.write_executable("codex", """
            import sys
            from pathlib import Path

            assert sys.argv[1:] == ["--version"]
            Path(sys.argv[0]).unlink()
            print("codex-cli 0.174.0-fake")
        """)

        result = self.run_cli()
        self.assertEqual(result.returncode, 1, result.stderr)
        metadata = self.read_json("metadata.json")
        self.assertIsNone(metadata["exit_code"])
        self.assertIn(str(self.bin / "codex"), metadata["launch_error"])
        self.assertFalse(metadata["timed_out"])
        self.assertEqual((self.output / "prompt.txt").read_bytes(), PROMPT)
        self.assertEqual((self.output / "trace.jsonl").read_bytes(), b"")
        self.assertEqual(self.read_json("summary.json")["turn_status"], "incomplete")

    def fake_codex_with_child(self, *, leader_exits=False):
        child = dedent("""
            import fcntl
            import os
            import signal
            import time
            from pathlib import Path

            with open("child.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                pid_file = Path("child.pid.tmp")
                pid_file.write_text(str(os.getpid()))
                pid_file.replace("child.pid")
                time.sleep(15)
        """)
        self.fake_codex(f"""
            import time

            child = subprocess.Popen([sys.executable, "-c", {child!r}])
            if {leader_exits!r}:
                deadline = time.monotonic() + 3
                while not Path("child.pid").is_file():
                    if time.monotonic() >= deadline or child.poll() is not None:
                        raise SystemExit("Fake child failed to start")
                    time.sleep(0.01)
                Path(args[-2]).write_text("A final answer")
                print('{{"type":"turn.completed"}}', flush=True)
            else:
                child.wait()
        """)
        self.addCleanup(self.check_child_stopped)

    def test_successful_leader_exit_cleans_up_live_child_before_analysis(self):
        self.fake_codex_with_child(leader_exits=True)
        analyze_trace = run_eval.analyze_trace

        def check_then_analyze(trace):
            with (self.repo / "child.lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return analyze_trace(trace)

        args = Namespace(repo=self.repo, prompt=self.prompt, output_dir=self.output,
                         model="test-model", reasoning_effort="high", timeout=5)
        with patch.dict(os.environ, self.env), patch.object(run_eval, "analyze_trace", check_then_analyze):
            self.assertEqual(run_eval.run_eval(args), 0)
        metadata = self.read_json("metadata.json")
        self.assertEqual(metadata["exit_code"], 0)
        self.assertIsNone(metadata["cleanup_error"])

    def test_cleanup_failure_is_recorded_and_prevents_success_and_analysis(self):
        self.fake_codex("""
            Path(args[-2]).write_text("A final answer")
            print('{"type":"turn.completed"}')
        """)

        def fail_cleanup(process):
            self.assertEqual(process.wait(timeout=1), 0)
            raise PermissionError("synthetic cleanup failure")

        args = Namespace(repo=self.repo, prompt=self.prompt, output_dir=self.output,
                         model="test-model", reasoning_effort="high", timeout=5)
        with patch.dict(os.environ, self.env), patch.object(run_eval, "terminate_group", fail_cleanup), \
             patch.object(run_eval, "analyze_trace") as analyze:
            self.assertEqual(run_eval.run_eval(args), 1)
            analyze.assert_not_called()
        self.assertEqual(self.read_json("metadata.json")["cleanup_error"], "synthetic cleanup failure")
        self.assertIn("cleanup failure", self.read_json("summary.json")["error"])

    def check_child_stopped(self):
        pid_file = self.repo / "child.pid"
        if not pid_file.is_file():
            self.fail("Fake Codex never started its child")
        with (self.repo / "child.lock").open() as lock:
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        try:
                            os.kill(int(pid_file.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        self.fail("Fake Codex child survived process-group cleanup")
                    time.sleep(0.02)

    def test_timeout_terminates_process_group_and_summarizes_partial_trace(self):
        self.fake_codex_with_child()

        result = self.run_cli(timeout=1.5)
        self.assertEqual(result.returncode, 124, result.stderr)
        metadata = self.read_json("metadata.json")
        self.assertTrue(metadata["timed_out"])
        self.assertGreaterEqual(metadata["duration_seconds"], 1.5)
        self.assertEqual(metadata["exit_code"], -signal.SIGTERM)
        self.assertEqual(self.read_json("summary.json")["turn_status"], "incomplete")

    def test_sigint_terminates_process_group_and_keeps_artifacts(self):
        self.fake_codex_with_child()

        with subprocess.Popen(
            self.command(timeout=30), env=self.env, stderr=subprocess.PIPE,
        ) as runner:
            try:
                deadline = time.monotonic() + 15
                while not (self.repo / "child.pid").is_file():
                    if runner.poll() is not None or time.monotonic() >= deadline:
                        self.fail("Fake Codex child did not become ready")
                    time.sleep(0.02)
                runner.send_signal(signal.SIGINT)
                _, stderr = runner.communicate(timeout=10)
            finally:
                if runner.poll() is None:
                    runner.terminate()
                    try:
                        runner.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        runner.kill()

        self.assertEqual(runner.returncode, 130, stderr)
        metadata = self.read_json("metadata.json")
        self.assertEqual(metadata["interrupt_signal"], signal.SIGINT)
        self.assertFalse(metadata["timed_out"])
        self.assertEqual(self.read_json("summary.json")["turn_status"], "incomplete")
