## ADDED Requirements

### Requirement: Worker replies are durable until delivered

Machina SHALL retain the obligation to report a completed resident worker when recording its outcome, and settle that obligation against the exact saved Talk reply.

#### Scenario: The gateway stops before reporting a worker

- **WHEN** a direct resident worker finishes and the gateway is restarted before reporting it
- **THEN** another gateway can report the same worker outcome through the coordinator session
- **AND** it skips another report if the matching reply is already persisted

#### Scenario: Talk is busy or paused

- **WHEN** the coordinator is busy or Maki is paused
- **THEN** an owed result remains available until a later reporting opportunity

#### Scenario: Gateway instances race to deliver

- **WHEN** two gateways observe the same owed result
- **THEN** at most one coordinator turn is admitted for that attempt
- **AND** the report cannot invoke tools
