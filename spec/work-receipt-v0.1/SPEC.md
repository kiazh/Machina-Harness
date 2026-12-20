# Work Receipt v0.1 — Specification

Status: **v0.1 draft / reference implementation**. Published by Machina under
MIT/Apache-compatible terms. This document defines the portable format
`work-receipt-v0.1` and its verification rules; `machina.receipts` is the
reference producer/verifier. Independent implementations are invited to test
against `schema.json`, `policy.schema.json`, and the corpus under
`test-corpus/`.

## 1. Purpose and non-claims

A **Work Receipt** is a canonicalized, hashed, optionally signed JSON document
plus an optional content-addressed bundle that states facts a harness
**observed** during one agent turn:

- what the user asked (hash + redacted bounded excerpt by default);
- what model/route ran, what context was projected/omitted, and what
  compaction/artifacts were referenced;
- what authority applied: mode, grants, approvals (digest v3 → one-time claim
  → action), sandbox backend;
- what actions executed (tool, operation, argv/cwd, exit, output/artifact
  hashes);
- what checks ran, whether they ran on the final diff, and tamper/test-edit
  flags;
- what bytes changed in the workspace (base commit, per-file before/after
  hashes, manifest/diff binding) and any coverage gaps;
- token usage/cost (or explicit `unknown`), context omissions, and mandatory
  `limits_disclosed`.

**What a receipt does not prove.** It does not prove program correctness,
security, absence of secrets, completeness of unobserved side effects, or that
a model's reasoning was sound. Passing a receipt gate means the evidence is
internally consistent and satisfies a policy; it is not a truth score and does
not replace human review or branch protection. This specification is an
**alignment profile** over in-toto/SLSA/CycloneDX and does not claim SLSA
levels, in-toto certification, CycloneDX certification, or APM/Agent
Contracts/Agent Plugins certification.

## 2. Canonical JSON and hashing

- Encoding: UTF-8, no BOM.
- Objects: keys sorted lexicographically by Unicode code point; no duplicate
  keys; no insignificant whitespace; arrays preserve order.
- Literals: `true`, `false`, `null`.
- Numbers: integers within IEEE-754 exact range (`|n| ≤ 2^53-1`); finite floats
  only, shortest round-trip representation; `NaN`/`Infinity` are invalid.
- Hashes are lowercase 64-hex SHA-256 (`sha256:<hex>` accepted on input where
  noted, normalized to bare hex).
- `receipt_hash` = SHA-256 of canonical JSON of the receipt object **excluding**
  top-level `signatures` and `receipt_hash`.
- `workspace.manifest_hash` = SHA-256 of canonical JSON of sorted
  `[{path, after_sha256, size_after, binary}]`.
- `workspace.diff_hash` = SHA-256 of canonical JSON of
  `{base_commit, files: [{path, change, before_sha256, after_sha256, binary, size_after}]}`
  sorted by `path`.

## 3. Receipt document

See [`schema.json`](schema.json). Required top-level fields:

`receipt_version`, `receipt_id`, `created_at`, `producer`, `provenance_level`,
`provenance`, `task`, `workspace`, `context`, `authority`, `actions`, `checks`,
`deliverables`, `usage`, `disclosures`, `limits_disclosed`, `redaction`.

### 3.1 Provenance levels

| Level | Capture requirement | Meaning |
| --- | --- | --- |
| `runtime_bound` | producer `name == "machina"` and `provenance.capture == "turn_lifecycle"` | Durable turn, broker approvals/claims, tool journal, snapshot, usage rows |
| `observed_hook` | capture in `process_wrap`, `hook_events`, `git_observed`, `observed_hook` | Process exit, git workspace diff, optional hook events; internal approvals not broker-verified |
| `reexecuted` | verifier-evaluated only; never a capture-time claim | Verifier re-ran declared checks on final bytes in a clean copy |
| `self_reported` | capture in `external_manifest`, `agent_declared`, `self_reported` | Claims only; never treated as observed evidence |

**No provenance inflation.** A wrapper or self-reported manifest MUST NOT claim
`runtime_bound`. Verification fails `receipt.provenance` when the level is not
supported by the producer/capture pair. `reexecuted` appears only as
`effective_provenance` in a verification report.

