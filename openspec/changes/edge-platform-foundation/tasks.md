# Tasks

- [x] Record ADR-0005 for one service, two profiles, one contract, and one plugin ABI.
- [x] Define the versioned canonical contract with resource, operation, event, and error shapes.
- [x] Derive the canonical event vocabulary from the live protocol schema instead of maintaining a second event model.
- [x] Map every advertised core operation to a live gateway method; report planned operations separately; resolve canonical names at dispatch.
- [x] Define local/server profiles and fail closed on unavailable guarantees.
- [x] Keep PostgreSQL as the single store; derive the active profile from database topology and report it from `platform.contract`.
- [x] Implement ordered policy-rule evaluation without bypassing digest approvals.
- [x] Wire ordered policy rules into the broker guard (deny/ask win, allow upgrades pending only) with a live `/permission rules` and `policy.list` surface.
- [x] Implement capability-scoped plugin manifest validation.
- [x] Wire safe plugin manifest discovery into `platform.plugins`.
- [x] Implement the out-of-process plugin host with a capability envelope, bounded RPC, approval-gated `plugin_call`, and a sample plugin.
- [x] Add contract, profile, policy, and plugin tests. Verify: `python -m pytest tests/test_platform_contract.py`.
- [x] Write the OpenCode compatibility matrix.
- [x] Rename slash commands so `/mode` is routing, `/permission` is authority, `/approvals` is decisions, and `/grants` is reusable authority. Remove legacy aliases.
