# Tasks

- [x] Record ADR-0005 for one service, two profiles, one contract, and one plugin ABI.
- [x] Define the versioned canonical contract with resource, operation, event, and error shapes.
- [x] Define local/server profiles and fail closed on unavailable guarantees.
- [x] Implement ordered policy-rule evaluation without bypassing digest approvals.
- [x] Implement capability-scoped plugin manifest validation.
- [x] Add contract, profile, policy, and plugin tests. Verify: `python -m pytest tests/test_platform_contract.py`.
- [x] Write the OpenCode compatibility matrix.
- [x] Rename slash commands so `/mode` is routing, `/permission` is authority, `/approvals` is decisions, and `/grants` is reusable authority. Remove legacy aliases.
