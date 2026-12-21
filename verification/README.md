# Machina verification deliverables

This directory contains the strongest honest, machine-checked verification deliverable
that maps to this repository. It does **not** claim a literal formal proof of the full
program (605 Python source files, 149 TypeScript source files, 36 Swift source files,
PostgreSQL, OS/network effects, and external LLM providers). See
[`FEATURE_COVERAGE.md`](FEATURE_COVERAGE.md) for the complete subsystem-by-subsystem
matrix and `FEATURE_COVERAGE.json` for the machine-readable inventory.

## What is here

- `FEATURE_COVERAGE.md` / `FEATURE_COVERAGE.json` — generated coverage matrix (59
  subsystem rows; 31 `PROVEN_MODEL+CONFORMANCE`, 20
  `MODEL_CHECKED+CONFORMANCE`, 1 `PROVEN_MODEL`, 7 `CONFORMANCE`, 0 `NOT_MODELED`)
  plus live-scanned inventories of Python packages, gateway RPC methods (316 across
  44 namespaces), REST routes (121), CLI surface (50 commands / 23 groups), TypeScript
  UI/hosted-web features and tests, Swift sources/checks, and Lean theorems (41 modules,
  1,575 theorems, 1,041 `#guard`s at last regeneration).
- `generate_feature_matrix.py` — regenerates both matrix files from the repository
  scan + hand-curated status rows.
- `lean/` — self-contained Lean 4 project (`leanprover/lean4:v4.37.1`, no Mathlib
  dependency): `lake build` produces the `MachinaVerification` library and the
  `MachinaTests` executable.
- `conformance/export_fixtures.py` — imports and runs the **real** Python
  implementations in an isolated temporary HOME/working directory and prints
  deterministic `key=value` fixtures (no secrets, no database).
- `conformance/expected_fixtures.txt` — checked-in golden fixture output.
- `context_os_eval_results.json` — checked-in deterministic Context OS eval results
  (token savings, answer/recovery quality, omission correctness; latency informational).
