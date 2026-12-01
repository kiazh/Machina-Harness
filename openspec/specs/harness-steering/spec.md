# harness-steering

## Requirements
### Requirement: Accepted follow-ups survive a gateway interruption

The Harness SHALL save follow-ups accepted during a live turn until the operator removes them or a turn records delivery.

#### Scenario: A turn consumes its own follow-up

- **WHEN** the operator queues text during a live Harness turn
- **THEN** the next available boundary records the text and passes it to the model in order
- **AND** another turn cannot consume the same queued entry

#### Scenario: The gateway restarts with work still queued

- **WHEN** the live turn ends before it records a queued follow-up
- **THEN** the next gateway can show, edit, and remove that message from Activity
- **AND** a new turn records it only when the operator sends it or continues the queue

