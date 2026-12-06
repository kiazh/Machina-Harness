## ADDED Requirements

### Requirement: Durable memory corrections

The harness SHALL preserve authoritative corrections and their provenance within the original authorization scope.

#### Scenario: Current and historical values remain distinct

- **GIVEN** a stored single-valued fact and a verified correction in a later session
- **WHEN** the harness assembles current context
- **THEN** it selects the corrected value even if retrieval initially finds the old fact
- **AND** a historical query can select the old value with its provenance

#### Scenario: Ambiguous or unavailable correction

- **GIVEN** conflicting assertions with ambiguous chronology, or a correction that is inaccessible to the caller
- **WHEN** memory is assembled
- **THEN** it exposes only authorized evidence and does not silently promote an ambiguous assertion
