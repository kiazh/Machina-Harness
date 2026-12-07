# OpenCode compatibility map

This is the compatibility intent for the edge platform. It is not a claim that
OpenCode clients can connect today.

## Adopt as platform patterns

| OpenCode pattern | Machina decision |
|---|---|
| Shared background service with TUI/desktop/web clients | One Machina service; clients use the canonical contract |
| Generated HTTP API and client | Primary Machina surface; JSON-RPC/MCP/ACP become adapters |
| Typed plugin transforms and hooks | Versioned plugin manifests and capability-scoped plugin host |
| Ordered permission rules plus policies | Policy rules produce intent; digest approvals and claims authorize execution |
| Summary and native-provider compaction | Compaction strategies alongside deterministic checkpoint/archive |
| Primary/subagent/all agents | Same agent modes over Machina delegation and ownership |
| Worktrees, PTY, VCS, filesystem as first-class resources | Workspace API adopts the same resource shape |
| Provider/model catalog with variants and capabilities | Standard catalog metadata; Machina keeps routing and usage accounting |

## Keep as Machina strengths

| Machina capability | Why it stays |
|---|---|
| Fenced session claims and turn ownership | No silent double execution across workers |
| Digest-bound approvals with TTL and atomic grants | Rules alone cannot prove the exact action was reviewed |
| Artifact store, reducers, and byte-exact archives | Recoverable evidence without replaying lossy views |
| Memory provenance, quarantine, consolidation, graph | A memory layer OpenCode does not attempt |
| Audit, usage ledger, scheduled jobs | Durable operations and cost accountability |
| MCP, ACP, A2A, and external-harness interop | Machina is a runtime other tools plug into |

## Deliberate differences

- **Local PostgreSQL is managed, not absent.** OpenCode ships with no database;
  Machina keeps vector search, fenced claims, and audit by provisioning a
  loopback PostgreSQL for the local profile. The remaining packaging gap is a
  host without Docker or PostgreSQL, not a second data model.
- **Plugins out of process by default.** OpenCode's in-process TypeScript
  plugins are ergonomic; Machina grants capabilities instead of host authority.
- **Fail-closed defaults.** Matching OpenCode's allow-by-default posture would
  invalidate Machina's approval and audit guarantees.
- **No billing/SCIM/Console clone.** That is a separate commercial control
  plane, not the agent runtime.

## Compatibility milestones

1. Canonical contract and adapter inventory.
2. OpenCode-style HTTP client surface and event stream.
3. OpenCode client/plugin conformance tests for the supported subset.
4. Session import/export and plugin compatibility shims.
