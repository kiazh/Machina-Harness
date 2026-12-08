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
measure model quality. There is still no model-quality task-success or
total-cost benchmark.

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
| Compaction | Background summaries, native provider checkpoints | LLM summary + deterministic checkpoint/archive + background auto-compaction; no native provider checkpoint | OpenCode narrowly |
| Memory / RAG | Basic session context | Provenance, quarantine, consolidation, graph retrieval, hybrid RAG | Machina |
| Multi-agent | Primary/subagent/all | Ownership, operations, repair turns, durable delegation | Machina |
| Workspace / VCS / PTY | Uniform first-class APIs | Broad services; `session.get`, `tool.list`, `session.compact`, `artifact.get`, `artifact.list`, and `workspace.get` are canonical | OpenCode (breadth) |
| Local / zero-ops | No database; single binary | Guided installer: Docker/native/existing choice, native PostgreSQL fallback, setup wizard, auto-launch; macOS native acceptance passed | OpenCode (simplicity), Machina (guided setup) |
| Token efficiency | Mature | First-request benchmark: 4,226 vs 6,361 input tokens on one fixed task; scripted tool-loop fidelity suite passes for both harnesses; deterministic prompt/tool/compaction budgets with a CI gate; no model-quality or total-cost benchmark | Unproven overall; Machina lower first-request input |
| Security | Ordered rules; in-process plugins run with host authority | Fail-closed approvals, digest binding, explicit risk rules, env-scrubbed out-of-process plugins | Machina |
| Onboarding | One binary, no services | One action: asks DB/provider/MCP choices, provisions, verifies, launches | Parity on supported hosts |
| Release rigor | Mature | Signed, reproducible wheel/sdist/launcher, SBOM, pinned external tests | Machina |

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
7. **First-request overhead is measured.** On one fixed task, workspace, and
   loopback mock provider, Machina's first model request was 4,226 input tokens
   against OpenCode's 6,361 (`cl100k_base` proxy). This measures request size,
   not success or total cost.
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
5. **Head-to-head benchmark suite.** First-request overhead is measured. A
   fixed task suite that reports success, total tokens, and cost is still
   missing; token efficiency remains unproven overall.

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
