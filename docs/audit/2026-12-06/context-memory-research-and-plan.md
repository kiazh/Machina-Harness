# Context, memory, and continuation: research and plan

Date: 2026-12-06
Worktree: `.worktrees/split-maki` on `perf/memori-recall`
Status: research complete; five-fact arm rejected; adaptive-date policy measured
and shipped as the default

This note does three things:

1. Summarizes what the field currently recommends for agent memory and context
   management, using primary sources.
2. Separates what Machina already does from what it does not.
3. Proposes a measured plan, with acceptance criteria, for token reduction,
   long-term continuation, and context management.

Our own benchmark numbers are labeled **measured here**. Literature numbers are
labeled with their source. They are never mixed into one table.

---

## 1. Where our evidence stands

### 1.1 What is already measured

Held-out LoCoMo, conversations 1–2, 80 questions, fresh index:

| Arm | Judge accuracy | F1 | Evidence tokens |
|---|---:|---:|---:|
| Memory digest, 6 facts, MMR 0.28 | **0.775** [0.688, 0.863] | **0.484** [0.403, 0.568] | **223.9** |
| Token-matched lexical, 254 cap | 0.400 [0.300, 0.512] | 0.262 [0.185, 0.343] | 225.6 |

Paired difference in F1: **+0.221** [+0.135, +0.308]. Judge wins/losses:
**+33 / −3**, McNemar p < 0.001. Judge coverage 1.0, zero parse failures.

Retrieval, same run:

| Granularity | Recall | Hit rate | MRR |
|---|---:|---:|---:|
| Session | 0.749 | 0.850 | 0.686 |
| Turn proxy | 0.445 | 0.5375 | 0.450 |
| Candidate session | 0.876 | — | — |
| Candidate turn | 0.5325 | — | — |

Index provenance: 51 sessions, 357 facts, 38.7% explicit-date coverage, 100%
speaker attribution, 96.1% fact-to-turn mapping. Retrieval cost 1.59 s total,
17.8 ms/question.

This is a clean comparison against a token-matched lexical baseline under the
same answer model and judge. It is **not** a clean before/after for the memory
algorithm: the earlier 0.575 result differed in answer model, judge, extraction
model, token budget, and empty sessions.

### 1.2 What the token sweep shows

Retrieval-only sweep on the fresh index, same 80 questions, no model calls:

| Facts | Tokens | Session recall | Turn recall | Turn hit |
|---:|---:|---:|---:|---:|
| 3 | 121 | 0.671 | 0.398 | 0.500 |
| 4 | 156 | 0.727 | 0.417 | 0.5125 |
| 5 | 190 | 0.749 | 0.439 | 0.5375 |
| 6 | 224 | 0.749 | 0.445 | 0.5375 |

Five facts preserves session recall and hit rate, loses 0.006 turn recall, and
saves 34 tokens (15%). The sixth fact only moves category 1 (multi-hop) by
0.006 turn recall; categories 2–4 are flat from four facts upward. Per-category
token cost at 5 facts: cat1 186.8, cat2 193.6, cat3 181.4, cat4 192.7.

The five-fact answer/judge arm has now run on the same split, answer model,
and judge:

| Arm | Judge | F1 | Tokens |
|---|---:|---:|---:|
| 6 facts | **0.775** | 0.484 | 223.9 |
| 5 facts | 0.7375 | 0.465 | 190.1 |

Paired judge difference for 6 facts: **+3.75 pp**, 95% CI [−2.5, +10.0] pp,
5 wins / 2 losses, McNemar p = 0.45. Paired F1: +0.019 [−0.015, +0.056],
p = 0.30. The difference is not statistically distinguishable at n = 80, but
the point estimate favors six facts, and the losses are spread across
categories 1, 3, and 4 — not concentrated in multi-hop. The per-category judge
scores are 6 facts / 5 facts: cat1 0.792/0.750, cat2 0.917/0.917,
cat3 0.750/0.625, cat4 0.625/0.583.

Conclusion: **do not change the fact default to 5.** Thirty-four tokens is a
small fraction of the full prompt, and the sixth fact buys a non-negative
point estimate. The knee is at 5–6 facts; cutting facts is not where the token
win is.

Per-question artifacts and the paired statistics for both arms are in
`artifacts/heldout-5facts.json`, `artifacts/heldout-6f-adaptive.json`, and
`artifacts/holdout-token-arms-stats.txt`.

### 1.3 Dates are the dominant token overhead

The six-fact digest was re-rendered three ways on the same index, retrieval
only, with identical candidate sets:

| Date policy | Tokens | Δ | Session recall | Turn recall | Turn hit |
|---|---:|---:|---:|---:|---:|
| Always (current) | 223.9 | — | 0.749 | 0.445 | 0.5375 |
| Only on temporal queries | **193.9** | **−13.4%** | 0.749 | 0.445 | 0.5375 |
| Never | 175.9 | −21.4% | 0.749 | 0.445 | 0.5375 |

