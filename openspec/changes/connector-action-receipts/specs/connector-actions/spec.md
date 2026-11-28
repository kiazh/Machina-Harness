## ADDED Requirements

### Requirement: A tracked connector action dispatches once

A connector call carrying an action receipt key SHALL reserve its dispatch durably within the owning session family.

#### Scenario: An application submission response is lost

- **WHEN** the connector receives the application and the response times out
- **THEN** the receipt records an uncertain outcome
- **AND** retrying the same receipt key does not send another application
