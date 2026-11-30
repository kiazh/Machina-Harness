-- Additive, idempotent runtime upgrade for delegation authority and accounting.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS parent_session_id UUID REFERENCES sessions(id) ON DELETE SET NULL;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS delegation_authority JSONB NOT NULL DEFAULT '{}';
-- Immutable ancestry survives deleting an intermediate or root session. The
-- live parent FK is only navigation; these snapshots are budget authority.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS ancestor_session_ids UUID[] NOT NULL DEFAULT '{}';
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS ancestor_agent_ids TEXT[] NOT NULL DEFAULT '{}';
CREATE INDEX IF NOT EXISTS idx_sessions_parent ON sessions(parent_session_id);

-- The child ID remains a receipt for the parent after the worker chat is deleted.
ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS child_session_id UUID;
ALTER TABLE agent_messages DROP CONSTRAINT IF EXISTS agent_messages_child_session_id_fkey;

-- Backfill existing linked delegations once. Preserve snapshots already made by
-- current code, including references to ancestors that have since been deleted.
WITH RECURSIVE ancestry AS (
    SELECT id AS child_id, parent_session_id AS parent_id, ARRAY[id] AS path,
           ARRAY[]::UUID[] AS session_ids, ARRAY[]::TEXT[] AS agent_ids
    FROM sessions WHERE parent_session_id IS NOT NULL
      AND cardinality(ancestor_session_ids) = 0
    UNION ALL
    SELECT ancestry.child_id, parent.parent_session_id, ancestry.path || parent.id,
           ancestry.session_ids || parent.id, ancestry.agent_ids || parent.agent_id
    FROM ancestry JOIN sessions parent ON parent.id = ancestry.parent_id
    WHERE NOT parent.id = ANY(ancestry.path)
), deepest AS (
    SELECT DISTINCT ON (child_id) child_id, session_ids, agent_ids
    FROM ancestry ORDER BY child_id, cardinality(session_ids) DESC
)
UPDATE sessions SET ancestor_session_ids = deepest.session_ids,
                    ancestor_agent_ids = deepest.agent_ids
FROM deepest WHERE sessions.id = deepest.child_id;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'agent_messages_status_check'
          AND conrelid = 'agent_messages'::regclass
          AND pg_get_constraintdef(oid) = 'CHECK ((status = ANY (ARRAY[''queued''::text, ''running''::text, ''pending''::text, ''complete''::text, ''error''::text, ''cancelled''::text, ''waiting_approval''::text, ''interrupted''::text])))'
    ) THEN
        ALTER TABLE agent_messages DROP CONSTRAINT IF EXISTS agent_messages_status_check;
        ALTER TABLE agent_messages ADD CONSTRAINT agent_messages_status_check
            CHECK (status IN ('queued', 'running', 'pending', 'complete', 'error', 'cancelled', 'waiting_approval', 'interrupted'));
    END IF;
END $$;

-- R4-029: a post-run ledger failure closes the delegation row with NULL
-- (= explicitly unknown) tokens instead of stranding it non-terminal.
ALTER TABLE agent_messages ALTER COLUMN tokens_used DROP NOT NULL;

-- Keep one attributed provider row; snapshot charged scopes so usage survives
-- deleting any session and totals never count a wrapper reservation twice.
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS ancestor_session_ids UUID[] NOT NULL DEFAULT '{}';
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS ancestor_agent_ids TEXT[] NOT NULL DEFAULT '{}';
CREATE INDEX IF NOT EXISTS idx_llm_usage_ancestor_sessions ON llm_usage USING GIN(ancestor_session_ids);
CREATE INDEX IF NOT EXISTS idx_llm_usage_ancestor_agents ON llm_usage USING GIN(ancestor_agent_ids);

-- Attribute historical calls when their linked session ancestry is available.
UPDATE llm_usage SET ancestor_session_ids = sessions.ancestor_session_ids,
                     ancestor_agent_ids = sessions.ancestor_agent_ids
FROM sessions WHERE llm_usage.session_id = sessions.id
    AND cardinality(llm_usage.ancestor_session_ids) = 0
    AND cardinality(sessions.ancestor_session_ids) > 0;

-- A worker's inbox lasts for its session. Sender identity remains readable
-- when the sender completes and its worker session is deleted.
CREATE TABLE IF NOT EXISTS delegation_peer_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sender_session_id UUID NOT NULL,
    sender_agent TEXT NOT NULL,
    recipient_session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_delegation_peer_inbox
    ON delegation_peer_messages (recipient_session_id, id DESC);

ALTER TABLE delegation_peer_messages ADD COLUMN IF NOT EXISTS question_turn_owner TEXT;
ALTER TABLE delegation_peer_messages ADD COLUMN IF NOT EXISTS parent_reply TEXT;
CREATE INDEX IF NOT EXISTS idx_delegation_parent_questions
    ON delegation_peer_messages (recipient_session_id, id DESC)
    WHERE question_turn_owner IS NOT NULL AND parent_reply IS NULL;

-- Durable worker-team mesh under one root delegation tree. Append-only; no FK
-- to sessions so a worker's events remain readable after its chat is removed.
-- kind values: status, message, help, artifact, decision, blocker.
CREATE TABLE IF NOT EXISTS delegation_team_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    root_session_id UUID NOT NULL,
    session_id UUID NOT NULL,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_delegation_team_events_root_id
    ON delegation_team_events (root_session_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_delegation_team_events_root_created
    ON delegation_team_events (root_session_id, created_at DESC);
-- Optional directed recipient: a team message addressed to one teammate also
-- reaches that teammate's inbox; NULL means whole-team broadcast.
ALTER TABLE delegation_team_events ADD COLUMN IF NOT EXISTS recipient_session_id UUID;
CREATE INDEX IF NOT EXISTS idx_delegation_team_events_recipient
    ON delegation_team_events (recipient_session_id, id DESC)
    WHERE recipient_session_id IS NOT NULL;