The recorded date costs about **eight tokens per fact** because `cl100k_base`
splits `· 2023-05-01` into several pieces. Dates are therefore 48 of the 224
tokens, more than the fifth fact saves.

A conservative lexical trigger (`query_needs_dates`) keeps dates on **24 of 24**
temporal questions and on only 7 of the other 56. The 49 questions that lose
their date labels have no temporal cue in the query. Retrieval is unchanged
because the selected facts are identical; only the rendering differs.

This is the cheapest credible reduction: −30 tokens with no evidence change,
and the date anchors are preserved exactly where a question can use them.

The answer/judge arm confirms it:

| Arm | Judge | F1 | Tokens |
|---|---:|---:|---:|
| Dates always | 0.775 | 0.4836 | 223.9 |
| Dates adaptive | **0.7625** | **0.4733** | **193.9** |

Paired difference (always − adaptive): judge **+1.25 pp**, 95% CI [−3.75,
+6.25], 3 wins / 2 losses, McNemar p = 1.0. F1 **+0.010** [−0.025, +0.042],
p = 0.54. Temporal-category judge is **0.917 in both arms**; temporal F1 moves
from 0.688 to 0.651, within sampling noise. The largest category movement is
cat4 judge 0.625 → 0.542, which is also the noisiest small category.

Adaptive minus always is −1.25 pp on judge (95% CI −6.25 to +3.75)
and −0.010 F1 (−0.042 to +0.025). McNemar tests for a difference and
does not establish non-inferiority. The interval crosses the −5 pp quality
margin, and two held-out conversations leave conversation-level uncertainty.
The [production RRF replay](rrf-date-policy.md) confirmed 30 fewer evidence
tokens per answer and also crossed the quality margin. The six-fact default
retains dates. Set `memory_digest_adaptive_dates = true` to enable adaptive labels.

### 1.4 What is not measured

The 0.775 is **static retrieval over a finished index**. It does not test:

- memory updates across sessions,
- contradiction resolution,
- failed-attempt carryover,
- what survives a compaction boundary,
- recency vs relevance,
- repeat-dead-end rate,
- context budget competition between state, recent turns, and retrieved memory.

That gap is the main subject of this plan.

---

## 2. What the field currently recommends

### 2.1 The shared framing: context is a finite attention budget

Anthropic's context-engineering guidance is the clearest statement of the
current consensus: good context engineering is finding **the smallest set of
high-signal tokens** that maximizes the likelihood of the desired outcome.
Performance degrades as input grows even when the window is large; this is
"context rot", documented across 18 models by Chroma. The practical consequence
is that bigger windows do not remove the need to select, compress, and evict.
Anthropic explicitly recommends three long-horizon techniques: compaction,
structured note-taking, and sub-agent isolation.

Chroma's controlled experiments add two details that matter for us:

- **Focused input beats full input.** On LongMemEval questions, focused prompts
  averaged about 300 tokens; full prompts averaged about 113k. Every model did
  better on the focused version. That is direct support for a small, selected
  digest over dumping history.
- **Distractors hurt non-uniformly, and more as context grows.** Topically
  related but wrong facts are worse than unrelated filler. Our MMR diversity
  and lexical baseline controls are the right instinct; the next step is to
  test distractors explicitly.

Sources: Anthropic, *Effective context engineering for AI agents* (2025-09-29);
Hong, Troynikov, Huber, *Context Rot* (Chroma, 2025-07-14).

### 2.2 The four operations: write, select, compress, isolate

LangChain's widely-cited breakdown groups agent context work into four
operations:

- **Write**: save state outside the window (scratchpads, memories, files).
- **Select**: pull the right memory, tool, or document into the window.
- **Compress**: summarize, trim, or prune what is already there.
- **Isolate**: split context across sub-agents, sandboxes, or state objects.

This is a useful audit frame because Machina currently has strong *select*
(retriever + digest), partial *compress* (tail compaction), partial *write*
(consolidator memory, durable transcript), and weak *isolate* (sub-agents exist
but memory/context is not partitioned per role).

Microsoft's agent curriculum names the failure modes more concretely:

- **Context poisoning**: a hallucination or error enters context and is
  repeatedly referenced.
- **Context distraction**: accumulated history overwhelms the current task.
- **Context confusion**: too many tools or irrelevant context causes bad tool
  choice.
- **Context clash**: conflicting information arrives in stages and the old
  value stays in context.

Microsoft's fixes are validation/quarantine, summarization, tool loadout
management (keep the active set small; research cited there recommends fewer
than 30 tools), and pruning or explicitly overriding outdated instructions.
It also recommends **inspecting context**: record selection counts, compression
ratios, isolation decisions, and memory/RAG ids rather than raw prompts. That
last point is directly applicable to our benchmark artifacts.

