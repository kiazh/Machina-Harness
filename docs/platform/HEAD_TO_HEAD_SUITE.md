# Head-to-head suite: scripted tool-loop fidelity

This page records a reproducible, zero-cost multi-task comparison of Machina and OpenCode running identical tasks through real tool loops. Both harnesses use the same local OpenAI-compatible mock, the same task prompts, and equivalent fresh workspaces. The mock plays a deterministic scripted response sequence; no paid provider is contacted and no external network call is made.

Status: **ok**. Generated 2026-12-08T07:42:04.804495+00:00.

> **What "success" means here:** only that the harness executed the expected scripted tool call, sent the tool result back, produced the expected file or final-answer marker, and consumed the script exactly once. This is a harness/tool-loop fidelity check. It is **not** a measure of model quality, answer quality, general task ability, cost savings, or a win/loss ranking between products.

For the single-request overhead benchmark, see [HEAD_TO_HEAD.md](HEAD_TO_HEAD.md).

## Fixed tasks

| Task | Prompt | Script steps | Expected tool call | Expected result |
| --- | --- | ---: | --- | --- |
| `read_answer` — Read a file and answer | `Read README.md and reply with the release code exactly. (benchmark task: H2H-SUITE-READ-ANSWER)` | machina: 2, opencode: 2 | `read README.md` (`read_file`, `read`) | tool output, workspace bytes, final answer |
| `write_file` — Create a file | `Create BENCH_NOTES.txt containing exactly the line "loop-ok-341". Then reply with the word written. (benchmark task: H2H-SUITE-WRITE-FILE)` | machina: 2, opencode: 2 | `write BENCH_NOTES.txt` (`write_file`, `write`) | workspace bytes, final answer |
| `shell_answer` — Run a shell command and use its output | `Run the shell command "cat RUN_TOKEN.txt" and reply with its output exactly. (benchmark task: H2H-SUITE-SHELL-ANSWER)` | machina: 2, opencode: 2 | `run cat RUN_TOKEN.txt` (`terminal`, `shell`) | tool output, workspace bytes, final answer |

Each task starts in a fresh workspace with the same bytes for both harnesses. The script is one optional tool-call turn followed by one final-answer turn. Harness-specific tool names are used because the APIs differ (`read_file`/`read`, `write_file`/`write`, `terminal`/`shell`).

## Method

- Provider: loopback-only mock at `127.0.0.1 (ephemeral port per task)`; model id `mock`.
- Script selection: a step is served only to a tool-bearing request containing the task marker. Auxiliary calls (session titles, memory extraction) receive fallback text and are counted in totals but never consume a script step.
- Streaming: SSE when the harness requests it; a normal JSON completion otherwise. Both paths carry the same scripted tool calls.
- Approvals: Machina runs with `--mode full`; OpenCode runs with `--auto`. This keeps the scripted tool calls unblocked; the suite does not test approval behavior, and both are scripted to touch only the isolated task workspace.
- Success checks per harness/task: clean process exit, exact script consumption, expected tool call observed in history and served by the mock, expected tool result present, expected workspace bytes, and expected final-answer marker.
- Token basis: `tiktoken:cl100k_base` via `machina.core.assembler.get_token_count`; a shared proxy, not a native tokenizer for either provider.
- Isolation: fresh HOME, XDG directories, config, workspace, and mock per harness/task; throwaway PostgreSQL database per Machina task.
- Wall time: harness subprocess wall time only; database provisioning and schema initialization are excluded.

### Environment

| Field | Value |
| --- | --- |
| Platform | macOS-26.5.1-arm64-arm-64bit |
| Python | 3.12.13 |
| Machina | 2.5.1 (git `v2.5.1-122-g3ae53b6f`) |
| OpenCode | opencode v2.4.2 |
| OpenCode binary | `/Users/shadow/.opencode/bin/opencode` |
| Suite tasks | 3 |
| Database | throwaway PostgreSQL database per Machina task |
| Per-task timeout | 180.000 s |

## Per-task results

