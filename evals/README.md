# Analyze a Codex exec trace

Pass an existing JSONL file from one `codex exec --json` invocation. The
analyzer reads the file locally and prints one JSON summary to standard output.
It uses the Python 3.9+ standard library.
[Codex exec event schema](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs)

The analyzer supports single-turn traces. If it detects a second turn, even an
incomplete one, it prints an error to standard error and exits with status 1
without producing a JSON summary.

```sh
python3 evals/analyze_trace.py /path/to/trace.jsonl
```

- `thread_id` is `null` when the ID is missing. `turn_status` is `completed`
  or `failed` when the corresponding terminal event appears, and `incomplete`
  when neither appears.
- `tokens` preserves reported zeroes and uses `null` for missing or invalid
  counts. Uncached input is input minus cached input. The cache hit ratio is
  cached input divided by total input. Both calculations require consistent
  input counts, and the ratio also requires positive total input.
- Item counts cover all observed lifecycle phases and count each ID once.
  Items without an ID or type are skipped. `other_item_counts` includes types
  such as `mcp_tool_call`, `file_change`, and `reasoning`.
- A command counts as failed when its status is `failed` or its exit code is
  nonzero. `nonzero_command_exit_count` counts distinct commands whose last
  recorded integer exit code is nonzero. `unknown_command_outcome_count` tracks
  commands without an exit code or terminal status. `repeated_commands` maps
  exact command strings to their counts across distinct items when they occur
  more than once.
- `malformed_line_count` counts skipped lines containing invalid JSON, invalid
  UTF-8, or a JSON value other than an object. Blank lines and unknown event
  types are ignored.

## Run an evaluation

Use Python 3.9 or later on a POSIX host with `waitid` and `/bin/ps`. Put Git
and Codex on `PATH`. The runner starts a fresh, non-interactive Codex session
in the Git working tree with a read-only sandbox and approvals disabled. The
CLI arguments were checked against Codex 0.174.0.

```sh
python3 -B evals/run_eval.py \
  --repo . \
  --prompt /path/to/prompt.txt \
  --output-dir /path/to/results/run-001 \
  --model MODEL \
  --reasoning-effort high \
  --timeout 120
```

Choose a new output directory outside the evaluated repository for every run
so the artifacts leave its working tree state unchanged. The runner rejects
existing directories and records the Git state before creating the artifacts.

| Artifact | Contents |
| --- | --- |
| `prompt.txt` | Exact copy of the prompt sent to Codex |
| `trace.jsonl` | Codex stdout, including any partial trace |
| `stderr.txt` | Codex diagnostics |
| `final_answer.txt` | The final answer when Codex writes one |
| `metadata.json` | Git revision and porcelain working tree status, Codex version, requested settings, monotonic duration in seconds, process exit code, timeout flag, interruption signal, and any launch, execution, or cleanup error |
| `summary.json` | Trace analyzer output, or an error if the trace cannot be summarized |

The execution timeout is in seconds. After every launched execution, including
a normal leader exit, the runner performs bounded cleanup of the Codex process
group before reading the trace. Cleanup can add up to two seconds. If cleanup
fails, the runner records `cleanup_error` and skips trace analysis because the
artifacts may still be changing. Descendants that leave the group are outside
the runner's cleanup mechanism. Exit status `0` requires successful cleanup,
a zero Codex exit, a completed turn, and a nonempty `final_answer.txt`. A
timeout returns `124`, Ctrl+C returns `130`, and SIGTERM returns `143`. The
runner otherwise propagates a nonzero
Codex exit status or returns `1` for a runner error, a trace without a
completed turn, or a missing or empty answer. Available artifacts stay in the
output directory.

## Compare saved runs

Pass one or more run directories per condition. Paths are resolved before
comparison. Two paths to the same directory in one condition are an error.
The comparison uses the Python 3.9+ standard library and prints a JSON report
to standard output.

```sh
python3 evals/compare_runs.py \
  --baseline /path/to/baseline/run-001 /path/to/baseline/run-002 \
  --experimental /path/to/experimental/run-001 /path/to/experimental/run-002
```

The standalone `compare_runs.py` CLI evaluates individual run artifacts without
experiment-level invalidation context. Rebuilding a paired comparison from run
directories can incorrectly count Git-invalidated runs as successful and include
their performance samples. For paired experiments, use the authoritative
`comparison.json` written by `run_experiment.py`.

