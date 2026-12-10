"""Compare saved baseline and experimental Codex evaluation runs."""

import argparse
import json
import math
import statistics
from pathlib import Path

CONFIG_FIELDS = ("model", "reasoning_effort", "codex_version", "timeout_seconds", "sandbox")
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "uncached_input_tokens", "output_tokens")
METRICS = ("duration_seconds", *TOKEN_FIELDS, "shell_command_count", "nonzero_command_exit_count")
STATISTICS = ("mean", "median", "sample_stdev", "min", "max")
INVALID = object()


def read_object(path, issues):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        issues[path.name] = "missing"
    except OSError:
        issues[path.name] = "unreadable"
    except (ValueError, RecursionError):
        issues[path.name] = "invalid"
    else:
        if isinstance(data, dict):
            return data
        issues[path.name] = "invalid"
    return {}


def file_size(path, issues):
    try:
        if path.is_file():
            return path.stat().st_size
        issues[path.name] = "invalid" if path.exists() else "missing"
    except OSError:
        issues[path.name] = "unreadable"
    return None


def execution_status(metadata):
    timed_out = metadata.get("timed_out")
    exit_code = metadata.get("exit_code")
    if timed_out is True:
        return "timed_out"
    if any(metadata.get(field) is not None for field in (
        "interrupt_signal", "launch_error", "execution_error", "cleanup_error",
    )):
        return "failed"
    if type(exit_code) is int and exit_code != 0:
        return "failed"
    if type(exit_code) is int and timed_out is False:
        return "successful"
    return "unknown"


def evaluation_status(process_status, turn_status, answer_size):
    if process_status != "successful":
        return process_status
    if turn_status in ("failed", "incomplete"):
        return turn_status
    if turn_status != "completed" or answer_size is None:
        return "unknown"
    return "successful" if answer_size else "incomplete"


def nonnegative_number(value):
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def read_metrics(metadata, summary):
    tokens = summary.get("tokens")
    if tokens is not None and not isinstance(tokens, dict):
        tokens = dict.fromkeys(TOKEN_FIELDS, INVALID)
    tokens = tokens or {}
    raw_metrics = {
        "duration_seconds": metadata.get("duration_seconds"),
        **{field: tokens.get(field) for field in TOKEN_FIELDS},
        "shell_command_count": summary.get("shell_command_count"),
        "nonzero_command_exit_count": summary.get("nonzero_command_exit_count"),
    }
    metrics = {}
    metric_issues = {}
    for field, value in raw_metrics.items():
        if value is None:
            metric_issues[field] = "missing"
        elif (not nonnegative_number(value)
              or (field != "duration_seconds" and type(value) is not int)):
            metric_issues[field] = "invalid"
        else:
            metrics[field] = value

    total = metrics.get("input_tokens")
    cached = metrics.get("cached_input_tokens")
    uncached = metrics.get("uncached_input_tokens")
    if total is not None:
        if cached is not None and cached > total:
            del metrics["cached_input_tokens"]
            metric_issues["cached_input_tokens"] = "inconsistent"
        if uncached is not None and (uncached > total or cached is not None and cached + uncached != total):
            del metrics["uncached_input_tokens"]
            metric_issues["uncached_input_tokens"] = "inconsistent"
    return metrics, metric_issues


def read_run(directory):
    artifacts = {}
    metadata = read_object(directory / "metadata.json", artifacts)
    summary = read_object(directory / "summary.json", artifacts)
    turn_status = summary.get("turn_status")
    if "error" in summary:
        artifacts["summary.json"] = "analysis_error"
        summary = {}
    elif "summary.json" not in artifacts and turn_status not in ("completed", "failed", "incomplete"):
        artifacts["summary.json"] = "invalid"
    if "summary.json" in artifacts:
        turn_status = None

    for name in ("prompt.txt", "stderr.txt"):
        file_size(directory / name, artifacts)
    if file_size(directory / "trace.jsonl", artifacts) == 0 and turn_status == "completed":
        artifacts["trace.jsonl"] = "empty"
    answer_size = file_size(directory / "final_answer.txt", artifacts)
    if answer_size == 0:
        artifacts["final_answer.txt"] = "empty"

    metrics, metric_issues = read_metrics(metadata, summary)
    configuration = {}
    configuration_issues = {}
    for field in CONFIG_FIELDS:
        value = metadata.get(field)
        if field == "timeout_seconds":
            valid = nonnegative_number(value) and value > 0
        else:
            valid = isinstance(value, str) and bool(value.strip())
        if valid:
            configuration[field] = value
        else:
            configuration_issues[field] = "missing" if value is None else "invalid"

    git_status = metadata.get("git_status")
    process_status = execution_status(metadata)
    report = {
        "directory": str(directory),
        "status": process_status,
        "evaluation_status": evaluation_status(process_status, turn_status, answer_size),
        "turn_status": turn_status,
        "dirty_working_tree": bool(git_status) if isinstance(git_status, str) else None,
        "artifact_issues": artifacts,
        "metric_issues": metric_issues,
        "configuration_issues": configuration_issues,
    }
    return report, metrics, configuration


