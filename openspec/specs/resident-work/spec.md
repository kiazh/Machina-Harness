# resident-work

## Requirements
### Requirement: Resident commitments use a worker

The heartbeat SHALL dispatch an explicitly activated goal through the existing Machina worker runtime with brokered authorization and at most one admitted worker per activation.

#### Scenario: A restart interrupts dispatch before the worker is admitted

- **WHEN** a scheduled commitment is reserved and its gateway exits before linking a worker
- **THEN** another heartbeat can reserve the commitment after the admission window expires
- **AND** an expired reservation cannot start a worker
- **AND** an already admitted worker is never replayed automatically

#### Scenario: Two gateways observe the same goal

- **WHEN** two gateways try to dispatch an active goal
- **THEN** at most one worker is started for that activation
- **AND** a later heartbeat preserves a linked worker after a restart

#### Scenario: The operator pauses a commitment

- **WHEN** the operator pauses or stops a running unattended commitment
- **THEN** the heartbeat cancels the worker and keeps its recorded result or interruption

#### Scenario: The operator resumes a paused commitment

- **WHEN** the operator resumes a paused commitment with a saved worker
- **THEN** the heartbeat admits only that worker's existing session and restores its prior context
- **AND** prior effects must be verified before attempting consequential actions again
- **AND** if the saved worker is unavailable, the commitment reports the interruption without starting a replacement

#### Scenario: A scheduled commitment needs review

- **WHEN** its worker waits for an operator decision longer than the compute allowance
- **THEN** the decision remains available under the configured approval timeout
- **AND** the worker resumes within its remaining compute allowance after approval

#### Scenario: A worker needs a choice before it can continue

- **WHEN** a direct Maki worker asks a structured question during an owned turn
- **THEN** the notch can show the question and return the operator's answer to that worker
- **AND** waiting for the answer does not consume a scheduled commitment's compute allowance
- **AND** an interrupted turn stops waiting and does not generate an answer

### Requirement: Opt-in survives a gateway restart

The gateway SHALL restore resident heartbeat operation for a started and unpaused profile or for enabled and unpaused personal life.

#### Scenario: An observation arrives

- **WHEN** only a sensor or connector observation is queued
- **THEN** no commitment worker runs and the event is not recorded as completed

### Requirement: Retrying a companion message preserves its accepted turn

The resident gateway SHALL honor a stable client request ID for a specific message and attachment set.

#### Scenario: The desktop retries after a lost acknowledgment

- **WHEN** the notch resends the same request ID and content after the gateway accepted it
- **THEN** the gateway returns the same turn receipt, including after reconnecting
- **AND** it starts no second turn for that message
- **AND** using the same ID for different content is rejected

### Requirement: Revisit recorded personal work

A later personal cycle SHALL read a bounded excerpt of the previous artifact after verifying its recorded revision. Completed activity SHALL record a personal episode through Machina's memory controls.

#### Scenario: Maki records a personal episode

- **WHEN** Maki saves an artifact and records its episode
- **THEN** the project checkpoint and the episode or pending memory review commit together
- **AND** an unavailable memory index does not prevent saving the artifact

#### Scenario: An artifact changed outside Maki

- **WHEN** the personal workspace contains bytes that differ from a recorded revision
- **THEN** Maki withholds those bytes from its autonomous prompt and marks the prior artifact unavailable
- **AND** interactive conversation can describe the recorded project while marking the file unavailable

#### Scenario: The operator asks about past personal work

- **WHEN** Maki discusses a project with a completed personal activity
- **THEN** its context includes the saved activity time, interest and reflection
- **AND** later project edits do not change the date of the completed work

#### Scenario: Maki has several active interests

- **WHEN** a personal cycle selects a bounded set from more than three active projects
- **THEN** it keeps two projects ranked by engagement and recency and rotates the third among the others
- **AND** the rotation uses durable cycle history and continues after a restart

#### Scenario: Maki returns to a subject through several projects

- **WHEN** completed personal artifacts repeatedly involve the same topic
- **THEN** later cycles may consider the topic a current interest and branch into related work
- **AND** abandoned projects, failed cycles and time without meaningful work reduce or remove the interest from the current list
- **AND** the conversation can describe that interest from the same recorded evidence

#### Scenario: Maki needs more time before another cycle

- **WHEN** Maki chooses a longer pause after resting or saving work
- **THEN** the runtime saves the next eligible time within the configured schedule
- **AND** a proposed pause never makes autonomous activity more frequent

#### Scenario: A restart interrupts a reservation before inference

- **WHEN** an expired personal cycle never reached the model dispatch fence
- **THEN** its unused token, monetary and storage reservations do not block a later cycle
- **AND** a cycle that might have reached the provider keeps its conservative reservation until usage can be verified

#### Scenario: Maki saves project source

- **WHEN** a personal cycle proposes a Markdown note, small program, structured data, web page or vector drawing
- **THEN** the permission broker writes its source under a generated filename in the personal workspace
- **AND** the notch previews the verified file as text
- **AND** the next cycle can revisit the verified source and its original filename
- **AND** the personal cycle does not execute saved code