- Per-run `status` and `execution_counts` describe process execution. Execution
  success requires a zero process exit and no recorded timeout, interruption,
  launch, execution, or cleanup error. A recorded timeout takes precedence.
  If the metadata cannot establish the process outcome, its status is
  `unknown`.
- Per-run `evaluation_status` and `counts` describe the evaluation outcome.
  A successful evaluation requires successful execution, a completed turn, and
  a nonempty final answer. After a successful execution, a failed turn counts
  as failed. An incomplete turn or a completed turn with an empty answer counts
  as incomplete. Missing or invalid evidence needed to establish the outcome,
  such as an absent summary or final answer, leaves the outcome unknown.
  `turn_status` and `artifact_issues` give the details.
- The headline completion rate, `rates.success`, divides successful evaluations
  by all attempted runs for the condition. Pass every attempted run directory
  to the comparison, including expected paths for attempts that left no files.
  `rate_denominator` is the attempted count. Failure, incomplete, timeout, and
  unknown each have their own count and rate. `rates.unsuccessful` combines
  those four outcomes. Rates are `null` only when there were zero attempts.
  Saved reports from earlier harness versions may use the old denominator.
- Successful evaluations contribute available duration in seconds, input, cached
  input, uncached input, and output tokens, shell command count, and nonzero
  command exit count. The comparison reads command metrics from `summary.json`.
  Older summaries without `nonzero_command_exit_count` leave that metric
  unavailable. If needed, run `analyze_trace.py` on the saved trace to produce
  an updated summary.
- Each metric reports its observation count, mean, median, sample standard
  deviation (`sample_stdev`), minimum, and maximum. Missing or invalid values
  are excluded independently for each metric and do not change the evaluation
  outcome. An empty sample has `null` for all statistics, and a single
  observation has `null` for `sample_stdev`.
  Cached and uncached input counts must each fit within total input when it is
  available. When all three counts are available, uncached input must equal
  total input minus cached input. Inconsistent cache metrics are flagged and
  excluded.
- `differences` reports absolute change as experimental minus baseline, in the
  original units, and percentage change relative to the baseline. An unavailable
  statistic yields `null` for both changes. A zero baseline yields `null` for
  percentage change. Absolute changes in rates are fractions.
- `configuration_mismatches` lists distinct recorded settings for each field
  with multiple values across or within conditions. Per-run diagnostics flag
  missing or invalid settings, dirty working trees, artifact problems, and
  missing or invalid metrics, including for unsuccessful runs. A `null` dirty
  flag means the working tree status is unavailable.

## Run a paired experiment

Use the same Python, Git, and Codex prerequisites as for a single evaluation.
Both Git working trees must be clean and have a commit. Choose a new output
directory outside both working trees. Follow the controlled checkout procedure
below for scored single runs and paired experiments.

```sh
python3 evals/run_experiment.py \
  --baseline /path/to/baseline \
  --experimental /path/to/experimental \
  --prompt /path/to/prompt.txt \
  --output-dir /path/to/results/experiment-001 \
  --trials 4 \
  --model MODEL \
  --reasoning-effort high \
  --timeout 120
```

`--trials` counts pairs. The first pair runs baseline then experimental
(AB), the second runs experimental then baseline (BA), and the order
continues alternating. Only one evaluation runs at a time. Every execution
gets the same saved prompt bytes, model, reasoning effort, and per-execution
timeout. The runner records both Git revisions and checks the applicable
revision and working tree again before each execution. After each attempt it
checks both repositories. A dirty tree, changed revision, or failed Git check
invalidates the whole pair, preserves its artifacts, and causes a nonzero
experiment exit.

| Artifact | Contents |
| --- | --- |
| `prompt.txt` | The shared prompt snapshot |
| `trial-000001/baseline/` and `trial-000001/experimental/` | Standard single-run artifacts for each condition, under a numbered directory per pair |
| `experiment.json` | Configuration, Git revisions, planned pair order, attempted runs, and per-pair `repository_issues` with observed Git state or check errors |
| `comparison.json` | The authoritative paired comparison for all attempts, including partial runs and attempts that left no artifacts. Attempts in Git-invalidated pairs are marked `repository_invalidated`, count as unknown evaluation outcomes, and contribute no performance samples. Their process outcomes remain visible. |
| `experiment.log` | Timestamped operational log with severity levels, also streamed to stderr |

