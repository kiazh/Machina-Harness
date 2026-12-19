# Machina verification deliverables

This directory contains the strongest honest, machine-checked verification deliverable
that maps to this repository. It does **not** claim a literal formal proof of the full
program (522 Python source files, 136 TypeScript source files, 34 Swift source files,
PostgreSQL, OS/network effects, and external LLM providers). See
[`FEATURE_COVERAGE.md`](FEATURE_COVERAGE.md) for the complete subsystem-by-subsystem
matrix and `FEATURE_COVERAGE.json` for the machine-readable inventory.

## What is here

- `FEATURE_COVERAGE.md` / `FEATURE_COVERAGE.json` — generated coverage matrix (50
  subsystem rows; 22 `PROVEN_MODEL+CONFORMANCE`, 5
  `MODEL_CHECKED+CONFORMANCE`, 5 `CONFORMANCE`, 18 `NOT_MODELED`) plus
  live-scanned inventories of Python packages, gateway RPC methods (237 across 36
  namespaces), REST routes (52), CLI surface (49 commands / 18 groups), TypeScript
  UI features/tests, Swift sources/checks, and Lean theorems (18 modules, 656
  theorems, 383 `#guard`s at last regeneration).
- `generate_feature_matrix.py` — regenerates both matrix files from the repository
  scan + hand-curated status rows.
- `lean/` — self-contained Lean 4 project (`leanprover/lean4:v4.37.1`, no Mathlib
  dependency): `lake build` produces the `MachinaVerification` library and the
  `MachinaTests` executable.
- `conformance/export_fixtures.py` — imports and runs the **real** Python
  implementations in an isolated temporary HOME/working directory and prints
  deterministic `key=value` fixtures (no secrets, no database).
- `conformance/expected_fixtures.txt` — checked-in golden fixture output.
- `run_verification.sh` — deterministic gate: Lean build, Lean model tests, real
  Python export through `IO.Process` + golden comparison + model↔fixture checks,
  targeted pure Python pytest subset, targeted TypeScript UI tests, and Swift native
  notch checks.

## What is formally proven (Lean kernel, universal over models)

The Lean modules model deterministic kernels with OS/DB/time inputs supplied explicitly:

