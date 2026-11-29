# Design

## One deterministic decision point

`machina/resident/initiative.py` owns `decide(candidate, now, situation)`. A
candidate carries a kind, bounded summary, novelty, relevance, urgency, a stable
reference, and recorded evidence. The situation carries recent interruption
history, availability, focus, quiet hours, cooldown, dismissal, and the next
time the operator is available.

The weighted score plus a fixed kind weight is compared with `MIN_SCORE`.
Unsupported kinds, dismissed items, and low-value candidates are silent.
Meaningful candidates defer during quiet hours, focus, unavailability, cooldown,
or after too many recent interruptions; otherwise they share now. Urgent
approvals and questions can clear the value gate, but never a dismissal or
quiet-window gate.

## Reuse resident events

No schema change is needed. An initiative decision is a `resident_events` row:

- `source='initiative'`
- `kind` is the candidate kind
- `payload.schema='maki.initiative.v1'`
- `payload.decision` is `share_now` or `defer`
- `payload.reference` is the recorded artifact, message, or approval
- `payload.evidence` carries the exact recorded identifiers
- `payload.not_before` is the durable deferral time
- `status='queued'` while pending, `done` when shared, `dropped` when dismissed

Repeating the same reference is idempotent. A dismissal is remembered for seven
days, so the same completed item is not offered again. The pending item and its
boundary survive process restarts because they live only in PostgreSQL.

`resident_events` remains the existing notification and event substrate. The
lifecycle queue excludes deferred initiative rows, so only a genuine
`share_now` item can wake Maki.

## Grounded constructors

Public constructors read the database before creating a candidate:

- `record_personal_work` joins the completed run and project, verifies the
  artifact still matches its recorded SHA-256 revision, and derives the summary
  from recorded text. A continuation after at least twenty quiet hours is
  classified as a grounded `revisit`.
- `record_commitment` joins the completed `agent_messages` row to its owned
  worker session and goal.

A missing, changed, or invented reference produces no candidate. Free text from
the model cannot become an initiative without one of these records. The
`approval` kind remains part of the policy vocabulary, but no separate
constructor is kept because pending approvals already use the permission-card
path. This avoids a second, competing approval surface.

## Delivery

`next_ready` selects one queued `share_now` item, or a deferred item whose
boundary has passed, only when the server's quiet hours and cooldown allow it.
At most one delivered card can be outstanding: another card waits until the
operator shares, dismisses, or defers the current one.
`deliver_ready` atomically claims that item, calls a local delivery callback,
and records `payload.delivered_at`. The item stays `claimed` and remains visible
as `state="shared"` so the companion can resolve it later. A claim without
`delivered_at` is recovered after one minute; a delivered claim is never
redelivered. The callback is the gateway event writer, not a new notification
system.

## Integration points

- `life.cycle` offers one candidate after a completed personal artifact. Rest and
  abandon cycles are silent.
- `ResidentDaemon._run_commitment` offers one candidate after a successful
  worker result. Initiative failures are logged and never turn a real completion
  into a failed commitment.
- `resident.status` first delivers at most one ready item, then includes the
  top-level and `life.initiative` status payload with pending/claimed items,
  cooldown, and policy bounds.
- `resident.initiative.resolve` shares, dismisses, or defers an item from the
  local transport. Deferral replaces the boundary with a bounded new one.
- The resident context block includes pending initiative candidates as untrusted
  recorded evidence, so a deferred item can be shared later in conversation.

## Attention defaults

Quiet hours are owned server-side and default to 22:00-08:00. They are
available as `maki_quiet_hours_enabled`, `maki_quiet_start_hour`, and
`maki_quiet_end_hour`. `next_ready` re-checks the window at delivery time, so a
client cannot bypass a deferred decision by polling late. The decision function
also accepts explicit values for tests and future schedule sources.

## UI handoff

The notch remains owned by the UI agent. It should render the
`resident.initiative` card, keep the delivered item visible from
`life.initiative.pending` / the top-level status field, and call
`resident.initiative.resolve` with `share`, `dismiss`, or `defer`. It must not
run a second quiet-hours or cooldown policy: the server already decides whether
an item is ready, defers it, and emits one card per window. The card summary is
for the in-app surface; any OS notification text must stay generic. Existing
system notification consent and macOS Focus handling stay where they are. No
notch or UI files are changed by this backend slice.
