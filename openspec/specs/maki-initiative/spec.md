# maki-initiative

## Requirements
### Requirement: Initiative requires a meaningful, grounded reason

Maki SHALL offer a conversation starter only for a recorded discovery, finished
work, meaningful question, relevant authorized event, approval, completed
commitment, or revisit. Every candidate SHALL reference a real artifact, worker
message, approval, project, or event.

#### Scenario: A personal cycle saves verified work

- **WHEN** a completed personal run has an artifact that matches its recorded revision
- **THEN** Maki creates one `initiative` event whose summary comes from the recorded work
- **AND** the decision is `share_now` when the operator is available

#### Scenario: Maki returns to an earlier project

- **WHEN** a continuation follows the project's previous completed run by at least twenty hours
- **THEN** the grounded candidate is classified as a revisit of that project

#### Scenario: The referenced artifact is missing or changed

- **WHEN** a candidate names an artifact that is absent or no longer matches its revision
- **THEN** no initiative event is created

#### Scenario: A greeting, guilt, or engagement bait is proposed

- **WHEN** a candidate uses an unsupported kind or falls below the value threshold
- **THEN** the outcome is `stay_silent` and no event is enqueued

### Requirement: Attention gates defer without losing the item

Maki SHALL respect quiet hours, operator focus, unavailability, cooldown,
recent interruption history, and explicit dismissal. A deferred item SHALL
remain durable and become eligible after its recorded boundary.

#### Scenario: Work completes during quiet hours

- **WHEN** a meaningful candidate becomes ready during quiet hours
- **THEN** one event is stored as `defer` with a `not_before` boundary
- **AND** the event remains visible after a restart and becomes ready at that boundary

#### Scenario: The operator dismisses an item

- **WHEN** a pending initiative is dismissed
- **THEN** it is no longer pending
- **AND** the same recorded reference stays silent for the dismissal window

#### Scenario: Recent interruptions exceed the limit

- **WHEN** a meaningful candidate arrives after the maximum recent interruptions
- **THEN** it is deferred with a bounded backoff instead of interrupting again

### Requirement: Initiative is inspectable and deliverable through existing surfaces

Maki SHALL expose pending, ready, deferred, and delivered initiative items
through the existing resident status and `resident_events` surface. One ready
item SHALL be delivered as a local `resident.initiative` gateway event under the
server's quiet-hours and cooldown decision. Sharing, dismissing, or deferring an
item SHALL be a local resident action.

#### Scenario: The companion reads the status payload

- **WHEN** `resident.status` includes the life payload
- **THEN** the top-level and `life.initiative.pending` fields contain each real item with its state, reference, evidence, and boundary
- **AND** the item can be resolved as `share`, `dismiss`, or `defer`

#### Scenario: A ready item is delivered

- **WHEN** a ready item passes the server's quiet-hours and cooldown gates
- **THEN** exactly one `resident.initiative` event is emitted with the item card
- **AND** the item remains visible as delivered until the operator resolves it
- **AND** the cooldown and outstanding-card rule prevent another card in the same window

#### Scenario: The operator defers a card

- **WHEN** the operator requests `defer` with a bounded delay
- **THEN** the item returns to the queue with a new recorded boundary
- **AND** it is not delivered before that boundary

### Requirement: Heartbeat integration is bounded and quiet by default

A completed personal cycle or commitment SHALL enqueue at most one grounded
candidate. Low-value or non-completion cycles SHALL not create an event, and a
deferred event SHALL not wake Maki through the lifecycle queue.

#### Scenario: A commitment worker completes

- **WHEN** a commitment worker returns a complete result with a recorded response
- **THEN** one commitment candidate is offered through the initiative policy

#### Scenario: A rest cycle finishes

- **WHEN** a personal cycle rests or abandons its project
- **THEN** no initiative event is created

