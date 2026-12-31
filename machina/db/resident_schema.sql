-- Maki: profile, core memory, autonomy grants, audit, goals.
-- Additive only; applied by initialize_runtime_schema on existing databases.

-- A worker grant and its Talk delivery use the existing delegation row.
-- A NULL due time means the outcome has no outstanding Talk report.
ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS resident_report_due TIMESTAMPTZ;
ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS resident_report_turn_id TEXT;
ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS resident_report_attempts SMALLINT NOT NULL DEFAULT 0;
ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS resident_work_hidden_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_agent_messages_resident_report
    ON agent_messages(session_id, resident_report_due, id) WHERE resident_report_due IS NOT NULL;

CREATE TABLE IF NOT EXISTS resident_profile (
    profile_key TEXT PRIMARY KEY DEFAULT 'default',
    session_id UUID REFERENCES sessions(id) ON DELETE SET NULL,
    name TEXT NOT NULL DEFAULT 'Maki',
    persona TEXT NOT NULL DEFAULT '',
    autonomy_mode TEXT NOT NULL DEFAULT 'auto-safe'
        CHECK (autonomy_mode IN ('ask', 'auto-safe', 'full')),
    shared_memory BOOLEAN NOT NULL DEFAULT TRUE,
    paused BOOLEAN NOT NULL DEFAULT FALSE,
    heartbeat_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE resident_profile ADD COLUMN IF NOT EXISTS heartbeat_enabled BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS resident_prompt_receipts (
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    client_request_id UUID NOT NULL,
    digest TEXT NOT NULL,
    turn_id TEXT NOT NULL,
    accepted_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (session_id, client_request_id)
);
CREATE INDEX IF NOT EXISTS idx_resident_prompt_receipts_age
    ON resident_prompt_receipts(session_id, accepted_at);

CREATE TABLE IF NOT EXISTS resident_core_memory (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'fact',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 1.0
        CHECK (confidence >= 0 AND confidence <= 1),
    source TEXT NOT NULL DEFAULT 'user',
    pinned BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Web-learned notes Maki writes when it does not know something. Kept apart
-- from operator core memory and from growth notes so "learn everything" has
-- its own bounded, inspectable, source-attributed store.
CREATE TABLE IF NOT EXISTS resident_learnings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    topic_key TEXT NOT NULL UNIQUE,
    question TEXT NOT NULL,
    summary TEXT NOT NULL,
    steps JSONB NOT NULL DEFAULT '[]'::jsonb,
    caveats JSONB NOT NULL DEFAULT '[]'::jsonb,
    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.6
        CHECK (confidence >= 0 AND confidence <= 1),
    origin TEXT NOT NULL DEFAULT 'web',
    search_query TEXT NOT NULL DEFAULT '',
    times_used INT NOT NULL DEFAULT 0 CHECK (times_used >= 0),
    last_used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    fresh_until TIMESTAMPTZ NOT NULL DEFAULT now() + interval '30 days'
);
CREATE INDEX IF NOT EXISTS idx_resident_learnings_recent
    ON resident_learnings ((COALESCE(last_used_at, updated_at)) DESC, updated_at DESC);

CREATE TABLE IF NOT EXISTS resident_grants (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scope JSONB NOT NULL DEFAULT '{}'::jsonb,
    max_actions INT CHECK (max_actions IS NULL OR max_actions >= 0),
    actions_used INT NOT NULL DEFAULT 0 CHECK (actions_used >= 0),
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    created_by TEXT NOT NULL DEFAULT 'user',
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resident_grants_active
    ON resident_grants(expires_at) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS resident_actions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    action TEXT NOT NULL,
    grant_id UUID REFERENCES resident_grants(id) ON DELETE SET NULL,
    session_id UUID,
    approval_id TEXT,
    target TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL DEFAULT '',
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resident_actions_created
    ON resident_actions(created_at DESC);

CREATE TABLE IF NOT EXISTS resident_goals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'done', 'cancelled')),
    budget JSONB NOT NULL DEFAULT '{}'::jsonb,
    heartbeat_requested BOOLEAN NOT NULL DEFAULT FALSE,
    heartbeat_dispatched_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE resident_goals ADD COLUMN IF NOT EXISTS heartbeat_requested BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE resident_goals ADD COLUMN IF NOT EXISTS heartbeat_dispatched_at TIMESTAMPTZ;
