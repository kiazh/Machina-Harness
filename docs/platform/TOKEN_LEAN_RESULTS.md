# Token-lean pass: measured results

This page records the measurements for the 2026-12-10 token-lean pass. It is
not a model-quality benchmark. It measures the text Machina sends, the local
CPU work that builds it, and the regression gates that keep the result from
drifting.

## Method

- Token basis: `tiktoken:cl100k_base` through
  `machina.core.assembler.get_token_count`.
- First request: `tools/bench_head_to_head.py` against the loopback mock
  provider, same workspace, same prompt, fresh process.
- Code-task request: the same benchmark with the prompt
  `Fix the failing test in src/app.py`.
- Local timings: warm-up followed by at least 7 runs, p50 reported.
- Baseline: commit `3d4e0523` (main before this branch). The code-task
  baseline is reconstructed from the same first-request composition plus the
  985-token SWE repair protocol; it was not a separate live capture.
- Environment: macOS arm64, Python 3.14.5, tiktoken 0.14.0.

## First request

Prompt: `Read README.md and reply with its first heading`.

| Surface | Baseline | After | Change |
|---|---:|---:|---:|
| System prompt | 2,467 | 1,087 | -55.9% |
| Tool schemas (9 tools) | 1,613 | 857 | -46.9% |
| Messages | 28 | 28 | 0% |
| Envelope | 118 | 79 | -33.1% |
| **Total input** | **4,226** | **2,051** | **-51.47%** |

The final capture is in [HEAD_TO_HEAD.json](HEAD_TO_HEAD.json). The same run
measured OpenCode at 6,343 input tokens with 12 tools.

## Code task

Prompt: `Fix the failing test in src/app.py`.

| Item | Baseline (reconstructed) | After |
|---|---:|---:|
| System prompt | ~3,450 | 1,374 |
| Tool schemas (7 visible) | ~1,613 | 496 |
| Messages | 28 | 26 |
| Envelope | ~118 | 98 |
| **Total input** | **~5,211** | **1,994** |

The code task now pays for one 162-token bug-fix checklist instead of a
985-token SWE protocol and a separate skill workflow.

## What moved

| Surface | Before | After | Saved |
|---|---:|---:|---:|
| SWE repair protocol | 985 | 0 | removed |
| Bug-fix playbook | 0 | 162 | added |
| Automatic skill context | 478 | 0 | removed from ordinary turns |
| Capability briefs | 692 | 108 | 584 |
| Core system prompt | 1,150 | 847 | 303 |
| Learning context | 114 | 76 | 38 |
| Debug triage hint | 39 | 0 | 39 |
| `TOOL_CHOICE_RULE` | 197 | 100 | 97 |
| Default tool schemas | 1,613 | 857 | 756 |

The capability briefs and tool prose still exist. They load through
`harness_catalog` and `tool_load` when the model asks for them.

## Local performance

| Path | Before | After | Change |
|---|---:|---:|---:|
| Prompt assembly, large tail, cold counter | 90 ms | 6.7 ms | 13.4x |
| Prompt assembly, warm counter | 90 ms | 3.1 ms | 29x |
| `compact_tool_definitions` | 0.696 ms | 0.013 ms | 53.5x |
| Environment secret snapshot | 24–35 µs | 0.6–1.0 µs | 24–58x |
| Repeated 57 KB token count | 3.7 ms | 0.04 ms | 92x |
| Skill-need gate, ordinary turn | full registry scan, ~8–10 ms | 0.005–0.04 ms | no scan |
| Skill-need gate, skill actually needed | ~8–10 ms | 6.8–9.9 ms | same ranking, now gated |

Prompt assembly now uses arithmetic token prefixes and one final exact check
instead of re-encoding the whole prompt at every binary-search probe. The
token-count cache is a 512-entry, 2 MB FIFO instead of the old first-256-wins
cache, and long strings cache their fixed chunks. Repeated counts of the same
tool schema or system prompt hit the cache.

## Deterministic skill need

`detect_skill_need` decides before loading or ranking the registry. It returns
a reason:

- `conversational`, `explain`: no.
- `no_action`: bare topic such as `react`.
- `no_domain_or_code`: a plain file read or an action with no engineering
  evidence.
- `question_not_action`: why/how questions.
- `skill_catalog_question`: "what skills do you have?".
- `explicit_skill`: "use the docs-communication skill".
- `domain_match`, `code_task_match`, `research_match`: rank and return a
  pointer.

A skill pointer is one line. Skill bodies remain on demand through
`skill_read`.

## Playbooks

Ten compact checklists are owned by the harness and selected by the
existing regex classifier:

| Playbook | Tokens |
|---|---:|
| bug-fix | 162 |
| feature | 129 |
| refactor | 124 |
| complex | 123 |
| design | 199 |
| web | 224 |
| review | 112 |
| perf | 106 |
| research | 84 |
| explore | 64 |

`harness_playbook` returns one on demand if the task changes mid-turn. It
loads through `tool_load`, so it costs nothing until used.

## Verification

- `python -m pytest -q tests`: **1,894 passed, 118 skipped** in 80.31 s.
- `python -m ruff check machina tests tools/bench_token_budget.py`: clean.
- `python tools/architecture_report.py --check`: clean.
- `python tools/bench_token_budget.py --check`: clean.
- `python tools/bench_head_to_head.py`: ok, Machina 2,051 / OpenCode 6,343.

## Not claimed

- Provider-native token counts. `cl100k_base` is a shared proxy; Anthropic,
  Gemini, and other tokenizers will differ.
- Model answer quality. The playbooks encode the quality loop and are pinned
  by tests, but no blinded A/B against the old prompt was run in this pass.
- Project-instruction size. `AGENTS.md` is user-authored and can dominate a
  request; it is bounded by the existing 24 KB cap, not by this pass.
- Billed cost. Prompt-cache discounts, retries, and provider pricing are not
  modeled.
