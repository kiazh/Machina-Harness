# Token efficiency

Machina measures and reduces unnecessary reading, repetition, and orchestration
without weakening model capability or requested output detail. This document
is the implementation map for the token-efficiency pass (2026-10-16) and the
contract each feature holds to.

Priority order (research plan §1): accurate measurement first, then cache-stable
prompts, durable artifacts with authorized recovery, deterministic reducers,
observation masking, selective retrieval, lazy schemas, and concise output.
Learned compression, routing, semantic answer caching, and cache warmers are
deliberately **not enabled** — the plan requires task-specific evidence before
any of them default on, and this checkout has no such evidence.

## What is implemented

### T0 — Usage ledger (always on)

One authoritative accounting path (`machina/core/usage.py`, `llm_usage` table):

- **Normalized token categories.** Provider blocks are parsed into a mutually
  exclusive split (`machina/core/provider/usage_map.py`):
  `prompt_tokens (logical input) = uncached + cache_read + cache_write`.
  Anthropic's separate cache categories, OpenAI's cached-subset
  (`prompt_tokens_details.cached_tokens`), DeepSeek's hit/miss split, and the
  ChatGPT Responses details each map to the same shape. Responses without
  cache reporting keep the legacy three-key shape and store NULL cache
  columns — missing is not zero.
- **Usage basis.** `usage_basis` records `provider`, `provider_partial`,
  `local_estimate`, `missing`, or `failed`; estimates never release the
  conservative reservation and are never presented as bills.
- **Task attribution.** Every row carries `requested_model`, `resolved model`
  (`model`), `purpose` (`agent`, `compression_summary`, `memory_rerank`,
  `memory_consolidation`, `skill_learning`), and session/agent ancestry.
- **Cost.** `machina/core/pricing.py` holds dated USD/MTok snapshots keyed
  `provider/model` (only DeepSeek's chat model has an in-repo verified
  snapshot; extend via `pricing_table_json`) and computes `cost_usd` +
  `price_version`. An unlisted model stays unknown = NULL cost, never a
  sibling's rate; an override that omits its own date/source is recorded as
  unverified/override, never as the snapshot's provenance. Cache-absent
  responses treat the whole prompt as uncached (the conservative upper bound).
- **Accepted completions.** The agent marks the turn-final call of a
  successful turn (`accepted = true`). The durable `usage_store.summary()`
  payload reports `acceptedCompletions`, `knownCostUsd`, `unknownCostCalls`,
  and `costPerAcceptedCompletionUsd` (= known cost / accepted turns; None
  when a turn never completed); the `machina usage` CLI table does not render
  these fields yet. Retries, failed calls, summaries, reranks, and
  consolidation calls count toward cost; only natural completions count as
  accepted.
- **Cache usage is now measurable**: cache read/write tokens are parsed for
  Anthropic (stream + non-stream), OpenAI-compatible endpoints, DeepSeek,
  ChatGPT, Copilot, and OpenRouter, so the prompt-cache pilot below can be
  evaluated on real tasks instead of guesswork.

### T1 — Cache-stable prompts (capability-gated, opt-in)

- `machina/core/provider/prompt_cache.py` holds the per-provider **capability
  profile** (mode, minimum prefix, breakpoint budget, usage fields, verified
  date). Unknown = unsupported until verified; OpenAI-compatible transport
  does not imply cache behavior.
- With `prompt_cache_enabled` on (default **on**, capability-gated), Anthropic
  requests get explicit `cache_control` breakpoints on the system block (when
  present), the last tool schema, the **last stable history message**, and the
  **conversation tail** — the last message's final content block. The stable
  history marker lets the next user turn reuse the append-only prefix; the
  tail marker lets tool continuations within the turn append to the cache; the
  4-breakpoint budget is enforced. OpenRouter marks the system tail when
  present and otherwise the conversation tail for Anthropic-routed models
  only. Off-path payloads remain byte-identical (pinned by
  `tests/test_e1_prompt_cache.py`).
