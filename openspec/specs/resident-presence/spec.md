# resident-presence

## Requirements
### Requirement: Durable temporal presence

The resident SHALL keep a durable presence row per profile that records the
current boot, the last healthy tick, the last known awake time, the most recent
suspension and resume, and the missed scheduled-check count.

#### Scenario: The heartbeat starts, ticks, and stops

- **WHEN** the daemon starts and completes a tick
- **THEN** presence records a new boot epoch and a current awake and tick time
- **AND** stopping records suspension without deleting the last tick

#### Scenario: The runtime restarts

- **WHEN** the daemon starts after a clean or unclean stop
- **THEN** presence opens a new boot and computes the gap from the last known
  availability
- **AND** the previous boot's timestamps remain readable in the gap

#### Scenario: The process survives a system sleep

- **WHEN** a tick observes a wall-clock gap larger than one interval plus the
  bounded work grace
- **THEN** presence records the unexpected suspension and its missed checks
- **AND** the tick still completes the normal resident steps

### Requirement: Honest offline gap and missed cycles

Presence SHALL compute the offline gap and the number of scheduled checks that
did not run without creating activity rows or changing the personal schedule.

#### Scenario: A long outage

- **WHEN** two hours elapse with a five-minute heartbeat interval
- **THEN** the gap reports the start, end, duration, and twenty-three missed
  scheduled checks
- **AND** it remains a completed gap after the next healthy tick

#### Scenario: A short restart

- **WHEN** the gap is shorter than one scheduled interval
- **THEN** no missed check is invented
- **AND** no personal cycle is replayed

### Requirement: Bounded honest prompt context

The resident prompt SHALL include at most one bounded presence line for a recent
gap and SHALL tell the model that no scheduled work ran in that gap.

#### Scenario: The prompt is assembled after a resume

- **WHEN** the last gap resumed within the context window
- **THEN** the prompt includes the gap start, end, and missed-check phrase
- **AND** the line is capped by a fixed character budget
- **AND** it explicitly says no scheduled work ran and not to describe activity from that gap

#### Scenario: The gap is old

- **WHEN** the last gap resumed more than a day ago
- **THEN** no presence line is added to the prompt

### Requirement: Resume recovers due work without fabricating it

A resume SHALL leave personal work to the existing due check and SHALL NOT
rewind `next_at`, spend budgets, consume grants, or create runs for missed
checks.

#### Scenario: Personal work was due before the outage

- **WHEN** the heartbeat resumes and `next_at` is already in the past
- **THEN** the next normal tick admits at most one personal cycle
- **AND** only that real cycle can change the schedule
- **AND** no run, memory, or self-model update is created by the presence gap

#### Scenario: Maki chose to rest

- **WHEN** the personal schedule is in a rest window during a restart
- **THEN** the restore does not shorten the rest
- **AND** the status still reports the chosen rest separately from suspension

### Requirement: Presence is visible without widening authority

`resident.status` SHALL expose the presence snapshot and SHALL keep the existing
reflection and initiative steps intact.

#### Scenario: Status is read

- **WHEN** the operator reads `resident.status`
- **THEN** `life.presence` and top-level `presence` report awake, resting,
  suspended, elapsed, gap, and missed-check state
- **AND** no grant, budget, lease, or quiet-hours setting changes

#### Scenario: Reflection and initiative run

- **WHEN** a tick records a reflection or a grounded initiative
- **THEN** presence records the corresponding timestamp after that step
- **AND** the existing reflection, delivery, and initiative calls still run in
  their existing order