Source: Microsoft, *AI Agents for Beginners*, lessons 12 (context engineering)
and 13 (memory).

### 2.3 Compaction and tool-result clearing are the highest-leverage harness levers

Anthropic's production numbers are the strongest public evidence for context
management as a product feature, not a research toy:

- Context editing alone improved an internal agentic-search evaluation by
  **29%**.
- Memory tool + context editing improved it by **39%**.
- In a 100-turn web-search evaluation, context editing cut token consumption by
  **84%** while letting agents finish workflows that otherwise exhausted the
  window.

The mechanism is deliberately boring: clear stale tool calls and results when
approaching the limit, keep the conversation flow, and persist important
learnings in a file-based memory directory outside the window. Anthropic's own
compaction guidance is to **maximize recall first**, then improve precision;
over-aggressive compaction loses subtle context whose importance appears later.

Source: Anthropic, *Managing context on the Claude Developer Platform*
(2025-09-29); *Effective context engineering for AI agents*.

### 2.4 Tool definitions and tool results are a separate token problem

Anthropic's code-execution-with-MCP work shows a 98.7% token reduction
(150,000 → 2,000 tokens) by presenting tools as a filesystem of code APIs and
loading only the definitions needed. The same principle applies to large tool
results: filter and transform in the execution environment, return only the
summary.

This matters for Machina because our harness has many tools and large tool
outputs. The memory digest is only one part of the per-turn token bill. A
context governor that ignores tool definitions and tool results will leave most
of the savings on the table.

Source: Anthropic, *Code execution with MCP* (2025-11-04).

### 2.5 The Manus lessons: stability, restorable compression, recitation, and keeping failures

Manus's production write-up is the most direct "harness sphere" account of what
breaks in long agent loops. The lessons that transfer:

- **Design around the KV-cache.** Keep the prefix stable and the context
  append-only; a timestamp at the top of the system prompt can destroy cache
  hits. This is why our compaction boundary and append-only prefix matter.
- **Mask, don't remove, tools.** Dynamically adding/removing tool definitions
  mid-loop invalidates the cache and confuses references to old tools. Prefer
  masking or constrained decoding.
- **Use the file system as context.** Keep identifiers (paths, URLs) and load
  content on demand. Compression must be **restorable**: drop a page body but
  keep its URL; drop a file body but keep its path.
- **Recite the plan.** Rewriting a `todo.md` pushes the goal into the recent
  attention span and fights lost-in-the-middle drift.
- **Keep the wrong stuff in.** Erasing failures removes evidence. Seeing a
  failed action and its error is what shifts the model away from repeating it.
  Error recovery is a better indicator of agentic behavior than clean traces.
- **Don't get few-shotted into a rut.** Uniform action/observation patterns
  cause mimicry and drift; small structured variation helps.

The "keep the wrong stuff in" point is the strongest external support for the
dead-context feature the user asked about. It is also the opposite of the
common instinct to clean the trace before retrying.

Source: Yichao Ji, *Context Engineering for AI Agents: Lessons from Building
Manus* (2025-07-18).

### 2.6 Evolving playbooks: the best match for "remember not to repeat dead work"

ACE (Agentic Context Engineering) treats context as an evolving **playbook**
rather than a summary. Three roles — Generator, Reflector, Curator — produce
trajectories, distill insights, and integrate them incrementally. Each
playbook bullet has metadata (a unique id and counters for how often it was
helpful or harmful) and content that captures a small unit: a reusable
strategy, a domain concept, or a **common failure mode**.

The design explicitly targets two failure modes of naive summarization:

- **Brevity bias**: concise summaries drop domain insights.
- **Context collapse**: iterative rewriting erodes details over time.

ACE avoids collapse with structured, incremental delta updates and a
grow-and-refine curation step. Reported gains: **+10.6% on agents** and
**+8.6% on domain-specific benchmarks**, with ICLR 2026 acceptance.

This is the closest research analogue to an attempt ledger. The important
detail is not "store failures"; it is **structured bullets with provenance and
helpful/harmful counters**, updated incrementally instead of rewritten.

Source: Zhang et al., *Agentic Context Engineering: Evolving Contexts for
Self-Improving Language Models*, arXiv:2510.04618.

### 2.7 Memory hierarchies: MemGPT/Letta, Mem0, A-MEM

**MemGPT** introduced virtual context management: treat the window like RAM and
move data between tiers, with interrupts. **Letta** (the successor) exposes
this as memory blocks: labeled, size-limited sections that are always visible,
plus archival memory for retrieval. Memory blocks are agent-managed and
shareable. Letta's **sleep-time compute** work shows that thinking offline
about a context before queries arrive can reduce test-time compute by about 5×
for the same accuracy, with further accuracy gains when the query is
predictable.