- `run_verification.sh` — deterministic gate: Lean build, Lean model tests, real
  Python export through `IO.Process` + golden comparison + model↔fixture checks,
  targeted pure Python pytest subset, deterministic Context OS evals, targeted
  TypeScript UI tests, and Swift native notch checks.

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
| `MachinaVerification/PrivateResident.lean` | private resident boundaries: hard daily token/cost/action/storage budget envelopes and fixed-order denial reasons (paused > disabled > vault > cooldown > token > cost > action > storage), admission iff fits, monotone charging and post-exhaustion denial; channel capability separation (read-only/prompt/approve never imply each other), privileged actions never authorized by any scope, pairing single-use/revoked/expired/used/inactive/wrong-sender denial, replay idempotency, rate/size bounds, human-only outbound send approval with exact digest (resident/model/policy denied); receipt append links, mandatory non-empty limits disclosure, redaction disclosure, honest signed-local vs unsigned-local provenance (forged labels invalid), tamper-evidence modulo hash collisions, sequential chain verification; vault key-state gates (locked/corrupt/permission/uninitialized/missing-key deny access), all-or-nothing deletion clearing items+key and revoking access, retention keep/expiry/purge bounds and storage limits; voice push-to-talk gating, permission-required states, mic indicator tied to open mic, reduced-motion waveform disable, disabled-output text-only fallback |
| `MachinaVerification/Projection.lean` | evidence dedupe accounting/membership/blank preservation and budgeted selection accounting/protected retention/fallback/nonempty; request-projection validation (unique ids, unit rules, provider-required refs), floor refusal/retention/pinned/latest-group guarantees, budget bound and omission accounting, working-set instruction protection, gate failure/refusal semantics, context-window fallback/positivity and legacy-budget independence |
| `MachinaVerification/Tooling.lean` | core tool names/count; loaded/deferred marking acceptance availability/allow-list/visibility and deferred visibility invariance; visible subset of available/allowed; active tool-definition subset/nonempty fail-open; schema compaction preserving non-description fields, dropping description, and description/name bounds; role surface hiding rules (delegated delegation tools, nonresident reply worker, nondelegated peer message); canonical catalog counts and section validation |
| `MachinaVerification/Broker.lean` | tool-authority overlay composition (ambient mode-escalation denial, coordinator `delegate` worker cap vs direct tool limit, terminal observation `terminal_job` addition without launch capability, sandbox pinning, output tool subset of limit/parent); batch denial ordering (agent allow-list before step surface), output-recovery flag, terminal/compute/MCP timeout clamps, delegate-concurrency clamp, parent-question scope predicate; typed-result normalization, completion-failure shaping and saved-result classification |
| `MachinaVerification/Routing.lean` | ordered dedupe/add tools and route profile table (read-only profiles exclude `write_file`); base-confidence formula bounds/monotonicity; clarification branch precedence; agent trigger/family score formula and cap; sticky constraint merge with release; operation-scope rules; playbook mapping and subclass priority; context-fit buckets; eligible-route conditions; free-session route filtering subset/properties; auto worker-count exact/bounded rules; version-key padding; tier budgets; playbook/candidate predicates |
| `MachinaVerification/Artifacts.lean` | whole-line-or-pointer packing with separator budget bound, omission/pointer accounting, emitted-origin and pointer-subset invariants; disclosure never cut and still bounded; search stopword filtering/dedupe/16-term cap; stable candidate priority sort length/membership and bounded reducer packing/omitted pointer; token/flag/count cleaning; disclosure-claim precedence; cursor-version, rank-limit, page/cursor validation bounds and artifact constants |
| `MachinaVerification/Rag.lean` | weighted RRF result-id union/first-occurrence ordering (`fuseKeys`), contribution membership/positivity, rank-denominator and weight monotonicity; reranker selection matrix (none/cohere/local/http/auto local-first), unknown-backend fallback and positive timeout default; identity rerank top-k bounds; language alias normalization and token-estimate monotonicity |
| `MachinaVerification/Protocol.lean` | platform contract core-operation table and known/unknown operation resolution; question text/option-count bounds, option dedupe/cap, pending-for-owner and can-answer ownership/session/turn predicates, allow-other answer rules; configured-secret placeholder classification, reasoning-effort vocabulary normalization and boolean string coercion |
| `MachinaVerification/Turn.lean` | stop-rail precedence (deadline > token budget > task-run > exploration); repair deadline clamp/exceeded/nudge predicates; verification-nudge evidence conditions; steering text/queue/drain/retention bounds; repair token pressure bands/exceeded/stale-char bounds; bounded env int; additive turn counters; final-answer admission single-use/loop-guard, phase precedence, exploration listing cap/reset/stop, stream recovery cap, pause collection origin |
| `MachinaVerification/Context.lean` | chunk target/hard-max clamps and whole-line ordered partition/nonempty chunk model; deterministic fallback token estimates (ASCII/weighted positivity, quarter weights 1..4); archive query length/dedupe/cap and subset; merge hit model; bounded selection length/subset; summary length cap |
| `MachinaVerification/Jobs.lean` | cron part/multi-part validation, expansion value bounds and DOM/DOW OR-vs-AND truth table/search bound; weekday modulo, Gregorian leap-year/month-length/days-in-year bounds and weekday advance; script extension/path-part/dependency-path safety, allowlist entry/dependency bounds, approval conjunction; shell-job foreground timeout default, output cap floor, admission <16, announce predicate, update-tail 128 cap; gateway job-kind/script-path/interval/prompt/ownership guards; background join timeout |
| `MachinaVerification/Security.lean` | provider-name grammar/reserved rejection; loopback host classification and base-URL authorization/plaintext opt-in; env-key grammar and file/line byte limits; Host authority IPv6/default-port elision; URL control-character rejection; IP public policy; store-fence constants |
| `MachinaVerification/PlatformRules.lean` | effect rank ordering (allow < ask < deny) and worst-effect aggregation; last-match rule selection model; plugin id grammar/length properties and uppercase rejection; entrypoint path safety; capability vocabulary; manifest validation contradictions and host limits |
| `MachinaVerification/PluginLifecycle.lean` | wildcard glob matching (`*`/`?`/literals) with ASCII case-lowering; semantic-version grammar 2–4 numeric segments plus optional sign suffix bounds/rejections; SDK tool-name grammar and duplicate rejection; SDK request-handling decision precedence; registry unique registration/unregister filtering, hook vocabulary, timeout floor/default, three-failure circuit-breaker transition; loader decision precedence; constants |
| `MachinaVerification/ControlPlane.lean` | worktree active-cap clamp and count/free-disk admission, dirty/ahead cleanup retention vs explicit discard, ship execute gate (confirm + exact/stale digest + blockers), trigger ingress precedence (secret → signature → enabled → size → event → dedupe → rate limit → approval pause/auto-queue) and transition table, role permission monotonicity, session-access lattice/effective owner+ACL composition, conservative role assign/remove/change/transfer guards, ACL grant bounds, invitation usability, durable turn claim/recovery/cancel/status/idempotency rules, push dedupe/disabled/expiry suppression precedence, delivery failure classification, and governance constants |
| `MachinaVerification/Recovery.lean` | claim reconciliation decisions (live/self claims never released; dead-instance or expired turn release clears the claim, appends one interruption marker, cancels pending approvals, preserves queued steering; mutation release; idempotent reconciliation) and agent/RPC restart loop guard (pending, hourly limit, cooldown, allowed) |
| `MachinaVerification/ContextOS.lean` | standalone Context OS kernels: reversible compress/decompress roundtrip, view/tier independence, paged read roundtrip/bounds, adaptive-mode fallback, budget/omission/pointer invariants (`packLines` cost/subset/pointer/accounting/all-fit/omission), digest accounting/budget, checkpoint validation and instruction precedence, token scope authorization (project and pinned-session containment), cursor validity/invalidation/scope predicates and page bounds, stateless protocol metadata/capability checks and tools-only capability discovery, crash/restart store recovery atomicity/idempotence/schema preservation |
| `MachinaVerification/Providers.lean` | provider alias canonicalization (`hermes-proxy→hermes`) and identity; per-provider reasoning-effort vocabularies, unset/valid/invalid normalization and kiro rejection; pricing selective cost summation (zero categories skipped, used missing rate unknown, zero total unknown), override provenance defaults/preservation, entry-rate presence; constants |
| `MachinaVerification/MemoryStore.lean` | memory category vocabulary membership/rejection; importance/base-strength clamp bounds; age-days nonnegative/future zero; forgetting threshold iff/zero-threshold and importance decay-factor bounds; proposal kind/origin/title/payload bounds and pending-cap; teach key/content/notes bounds; bounded tool-name selection; brief budget cap; authority tier cases |
| `MachinaVerification/Workspace.lean` | CR/LF/CRLF scan ordering and line-ending detection (default LF, CRLF, CR, mixed, no-terminator); language/LSP extension mappings and profile cases; revision token 32-lower-hex+digits format; quickopen subsequence/reflexive/append-left and bounded ranked take; review severity normalization/rank, compact findings caps, reviewed-count bound, constants |
| `MachinaVerification/Connectors.lean` | connector-id/env-name/tool-name/header-name grammars and rejection/bound theorems; disallowed header set/host rejection; literal-loopback classification; OAuth callback path slash/length/character/traversal guards and segment predicates; OAuth mode/auth vocabularies and limits; config timeout/result/concurrency/retry/name/argv bounds |
| `MachinaVerification/RuntimeSupport.lean` | JSON-RPC/application error codes; local-only transport admission guard; protocol legacy event canonicalization/idempotence; skill-name grammar and content/trigger/metadata bounds, schema/stage vocabulary, slug character lowering/replacement; constraint dedupe/cap, revision clamp, plan caps; observability retention/truncation-with-marker bounds; config enum/range/policy-rule/byte-cap predicates |
| `MachinaVerification/McpAcpA2A.lean` | MCP mode ceiling/rank admission; bounded-text marker budget; chat-arg validation precedence; UUID shape length/head; ACP mode fallback and exact/prefix tool-kind classification; A2A task-state precedence, history tail bound, timeout clamp, request-id acceptance; MCP/A2A constants |
| `MachinaVerification/Interop.lean` | platform scopes/removal support; effective-scope clamp/reject; literal prompt mechanism vocabulary; bounded diagnostics length theorem; presence/absence truth tables; retry-model guard; parse-line/line caps; team member/timeout caps; middle-truncation length bound; safe depth/dict/list caps; constants |
| `MachinaVerification/Desktop.lean` | native-input timeout-warning predicate; browser backend selection precedence; loopback verify/public-URL pre-DNS/blocked-request guards; form origin/submit/field/marker/byte bounds; private-browser/opencli session/site grammars; target/args/timeout/URL guards; settle clamp; rank caps; email validation; constants |
| `MachinaVerification/BuiltinTools.lean` | private-part/private-file policy with env-prefix exception and append closure; read/edit/page byte bounds; symlink/regular/hard-link checks; command allowlist/blocked args; localhost URL and external-network decision; compute languages/argv/shell payload/timeout/snapshot match; sandbox class/isolation/runtime mapping; crawl bounded ints/constants |
| `MachinaVerification/CoreSupport.lean` | stagnation round/trailing-K decision; cache-hit/source coherence; context-token fallback accounting; session-create validation precedence/initial state; deliverable cap/basename/satisfied-unmet/scratch; retention gate/preserved types; prompt preview/exempt append/page-refusal/upstream truncation; triage resolution; complexity caps/levels; preselect token filter; embedding-token parse bound |
| `MachinaVerification/QuestionBroker.lean` | broker bind/unbind lookup replacement/removal; session pending cancellation membership; ask admission precedence/accepted-iff; answer acceptance conditions/rejections/done/cancel-blank bypass; second-answer rejection; question/answer/label/description caps; skip-text substitution; constants |
| `MachinaVerification/WorkReceipts.lean` | provenance honesty/no-inflation/wrapper labels/reexecuted effective level; file hash + diff binding and coverage gaps; approval digest → one-shot claim → action binding (replay, expiry, scope, self-approval, grant revocation) and artifact hash binding; check-on-final-diff/tamper/test-edit scope rules; mandatory limit disclosures/false-complete rejection; policy gate (provenance, required checks, unsandboxed cap, cost, models/components, approvals, limits) and base-branch policy source |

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
  helpers, platform contract/question/config-validation helpers, turn stop/budget/
  steering/task-policy helpers, context chunking/token/archive helpers, cron/script/
  shell-job/gateway-job guards, security provider/URL/env/fetch validation helpers,
  policy-rule/plugin-manifest validation, provider alias/effort/pricing lookups, memory
  category/clamp/proposal/teach/authority validation, workspace line endings/language/
  quick-open ranking/review bounds, connector config/OAuth validation and derive/URL
  normalization helpers, runtime gateway/skill/planned-step/observability/config
  validation helpers, MCP/ACP/A2A validation and broker/model helpers, interop
  platform/scope/bounds/harness-helper decisions, desktop/browser/form/private-browser/
  opencli/Apple validation and design ranking, builtin file/terminal/compute/sandbox/
  crawl validators, core progress/models/session/deliverables/prompt/tool-view/
  triage/complexity/serialization helpers, question-broker lifecycle helpers, plugin
  glob/version/SDK/registry/request-handling helpers, cron field/calendar/leap-day/
  weekday, script dependency/allowlist/approval, shell notify-retention helpers,
  Work Receipt canonicalization/hash/coverage/approval/check/disclosure/artifact/policy/signing
  kernels, agent standards / stateless MCP pure rules, Context OS
  engine/store/tool/protocol fixtures (`context_os.*`) with deterministic evals,
  Maki private resident boundary fixtures (`private.*`) with budget, channel, vault,
  receipt, voice, and Windows portability checks, and control-plane governance fixtures
  (`control_plane.*`) for worktrees/ship/triggers/team/durable turns/push.
  The checked-in golden file pins 1222 deterministic key/value lines, and `MachinaTests`
  executes 1402 model/conformance checks (cross-checking selected fixtures against
  Lean model computations).
