# Autonomous Edge Loop

**Goal:** make Machina the best agent harness product, not a feature union.
Better than OpenCode in every dimension that matters: API/client coherence,
plugins, permissions, models/providers, agents, workspace, token efficiency,
memory/RAG, durability, security, onboarding, and release quality.

This is an operating plan for an autonomous repeat loop. Each iteration must
leave `main` better and measurably no worse on tokens, memory, latency, or
security.

## North star

> The agent runtime you can trust with long-running work: local in one command,
> durable on a server, extensible everywhere, with memory that compounds.

The product must be obviously better to use, not just architecturally purer.

## Non-negotiables

1. **No token regression.** A change that increases input/output tokens must
   show a measured win elsewhere in the same task class. No prompt bloat for
   architecture metadata.
2. **No memory/RAG regression.** Recall, precision, hit rate, retrieved tokens,
   and query latency have budgets. Every memory change runs the fixed eval.
3. **No dead seams.** A module, endpoint, method, or plugin surface lands with
   its live consumer and an end-to-end test. If the consumer is not ready, the
   seam does not merge.
4. **One authoritative store.** Adapters translate at the edge; they never
   create a second transcript, event log, memory store, or approval path.
5. **Rules are intent, not execution authority.** Digest-bound approval and
   the execution claim remain the security boundary.
6. **Everything is measured.** Token, memory, latency, install, recovery, and
   security metrics are recorded per slice.
7. **`main` is always releasable.** Small PRs, CI green, no long-lived branch
   that cannot ship.
8. **Tests live in Machina-DevTools.** Unit tests may stay in-repo; behavioral,
   integration, adversarial, and eval tests go to `kiazh/Machina-DevTools`.
9. **Delete the old path in the same change that completes the new one.** No
   permanent dual implementations.
10. **A feature is not done until a user can use it.** UI, CLI, API, errors,
    docs, and tests are one slice.

## Scorecard: beat OpenCode

| Dimension | Target | Gate |
|---|---|---|
| API/client | One canonical contract, generated clients, same service for TUI/desktop/web/SDK | Contract conformance + one real client consumes it |
| Plugins | Out-of-process, capability-scoped, typed TS/Python SDK | Sample plugin installs, runs, and is denied an undeclared capability |
| Permissions | Ordered rules + digest approval + TTL/claim | Rule `allow` cannot bypass digest; stale approval cannot execute |
| Compaction | Summary, native provider, deterministic checkpoint/archive | Same task success at lower tokens; archive remains exact |
| Agents | Primary/subagent/all, durable child ownership | Child survives restart or leaves a reconciled terminal |
| Providers/models | Catalog with capabilities/variants/cost, routing/accounting | New provider added without core edits |
| Workspace | Filesystem, PTY, VCS, worktrees, snapshots as first-class APIs | One API conformance test per resource |
| Local mode | `machina` with an automatically managed loopback PostgreSQL, one process | Install-to-first-answer under 60s; same contract suite passes |
| Server mode | External PostgreSQL, fenced claims, OIDC, audit | Crash/restart/takeover tests pass |
| Token efficiency | Fewer or equal tokens for equal success | Fixed task suite + per-task budget |
| Memory/RAG | Better recall/precision at bounded tokens | LoCoMo fixed split and retrieval latency budget |
| Security | Zero P1 findings, fail-closed defaults | External adversarial suite + audit |
| Onboarding | One action, no manual setup | Fresh-machine acceptance run |
| Release | Signed, reproducible, SBOM, upgrade path | Hash match + upgrade test |

## Autonomous repeat loop

Run this loop continuously. One iteration = one vertical slice.

### 1. Read state
- Read this plan, `docs/platform/FOUNDATION_STATUS.md`, the active OpenSpec
  change, and the latest loop log.
- Check `main` CI and the open PR list.
- Pick the **first unchecked slice** whose dependencies are satisfied.

### 2. Define the slice
Write a one-paragraph user outcome and the acceptance test before code:

```text
User outcome:
<what a user can now do that they could not before>

Live consumer:
<UI/CLI/API/plugin/client path that uses it>

Metrics:
<token, memory, latency, install, security>

Delete:
<old path removed in this slice>
```

If any field is empty, stop. Do not start.

### 3. Write the failing test first
- Add the behavioral test to `kiazh/Machina-DevTools` (or update an existing one).
- Add a focused unit test in this repo only if the behavior is pure/isolated.
- Pin the test against the real gateway/API, not a mock of the thing being built.

### 4. Implement the smallest end-to-end path
- Adapt the existing core; do not fork it.
- Wire the live consumer in the same change.
- Delete the replaced path.
- Keep platform metadata out of prompts, compaction, and memory extraction.
- No new module without an import from the live path.

