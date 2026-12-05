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
  nonzero. `unknown_command_outcome_count` tracks commands without an exit
  code or terminal status. `repeated_commands` maps exact command strings to
  their counts across distinct items when they occur more than once.
- `malformed_line_count` counts skipped lines containing invalid JSON, invalid
  UTF-8, or a JSON value other than an object. Blank lines and unknown event
  types are ignored.

## Run an evaluation

Use Python 3.9 or later on a POSIX host with Git and Codex on `PATH`. The
runner starts a fresh, non-interactive Codex session in the Git working tree
with a read-only sandbox and approvals disabled. The CLI arguments were
checked against Codex 0.174.0.

```sh
python3 evals/run_eval.py \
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
| `metadata.json` | Git revision and porcelain working tree status, Codex version, requested settings, monotonic duration in seconds, process exit code, timeout flag, and any interruption or launch error |
| `summary.json` | Trace analyzer output, or an error if the trace cannot be summarized |

The timeout is in seconds and covers the Codex execution. On timeout, Ctrl+C,
or SIGTERM, the runner stops the Codex process group and saves the available
results. Exit status `0` requires a successful Codex exit, a completed turn,
and a nonempty `final_answer.txt`. A timeout returns `124`, Ctrl+C returns
`130`, and SIGTERM returns `143`. The runner otherwise propagates a nonzero
Codex exit status or returns `1` for a runner error, a trace without a
completed turn, or a missing or empty answer. Available artifacts stay in the
output directory.

## Tests

Run the tests from the repository root.

```sh
python3 -B -m unittest discover -s evals/tests -v
```
