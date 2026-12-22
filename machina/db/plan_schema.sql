-- Plan graph: durable index and execution state for OpenSpec changes.
-- The markdown change folder remains the authoring format; these rows give the
-- harness stable task IDs, review/approval state, and worker links.
-- Additive only; applied by initialize_runtime_schema on existing databases.

CREATE TABLE IF NOT EXISTS plan_changes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_root TEXT NOT NULL,
    change_id TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'approved', 'active', 'done', 'archived')),
    created_by TEXT NOT NULL DEFAULT '',
    session_id UUID,
    approved_at TIMESTAMPTZ,
    archived_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (workspace_root, change_id)
);
CREATE INDEX IF NOT EXISTS idx_plan_changes_workspace_status
    ON plan_changes(workspace_root, status, updated_at DESC);
ALTER TABLE plan_changes ADD COLUMN IF NOT EXISTS session_id UUID;
CREATE INDEX IF NOT EXISTS idx_plan_changes_session_status
    ON plan_changes(session_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS plan_tasks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    change_id UUID NOT NULL REFERENCES plan_changes(id) ON DELETE CASCADE,
    task_key TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    acceptance JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'review', 'done', 'blocked', 'cancelled')),
    position INT NOT NULL DEFAULT 0,
    -- Kept as a plain UUID rather than a second circular FK: the goal row
    -- references the task and the task references the goal's id.
    goal_id UUID,
    evidence TEXT NOT NULL DEFAULT '',
    depends_on JSONB NOT NULL DEFAULT '[]'::jsonb,
    agent TEXT NOT NULL DEFAULT 'harness',
    verify_command TEXT NOT NULL DEFAULT '',
    issue_url TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (change_id, task_key)
);
CREATE INDEX IF NOT EXISTS idx_plan_tasks_change_position
    ON plan_tasks(change_id, position);
ALTER TABLE plan_tasks ADD COLUMN IF NOT EXISTS goal_id UUID;
CREATE INDEX IF NOT EXISTS idx_plan_tasks_goal
    ON plan_tasks(goal_id) WHERE goal_id IS NOT NULL;

ALTER TABLE plan_tasks ADD COLUMN IF NOT EXISTS depends_on JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE plan_tasks ADD COLUMN IF NOT EXISTS agent TEXT NOT NULL DEFAULT 'harness';
ALTER TABLE plan_tasks ADD COLUMN IF NOT EXISTS verify_command TEXT NOT NULL DEFAULT '';
ALTER TABLE plan_tasks ADD COLUMN IF NOT EXISTS issue_url TEXT NOT NULL DEFAULT '';
ALTER TABLE plan_changes ADD COLUMN IF NOT EXISTS pr_url TEXT NOT NULL DEFAULT '';

DO $$ BEGIN
    IF to_regclass('resident_goals') IS NOT NULL THEN
        ALTER TABLE resident_goals
            ADD COLUMN IF NOT EXISTS plan_task_id UUID
            REFERENCES plan_tasks(id) ON DELETE SET NULL;
        ALTER TABLE resident_goals
            ADD COLUMN IF NOT EXISTS worker_agent TEXT NOT NULL DEFAULT '';
        CREATE INDEX IF NOT EXISTS idx_resident_goals_plan_task
            ON resident_goals(plan_task_id) WHERE plan_task_id IS NOT NULL;
    END IF;
END $$;