### 5. Verify
Run, at minimum:
- focused unit tests
- DevTools behavioral suite
- token budget for the affected task class
- memory/RAG eval when the slice touches retrieval, compaction, or prompts
- restart/recovery when the slice touches turns, jobs, or claims
- full repo suite before merge

Record numbers in the loop log. A regression blocks the merge.

### 6. Ship
- Commit small and explain the behavior change.
- Push, open PR, wait for green CI.
- Merge to `main`; delete the branch.
- Update `docs/platform/FOUNDATION_STATUS.md` and the loop log.
- If the slice changes a user surface, add a release note.

### 7. Choose the next slice
Start again at step 1. Never batch unrelated slices to “save time.”

## Slice order

### Phase A — Contract becomes live
1. Canonical event adapter → live SSE/gateway emission; one real client consumes it.
2. Delete the duplicated event mapping.
3. Generated client/types used by TUI for one flow.
4. `platform.contract` remains read-only metadata; no prompt cost.

**Gate:** one turn produces canonical events end-to-end; no duplicate durable log.

### Phase B — Policy without weakening execution
1. Wire `PolicySet` into broker `guard` before approval.
2. Map existing operations to `action`/`resource`.
3. Tests: allow/ask/deny; deny wins; rule allow still requires digest when needed.
4. Keep saved grants and TTL.

**Gate:** a rule cannot authorize an action the digest/claim rejects.

### Phase C — Plugin host
1. Discovery + manifest loading from a configured directory.
2. Out-of-process host handshake and capability grant.
3. Sample TS plugin adds a tool; undeclared network/filesystem is denied.
4. Plugin tool schemas respect the tool budget.

**Gate:** install, run, deny, uninstall; no core process authority leak.

### Phase D — Local profile
1. Keep the canonical PostgreSQL store; no second SQL model.
2. Derive `local` from loopback topology and `server` from an external host, with `MACHINA_PROFILE` as an explicit override.
3. Reuse the installer-managed loopback PostgreSQL for one-click local setup.
4. Same contract suite in local and server profiles; only multi-worker and OIDC are server-only.

**Gate:** full contract suite passes both; no second memory implementation; no capability lie.

### Phase E — Product parity and edge
1. Desktop/web clients on the generated contract.
2. Worktrees/PTY/VCS/filesystem APIs.
3. Provider/model catalog with variants/capabilities.
4. Compaction strategy interface (summary/native/checkpoint).
5. OpenCode-compatible client/plugin adapters where they do not compromise security.

### Phase F — Measured superiority
1. Token-efficiency suite across coding, research, and long-running tasks.
2. Memory/RAG eval with fixed train/holdout.
3. Reliability: crash, restart, takeover, stale approval, double execution.
4. Security adversarial suite.
5. Publish the scorecard.

## DevTools test plan

Add to `kiazh/Machina-DevTools`:

| File | Covers |
|---|---|
| `tests/test_edge_platform_contract.py` | contract version, profiles, gateway method, generated TS freshness |
| `tests/test_edge_command_surface.py` | `/mode`, `/permission`, `/approvals`, `/grants`, `/route`, no legacy aliases |
| `tests/test_edge_policy_pipeline.py` | rule intent → digest approval → claim; no bypass |
| `tests/test_edge_event_contract.py` | real turn → canonical events, no duplicate log |
| `tests/test_edge_plugin_host.py` | sample plugin, capability denial, uninstall |
| `tests/test_edge_local_profile.py` | local profile end-to-end on the managed PostgreSQL store |
| `tests/test_edge_token_memory_budget.py` | prompt/compaction/memory boundaries and budgets |

Each test must run against this checkout through `MACHINA_REPO` and fail closed
if the feature is absent.

## Current state

- `main`: `a710a42c` (policy, local profile, event schema, every core
  operation, plugin host, Python plugin SDK, and the external conformance pin
  merged).
- Wired: policy rules in the broker, local profile on the PostgreSQL store,
  one live event schema, canonical operation-to-method dispatch, every core
  operation, out-of-process plugin host, `/plugins`, and a Python plugin SDK.
- Removed: the unwired canonical event adapter, the unused seq envelope, and
  the planned-operation backlog; no dormant adapter merged.
- Not wired: generated HTTP/client SDK, plugin hooks and TypeScript SDK,
  native provider checkpoints, native PostgreSQL provisioning, token benchmark.
- Guard: platform metadata is forbidden in prompt/compaction/memory paths.

## Loop log template

```text
## Iteration N — <date>
Slice:
User outcome:
Live consumer:
Tests added (DevTools):
Metrics before/after:
Old path deleted:
CI:
Merged:
Next:
```

## Stop conditions

The loop may stop only when:

- every scorecard dimension meets its gate,
- `main` is green and releasable,
- no P0/P1 security findings remain,
- token and memory budgets are no worse than the baseline and better in the
  claimed dimensions,
- every advertised surface has a live consumer and an end-to-end test,
- no unchecked slice remains in this plan.

Until then: continue.
