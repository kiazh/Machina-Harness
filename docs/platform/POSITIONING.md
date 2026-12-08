# Positioning notes

Maintainer-facing copy grounded in the current checkout. This is not a
roadmap, and a designed seam is not a shipped feature. Numbers appear only
where the repository contains a method and a result; everything else is marked
as unproven.

## Who this is for

Developers running agent work that is long, headless, reviewed, or parallel:

- turns that must survive a crash, restart, or unloaded session;
- approvals that must bind to the exact command, arguments, and file revision;
- context that outgrows one provider window;
- more than one worker on the same parent task.

It is not the right first harness for someone who wants a single binary with no
database and a broad plugin marketplace.

## The three outliers

### 1. A turn is an owned operation

Sessions, context chunks, memory, approvals, usage, goals, and retained
artifacts are PostgreSQL rows. A turn holds a fenced claim in
`sessions.claim_owner / claim_kind / claim_expires_at`; renewal is separate
from the request path. A crash leaves committed state and an expiring claim
that another turn can safely take over, not a lost chat.

Evidence: `machina/core/turn_lifecycle.py`, `machina/core/turns.py`,
`machina/core/context.py`, `machina/db/schema.sql`.

### 2. Approval is an execution claim, not a tool-name rule

The broker resolves ordered policy rules first, but the rule only decides
intent. A digest binds the operation, mode, capabilities, targets, arguments or
shell payload, working directory, network declarations, content digest,
workspace identity, and the applicable file base revision. A separate
one-time claim authorizes exactly one execution and is revalidated against the
live proposal. A changed file revision needs fresh review.

Evidence: `machina/permissions/broker.py`, `machina/permissions/store.py`,
`machina/permissions/policy.py`.

### 3. Context is projected, not just summarized

Before each provider call, the request gate fits messages and tool definitions
to the effective window, protects required material, and discloses omissions.
Older turns can be folded or archived without losing recall: scoped retrieval
searches folded and archived rows and can return the original excerpt. If the
protected material cannot fit, the request is refused rather than silently
truncated. Oversized eligible tool output is retained exactly before a reduced
view is published.

Evidence: `machina/core/request_gate.py`, `machina/core/projection.py`,
`machina/core/context.py`, `machina/core/artifacts.py`.

## Why switch wedge

1. **Status quo pain.** Most harnesses persist the transcript, not the exact
   reviewed action. Kill the process during an approval, unload the session, or
   let the file change after review, and the pending decision no longer
   describes what will run.
2. **Outlier mechanism.** Machina makes the turn a fenced claim, the approval a
   digest-bound one-time execution claim, and the context a bounded projection
   over durable rows. The terminal, CLI chat, HTTP streaming, and ACP surfaces
   share the same lifecycle.
3. **60-second payoff.** Run `brew install kiazh/machina/machina` (or the curl
   installer). Setup asks for the database mode, provider/model/auth, and
   optional MCP connectors, provisions PostgreSQL, verifies the schema, and
   launches the workbench. `machina doctor` checks the result.

## Launch hooks

1. **Contrarian / pain.** Most agent harnesses persist the chat, not the turn.
   When the process dies mid-approval, the transcript survives but the exact
   reviewed action does not.
2. **Architecture / config.** Machina puts PostgreSQL under the agent loop.
   Sessions, context, approvals, usage, and artifacts are rows; every model call
   gets a bounded projection; every turn is fenced by an owner token.
3. **Use case.** Built for the headless run you have to resume: crash the
   process, unload the session, or change the file after approval, and the next
   turn knows what was reviewed, what changed, and what still needs a fresh
   decision.

## Claims to avoid

- **"Better than OpenCode overall."** Not proven. The current
  [head-to-head](HEAD_TO_HEAD.md) measures first-request input size
  (4,226 vs 6,361 tokens on one fixed task), not model task success or total
  cost. The [scripted suite](HEAD_TO_HEAD_SUITE.md) checks only that both
  harnesses execute and carry forward the expected tool calls.
- **"Cheaper" or "faster" without the benchmark scope.** The measured result is
  one fixed task with a mock provider and a shared tokenizer proxy.
- **"Sandboxed plugins."** Plugins run out of process with a manifest
  capability envelope and a scrubbed environment. They are not an OS sandbox
  and still run as the user.
- **"Broad plugin ecosystem."** The ecosystem is small; isolation is the
  priority.
- **"Works everywhere."** Native Linux package-manager paths still need a
  fresh-host acceptance run.
- **"Native provider compaction."** Machina has deterministic
  archive/projection and optional summaries, not provider-native continuation.
- **"Autonomous OpenSpec runner."** The plan layer is reviewed and
  confirmation-bound.
