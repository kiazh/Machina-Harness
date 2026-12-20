-- Governed control plane, worktree fleet, team identity, event triggers,
-- durable detached turns, and Web Push. Additive and idempotent: applied on
-- fresh installs and by initialize_runtime_schema() on existing databases.

-- ─── Team identity ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    principal TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS teams (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    created_by UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS team_members (
    team_id UUID NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'member', 'viewer')),
    joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (team_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_team_members_user ON team_members(user_id);

CREATE TABLE IF NOT EXISTS team_invitations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id UUID NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    email TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'member', 'viewer')),
    token_hash TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    invited_by UUID REFERENCES users(id) ON DELETE SET NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ,
    accepted_by UUID REFERENCES users(id) ON DELETE SET NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_team_invitations_team ON team_invitations(team_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_team_invitations_prefix ON team_invitations(token_prefix);

-- Per-session ACL. Sessions with no rows are operator/owner-only in team mode
-- and keep historical shared access in single-operator mode.
CREATE TABLE IF NOT EXISTS session_acl (
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    subject_type TEXT NOT NULL CHECK (subject_type IN ('user', 'team')),
    subject_id UUID NOT NULL,
    access TEXT NOT NULL CHECK (access IN ('read', 'write', 'manage')),
    granted_by UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, subject_type, subject_id)
);
CREATE INDEX IF NOT EXISTS idx_session_acl_subject ON session_acl(subject_type, subject_id);

