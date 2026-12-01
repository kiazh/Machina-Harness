# Design

## State

`plan_changes` stores the workspace, change ID, title, summary, status, and review timestamps. `plan_tasks` stores a stable title hash, ordering, acceptance names, status, evidence, and the goal ID that executes it. `resident_goals.plan_task_id` points back to the task.

## Authority

The markdown folder is canonical for prose. The database is the live index and execution state. `plan_write` writes only inside one change folder with the ordinary `fs.write` approval. A draft cannot start a task until approved. Archiving requires every task to be closed and applies the delta before moving the folder.

## Fast path

Small fixes do not need a plan. The planner is delegated only for behavior changes, ambiguous requirements, or multi-task work.