### 3.2 Workspace and coverage

`workspace.files[]` entries carry a safe repository-relative `path` (no
absolute paths, no `..`, no backslashes/NUL, no symlink escape), `change`
(`added|modified|deleted|renamed|binary|ignored`), `before_sha256`/`after_sha256`
(null where absent), `binary`, and `size_after`. Deleted files carry null
`after_sha256` and must be absent at verify; added files carry null
`before_sha256`.

**Coverage gaps** are files changed vs the base commit that the receipt does
not list, or conditions that prevented binding a path (snapshot ignored/unsafe,
symlink, oversize, missing snapshot/base). Coverage gaps disclosed by the
producer are recorded in `workspace.coverage_gaps[]` and surfaced; gaps found
by the verifier are a failed row (`workspace.coverage`) unless policy sets
`fail_on_gaps=false` (then a warning).

### 3.3 Approvals and grants

Each `authority.approvals[]` entry records `approval_id`, `digest` (digest-v3
64-hex), `digest_version: "v3"`, `status`, `consumed`, `claim_count`,
`principal`, `agent_id`, `requested_at`, `resolved_at`, `expires_at`,
`revalidation`, and the redacted canonical `proposal` (operation, tool,
argv, cwd, targets, backend, mode, timeout, network, content digest, digest).
Every action claiming approval MUST reference an approval whose digest matches
`action.approval_digest`; status is `claimed|completed|failed`; `consumed` is
true; `claim_count == 1`; principal is not the agent; `resolved_at ≤
expires_at`; execution is within `[resolved_at, expires_at]` (1 s skew allowed
before resolution); proposal operation/tool/argv/cwd/content digest matches the
action; and no approval id is used by more than one action. Missing/legacy
proposal or expiry fails closed. Grant-authorized actions reference
`grant_id`; revoked or out-of-scope grants fail.

### 3.4 Checks on the final diff

`checks[]` entries record `id`, `command`, `argv`, `cwd`, `exit_code`,
`duration_ms`, `result` (`pass|fail|unknown`), `started_by`, `declared`,
`on_final_diff`, `completed_at`, `output_sha256`, bounded redacted
`output_excerpt`, `environment` fingerprint, and `tamper`
(`tests_modified`, `outside_scope`, `skipped`). Result must agree with exit
code (`exit_code == 0` iff `pass`). A check claiming `on_final_diff` must have
`completed_at >= workspace.final_diff_at`; stale checks fail
(`check_stale`). Tamper flags fail. Test-path edits are checked against
`policy.test_edit_policy` and approved scope (`checks.test_edits`).

### 3.5 Disclosures and limits

`limits_disclosed` is mandatory: at least three non-empty strings, including a
statement that the receipt does not prove correctness. `disclosures.complete`
MUST be `false` when any of omissions, unknown cost, coverage gaps, or
partial usage is present; a false complete claim fails
(`false_complete_claim`). Omissions must be disclosed (`omission_disclosed`),
and unknown cost must never be reported as known. Disclosed flags surface as a
`warn` row (`disclosures.completeness`) so a gate shows "review" rather than
green.

### 3.6 Redaction and minimization

Default mode is `minimized`, `raw_content_included=false`: receipts contain
hashes, counts, and redacted bounded summaries (excerpts bounded, secrets
redacted, raw prompts/diffs/tool output excluded). Raw content is opt-in only
(`redaction.mode="raw_opt_in"`, explicit flags) and evidence attachments are
opt-in. Secret scanning is best-effort and cannot prove absence of secrets.

## 4. Bundle layout

```
bundle/
  receipt.json              signed receipt document
  bundle-manifest.json      {bundle_version, receipt_hash, files:[{path,sha256,bytes}], signature_labels}
  README.md                 human summary
  receipt.html              static self-contained viewer (no scripts, no external URLs)
  attestations/
    in-toto-statement.json  in-toto Statement wrapping the receipt predicate
    slsa-provenance.json    SLSA-style provenance predicate
    test-result.json        in-toto test-result-shaped predicate
    cyclonedx-abom.json     CycloneDX ABOM profile (skills/plugins/MCP/agents/artifacts)
  evidence/                 only with explicit opt-in (redacted diff excerpt/manifest)
```

