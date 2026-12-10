# Subagent roster and auto-delegation

Machina ships **75 built-in agents**: four core roles (`harness`, `researcher`,
`spec-planner`, `coder`) and **71 bundled ECC specialists**. `delegate(agent="auto")`
chooses one deterministically, with **zero provider tokens**.

## What changed

Before this pass, only three agents declared task families (`coder`,
`researcher`, `spec-planner`). Every other specialist was invisible to
auto-delegation, so `"build a React dashboard"` inferred no family and fell
through to the general `harness`. The family inference also reused the search
tokenizer, which drops `build`, `create`, `review`, and `implement` as noise.

Now:

- **71/71 bundled specialists** have curated family/trigger metadata in
  `machina/core/agent_routing.py`.
- Intent tokenization keeps action verbs, so a terse request retains its task
  family.
- `list_agents` and `_auto_route_agent` use the same scoring function.
- Core roles win ties; a specialist must beat the core role outright.
- Unknown or generic tasks still fall back to a core role or `harness`.

## Measured

| Metric | Before | After |
|---|---:|---:|
| Agents with routing family metadata | 3 | **75** (71 curated + 4 core) |
| Labeled routing matrix | — | **34/34** intended owners |
| Auto-route cost | 20.6 µs (3 families) | **219 µs** warm median, **220 µs** p95 |
| Provider tokens | 0 | **0** |
| Bundled adaptation header | 101 tokens/agent | **64 tokens/agent** (-36.6%) |
| Agent prompt catalog | 113,300 tokens | **110,673 tokens** (-2.3%) |

The router now does more work because it scores 75 agents and ~500 trigger
phrases. At 0.22 ms it is still **three orders of magnitude below a child model
call**, and it spends no tokens.

## Routing matrix

| Task | Owner |
|---|---|
| fix the failing auth test | `coder` |
| build a React dashboard | `coder` |
| review security of the auth flow | `security-reviewer` |
| audit accessibility on the checkout | `a11y-architect` |
| review the React dashboard | `react-reviewer` |
| review this Python code | `python-reviewer` |
| fix a React build error | `react-build-resolver` |
| fix a Rust borrow checker error | `rust-build-resolver` |
| review a Django migration | `django-reviewer` |
| migrate Postgres to v16 | `coder` |
| review a RAG retrieval pipeline | `rag-pipeline-reviewer` |
| audit SEO meta tags | `seo-specialist` |
| write a changelog entry | `doc-updater` |
| write documentation for the CLI | `doc-updater` |
| write tests for the parser | `tdd-guide` |
| review test coverage on this PR | `pr-test-analyzer` |
| write a commit message | `commit-reviewer` |
| optimize the slow query | `performance-optimizer` |
| make it faster | `performance-optimizer` |
| remove dead code | `refactor-cleaner` |
| review the router config | `network-config-reviewer` |
| diagnose a DNS failure | `network-troubleshooter` |
| network connectivity is down | `network-troubleshooter` |
| triage my email inbox | `chief-of-staff` |
| sanitize the repo for public release | `opensource-sanitizer` |
| create a marketing campaign | `marketing-agent` |
| plan this change into an OpenSpec proposal | `spec-planner` |
| research vector databases | `researcher` |
| run e2e checkout tests | `e2e-runner` |
| evaluate this agent output | `agent-evaluator` |
| analyze this conversation transcript | `conversation-analyzer` |
| extract specs from this brownfield codebase | `spec-miner` |
| library docs for react | `docs-lookup` |
| hi there | `harness` |

`tests/test_agent_routing.py` pins this matrix, roster coverage, canonical
family/trigger metadata, determinism, and the compact adaptation header.

## Token footprint

The 75 prompts total **110,673 tokens**, loaded one delegation at a time — the
catalog is never injected into ordinary turns. Largest roles:

| Agent | Prompt tokens |
|---|---:|
| `opensource-sanitizer` | 4,919 |
| `vue-reviewer` | 3,509 |
| `flutter-reviewer` | 3,338 |
| `spec-miner` | 3,306 |
| `performance-optimizer` | 3,249 |

The shared harness adaptation header was reduced from 101 to 64 tokens per
bundled agent. That is a **36.6% cut** on the header and **2,627 tokens** off
the catalog, without removing the tool map or permission caveat.

## Limits

- This is **keyword/family routing, not an LLM classifier**. It deliberately
  does not invent a specialist when the task is ambiguous.
- Tasks that span roles can go to the umbrella/core role; use `/agents` or
  `list_agents` when you want an explicit specialist.
- Auto-routing scores the built-in roster **plus registered agents that expose
  `task_families`**. YAML agents can declare them and participate; DB-saved
  agents do not persist that field yet, so they remain discoverable through
  `list_agents` and selectable with `/delegate <name>`.
- A registry failure falls back to the built-in scan, so delegation never
  fails because the agent store is unavailable.
