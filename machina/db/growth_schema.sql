-- Persistent learned context and bounded feedback trajectories. Core identity stays separate.
CREATE TABLE IF NOT EXISTS agent_growth (
    agent_id TEXT PRIMARY KEY,
    notes JSONB NOT NULL DEFAULT '{}'::jsonb,
    policy JSONB NOT NULL,
    interactions BIGINT NOT NULL DEFAULT 0,
    feedback_count BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS growth_episodes (
    id UUID PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agent_growth(agent_id) ON DELETE CASCADE,
    session_id UUID,
    action TEXT NOT NULL CHECK (action IN ('retrieve', 'noop')),
    features JSONB NOT NULL,
    probability DOUBLE PRECISION NOT NULL CHECK (probability > 0 AND probability <= 1),
    completed BOOLEAN NOT NULL DEFAULT false,
    reward DOUBLE PRECISION CHECK (reward >= -1 AND reward <= 1),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS growth_episodes_owner_time ON growth_episodes(agent_id, created_at DESC);

-- Bounded runtime self-improvement, separate from model weights and tool authority.
CREATE TABLE IF NOT EXISTS rsi_profiles (
    agent_id TEXT PRIMARY KEY REFERENCES agent_growth(agent_id) ON DELETE CASCADE,
    revision BIGINT NOT NULL DEFAULT 0,
    stable_revision BIGINT NOT NULL DEFAULT 0,
    trial_revision BIGINT,
    metrics JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS rsi_revisions (
    agent_id TEXT NOT NULL REFERENCES agent_growth(agent_id) ON DELETE CASCADE,
    revision BIGINT NOT NULL,
    notes JSONB NOT NULL,
    policy JSONB NOT NULL,
    reason TEXT NOT NULL,
    policy_episodes JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL CHECK (status IN ('stable', 'trial', 'rolled_back', 'superseded')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (agent_id, revision)
);
CREATE TABLE IF NOT EXISTS rsi_episodes (
    id UUID PRIMARY KEY REFERENCES growth_episodes(id) ON DELETE CASCADE,
    revision BIGINT NOT NULL,
    domain TEXT NOT NULL,
    strategy TEXT NOT NULL,
    skills JSONB NOT NULL DEFAULT '[]'::jsonb,
    tools JSONB NOT NULL DEFAULT '[]'::jsonb,
    tokens BIGINT NOT NULL DEFAULT 0,
    iterations INTEGER NOT NULL DEFAULT 0,
    automatic_reward DOUBLE PRECISION CHECK (automatic_reward BETWEEN -1 AND 1),
    policy_delta JSONB NOT NULL DEFAULT '{}'::jsonb
);
ALTER TABLE rsi_revisions ADD COLUMN IF NOT EXISTS policy_episodes JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE rsi_episodes ADD COLUMN IF NOT EXISTS policy_delta JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE rsi_episodes ADD COLUMN IF NOT EXISTS policy_active BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE rsi_episodes ADD COLUMN IF NOT EXISTS workspace_key TEXT;
ALTER TABLE rsi_episodes ADD COLUMN IF NOT EXISTS economy JSONB NOT NULL DEFAULT '{}'::jsonb;

-- Human-gated self-improvement proposals. The agent writes candidates here;
-- nothing runs until a human accepts from the Activity > RSI panel. On accept a
-- proposal is scheduled (status 'scheduled'); the next launch spawns one
-- subagent per scheduled proposal to carry out the change, then marks it
-- 'applied'. Decline marks it 'declined'. Every accepted proposal records the
-- rsi_revision it produced so it can be rolled back from the Versions panel.
CREATE TABLE IF NOT EXISTS rsi_proposals (
    id UUID PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agent_growth(agent_id) ON DELETE CASCADE,
    -- What the proposal changes. 'skill'/'note'/'strategy' commit on apply;
    -- 'harness' edits run as a trial with a self-check on next launch.
    kind TEXT NOT NULL CHECK (kind IN ('skill', 'note', 'strategy', 'harness')),
    title TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    -- Structured task the apply subagent executes (target path, edit intent,
    -- proposed body/diff). Opaque to the panel beyond title/rationale/diff.
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Optional unified diff / proposed text for human review before accepting.
    diff TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'turn' CHECK (origin IN ('turn', 'autonomous')),
    source_session_id UUID,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'scheduled', 'applying', 'applied', 'declined', 'failed')),
    applied_revision BIGINT,
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ,
    applied_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS rsi_proposals_owner_status
    ON rsi_proposals(agent_id, status, created_at DESC);
