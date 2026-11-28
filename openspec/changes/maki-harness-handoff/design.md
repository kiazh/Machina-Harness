## Decision

Use resident grants scoped to an exact session for inspection and steering. Reuse the owning turn and its steering boundaries. Store one pending resident message per project, tied to the active turn's ownership token. Deliver it after ordinary operator steering and recheck the grant at delivery. Persist the message and retire its receipt in the same transaction. Use the existing gateway submit path to start the next turn in an idle session.

Keep delegated decisions in the existing permission store. Reserve the grant's action and record the audit entry in the same transaction as the exact approval decision.

Persist the project goal under the original handoff grant before dispatching Maki. A due check reserves one bounded coordinator attempt and reuses the same resident and project sessions. Only one gateway may reserve a due check. A coordinator can leave a checkpoint that keeps the handoff active, waits for the operator, or closes it. A stopped or expired grant blocks further attempts. An active project with no open approvals keeps its existing turn until it finishes.
