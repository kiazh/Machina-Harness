# Plan work graph

## Why

OpenSpec was available to the harness as read-only inspection and prompt guidance. A plan could be drafted in markdown, but the harness had no durable task IDs, no review state, and no link from a planned task to the worker that executed it. Work showed resident goals, not the plan those goals came from.

## What changes

- Index active OpenSpec changes in PostgreSQL while keeping the change folder as the authoring source.
- Add `plan_write` to create a reviewed proposal, delta specs, and task list under `openspec/changes/<id>/`.
- Add a readonly planner agent that delegates spec writing to `plan_write`.
- Show plans and their tasks in Work, with draft -> approved -> active -> done states.
- Link a started task to a resident goal and update the task from worker completion.
- Archive by applying deltas to `openspec/specs/` and moving the change into `openspec/changes/archive/`.

## Scope

Behavior changes that need a spec or several tasks. Direct fixes keep the normal edit-and-test flow.