- The debug log line for attached breakpoints states the saving is
  unmeasured; use the ledger's cache columns to evaluate real turns before
  changing any default.

### T2 — Durable artifacts (on; fail-open)

`machina/core/artifacts.py` + `tool_artifacts` table:

- Oversized tool results are stored **verbatim before** any lossy view is
  published. Store refusal/failure/oversize/quota returns "no artifact" and
  the caller keeps its legacy behavior — a lossy view is never labeled
  recoverable without a stored original.
- **Authorized recovery** via `artifact_read` (character paging with the true
  total), `artifact_search` (case-insensitive literal substring with
  positions and excerpts), `artifact_describe` (metadata). Every call
  re-authorizes: a session may read artifacts of its ancestors and
  descendants (the delegation tree), never unrelated sessions.
- **Retention and quota**: `artifact_retention_days` (0 = no expiry),
  `artifact_max_per_session` (quotas refuse new stores; they never evict live
  evidence), `artifact_max_chars`. Expired rows purge opportunistically and
  answer "expired" honestly in the meantime. Rows cascade with session
  deletion.
- Durable `tool_call` context chunks carry the `artifact_handle` when one
  exists, so later turns can recover beyond the chunk copy's 65k cap.

### T3 — Deterministic reducers (on; fail-open; requires durable recovery)

`machina/core/reducers.py` converts over-cap tool results into bounded,
information-dense views — tests (counts, decisive failures, zero-collected
flags), logs (repetition grouping, ERROR/WARN verbatim), JSON (outline,
counts, verbatim head preserving lexical forms like big integers), CSV (row
count, numeric min/max, missingness), diffs (file/hunk counts, samples), code
(structural outline) — with a head+tail fallback whose omission seam is
marked. Contract:

- Deterministic; no model calls.
- Parse failure or no net saving ⇒ `changed=False` and the caller keeps its
  existing behavior; a lone process exit line is not treated as a test run.
- **Store-before-lossy-publish (agent path):** a reduced view is published
  only when the exact original was durably retained first — the disclosure
  carries a working `artifact_read` handle. Store disabled, unavailable,
  quota-refused, or oversize ⇒ the legacy blind append cap is kept and no
  recovery is claimed. There is no "re-run the tool" pointer on the agent
  path because deterministic tools would reproduce the same view.
- The head+tail fallback always keeps both ends: verdict tails survive.
- Token counts are computed after the disclosure wrapper; a view must fit the
  append budget and be smaller than the original to be published.
- Reduced views are exempt from `condense_history` (re-condensing a curated
  view would mutilate it and hide its handle). Skill pages, status snapshots,
  document search results, and the artifact paging tools themselves
  (offset-addressed) are exempt from reducers but still obey their append cap
  (a page-aware 4000-char bound for the artifact tools).

### T3b — Structural chunks + ranked artifact search

`machina/core/chunking.py` and `tool_artifact_chunks` add an index over retained
artifacts: ~4 KB line-safe chunks, Markdown heading paths, whole fenced blocks,
exact character spans, tsvector + GIN, and trigram GIN. `artifact_search`
defaults to ranked retrieval (tsvector + trigram + recency RRF) with 800-char
snippets and keeps the literal substring path as an explicit fallback
(`mode="literal"`). The chunk table has no separate ACL, expiry, or content
ownership: every query joins the existing artifact session ancestry and
retention predicate. Existing artifacts backfill lazily; the migration never
rewrites retained content. See [CONTEXT_BORROWS](CONTEXT_BORROWS.md).

### T3c — Deferred compute (Code Mode)

`compute` is a deferred tool (zero resident schema) for data-heavy work. It
runs Python/shell/Node through the same broker, sandbox backend, and
session-owned shell-job runner as `terminal`; the approved digest binds program
text, cwd, argv, and timeout. Full output is retained as an artifact before a
bounded printed-output view is returned, so a 2 MB CSV aggregation does not
enter the context window. Discover it with `tool_search("compute")` and call it
through `tool_invoke`.

