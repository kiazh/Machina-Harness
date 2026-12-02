## ADDED Requirements

### Requirement: Computer action cancellation reaches the helper

Machina SHALL bound output and stop the owned helper process group when a native or browser computer action reaches its deadline or the caller cancels it.

#### Scenario: A worker is cancelled while a helper can still perform input

- **WHEN** the worker cancels a native or browser action after its helper has spawned a child
- **THEN** the owned helper and child stop before further input can be sent through those processes
- **AND** cancellation propagates to the worker

#### Scenario: A native snapshot exceeds the output limit

- **WHEN** the helper exceeds the supported snapshot output limit
- **THEN** Machina stops the helper and returns a bounded error

### Requirement: Computer actions distinguish recovery from replay

Machina SHALL report when actions need fresh observation and SHALL preserve the existing permission scope for any follow-up.

#### Scenario: A native input reference is stale

- **WHEN** the accessibility helper rejects a reference as stale
- **THEN** Machina reports that the worker needs to observe the app again to obtain a fresh reference
- **AND** it does not replay the input or route it to another backend

#### Scenario: A native input action times out

- **WHEN** delivery times out after an input command was dispatched
- **THEN** Machina says the result could not be verified and directs the worker to observe the target before further input

#### Scenario: Two workers observe different apps

- **WHEN** two workers take accessibility snapshots concurrently
- **THEN** their input resolves references inside their own respective accessibility namespaces

#### Scenario: Two workers use the browser without naming a session

- **WHEN** workers use the browser without supplying a session name
- **THEN** each opens and operates its own browser session by default
- **AND** an approval or approval continuation binds the chosen session

### Requirement: Setup verifies browser readiness

Machina Setup SHALL report browser control as connected only when the browser bridge diagnostic confirms a live connection.

#### Scenario: The diagnostic runs while the browser bridge is disconnected

- **WHEN** the diagnostic exits successfully and reports that Chrome did not connect
- **THEN** Setup reports that browser control is unavailable