CREATE TABLE IF NOT EXISTS team_audit_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    team_id UUID,
    actor_user_id UUID,
    actor_principal TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL DEFAULT '',
    resource_id TEXT NOT NULL DEFAULT '',
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_team_audit_team ON team_audit_events(team_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_team_audit_created ON team_audit_events(created_at DESC);

ALTER TABLE sessions ADD COLUMN IF NOT EXISTS owner_user_id UUID;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS owner_team_id UUID;
ALTER TABLE client_devices ADD COLUMN IF NOT EXISTS owner_user_id UUID;
ALTER TABLE client_devices ADD COLUMN IF NOT EXISTS team_id UUID;

-- ─── Worktree-isolated delegation ───────────────────────────────────────────

CREATE TABLE IF NOT EXISTS delegation_worktrees (
    id UUID PRIMARY KEY,
    session_id UUID NOT NULL,
    parent_session_id UUID,
    plan_task_id UUID,
    label TEXT NOT NULL DEFAULT '',
    repo_root TEXT NOT NULL,
    worktree_root TEXT NOT NULL,
    worktree_path TEXT NOT NULL UNIQUE,
    branch TEXT NOT NULL,
    base_commit TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'creating'
        CHECK (status IN ('creating', 'active', 'retained', 'merged', 'removed', 'failed')),
    dirty_at_create BOOLEAN NOT NULL DEFAULT FALSE,
    submodule_count INT NOT NULL DEFAULT 0,
    changed_files JSONB NOT NULL DEFAULT '[]'::jsonb,
    diff_stat TEXT NOT NULL DEFAULT '',
    head_commit TEXT NOT NULL DEFAULT '',
    ahead_commits INT NOT NULL DEFAULT 0,
    size_bytes BIGINT NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    removed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_delegation_worktrees_repo_status
    ON delegation_worktrees(repo_root, status);
CREATE INDEX IF NOT EXISTS idx_delegation_worktrees_session
    ON delegation_worktrees(session_id);
CREATE INDEX IF NOT EXISTS idx_delegation_worktrees_parent
    ON delegation_worktrees(parent_session_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_delegation_worktrees_active_branch
    ON delegation_worktrees(repo_root, branch)
    WHERE status IN ('creating', 'active', 'retained');

CREATE TABLE IF NOT EXISTS ship_runs (
    id UUID PRIMARY KEY,
    session_id UUID,
    worktree_id UUID,
    workspace_root TEXT NOT NULL,
    repo_root TEXT NOT NULL,
    branch TEXT NOT NULL,
    base_branch TEXT NOT NULL DEFAULT '',
    base_commit TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned', 'running', 'committed', 'pushed', 'pr_opened', 'failed', 'aborted')),
    digest TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    plan JSONB NOT NULL DEFAULT '{}'::jsonb,
    result JSONB NOT NULL DEFAULT '{}'::jsonb,
    actor_principal TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_ship_runs_session ON ship_runs(session_id, created_at DESC);

-- ─── Event triggers, hooks ──────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS event_triggers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('webhook', 'github', 'mcp_push')),
    session_id UUID REFERENCES sessions(id) ON DELETE SET NULL,
    prompt_template TEXT NOT NULL DEFAULT '',
    secret_env TEXT NOT NULL,
    secret_fingerprint TEXT NOT NULL DEFAULT '',
    allowed_events TEXT[] NOT NULL DEFAULT '{}',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    require_approval BOOLEAN NOT NULL DEFAULT TRUE,
    max_payload_bytes INT NOT NULL DEFAULT 262144,
    rate_limit_per_minute INT NOT NULL DEFAULT 30,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_event_triggers_enabled ON event_triggers(enabled);

CREATE TABLE IF NOT EXISTS trigger_deliveries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    trigger_id UUID NOT NULL REFERENCES event_triggers(id) ON DELETE CASCADE,
    delivery_key TEXT NOT NULL,
    event_type TEXT NOT NULL DEFAULT '',
    body_sha256 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'received',
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    turn_id TEXT NOT NULL DEFAULT '',
    approved_by TEXT NOT NULL DEFAULT '',
    approved_at TIMESTAMPTZ,
    decided_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (trigger_id, delivery_key)
);
CREATE INDEX IF NOT EXISTS idx_trigger_deliveries_trigger_created
    ON trigger_deliveries(trigger_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_trigger_deliveries_status
    ON trigger_deliveries(status);
CREATE INDEX IF NOT EXISTS idx_trigger_deliveries_turn
    ON trigger_deliveries(turn_id) WHERE turn_id <> '';

CREATE TABLE IF NOT EXISTS trigger_dedupe (
    trigger_id UUID NOT NULL REFERENCES event_triggers(id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL,
    delivery_id UUID NOT NULL REFERENCES trigger_deliveries(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (trigger_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS idx_trigger_dedupe_delivery ON trigger_dedupe(delivery_id);

CREATE TABLE IF NOT EXISTS trigger_delivery_history (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    delivery_id UUID NOT NULL REFERENCES trigger_deliveries(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_trigger_history_delivery
    ON trigger_delivery_history(delivery_id, id);

CREATE TABLE IF NOT EXISTS lifecycle_hook_runs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hook_id TEXT NOT NULL,
    event TEXT NOT NULL,
    status TEXT NOT NULL,
    session_id UUID,
    run_id TEXT NOT NULL DEFAULT '',
    exit_code INT,
    duration_ms INT NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lifecycle_hook_runs_event
    ON lifecycle_hook_runs(event, created_at DESC);

-- ─── Durable detached turns ─────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS detached_turns (
    id TEXT PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    principal TEXT NOT NULL DEFAULT '',
    device_id UUID,
    authority JSONB NOT NULL DEFAULT '{}'::jsonb,
    text TEXT NOT NULL,
    resume JSONB,
    protocol_version INT NOT NULL DEFAULT 1,
    event_format TEXT NOT NULL DEFAULT 'native',
    idempotency_key TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted')),
    reason TEXT NOT NULL DEFAULT '',
    result JSONB NOT NULL DEFAULT '{}'::jsonb,
    claim_owner TEXT,
    claim_instance TEXT,
    claim_expires_at TIMESTAMPTZ,
    cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_detached_turns_idempotency
    ON detached_turns(session_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_detached_turns_session_status
    ON detached_turns(session_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_detached_turns_queued
    ON detached_turns(created_at) WHERE status = 'queued';

-- ─── Web Push ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS push_subscriptions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    principal TEXT NOT NULL,
    device_id UUID,
    endpoint TEXT NOT NULL,
    endpoint_hash TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_success_at TIMESTAMPTZ,
    last_failure_at TIMESTAMPTZ,
    failure_count INT NOT NULL DEFAULT 0,
    disabled_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_push_subscriptions_principal
    ON push_subscriptions(principal) WHERE disabled_at IS NULL;

CREATE TABLE IF NOT EXISTS push_notifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subscription_id UUID NOT NULL REFERENCES push_subscriptions(id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'sent', 'failed', 'expired', 'suppressed')),
    attempts INT NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    sent_at TIMESTAMPTZ,
    UNIQUE (subscription_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS idx_push_notifications_pending
    ON push_notifications(status, expires_at) WHERE status = 'pending';
