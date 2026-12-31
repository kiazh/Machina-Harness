# Token budget and regression gate

This page records Machina's deterministic, offline token measurements and the
regression gate that keeps them from drifting silently. It measures the
surfaces Machina pays for on every turn plus the fixed compaction path. It is
not a head-to-head benchmark against another harness.

## What the budget is — and is not

This is **not a cap on the model's output, the context window, or user spend**.
It is a CI regression ceiling for the text Machina itself sends: the system
prompt, capability index, tool schemas, deterministic compaction path, and
memory digest. Each ceiling is the measured baseline plus about 3% headroom.

A breach means a code change made every turn more expensive, or crowded more
tool/instruction text into the same context. That costs context window, latency,
and money, and it can reduce task quality by displacing task evidence. The gate
exists so those costs are a deliberate, reviewed change instead of silent drift.

Provider chat templates, special tokens, output reservations, skills, project
instructions, RAG evidence, and model quality are outside this measurement.

Owners: platform/core. The checked-in budget is
[`tools/token_budget.json`](../../tools/token_budget.json); the benchmark is
[`tools/bench_token_budget.py`](../../tools/bench_token_budget.py); the gate is
[`tests/test_token_bench.py`](../../tests/test_token_bench.py).

## How to run

From the repository root:

```sh
python tools/bench_token_budget.py                     # JSON + Markdown
python tools/bench_token_budget.py --format json       # machine-readable
python tools/bench_token_budget.py --check             # CI gate
python tools/bench_token_budget.py --write-budget      # deliberate update
```

The script adds the checkout root to `sys.path`; `PYTHONPATH=.` is optional.
It requires no database, provider, API key, keyring access, or network call.

`--check` exits nonzero when a measurement exceeds its ceiling, when the metric
set and the budget file disagree, or when the tokenizer basis differs from the
checked-in basis. Baseline drift under a ceiling is reported but not failed;
the pytest gate pins the exact baseline so every change is deliberate.

## Counting basis

Every measurement uses `machina.core.assembler.get_token_count`, the same
counter the harness uses for budgeting, truncation, compaction, and accounting.
Its canonical basis is `tiktoken.get_encoding("cl100k_base")`. When tiktoken is
unavailable or rejects literal special-token text, the counter falls back to its
documented deterministic heuristic. `--check` rejects a fallback run because a
budget written on one basis must not be compared with the other.

`cl100k_base` is a stable proxy, not every provider's native tokenizer. Treat
the numbers as comparable to each other over time, and as an approximate wire
cost for providers that tokenize differently.

## Baseline

Current baseline, measured with tiktoken `cl100k_base` and the default-install
configuration snapshot described below. The 2026-12-10 lean-prompt pass lowered
the resident prefix from 1,842 to 966 tokens, the default tool surface from
1,613 to 992 (11 tools, including tool_search/tool_invoke), and added the
playbook ceilings. The 2026-12-14 own-installation pass keeps a short identity/target guard
resident and moves the provider/MCP/skill/config detail into a deterministic
`self-config` playbook (256 tokens, only when routed) plus the on-demand
workflow catalog. It sets `core_system_prompt` to 948 and
`capability_compact` to 138 (resident prefix 1,086 tokens). The 2026-12-15
continuation-anchor pass adds the verbatim task brief to the structured
checkpoint and folds the anchor forward across repeated compactions; the
receipt/ledger compaction pass replaces narrative summarization and lowers the
50-turn compacted transcript from 1,355 to 1,203 tokens (4 chunks). The
2026-12-18 Maki branch restoration adds 14 resident tools and the resident
mechanism: the default surface stays at 11 tools and moves 992→997 tokens for
the routed computer desktop actions, while the full schema grows from 74 to 88
tools (5,909→6,785) and the capability index/catalog include the new group. The
2026-12-20 restart-persistence pass adds the approval-gated `restart_runtime`
tool (89 tools) and documents `/reload`/`/restart`: capability_index_full
1,017→1,023, capability_catalog_all 4,759→4,778, and tool_schema_full
6,785→6,840, while the default surface stays at 11 tools and 997 tokens.
The 2026-12-27 generic native-app control pass adds `list_windows`,
`double_click`, `focus`, `set_value`, `select`, `check`/`uncheck`, `scroll`, and
`headed` to the `computer` tool (kept compact: `capability_catalog_all`
4,778→4,788, `tool_schema_default` 997→1,015, `tool_schema_full`
6,840→6,858; still 11 default and 89 full tools). The 2.10.23 follow-up defaults
`headed` to true in the schema (+4 tokens on the tool surfaces) so visible
native-app control works without an extra retry. The 2.10.25 first-try pass
restores natural `direction`/`amount` scroll parameters
(`tool_schema_default` 1,046, `tool_schema_full` 6,889). The 2.10.26 prompt
handling pass adds the `prompt` action and 16-step batch text (+2 tokens:
`tool_schema_default` 1,048, `tool_schema_full` 6,891). The 2026-12-30
resident-learning pass adds the coordinator-only `resident_learn` tool (90
tools total): `capability_index_full` 1,029, `capability_catalog_all` 4,826,
and `tool_schema_full` 6,963; the default non-resident surface stays at 11
tools.

