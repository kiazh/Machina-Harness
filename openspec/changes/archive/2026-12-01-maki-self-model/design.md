## Decision

`resident_self_model` stores one small JSON row per resident profile: identity,
traits, interests, opinions, intentions, open questions, patterns, reflection
cadence, version, provenance, and update time. `resident_self_updates` is an
append-only audit of every write. The durable row is the source for both the
personal-cycle prompt and the conversation context; recent run history remains
the fallback only until the model has learned its first interest.

Identity and traits are operator-owned. A personal cycle may propose at most
one opinion, one interest branch, and one intention. Each accepted change is
clamped: interest strength moves by at most 0.12 per outcome, opinion confidence
by 0.06, a contrary opinion needs two consecutive evidence-backed challenges,
and a stance flip resets confidence. Every write carries a run ID, artifact
name, revision, and project ID in its audit row. Interests decay with a 14-day
half-life, fall below the active threshold at 0.05, and can be corrected or
forgotten by the operator.

Motivation is derived, not a second store. Curiosity, creativity, competence,
continuity, discovery, reflection, social initiative, and rest are computed from
traits, active projects, engagement, open questions and intentions, success
ratio, fatigue, and reflection cadence. Candidate activities are scored with
fixed affinity weights. Rest is always a candidate and wins when its score
clears the best work candidate by 0.05, or when no executable work candidate
exists. `reflect` and `share` candidates expose `action: start` (and accept
`reflect`/`share` aliases) so following a suggestion is always executable.

The chosen drive and candidate key are stored on `resident_life_runs`. A rest
drive extends the next eligible time to at least one interval or one hour,
whichever is longer, and never shortens an explicit pause or the configured
schedule. Budgets, grants, quiet hours, fencing, and cancellation are unchanged.

`machina/resident/reflection.py` is a bounded deterministic kernel. It reads
only completed/rested runs since the last reflection, writes a short summary
through `self_model.record_reflection`, and may propose one interest rule through
`rsi.propose_rule` (status `proposed`). Per-run reflection notes count as work
notes and no longer consume the periodic cadence. The daemon calls the kernel
before serving due commitments or personal cycles.

Self-model writes are bookkeeping. `life._commit` applies them in a savepoint
inside the artifact transaction, so a failure records a diagnostic and still
commits the verified artifact. No self-model path creates or widens a grant.