- Repository pytest subset in `run_verification.sh`, including the affected
  tool-projection, capability-catalog, self-model, evidence/request projection,
  context-window, resident-delegation, line-pack, platform-contract, questions,
  model-routing, agent-routing, playbooks, task-descriptor, tool-batch, chunking,
  repair-gate/intent, steering, turn-state, provider-failure/loopback and shell-jobs
  suites, plus targeted connector/workspace/skill/config/interop/harness/a2a/acp/
  questions/session/opencli/web-form/terminal/compute/sandbox/file-edit tests where
  pure, plus plugin-runtime/platform-client/contract-operations/background-task suites
  (plus the existing 367-file Python, 115-file UI, and 9-check Swift suites which
  remain the authoritative behavioral tests for unmodeled subsystems).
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
floating-point routing/RRF/cost arithmetic, recursive chunk-splitting/overlap/markdown
fence parsing, format-specific reducer detectors, async question futures/timeouts,
config file/env precedence and installer/host behavior, cron timezone-aware datetime/
UTC conversion library, subprocess/process-group/cancellation scheduling, DNS/TLS/SSRF/
network clients,
DB/migrations/crypto/keychain backends, skill injection/rule regex engines, LSP and
git/gh execution, snapshot/diff persistence, connector network/OAuth browser/stdio
transports, plugin subprocess JSON-RPC transport, MCP stdio/ACP/A2A HTTP transports,
external harness CLI execution/auth files, OS accessibility/TCC and AppleScript/JXA,
Playwright/Chrome/DOM/HTTP/DNS/forms, filesystem fd/TOCTOU/shell/container execution,
async question futures/timeouts/event emission, and all external harness/MCP/plugin
runtimes.
The coverage matrix records an explicit unmodeled reason for every such row; nothing
here is a literal proof of the full program.