def summarize(values):
    count = len(values)
    if not count:
        return {"observations": count, **dict.fromkeys(STATISTICS)}
    values = sorted(values)
    middle = count // 2
    median = values[middle] if count % 2 else statistics.mean(values[middle - 1:middle + 1])
    return {
        "observations": count,
        "mean": statistics.mean(values),
        "median": median,
        "sample_stdev": statistics.stdev(values) if count >= 2 else None,
        "min": values[0],
        "max": values[-1],
    }


def summarize_condition(directories, invalidated):
    runs = []
    execution_counts = {"total": len(directories), "successful": 0, "failed": 0, "timed_out": 0, "unknown": 0}
    counts = {**execution_counts, "incomplete": 0}
    samples = {field: [] for field in METRICS}
    settings = {field: set() for field in CONFIG_FIELDS}
    for directory in directories:
        report, metrics, configuration = read_run(directory)
        if directory in invalidated:
            report["repository_invalidated"] = True
            report["evaluation_status"] = "unknown"
        runs.append(report)
        execution_counts[report["status"]] += 1
        outcome = report["evaluation_status"]
        counts[outcome] += 1
        if directory not in invalidated:
            for field, value in configuration.items():
                settings[field].add(value)
        if outcome == "successful":
            for field, value in metrics.items():
                samples[field].append(value)

    total = counts["total"]
    return {
        "counts": counts,
        "execution_counts": execution_counts,
        "rate_denominator": total,
        "rates": {
            "success": counts["successful"] / total if total else None,
            "failure": counts["failed"] / total if total else None,
            "incomplete": counts["incomplete"] / total if total else None,
            "timeout": counts["timed_out"] / total if total else None,
            "unknown": counts["unknown"] / total if total else None,
            "unsuccessful": (total - counts["successful"]) / total if total else None,
        },
        "statistics": {field: summarize(values) for field, values in samples.items()},
        "configuration": {field: sorted(values) for field, values in settings.items()},
        "runs": runs,
    }


def differences(baseline, experimental):
    if baseline is None or experimental is None:
        return {"absolute": None, "percentage": None}
    absolute = experimental - baseline
    percentage = (absolute / baseline) * 100 if baseline else None
    return {
        "absolute": absolute,
        "percentage": percentage if percentage is None or math.isfinite(percentage) else None,
    }


def unique_directories(directories, condition):
    resolved = set()
    for directory in sorted(map(Path, directories)):
        path = directory.resolve()
        if path in resolved:
            raise ValueError(f"Duplicate run directory in {condition}: {path}")
        resolved.add(path)
    return sorted(resolved)


def compare_runs(baseline, experimental, *, invalidated=()):
    baseline_paths = unique_directories(baseline, "baseline")
    experimental_paths = unique_directories(experimental, "experimental")
    invalidated = {Path(directory).resolve() for directory in invalidated}
    baseline = summarize_condition(baseline_paths, invalidated)
    experimental = summarize_condition(experimental_paths, invalidated)
    baseline_settings = baseline["configuration"]
    experimental_settings = experimental["configuration"]
    deltas = {
        section: {field: differences(value, experimental[section][field])
                  for field, value in baseline[section].items()}
        for section in ("counts", "execution_counts", "rates")
    }
    deltas["statistics"] = {
        field: {stat: differences(baseline["statistics"][field][stat],
                                  experimental["statistics"][field][stat])
                for stat in STATISTICS}
        for field in METRICS
    }
    return {
        "baseline": baseline,
        "experimental": experimental,
        "differences": deltas,
        "configuration_mismatches": {
            field: {"baseline": baseline_settings[field], "experimental": experimental_settings[field]}
            for field in CONFIG_FIELDS
            if len(set(baseline_settings[field] + experimental_settings[field])) > 1
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", nargs="+", required=True, metavar="RUN_DIR")
    parser.add_argument("--experimental", nargs="+", required=True, metavar="RUN_DIR")
    args = parser.parse_args()
    try:
        report = compare_runs(args.baseline, args.experimental)
    except (ValueError, OSError, RuntimeError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
