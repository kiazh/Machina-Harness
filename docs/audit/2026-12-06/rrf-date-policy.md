# Adaptive dates on the production RRF path

The original held-out answer comparison used weighted-sum fusion. This
confirmation uses weighted reciprocal-rank fusion, the production retrieval
default, over the same retained session-ingestion index and the same 80
questions from conversations 1–2. Both arms used six facts, local model2vec
`minishlab/potion-base-8M`, ChatGPT `gpt-6.1-sol`, and Copilot `gpt-4.1` as
judge. They ran sequentially. The per-question artifact records retrieved
evidence and model answers. Neither arm received oracle evidence.

| Date policy | Judge | Token F1 | Mean evidence tokens | Answer and judge wall time |
| --- | ---: | ---: | ---: | ---: |
| Always | 77.50% | 0.4639 | 223.0 | 423.1 s |
| Adaptive | 75.00% | 0.4647 | 193.0 | 422.9 s |

Adaptive minus always was **-2.50 pp judge**
(95% paired question-bootstrap CI -7.50 to
+2.50). Adaptive alone answered 1
correctly and always alone answered 3 correctly
(McNemar p = 0.625). Paired F1 difference was
+0.0008 (95% CI -0.0354 to +0.0373).
Both arms had full judge coverage and zero parse failures. Rendered evidence
changed on 50/80 questions, including
0/24 temporal questions. Question-level
intervals do not measure generalization across conversations.

| Category | Questions | Judge always / adaptive | F1 always / adaptive |
| --- | ---: | ---: | ---: |
| 1 | 24 | 79.2% / 75.0% | 0.461 / 0.424 |
| 2 | 24 | 87.5% / 91.7% | 0.616 / 0.665 |
| 3 | 8 | 75.0% / 75.0% | 0.307 / 0.277 |
| 4 | 24 | 66.7% / 58.3% | 0.366 / 0.368 |

The lower judge confidence bound crosses the −5 pp margin, so the
configuration keeps always-on dates as the default. Adaptive labels remain
available as an opt-in.

## Retrieval-only check

Rendering dates did not change selection. In both RRF arms, session hit
was 85.0%, session evidence recall 73.44%, turn-proxy hit 50.0%, and turn-proxy
recall 42.58%. At candidate depth 16, session recall was 87.92% and turn-proxy
recall 53.46%. Mean retrieval time was 18.82 ms with always-on dates and
18.50 ms with adaptive dates. The earlier weighted-sum arm had slightly
higher selected evidence recall despite slightly lower candidate recall,
which leaves room to improve selection rather than increase context.

RRF retrieval-only evidence fell from 223.0 to 193.0 tokens per question.
The elapsed times are single observations and include provider scheduling.
The broader benchmark comparison still requires the same split, answerer,
and judge as any external result.

[Per-question retrieval and answer artifacts](artifacts/rrf-date-policy.json)
