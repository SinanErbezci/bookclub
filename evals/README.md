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

Run the tests from the repository root.

```sh
python3 -B -m unittest discover -s evals/tests -v
```
