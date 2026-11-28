## ADDED Requirements

### Requirement: Scoped handoff

Maki SHALL inspect and direct a Harness session under an operator's session-specific grant.

#### Scenario: The operator hands over a running project

- **WHEN** an operator grants Maki access to an existing Harness session
- **THEN** Maki can inspect the existing context and steer that session through the owning gateway
- **AND** a session outside the grant remains inaccessible

#### Scenario: A different gateway owns the project turn

- **WHEN** Maki sends guidance from another gateway
- **THEN** the owning turn records it once after pending operator messages
- **AND** an expired turn or revoked grant prevents delivery

### Requirement: Atomic approval delegation

A decision under a resident grant SHALL consume one action in the same transaction that records the decision.

#### Scenario: Two decisions compete for one action

- **WHEN** two requests attempt to use the last action of the same grant
- **THEN** at most one decision resolves
- **AND** the other remains pending for the operator
