# LoCoMo 90+ investigation — measured ceilings and the limiting metric

Date: 2026-12-12  
Dataset: `locomo10.json`, SHA-256 `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`  
Answer/extraction: `opencode-go/muse-ember-1.1-free`, `MACHINA_REASONING_EFFORT=max`  
Judge: `copilot/gpt-4.1` (separate from the answer model)  
Split: conversations 1–2, 80 held-out questions (24 multi-hop, 24 temporal, 8 open-domain, 24 single-hop); conversation 0 is the tuning set.

## Bottom line

**0.90 was not reached.** Token F1 and turn-proxy recall are ruled out by deterministic ceilings. Judge accuracy is limited by the answer model on gold evidence: under the stricter rubric the ceiling is 75.0% (CI upper 83.8), so 90 is not reachable; under the published rubric the best arm is 85.0% and the oracle 82.5% (CI upper 90.0), so the point estimates miss 90 but the sample cannot exclude it at the upper edge. The limiting component is the answer model on gold evidence, not retrieval:

- Gold **dialogue turns** to the same answer model and judge: **75.0%** [65.0, 83.8] (strict rubric; published rubric 82.5%).
- Gold **session facts** to the same answer model and judge: **75.0%** [65.0, 83.8].
- Judging the gold answer itself: **100.0%** — the judge accepts gold answers, so the judge is not the limiter.
- The best non-oracle arm reaches **71.2%** [61.3, 80.0] under the strict rubric (published rubric 85.0%) at 433 evidence tokens, against the baseline's **66.2%** [56.2, 76.2] at 223 tokens.
- Token F1 on gold evidence is **54.6%**; the best non-oracle arm reaches **55.4%**. A grounded answer built only from gold-evidence tokens caps at **54.2%** on average; only 32/80 questions can reach 0.90 F1 even with perfect token selection. 0.90 F1 requires copying gold wording that is not in the evidence.
- **Session recall/hit do reach 90 on conversations 1–2**: the 12-fact session-diverse arm measures **91.5% / 96.2%**. At the same budget it reaches only 73.0% / 85.0% on held-out conversations 3–4, so this is split-sensitive.
- **Turn-proxy recall cannot reach 90 with this index**: facts exist for at most **82.0%** of annotated gold turns (perfect selection, unlimited facts). With the 12-fact budget the arm measures **62.5% / 72.5%**.

A published-rubric re-judge of the same predictions gives baseline 77.5%, best 85.0%, and oracle 82.5%. The best arm gains +7.5 points over the baseline there, but remains 5.0 points short of 90; the oracle is 7.5 points short. The stricter shipped rubric gives baseline 66.2%, best 71.2%, oracle 75.0%. Both rubrics leave the point estimate below 90; only the strict rubric's interval excludes it. The deterministic F1 and turn ceilings exclude 90 independently.

The exact metric where 90 fails is therefore **token F1** (ceiling 54.2%), **turn-proxy recall** (index ceiling 82.0%), and **judge accuracy** (75.0% strict oracle, 82.5% published oracle; 85.0% best published arm). The judge failure is upstream of retrieval: it survives when the model is given the gold evidence.

| Target | Best measured | Hard ceiling | 90 reached? |
|---|---:|---:|---|
| Overall judge | 71.2% | 75.0% (gold turns) | No |
| Category 1 judge | 54.2% | 70.8% | No |
| Category 2 judge | 95.8% | 87.5% | Yes (best arm) |
| Category 3 judge | 62.5% | 62.5% | No |
| Category 4 judge | 66.7% | 70.8% | No |
| Session recall | 91.5% | 96.6% (candidates) | Yes on conv 1–2; 73.0% on conv 3–4 |
| Session hit | 96.2% | — | Yes on conv 1–2; 85.0% on conv 3–4 |
| Turn-proxy recall | 62.5% | 82.0% (index) | No |
| Turn-proxy hit | 72.5% | — | No |
| Token F1 | 55.4% | 54.6% (gold evidence) | No |

Published-rubric equivalents for the best arm: overall 85.0%, category 1 79.2%, category 2 100%, category 3 87.5%, category 4 75.0%; oracle 82.5%. The session, F1, and turn rows are judge-independent.

The category-2 best arm is above the category-2 oracle point estimate; n=24 makes that difference sampling noise (the oracle CI is [75.0, 100.0]), not evidence that retrieval beats gold evidence.

