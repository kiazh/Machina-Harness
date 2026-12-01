# resident-self

## Requirements
### Requirement: Durable bounded self-model

The resident SHALL keep a durable self-model of stable identity, traits,
interests, opinions, intentions, unresolved questions, behavioral patterns,
reflection cadence, version, and provenance, and SHALL inject only a bounded
projection into personal and conversational prompts.

#### Scenario: The conversation prompt is assembled

- **WHEN** the resident context is built for Maki's session
- **THEN** it includes a self-context block capped by a fixed byte budget
- **AND** the personal-cycle prompt also stays within its existing input bound

#### Scenario: Maki restarts

- **WHEN** the gateway restarts and reads the resident session again
- **THEN** the same self-model version, interests, and opinions are available
- **AND** no in-memory state was required to reconstruct them

### Requirement: Evidence-backed gradual change

A personal cycle SHALL record self-model changes only after a saved artifact or
a real rest, with clamped deltas and recorded evidence. Identity and traits
SHALL be operator-owned.

#### Scenario: A model proposes identity or trait changes

- **WHEN** a personal-cycle response contains identity or trait changes
- **THEN** those fields are ignored
- **AND** only whitelisted opinion, interest-branch, or intention proposals are considered

#### Scenario: A contrary opinion arrives once

- **WHEN** one response challenges an existing opinion
- **THEN** the stance is retained and the challenge is recorded
- **AND** a repeated evidence-backed challenge may change it with a bounded confidence reset

#### Scenario: Bookkeeping fails after an artifact is written

- **WHEN** the self-model update raises after the verified artifact is saved
- **THEN** the artifact and completed run still commit
- **AND** the failure is reported as a diagnostic

### Requirement: Motivation chooses work or rest

Personal cycles SHALL derive motivational dimensions from the durable self-model
and SHALL use scored candidates for choosing, continuing, reflecting, sharing,
or resting.

#### Scenario: Continuity is strong

- **WHEN** an active project has practiced engagement and continuity motivation is high
- **THEN** continue is the leading candidate and the suggested direction carries an executable action

#### Scenario: Nothing warrants doing

- **WHEN** rest motivation dominates or no executable work candidate exists
- **THEN** rest is a complete outcome
- **AND** no artifact, interest, or opinion is invented

#### Scenario: The model follows a reflection or sharing suggestion

- **WHEN** the suggested candidate is reflect or share
- **THEN** its action is start and a bounded artifact is accepted
- **AND** the reflect/share aliases also resolve to a start artifact

### Requirement: Reflection cadence and operator correction

The resident SHALL run a bounded reflection kernel when the cadence is due and
SHALL expose local operator correction for the self-model.

#### Scenario: A reflection is due

- **WHEN** completed cycles reach the cadence and recorded outcomes exist
- **THEN** the kernel writes a short summary and at most one proposed interest rule
- **AND** the rule stays proposed until the operator activates it

#### Scenario: The operator corrects an interest

- **WHEN** the operator sets, removes, or forgets an interest through the local endpoint
- **THEN** the durable model and its audit change
- **AND** status reports the new self-model version

### Requirement: No authority expansion

Self-model updates and motivation SHALL NOT create, widen, or consume authority
beyond the existing personal-cycle grant.

#### Scenario: The grant is revoked

- **WHEN** an interest or opinion would otherwise be recorded
- **THEN** no cycle runs and the self-model is unchanged
- **AND** the chosen drive is persisted only for an actually admitted run

