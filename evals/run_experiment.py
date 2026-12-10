"""Run alternating pairs of baseline and experimental Codex evaluations."""

import argparse
import logging
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

# A CLI invoked from an evaluated tree must leave that tree clean.
if __name__ == "__main__":
    sys.dont_write_bytecode = True

if __package__:
    from .compare_runs import compare_runs, read_object
    from .run_eval import command_output, write_json
else:
    from compare_runs import compare_runs, read_object
    from run_eval import command_output, write_json


GIT = ["git", "--no-optional-locks"]
GIT_REVISION = GIT + ["rev-parse", "--verify", "HEAD"]
RUN_EVAL = Path(__file__).resolve().with_name("run_eval.py")
CONDITIONS = {"A": "baseline", "B": "experimental"}
HEARTBEAT_SECONDS = 30


def working_tree_status(repo):
    return command_output(
        GIT + ["status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"],
        repo,
    )


def clean_revision(repo):
    if working_tree_status(repo):
        raise ValueError(f"Git working tree is dirty: {repo}")
    return command_output(GIT_REVISION, repo)


def check_repositories(repos, revisions, after_condition):
    issues = []
    for condition, repo in repos.items():
        try:
            state = {
                "git_status": working_tree_status(repo),
                "git_revision": command_output(GIT_REVISION, repo),
            }
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            state = {"error": str(error)}
        else:
            if not state["git_status"] and state["git_revision"] == revisions[condition]:
                continue
        issues.append({"condition": condition, "after_condition": after_condition, **state})
    return issues


def run_trial(repo, revision, prompt, directory, args, stop_signal, *, logger, label):
    outcome = {"status": "failed", "exit_code": None}
    try:
        directory.parent.mkdir(exist_ok=True)
        if clean_revision(repo) != revision:
            raise ValueError(f"Git revision changed since experiment setup: {repo}")
        if stop_signal() is not None:
            return None
        command = [
            sys.executable, "-B", str(RUN_EVAL), "--repo", str(repo),
            "--prompt", str(prompt), "--output-dir", str(directory),
            f"--model={args.model}", f"--reasoning-effort={args.reasoning_effort}",
            "--timeout", str(args.timeout),
        ]
        # The harness runs in its own group. Signal it and let it clean up its
        # Codex process group and finish writing the run artifacts.
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True) as process:
            started = time.monotonic()
            next_heartbeat = started + HEARTBEAT_SECONDS
            forwarded = None
            while process.poll() is None:
                if forwarded is None and stop_signal() is not None:
                    forwarded = stop_signal()
                    try:
                        os.killpg(process.pid, forwarded)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        if process.poll() is None:
                            raise
                now = time.monotonic()
                if now >= next_heartbeat:
                    logger.info("%s heartbeat (active for %.1fs)", label, now - started)
                    next_heartbeat = now + HEARTBEAT_SECONDS
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
        outcome["exit_code"] = process.returncode
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return {**outcome, "error": str(error)}

    metadata = read_object(directory / "metadata.json", {})
    if metadata.get("cleanup_error") is not None:
        outcome["cleanup_error"] = metadata["cleanup_error"]
    if metadata.get("interrupt_signal") is not None or (
        forwarded is not None and process.returncode in (-forwarded, 128 + forwarded)
    ):
        outcome["status"] = "interrupted"
    elif metadata.get("timed_out") is True:
        outcome["status"] = "timed_out"
    elif process.returncode == 0 and "cleanup_error" not in outcome:
        outcome["status"] = "successful"
    return outcome


def checkpoint(path, data):
    temporary = path.with_suffix(".tmp")
    write_json(temporary, data)
    temporary.replace(path)


