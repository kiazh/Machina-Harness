## Decision

Use resident grants scoped to an exact session for inspection and steering. Reuse the owning turn and its steering boundaries. Store one pending resident message per project, tied to the active turn's ownership token. Deliver it after ordinary operator steering and recheck the grant at delivery. Persist the message and retire its receipt in the same transaction. Use the existing gateway submit path to start the next turn in an idle session.

Keep delegated decisions in the existing permission store. Reserve the grant's action and record the audit entry in the same transaction as the exact approval decision.