ALTER TABLE resident_goals ADD COLUMN IF NOT EXISTS heartbeat_admission_deadline TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS resident_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    priority INT NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'claimed', 'done', 'failed', 'dropped')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    claimed_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_resident_events_queue
    ON resident_events(status, priority DESC, created_at);
CREATE INDEX IF NOT EXISTS idx_resident_events_frontmost
    ON resident_events(created_at DESC, id DESC) WHERE source='screen' AND kind='frontmost';
-- Recent-events listing: ORDER BY created_at DESC LIMIT $1 (store.recent_events).
CREATE INDEX IF NOT EXISTS idx_resident_events_recent
    ON resident_events(created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS resident_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    goal TEXT NOT NULL,
    plan JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'paused', 'done', 'failed', 'cancelled')),
    total INT NOT NULL DEFAULT 0,
    done INT NOT NULL DEFAULT 0,
    failed INT NOT NULL DEFAULT 0,
    grant_id UUID REFERENCES resident_grants(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS resident_batch_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id UUID NOT NULL REFERENCES resident_batches(id) ON DELETE CASCADE,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed', 'skipped')),
    attempts INT NOT NULL DEFAULT 0,
    result JSONB,
    error TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (batch_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS resident_preference_rules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    rule TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'style',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.0
        CHECK (confidence >= 0 AND confidence <= 1),
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed', 'active', 'retired')),
    version INT NOT NULL DEFAULT 1,
    approved_by TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Profile-owned personal activity survives changes to the interactive session.
CREATE TABLE IF NOT EXISTS resident_life (
    profile_key TEXT PRIMARY KEY REFERENCES resident_profile(profile_key) ON DELETE CASCADE,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    grant_id UUID REFERENCES resident_grants(id) ON DELETE SET NULL,
    interval_seconds INT NOT NULL DEFAULT 14400 CHECK (interval_seconds BETWEEN 300 AND 86400),
    daily_tokens INT NOT NULL DEFAULT 12000 CHECK (daily_tokens >= 0),
    daily_cost_micros INT NOT NULL DEFAULT 50000 CHECK (daily_cost_micros >= 0),
    storage_bytes INT NOT NULL DEFAULT 1048576 CHECK (storage_bytes >= 0),
    reason TEXT NOT NULL DEFAULT '',
    next_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS resident_life_projects (
    id UUID PRIMARY KEY,
    profile_key TEXT NOT NULL REFERENCES resident_life(profile_key) ON DELETE CASCADE,
    title TEXT NOT NULL,
    interest TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'finished', 'abandoned')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS resident_life_runs (
    id UUID PRIMARY KEY,
    profile_key TEXT NOT NULL REFERENCES resident_life(profile_key) ON DELETE CASCADE,
    project_id UUID REFERENCES resident_life_projects(id) ON DELETE SET NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'rested', 'completed', 'failed', 'interrupted')),
    budget_day DATE NOT NULL,
    reserved_tokens INT NOT NULL,
    reserved_cost_micros INT NOT NULL,
    reserved_bytes INT NOT NULL,
    artifact TEXT,
    revision TEXT,
    observation TEXT NOT NULL DEFAULT '',
    started_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_resident_life_runs_day ON resident_life_runs(profile_key, budget_day);
CREATE INDEX IF NOT EXISTS idx_resident_life_runs_recent
    ON resident_life_runs(profile_key, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_resident_life_runs_completed_project
    ON resident_life_runs(project_id, finished_at DESC) WHERE status='completed';
ALTER TABLE resident_life_runs ADD COLUMN IF NOT EXISTS may_have_dispatched BOOLEAN NOT NULL DEFAULT TRUE;
CREATE UNIQUE INDEX IF NOT EXISTS idx_resident_life_one_run
    ON resident_life_runs(profile_key) WHERE status = 'running';

ALTER TABLE resident_life ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT '';
ALTER TABLE resident_life_projects ADD COLUMN IF NOT EXISTS next_question TEXT NOT NULL DEFAULT '';
ALTER TABLE resident_life_runs ADD COLUMN IF NOT EXISTS reflection TEXT NOT NULL DEFAULT '';
ALTER TABLE resident_life_runs ADD COLUMN IF NOT EXISTS drive TEXT NOT NULL DEFAULT '';
ALTER TABLE resident_life_runs ADD COLUMN IF NOT EXISTS candidate_key TEXT NOT NULL DEFAULT '';
ALTER TABLE resident_life_runs ADD COLUMN IF NOT EXISTS error TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS resident_project_guidance (
    session_id UUID PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    resident_session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    grant_id UUID NOT NULL REFERENCES resident_grants(id) ON DELETE CASCADE,
    turn_owner TEXT NOT NULL,
    receipt UUID NOT NULL DEFAULT gen_random_uuid(),
    guidance TEXT NOT NULL CHECK (length(guidance) BETWEEN 1 AND 20000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS resident_project_handoffs (
    project_session_id UUID PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    resident_session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    grant_id UUID NOT NULL UNIQUE REFERENCES resident_grants(id) ON DELETE CASCADE,
    goal TEXT NOT NULL CHECK (length(goal) BETWEEN 1 AND 2000),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'waiting', 'completed')),
    summary TEXT NOT NULL DEFAULT '',
    checks INTEGER NOT NULL DEFAULT 0,
    next_check_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resident_project_handoffs_due
    ON resident_project_handoffs(resident_session_id, next_check_at) WHERE status = 'active';

-- One-shot relay from a live worker to the authenticated native client.
CREATE TABLE IF NOT EXISTS resident_desktop_actions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    approval_id TEXT NOT NULL UNIQUE REFERENCES permission_approvals(request_id) ON DELETE CASCADE,
    worker_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn_owner TEXT NOT NULL,
    bundle TEXT NOT NULL,
    label TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp() + interval '40 seconds',
    claim_token UUID,
    outcome TEXT CHECK (outcome IN ('pressed', 'changed', 'permission', 'unknown', 'cancelled'))
);
CREATE INDEX IF NOT EXISTS idx_resident_desktop_pending
    ON resident_desktop_actions(expires_at) WHERE claim_token IS NULL AND outcome IS NULL;

ALTER TABLE resident_desktop_actions ADD COLUMN IF NOT EXISTS steps JSONB;
ALTER TABLE resident_desktop_actions ADD COLUMN IF NOT EXISTS steps_done INTEGER;
ALTER TABLE resident_desktop_actions ADD COLUMN IF NOT EXISTS observation TEXT;
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'resident_desktop_actions_outcome_check'
          AND conrelid = 'resident_desktop_actions'::regclass
          AND pg_get_constraintdef(oid) = 'CHECK ((outcome = ANY (ARRAY[''pressed''::text, ''changed''::text, ''permission''::text, ''screen-permission''::text, ''unknown''::text, ''cancelled''::text])))'
    ) THEN
        ALTER TABLE resident_desktop_actions DROP CONSTRAINT IF EXISTS resident_desktop_actions_outcome_check;
        ALTER TABLE resident_desktop_actions ADD CONSTRAINT resident_desktop_actions_outcome_check
            CHECK (outcome IN ('pressed', 'changed', 'permission', 'screen-permission', 'unknown', 'cancelled'));
    END IF;
END $$;
ALTER TABLE resident_goals ADD COLUMN IF NOT EXISTS heartbeat_worker_id UUID;
-- The worker session is intentionally ephemeral: the durable record of the
-- delegation is the agent_messages row. Keeping a session FK here made
-- Postgres null the goal's worker id when the orchestrator deleted the child,
-- so Work/history lost the worker it had just run. The id is an audit
-- reference, not a live FK; list_goals treats a missing session as interrupted.
ALTER TABLE resident_goals DROP CONSTRAINT IF EXISTS resident_goals_heartbeat_worker_id_fkey;
-- A missing resume target must still be distinguishable from a never-started goal.
ALTER TABLE resident_goals ADD COLUMN IF NOT EXISTS heartbeat_resume_worker_id UUID;

-- Durable self-model for independent personal activity. Sections stay small
-- JSON so the whole model is inspectable without joining many tables.
-- Identity and traits are operator-owned; cycles update the remaining sections
-- through bounded deltas with recorded evidence.
CREATE TABLE IF NOT EXISTS resident_self_model (
    profile_key TEXT PRIMARY KEY REFERENCES resident_profile(profile_key) ON DELETE CASCADE,
    identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    traits JSONB NOT NULL DEFAULT '{}'::jsonb,
    interests JSONB NOT NULL DEFAULT '[]'::jsonb,
    opinions JSONB NOT NULL DEFAULT '[]'::jsonb,
    intentions JSONB NOT NULL DEFAULT '[]'::jsonb,
    questions JSONB NOT NULL DEFAULT '[]'::jsonb,
    patterns JSONB NOT NULL DEFAULT '[]'::jsonb,
    reflection JSONB NOT NULL DEFAULT '{}'::jsonb,
    voice TEXT NOT NULL DEFAULT '',
    version INT NOT NULL DEFAULT 1 CHECK (version > 0),
    provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Append-only provenance for every self-model write. Kept separate so the
-- current model stays small and the history remains auditable.
ALTER TABLE resident_self_model ADD COLUMN IF NOT EXISTS voice TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS resident_self_updates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    profile_key TEXT NOT NULL REFERENCES resident_profile(profile_key) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    delta JSONB NOT NULL DEFAULT '{}'::jsonb,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    model_version INT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resident_self_updates_recent
    ON resident_self_updates(profile_key, created_at DESC);

-- Durable temporal presence. This records only what the heartbeat observed:
-- when it was last awake, when it was suspended, and how many scheduled
-- checks could not run. It never implies personal activity during a gap.
CREATE TABLE IF NOT EXISTS resident_presence (
    profile_key TEXT PRIMARY KEY REFERENCES resident_profile(profile_key) ON DELETE CASCADE,
    boot_id UUID NOT NULL DEFAULT gen_random_uuid(),
    epoch INT NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    interval_seconds INT NOT NULL DEFAULT 300
        CHECK (interval_seconds BETWEEN 5 AND 3600),
    last_tick_at TIMESTAMPTZ,
    last_awake_at TIMESTAMPTZ,
    suspended_at TIMESTAMPTZ,
    resumed_at TIMESTAMPTZ,
    missed_cycles INT NOT NULL DEFAULT 0 CHECK (missed_cycles >= 0),
    missed_cycles_total INT NOT NULL DEFAULT 0 CHECK (missed_cycles_total >= 0),
    last_reflection_at TIMESTAMPTZ,
    last_initiative_at TIMESTAMPTZ,
    suspend_reason TEXT NOT NULL DEFAULT '',
    awake BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS boot_id UUID NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS epoch INT NOT NULL DEFAULT 0;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS interval_seconds INT NOT NULL DEFAULT 300;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS last_tick_at TIMESTAMPTZ;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS last_awake_at TIMESTAMPTZ;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS suspended_at TIMESTAMPTZ;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS resumed_at TIMESTAMPTZ;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS missed_cycles INT NOT NULL DEFAULT 0;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS missed_cycles_total INT NOT NULL DEFAULT 0;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS last_reflection_at TIMESTAMPTZ;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS last_initiative_at TIMESTAMPTZ;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS suspend_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS awake BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE resident_presence ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
