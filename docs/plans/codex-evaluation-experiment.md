# Codex evaluation experiment runner

## Status and handoff

The original paired runner and post-run Git verification passed 29 tests.
The final pre-merge review follow-up covers evaluator isolation, process
lifecycle, completion rates, and controlled inputs. The synthetic suite is
complete with 34 passing tests. No commits were made. The change has no
migration or deployment steps.

## Objective, context, and scope

Add a standard-library runner, focused tests, and usage documentation in
`evals/`. Run matched baseline and experimental evaluations through the
existing harness and aggregate the attempted runs with the existing comparison.
Keep application code, CI, infrastructure, and the comparison unchanged.
Allow a single-run cleanup fix needed to preserve timeout artifacts. Use fake
executables or mocks for validation and make no commits.

The final review follow-up also updates the comparison denominator, removes
the working copies of evaluator-only materials after preserving them
externally, and documents scored experiment preflight. The single-run
[execution plan](codex-evaluation-runner.md) tracks process cleanup.

## Milestones and acceptance criteria

- [x] Verify the harness accepts explicit shared settings, can preserve
  interrupted Codex artifacts, and can compare partial and empty inputs.
- [x] Reject dirty trees and unsafe output paths, record the Git revisions,
  and run sequential pairs in alternating AB and BA order with one prompt copy.
- [x] Preserve outcomes on failure, timeout, and interruption, and compare only
  attempted runs. Reject an existing experiment directory.
- [x] Document the interface, run all evaluation tests, and inspect the diff.
- [x] Recheck both Git working trees after each execution, record invalid
  state, and exclude affected pairs from the comparison. Verify the behavior
  with bounded fake-executable tests and rerun the full evaluation suite.
- [x] Preserve evaluator-only files outside the repository and verify
  prior experiment revisions from saved artifacts.
- [x] Document a disposable checkout procedure for scored experiments,
  including ignored files, Git history, and filesystem read access.
- [x] Verify all attempted runs contribute to the headline completion
  rate and cleanup failure stops further dispatch while preserving evidence.

## Discoveries and decisions

- 2026-12-10. The single-run CLI owns Codex process-group cleanup. The
  experiment can forward interruption to the active runner and wait for its
  artifacts. The comparison function accepts empty lists and missing artifacts.
- 2026-12-10. The timeout test found that macOS can return `EPERM` when the
  harness sends `SIGKILL` after the target has already exited on `SIGTERM`.
  The focused test also failed outside the sandbox. The initial fix checked
  the leader. The final review follow-up verifies the state of the whole
  group because a child can outlive the leader.
- Follow-up. Check both repositories after each run of a pair so that a change
  to either repository invalidates the pair. Keep the individual execution
  outcomes and artifacts in the experiment record.
- 2026-12-10. The headline rate uses all attempted runs, including attempts
  with no artifacts. Git-invalidated pairs contribute unknown evaluation
  outcomes and retain their process outcomes and artifacts. They contribute
  no performance samples. Unattempted runs have no effect on the rate.
- 2026-12-10. The evaluator copy is in the private sibling directory
  `bookclub-evaluator-private/review-consistency/` with owner-only permissions.
  Both files were verified byte for byte before removing their working copies.
  Commit `77cb7ff` remains reachable from the local and remote-tracking
  `chore/agent-evaluation` refs. The working-tree removal leaves that history
  intact. Store the private copies outside the scored execution environment.

## Safety and recovery

Create the experiment directory exclusively outside both worktrees. Write the
manifest atomically after each attempt. When interrupted, stop dispatching
evaluations and compare the available attempts. Keep partial data in place and
use a fresh output directory for a later invocation. Validation uses temporary
directories and fake Codex, with no live service calls.

For scored runs, stage disposable checkouts in a restricted read environment
and check for ignored files before and after execution. The normal Git status
check omits ignored files and shows only the selected checkout's status.
Worktrees share Git objects, and read-only sandboxing can permit filesystem
reads outside the checkout. Follow the [controlled checkout procedure](../../evals/README.md#prepare-controlled-checkouts-for-scored-experiments).

## Validation and evidence

- From the repository root, `python3 -B -m unittest discover -s evals/tests -v`
  passed all 29 tests with Python 3.13.3. The tests cover AB/BA order, prompt
  snapshotting, shared configuration, revision drift, dirty trees, output
  containment and overwrite prevention, timeouts, and interruption. Regression
  checks confirm that a post-run change to either repository excludes both
  runs of the affected pair and preserves the artifacts.
- `python3 -B evals/run_experiment.py --help` displayed the documented
  arguments. `git diff --check` and no-index whitespace checks for new files
  reported no whitespace errors. `git status --short --untracked-files=all`
  confirmed the diff is limited to the evaluation harness and this plan.
- The tests use fake executables. Real Codex execution and application checks
  were outside the validation scope.
- The saved manifests and per-run metadata in `bookclub-eval-results` agreed
  on these revisions. The paired experiments recorded three attempts per
  condition. The commit-tree audit used
  `git cat-file -e "$revision:evals/cases/review-consistency/reference.md"`
  and the same command for `rubric.md`. Both paths were absent at every
  revision. `git merge-base --is-ancestor 77cb7ff "$revision"` returned 1
  for each prior revision and 0 for the current HEAD.

  | Saved run or condition | Revision |
  | --- | --- |
  | `run-001` | `d198fa904de5172b8075db45532caa4eaddcb37e` |
  | `targeted-discovery-001` baseline | `fced0d199a52a754a68b13c33dfd8d4d225740f8` |
  | `targeted-discovery-001` experimental and `script-backed-discovery-001` baseline | `dea847a6aac2e347ccd80533b691ad4f0922a8b7` |
  | `script-backed-discovery-001` experimental | `d5a9aaccabd373871ba8e0d3f588069299fb2a1e` |

  The audit verifies commit contents and ancestry. The saved metadata cannot
  establish which other paths or Git objects were readable during those runs.
- For the final review follow-up, `python3 -B -m unittest discover -s evals/tests -v`
  passed all 34 tests from the repository root with Python 3.13.3. The rerun
  used approved local process inspection after the workspace sandbox blocked
  `/bin/ps`. `git diff --check` passed. A disposable Git repository with
  synthetic data verified that the documented status command detects ignored
  files that the ordinary status command omits. No real trials ran.
- For the reporting documentation follow-up, `python3 -B -m unittest discover -s evals/tests -v`
  passed all 34 tests from the repository root with local process inspection
  enabled. The first run hit a sandbox restriction on `/bin/ps`.
  `git diff --check` passed.

## Independent review and remediation

Local source review checked process ownership and path validation against the
existing harness. The CLI tests verified that partial artifacts survive a
timeout or interrupt, that an interrupted process releases its lock, and that
the comparison excludes unattempted runs. The timeout cleanup fix was
verified by rerunning the full suite.

The final review regressions cover all five evaluation outcome rates,
Git-invalidated attempts, and a cleanup error that aborts further dispatch.
The previous revision audit and disposable status check verify the
documented scope of the input controls. A live isolation claim would need
verification in the execution environment selected for each future scored run.

The standalone `compare_runs.py` CLI evaluates individual run artifacts without
experiment-level invalidation context. Rebuilding a paired comparison from run
directories can incorrectly count Git-invalidated runs as successful and include
their performance samples. The `comparison.json` written by `run_experiment.py`
is authoritative for paired experiments. The reporting finding was resolved
through documentation.
[Evaluation README](../../evals/README.md#compare-saved-runs)
