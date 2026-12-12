# Deterministic capability routing

`machina.core.capability_router` is the token-free layer that decides whether a
prompt gets a playbook and which tools, skills, and specialist it should prefer.
It is advisory: permissions and execution mode still enforce what can run.

## Guarantees

- **No provider or network call.** The router uses the shared `TaskDescriptor`,
  the playbook classifier, and fixed cue sets. There is no embedding, model,
  subprocess, or filesystem scan.
- **Default is no workflow.** Greetings, explanations, and plain reads do not get
  a playbook just because a keyword matched.
- **Deterministic.** The same prompt and state produce the same route.
- **Ambiguity is explicit.** A bare follow-on, contradictory read-only/mutation
  request, destructive command without a named target, or an underspecified
  "fix it" returns no playbook/tools and one clarification.
- **Bounded tools.** The route returns preferred tools, not permission grants.
  Sensitive writes still go through the normal approval policy.

## Decision table

| Playbook | Typical prompt | Preferred tools | Agent |
|---|---|---|---|
| `bug-fix` | failing test, traceback, regression | search, read, terminal, write | harness |
| `feature` | add a function, flag, or small feature | read, search, write, terminal | harness |
| `refactor` | extract/deduplicate without behavior change | read, search, write, terminal | harness |
| `perf` | make this faster, reduce latency | read, search, terminal, write | harness |
| `review` | review a diff/API for correctness | read, search (+ write for a report) | code-reviewer |
| `research` | research, compare, cite sources | web search/extract, read, write | researcher |
| `explore` | map a repo, entry point, call flow | list, search, read (+ write for a report) | code-explorer |
| `complex` | multi-step add + fix + regression test | read, search, write, terminal, delegate | harness |
| `design` | UI, landing page, redesign, reference | read, write, skill, browser verify, design extract | harness or a11y specialist |
| `web` | visit/extract/search a public page | web extract/browse, browser verify, write | researcher |

`design` adds `design-taste` and `design_extract` only when a URL, screenshot,
or design reference is present. A substantial design prompt also adds
`delegate` for one focused review.

## Ambiguity policy

No playbook or mutating tool is selected when:

- the task class is ambiguous and the prompt is a bare follow-on (`make it
  better`, `fix it`);
- the prompt contains both read-only and mutation constraints without a clear
  primary action;
- a destructive command has no explicit target or confirmation;
- a review request also asks for fixes but does not say whether to apply them.

The route returns `needs_clarification=True` and one short question. This is
cheaper and safer than spending a model turn guessing.

## Inspect a route

```bash
machina capability-route "Review diff.patch and write review.md" --json
```

The route is also audited as `capability_route` when a playbook is selected.

## Latency

`python tools/bench_routing.py --iterations 200` exercises 35 representative
prompts, 7,000 decisions, with zero provider calls. On the development host:

- p50: ~79 µs
- p95: ~166 µs
- p99: ~173 µs
- max: ~594 µs

## Tests

- `tests/test_capability_router.py` — scenario matrix, ambiguity, contradiction,
  destructive prompts, determinism, classifier agreement, latency ceiling.
- `tests/test_capability_router_random_env.py` — random host paths with spaces
  and unicode, all ten playbooks, plain reads, and a short ambiguous prompt.
- `tools/random_env_e2e.py` — real-host, full-mode Machina runs in random
  directories; writes `results.json` and `summary.md`.

## Real-host checks

`tools/random_env_e2e.py` ran all ten playbooks in full host mode under
`~/MachinaRandomEnv` with random nested paths, spaces, and unicode. All ten
selected the expected playbook and passed their deterministic checks:

| Playbook | Route | Time |
|---|---|---:|
| bug-fix | bug-fix | 16.1s |
| feature | feature | 25.7s |
| refactor | refactor | 18.4s |
| perf | perf | 41.9s |
| review | review | 46.4s |
| research | research | 22.7s |
| explore | explore | 41.3s |
| complex | complex | 25.0s |
| design | design | 108.5s |
| web | web | 17.6s |

A separate full-host run of *"Read AGENTS.md and reply with its first heading.
Do not edit anything."* selected **no playbook**, left `AGENTS.md` unchanged,
and returned in 10.3s. This is the intended default: a plain read is not a
workflow.