## What was measured

| Arm | n | Judge | 95% CI | F1 | 95% CI | Evidence tokens |
|---|---:|---:|---|---:|---|---:|
| Baseline: 6 facts, MMR 0.28, read-write retrieval | 80 | 66.2% | [56.2, 76.2] | 51.0% | [42.2, 60.0] | 223 |
| Best: 12 facts, session penalty 0.1, read-only retrieval | 80 | 71.2% | [61.3, 80.0] | 55.4% | [47.8, 62.9] | 433 |
| Oracle: gold dialogue turns | 80 | 75.0% | [65.0, 83.8] | 54.6% | [47.1, 62.1] | — |
| Oracle: gold-session facts | 80 | 75.0% | [65.0, 83.8] | 54.1% | [46.2, 62.3] | — |

Paired best−baseline on the same 80 questions: judge **+5.0 points** (95% CI −3.8 to +13.8; McNemar +8/−4, p=0.39); F1 **+4.4 points** (95% CI −1.4 to +10.7, p=0.15). The direction is positive but not distinguishable from noise at n=80; the session-recall gain is the statistically clear part.


Published-rubric compatibility re-judge (published rubric + the same blank-answer guard; this is the rubric that produced the 2026-12-05 0.775 baseline, so it anchors comparability):

| Arm | Judge | 95% CI |
|---|---:|---|
| baseline-answers.json | 77.5% | [67.5, 86.2] |
| best-12f.json | 85.0% | [76.2, 92.5] |
| oracle-turns.json | 82.5% | [73.8, 90.0] |

## Per-category decomposition

| Category | n | Baseline judge | Best judge | Oracle judge | Baseline F1 | Best F1 | Oracle F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 24 | 50.0% | 54.2% | 70.8% | 42.5% | 47.2% | 60.7% |
| 2 | 24 | 87.5% | 95.8% | 87.5% | 69.5% | 75.8% | 65.3% |
| 3 | 8 | 75.0% | 62.5% | 62.5% | 36.5% | 31.1% | 24.0% |
| 4 | 24 | 58.3% | 66.7% | 70.8% | 45.9% | 51.4% | 47.9% |

The oracle column is the hard ceiling for any retrieval change under this answer model/prompt/judge. Only category 2 (temporal) reaches 0.90 in the best arm. Categories 1, 3, and 4 remain below 0.90 even with gold evidence.

## Retrieval and candidate ceilings

| Metric | Baseline | Best | Candidate ceiling | Perfect-selection ceiling |
|---|---:|---:|---:|---:|
| Session recall | 78.2% | 91.5% | 96.6% | — |
| Session hit | 86.2% | 96.2% | — | — |
| Turn recall | 53.2% | 62.5% | 70.3% | 82.0% |
| Turn hit | 61.3% | 72.5% | — | — |

Candidate recall is the fraction of gold evidence present anywhere in the 32 candidates before digest selection. Perfect selection cannot exceed it. The turn-proxy column is stricter still: 18% of annotated gold turns have no extracted fact mapped to them at all, so no selection over this index can recover them.

## Timing and tokens

| Phase | Baseline | Best |
|---|---:|---:|
| Retrieval (ms/question) | 1299.0 | 137.6 |
| Answer (ms/question) | — | 30663.8 |
| Judge (ms/question) | — | 733.1 |
| Answer prompt tokens | — | 62,416 |
| Answer completion tokens | — | 110,617 |
| Judge prompt tokens | — | 32,915 |
| Judge completion tokens | — | 539 |

The baseline answer arm predates the per-question token/timing fields; its wall time and model-call counts are in `baseline-answers.json` under `manifest`.

## Why 90 is not reachable

