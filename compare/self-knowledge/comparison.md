# Self-knowledge before/after

Deterministic offline benchmark: `bench_self_knowledge.py`. It uses the live
tool registry, provider/routing constants, the actual prompt builder, and the
regex router. It makes no provider, database, network, or model call.

- Before: commit `4a5d74d`, the 12.5k-character feature map.
- After: `feat/self-docs` with `machina/core/self_model.py`.
- Raw data: `before_results.json`, `after_results.json`, `before_brief.txt`,
  `after_brief.txt`.

## Headline

| Metric | Before | After | Change |
| --- | ---: | ---: | ---: |
| Deep brief chars | 12,510 | 33,257 | +20,747 |
| Deep brief tokens | 2,795 | 7,362 | +4,567 |
| Compact brief chars | 532 | 532 | 0 |
| Compact brief tokens | 118 | 118 | 0 |
| Entity coverage | 44.3% | 100.0% | +55.7 pts |
| Entities named | 140 / 158 | 158 / 158 | +18 |
| Entities detailed | 0 / 158 | 158 / 158 | +158 |
| Self-QA corpus | 2 / 38 | 38 / 38 | +36 |
| Self-QA routed | 8 / 38 | 38 / 38 | +30 |

The deep brief intentionally grows: it is paid only for a self-knowledge
question. Normal turns remain byte-identical at 532 characters / 118 tokens.
The two-level design keeps the deep cost bounded: section summaries and
high-value bullets are always present; `harness_catalog(section=<id>)` returns
one section's full bullets and generated inventory on demand.

## Coverage by category

| Category | Before named | Before detailed | After named | After detailed |
| --- | ---: | ---: | ---: | ---: |
| Tools (73) | 73 | 0 | 73 | 73 |
| Providers (19) | 19 | 0 | 19 | 19 |
| Surfaces (9) | 7 | 0 | 9 | 9 |
| Mechanisms (22) | 22 | 0 | 22 | 22 |
| Playbooks (10) | 0 | 0 | 10 | 10 |
| Modes (4) | 4 | 0 | 4 | 4 |
| Tool groups (15) | 15 | 0 | 15 | 15 |
| Workflows (6) | 0 | 0 | 6 | 6 |

"Detailed" is stricter than substring presence: a tool must have a line with
its name and `effects=`; a provider must have a described backticked row; a
surface must state its `entry:`; a mechanism must have a description after an
em dash; a playbook must state its preferred agent; a mode must state `Mode:`;
a group must state `Tools:`; a workflow must have a recipe line.

## 38-question corpus

Each question requires both the self-knowledge route and a set of canonical
facts. The before run answered 2; the after run answers all 38. Examples of
questions that failed before and pass now:

- What are your limitations?
- How does your turn lifecycle work?
- What are your surfaces?
- How does your MCP server work?
- What tool effects exist?
- How does your memory work?
- How do your approvals work?
- What are your playbooks?
- How does your delegation work?
- How do your plugins work?
- Can you change yourself?
- What must you never do?

The before routing number (8/38) was measured with the old detector; the after
number uses the expanded detector. Both are recorded in the JSON files.

## What is not claimed

This is a deterministic content/route benchmark, not a model-answer quality
benchmark. It proves the brief contains the required facts and that self
questions take the self-knowledge route without a playbook, tools, ambiguity,
or clarification. A live Ember max self-QA run would be the next evidence for
answer style and synthesis, and is intentionally not part of this offline
comparison.