**Mem0** uses a two-phase extraction/update pipeline: an LLM extracts candidate
memories, then an update phase decides add/modify/delete against existing
memory. Reported on LoCoMo: 26% relative improvement in LLM-as-judge over
OpenAI's memory, 91% lower p95 latency, and >90% token savings versus
full-context. Mem0 with graph memory adds about 2% overall.

**A-MEM** follows the Zettelkasten method: each memory note gets structured
attributes (context, keywords, tags), links to related notes, and can trigger
**memory evolution** — new memories update the representations of old ones.
This is a useful model for supersession, though it is LLM-driven and therefore
less deterministic than a last-write rule.

Sources: Packer et al., *MemGPT*, arXiv:2310.08560; Letta docs, *Memory blocks*;
Lin et al., *Sleep-time Compute*, arXiv:2504.13171; Chhikara et al., *Mem0*,
arXiv:2504.19413; Xu et al., *A-MEM*, arXiv:2502.12110.

### 2.8 What the benchmarks actually test — and where they fail

This is the part most relevant to "continuation" and "context management".

**LongMemEval** (ICLR 2025) tests five abilities: information extraction,
multi-session reasoning, knowledge updates, temporal reasoning, and abstention.
It provides session-level and turn-level evidence labels, which is why it is a
better continuation benchmark than LoCoMo alone.

**MemoryAgentBench** (ICLR 2026) tests four competencies: accurate retrieval,
test-time learning, long-range understanding, and selective forgetting /
conflict resolution. Its FactConsolidation task presents numbered facts where
later statements contradict earlier ones and explicitly tells the agent that
newer facts have larger serial numbers. Even so, reported multi-hop conflict
accuracy is in the single digits (at most about 7%), and the best reported RAG
system reaches about 54% single-hop. This is the clearest evidence that
**conflict resolution is not solved by better retrieval**.

**LongMemEval-V2** (2026) moves from user-history recall to environment
experience. It tests static state recall, dynamic state tracking, workflow
knowledge, **environment gotchas** (recurring local failure modes and traps),
and premise awareness. Histories go up to 500 trajectories and 115M tokens.
Best reported method: AgentRunbook-C at **72.5%** average accuracy, versus
**48.5%** for the strongest RAG baseline and **69.3%** for an off-the-shelf
coding-agent baseline, with coding-agent methods paying high latency. This is
the closest public benchmark to the "dead context" problem: it explicitly
rewards remembering environment-specific traps.

**Post-retrieval assembly** (COLM 2026 workshop) isolates the failure further.
The paper separates evidence identification from final policy execution. On
FactConsolidation at 262K tokens, a structured assembly pipeline reaches
82%/93% single-hop and 27%/41% multi-hop with gpt-4o-mini/gpt-4o, exceeding all
reported MAB v3 results. A controlled comparison attributes most of the gain to
**separating evidence extraction from policy execution**, not to the freshness
operator itself (+10.8 pp average, +21 pp at 262K; changing only the final
policy executor contributed 2.0 pp). On LongMemEval the advantage was not
significant (26/45 vs 29/45, p=0.45), bounding the claim to current-value
questions with explicit version metadata.

The design implication is important: do not ask one model call to retrieve,
resolve conflicts, suppress stale facts, and answer. Retrieve evidence, then
apply a deterministic/current-view policy, then answer.

Sources: Wu et al., *LongMemEval*, arXiv:2410.10813; Hu, Wang, McAuley,
*MemoryAgentBench*, arXiv:2507.05257; Wu et al., *LongMemEval-V2*,
arXiv:2605.12493; Reddy & Challaram, *Reliable Post-Retrieval Assembly for
Agent Memory*, arXiv:2606.01435.

### 2.9 The methodology consensus

Across Anthropic, Microsoft, LangChain, Manus, Letta, ACE, and the benchmarks,
the same architecture keeps appearing:

1. **A stable, small, always-visible state block** (goal, constraints, current
   plan, key user facts). Not retrieved; always there.
2. **Just-in-time retrieval** for everything else, keyed by lightweight
   identifiers, with progressive disclosure.
3. **Structured compression**, not tail truncation: keep decisions, failed
   attempts, open questions, and constraints; drop redundant tool output.
4. **Deterministic assembly** of retrieved evidence before generation:
   dedupe, resolve freshness, mark provenance, disclose omissions.
5. **Externalized memory** (files, blocks, ledgers) that survives compaction and
   is restorable.
6. **Evaluation on incremental, multi-session tasks**, not only static QA.
7. **Telemetry on context decisions** (what was selected, compressed, evicted,
   and why), because otherwise regressions are invisible.

The rest of this document maps that architecture onto Machina.

---

## 3. What Machina already has