The operational log records the configuration, total scheduled runs, and each
run's condition, progress, elapsed time, and outcome. It emits a heartbeat every
30 seconds while a run is active and records the comparison report path when
the report is written. Prompt contents, raw Codex output, and credentials stay
out of the operational log.

Failures and timeouts retain available artifacts and the runner continues
with the next scheduled execution without retrying. A cleanup failure stops
dispatch and leaves the manifest status `aborted` unless the experiment was
interrupted. Ctrl+C or SIGTERM stops the active evaluation, saves available
results, and compares the attempts made so far. Planned pairs remain listed in
the manifest with only the runs
that were attempted. The manifest status is `completed` once the full schedule
has run, even if individual evaluations failed. An attempt that leaves no
execution metadata can have an unknown outcome in the comparison. The runner
exits `0` if all evaluations succeed, `1` for an unsuccessful evaluation or a
runner error, `130` for Ctrl+C, or `143` for SIGTERM. Use a fresh directory for
another experiment.

## Prepare controlled checkouts for scored experiments

Keep case prompts under `evals/cases/`. Keep reference answers and rubrics in
evaluator-only storage outside the application repository and the execution
environment. For `review-consistency`, the evaluator copies live in the
separate local `bookclub-evaluator-private/review-consistency/` directory. Keep
that directory on the evaluator side when setting up an experiment. Score saved
answers there after the run.

Removing tracked files leaves their Git objects accessible through any
available history, refs, reflogs, or shared object stores that retain them.
Commit `77cb7ff` added both evaluator files and remains reachable from the local
and remote-tracking `chore/agent-evaluation` refs at the time of verification.
An ordinary Git worktree shares its repository's object database, so an older
checkout can still expose material added to another ref. The Codex read-only
sandbox restricts writes. It can still permit reads of Git metadata, sibling
directories, home-directory files, and other paths available to the process.
The runner's sandbox flags and Git checks provide no strict read isolation.

For each scored experiment:

1. On the evaluator side, pin the source revisions and inspect the tracked
   inputs. Stage each condition from a vetted tree in a fresh disposable
   execution environment with the same input policy. Use an independent Git
   checkout containing only vetted objects, or stage the approved tracked
   files into a fresh repository with a local snapshot commit. Record the
   original revision and the resulting tree and commit IDs. Check that the
   staged tree matches the intended inputs, including any export rules,
   submodule contents, and symlink targets. Keep the original repository,
   shared object stores, history with evaluator material, and other mounts
   containing evaluator data outside the execution environment. Check that
   `git rev-parse --git-common-dir` resolves to the intended Git directory
   and that the repository uses its own object store.
2. Use a disposable OS account, container, or VM with read access restricted
   to the approved inputs, harness, tools, and dedicated runtime credentials.
   Keep evaluator storage, prior results, personal configuration, and
   unrelated credentials outside that boundary. Start with a controlled
   environment and configuration rather than inheriting the evaluator's
   shell environment or home directory. Verify the intended read boundary
   from the execution context before handing off the prompt.
3. Check that each checkout is at the recorded revision and that it has no
   tracked modifications, untracked files, or ignored files. Repeat these
   checks after execution before scoring. The ordinary runner status check
   omits ignored files such as `.env`, local tool settings, and caches. A
   clean status alone misses those differences and possible credentials.
   Inspect status privately without printing entries or opening file
   contents. This command prints only whether Git found any entries:

   ```sh
   python3 -B - <<'PY'
   import subprocess

   status = subprocess.check_output([
       "git", "--no-optional-locks", "status", "--porcelain=v1", "-z",
       "--ignored", "--untracked-files=all", "--ignore-submodules=none",
   ])
   if status:
       raise SystemExit("Checkout contains changes, untracked files, or ignored files.")
   PY
   ```

   Run the check in each checkout and any initialized submodule. If it fails,
   discard the disposable environment and stage a fresh one. The harness
   leaves ignored files and user configuration untouched.
4. Supply only the approved prompt and keep run outputs outside the Git
   checkouts. Use fresh disposable inputs and output paths for each
   experiment. Transfer the saved artifacts to the evaluator for scoring.

The saved prior experiment revisions had neither evaluator file in their
commit trees. The artifact metadata records checkout revisions but cannot
establish which other paths or Git objects were readable during execution.
See the [experiment plan](../docs/plans/codex-evaluation-experiment.md) for the
verified revisions.

## Tests

Run the tests from the repository root.

```sh
python3 -B -m unittest discover -s evals/tests -v
```