| Module | Proven subject |
| --- | --- |
| `MachinaVerification/Policy.lean` | permission decision ordering, confirm/send dominance, full-grant requirement, sensitive-capability exact coverage, desktop review fail-closed, grant usability/expiry/revocation/session binding, file/dir scope containment, length-prefixed digest framing injectivity |
| `MachinaVerification/Approvals.lean` | approval lifecycle pending→approved/denied/cancelled/expired→claimed→completed/failed/cancelled; one-shot claim and consumption; no replay; agent self-approval ban; durable-origin fail-closed when DB unavailable; legacy expiry rule; shared ApprovalService ownership/verdict/grant validation |
| `MachinaVerification/Receipts.lean` | excerpt/task-brief length bounds; checkpoint validation/instruction precedence; receipt dedupe/cap (64) and tool-pointer preservation; budgeted selection (item cap + cost bound); recent-window partition; ledger dedupe and bounds (artifacts/targets/failures/outcomes/notes) |
| `MachinaVerification/Plan.lean` | change/task state machine: approve/reopen/start/finish/cancel/retry/worker-settle/archive guards, dependency blocking, evidence requirement, terminal/archived immutability |
| `MachinaVerification/OpenSpec.lean` | structured spec validation (distinct requirement names, scenario requirement, delta section/rename rules), task-line check idempotence on unique titles, task normalization caps/uniqueness/dependency validity |
| `MachinaVerification/Auth.lean` | device token shape/length, mobile scope normalization/subset/denied rejection, operator-vs-device separation, notch token comparison fail-closed, RPC auth resolution, HTTP turn/control-plane/OIDC-host guards, notch-only method scoping, sliding-window rate limiting, usage request/token budget arithmetic, conservative token estimate, repair pressure/exceeded predicate |
| `MachinaVerification/Memory.lean` | memory duplicate collapse (`KeysNodup`), digest selection item/budget bounds and omission accounting, relevance bounds/monotonicity, redaction marker idempotence/no-secret-survival, configured-secret floor, Luhn-gated card redaction, fail-closed public text |
| `MachinaVerification/Delegation.lean` | `cap_child_authority` tool-cap intersection and unrestricted/zero-tool semantics, `definition_tool_cap` empty-list translation, `merge_authority` never widening tools or mode cap (rank minimum), full-grant source union/preservation, sandbox backend pinning, and `check_mode_cap` escalation denial |
| `MachinaVerification/Resident.lean` | resident grant allow/revocation/expiry/max-action bounds and consumption; scope cleaning/worker contract/default wildcards; autonomy mapping and downgrade/full-grant minting; coordinator authority reconciliation, family grant revocation, full-grant idempotence and auto-safe dispatch admission; goal terminal clearing and heartbeat claim requirements; batch input bounds/dedupe/claim bounds; handoff dispatch/exhaustion/takeback; desktop key/sequence validation bounds/read-last/click/scroll/wait, one-shot claim/cancel/finish fencing; contact email/bundle/label bounds |
| `MachinaVerification/Projection.lean` | evidence dedupe accounting/membership/blank preservation and budgeted selection accounting/protected retention/fallback/nonempty; request-projection validation (unique ids, unit rules, provider-required refs), floor refusal/retention/pinned/latest-group guarantees, budget bound and omission accounting, working-set instruction protection, gate failure/refusal semantics, context-window fallback/positivity and legacy-budget independence |
| `MachinaVerification/Tooling.lean` | core tool names/count; loaded/deferred marking acceptance availability/allow-list/visibility and deferred visibility invariance; visible subset of available/allowed; active tool-definition subset/nonempty fail-open; schema compaction preserving non-description fields, dropping description, and description/name bounds; role surface hiding rules (delegated delegation tools, nonresident reply worker, nondelegated peer message); canonical catalog counts and section validation |
| `MachinaVerification/Broker.lean` | tool-authority overlay composition (ambient mode-escalation denial, coordinator `delegate` worker cap vs direct tool limit, terminal observation `terminal_job` addition without launch capability, sandbox pinning, output tool subset of limit/parent); batch denial ordering (agent allow-list before step surface), output-recovery flag, terminal/compute/MCP timeout clamps, delegate-concurrency clamp, parent-question scope predicate; typed-result normalization, completion-failure shaping and saved-result classification |
| `MachinaVerification/Routing.lean` | ordered dedupe/add tools and route profile table (read-only profiles exclude `write_file`); base-confidence formula bounds/monotonicity; clarification branch precedence; agent trigger/family score formula and cap; sticky constraint merge with release; operation-scope rules; playbook mapping and subclass priority; context-fit buckets; eligible-route conditions; free-session route filtering subset/properties; auto worker-count exact/bounded rules; version-key padding; tier budgets; playbook/candidate predicates |
| `MachinaVerification/Artifacts.lean` | whole-line-or-pointer packing with separator budget bound, omission/pointer accounting, emitted-origin and pointer-subset invariants; disclosure never cut and still bounded; search stopword filtering/dedupe/16-term cap; stable candidate priority sort length/membership and bounded reducer packing/omitted pointer; token/flag/count cleaning; disclosure-claim precedence; cursor-version, rank-limit, page/cursor validation bounds and artifact constants |
| `MachinaVerification/Rag.lean` | weighted RRF result-id union/first-occurrence ordering (`fuseKeys`), contribution membership/positivity, rank-denominator and weight monotonicity; reranker selection matrix (none/cohere/local/http/auto local-first), unknown-backend fallback and positive timeout default; identity rerank top-k bounds; language alias normalization and token-estimate monotonicity |
| `MachinaVerification/Protocol.lean` | platform contract core-operation table and known/unknown operation resolution; question text/option-count bounds, option dedupe/cap, pending-for-owner and can-answer ownership/session/turn predicates, allow-other answer rules; configured-secret placeholder classification, reasoning-effort vocabulary normalization and boolean string coercion |

