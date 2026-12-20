# Machina Receipts (Work Receipt v0.1)

Machina Receipts turns every settled turn into a portable, tamper-evident
**Work Receipt**: a canonical JSON document plus optional bundle that states
what the harness observed — task, workspace diff, approvals, tool actions,
checks, artifacts, usage/cost, context omissions, and explicit limits — without
asking you to trust the model's prose. The open format is `work-receipt-v0.1`;
the spec, JSON Schema, and test corpus live in
[`spec/work-receipt-v0.1/`](../spec/work-receipt-v0.1/SPEC.md).

> A receipt attests **process**, not program correctness. Always read
> `limits_disclosed` and `disclosures.flags`. A green gate is not a proof that
> code is correct, secure, or complete.

## How capture works

- `TurnLifecycle.stream()`/`run()` opens a durable `turn_receipts` row before the
  agent loop; `TurnLifecycle.close()` finalizes it under an idempotent
  optimistic update. **Zero extra model calls.**
- During the turn:
  - `PermissionBroker.guard` journals each authorized action (`argv`, `cwd`,
    `mode`, `backend`, canonical digest v3, approval id, grant id) into
    `turn_receipt_events` (best effort, never changes authorization);
  - `ToolResultRecorder` journals tool completion, exit code, duration,
    output hash, redacted bounded excerpt, and artifact handle;
  - `request_gate.evaluate_request` records the latest context-projection
    summary (protected/omitted counts, omission disclosure, refusal);
  - workspace snapshots (`workspace/snapshots.py`) record `turn_id` and
    `finalized_at` in the manifest.
- At finalize the assembler (`machina/receipts/assembler.py`) reads those rows
  plus `permission_approvals`/`permission_grants`, `llm_usage`,
  `tool_artifacts`, `context_chunks` (compaction checkpoint/ledger hashes,
  memory digest), `plan_changes`/`plan_tasks` (OpenSpec evidence), and
  read-only git state. Missing optional rows are handled deterministically:
  usage becomes `missing`, cost `unknown`, checks empty, and the receipt is
  marked incomplete with a `limits_disclosed` entry and disclosed flags.
- Crashes: an unfinalized open row or a missing row can be reconstructed on
  export (`provenance.finalization = "reconstructed"`), with the recovery
  disclosed. Parallel turns/sessions are keyed by `(session_id, turn_id)`;
  duplicate finalizes return the winning stored receipt.
- Files changed without snapshot coverage are bound from read-only git diff
  state when possible; otherwise a coverage gap is recorded rather than
  silently dropped.

Schema: `machina/db/work_receipts_schema.sql` (applied by
`initialize_schema`/`initialize_runtime_schema`).

## CLI

```bash
# Finalize (if needed), sign with local ed25519 key, write a bundle
machina receipt export --session <id> [--turn <id>] --out ./receipt-bundle
machina receipt export --session <id> --signer none --json   # unsigned
machina receipt export --session <id> --include-evidence      # opt-in redacted diff excerpt

# Inspect
machina receipt status --session <id> [--json]

# Verify deterministically (never mutates the workspace; no network/model calls)
machina receipt verify ./receipt-bundle --policy policy.json --repo .
machina receipt verify ./receipt-bundle --policy .machina/policy.json \
  --policy-ref origin/main --repo . --reexecute --format json
machina receipt verify ./receipt-bundle --repo . --format sarif --out receipt.sarif
machina receipt verify ./receipt-bundle --repo . --format html --out receipt.html

# Attach to a PR (explicit confirmation; fixed `gh pr comment` argv only)
machina receipt attach-pr --bundle ./receipt-bundle --repo . --pr 42 --confirm

# Wrap an external harness (observed_hook, never runtime_bound)
machina receipt wrap --harness claude-code --task "Fix parser" --repo . \
  --hooks-file ~/.machina/receipts/hooks/current.jsonl \
  --check "pytest -q" --out ./wrapped-bundle -- claude -p "Fix parser"
```

`verify` exit codes: **0** pass (green), **2** review (warnings/evidence gaps),
**1** fail. `--reexecute` runs declared checks (argv, no shell) on final bytes
in a clean temporary copy with a sanitized offline env and OS network
isolation when available (`unshare -rn` / `sandbox-exec`); missing isolation is
reported as a `reexecute.network_isolation` warning. Effective provenance in
the report becomes `reexecuted` only when all selected checks re-ran and
matched.

### Policy file

JSON or YAML; see [`policy.schema.json`](../spec/work-receipt-v0.1/policy.schema.json)
and [`spec/work-receipt-v0.1/test-corpus/valid/policy.json`](../spec/work-receipt-v0.1/test-corpus/valid/policy.json).
Every optional check is a separate `policy.*` row (`skip` when not configured).
The PR gate reads policy **from the base branch only**; `policy.base_branch`
also checks the receipt base commit is an ancestor of the base policy commit.

## What verification checks (row-by-row)

- **Bundle/format**: bundle manifest file hashes, extra files, symlinks, size,
  strict JSON (duplicate keys rejected), schema, canonical body hash.
- **Signature/trust**: ed25519 or optional Sigstore; local receipts are labeled
  `unsigned-local` / `untrusted-local-identity` (integrity, not identity).
  Policy can require signatures, pin local keys, disable local identity, or
  require pinned Sigstore identities.
