# connector-actions

## Requirements
### Requirement: A tracked connector action dispatches once

A connector call carrying an action receipt key SHALL reserve its dispatch durably within the owning session family.

#### Scenario: An application submission response is lost

- **WHEN** the connector receives the application and the response times out
- **THEN** the receipt records an uncertain outcome
- **AND** retrying the same receipt key does not send another application

### Requirement: A standing connector grant has an exact target

A resident connector grant that includes workers SHALL name an owning session and an exact connector action target. A connector target SHALL change when the connector configuration or authorized account changes.

#### Scenario: Maki authorizes a new mail worker

- **WHEN** a new worker owned by the authorized resident requests the exact connector action
- **THEN** the broker can authorize it against the existing grant and charge its budget without a repeated prompt
- **AND** the grant cannot authorize the same action for an unrelated worker or a reconfigured account