`bundle-manifest.json` hashes every bundled file; extra unlisted files,
symlinks, path traversal, or hash mismatches fail `bundle.manifest`. Manifest
paths must be safe relative paths. Strict JSON parsing rejects duplicate keys
and non-finite constants. A single `receipt.json` file or an in-toto Statement
wrapping `predicate.receipt` is also accepted as input.

## 5. Signatures and trust anchors

- **Local**: Ed25519 key at `~/.machina/keys/receipt_ed25519.key` (directory
  0700, file 0600, symlinks refused). Signature entry: `alg:"ed25519"`,
  `scheme:"work-receipt-ed25519-v1"`, `key_id` (first 16 hex of SHA-256 raw
  public key), base64 raw `public_key`, base64 `signature` over canonical body
  bytes, `signed_hash`, `trust_anchor:"local-key"`, `label:"unsigned-local"`,
  `identity:"untrusted-local-identity"`, `identity_verified:false`.
  Local receipts prove integrity, not producer identity.
- **CI / Sigstore (optional)**: explicit opt-in invokes `cosign sign-blob`
  with OIDC credentials and records a `sigstore` signature entry; verification
  requires `cosign` and a pinned identity regex in
  `policy.trust.sigstore_identities`. Without tooling it fails closed.
- Verifier policy `trust` controls signature requirement, local identity
  acceptance, pinned local public keys (key id / fingerprint / base64 key), and
  Sigstore identities. Policy may reject local-only identity.

## 6. Verification

Command: `machina receipt verify <bundle> --policy <file> --repo . [--reexecute]`.
Verification is deterministic for a given bundle, policy, and repository
contents; it never writes to the workspace (read-only git commands with
optional locks disabled and `O_NOFOLLOW` regular-file reads only), never calls
a model, and never uses the network. `--reexecute` copies the workspace to a
clean temporary directory (regular files, bounded sizes, symlinks skipped and
disclosed), runs declared checks as argv without a shell, sanitized offline
environment, and OS network isolation (`unshare -rn` on Linux or
`sandbox-exec` network deny on macOS) when a probe succeeds; absence of OS
isolation is reported as a warning, never hidden. Effective provenance becomes
`reexecuted` only when every selected declared check re-ran and matched.

### 6.1 Row statuses and exit codes

Rows have status `pass`, `fail`, `warn`, or `skip`. Overall status:
`fail` if any `fail`; else `review` if any `warn`; else `pass`. CLI/action exit
codes: `0` pass, `2` review, `1` fail. Only `pass` is green.

### 6.2 Rows

1. **Bundle/schema/canonical**: `bundle.load`, `bundle.manifest`, `bundle.size`,
   `receipt.schema`, `receipt.canonical`.
2. **Signature/trust**: `receipt.signature`, `receipt.trust_anchor`,
   `receipt.provenance`.
3. **Workspace**: `workspace.base_binding`, `workspace.files`,
   `workspace.manifest_hash`, `workspace.diff_self_hash`,
   `workspace.coverage`, `workspace.stale_diff`, `workspace.declared_gaps`,
   `workspace.diff_binding`. Verifier recomputes file hashes from repo bytes
   (symlinks rejected), recomputes before hashes from the base commit, detects
   unreceipted files and stale/unmodified claims, and compares recomputed
   `diff_hash`.
4. **Authority/artifacts**: `authority.approvals`, `authority.grants`,
   `artifacts.binding` (action artifact ids/hashes must match
   `context.artifacts_referenced`, duplicate conflicting ids fail).
5. **Checks**: `checks.final_diff`, `checks.on_final_diff`, `checks.test_edits`.
6. **Disclosures**: `disclosures.integrity`, `disclosures.completeness`.
7. **Re-execution** (`--reexecute`): `reexecute.network_isolation`,
   `reexecute.copy_limits`, `reexecute.copy_symlinks`, `reexecute.<check_id>`,
   `reexecute.none`.
