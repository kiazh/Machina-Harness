# Design

## Write

Add optional subject, relation, value, and effective time to typed memory facts.
Only attempt supersession for supported single-valued relations and retain
existing compatibility for facts with no typed fields. The authenticated agent
and workspace scope stays part of the identity. The session and source chunk
identify the evidence. An extraction timestamp records ingestion and carries
no authority about when an event took effect.

Create a source-linked edge only when an authorized correction explicitly
replaces the prior value or an explicit effective time orders two authoritative
assertions of the same single-valued fact. Ambiguous identity, simultaneous
conflicting timestamps, and untrusted quoted material remain unresolved. Keep
the write transactional and idempotent under consolidation retries. Dedupe
must preserve opposite values and multiple provenance records.

## Select and assemble

Expand a selected historical fact to its visible authorized correction before
the candidate budget can cut off the new value. Resolve a current view before
digest diversity selection. For explicitly historical questions, select the
record valid at the requested time. If the time or source remains ambiguous,
show the conflict with source labels and let the answer abstain. Keep history
available for inspection and revocation. Apply authorization and quarantine to
every related row.

## Validate

Use the separate continuation replay as the first smoke test. Add held-out
updates across 50 checkpoints with both immediate and delayed follow-ups,
historical queries, conflicting timestamps, and unknown values. Reuse the
same model, judge, retrieval settings, and budgets in both arms. Record
current and historical correctness, stale answers, retrieval and prompt
tokens, and per-question evidence. Apply the gates in the research plan.
