# Establish the edge platform contract

Machina currently exposes its domain through several transport-specific
implementations. This change establishes the canonical resources, events,
operations, deployment profiles, policy-rule pipeline, and plugin manifest that
every surface will adapt to.

## Scope

This is the foundation slice, not the full client/server migration:

- canonical contract module and validation,
- local/server capability matrix with explicit failure for unavailable
  guarantees,
- ordered policy-rule evaluator feeding the existing digest approval boundary,
- versioned plugin manifest with capability validation,
- ADR and OpenCode compatibility notes.

Existing REST/JSON-RPC/MCP/ACP adapters keep working; they are migrated in
later changes.
