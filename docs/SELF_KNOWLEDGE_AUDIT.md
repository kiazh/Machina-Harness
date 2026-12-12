# Self-knowledge audit

Date: 2026-12-12. Scope: the 12,510-character / 2,795-token brief produced by
`machina.core.self_knowledge.capability_context` at commit `4a5d74d`, before the
deep-model change. Measurements are deterministic and offline; see
`compare/self-knowledge/before_results.json` and
`compare/self-knowledge/bench_self_knowledge.py`.

## Verdict

**Score: 54 / 100.** The brief is a useful orientation sheet with an honest
voice, but it is not deep self-knowledge. It names most inventories and omits
the contracts that answer "how", "why", "what may you change", and "what can go
wrong". It is also hand-maintained and already drifts from the checkout.

| Dimension | Weight | Score | Evidence |
| --- | ---: | ---: | --- |
| Breadth | 20 | 11 | All 73 tools, 19 providers, 22 mechanisms, 4 modes, and 15 groups are named through `capability_index`; 7/9 current surfaces (A2A and ACP absent); 0/10 playbooks and 0/6 workflows are named at all. |
| Depth | 20 | 7 | One-to-three-sentence feature entries. No request lifecycle, module boundary, tool effects, surface entry point, approval digest, memory/RAG contract, artifact/reducer path, or per-playbook procedure. |
| Accuracy and drift resistance | 20 | 11 | Correct on most subsystem claims, but stale on canonical facts and incomplete on auth. No source citations or live pins. |
| Self-query usefulness | 15 | 8 | Direct-answer instruction is good; the brief is unstructured, has no section index, and cannot answer most deep questions without guessing. |
| Boundaries and safety | 10 | 5 | RSI scope and "no code or weights" are stated. Limitations, failure modes, non-goals, and explicit forbidden self-changes are scattered or absent. |
| Token efficiency | 10 | 9 | Normal turns are excellent (532 chars / 118 tokens). The self brief spends 2,795 tokens on shallow coverage, so value per token is poor. |
| Maintainability | 5 | 3 | `FEATURES` is manually curated; tests pin names but not facts, and no generated document or byte-stable source exists. |

## Deterministic coverage

`compare/self-knowledge/before_results.json` scores an entity as covered only
when the brief both **names** it and carries the **detail** needed to answer
about it (effects, entry point, semantics, or trigger).

| Category | Entities | Named | Detailed | Score |
| --- | ---: | ---: | ---: | ---: |
| Tools | 73 | 73 | 0 | 50.0% |
| Providers | 19 | 19 | 0 | 50.0% |
| Surfaces | 9 | 7 | 0 | 38.9% |
| Mechanisms | 22 | 22 | 0 | 50.0% |
| Playbooks | 10 | 0 | 0 | 0.0% |
| Modes | 4 | 4 | 0 | 50.0% |
| Tool groups | 15 | 15 | 0 | 50.0% |
| Workflows | 6 | 0 | 0 | 0.0% |
| **Overall** | **158** | **140** | **0** | **44.3%** |

The 38-question corpus in the same script passed **2/38**; the detector routed
only **8/38**. Examples that failed: "What are your limitations?", "How does
your memory work?", "How do your approvals work?", "What are your playbooks?",
"How do your plugins work?", and "Can you change yourself?".

## Token cost

| Surface | Chars | Tokens (cl100k) | Assessment |
| --- | ---: | ---: | --- |
| Self-query brief (before) | 12,510 | 2,795 | Thin for its size; no section structure or index. |
| Normal-turn compact brief | 532 | 118 | Correctly bounded; keep byte-identical. |
| `catalog("all")` JSON | 22,279 | 5,509 | Useful on demand, but only seven sections and no deep pages. |

## Top gaps

1. **No playbooks or workflows.** The brief never names the ten deterministic
   checklists or the six end-to-end recipes, so "how do you fix a bug / install
   a skill / change a setting" has no canonical answer.
2. **Inventory names without semantics.** All 73 tools appear as a comma list;
   none carries declared effects, approval behavior, or when-to-use guidance.
   The same is true for providers, surfaces, and mechanisms.
3. **No architecture.** Missing `TurnLifecycle`/`TurnEngine`, the fenced claim,
   owner-token release, persist-before-provider, the tool batch/broker, the
   request gate, and durable data groups.
4. **No surface entry points.** The brief says "HTTP API" and "MCP server" but
   not `/health`, `/ready`, `/metrics`, `/rpc`, A2A, ACP, the MCP shim tools, or
   approval-pause semantics. A2A and ACP are absent entirely.
5. **Authority stops at labels.** Modes are named, but the digest-v3 fields,
   one-shot claim, revalidation, base revision, grant scope, irreversible-send
   rule, and delegation ceiling are not stated.
6. **Subsystem contracts are shallow.** Memory digest bounds, pending approval,
   provenance/forgetting, RAG hybrid/rerank defaults, compaction thresholds and
   checkpoint, artifact retention/ACL, reducer formats, and prompt-cache
   capability gating are missing or one clause deep.
7. **No limitations or failure modes section.** Cancellation cannot undo
   effects, crash cannot prove completion, redaction is not universal, ask is
   not a sandbox, full mode is no-approval host authority, OpenSpec is not an
   autonomous runner, and no hosted SLA exists.
8. **Self-change rules are incomplete.** One paragraph permits config/UI/edits
   but never states the forbidden set: auth files, self-granted permissions,
   widened delegation, bypassed approvals, fabricated evidence, unaccepted RSI
   proposals.
9. **Accuracy drift is already present.**
   - "53 UI skins" — the checkout defines **72** in `ui/src/design/theme.ts`
     (pinned by `tests/test_self_model.py`).
   - `machina auth chatgpt|copilot|status|logout` omits the supported `grok` and
     `opencode-go` subscription flows (`docs/SETUP.md`).
   - No canonical counts or source citations, so readers cannot tell a live
     registry fact from stale prose.
10. **No deep catalog.** `harness_catalog` offers only `summary`, `tools`,
    `providers`, `vocabularies`, `surfaces`, `workflows`, and `all`. There is no
    section index or precise page for architecture, authority, context,
    delegation, extensions, operations, limits, or self-change.
11. **Narrow detector.** The regex misses ordinary phrasings about memory, RAG,
    approvals, routing, plugins, limitations, and self-change (8/38 routed).
12. **No generation or pinning strategy.** Prose and live inventories live in
    different files with no byte-stable document and no fact-level test.

## What good looks like

The replacement in `machina/core/self_model.py` is the single source for the
deep prompt brief and the generated `docs/SELF_MODEL.md`. It names every live
entity with its detail, adds a section index backed by
`harness_catalog(section=<id>)`, keeps normal turns on the unchanged compact
brief, and pins names, counts, config keys, paths, and the generated document in
`tests/test_self_model.py` plus the deterministic corpus in
`compare/self-knowledge/`.

Measured after the change: deep brief **33,257 chars / 7,362 tokens**, compact
brief **532 chars / 118 tokens**, entity coverage **100%**, and corpus
**38/38** with **38/38** routed.
