# Machina vs OpenCode: current comparison

This is a point-in-time comparison, not a marketing claim. It is tied to the
wired surfaces in `docs/platform/FOUNDATION_STATUS.md`; a designed seam is not
counted as shipped.

## Verdict

**Machina is not yet proven better than OpenCode overall.** It is better in
durable execution, approval security, memory depth, auditability, multi-agent
ownership, and plugin isolation. OpenCode is still ahead in plugin ecosystem
breadth, native-provider compaction, and workspace API breadth. Machina now
measures lower first-request input overhead on one fixed task
([method and limits](HEAD_TO_HEAD.md)). A separate scripted suite checks
harness/tool-loop fidelity ([method](HEAD_TO_HEAD_SUITE.md)); it does not
measure model quality. In the latest 10-task ×3 live suite, Machina kept
**30/30** and posted the lowest suite wall median (**275.5s**) and total tokens
(**392,677**); it won 7/10 per-task wall comparisons, so this is a
small-sample result, not a proven overall speed advantage.

The gap narrowed materially: generated HTTP/SSE clients exist, policy rules are
live, one event schema is live, every canonical operation resolves to a real
method, plugins run out of process with Python/TypeScript SDKs, token budgets
are gated, REST approvals and session mutations/reads share gateway core
services, native PostgreSQL has a live macOS acceptance run, and Setup is one
guided action that provisions PostgreSQL and launches the app.

## Scorecard

| Dimension | OpenCode | Machina now | Winner |
|---|---|---|---|
| One service / API | One background service, generated HTTP API/client/SDK | Canonical operations resolve to live methods; generated HTTP/SSE client; REST approvals, session delete/edit, and context reads share gateway core services; session read/history and approval resume remain REST-local | OpenCode (breadth) |
| Plugin platform | Typed in-process TS plugins, hooks, transforms, TUI/UI plugins | Out-of-process JSON-RPC host, manifest capabilities, env scrub, approval-gated tool calls, Node/TS SDK, observational session hooks | OpenCode overall (Machina safer) |
| Permissions | Ordered rules, saved approvals, managed policies | Ordered rules live in broker; deny/ask win; explicit risk-capability rules; digest + claim + TTL authority | Machina |
| Durable execution | Session lifecycle | Fenced claims, turn ownership, crash recovery, exact execution claims | Machina |
| Compaction | Background summaries, native provider checkpoints | Deterministic receipts + checkpoint/archive + background auto-compaction; no native provider checkpoint | Competitive (Machina deterministic; OpenCode provider-native) |
| Memory / RAG | Basic session context | Provenance, quarantine, consolidation, graph retrieval, hybrid RAG | Machina |
| Multi-agent | Primary/subagent/all | Ownership, operations, repair turns, durable delegation | Machina |
| Workspace / VCS / PTY | Uniform first-class APIs | Broad services; `session.get`, `tool.list`, `session.compact`, `artifact.get`, `artifact.list`, and `workspace.get` are canonical | OpenCode (breadth) |
| Local / zero-ops | No database; single binary | Guided installer: Docker/native/existing choice, native PostgreSQL fallback, setup wizard, auto-launch; macOS native acceptance passed | OpenCode (simplicity), Machina (guided setup) |
| Token efficiency | Mature | First request: **2,101 vs 6,361** input tokens (0.33×). Live 10-task ×3 suite: Machina **30/30**, **275.5s** suite wall median, **392,677 total tokens**, **$0.023** shadow cost; OpenCode 29/30, 522.4s, 2,346,029 total, $0.035; Hermes 29/30, 525.3s, 1,442,321 total, $0.026. Per-task wall wins are 7/10, so the wall lead is not statistically significant. Deterministic prompt/tool/compaction budgets with a CI gate | Machina on total tokens and suite wall median; per-task wall mixed; unproven overall |
| Security | Ordered rules; in-process plugins run with host authority | Fail-closed approvals, digest binding, explicit risk rules, env-scrubbed out-of-process plugins | Machina |
| Onboarding | One binary, no services | One action: asks DB/provider/MCP choices, provisions, verifies, launches | Parity on supported hosts |
| Release rigor | Mature | Signed, reproducible wheel/sdist/launcher, SBOM, pinned external tests | Machina |

## Live benchmark evidence (2026-12-12)

Fixed 10-task suite, three rotated repetitions, Ember 1.1 max
(`opencode-go/muse-ember-1.1-free`). Tasks cover bug fix, feature, refactor,
performance, review, research, explore, complex, design, and web. Pass is the
task checker plus the static design/code-quality gate; token counts are
provider-reported; shadow cost is a list-price proxy (the model is currently
free).

**Before** — commit `4a5d74d`:

| Harness | Pass | Wall median | Fresh tokens | Total tokens | Shadow cost |
|---|---:|---:|---:|---:|---:|
| Machina | 30/30 | 403.8s | 162,818 | 647,994 | $0.030 |
| OpenCode | 28/30 | 838.4s | 145,305 | 2,493,604 | $0.035 |
| Hermes | 30/30 | 479.2s | 94,445 | 1,500,854 | $0.028 |