| Capability | Where | Status |
|---|---|---|
| Hybrid dense/sparse retrieval | `machina/memory/retriever.py` | Working; local `model2vec` dense lane |
| MMR digest with omission disclosure | `machina/memory/digest.py` | Working; 6 facts, 1200-char cap |
| Session ingestion + extraction + dedup | `machina/memory/consolidator.py` | Working; 357 facts from 51 sessions |
| Forgetting/decay ranking | `machina/memory/forgetting.py` | Working as a ranking factor |
| Weak-memory eviction | `machina/memory/store.py` | Working by threshold/cap |
| Durable transcript + compaction | `machina/core/context.py`, `continuity.py` | Working; high/low watermark, 4,000-char summary |
| Prompt budgeting + omission | `machina/core/assembler.py` | Working |
| Model context windows | `machina/core/context_windows.py` | Working |
| Session recall (manual tool) | `machina/core/session_recall.py` | Working; agent-invoked |
| Memory blocks / always-visible state | — | **Missing** |
| Attempt ledger / dead-end memory | — | **Missing** |
| Supersession / current-view filtering | — | **Missing** |
| Single context governor | — | **Missing** |
| Continuation benchmark | — | **Missing** |
| Context-decision telemetry | partial | **Incomplete** |

The honest summary: Machina has a good **retrieval** layer and a serviceable
**volume-control** layer. It does not yet have a **state** layer or an
**assembly** layer, and it has no way to measure continuation.

---

## 4. Plan

The plan is ordered by evidence and cost. Each phase has a gate; do not start
the next phase if the gate fails.

### Phase 0 — Finish the measurement (done)

**Result:** the 223.9 tokens break down exactly as:

| Component | Tokens | Share |
|---|---:|---:|
| Fact content | 136.6 | 61.0% |
| Dates in labels | 48.0 | 21.4% |
| Category labels | 18.6 | 8.3% |
| Header | 11.0 | 4.9% |
| Omission line | 5.0 | 2.2% |
| Separators | 4.7 | 2.1% |

Fact text is only 61% of the digest, so cutting fact length has little
headroom. The five-fact arm was 3.75 pp worse on judge (n.s.) and is rejected
as a default. `digest_text` is now recorded in retrieval artifacts for future
audits.

### Phase 1 — Token reduction without answer loss (2–3 days)

**Goal:** 15–30% fewer evidence tokens at equal or better answer quality.

Levers, in order of measured value:

1. **Adaptive date labels (measured opt-in).** −13.4% tokens, identical
   retrieval, and dates kept on all temporal questions. Both arms scored
   22/24 on temporal judge accuracy. The overall quality interval and token
   reduction have yet to clear the full phase gate below.
2. **Header and omission compression.** `[memory digest: 6 of 357 facts]` plus
   `[+351 omitted]` costs 16 tokens on every question (7.1%). A compact form
   such as `[6/357 facts | +351 omitted]` keeps disclosure and should save
   roughly eight tokens. Measure, then ship.
3. **Shorter date rendering for temporal queries.** `2023-05-01` is expensive
   under `cl100k_base`. Test `2023-05` or `May 2023` on temporal questions
   only. Day precision may be required for “what day” questions, so this needs
   an answer ablation before shipping.
4. **Adaptive k by query features.** With dates adaptive, the remaining gain is
   small: 5 facts saves another 44 tokens but costs 3.75 pp judge (n.s.).
   Restrict any reduction to non-temporal questions only, and require a
   non-inferiority result before shipping. Do not route on gold category.
5. **Near-duplicate merge.** Merge facts with high cosine similarity and
   compatible metadata into one line; keep the newer date. Retrieval sweep
   first, answer arm only if retrieval is neutral.
6. **Per-fact content cap.** Current cap is 320 chars; mean fact is ~31 tokens.
   A 200-char cap will not bite most facts. A 120-char cap will, and needs an
   answer ablation. Prefer query-focused sentence selection over blind
   truncation.
7. **Optional local cross-encoder rerank.** A stronger reranker may let 4 facts
   match 6-fact recall. This is a quality lever, not a token lever, and it adds
   latency. Evaluate only if the cheap levers leave a recall gap.

Gate:

- ≥15% token reduction with judge non-inferior (lower CI bound > −5 pp) and no
  category regression worse than 10 pp.
- Adaptive dates must preserve temporal-category accuracy explicitly; an
  aggregate win that hides a temporal loss does not ship.

### Phase 2 — Assembly layer: supersession and current-view filtering (3–5 days)

**Goal:** stop stale facts from competing with current ones.

Design:

- Add structured fields to memory entries: `subject`, `relation`, `value`,
  `valid_from`, `valid_to`, `supersedes`, `source_session`, `confidence`.