| Harness | Task | Status | Input tokens | Output tokens | Requests (script/aux) | Wall (s) | Failed checks |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| machina | `read_answer` | success | 11,277 | 18 | 3 (2/1) | 2.192 | all checks |
| machina | `write_file` | success | 9,320 | 26 | 3 (2/1) | 2.133 | all checks |
| machina | `shell_answer` | success | 11,190 | 24 | 3 (2/1) | 2.101 | all checks |
| opencode | `read_answer` | success | 12,888 | 13 | 2 (2/0) | 2.002 | all checks |
| opencode | `write_file` | success | 12,899 | 21 | 2 (2/0) | 1.866 | all checks |
| opencode | `shell_answer` | success | 12,878 | 20 | 2 (2/0) | 2.163 | all checks |

Request counts distinguish scripted tool-loop requests from auxiliary model calls. A success requires exactly one request per scripted step and zero exhausted steps; auxiliary requests are reported but allowed.

## Summary

| Harness | Tasks successful | Success rate | Input tokens | Output tokens | Requests | Script / auxiliary | Wall (s) | Mean task (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| machina | 3/3 | 100% | 31,787 | 68 | 9 | 6 / 3 | 6.426 | 2.142 |
| opencode | 3/3 | 100% | 38,665 | 54 | 6 | 6 / 0 | 6.031 | 2.010 |

## Difference (descriptive only)

Across 3 comparable task(s), Machina minus OpenCode: input tokens -6,878, output tokens 14, requests 3, wall time 0.395 s.

These are harness-overhead deltas under a fixed script. A positive number means Machina used or took more, not that either harness is better. The scripted success columns are fidelity checks, not a score.

## What is and is not comparable

Comparable:

- Task prompts, initial workspace bytes, model id, mock behavior, tokenizer, and platform are identical across the two harnesses.
- The scripts perform the same semantic steps in each harness; only the harness-specific tool names and argument conventions differ.
- Token counts come from the actual wire request bodies and the actual responses the mock served, not estimates from harness output.

Not comparable (and not claimed):

- Model quality, answer correctness beyond the expected marker, reasoning, planning, or general task success.
- Real-provider cost, latency, throughput, cache behavior, or native token accounting. `cl100k_base` is a shared proxy.
- Native tool quality. The suite checks that the harness can execute a scripted call and carry its result forward, not that a model chose the right call.
- Different harness versions, user configurations, installed skills/plugins/MCP servers, or repository instructions.
- Cross-machine absolutes. Rerun on the target machine for a like-for-like comparison.

## Caveats

- The mock is scripted, so no model reasoning, planning, or answer selection is measured. Success is harness/tool-loop fidelity only.
- Tool names and arguments are harness-specific even when task intent is identical (for example read_file/read and terminal/shell).
- Input tokens include harness system prompts, tool schemas, replayed history, tool results, and auxiliary requests such as titles or memory extraction. Auxiliary requests are counted but never consume a script step.
- Output tokens count the scripted assistant text and tool-call name/arguments served by the mock, not provider-native usage.
- Wall time is the harness subprocess only; database creation and schema initialization are excluded. It includes process startup and tool execution, varies with machine load, and is not a latency benchmark.
- Token counts use cl100k_base as a shared proxy, not either provider's native tokenizer.
- Harness versions, configuration, built-in instructions, and tool sets are part of the measured surface; compare rows within one report and rerun on the target machine.
- This is not a model-quality benchmark, a cost-savings claim, or a win/loss ranking.

## Reproduce

```sh
cd <machina checkout>
P=/path/to/.venv/bin/python
PYTHONPATH=. $P tools/bench_head_to_head_suite.py
```

The opt-in live test is gated behind `MACHINA_H2H_LIVE=1`:

```sh
MACHINA_H2H_LIVE=1 PYTHONPATH=. $P -m pytest tests/test_head_to_head_suite.py -q
```

Artifacts: `docs/platform/HEAD_TO_HEAD_SUITE.json` (machine-readable) and `docs/platform/HEAD_TO_HEAD_SUITE.md` (this page).
