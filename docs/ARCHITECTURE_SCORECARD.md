# Architecture scorecard: what improved, what cannot improve 50%

This is the measured answer to the "improve every architecture piece by 50%"
request. A 50% cut is real where the cost is local text or CPU. It is
arithmetically impossible where the time is a provider call, a database round
trip, or a user-visible frame already far under its budget.

All numbers are from this checkout on 2026-12-10, `cl100k_base` for tokens,
warm runs, median unless stated.

## Achieved 50% or better

| Area | Metric | Before | After | Change |
|---|---|---:|---:|---:|
| First request | input tokens | 4,226 | 2,101 | **-50.28%** |
| Prompt assembly | large tail, warm | 90 ms | 3.1 ms | **-96.6%** |
| Tool projection | `compact_tool_definitions` | 0.696 ms | 0.013 ms | **-98.1%** |
| Secret scan | env snapshot per call | 24–35 µs | 0.6–1.0 µs | **-97%** |
| Capability context | prompt tokens | 692 | 116 | **-83.2%** |
| Token count cache | repeated 57 KB string | 3.7 ms | 0.04 ms | **-98.9%** |
| Slash help output (UI text) | 57 commands with descriptions | 1,163 tokens | 173 | **-85.1%** |

## Slash commands

The TUI registry has 57 canonical commands, 10 categories, 8 aliases, and 30
commands with argument completion. Every command with an argument vocabulary
now also supports `/command help` from the same metadata.

- `/help` is a names-only category index: **1,163 → 173 tokens** (-85.1%),
  4,461 → 596 characters.
- `/help <command>` includes usage, category, aliases, description, and up to
  16 options with descriptions (39 tokens for models, 116 for plan, 132 for
  jobs).
- `parseCommand` costs **0.150 µs/op**; `findCommand` costs **0.843 µs/op**;
  the help index renders in **11.5 µs** and a detail in **5.5 µs**. These are
  terminal costs, not provider input.
- Unknown commands and subcommands suggest the closest valid name; free-text
  commands keep `help` as data.
- Bare commands act: `/rename`, `/search`, `/recall`, `/memory add`,
  `/memory search`, and `/route` prompt for the missing value; `/agents
  show|delete` and `/jobs on|off|delete` and `/approvals allow|deny` open a
  picker; `/sessions <words>` searches instead of ignoring the words;
  `/editor` toggles the layout.
- The full audit is in `docs/COMMAND_SURFACE.md`.

This does not change the first-request token result: slash commands are UI
actions, not prompt content. The saving is real on screen and in scrollback,
not a claim about billed provider tokens.

## Improved but below 50%

| Area | Metric | Before | After | Change | Why not 50% |
|---|---|---:|---:|---:|---|
| Default tool schemas | wire tokens | 1,613 | 857 | **-46.9%** | Remaining schemas are the minimum for correct calls |
| Bundled agent header | prompt tokens per delegation | 101 | 64 | **-36.6%** | Tool map and permission caveat retained |
| Skill search CPU | 5 searches | 119 ms | 72 ms | **-39.5%** | Exact-name matching and registry signature checks remain |
| Skill search wall | one query | 5.6 ms | 5.6 ms | ~0% | 2 ms is `_signature` freshness (3 stats per skill); removing it is unsafe |
| Core prompt | tokens | 1,150 | 881 | -23.4% | Further cuts delete behavioral rules |
| Skill-need gate | code task | 7.5 ms | 8.4 ms | noise | Ranking scans 83 skills; domain skill matching is the cost |

Skill search was profiled at 285,661 calls before and 157,326 after
precomputing per-skill metadata. The CPU win is real; wall time is dominated by
`load_all()` signature checks and `_exact_name_match`, not metadata.

## Local stages already below the provider floor

These are measured local costs, not estimates. They matter because they bound
how much a 50% local optimization could ever save: a provider turn is seconds,
so shaving microseconds cannot change the user-visible result.

| Stage | Measured | What it means |
|---|---:|---|
| RAG chunking | 631 KB in **2.93 ms** (500 chunks) | ~215 MB/s; DB/embedding calls dominate retrieval |
| Delegation routing | **219 µs/call**, 75 agents, zero provider tokens | Halving it saves 110 µs; 3 orders below a model call |
| Memory digest render | **477 µs** for 20 memories, 166 tokens | Bounded MMR selection; the extraction model dominates |
| Skill search | **5.6 ms/query** | 83-skill catalog scan; still under one frame at 60 fps |
| Slash help render | **11.5 µs** index, **5.5 µs** detail | Far below the 20 ms stream frame budget |

The delegation router now covers the whole roster. Before this pass only 3 of
75 agents declared a routing family, so `"build a React dashboard"` fell
through to the general `harness`. It now keeps action verbs, scores 71 curated
specialist routes plus the 4 core roles, and pins a **34/34** labeled matrix:
React builds to `coder`, React build failures to `react-build-resolver`,
security review to `security-reviewer`, accessibility to `a11y-architect`,
database work to `database-reviewer`, docs to `doc-updater`, and so on. Cost is
**219 µs/call warm** (up from 20.6 µs for the 3-family scan) and still zero
provider tokens. The shared bundled-agent adaptation header also fell from
101 to 64 tokens per delegation, cutting the prompt catalog by 2,627 tokens.

## Cannot improve 50%: hard ceilings

| Area | Current bound | 50% target | Why it cannot be met locally |
|---|---|---|---|
| Model turn | provider latency, often 1–30 s/call | 0.5–15 s | The harness cannot make the provider answer faster; local work is milliseconds |
| Compaction | Deterministic receipt compaction (no model call) | local token reduction | Compaction is already provider-free and budgeted |
| RAG retrieval | PostgreSQL + embedding round trip | half the DB time | Network/DB bound; caching changes freshness semantics |
| Delegation | child model calls + DB ledger | half | Child work is model-bound; local dispatch is a small fraction |
| Memory consolidation | extraction model call | half | Model-bound; deterministic prefilter can only skip calls, not speed one |
| TUI frame | 2.96 ms p50, 5.82 ms p95 | 1.48 ms p50 | Already 6.7× under the 20 ms stream budget; further work is not visible |
| CLI help | 90 ms process startup | 45 ms | Python import + Typer; possible only by cutting features/lazy-loading the CLI |

## What this means

- The user-visible token target is met: **50.28% fewer first-request tokens**.
- The largest local hot paths are 50–98% faster.
- The remaining time is dominated by things the harness does not control:
  provider inference, database round trips, and child model calls.
- A blanket "50% faster every subsystem" claim would be false. The correct
  target is **tokens per accepted completion** and **p50 local preparation
  time**, both measured above.

## Open work that is real, not a 50% micro-optimization

1. Range-level `decompress` and model-facing `compress` (context history).
2. Background pre-summary before the compaction threshold.
3. Hierarchical summary tiers.
4. Provider-native checkpoints.
5. Blinded same-model quality + total-cost benchmark (requires paid runs).
6. Worktree-isolated delegation and lifecycle hooks.

Those are architectural additions. They should be measured against the same
scorecard, not rushed into a cleanup pass.