## Remaining coverage status and limits

At last regeneration there are **0 `NOT_MODELED` rows**. Status is deliberately
conservative:

- `PROVEN_MODEL+CONFORMANCE` (26 rows) have universal Lean theorems over their pure
  deterministic kernels plus real-Python conformance fixtures/tests. External effects
  (DB/transactions, OS/TCC, network/TLS, subprocess/streaming, UI/Swift) remain
  explicitly unmodeled per row.
- `PROVEN_MODEL` (1 row: `restart-recovery`) has universal Lean theorems over its pure
  claim-reconciliation and restart-loop-guard kernels plus executable model checks and
  repository tests, without a golden Python conformance-fixture cross-check; PostgreSQL
  row locks, PID/start-marker probes, process spawning, and UI timing remain unmodeled.
- `MODEL_CHECKED+CONFORMANCE` (20 rows) have executable Lean models/invariants and
  conformance fixtures/tests, but still omit at least one deterministic kernel detail
  (for example regex/language classification tables, floating-point RRF/cost/ranking
  arithmetic, exact tokenizer/Unicode parsing, markdown/diff parsers, or handler-level
  serialization) in addition to external runtime behavior. Their row-level `unmodeled`
  notes list the exact remaining deterministic gaps and runtime boundaries; no
  full-subsystem proof is claimed.
