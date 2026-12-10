# Codex evaluation experiment runner

## Status and handoff

Post-run Git verification and the experiment test deadline changes are
complete. All 29 evaluation tests passed. No processes or external work are
active. No commits were made. The change has no migration or deployment steps.

## Objective, context, and scope

Add a standard-library runner, focused tests, and usage documentation in
`evals/`. Run matched baseline and experimental evaluations through the
existing harness and aggregate the attempted runs with the existing comparison.
Keep application code, CI, infrastructure, and the comparison unchanged.
Allow a single-run cleanup fix needed to preserve timeout artifacts. Use fake
executables or mocks for validation and make no commits.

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

## Discoveries and decisions

- 2026-12-10. The single-run CLI owns Codex process-group cleanup. The
  experiment can forward interruption to the active runner and wait for its
  artifacts. The comparison function accepts empty lists and missing artifacts.
- 2026-12-10. The timeout test found that macOS can return `EPERM` when the
  harness sends `SIGKILL` after the target has already exited on `SIGTERM`.
  The focused test also failed outside the sandbox. The harness now checks
  whether the leader has exited after that error so it can save timeout
  metadata. It propagates the error if the leader is still running.
- Follow-up. Check both repositories after each run of a pair so that a change
  to either repository invalidates the pair. Keep the individual execution
  outcomes and artifacts in the experiment record.

## Safety and recovery

Create the experiment directory exclusively outside both worktrees. Write the
manifest atomically after each attempt. When interrupted, stop dispatching
evaluations and compare the available attempts. Keep partial data in place and
use a fresh output directory for a later invocation. Validation uses temporary
directories and fake Codex, with no live service calls.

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

## Independent review and remediation

Local source review checked process ownership and path validation against the
existing harness. The CLI tests verified that partial artifacts survive a
timeout or interrupt, that an interrupted process releases its lock, and that
the comparison excludes unattempted runs. The timeout cleanup fix was
verified by rerunning the full suite.
