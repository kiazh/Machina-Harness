# Architecture overview

This is the short architecture tour. Exact contracts, tables, failure
semantics, and source references are in the [Technical README](TECHNICAL.md).

## One turn

`TurnLifecycle` claims the session, renews ownership, attaches the agent, and
runs `TurnEngine`. Context is prepared and persisted before the first provider
call. The agent loop fits each request, executes tools through the broker, and
settles context, usage, and artifacts before releasing the matching claim.

```mermaid
flowchart LR
  C[Transport] --> L[TurnLifecycle claim/renew]
  L --> E[TurnEngine]
  E --> G[Request gate]
  G --> M[Model provider]
  M --> T[Tool batch + broker]
  T --> E
  E --> DB[(PostgreSQL: context, approvals, usage, artifacts)]
```

Claims live in `sessions.claim_owner / claim_kind / claim_expires_at`. Release
matches the owner token, so a stale worker cannot clear a successor's claim.
Approval waits do not hold a database transaction; headless turns can pause on
a durable approval and resume the exact reviewed action with a fresh claim.

## Durable data model

| Group | Representative tables | Purpose |
| --- | --- | --- |
| Sessions and context | `sessions`, `context_chunks`, `context_archive` | Business state, claims, live and archived context |
| Memory and learning | `memories`, `memory_edges`, `memory_provenance`, `learning_reviews` | Provenance, corrections, persona facts, review graph |
| Authority | `permission_grants`, `permission_approvals`, `agent_messages` | Grants, one-shot approvals, delegation ledger |
| Work and evidence | `tool_artifacts`, `llm_usage`, `audit_events`, `jobs`, `plan_changes` | Exact retained output, usage, audit, scheduled work, plans |
| Delegation | `delegation_peer_messages`, `delegation_team_events` | Peer mailbox and append-only team mesh |

`machina init` applies additive, transactional schema migrations. There are no
destructive reverse migrations; rollback is backup restore.

## Context and projection

History is stored as typed chunks and archived chunks. Before every provider
call, the request gate fits messages and tool schemas to the effective window,
protects required material, and discloses omissions. Continuity folding can
leave older turns outside the active window; scoped retrieval searches them and
returns the original excerpt. Oversized tool output is retained exactly before
a reduced view is published.

## Authority

A model's tool calls are planned and validated as one batch, started in request
order, and executed with bounded concurrency. The broker evaluates the canonical
action and its declared effects before execution. Review-required actions
produce durable approvals; interactive drivers wait, headless drivers pause and
resume. Approval digests bind to the reviewed revision.

## Delegation and agents

Delegated workers get their own session, turn claim, and usage ledger. The
parent keeps `agent_messages`, team events, and per-child token counts. Auto
routing is deterministic and token-free: task families plus curated specialist
triggers score the built-in roster, with core roles winning ties. See
[AGENT_ROUTING.md](AGENT_ROUTING.md).

## Providers and routing

Multi-model routing ranks planner/supervisor/worker roles by credentials,
capability, cost, and quota. Single Model keeps one route; Multi Auto keeps the
session model as the anchor and picks per role. `/route` explains a route
without a model call. Prompt caching is on for capability-verified profiles;
unknown providers remain unmarked. Usage records provider tokens, cache
categories, estimated/unknown calls, and accepted completions separately.

## Workbench

A new workspace opens chat-only. Opening a file reveals the split editor;
`/workspace chat|split|editor` switches modes explicitly. The terminal UI
includes an editor, language servers, Problems, Quick Open, selection
attachment, per-prompt diffs, review findings, and live
session/agent/shell/tool status. A visible pane grants no edit, command, or file
permission; unsaved content is shared only through `/attach`.

## Diagrams

The diagrams in this file are the canonical architecture diagrams. Link to the
sections above from the README; do not duplicate the technical prose there.
