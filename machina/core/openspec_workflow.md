# Spec-driven work

## Plan

Use this workflow for behavior changes that need a spec or several tasks. Direct fixes can stay in the normal edit-and-test flow. Reuse the relevant active change or start `openspec/changes/<id>/`. Put the motivation and scope in `proposal.md`, implementation decisions in `design.md`, and behavior changes in `specs/<capability>/spec.md`. Use ADDED, MODIFIED, REMOVED, or RENAMED Requirements sections and observable scenarios. Read existing baselines in `openspec/specs/` before drafting deltas.

Use `plan_write` to create the change in one reviewed write when it is available; it writes only under `openspec/changes/<id>/`, validates the delta specs, renders `tasks.md`, and indexes the change for the Work view. Set `skip_specs: true` only when the change has no behavior delta. The plan is written as a draft; the operator approves it in Work before a task is started.

## Turn the plan into work

Draft testable vertical slices in `tasks.md` as unchecked Markdown tasks with unique, descriptive titles. Record true dependencies with `depends_on`; the harness will not start a task until its prerequisites are done. Name a task agent only when a specialist is needed, and add a verification command where one exists. Sequence wide mechanical migrations as expand, migrate, then contract. Review true blockers before publishing. Run `openspec_inspect` (load it with `tool_load` if needed) and resolve its missing artifacts and errors before publishing. For a change without a behavior delta, set `skip_specs: true` in the change's `.openspec.yaml`.

For GitHub-tracked work, confirm the target repository and publish only when authorized. Use the configured tracker and its native blockers. Each issue owns the slice, links back to the OpenSpec change, and points to the acceptance scenarios it covers. Keep the full spec in OpenSpec. Preserve the issued task's marker in its issue body. Before creating an issue, check the approved repository for an existing issue with that marker. If publishing times out, find and reuse the issue before retrying. Replace each task checkbox with a plain bullet link as soon as the issue exists:

`- [Add restart coverage](https://github.com/OWNER/REPO/issues/123)`

GitHub is authoritative for the linked task's state, ownership, and blockers. Local checkboxes are for work that stays local and for unpublished drafts. A linked issue needs no second checkbox.

Use the inspection tool's next offsets to review larger task lists. Start at the first page again after editing or linking tasks because the offsets reflect the current file.

## Implement and finish

Work on tasks whose blockers are closed. Read the linked change and acceptance scenarios before editing. Verify each slice, run the task's verification command when present, and record its outcome on its issue when authorized. A task cannot be marked done without evidence. Re-read issue state when resuming. Keep local-only tasks in the same change and check them off after verification. Archive the change only after all local tasks and linked issues are complete and the integrated behavior is verified. Apply its deltas to the baseline specs as part of archiving. Leave an existing issue-based spec in place until its requirements have been explicitly migrated. Publication of issues or a draft PR is a separate confirmed Work action.

In the terminal, `/plan` starts a guided interview and writes the change in the current chat. Reply in plain language to revise it; `/plan approve` accepts the draft. `/plan start` puts the next ready task prompt in your composer. Send it in the workspace session to start the turn.

When delegating a slice, include its change path, issue link, and acceptance scenarios. Use `peer_message` to see running siblings' assignments and share relevant findings. Ask the parent through `ask_parent` only for a blocking decision. Record decisions that affect the change in OpenSpec and put verification evidence on the issue or in the parent result.