1. **Judge ceiling.** With every annotated gold turn in the prompt, the answer model is judged correct on 75.0% of questions (strict rubric; CI [65.0, 83.8]). The published-rubric oracle is 82.5% (CI upper 90.0). The judge accepts the gold answer itself (100.0%), so this is an answer-model ceiling, not a judge defect. The 0.90 target is 15+ points above it.
2. **Per-category ceiling.** Strict-rubric gold evidence gives 70.8% multi-hop, 87.5% temporal, 62.5% open-domain, and 70.8% single-hop; the published-rubric oracle gives 87.5/87.5/75.0/75.0. No category reaches 90 except temporal in the best arm; the best published arm is 79.2/100/87.5/75.0.
3. **F1 ceiling.** The best possible grounded bag-of-tokens answer from gold evidence averages 54.2%. Only 32/80 questions have any grounded answer at or above 0.90 F1. The oracle answer model itself scores 0.546 F1. Reaching 0.90 mean F1 would require emitting gold wording absent from the evidence.
4. **Turn ceiling.** The measured index maps facts to at most 82.0% of annotated gold turns. Even an oracle selector with an unlimited fact budget cannot exceed that; a 0.90 turn-proxy target is impossible with this extraction. The 12-fact arm reaches 62.5%.
5. **Session target is reachable on the evaluation split.** Twelve facts with a session penalty reach 91.5% recall / 96.2% hit, so session retrieval is not the blocker there. It does not generalize to conversations 3–4 at the same budget (see below).

## What was tried

- Reproduced the production session-ingestion path with Ember extraction (51 sessions, 364 facts, 0 empty sessions, 99.2% turn-mapping coverage).
- Swept candidate depth 16/32/64 and evidence budgets 6/8/10/12 on the 80-question split and on the larger non-adversarial pool. On the 80-question split, candidate session recall rises 0.890→0.966 and candidate turn recall 0.609→0.703; the 12-fact arm reaches 0.915 selected session recall.
- Made retrieval read-only for evaluation. The legacy replay updates `last_accessed` while scoring, so early questions can change later rankings. On this 80-question split the read-only rerun matched the legacy retrieval metrics (0.782 session recall / 0.862 hit), so this is a determinism fix, not a score change.
- Hardened the judge: the published rubric scored blank answers CORRECT on 7/7 gold-evidence questions. Blank/refusal answers are now WRONG without a model call.
- Added a hard wall-clock cap per model call. A stalled streaming gateway held one answer call for over 90 minutes before the cap; socket read timeouts alone did not fire because keepalive chunks reset them.
- Did not use query decomposition or a cross-encoder. The oracle ceiling bounds their maximum possible gain at +3.8 points (0.7125→0.75), which cannot change the conclusion.

## Caveats

- The original 0.775 baseline used ChatGPT `gpt-6.1-sol` answers and Copilot `gpt-4.1` judging. This investigation is mandated to use Ember 1.1 max, so the baseline here is the same pipeline under Ember, not the 0.775 number. The judge is the same family; the answer model is not.
- The oracle evidence arms are labeled oracle and are never part of a non-oracle score.
- n=80 gives wide category intervals (category 3 has n=8). The ceilings are deterministic where noted; the oracle judge is a model estimate with a CI.
- One early stall inflated the best arm's wall time; the resumed run used a 120s/60s hard cap. Per-question timings are in `per-question.csv`.
- The 40-question validation oracle CI is [62.5, 90.0], wide enough to touch 0.90 at its upper edge. The impossibility conclusion rests on the 80-question oracle (upper bound 83.8), the deterministic F1 ceiling, and the deterministic turn-coverage ceiling, not on the small validation split.

## Reproduction

See [`README.md`](README.md) for the exact commands. Every per-question row is in `per-question.csv`; raw JSON is in the arm files. No gold labels were changed.

## Held-out validation (conversations 3–4, 40 questions)

| Arm | Judge | 95% CI | F1 | Evidence tokens | Empty answers |
|---|---:|---|---:|---:|---:|
| 6 facts (baseline config) | 42.5% | [27.5, 57.5] | 31.8% | 227 | 4 |
| 12 facts, session penalty 0.1 | 47.5% | [32.5, 62.5] | 35.9% | 429 | 6 |
| Oracle: gold dialogue turns | 77.5% | [62.5, 90.0] | 51.1% | — | 0 |

The 12-fact session-diverse setting does **not** generalize to conversations 3–4: session recall is 73.0% there (91.5% on conversations 1–2; the 6-fact validation arm is 54.9%) and the judge score is only 5.0 points above the 6-fact arm. The gold-turn oracle on this split is 77.5%, so the 12-fact arm leaves about 30 points of retrieval loss here — the held-out split is harder for retrieval, not for the answer model. Candidate session recall at depth 32 is only 88.1% on this split. Retrieval-only, 20 facts at depth 64 restores 90.6% session recall / 97.5% hit, so session 90 is reachable but needs a deeper candidate set and a larger fact budget than the conversations-1–2 tuning chose. This is exactly why the 12-fact configuration is not presented as a general default.

