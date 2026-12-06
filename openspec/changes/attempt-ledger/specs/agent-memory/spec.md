# agent-memory

## ADDED Requirements

### Requirement: Durable attempt record
When the attempt ledger is enabled, the harness SHALL record a structured entry
for each failed tool call that is eligible for durable retention.
#### Scenario: Tool call fails deterministically
- WHEN a tool call returns a failure with a recognizable error class
- THEN the ledger stores the task signature, normalized action, outcome, short
  reason, scope, status, timestamp, and an evidence reference
- AND the full tool result remains in the transcript and artifact store

#### Scenario: Transient failure is excluded
- WHEN a failure is a transient transport error with no stable error class
- THEN no durable entry is written
- AND the failure remains visible in the transcript

### Requirement: Non-destructive evidence
The ledger SHALL reference the original transcript or artifact entry and SHALL
NOT delete, rewrite, or replace failed evidence.
#### Scenario: Operator inspects a dead end
- WHEN an entry is selected or reviewed
- THEN its evidence reference resolves to the original failed call and result

### Requirement: Deduplicated attempts
The ledger SHALL collapse repeated failures with the same agent, scope,
normalized action, and error class into one entry with an updated last seen
time and count. Task similarity may rank evidence but does not change the
identity of the failed action.
#### Scenario: The same command fails twice
- WHEN the same action fails again in the same scope with the same error class
- THEN the existing entry is updated
- AND no duplicate entry is created

### Requirement: Bounded dead-end retrieval
Before a turn that can act, the harness SHALL select at most three relevant
active entries and render them as a "do not retry" block containing the failed
action, the reason, and the precondition that would make a retry valid.
#### Scenario: Relevant dead end exists
- WHEN the current task overlaps an active entry's signature
- THEN the block contains that entry with its reason and retry precondition
- AND the block is bounded to 80 tokens

#### Scenario: Nothing relevant
- WHEN no active entry overlaps the current task
- THEN no dead-end block is injected
- AND the turn's token budget is unchanged except for ordinary context

#### Scenario: More entries than fit
- WHEN more than three entries match
- THEN the three strongest matches are shown
- AND the block discloses how many were omitted

### Requirement: Invalidation and supersession
The harness SHALL mark an entry superseded or expired when a later success
invalidates it or when its scope precondition changes, and SHALL NOT inject
superseded or expired entries.
#### Scenario: Retry succeeds
- WHEN a previously failed action succeeds in the same scope
- THEN the entry is marked superseded
- AND later turns do not show it as a dead end

#### Scenario: Precondition changes
- WHEN the workspace, dependency version, or user constraint that caused the
  failure changes
- THEN the entry no longer matches the current scope
- AND it is not injected

### Requirement: Ledger telemetry
The harness SHALL audit selected, suppressed, expired, and omitted entry counts
without logging entry content.
#### Scenario: Block injected
- WHEN a dead-end block is added to a turn
- THEN the audit record contains the counts and the token cost
- AND no memory or tool content is logged

### Requirement: Disabled by default until gated
The attempt ledger SHALL remain disabled by default until the trap-suite gate
passes, and disabling it SHALL stop both writes and injections.
#### Scenario: Flag disabled
- WHEN the ledger flag is false
- THEN failed calls are not written to the ledger
- AND no dead-end block is injected