- **Provenance**: no inflation — `runtime_bound` requires Machina
  `turn_lifecycle`; wrappers are `observed_hook` or `self_reported`.
- **Workspace**: base commit resolves, file SHA-256s match repo bytes
  (symlinks/path traversal rejected), recomputed manifest/diff hashes match,
  no unreceipted changed files vs base, no receipt-listed file that wasn't
  changed, declared coverage gaps surfaced/escalated.
- **Authority**: approval digest v3 ↔ action binding, one-time claim/no
  replay, expiry, non-agent principal, scope/proposal match, grant
  revocation/scope, artifact handle ↔ content hash binding.
- **Checks**: result agrees with exit code, check ran on the final diff (not
  stale), tamper flags, test-edit scope under policy (`allow` / `forbid` /
  `require_approval`).
- **Disclosures**: mandatory `limits_disclosed`, consistent completeness
  flags (cannot claim complete with omissions/unknown cost/gaps/partial usage),
  omissions disclosed, unknown cost never reported as known. Disclosed flags
  produce a `warn` row so the gate shows **review** rather than green.
- **Policy gate**: allowed provenance, required checks passed on final diff,
  unsandboxed action cap, sandbox requirement, model/route allowlists,
  skill/plugin hash allow/revoke lists, approval requirements, known/max cost,
  base-branch policy source, limits disclosure.

## Local key and trust

`~/.machina/keys/receipt_ed25519.key` (dir 0700, file 0600, symlinks refused)
is created on first export/sign. Local signatures prove integrity against
accidental edits; they do **not** identify a person or organization. Receipts
are labeled `unsigned-local` / `untrusted-local-identity`, and verifier policy
decides whether to accept that anchor. CI can optionally use Sigstore/OIDC
(`--signer sigstore` with `MACHINA_RECEIPT_SIGSTORE=1` and `cosign` + OIDC
credentials); without tooling it fails closed. Local export never uploads
anything and never stores provider keys.

## Privacy and data minimization

Default receipts contain hashes, counts, and redacted bounded summaries; raw
prompts, diffs, and tool outputs are excluded. Secret-looking material is
redacted before persistence and output. `--include-evidence` is explicit
opt-in and writes a redacted bounded diff excerpt under `evidence/`. Redaction
is best-effort; absence of secrets is not guaranteed and is disclosed.

## Bundle, reports, and standards

`export` writes `receipt.json`, `bundle-manifest.json`, `README.md`,
`receipt.html` (static, no scripts/external URLs), and `attestations/`:
in-toto Statement wrapping the receipt predicate, SLSA-style provenance,
in-toto test-result predicate, and CycloneDX ABOM profile (skills/plugins/MCP/
agents/artifacts with SHA-256 hashes). These are **alignment profiles** with
explicit non-certification notes — no SLSA level or in-toto/CycloneDX/APM/
Agent Contracts/Agent Plugins certification is claimed.

## Surfaces

- **TUI Changes → 4 Evidence**: shows receipt id/hash, provenance, files,
  coverage gaps, approvals, checks on final diff, usage/cost, disclosure flags;
  `V` verifies rows (`receipt.verify`), `E` exports a signed bundle
  (`receipt.export`). The page loads summaries via `receipt.get` with
  `snapshotId`.
- **Gateway RPC**: `receipt.get`, `receipt.export`, `receipt.verify`
  (export/verify are local-channel only).
- **MCP server tools**: `receipt_status`, `receipt_verify`, `receipt_emit`.
- **GitHub Action**: [`.github/actions/machina-receipts-gate`](../.github/actions/machina-receipts-gate/README.md)
  verifies bundles from `bundle-path`, `.machina/receipts/`, or PR comments;
  posts row-by-row comment + check run; reads base-branch policy; never
  auto-merges.
- **Agent Plugin**: [`integrations/agent-plugin/`](../integrations/agent-plugin/README.md)
  provides `plugin.json`, `mcp.json`, `hooks.json`, observation-only hook
  recorder, and a skill for Claude Code / Codex / OpenCode / Hermes.

## Adversarial eval

```bash
python tools/receipts_fraud_bench.py --json
```

Runs 24 deterministic seeded tasks (3 each across stale diff, test edits
outside scope, approval mismatch, unreceipted file, artifact mismatch, replayed
approval, forged signature, malformed bundle) plus clean controls. It exits 0
only when all 24 are caught with **zero false greens** and every clean control
passes. See `tests/test_work_receipts_fraud.py`.

## Honest limits

- Receipts are only as complete as captured actions; opaque child processes,
  network peers, and effects outside the harness are not attested.
- Verification proves internal consistency and policy satisfaction, not code
  correctness; weak/absent checks produce weak evidence (flagged
  `checks.final_diff` warning and policy rows).
- Local signatures are integrity anchors, not identity; use CI signing/pinned
  keys for producer identity.
- `--reexecute` reruns declared argv checks only; compound shell checks are
  refused rather than run through a shell. Network isolation depends on OS
  primitives and is disclosed when unavailable.
- Lean proofs cover pure verification predicates only (see
  `verification/lean/MachinaVerification/WorkReceipts.lean`); PostgreSQL,
  cryptography, git, subprocesses, and UI are covered by tests and the fraud
  benchmark.