- `CONFORMANCE` (5 rows) are external-runtime/UI/Swift/protocol surfaces validated by
  repository tests and inventory scans only: `oidc-auth`, `rest-api`, `cli`,
  `ui-typescript`, `notch-swift`.

Recent upgrades in milestone 6 moved all five previously `NOT_MODELED` rows
(`mcp-server-acp-a2a`, `interop-harnesses`, `desktop-native-apple`,
`builtin-tools-files-terminal-web`, `core-runtime-support`) to
`MODEL_CHECKED+CONFORMANCE`. `questions-ask-user` was promoted from
`MODEL_CHECKED+CONFORMANCE` to `PROVEN_MODEL+CONFORMANCE` after modeling the pure
question-broker bind/unbind/cancel/ask/answer state machine while leaving async
waiting and transport runtime unmodeled. Milestone 7 additionally promoted `plugins`
(wildcard glob/version grammar/SDK tool+request handling/registry breaker/loader
decisions) and `jobs-cron-scripts` (multi-part cron expansion bounds, Gregorian
calendar/leap-year/weekday arithmetic, script dependency/allowlist/approval policy,
shell notify retention). The control-plane milestone promoted `control-plane-governance`
(worktree ownership/cleanup, ship gate, trigger dedupe/approval pause, team role/ACL
monotonicity, durable turn claims/recovery, push dedupe/limits) to
`PROVEN_MODEL+CONFORMANCE`; the remaining 20 `MODEL_CHECKED+CONFORMANCE` rows each
record their exact deterministic gap plus runtime boundaries in `unmodeled`.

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

## CI integration

`.github/workflows/ci.yml` includes a dedicated `verification` job on `ubuntu-latest`.
It installs the locked Python and UI dependencies, installs the pinned elan bootstrap
(then Lean 4.37.1 from `lean-toolchain`), and runs `verification/run_verification.sh`:
Lean build, `MachinaTests` plus the Python fixture bridge, the isolated-HOME Python
conformance subset, and the targeted TypeScript UI tests. Swift native notch checks are
skipped on non-macOS hosts by the script and remain covered by the `native-notch` job on
macOS. Run the same commands locally with:

```bash
verification/run_verification.sh --lean-only   # Lean build + MachinaTests + fixture bridge
verification/run_verification.sh                # full gate (+ isolated-HOME pytest/UI/Swift on macOS)
```

`run_verification.sh` uses an isolated temporary HOME and does not require secrets,
a database, or network access for the checked-in gate; the golden fixture file and Lean
project manifest are checked in. A CI runner can cache `~/.elan` and
`verification/lean/.lake` between runs.