### T3d — Whole-line-or-pointer evidence

`machina/core/line_pack.py` keeps packed reducer/checkpoint/evidence lines whole
or replaces them with an exact artifact character-span pointer. A bounded view
never emits half a line, and `artifact_read` recovers the exact omitted span.
Prompt-matched archive evidence (`machina/core/prompt_archive.py`) uses focused
query expansion, agreement ranking, and live-window dedupe; it only reads the
existing archive and creates no journal or second state source.

### T4 — Observation masking with handles

`condense_history` already replaced stale rounds with head+tail previews;
it now skips reducer-produced views so their structure and artifact handle
survive, and oversized results carry their handle from append time. Masking
remains deterministic text reduction — no summaries on every turn, no
recursive summarization.

### T5 — Evidence projection (on; fail-open)

`machina/core/projection.py` runs before prompt assembly: exact duplicates
(whitespace-normalized) across memory/RAG/archive evidence are removed, then
entries are kept in priority order until `retrieval_token_budget` is spent.
Conflicting or distinct passages are never deduplicated. Omitted entries are
disclosed in the prompt (`[N lower-ranked retrieved excerpts omitted by the
token budget]`); evidence is never dropped entirely — the first entry
survives even a zero-fit budget.

### T6 — Output policy (configurable)

`output_policy: legacy | concise`. `legacy` (default) keeps prompts
byte-identical to the pre-feature assembly. `concise` appends an answer-first
policy that explicitly preserves requirements, caveats, negations, numbers,
units, exact code, commands, paths, and errors, and defers to the user's
requested detail. Visible brevity is never a substitute for requested depth;
reasoning budgets are untouched.

### T7 — Repair token budget and pressure masking

`machina/core/token_budget.py` adds a cumulative token ceiling to repair turns:

- `MACHINA_REPAIR_TOKEN_BUDGET` defaults to **1,000,000** tokens per turn;
  `0` disables the rail. It applies only to prompts with explicit repair
  intent, so ordinary chat is unchanged.
- Before each continuation the controller checks cumulative billed tokens and
  stops with a typed, auditable `agent_repair_token_budget` event. The working
  tree is preserved, exactly like the wall-clock deadline path.
- At 75% pressure, stale tool observations shrink to a 500-character preview
  and duplicate stale observations are replaced with an omission marker.
- At 90% pressure, previews shrink to 300 characters. The latest tool batch is
  never condensed, and skill pages, reducer views, artifact handles, and final
  verification tails remain recoverable.
- No model is called merely to summarize the conversation under pressure.
  Masking is deterministic.

This is a guard against runaway spend, not a claim that fewer tokens are
always better. Accuracy and token cost are reported together on the
pass/cost Pareto frontier.

### T8 — Harness playbooks and opt-in skills (default)

The general engineering loop no longer depends on a skill workflow being
selected before the first model call. `machina/core/playbooks.py` owns ten
compact checklists (`bug-fix`, `feature`, `refactor`, `perf`, `review`,
`research`, `explore`, `complex`, `design`, `web`) selected by the existing deterministic classifier. No
model call, no registry scan, and no per-turn skill body.

- The largest checklist is **162 tokens**. The previous code-issue protocol was
  985 tokens and overlapped the selected skill workflow.
- `harness_playbook` returns a checklist on demand if the task changes
  mid-turn; it loads through `tool_load`, so it costs nothing until used.
- Automatic skill context is a pointer at most. `detect_skill_need` decides
  before loading or ranking the registry. It returns a reason and requires an
  explicit skill request, or an actionable task class with domain or code
  evidence. Greetings, plain file reads, bare topics, catalog questions, and
  why/how questions return without a registry scan. `skill_list` and
  `skill_read` remain available on demand through `tool_load`.
