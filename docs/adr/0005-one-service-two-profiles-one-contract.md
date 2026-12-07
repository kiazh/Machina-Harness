# ADR 0005: One service, two profiles, one contract

- Status: accepted
- Date: 2026-12-07
- Revised: 2026-12-07 — PostgreSQL is the single store; the local profile manages
  a loopback instance instead of introducing embedded storage.
- Change: `openspec/changes/edge-platform-foundation/`

## Context

Machina has durable execution, memory, approvals, and auditability, but its
domain is exposed through REST, JSON-RPC, SSE, MCP, ACP, and interop adapters
that can drift. OpenCode demonstrates the opposite strength: one background
service, one generated HTTP API, one client model, and a typed plugin surface.

The product must serve two deployments without becoming two products:

- a zero-ops local install for one person, backed by an automatically managed
  local PostgreSQL,
- a server with an external PostgreSQL, fenced claims, and multi-worker
  execution.

## Decision

Adopt one canonical platform contract and treat every transport as an adapter.

1. **One service.** Sessions, turns, events, tools, policy, memory, plugins,
   providers, and workspaces belong to one domain service.
2. **Two profiles, one store.** Both profiles use the canonical PostgreSQL
   schema. The `local` profile is single-process and manages a loopback
   PostgreSQL automatically; the `server` profile points at an external
   database and adds multi-worker execution and OIDC. A profile changes
   topology and guarantees, never the API shape or the data model.
3. **One contract.** Canonical resources, operations, and error bodies live in
   `machina/platform/contract.py`; the canonical event vocabulary is the live
   protocol schema in `machina/protocol/events.json`. HTTP/SSE is the primary
   surface; JSON-RPC, MCP, ACP, and CLI are adapters. Clients are generated or
   built against the contract, not against a transport.
4. **Rules decide intent; digest and claim decide execution.** Ordered
   `action`/`resource`/`effect` rules produce allow/ask/deny. An `ask` becomes
   the existing digest-bound approval and durable claim. Rules never authorize
   an execution by themselves.
5. **Plugins are capabilities, not trust.** A versioned manifest declares
   tools, providers, agents, commands, hooks, UI, storage, filesystem, and
   network access. Third-party plugins run outside the core process and receive
   only declared capabilities.
6. **Memory remains a Machina layer.** Provenance, quarantine, consolidation,
   graph retrieval, and untrusted-evidence fencing stay first-class; compaction
   gains summary, native-provider, and deterministic checkpoint strategies.

## Consequences

- Existing RPC/REST surfaces become adapters over the canonical service; new
  features must be added to the contract first.
- Both profiles keep vector retrieval, fenced claims, provenance, and audit;
  only multi-worker execution and OIDC are server-only.
- The local install stays one-click by provisioning its PostgreSQL through the
  installer-managed container path. Hosts without a container runtime need
  native PostgreSQL before the profile can report ready.
- Plugin authors get a stable, versioned surface; the core keeps its execution
  guarantees.
- The command surface aligns with the same nouns: `/mode` selects routing,
  `/permission` selects authority, `/approvals` handles decisions, `/grants`
  handles reusable authority.
- Until adapters are complete, some surfaces expose a subset. The capability
  report must say so instead of silently degrading: `coreOperations` contains
  only callable operations, and designed-but-uncallable operations are listed
  as `plannedOperations`.

## Rejected alternatives

- **Keep every transport as a separate domain implementation.** Guarantees and
  security fixes will drift; this is already visible in RPC/REST overlap.
- **Adopt a second SQLite/embedded data model.** It forks SQL, locking,
  vector search, and claim semantics, and every durability fix would need two
  implementations. PostgreSQL stays; the local profile provisions it for the
  user instead.
- **Embed OpenCode as a plugin or merge its UI directly.** The state and
  permission models do not match; adapters would outnumber the shared code.
- **Let policy rules authorize execution.** A matching `allow` is intent, not
  proof that the exact action is still the one a human reviewed.
- **Run third-party plugins in-process with host authority.** It makes the
  plugin ecosystem a supply-chain bypass.
