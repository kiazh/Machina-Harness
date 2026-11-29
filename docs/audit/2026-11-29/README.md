# Deep audit — 2026-11-29

Read-only audit wave, followed by scoped fix waves and independent verification
passes. The notch UI rewrite is owned by the UI subagent; do not edit `notch/`
or the signing files during this wave.

## Audit domains

| Report | Scope |
|--------|-------|
| `core-turn-tools.md` | `machina/core/` turn loop, agent, tool batch/results, react phases, LLM calls, context prep, post-turn, orchestrator, session, usage |
| `resident-autonomy.md` | `machina/resident/`, `machina/permissions/`, self-model, life, motivation, grants, approvals, worker authority |
| `gateway-api-remote.md` | `machina/gateway/`, `machina/api/`, turn events, SSE, device auth, mobile, approvals, reconnect/order |
| `tools-integrations.md` | `machina/tools/`, `machina/connectors/`, OpenCLI, terminal/file/web/delegation, schemas, timeouts, cleanup |
| `db-schema-perf.md` | `machina/db/`, schema init/migrations, queries, indexes, pools, transactions, locks, N+1 |
| `tests-ci-quality.md` | test suite, external DevTools, architecture ratchet, ruff/mypy/bandit, flaky/hanging tests, dead tests, duplicates |
| `security-crosscut.md` | token/secrets handling, command/path/network boundaries, permission enforcement, TCC/signing, cross-layer bypasses |

## Rules for auditors

- Read the relevant code line by line; do not stop at a grep summary.
- Every finding needs `file:line`, severity (P0 blocker / P1 correctness / P2 polish), evidence, and a concrete fix.
- Distinguish: dead code, duplicate logic, unwired feature, wrong tool call, hang/blocking path, security boundary, performance issue, missing test.
- Run static checks and targeted tests where safe. Never start the live gateway, mutate the live database, send external messages, or edit code.
- Write only your report file. No commit.
