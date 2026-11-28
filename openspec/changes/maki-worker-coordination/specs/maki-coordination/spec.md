## ADDED Requirements

### Requirement: Maki coordinates delegated work
The resident session SHALL coordinate worker sessions for requested work.
Regular Harness sessions SHALL retain their existing execution behavior.

#### Scenario: Independent work
- **WHEN** Maki receives independent tasks
- **THEN** it can give the tasks to separate workers and respond before they finish
- **AND** their status and results are visible in the notch

#### Scenario: A worker executes a delegated coding task
- **WHEN** Maki delegates a local coding task while using the Harness's active model
- **THEN** the worker uses that same model and provider
- **AND** it can use its own tools within the session's actual permission mode and inherited caps

#### Scenario: Another message arrives
- **WHEN** a user sends another message while Maki is responding
- **THEN** the notch queues that message for the next coordinator turn
