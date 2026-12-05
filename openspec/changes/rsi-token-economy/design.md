# Design

Extend RSI's PostgreSQL episodes with a workspace fingerprint and bounded execution evidence. Read recent evidence from the same agent, workspace, and task domain. Learn only fixed command forms from actual verification, and use distinct sessions to establish confidence. Preserve tool discovery and permission checks.

Calibrate shared policy outside operator sessions using matched Harbor trials.
Tune on training tasks and verify transfer on disjoint tasks. Compare verifier
reward, model input, observed model cost, and agent plus verifier time. Carry
forward only a typed setting proposed for release review. Benchmark transcripts
and task solutions stay in the evaluation jobs.

Inspired by TokenEconomizer's micro-skills, tool deferral, and learned loop envelope. Adapt these to existing native turn handling without new model calls. Inspired by RTK's output filters, remove recognized routine output from successful terminal results after execution. Keep the original in the existing artifact store before sending a reduced view. No shell hooks, third-party process, or provider proxy is required.

## Recoverable context and retrieval

Keep the durable transcript and artifact store as the sources of exact evidence.
After continuity folds old turns, retrieve relevant originals from before the
current session's boundary alongside archived rows. Keep the active tail and
provider request budget in the existing projection path. This adapts reversible
compression from [billion-context](https://github.com/ranxianglei/billion-context/tree/002f281)
and external evidence selection from [Recursive Language Models](https://arxiv.org/abs/2512.24601)
without adding a proxy, another transcript, or extra model calls.

Rank a bounded lexical shortlist using query-term rarity in the shortlist and a
light length penalty. This favors specific, compact evidence. For Markdown,
index the existing heading path with continuation chunks while storing and
returning the original excerpt. Heading context takes effect at indexing or
re-indexing. This applies the index-time approach from
[Contextual Retrieval](https://www.anthropic.com/research/contextual-retrieval)
using structure already present in the document.

The [fast-anything workflow](https://github.com/EL4CTEO/fast-anything/tree/029942b)
uses representative profiling, replay parity, and end-to-end timings. The
profile pointed to PostgreSQL round trips. Pull scoped artifact views in one
query with a single authorization rule for projection and direct reads.
Replay 32 retained artifacts with and without working-set pressure and compare
the complete outgoing request, token estimate, round trips, and latency.

Use [LoCoMo](https://github.com/snap-research/LoCoMo) to qualify changes to
archive ranking. Use the first five conversations to compare candidates and the
remaining five to check transfer. Report source evidence recall, hit rate,
retrieved tokens, and query latency. Evidence recall measures retrieval and
does not establish generated-answer accuracy. The fixed-window fixture
separately verifies that exact evidence survives a transcript longer than the
configured model request limit.

### Local verification

The PostgreSQL replay reduced artifact queries from 64 to one per request
and the median projection time from 77–78 ms to about 21 ms. Both outgoing
payload hashes matched at their corresponding working-set settings.

On the 1,977 scorable LoCoMo evidence questions, keyword-only recall at five
rose from 42.49% to 50.61%. Hit rate rose from 46.08% to 54.93% and mean
retrieved text dropped from 208.1 to 192.2 estimated tokens per question.
The token metric counts retrieved excerpts, excluding provider framing,
instructions and model output.
In a paired SQL replay, median query latency rose from 15.1 ms to 18.8 ms.
The richer ranking trades roughly 3.7 ms per lookup for better evidence
coverage and shorter excerpts. The held-out half rose from 43.36% to 50.76%
recall and fell from 217.3 to 196.8 retrieved tokens per question.