def run_experiment(args):
    logger = logging.Logger(__name__, logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    stderr = logging.StreamHandler()
    stderr.setFormatter(formatter)
    logger.addHandler(stderr)
    try:
        return _run_experiment(args, logger, formatter)
    except KeyboardInterrupt:
        logger.warning("Experiment interrupted")
        raise
    except Exception as error:
        logger.error("Experiment failed (%s)", type(error).__name__)
        raise
    finally:
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()


def _run_experiment(args, logger, formatter):
    if os.name != "posix":
        raise ValueError("The experiment runner requires a POSIX host.")
    if args.trials <= 0:
        raise ValueError("Trial count must be positive.")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError("Timeout must be a positive, finite number of seconds.")

    repos = {}
    for condition, path in (("baseline", args.baseline), ("experimental", args.experimental)):
        top_level = command_output(GIT + ["rev-parse", "--show-toplevel"], path.resolve())
        repos[condition] = Path(top_level).resolve()
    output = args.output_dir.parent.resolve() / args.output_dir.name
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Output directory already exists: {output}")
    for ancestor in output.parents:
        if ancestor.exists() and any(ancestor.samefile(repo) for repo in repos.values()):
            raise ValueError(f"Output directory must be outside both Git working trees: {output}")
    revisions = {condition: clean_revision(repo) for condition, repo in repos.items()}
    prompt_source = args.prompt.resolve()
    prompt_bytes = prompt_source.read_bytes()
    prompt = output / "prompt.txt"
    manifest = output / "experiment.json"
    trials = [
        {"number": number, "order": "AB" if number % 2 else "BA", "runs": [], "repository_issues": []}
        for number in range(1, args.trials + 1)
    ]
    experiment = {
        "repositories": {
            condition: {"path": str(repo), "git_revision": revisions[condition]}
            for condition, repo in repos.items()
        },
        "prompt_file": str(prompt_source),
        "prompt_snapshot": prompt.name,
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
        "timeout_seconds": args.timeout,
        "trial_count": args.trials,
        "status": "running",
        "trials": trials,
    }
    interrupted_by = None
    failed = False
    cleanup_failed = False

    def record_signal(signum, _frame):
        nonlocal interrupted_by
        if interrupted_by is None:
            interrupted_by = signum

    def stop_signal():
        return interrupted_by

    handlers = {
        signum: signal.signal(signum, record_signal)
        for signum in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        file_handler = logging.FileHandler(output / "experiment.log", mode="x", encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        total_runs = args.trials * len(CONDITIONS)
        logger.info(
            "Experiment started: trials=%d total_runs=%d model=%r reasoning_effort=%r timeout=%.1fs "
            "baseline=%r (%s) experimental=%r (%s) prompt_file=%r output=%r",
            args.trials, total_runs, args.model, args.reasoning_effort, args.timeout,
            str(repos["baseline"]), revisions["baseline"],
            str(repos["experimental"]), revisions["experimental"], str(prompt_source), str(output),
        )
        prompt.write_bytes(prompt_bytes)
        checkpoint(manifest, experiment)
        run_number = 0
        for trial in trials:
            for letter in trial["order"]:
                if interrupted_by is not None:
                    break
                condition = CONDITIONS[letter]
                directory = output / f"trial-{trial['number']:06d}" / condition
                run_number += 1
                label = f"Trial {trial['number']}/{args.trials} {condition} (run {run_number}/{total_runs})"
                started = time.monotonic()
                logger.info("%s started", label)
                outcome = run_trial(
                    repos[condition], revisions[condition], prompt, directory, args, stop_signal,
                    logger=logger, label=label,
                )
                status = "interrupted" if outcome is None else outcome["status"]
                level = {"successful": logging.INFO, "failed": logging.ERROR}.get(status, logging.WARNING)
                logger.log(
                    level, "%s finished in %.1fs: %s (exit code %s)",
                    label, time.monotonic() - started, status,
                    outcome["exit_code"] if outcome is not None else None,
                )
                if outcome is None:
                    break
                trial["runs"].append({
                    "condition": condition, "directory": str(directory.relative_to(output)), **outcome,
                })
                issues = check_repositories(repos, revisions, after_condition=condition)
                trial["repository_issues"].extend(issues)
                for issue in issues:
                    logger.error("%s repository check failed for %s", label, issue["condition"])
                failed |= outcome["status"] != "successful" or bool(issues)
                cleanup_failed = "cleanup_error" in outcome
                checkpoint(manifest, experiment)
                if cleanup_failed:
                    logger.error("%s could not confirm process-group cleanup. Stopping the experiment.", label)
                    break
            if interrupted_by is not None or cleanup_failed:
                break

        attempted = {condition: [] for condition in repos}
        invalidated = []
        for trial in trials:
            for run in trial["runs"]:
                directory = output / run["directory"]
                attempted[run["condition"]].append(directory)
                if trial["repository_issues"]:
                    invalidated.append(directory)
        comparison = output / "comparison.json"
        checkpoint(comparison, compare_runs(**attempted, invalidated=invalidated))
        signum = interrupted_by
        experiment["interrupt_signal"] = signum
        if signum is not None:
            experiment["status"] = "interrupted"
        elif cleanup_failed:
            experiment["status"] = "aborted"
        else:
            experiment["status"] = "completed"
        checkpoint(manifest, experiment)
        exit_code = int(failed) if signum is None else 128 + signum
        if signum is not None:
            logger.warning("Experiment interrupted by %s. Comparison report: %s", signal.Signals(signum).name, comparison)
        elif cleanup_failed:
            logger.error("Experiment aborted (exit code %d). Comparison report: %s", exit_code, comparison)
        else:
            logger.info("Experiment completed (exit code %d). Comparison report: %s", exit_code, comparison)
        return exit_code
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="baseline Git working tree")
    parser.add_argument("--experimental", type=Path, required=True, help="experimental Git working tree")
    parser.add_argument("--prompt", type=Path, required=True, help="shared prompt file")
    parser.add_argument("--output-dir", type=Path, required=True, help="new experiment directory")
    parser.add_argument("--trials", type=int, required=True, help="number of paired trials")
    parser.add_argument("--model", required=True, help="Codex model")
    parser.add_argument("--reasoning-effort", required=True, help="model reasoning effort")
    parser.add_argument("--timeout", type=float, required=True, help="timeout per execution in seconds")
    args = parser.parse_args()
    try:
        return run_experiment(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