- Tool schemas keep every name, type, required field, enum, range, and
  default. Parameter prose and long tool descriptions load on demand;
  `tool_load` with no arguments returns the catalog, and a load returns the
  tool's short description.
- Capability briefs moved behind `harness_catalog`. The resident prompt keeps
  the current configuration and a pointer, not the full feature manual.

The need gate costs **0.005–0.04 ms** and performs no ranking on ordinary
turns. A turn that genuinely needs a skill pays **7–10 ms** once for ranking.
Per-skill body costs, task families, and primary/deep-reference roles are in
[SKILL_MAP](SKILL_MAP.md).

Measured on the first request of the head-to-head benchmark: **4,226 to 2,101
input tokens (50.28%)**, with the same default tool count. A bug-fix request
dropped from roughly 5,211 to 1,994 because it no longer pays for both the
SWE protocol and a skill workflow. The full request and per-surface numbers
are in [TOKEN_BUDGET](platform/TOKEN_BUDGET.md),
[HEAD_TO_HEAD](platform/HEAD_TO_HEAD.md), and
[TOKEN_LEAN_RESULTS](platform/TOKEN_LEAN_RESULTS.md).

### T9 — Tool Search and prefix-stable invocation (on)

The default surface stays small, but `tool_load` used to add newly loaded
schemas to the provider tool list on the next step. That mutates the cached
prefix and forces the whole history to be re-read as uncached input.

- `tool_search(query, limit)` ranks deferred tools with BM25 over names,
  descriptions, and parameter names. It returns the matching schemas as a
  **tool result**, not as provider declarations.
- `tool_invoke(name, arguments)` is the stable wrapper the model calls. The
  tool batch expands it to the target before permission evaluation, so the
  target's effects, approvals, and validation are unchanged.
- The provider tool list is now byte-identical across the turn: core tools plus
  `tool_search` and `tool_invoke`. Only compaction rewrites the window.
- `tool_load` remains for direct schema loading, but it is the legacy path
  because it mutates the prefix. `tool_search` is preferred for discovery.
- The search set is captured before dynamic projection, so delegated agents
  cannot discover role-hidden tools (`delegate`, `peer_message`, personality).

Measured on the default install: **992** resident tool-schema tokens for 11
tools vs **5,756** for all 73 registered tools (82.8% smaller). The full
capability catalog is on demand.

This follows the MiniMax Code technical report (arXiv 2612.13801, §3.2):
deferred schemas stay in conversation results, the declaration/catalog bytes
stay frozen, and mid-window changes arrive as trailing notices. We do not yet
implement their programmatic tool-calling runtime (`run_code`), async
compaction at 60% of the window, or compact browser/computer perception; those
remain the next token-efficiency targets.

## Configuration

| Key | Default | Meaning |
|---|---|---|
| `artifacts_enabled` | `true` | Durable originals + recovery tools |
| `artifact_retention_days` | `30` | `0` = no expiry |
| `artifact_max_per_session` | `500` | `0` = unlimited; quota refuses, never evicts |
| `artifact_max_chars` | `2000000` | Larger results keep legacy truncation |
| `reducers_enabled` | `true` | Format reducers for over-cap results |
| `retrieval_selection_enabled` | `true` | Dedup + budgeted evidence selection |
| `retrieval_token_budget` | `6000` | `0` disables the budget |
| `output_policy` | `legacy` | `legacy` or `concise` |
| `pricing_table_json` | `""` | Optional price overrides (JSON object) |
| `prompt_cache_enabled` | `true` | Capability-gated; unknown providers remain unsupported |

All keys are validated (`machina/core/config.py`) and settable through the
normal config surface.

`MACHINA_REPAIR_TOKEN_BUDGET` is an environment rail rather than a config key:
its default is **1,000,000** cumulative tokens per repair turn, `0` disables
it, and values are clamped to `[0, 100,000,000]`.