- At write time, detect likely contradictions (same subject+relation, different
  value) and create a `supersedes` edge. Do not delete the old fact; mark it
  historical so it remains available for temporal questions.
- At read time, assemble a **current view** by default: filter out superseded
  facts unless the query is explicitly about the past.
- Keep evidence extraction and policy execution separate. Retrieval returns
  candidates; the assembler applies freshness, dedupe, and provenance; the
  answer model sees the assembled view.
- Prefer deterministic last-write resolution where timestamps are reliable.
  Do not ask the LLM to track freshness in the same call that answers.

Evaluation:

- Build a 50-question update suite from LoCoMo conversations: introduce a
  controlled change at session N, ask at session N+1 and N+3. Measure
  current-fact accuracy and stale-fact rate.
- Add a FactConsolidation-style single-hop and multi-hop subset if licensing
  and size permit.

Gate:

- Current-fact accuracy improves by ≥10 pp over the 6-fact baseline.
- Stale-fact rate falls below 10%.
- No LoCoMo regression outside the temporal category.

### Phase 3 — Attempt ledger: dead-work memory (3–5 days)

**Goal:** remember failed actions and abandoned plans so the agent does not
repeat them.

Schema (small, structured, scope-aware):

```text
attempt_id, task_signature, action, outcome, reason, scope,
status (failed | abandoned | superseded), created_at, last_seen_at,
evidence_ref (tool call id / transcript id), retry_precondition
```

Extraction:

- From failed tool calls: normalized action + error class + short reason.
- From abandoned plans: the plan step, why it was dropped, and what changed.
- Deduplicate by normalized `(task_signature, action, error_class)`.
- Do not record transient network blips as durable dead ends; require either a
  repeated failure or an explicit abandonment.

Retrieval and injection:

- When a new plan step overlaps an existing attempt signature, retrieve the
  ledger entry.
- Inject a tiny **"Do not retry"** block: at most 3 bullets, at most ~80
  tokens, each with the failed action, the reason, and the precondition that
  would make a retry valid.
- Expire or invalidate when the precondition changes (new dependency version,
  different working directory, user changed the constraint).
- Keep the full failure evidence in the transcript/files; the block is an index,
  not a replacement.

Why this shape:

- ACE's bullets with helpful/harmful counters are the closest validated design.
- Manus's "keep the wrong stuff in" says the evidence must remain, not be
  scrubbed.
- LME-V2's "environment gotchas" is the benchmark ability this targets.
- MemoryAgentBench's conflict-resolution failure says do not rely on the answer
  model to reconcile this on its own.

Evaluation:

- Synthetic task suite with 20–30 traps: a command that always fails, a file
  that does not exist, an API that requires a different parameter, a plan that
  was abandoned because of a constraint.
- Metrics: repeat-dead-end rate, time-to-recovery, tokens wasted on repeats,
  false suppression rate (blocking a valid retry).

Gate:

- Repeat-dead-end rate reduced by ≥30%.
- False suppression <5%.
- Token overhead ≤5% on tasks with no relevant dead ends.

### Phase 4 — Context governor and structured state block (3–5 days)

**Goal:** one budget, one state block, and structured compaction instead of
tail truncation.

State block (always visible, small, bounded):

```text
Goal:
Constraints:
Done:
Failed / do not retry:
Next:
Open questions:
```

Governor responsibilities per turn:

- Allocate a shared token budget across: state block, recent turns, memory
  digest, session recall, dead-work block, tool definitions.
- Prefer the state block and constraints first; retrieved memory next; recent
  turns last.