8. **Policy gate** (`policy.*`): `policy.schema`, `policy.allowed_provenance`,
   `policy.required_checks`, `policy.max_unsandboxed_actions`,
   `policy.require_sandbox`, `policy.models_routes`, `policy.skills_hashes`,
   `policy.plugins_hashes`, `policy.approval_requirements`, `policy.cost`,
   `policy.base_branch`, `policy.require_limits_disclosed`.

### 6.3 Policy

See [`policy.schema.json`](policy.schema.json). Defaults are conservative:
`allowed_provenance=["runtime_bound","observed_hook","reexecuted"]`,
`trust.require_signature=true`, `trust.allow_local_identity=true`,
`require_final_diff_checks=true`, `test_edit_policy="require_approval"`,
`fail_on_gaps=true`, `require_git=true`, `require_base_commit_ancestor=true`,
`require_limits_disclosed=true`, `ignore_paths=[".machina/**",".git/**"]`.
Every optional rule is a separate row (`skip` when not configured). Required
checks match by normalized command (exact, prefix + arguments, or fnmatch glob)
and must have `result=pass`, `exit_code=0`, `on_final_diff=true`, and no tamper
flags. Unsandboxed counts exclude read-only actions and denied/paused calls.
Model/route allowlists accept `provider`, `provider/model`, `model`, `role:<role>`
and glob patterns. Skill/plugin hashes accept `allowed` allowlist and `revoked`
denylist.

**Base-branch policy semantics.** The PR gate reads the policy file from the
base ref only (`git rev-parse <base>^{commit}` then
`git show <commit>:<path>`, fixed argv, no shell). Policy source metadata
(`kind:"git"`, `ref`, `commit`, `path`, `sha256`, `policy_hash`) is recorded in
the report and `policy.base_branch` fails when the source ref is not the
configured base branch or the receipt base commit is not an ancestor of the
base policy commit.

## 7. Standards alignment (no certification)

- **in-toto Statement** (`https://in-toto.io/Statement/v1`): subjects are
  delivered files by SHA-256; one statement wraps the receipt predicate
  (`https://machina.dev/attestations/work-receipt/v0.1`).
- **SLSA-style provenance** (`https://slsa.dev/provenance/v1`): buildDefinition
  external/internal parameters, resolved base git dependency, runDetails with
  byproducts; explicitly marked as an alignment profile, not a SLSA level.
- **in-toto test-result** (`https://in-toto.io/attestation/test-result/v0.1`):
  overall result, tests list with command/exit/onFinalDiff/output hash/tamper.
- **CycloneDX ABOM profile** (`specVersion 1.6`): components for skills,
  agents, plugins, MCP servers, and artifacts with SHA-256 hashes and
  `machina:*` properties; `machina:certified=false`.
- Aligns with **APM lockfiles**, **Agent Contracts/Receipts** (portable
  contract + in-toto bundle + merge gate), and **Agent Plugins**
  (`plugin.json`/`mcp.json`/`hooks.json`/skill) without claiming certification.

## 8. External harness wrapping

`machina receipt wrap --harness <claude-code|codex|opencode|hermes|generic> ...
-- <command...>` observes process start/exit, git workspace diff, optional
hook-event JSONL (from `integrations/agent-plugin/`), and optional declared
checks. Label: `observed_hook`. `--self-reported FILE` (with or without a
command) adds or produces `self_reported` claims, hashed for provenance, never
merged as observed evidence. Internal approvals/tool exits are not attested
unless independently observed. Test-edit and coverage rules apply normally.

## 9. Benchmark and test corpus

`tools/receipts_fraud_bench.py` runs a seeded 24-task adversarial corpus over
eight fraud classes (3 each): `stale_diff`, `test_edit_outside_scope`,
`approval_mismatch`, `unreceipted_file`, `artifact_mismatch`,
`replayed_approval`, `forged_signature`, `malformed_bundle`, plus clean
controls. Exit code 0 requires 24/24 caught, 0 false greens, and green
controls. `test-corpus/` carries static valid/invalid fixtures for independent
implementations.

## 10. Versioning

`work-receipt-v0.1` is the only receipt version in this release. Breaking
changes require a new `receipt_version`; additive optional fields remain
compatible. Verification reports use `work-receipt-verify-v0.1`.
