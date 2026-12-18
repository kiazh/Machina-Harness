# Machina verification deliverables

This directory contains the strongest honest, machine-checked verification deliverable
that maps to this repository. It does **not** claim a literal formal proof of the full
program (522 Python source files, 136 TypeScript source files, 34 Swift source files,
PostgreSQL, OS/network effects, and external LLM providers). See
[`FEATURE_COVERAGE.md`](FEATURE_COVERAGE.md) for the complete subsystem-by-subsystem
matrix and `FEATURE_COVERAGE.json` for the machine-readable inventory.

## What is here

- `FEATURE_COVERAGE.md` / `FEATURE_COVERAGE.json` — generated coverage matrix (49
  subsystem rows) plus live-scanned inventories of Python packages, gateway RPC
  methods (237 across 36 namespaces), REST routes (52), CLI surface (49 commands /
  18 groups), TypeScript UI features/tests, Swift sources/checks, and Lean theorems.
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

`MachinaTests` also executes concrete model checks (`#guard` examples live in each
module) and cross-checks selected fixtures from the real Python export against Lean
model computations.

## What is conformance-tested only

- The real Python implementation via `conformance/export_fixtures.py` (policy
  decisions/digests/scope, approval helpers, checkpoint validation, receipt/compression
  determinism and pair preservation, plan/OpenSpec functions, memory digest/redaction,
  auth token/scope guards, RPC/notch/rate-limit/usage/budget behavior).
- Repository pytest subset in `run_verification.sh` (plus the existing 337-file Python,
  111-file UI, and 8-check Swift suites which remain the authoritative behavioral tests
  for unmodeled subsystems).
- TypeScript UI targeted node tests and Swift `notch/test-native.sh`.

## What remains unmodeled (and why)

PostgreSQL transactions/advisory locks/row locks, OS/filesystem symlink/permission/TCC
semantics, process scheduling/kill trees, network/provider transports and credentials,
FastAPI/Starlette runtime, JSON-RPC handler bodies, UI rendering/input, SwiftUI/AppKit,
LLM inference/memory extraction/RAG embeddings, regex engines/Unicode, SHA-256
collision resistance, UUID determinism, and all external harness/MCP/plugin runtimes.
The coverage matrix records an explicit unmodeled reason for every such row.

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
