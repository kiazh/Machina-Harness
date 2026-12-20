# Work Receipt v0.1 test corpus

Static fixtures for independent implementers and the reference verifier:

- `valid/clean-receipt.json` — schema-valid unsigned receipt with correct
  `manifest_hash`, `diff_hash`, and `receipt_hash` (hash excludes `signatures`
  and `receipt_hash`). Validate with `schema.json`.
- `valid/policy.json` — complete example policy accepted by
  `policy.schema.json` and `machina.receipts.policy`.
- `invalid/missing-limits.json` — violates mandatory `limits_disclosed`.
- `invalid/unsafe-path.json` — workspace path traversal (`../escape.py`).
- `invalid/wrong-version.json` — unsupported `receipt_version`.
- `invalid/duplicate-key.json` — strict JSON duplicate-key rejection.
- `invalid/malformed.json` — truncated JSON.
- `invalid/expired-replayed-approval.json` — structurally valid receipt whose
  approval expired before execution and whose approval id is replayed by a
  second action (must fail `authority.approvals`).

The seeded 24-task adversarial corpus (stale diff, test edits, approval
mismatch/replay, unreceipted file, artifact mismatch, forged signature,
malformed bundle) lives in `machina/receipts/fraud_bench.py` and runs via
`tools/receipts_fraud_bench.py`.
