"""Run a single read-only Codex evaluation and save its artifacts."""

import argparse
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from .analyze_trace import analyze_trace
else:
    from analyze_trace import analyze_trace


TERMINATION_GRACE_SECONDS = 0.25
CLEANUP_TIMEOUT_SECONDS = 2


def command_output(command, cwd, *, allow_missing_revision=False):
    result = subprocess.run(
        command, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, errors="replace", timeout=10,
    )
    if allow_missing_revision and result.returncode == 1:
        return None
    if result.returncode:
        detail = result.stderr.strip() or f"exit status {result.returncode}"
        raise ValueError(f"{' '.join(command)}: {detail}")
    return result.stdout.rstrip("\n")


def group_has_live_members(pgid, timeout):
    # Query only group IDs and process states. Exited children can remain in
    # the group as zombies until their new parent reaps them.
    result = subprocess.run(
        ["/bin/ps", "-A", "-o", "pgid=", "-o", "stat="],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
        check=True, timeout=timeout,
    )
    return any(
        group == str(pgid) and not status.startswith("Z")
        for group, status in (line.split() for line in result.stdout.splitlines() if line.strip())
    )


def signal_group(pgid, signum, timeout):
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS can return EPERM for a group of zombies. A live group is
        # still a cleanup failure, even when its leader already exited.
        if group_has_live_members(pgid, timeout):
            raise
        return False
    return True


def terminate_group(process):
    deadline = time.monotonic() + CLEANUP_TIMEOUT_SECONDS

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError(f"Process-group cleanup timed out for group {process.pid}")
        return seconds

    try:
        if signal_group(process.pid, signal.SIGTERM, remaining()):
            time.sleep(min(TERMINATION_GRACE_SECONDS, remaining()))
            if signal_group(process.pid, signal.SIGKILL, remaining()):
                while group_has_live_members(process.pid, remaining()):
                    time.sleep(min(0.02, remaining()))
    finally:
        process.wait(timeout=max(0, deadline - time.monotonic()))


def execute(command, repo, output, timeout):
    interrupted_by = None

    def record_signal(signum, _frame):
        nonlocal interrupted_by
        if interrupted_by is None:
            interrupted_by = signum

    handlers = {
        signum: signal.signal(signum, record_signal)
        for signum in (signal.SIGINT, signal.SIGTERM)
    }
    process = None
    timed_out = False
    launch_error = None
    execution_error = None
    cleanup_error = None
    started = time.monotonic()
    try:
        with (output / "prompt.txt").open("rb") as prompt, \
             (output / "trace.jsonl").open("wb") as trace, \
             (output / "stderr.txt").open("wb") as stderr:
            if interrupted_by is None:
                try:
                    process = subprocess.Popen(
                        command, cwd=repo, stdin=prompt, stdout=trace, stderr=stderr,
                        start_new_session=True,
                    )
                except OSError as error:
                    launch_error = str(error)

            if process is not None:
                while interrupted_by is None:
                    remaining = timeout - (time.monotonic() - started)
                    if remaining <= 0:
                        timed_out = True
                        break
                    # Observe the leader's exit without releasing its PID.
                    # Cleanup still owns that group ID after the leader exits.
                    status = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    if status is not None and status.si_pid:
                        break
                    time.sleep(min(remaining, 0.05))
    except (OSError, ValueError) as error:
        execution_error = str(error)
    finally:
        try:
            if process is not None:
                try:
                    terminate_group(process)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    cleanup_error = str(error)
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)

    return {
        "duration_seconds": time.monotonic() - started,
        "exit_code": process.returncode if process is not None else None,
        "timed_out": timed_out,
        "interrupt_signal": interrupted_by,
        "launch_error": launch_error,
        "execution_error": execution_error,
        "cleanup_error": cleanup_error,
    }


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_eval(args):
    if os.name != "posix":
        raise ValueError("The evaluation runner requires a POSIX host.")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError("Timeout must be a positive, finite number of seconds.")

    repo = args.repo.resolve()
    prompt = args.prompt.resolve()
    output = args.output_dir.parent.resolve() / args.output_dir.name
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Output directory already exists: {output}")
    prompt_bytes = prompt.read_bytes()
    git = ["git", "--no-optional-locks"]
    git_status = command_output(git + ["status", "--porcelain=v1", "--untracked-files=all"], repo)
    git_revision = command_output(
        git + ["rev-parse", "--verify", "--quiet", "HEAD"], repo, allow_missing_revision=True,
    )
    codex = shutil.which("codex")
    if codex is None:
        raise ValueError("Codex executable was not found on PATH.")
    codex = str(Path(codex).absolute())
    codex_version = command_output([codex, "--version"], repo)

    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output / "prompt.txt").write_bytes(prompt_bytes)
    final_answer = output / "final_answer.txt"
    command = [
        codex, "-c", 'approval_policy="never"',
        "-c", f"model_reasoning_effort={json.dumps(args.reasoning_effort)}",
        "exec", "--json", "--ephemeral", "--sandbox", "read-only",
        f"--model={args.model}", "--output-last-message", str(final_answer), "-",
    ]
    execution = execute(command, repo, output, args.timeout)
    write_json(output / "metadata.json", {
        "repo": str(repo),
        "prompt_file": str(prompt),
        "git_revision": git_revision,
        "git_status": git_status,
        "codex_version": codex_version,
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
        "timeout_seconds": args.timeout,
        "sandbox": "read-only",
        "approval_policy": "never",
        **execution,
    })
    if execution["cleanup_error"] is not None:
        print(f"Codex process-group cleanup failed: {execution['cleanup_error']}", file=sys.stderr)
        summary = {"error": "Trace analysis skipped after process-group cleanup failure."}
    else:
        try:
            summary = analyze_trace(output / "trace.jsonl")
        except (OSError, ValueError) as error:
            summary = {"error": str(error)}
    write_json(output / "summary.json", summary)

    if execution["timed_out"]:
        return 124
    if execution["interrupt_signal"] is not None:
        return 128 + execution["interrupt_signal"]
    exit_code = execution["exit_code"]
    if exit_code:
        return exit_code if exit_code > 0 else 128 - exit_code
    if exit_code != 0 or execution["execution_error"] is not None or summary.get("turn_status") != "completed":
        return 1
    if not final_answer.is_file() or final_answer.stat().st_size == 0:
        print("Codex did not write a nonempty final answer.", file=sys.stderr)
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="Git working tree to evaluate")
    parser.add_argument("--prompt", type=Path, required=True, help="file to send to Codex")
    parser.add_argument("--output-dir", type=Path, required=True, help="new artifact directory")
    parser.add_argument("--model", required=True, help="Codex model")
    parser.add_argument("--reasoning-effort", required=True, help="model reasoning effort")
    parser.add_argument("--timeout", type=float, required=True, help="execution timeout in seconds")
    args = parser.parse_args()
    try:
        return run_eval(args)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
