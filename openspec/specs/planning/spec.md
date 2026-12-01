# planning

## Requirements
### Requirement: Durable plan index
The harness SHALL index active OpenSpec changes and their tasks without replacing the change folder as the authoring source.
#### Scenario: Work lists a plan
- WHEN an active change exists under openspec/changes
- THEN Work lists its title, status, and task progress
- AND the plan detail shows its ordered tasks

### Requirement: Reviewed plan write
The harness SHALL write a proposal, delta specs, and tasks only through a reviewed, change-scoped tool.
#### Scenario: Write a draft
- WHEN the planner writes a change
- THEN the files are created under openspec/changes/<id>/
- AND the change is indexed as a draft
- AND no task can start before approval

### Requirement: Task execution link
The harness SHALL link a started plan task to the resident goal that executes it.
#### Scenario: Worker completes
- WHEN a started task's worker finishes
- THEN the task moves to review
- AND the operator can mark it done with its evidence

### Requirement: Archive applies deltas
The harness SHALL apply delta specs to the baseline and archive the change only after every task is closed.
#### Scenario: Archive a completed plan
- WHEN every task is done and the operator confirms archive
- THEN each delta is applied to openspec/specs/<capability>/spec.md
- AND the change folder moves under openspec/changes/archive/