## Resume continuity

A resumed session is the same conversation, not a fresh one. Before each turn
the agent loads durable user/assistant turns after the session's current
compaction boundary and sends them as native `user`/`assistant` messages — not
as one flattened Markdown history section. Static instructions stay in the
system message, the stable compaction anchor follows it, active history is
append-only between compactions, and only the dynamic tail (hot tool activity,
retrieved context, goal, live query) changes per step. Native roles preserve
strict provider turn boundaries and keep the cached prefix stable.

The history uses a sawtooth high/low watermark:

- high: `min(8000, context_budget / 3)` tokens or 50 messages;
- low: `min(4000, context_budget / 6)` tokens or 25 messages.

Below high, every turn after the boundary is returned unchanged. Above high,
the newest clean user-aligned tail at low is retained; the evicted slice is
folded into a bounded deterministic summary (the durable transcript remains
authoritative), and the new boundary and summary are merged atomically into
`session.state`. If that state write fails, the turn still uses the folded
window and retries the durable update next turn. If the boundary row was
removed, loading falls back to the durable transcript rather than dropping
history.

`## Recent Activity` in the dynamic tail keeps up to 2,000 characters of tool
output for the newest three user turns and replaces older tool rows with
single-line tombstones. The live query appears once in `## Current Query` and
is never duplicated in history. Older detail is not replayed implicitly;
session recall/archive remains the explicit recovery path.

Token counting is chunked for large inputs so a single huge tool result or
document cannot trigger a process-level tiktoken encode abort.

## What is deliberately not enabled by default

- **Learned compression / LLMLingua-style pruning** — implemented as an
  opt-in protected-span path (`optimization_compression_mode`); deterministic
  reducers remain the default. See [optimization](optimization.md).
- **Model routing / reasoning-effort adaptation** — requires calibrated
  low-risk task classes and escalation cost measurement.
- **Interactive semantic answer caching** — the semantic cache is limited to
  read-only auxiliary calls; interactive turns carry tool schemas and do not
  satisfy the no-tools cache contract.
- **Synthetic cache keepalives** — not implemented; harness warmers only load
  local tokenizer/embedding/capability state.
- **Provider-native tool deferral** (for example Anthropic tool search) —
  compact schema projection and `tool_load` already ship; deferring tools
  inside the provider protocol still needs support and measurement first.

## Failure behavior (tested)

- Artifact store down/full/quota/oversize ⇒ blind cap, no recovery claim;
  reducers never publish an unrecoverable lossy view on the agent path.
- Reducer parse failure / no saving ⇒ unchanged, blind cap.
- Broken config reads never break a turn; each feature falls back to its own
  default (reducers/artifacts stay on, prompt caching stays off, output policy
  is legacy, projection skips itself).
- Missing provider usage ⇒ reservation keeps, NULL cache columns, NULL cost.
- Out-of-scope or expired handle ⇒ typed unavailable error, no weaker path.

## Verification

- `Machina-DevTools/tests/test_te_*.py` — ledger normalization/pricing/
  acceptance, cache profiles and tail breakpoints, artifact ACLs/expiry/
  quota/paging/search, reducer contract, projection, output policy,
  assembler omissions, and end-to-end loop views (reducer + handle paths,
  fail-open paths).
- Existing suites updated where they pinned the previous pilot shape:
  `test_e1_prompt_cache.py` (conversation-tail breakpoint), `test_usage.py`
  (totals aggregation), `test_history_condensation.py` (append cap kept out
  of the condensation scenario), `test_turnscope_cache.py` /
  `test_trace_hierarchy.py` (ledger-v2 INSERT argument positions), and
  `test_architecture_layers.py` (documented god-file/import ratchet deltas).

No live-provider savings claim is made. With `prompt_cache_enabled` on by
default for verified profiles, compare the ledger's `cacheReadTokens`/`cost_usd` across cold/warm turns
before drawing conclusions.