| Metric | Tokens | Ceiling | What it is |
|---|---:|---:|---|
| `core_system_prompt` | 948 | 977 | `machina.core.agent_prompts.SYSTEM_PROMPT` |
| `capability_compact` | 138 | 143 | `compact_capability_context` at default flags |
| `capability_index_full` | 1,029 | 1,060 | `capability_index` with every offered tool |
| `capability_catalog_all` | 4,826 | 4,971 | `catalog("all")` as compact wire JSON |
| `tool_schema_default` | 1,055 | 1,087 | default agent's active tool schema surface (11 tools) |
| `tool_schema_full` | 6,963 | 7,172 | every registered tool, compacted for the wire (90 tools) |
| `transcript_50_before` | 2,310 | 2,380 | fixed 50-turn synthetic transcript |
| `transcript_50_after` | 1,203 | 1,240 | same transcript after deterministic receipt/ledger compaction + checkpoint (verbatim task brief included) |
| `memory_digest_sample` | 148 | 153 | fixed query-conditioned memory digest |
| `playbook_bug_fix` | 162 | 167 | deterministic bug-fix checklist |
| `playbook_feature` | 156 | 161 | deterministic feature checklist |
| `playbook_refactor` | 124 | 128 | deterministic refactor checklist |
| `playbook_perf` | 141 | 146 | deterministic performance checklist |
| `playbook_review` | 112 | 116 | deterministic review checklist |
| `playbook_research` | 84 | 88 | deterministic research checklist |
| `playbook_explore` | 64 | 68 | deterministic exploration checklist |
| `playbook_complex` | 123 | 127 | deterministic complex-work checklist |
| `playbook_design` | 259 | 267 | deterministic design/UI checklist with reference learning and review delegation |
| `playbook_web` | 224 | 231 | deterministic web-task routing checklist |
| `playbook_self_config` | 256 | 264 | deterministic Machina self-configuration checklist |

Derived details (not separate ceilings):

- Resident prefix, `core_system_prompt + capability_compact`: **1,086** tokens.
- 50-turn transcript: 50 chunks to 4, **52.1%** of tokens retained,
  summary content **947** tokens (ledger + receipts), method `receipts`,
  3 recent turns preserved.
- Memory digest: **6 of 8** facts selected, 2 omitted, 471 characters.
- Default agent surface: 11 tool schemas; full registry surface: 89.
- Tool search defers extension schemas: default surface **1,048** tokens vs
  **6,891** for the full registry (84.8% smaller).
- Capability catalog: 22,525 characters; full capability index: 4,529.
- Playbooks: every checklist is at most **162** tokens; the harness selects
  one by task class instead of loading a skill workflow.

Ceilings are `baseline + max(4, ceil(3%))`, computed by `--write-budget`.
The pytest gate additionally requires every ceiling to stay within 5% (or 16
tokens, whichever is larger) of its baseline, so a ceiling cannot quietly
become a broad allowance.

## What is measured

1. **Core system prompt.** The default ReAct base prompt constant. This is the
   stable instruction block, before any persona resolution, project
   instructions, skills, or dynamic tail.
2. **Compact capability context.** The real
   `machina.core.self_knowledge.compact_capability_context` text with every
   registered tool offered. Configuration-derived flags are pinned to the
   default-install snapshot (memory/growth/RSI/persona lenses/RAG/compaction
   on, no persona, no workspace, no MCP connectors) so a developer's local
   config cannot change the baseline. The default install has no connectors.
3. **Full capability index and catalog.** `capability_index(offered=all)` and
   `catalog("all")` serialized with the same compact JSON separators the
   `harness_catalog` tool uses.
4. **Tool schema surface.** The provider-facing JSON produced by
   `_tools_payload` after `compact_tool_definitions`. `tool_schema_default`
   mirrors the default non-delegated `harness` agent with dynamic tool loading:
   the core surface plus `tool_load`, with `peer_message` hidden. The full
   metric measures every registered tool.