**After (pre-perf)** — commit `5604bfc`:

| Harness | Pass | Wall median | Fresh tokens | Total tokens | Shadow cost |
|---|---:|---:|---:|---:|---:|
| Machina | 30/30 | 475.2s | 171,600 | **503,992** | **$0.024** |
| OpenCode | 30/30 | **324.1s** | 160,850 | 1,977,160 | $0.032 |
| Hermes | 27/30 | 610.4s | **88,948** | 1,252,786 | $0.027 |

Machina kept **30/30**, cut total processed tokens ~22% and shadow cost ~20%,
but wall time rose ~18% and fresh tokens ~5% versus before. OpenCode became
reliable (30/30) and was the wall-time leader in that run. The before OpenCode
median includes two run-3 failures/timeouts, so the before/after wall
comparison is not a clean product delta.

**After (perf)** — code at `36a138d` (includes `5247bdc`):

| Harness | Pass | Wall median | Fresh tokens | Total tokens | Shadow cost |
|---|---:|---:|---:|---:|---:|
| Machina | **30/30** | **275.5s** | 125,671 | **392,677** | **$0.023** |
| OpenCode | 29/30 | 522.4s | 153,769 | 2,346,029 | $0.035 |
| Hermes | 29/30 | 525.3s | **100,650** | 1,442,321 | $0.026 |

In this suite, Machina wall time fell **31.8%** versus before (403.8s →
275.5s), fresh tokens **22.8%** (162,818 → 125,671), total tokens **39.4%**
(647,994 → 392,677), and shadow cost **23.3%**. Against the pre-perf run, wall
fell **42.0%** and total tokens **22.1%**.

The paired per-task wall ratio versus OpenCode is 0.863 with 7/10 wins
(p ≈ 0.17); the total-token ratio is 0.202 with 10/10 wins (p = 0.001).
OpenCode's median run still spends 207s in `design`, and another OpenCode run
hit a 600s design timeout; Hermes' median run includes one review failure.
Cross-run wall comparisons therefore remain provider-variance-limited.
Machina is reliably ahead on processed tokens, not yet on every per-task wall
comparison.

### Held-out suite

Six different tasks (bug fix, feature, refactor, review, data cleanup, web),
two repetitions, same model and settings:

| Harness | Pass | Wall total | Fresh tokens | Total tokens |
|---|---:|---:|---:|---:|
| Machina | 11/12 | 484s | 129,772 | 395,988 |
| OpenCode | 11/12 | 595s | 138,891 | 1,570,451 |
| Hermes | **12/12** | **342s** | **65,282** | 1,194,566 |

Both Machina and OpenCode hit one 180s timeout on the same held-out web task
with no usage recorded. A direct Machina recheck passed in 10s and timed out
once, so it is counted as a failure but looks like a flaky startup/provider
stall rather than a deterministic checker failure.

### Turn-time optimization A/B

Four slow tasks (`perf`, `review`, `research`, `complex`), two alternating
repetitions, Machina only, all checks passing:

| Task | Old median | Optimized median | Ratio |
|---|---:|---:|---:|
| `perf` | 140.8s | 32.8s | 0.23× |
| `review` | 98.3s | 42.7s | 0.43× |
| `research` | 57.8s | 13.1s | 0.23× |
| `complex` | 78.9s | 38.3s | 0.49× |

Aggregate: **752s → 253s**, fresh tokens **91.3k → 79.8k**, pass **8/8 → 8/8**.
Per-phase tracing shows the deterministic part: post-turn memory extraction
fell from **~8.8s to ~3.5s per task**, and the routine-skill prompt change
removed extra `tool_load`/`skill_list`/`skill_read` round trips. The large
wall ratios are partly provider variance; they are not a universal speed
claim. The full optimized 3×10 run above keeps the same direction: 30/30 at a
275.5s median.

### Other measured limits

- **LoCoMo 90:** not reached. Best strict judge 0.7125, published-rubric 0.850;
  gold-turn oracle 0.750 strict / 0.825 published; token F1 0.554; turn-proxy
  recall 0.625. Only session recall reaches 0.90 on conversations 1–2
  (0.915), not on held-out 3–4 (0.730). Full proof in the LoCoMo report.
- **turbovec:** 4-bit is 6–8× smaller than float32 and answers a 1M×768 index
  in ~2 ms, but real-text R@10 is 0.937 versus pgvector’s 0.997. It is a
  local/auto dense cache, not a canonical-store replacement.
- Raw per-question and per-run artifacts stay in the workspace `compare/`
  directory (`before-20261212/`, `after-20261212/`, `after-opt-20261212/`,
  `perf-ab/`); generated JSON is intentionally not committed here.

## What changed in this pass

