# README rewrite plan

Do this after the audit/fix/verification waves, using the verified architecture
and commands, not aspirational claims.

## Primary `README.md` — public, visual, short

Audience: technical people who are curious but will not read a long spec.
Goal: explain why Machina is different in a few minutes, with diagrams doing
most of the work.

1. **Top:** one-sentence pitch, screenshot/hero, badges if useful.
2. **Quick start at the very top:** verified macOS/Linux `curl` installer and
   Windows `irm` command, first-run Setup, launch command, `machina doctor`.
   No setup essay before the install commands.
3. **Why this exists / why use it:** a short comparison against chat wrappers
   and stateless coding agents. State the durable-state thesis plainly:
   PostgreSQL keeps the conversation, context, memory, work, and approvals;
   the model only sees a bounded projection, so nothing is lost but not
   everything is loaded at once.
4. **What makes it different:** uploaded-intelligence resident; persistent
   projects/artifacts/memories; bounded context projection; skill delegation;
   agents that can talk to each other; OpenSpec; bundled specialist agents;
   reviewed tool authority; local-first/self-hosted. Only claim features that
   exist in this checkout (verify CodeRabbit/OpenSpec/peer messaging first).
5. **Architecture in pictures:** split diagrams, each explained in two or three
   sentences:
   - one turn: prompt → request gate → provider → tool batch → approval →
     durable record → terminal;
   - durable context and bounded projection;
   - memory and artifacts;
   - tools, permissions, and approval digests;
   - delegation and peer agents;
   - the resident/autonomy loop;
   - remote/mobile and the notch;
   - deployment/runtime topology.
   Then **one holistic diagram** showing how the pieces connect.
6. **What it feels like:** Now/Talk/His world/Work and the notch, with a few
   real screenshots, not a feature dump.
7. **Safety and limits:** local-first, scoped authority, approvals for
   irreversible external effects, no hosted SLA, no fake autonomy claims.
8. **Go deeper:** link to the technical README and docs.

Rules: short paragraphs, tables, Mermaid diagrams, no giant text walls, no
unverified feature claims, no invented benchmarks. Every install command and
feature must be checked against the current source.

## Secondary technical README — e.g. `docs/TECHNICAL.md`

Audience: engineers evaluating or extending the harness. Deep, precise, but
still navigable with diagrams and tables.

- Architecture and data model (PostgreSQL tables, turn ownership/leases,
  event log, approvals, usage ledger, memory).
- Turn lifecycle and request gate; bounded projection/compaction.
- Tool broker, schemas, execution, timeouts, cancellation, artifacts.
- Authority model: modes, grants, digests, scopes, worker inheritance.
- Resident/self-model, motivation, life cycle, reflection, persistence.
- Delegation and peer messaging; OpenSpec workflow.
- Gateway/API/SSE, remote/mobile pairing/scopes/reconnect.
- Notch client, stable signing/TCC, remote deployment.
- Providers/routing, extensibility, skills/agents.
- Testing, CI, security model, performance, known limits.
- Contribution and operational runbooks.

Every claim linked to code or a doc; state known limitations honestly.
