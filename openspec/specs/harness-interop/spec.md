# harness-interop

## Requirements
### Requirement: Stop a background Harness run from Activity

The terminal SHALL let the operator stop a running external Harness job from its Activity row and inspect the conversation afterward.

#### Scenario: Stop the selected run

- **WHEN** the operator selects Stop run on a running Harness job
- **THEN** the gateway asks that job's process group to stop and waits for teardown
- **AND** Activity shows the observed final state and keeps the conversation accessible

#### Scenario: A request targets a run owned by another session

- **WHEN** a stop request specifies an owner session that does not match the run
- **THEN** the gateway rejects that request without affecting the run

