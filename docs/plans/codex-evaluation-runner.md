# Codex evaluation runner

## Status and handoff

The user approved the plan. Implementation, documentation, and local
validation are complete. The installed npm package reports Codex 0.174.0.
No real Codex processes were launched during implementation or validation.

## Objective, context, and scope

Add a standard-library runner and unit tests under `evals/`. Document the CLI
and artifacts in the existing README. Use the existing analyzer for the
single-turn JSONL summary. Keep application code, CI, infrastructure, and the
analyzer outside the change.

## Milestones and acceptance criteria

- [x] Confirm the installed version and verify CLI argument placement against
  its versioned source without invoking the installed executable.
- [x] Add a runner that starts a fresh read-only execution with approvals
  disabled. Record the execution settings, Git state, Codex version, elapsed
  time, exit code, and timeout state.
- [x] Stream output to a new, exclusively created run directory. Save a
  summary and retain artifacts after a process error, timeout, or interruption.
- [x] Exercise argument construction, artifact retention, overwrite prevention,
  and POSIX process-group cleanup with local tests.
- [x] Document invocation, artifacts, and exit behavior.

## Discoveries and decisions

- 2026-10-18. Read the local npm package manifest to identify version 0.174.0.
  Use source for that release to check flags and configuration overrides.
- 2026-10-18. Use stdin for the prompt, Codex's last-message file for the final
  answer, and direct file redirection for trace and stderr. Accept an explicit,
  previously unused path for each run's artifacts.
- 2026-10-18. Use a POSIX process group to signal Codex and its children on
  timeout or interruption. The target environment is POSIX. Record elapsed
  execution time with the monotonic clock.

## Safety and recovery

The runner gathers Git metadata with `--no-optional-locks` and creates the
artifact directory exclusively to protect existing results. It configures
Codex with the read-only sandbox and approval policy `never`. Tests use fake
Git and Codex executables and temporary directories.

## Validation and evidence

- `command -v codex` located the npm executable. Reading its package manifest
  identified 0.174.0.
- The tagged CLI source confirms root-level `-c` overrides are forwarded to
  exec, and the exec parser accepts `--json`, `--model`, `--sandbox read-only`,
  `--ephemeral`, `--output-last-message`, and `-` for stdin.
  [Root CLI source](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/cli/src/main.rs)
  [Exec CLI source](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/cli.rs)
  [Shared options](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/utils/cli/src/shared_options.rs)
- From the repository root, `python3 -B -m unittest discover -s evals/tests -v`
  passed six analyzer tests at baseline and all 11 tests after implementation
  with Python 3.13.3. The runner tests verified argument and prompt handling,
  success and failure artifacts, overwrite prevention, and process-group
  cleanup on timeout and Ctrl+C. The initial runner test pass exposed an
  indentation error in the generated fake Codex script. Dedenting the header
  and body independently fixed the fixture.
- `python3 -B evals/run_eval.py --help` displayed the six required arguments.
- `git diff --check` passed. `git status --short --untracked-files=all`
  confirmed the change is limited to the runner, its tests, the evaluation
  README, and this plan. Application checks and live execution were outside
  the scope of validation.

## Independent review and remediation

Local review checked the process lifecycle and artifact contract against the
acceptance criteria. The process-group tests started a child that ignored
SIGTERM and verified that the child's file lock was released during cleanup.