`MachinaTests` also executes concrete model checks (`#guard` examples live in each
module) and cross-checks selected fixtures from the real Python export against Lean
model computations.

## What is conformance-tested only

- The real Python implementation via `conformance/export_fixtures.py` (policy
  decisions/digests/scope, approval helpers, checkpoint validation, receipt/compression
  determinism and pair preservation, plan/OpenSpec functions, memory digest/redaction,
  auth token/scope guards, RPC/notch/rate-limit/usage/budget behavior, delegation
  authority composition, resident grants/scope/email/modes/batch validation/handoffs/
  desktop action & sequence specs, evidence & request projection/working set/context
  windows, tool projection/surface/schema compaction, capability catalog/self-model
  counts, broker authority overlay/denial/timeouts/typed-result guards, routing
  confidence/scores/context-fit/eligibility/free-session/worker-count/version/tier and
  playbook/scope/constraint helpers, line packing/reducers/text search/artifact cleaner
  and disclosure/cursor helpers, RRF/reranker selection/chunker language and token
  helpers, and platform contract/question/config-validation helpers). The checked-in
  golden file pins 544 deterministic key/value lines, and `MachinaTests` executes 709
  model/conformance checks (cross-checking selected fixtures against Lean model
  computations).
- Repository pytest subset in `run_verification.sh`, including the affected
  tool-projection, capability-catalog, self-model, evidence/request projection,
  context-window, resident-delegation, line-pack, platform-contract, questions,
  model-routing, agent-routing, playbooks, task-descriptor, tool-batch and chunking
  suites (plus the existing 337-file Python, 111-file UI, and 8-check Swift suites
  which remain the authoritative behavioral tests for unmodeled subsystems).
- TypeScript UI targeted node tests and Swift `notch/test-native.sh`.

## What remains unmodeled (and why)

PostgreSQL storage/transactions/advisory locks/row locks and SQL predicates,
OS/filesystem symlink/permission/TCC semantics and real macOS desktop action execution,
process scheduling/kill trees, network/provider transports and credentials,
FastAPI/Starlette runtime, JSON-RPC handler bodies, UI rendering/input, SwiftUI/AppKit,
LLM inference/memory extraction/RAG embeddings, regex engines/Unicode/URL parsing/
secret scanners, near-duplicate lexical similarity, injected tokenizer counting,
artifact view replacement and full multi-pass fit loops, live tool registry execution
(`tool_search`/`tool_invoke`/`tool_load` side effects), child-session/team-mesh
orchestration, resident daemon/heartbeat/RSI/life pipelines, SHA-256 collision
resistance/UUID determinism/idempotency hashing, regex prompt/intent/format detectors,
floating-point routing/RRF/cost arithmetic, recursive chunk-splitting/overlap and
format-specific reducer detectors, async question futures/timeouts, config file/env
precedence and installer/host behavior, and all external harness/MCP/plugin runtimes.
The coverage matrix records an explicit unmodeled reason for every such row; nothing
here is a literal proof of the full program.

## Toolchain setup (already performed in this environment)

Lean 4.37.1 was installed via elan's official installer into `~/.elan`; the project pins
`leanprover/lean4:v4.37.1` via `lean/lean-toolchain` and checks in `lean/lake-manifest.json`.
If setting up a fresh machine:

```bash
curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh | sh -s -- -y --no-modify-path
export PATH="$HOME/.elan/bin:$PATH"
```

## Running

```bash
# Full gate (Lean + Python fixture bridge + targeted Python/UI/Swift tests)
verification/run_verification.sh

# Lean + conformance bridge only
verification/run_verification.sh --lean-only

# Direct/manual
export PATH="$HOME/.elan/bin:$PATH"
(cd verification/lean && lake build && lake exe MachinaTests --root ../..)

# Regenerate matrix (after changing feature surface or Lean files)
.venv/bin/python verification/generate_feature_matrix.py

# Regenerate golden fixtures (after intentional fixture changes)
.venv/bin/python verification/conformance/export_fixtures.py > verification/conformance/expected_fixtures.txt
```