5. **50-turn transcript compaction.** A fixed 50-turn synthetic transcript with
   user, assistant, tool-call/result pair, and memory chunks, deterministic
   UUIDs and timestamps. It runs through the production receipt compaction path
   with a validated structured checkpoint. `before` is the stored chunk-token
   total; `after` is `CompressionResult.compressed_tokens`, which includes the
   receipt summary plus the preserved recent turns. No provider is called.
6. **Memory digest sample.** A fixed eight-fact candidate set with a fixed
   query through `build_memory_digest` (6 facts, 1,200 chars, dates on). It
   measures rendering cost only; retrieval behavior is untouched.

All inputs are constants in the benchmark script. There are no timestamps in
the output, no random IDs, and no reading of live sessions or transcripts.

## What is not measured

- **Per-request envelope.** Role wrappers, provider chat templates, special
  tokens, `request_context_tokens`'s `16 + 8 * len(messages)` allowance, the
  output-token reservation, and native provider content blocks are outside the
  metric.
- **Task-dependent prompt pieces.** Automatic skill context, skill pages,
  project `AGENTS.md` instructions, SoulSpec/persona rendering, retrieved RAG
  evidence, the goal, recent-activity text, and the current query are not part
  of the resident numbers. They vary by task and are already bounded by their
  own budgets.
- **Compaction quality.** This benchmark pins the deterministic receipt token
  surface; `docs/COMPACTION_BENCHMARK.md` separately measures repeated-
  compaction token cost, probe retention, pointer validity, determinism, and
  provider isolation against the frozen legacy truncation baseline. Neither
  replaces a live-model continuation evaluation.
- **Provider-side costs.** Prompt-cache discounts, cache hit rates, reasoning
  tokens, retries, and billed usage are not modeled.
- **Native tokenizers.** `cl100k_base` is used for every provider. Anthropic,
  Gemini, and other tokenizers will differ by some margin.
- **Memory/RAG quality.** The memory digest sample measures text size, not
  recall or ranking. No memory or RAG retrieval code is changed or exercised.
- **A live install.** No database, provider, session, keyring, network, or
  user configuration is read. The configuration snapshot is pinned in the
  script.
- **OpenCode or any other harness.** See the optional hook below. There is no
  measured head-to-head result.

The benchmark points `MACHINA_HOME` and `MACHINA_ENV_FILE` at an empty temporary
directory and clears `MACHINA_SECRET_BACKEND`/Vault/AWS selectors while it
imports Machina, so a developer's config file, `.env`, or external secret
backend cannot influence the numbers or be contacted.

One implementation note: the canonical counter loads the `cl100k_base` BPE
table through tiktoken on first use. If that table is not already cached on the
machine, tiktoken itself may fetch it once. That is the repository's existing
counter behavior; the benchmark performs no other external I/O and the budget
gate refuses to run on the fallback basis.

## Updating the budget deliberately

1. Run the benchmark and inspect the JSON and Markdown diff:

   ```sh
   python tools/bench_token_budget.py
   ```

2. Confirm every change is intended. A raised metric is a regression unless
   the same change buys a documented capability; write down why in the commit.
3. Regenerate the baselines and ceilings:

   ```sh
   python tools/bench_token_budget.py --write-budget
   ```

   The writer refuses to run without the canonical tiktoken basis.
4. Update the Baseline table and derived details in this file to match.
5. Run the gates:

   ```sh
   python -m pytest tests/test_token_bench.py tests/test_capability_catalog.py
   ```

6. Commit `tools/token_budget.json`, this document, and the prompt/catalog/tool
   change together. A budget-only commit is valid only when the sole intent is
   to re-baseline after a reviewed change.

Do not hand-edit a ceiling downward to make a failing build pass, and do not
add a metric to the report without adding it to the budget and this table.

## Optional OpenCode comparison hook

The benchmark can attach an external harness figure without making that
harness, network access, or any extra dependency part of the test suite:

```sh
python tools/bench_token_budget.py --external-json path/to/result.json
python tools/bench_token_budget.py --external-command './my-opencode-bench --json'
```

The JSON object must contain an integer `total_tokens`, `tokens`,
`prompt_tokens`, or `input_tokens`; optional `harness`/`label` names the source.
The report labels the figure `comparable: false` with an explicit note, and
`--check` ignores it. The command is split with `shlex` and run without a shell;
it executes only when the flag is passed and is never invoked by pytest.

This hook records a number; it does not make the runs comparable. A real
head-to-head still needs the same fixed task suite, the same success criteria,
and both harnesses' reported usage for each task. Until that exists, Machina's
token efficiency is bounded internally, not proven against OpenCode.