1. **Permissions are real.** `policy_rules` are evaluated inside
   `PermissionBroker.guard`. `deny` blocks even a full grant; `ask` forces
   review; `allow` only upgrades a pending action. Irreversible sends, desktop
   control, full-mode activation, backend changes, and derived risk
   capabilities cannot be skipped implicitly. `/permission rules` and
   `policy.list` expose the live rules.
2. **Local mode is real, with PostgreSQL kept.** The `local` profile is a
   single-process install with an automatically managed loopback database.
   `platform.contract` derives the active profile from database topology and
   advertises vector search and fenced claims locally because the shared store
   provides them.
3. **One event schema.** `platform.contract` derives its event vocabulary and
   version from `machina/protocol/events.json`, the schema SSE already emits
   and the UI already consumes. The parallel `session.*` vocabulary and the
   unused seq envelope were deleted.
4. **Canonical operations are callable.** `coreOperations` is exactly the set
   with a live gateway method and an operation-to-method map. Canonical names
   resolve at dispatch, and the HTTP bridge resolves them before its turn and
   control guards.
   `permission.evaluate` is a side-effect-free dry-run of the broker's risk
   decision and rules; `approval.get` is session-scoped; `agent.get` returns
   one definition, `artifact.get|list` expose session-scoped metadata, and
   `workspace.get` exposes truth-only workspace facts. Every core operation is
   now callable.
5. **Approvals and session lifecycle share services.** REST and gateway
   approvals delegate to `ApprovalService` for ownership, verdict/grant
   validation, the session-grant transaction, and durable resolution. Session
   delete and edits delegate to `SessionService` for the mutation claim and
   field order; context reads delegate to `services.session_context_view` for
   chunk serialization and token/budget totals.
   HTTP/RPC envelopes, auth, replay events, and wake/notify behavior are
   unchanged.
6. **Native provisioning has a live acceptance run.** A disposable macOS
   PostgreSQL 16.15 cluster with pgvector 0.8.7 exercised reuse, extension
   install, and teardown. The run exposed and fixed effective-database
   resolution for DSNs without a path or with percent-encoded names.
7. **Request size and live task cost are measured.** On one fixed task,
   workspace, and loopback mock provider, Machina's first model request was
   **2,101** input tokens against OpenCode's 6,361 (`cl100k_base` proxy). The
   live 10-task ×3 suite adds pass rate, wall time, fresh/total tokens, and
   shadow cost; it is not a model-quality score.
8. **Plugins execute, not just parse.** A bounded stdio JSON-RPC host starts
   plugins out of process, passes an allowlisted environment with no provider
   keys or OAuth tokens, validates returned tools/capabilities, and bounds
   calls. `plugin_list` reads manifests; `plugin_call` is approval-gated with
   `exec`/`net` effects and exact arguments in the digest. `/plugins` lists
   installed plugins. A stdlib-only Python SDK (`machina.plugin_sdk`) and a
   dependency-free Node/TypeScript SDK handle the JSON-RPC loop; the samples
   use them. Plugins declaring `hooks` may subscribe to the fixed observational
   `session.start` / `session.end` events; hooks never grant tools or approval
   authority.

## Remaining gaps, in priority order

1. **One HTTP service surface.** The generated client exists; REST approvals,
   session delete/edit, and context reads are unified. REST session read/history
   still differs from gateway `session.resume` (history source, bound, and
   redaction), and REST approval resume has no gateway continuation endpoint.
   Both are recorded in `FOUNDATION_STATUS.md` rather than forced into a shared
   shape that would change a response body.
2. **Plugin ecosystem breadth.** Python/TypeScript SDKs and observational
   hooks exist; tool schema promotion, transforms, and third-party ecosystem
   breadth are still behind OpenCode.
3. **Native-provider compaction checkpoints.** Machina has deterministic
   checkpoint/archive and LLM summaries; provider-native continuation remains
   unported.
4. **Validate native provisioning on live distros.** macOS scratch-cluster
   acceptance passes; real apt/dnf/pacman/systemd paths still need a
   fresh-machine run.
5. **Benchmark breadth.** A 10-task ×3 live suite now reports pass rate, wall
   time, fresh/total tokens, and shadow cost. It is one host/model with three
   repetitions, and provider latency dominates; it is not a universal ranking.
   The optimized full run is being measured; more tasks, hosts, and
   model-quality grading remain.

See [Positioning notes](POSITIONING.md) for the verified outliers, launch hooks,
and claims to avoid.

## Non-negotiable invariants

- Rules decide intent; the digest-bound approval and execution claim authorize
  execution.
- Plugins are capabilities, not trust; they run out of process with a scrubbed
  environment.
- PostgreSQL remains the single store. Local and server profiles share the
  schema, vector search, fenced claims, provenance, and audit.
- No platform metadata is added to prompts, compaction, or memory retrieval.
- A surface ships only with a live consumer and a test.