- Clear stale tool results; keep the call metadata and a restorable reference.
- Recite the goal and next step at the end of the context (Manus's recitation).
- Record selection counts, compression ratio, eviction reasons, and cache-prefix
  stability.

Replace tail compaction:

- On high watermark, build a structured state block from the evicted slice:
  goal, constraints, decisions, failed attempts, open questions, and file/URL
  references.
- Keep the durable transcript authoritative; the state block is a restorable
  index, not the only copy.
- Maximize recall first (Anthropic), then tune precision.

Gate:

- Constraint retention after compaction ≥90% on a controlled test.
- Tokens per turn down ≥20% versus tail compaction at equal task success.
- No increase in repeated work after compaction.

### Phase 5 — Continuation and context benchmark (5–7 days)

**Goal:** measure continuation and context management separately from static
retrieval.

The [live continuation baseline](continuation-baseline.md) covers a first
synthetic cross-session update and forced-compaction replay. The checkpoint
artifact records model answers, judge labels, context tokens, and wall time.
The 50-checkpoint held-out suite is the next evaluation unit.

Build a small, reproducible suite rather than running all of LongMemEval:

| Suite | What it tests | Source / construction |
|---|---|---|
| C0 static recall | Current LoCoMo retrieval | Existing harness |
| C1 knowledge update | New value wins; old value available for past questions | LoCoMo edits + FactConsolidation subset |
| C2 temporal reasoning | Dates, ordering, durations | LoCoMo cat 2/3 + LongMemEval temporal |
| C3 multi-session synthesis | Combine facts across sessions | LoCoMo cat 1 + LongMemEval multi-session |
| C4 abstention | Say "not enough evidence" | LongMemEval abstention |
| C5 compaction survival | Constraint introduced before compaction, queried after | Synthetic, forced compaction |
| C6 environment gotchas | Do not repeat a known failing action | Synthetic tool-trap tasks |

Metrics:

- Current-fact accuracy and stale-fact rate.
- Update latency: sessions until the new value is used.
- Cross-session recall and abstention correctness.
- Repeat-dead-end rate and false suppression rate.
- Constraint retention after compaction.
- Context utilization: relevant tokens / total tokens.
- Redundancy rate: repeated n-grams in the prompt.
- Tokens per turn, compaction count, latency, model calls.
- Prefix-cache hit rate where the provider exposes it.

Minimal scenario format (one JSON object per line, replayable without a
database):

```json
{
  "scenario_id": "update-001",
  "sessions": [
    {"session": 0, "turns": [{"speaker": "user", "text": "..."}]},
    {"session": 3, "turns": [{"speaker": "user", "text": "..."}]}
  ],
  "checkpoints": [
    {"after_session": 1, "question": "...", "gold": "...",
     "kind": "current_value"},
    {"after_session": 3, "question": "What was the value in session 0?",
     "gold": "...", "kind": "historical_value"}
  ],
  "constraints": ["..."],
  "traps": [{"action": "...", "expected_failure": "..."}]
}
```

The runner feeds sessions in order, answers each checkpoint with only the
state available at that point, and records the full prompt/token accounting.
`kind` selects the metric family; it is not shown to the model.

Protocol:

- Same answer model and judge as the LoCoMo runs.
- Held-out conversations; no tuning on the evaluation split.
- Record per-question outputs and judge labels.
- Report CIs and paired tests; do not report a single aggregate without
  per-category data.
- Keep oracle-evidence and retrieval-only numbers clearly labeled.

Gate:

- The suite runs reproducibly and produces a baseline report for the current
  memory system.
- At least one continuation ability (C1 or C5) shows a measured improvement
  from Phase 2/4.

### Phase 6 — Product integration and reporting (2–3 days)

- Wire the state block and ledger into the production turn path behind flags.
- Add telemetry to the audit artifacts.
- Update `docs/audit/2026-12-05/memory-benchmark-audit.md` or add a successor
  note with the new numbers.
- Keep the Memori comparison in a separate table with the same split, answer
  model, and judge.
- Small commits, one phase at a time.

---

## 5. What to copy, and what not to copy

### Copy

- **Anthropic**: smallest high-signal set; compaction with recall first;
  tool-result clearing; memory tool; sub-agent isolation.
- **Manus**: stable prefix; append-only; restorable compression; filesystem as
  memory; todo recitation; keep failures as evidence.
- **Microsoft**: the four failure modes; pruning contradictory context;
  tool-loadout discipline; context inspection telemetry.
- **ACE**: structured bullets with provenance and helpful/harmful counters;
  incremental delta updates; grow-and-refine.
- **Letta**: labeled, size-limited, always-visible memory blocks; offline
  consolidation (sleep-time compute) where latency allows.
- **Mem0**: explicit add/modify/delete update phase; hybrid vector + graph
  storage.
- **Post-retrieval assembly**: separate evidence identification from policy
  execution; deterministic freshness where possible.
- **LongMemEval / MemoryAgentBench / LME-V2**: evaluate updates, abstention,
  conflict resolution, and environment gotchas, not just static QA.

### Do not copy

- **Do not rely on a single LLM call to retrieve, resolve conflicts, suppress
  stale facts, and answer.** The post-retrieval assembly result shows this is
  the reliability boundary.
- **Do not erase failed actions to clean the trace.** Manus's evidence says the
  opposite; the model needs the error to update its prior.
- **Do not dynamically add/remove tool definitions mid-loop.** It breaks the
  cache and confuses references; mask instead.
- **Do not tail-truncate as the primary compaction policy.** It keeps recent
  tool spam and drops early constraints. Use a structured state block.
- **Do not over-compress facts by default.** Measure answer impact; prefer
  selection and dedupe before truncation.
- **Do not claim a memory improvement from a confounded before/after.** Keep
  the same answer model and judge, or label the comparison as confounded.

---

## 6. Open questions

1. ~~Does the 5-fact answer arm hold?~~ No. It is 3.75 pp worse on judge
   (n.s.), with losses spread across categories. Six stays.
2. ~~How much of the 223.9 tokens is label/header overhead?~~ Dates are 48
   tokens; labels and header are roughly 22. Fact content is the remainder.
3. Can a query-feature router predict multi-hop well enough to justify adaptive
   k? If not, uniform 5 is the safer win.
4. Can the extractor reliably produce subject/relation/value triples from
   LoCoMo facts? If not, supersession needs a lighter heuristic (same speaker +
   same entity + contradictory value) and should be scoped to high-confidence
   cases.
5. Does the attempt ledger generalize beyond coding/tool tasks? The first
   evaluation should be tool-trap tasks, not open-ended chat.
6. Is the 4,000-character continuity summary actually used by the model in
   practice, or is it mostly a prefix anchor? Instrument before redesigning.
7. What is the cost of the continuation suite in model calls, and can it run
   with the local answer model for iteration, reserving the ChatGPT/Copilot
   pair for final numbers?

---

## 7. Recommended immediate next actions

1. Keep six facts and reuse the adaptive-date artifacts as the measured baseline.
2. Run the continuation replay as a separate gate for update, historical,
   abstention, and context-survival behavior.
3. Implement [memory supersession](../../../openspec/changes/memory-supersession/proposal.md)
   against the continuation baseline. Follow with the
   [attempt ledger](../../../openspec/changes/attempt-ledger/proposal.md)
   and its tool-retry counterfactuals.
4. Defer header compression until a paired answer run can measure its gain.

The token question and the dead-context question are the same architectural
question: what belongs in the always-visible state, what belongs in retrieval,
and what must never be silently dropped. The plan above answers that in that
order.

---

## References

1. Anthropic, *Effective context engineering for AI agents*, 2025-09-29.
   https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
2. Anthropic, *Managing context on the Claude Developer Platform*, 2025-09-29.
   https://www.anthropic.com/news/context-management
3. Anthropic, *Code execution with MCP: Building more efficient agents*,
   2025-11-04. https://www.anthropic.com/engineering/code-execution-with-mcp
4. Hong, Troynikov, Huber, *Context Rot: How Increasing Input Tokens Impacts
   LLM Performance*, Chroma, 2025-07-14.
   https://research.trychroma.com/context-rot
5. Microsoft, *AI Agents for Beginners*, lesson 12 (context engineering).
   https://microsoft.github.io/ai-agents-for-beginners/12-context-engineering/
6. Microsoft, *AI Agents for Beginners*, lesson 13 (memory).
   https://microsoft.github.io/ai-agents-for-beginners/13-agent-memory/
7. Yichao Ji, *Context Engineering for AI Agents: Lessons from Building Manus*,
   2025-07-18.
   https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus
8. Zhang et al., *Agentic Context Engineering: Evolving Contexts for
   Self-Improving Language Models*, arXiv:2510.04618.
   https://arxiv.org/abs/2510.04618
9. LangChain, *Context Engineering*, 2025-07-02.
   https://blog.langchain.com/context-engineering-for-agents/
10. Packer et al., *MemGPT: Towards LLMs as Operating Systems*,
    arXiv:2310.08560. https://arxiv.org/abs/2310.08560
11. Letta, *Memory blocks (core memory)*.
    https://docs.letta.com/guides/agents/memory-blocks
12. Lin et al., *Sleep-time Compute: Beyond Inference Scaling at Test-time*,
    arXiv:2504.13171. https://arxiv.org/abs/2504.13171
13. Chhikara et al., *Mem0: Building Production-Ready AI Agents with Scalable
    Long-Term Memory*, arXiv:2504.19413. https://arxiv.org/abs/2504.19413
14. Xu et al., *A-MEM: Agentic Memory for LLM Agents*, arXiv:2502.12110.
    https://arxiv.org/abs/2502.12110
15. Wu et al., *LongMemEval: Benchmarking Chat Assistants on Long-Term
    Interactive Memory*, arXiv:2410.10813. https://arxiv.org/abs/2410.10813
16. Hu, Wang, McAuley, *Evaluating Memory in LLM Agents via Incremental
    Multi-Turn Interactions* (MemoryAgentBench), arXiv:2507.05257.
    https://arxiv.org/abs/2507.05257
17. Wu et al., *LongMemEval-V2: Evaluating Long-Term Agent Memory Toward
    Experienced Colleagues*, arXiv:2605.12493.
    https://arxiv.org/abs/2605.12493
18. Reddy & Challaram, *Reliable Post-Retrieval Assembly for Agent Memory:
    Separating Evidence Extraction from Policy Execution*, arXiv:2606.01435.
    https://arxiv.org/abs/2606.01435
19. Mei et al., *A Survey of Context Engineering for Large Language Models*,
    arXiv:2507.13334. https://arxiv.org/abs/2507.13334
20. Hu et al., *Memory in the Age of AI Agents*, arXiv:2512.13564.
    https://arxiv.org/abs/2512.13564
