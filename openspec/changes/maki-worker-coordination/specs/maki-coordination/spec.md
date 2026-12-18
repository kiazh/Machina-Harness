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

#### Scenario: An independent worker asks for a decision
- **WHEN** a live Maki worker queues a blocking question after its inline parent channel closes
- **THEN** Maki can see the question and answer its exact mailbox entry
- **AND** the answer is available only to the worker's owning turn
- **AND** answered or expired questions stop appearing as pending
- **AND** the answer cannot grant new permissions

#### Scenario: Finish work within a connected account
- **WHEN** the operator asks Maki to complete and verify an action within a configured account
- **THEN** Maki delegates the full outcome and retains the requested account boundary for the worker
- **AND** the worker's connector operations still use the permission broker
- **AND** limiting the worker to connectors cannot expand the parent's tool authority
