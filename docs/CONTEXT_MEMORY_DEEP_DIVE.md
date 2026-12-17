# Context, memory, and in-chat context: deep dive

This page answers three questions:

1. What does Machina actually do with context, memory, and chat history?
2. Did we implement the background/native compaction ideas from
   [billion-context](https://github.com/ranxianglei/billion-context)?
3. Is our compaction good, or does it need that architecture?

## Short answer

Our compaction is real and enabled. We have threshold-triggered compaction,
LLM summarization with a deterministic fallback, deterministic state/evidence
receipts (`compression_mode: receipts`) with exact chunk and artifact pointers,
a structured checkpoint, verbatim recent turns, durable history, and artifacts
for recovery.

We did **not** implement billion-context's model-driven, reversible,
incremental compression. There are no `compress`, `decompress`,
`search_context`, or `acp_status` tools in this checkout, no hierarchical
summary tiers, and no provider-native checkpoint. Billion-context is a
proxy that rewrites provider streams; we did not import that architecture.

For a normal coding session, ours is good. For a month-long single session
with repeated compression and decompression, billion-context has the stronger
design.

Implemented on this branch: `context_search` finds a chunk in the current
session's folded/archived history, and `context_read` restores that exact
chunk. This is the useful half of billion-context's `search_context` /
`decompress` pair without the proxy. Range-level restoration and model-driven
`compress` are still open.

## Request and context flow

One turn, in order:

1. `machina/core/context_prep.py` prepares the turn: budget, dynamic assembler,
   continuity history, growth/memory/RAG evidence, project instructions.
2. `machina/core/continuity.py` loads native user/assistant history, the
   compaction summary anchor, and the boundary message id. The boundary is
   stored in session state so a resumed session does not replay pre-compaction
   turns.
3. `machina/core/context_prompt.py` builds the system prompt:
   persona, capability pointer, project instructions, skill pointer, playbook,
   meta-route hint.
4. `machina/core/assembler.py` builds the dynamic tail:
   goal, latest compaction summary, recent activity, retrieved evidence,
   current query. Sections are trimmed to the session budget.
5. `machina/core/prompt.py` assembles native messages and appends the
   task-critical playbook outside the truncatable prefix.
6. `machina/core/request_gate.py` and `request_projection.py` count the
   request, project it if needed, and fail closed when protected material
   cannot fit.
7. `machina/core/provider/transport.py` sends the request. Prompt-cache
   breakpoints are attached only when the provider profile verifies support.

## Compaction flow

The compressor lives in `machina/core/compression.py`; checkpoints live in
`machina/core/checkpoint.py`; deterministic receipts live in
`machina/core/receipts.py`.

- Trigger: `compression_threshold: 0.8` of the context budget.
- Target: `compression_target_ratio: 0.5`.
- Preserve: `compression_preserve_recent: 3` turns verbatim.
- Method (`compression_mode`):
  - `auto`: legacy behavior — LLM summarization when a provider is available
    (`compression_llm_summarize: true`); deterministic truncation otherwise.
  - `receipts`: deterministic state/evidence receipts from the stored chunks —
    typed user/assistant/tool/result/memory/prior-summary lines with bounded
    excerpts, exact chunk ids on evidence lines, and artifact handles. No model
    call and no provider resolution; repeated compactions merge prior
    structured receipts instead of summarizing a summary.
  - `llm`: LLM summary when a provider is available, truncation otherwise.
  - `truncate`: deterministic truncation ladder only.
  The LLM summary is a forward-looking task brief (original task, current
  work, plan, completion criteria, exact pointers), not an even recap.
- Output: a `compression_summary` chunk with:
  - the rendered receipts or free-form task brief
  - a validated structured checkpoint: the verbatim task (bounded), objective,
    expected artifact, constraints, read-only scope, findings with exact
    counts, open questions, next action
- Anchor continuity: the prior checkpoint is folded forward on every
  compaction, and the checkpoint/content renderer is shared by the assembler
  and continuity seeding, so constraints, questions, findings, and the
  original task do not erode after the first summary.
- Boundary: `compaction_boundary_msg_id` and `compaction_summary` are written
  to session state atomically; the durable transcript remains authoritative.
- Recovery: the summary is protected evidence in projection; artifacts keep
  the original tool results, and receipt chunk ids restore exact archived
  chunks through `context_read`.

This is proper compaction. It is not the same as billion-context:

| Capability | Machina | billion-context |
|---|---|---|
| Threshold-triggered compaction | yes | yes, plus model-driven |
| LLM summary | yes | yes |
| Deterministic fallback | yes | not the same model |
| Deterministic receipts | yes (`compression_mode: receipts`) | no |
| Structured checkpoint | yes | summary blocks |
| Verbatim recent turns | yes | configurable recent window |
| Reversible read | partial: `context_read` restores one chunk | yes, range-level |
| Model-facing `compress` | no | yes |
| Search over folded/archived ranges | yes: `context_search` | yes |
| Incremental hierarchical summaries | no (single summary + checkpoint) | yes |
| Prefix-cache-stable summary carrier | partial | explicit design |
| Background pre-summary | no | yes |
| Provider-native checkpoint | no | provider-specific paths |
| Durable audit/provenance | strong | SQLite store |
| Cross-session memory | strong | session-focused |

## Memory flow

`machina/memory/` has four different layers:

1. **Durable session memory** — `context_chunks` in PostgreSQL. The transcript
   is the source of truth; compaction only changes the prompt view.
2. **Long-term memory** — `MemoryConsolidator` extracts candidates from new
   chunks, dedupes, embeds, and stores claims with provenance/forget support.
3. **Retrieval digest** — `memory/digest.py` retrieves a wider candidate set
   (default 16), collapses duplicates, and selects complementary facts with
   MMR into a bounded digest (default 6 facts / 1,200 chars). Dates are
   included only for temporal queries when adaptive dates are enabled.
4. **RAG and archive** — indexed documents, archive search, and session recall
   are separate retrieval paths with their own budgets.

Memory does not depend on compaction. Compaction may summarize chat turns;
memory extraction consumes the durable chunks.

## In-chat context

The prompt is not the whole chat. Each turn has:

- system prompt: persona, capability pointer, project instructions, playbook
- native history: durable user/assistant turns after the compaction boundary
- summary anchor: the compaction summary, bounded
- dynamic tail: goal, recent activity, retrieved evidence, current query
- tool evidence: hot results kept short, stale results condensed, large
  originals stored as artifacts
- images: inline image tokens with a fixed reserve

Token controls:

- `context_budget` default 8,000 for the dynamic tail; the provider window is
  resolved separately.
- `retrieval_token_budget` default 6,000.
- memory digest 1,200 chars / 6 facts.
- recent activity keeps up to 2,000 characters of tool output for the newest
  three user turns; older tool rows become tombstones.
- artifact recovery is explicit through `artifact_read`/`artifact_search`.

## Did we take billion-context?

No code references exist. We took the **ideas** that fit a DB-backed harness:
summaries, checkpoints, bounded evidence, prefix-cache awareness, and recovery
artifacts. We did not take the proxy, the four model-facing context tools, the
reversible range ledger, or the hierarchical summary engine.

## Verdict

- Keep the current compaction. Its control plane (thresholds, ordering,
  tool-pair atomicity, checkpoint, archive, fallback) is deterministic and
  auditable; its optional LLM narrative is not. Use `compression_mode:
  receipts` when reproducible context is required.
- If month-long single sessions are a target, add in this order:
  1. `context_search` over archived/compacted ranges (cheap, useful).
  2. `decompress`/span restoration with durable ids.
  3. Background pre-summary before the threshold.
  4. Hierarchical summary tiers.
  5. Provider-native checkpoints last; they are provider-specific and add
     another source of truth.

Do not replace the DB-backed path with a proxy. Add the missing tools and
incremental summaries on top of the durable transcript instead.
