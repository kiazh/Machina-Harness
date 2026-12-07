# Edge Loop Log

## Iteration 0 — 2026-12-07 — foundation and boundary cleanup

Slice: canonical contract, profiles, policy-rule evaluator, plugin manifest,
command surface, contract introspection, boundary guards.

User outcome: one vocabulary and one contract; no-alias `/mode` vs
`/permission`; clients can read the contract without prompt cost.

Live consumer: `platform.contract` gateway method; generated TypeScript
contract; UI command surface.

Tests added: `tests/test_platform_contract.py`,
`tests/test_platform_boundaries.py`; DevTools self-knowledge and route-table
suites pass. Full repo suite: 1724 passed, 12 skipped. UI: 1453 tests, 0 fail.

Metrics: no prompt or memory code touched; boundary test forbids platform
metadata in prompt/compaction/memory modules. No baseline token change.

Old path deleted: unwired canonical event adapter removed before merge; legacy
slash-command aliases removed (explicit product decision).

CI: green. Merged: `aa54c9ae`.

Next: Phase A, slice 1 — canonical event adapter wired to live SSE/gateway
emission, with a real turn conformance test and one client consumer.
