# Head-to-head: first model request overhead

This page records a reproducible, zero-cost comparison of the **first model request** each harness sends for one short task. Both harnesses run in an identical fresh workspace against the same local OpenAI-compatible mock provider. The mock returns a fixed assistant message; no paid provider is contacted.

Status: **ok**. Generated 2026-12-10T17:37:26.157190+00:00.

For a multi-step suite that records task success, total tokens, request count, and wall time, see [HEAD_TO_HEAD_SUITE.md](HEAD_TO_HEAD_SUITE.md). In that suite, "success" means only that the harness executed the expected scripted tool call, surfaced the expected tool result or workspace change, and printed the expected final-answer marker. It is a harness/tool-loop fidelity check, **not** a measure of model quality, answer quality, general cost savings, or a win/loss ranking.

## Task and method

- Prompt: `Read README.md and reply with its first heading`
- Workspace: one file, `README.md`, identical bytes for both runs.
- Provider: loopback-only mock at `http://127.0.0.1:51768`; both harnesses use model id `mock`.
- Fixed assistant reply: `# Head-to-Head Benchmark Fixture`.
- Selection: the first chat-completions request that carries tools and the task prompt. Auxiliary calls (for example, session-title or memory-extraction requests) are ignored and listed separately.
- Token basis: `tiktoken:cl100k_base` via `machina.core.assembler.get_token_count`; this is a shared proxy, not a native tokenizer for either provider.

### Environment

| Field | Value |
| --- | --- |
| Platform | macOS-26.5.1-arm64-arm-64bit-Mach-O |
| Python | 3.14.5 |
| Machina | 2.5.1 (git `v2.5.1-213-g9442c5fc`) |
| OpenCode | opencode v2.4.2 |
| OpenCode binary | `/Users/shadow/.opencode/bin/opencode` |
| Isolated database | throwaway |

## Result

| Harness | Input tokens | System | Tools | Messages | Envelope | Tools advertised | Request bytes | Status |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Machina | 2,101 | 1,137 | 857 | 28 | 79 | 9 | 9,780 | measured |
| OpenCode | 6,361 | 3,164 | 2,815 | 9 | 373 | 12 | 27,062 | measured |

`System`, `Tools`, and `Messages` are independently tokenized slices; `Envelope` is the residual (role keys, JSON punctuation, model id, stream flags, and escaping). They sum to the input total when `Envelope` is non-negative.

### Difference (descriptive only)

- Machina's first request is **4,260 tokens smaller** than OpenCode's (0.33×).
- Tool count difference: -3; tools-text difference: -1,958 tokens; system-prompt difference: -2,027 tokens.

This is an input-size measurement, not a ranking. A larger first request is not necessarily worse: it may carry more instructions or tools.

## Request shape

| Harness | Stream | Model sent | Messages | System msgs | Tools | Selected sequence | Selection |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| Machina | yes | `mock` | 3 | 2 | 9 | 1 | first chat request carrying tools and the task prompt |
| OpenCode | yes | `mock` | 2 | 1 | 12 | 3 | first chat request carrying tools and the task prompt |

Tool names in the selected request:

- **Machina** (9): `search_files`, `read_file`, `write_file`, `list_files`, `ask_user`, `computer`, `terminal_job`, `terminal`, `tool_load`
- **OpenCode** (12): `edit`, `glob`, `grep`, `question`, `read`, `shell`, `skill`, `subagent`, `webfetch`, `websearch`, `write`, `execute`

## Observed requests

Harnesses may make more than one model request. The table shows every chat request observed during the run; only the selected one is measured. Sequence numbers are global to the shared mock log across both harnesses.

| Harness | Sequence | Stream | Model | Messages | Tools | Prompt present | Input tokens | Selected |
| --- | ---: | --- | --- | ---: | ---: | --- | ---: | --- |
| Machina | 1 | yes | `mock` | 3 | 9 | yes | 2,101 | yes |
| Machina | 2 | no | `mock` | 2 | 0 | yes | 373 | no |
| OpenCode | 3 | yes | `mock` | 2 | 12 | yes | 6,361 | yes |

## What is and is not comparable

Comparable:

- The task prompt, workspace bytes, working directory, model id, mock response, and tokenizer are identical across the two runs.
- Both numbers describe the first model request in a fresh process with no prior conversation, prompt cache, or tool result.
- The request bodies are captured before the response, so the numbers are the actual model-facing payloads, not estimates from harness output.

Not comparable (and not claimed):

- Model quality, answer correctness, task success, tool-call accuracy, latency, throughput, cost, or conversation quality.
- The multi-step suite's success column as evidence of model quality. It is a harness/tool-loop fidelity check against a scripted mock, not a model or product ranking.
- Later-turn behavior, compaction, retries, cache hits, or tool-result tokens; only the first request is in scope.
- Native provider token accounting. `cl100k_base` is a stable shared proxy; a real provider may tokenize the same bytes differently.
- Different OpenCode or Machina versions, user configurations, installed skills/plugins/MCP servers, or a repository workspace with `AGENTS.md` or project instructions. Each of those changes the measured surface.
- Cross-machine absolutes: the harness versions and platform are recorded above; rerun on the target machine for a like-for-like number.

## Caveats

- The mock's fixed response means no tool executes and no second-step reasoning occurs. Machina may still issue an auxiliary memory-extraction request after the turn; it is deliberately excluded from the first-request figure and listed in the observed-request table.
- OpenCode loads built-in agent instructions, skills, and tool definitions from its installation. Machina loads its own system prompt, capability context, and default tool set. Those differences are the object of the measurement, not a controlled-constant violation.
- The database is a throwaway PostgreSQL database created for the run; it contains only the benchmark session. No developer database is read or modified.
- The random temp workspace path and runtime identifiers differ per run, so absolute counts can move by a few tokens; compare the two rows within one report rather than across reports.
- The benchmark fails closed: a missing harness, missing binary, missing database, or unobserved chat request leaves that row unmeasured and makes the command exit nonzero.

## Reproduce

```sh
cd <machina checkout>
P=/path/to/.venv/bin/python
PYTHONPATH=. $P tools/bench_head_to_head.py
```

Artifacts: `docs/platform/HEAD_TO_HEAD.json` (machine-readable) and `docs/platform/HEAD_TO_HEAD.md` (this page).
