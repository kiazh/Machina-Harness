-- Machina PostgreSQL Schema
-- Core tables (sessions, context) plus memory, jobs, usage, audit, and identity.

CREATE EXTENSION IF NOT EXISTS vector;

-- Internal migration marker. It lets repeated CLI launches skip the additive
-- runtime DDL after the first successful upgrade.
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE EXTENSION IF NOT EXISTS pg_trgm;  -- required by the gin_trgm_ops index below

-- ─── Sessions ───────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT,
    agent_id TEXT NOT NULL DEFAULT 'harness',
    state_msgpack BYTEA,
    status TEXT DEFAULT 'active' CHECK (status IN ('active', 'idle', 'archived', 'running')),
    goal TEXT,
    model TEXT,
    provider TEXT,
    context_budget INT DEFAULT 8000,
    created_at TIMESTAMPTZ DEFAULT now(),
    last_activity TIMESTAMPTZ DEFAULT now()
);

-- 5.3 corrective: separate execution claims from business status. Status
-- returns to business-only values; live ownership lives in claim_* columns
-- with owner-matched release and expiry recovery (crash-safe).
--
-- The destructive part (normalizing legacy 'running' rows and narrowing the
-- CHECK) runs exactly once. `machina init` is replayed by every Compose
-- start; re-running a table-wide UPDATE and an ACCESS EXCLUSIVE
-- DROP/ADD CONSTRAINT on each boot was unnecessary lock pressure.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS claim_owner TEXT;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS claim_kind TEXT;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS claim_expires_at TIMESTAMPTZ;
-- Process instance that owns the live claim (see machina.core.instances).
-- NULL is a legacy/untagged claim and recovers by TTL expiry only.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS claim_instance TEXT;

-- Process-instance heartbeats let a restarted process immediately reclaim
-- claims owned by a provably dead local process (same host PID/start marker)
-- or a stale remote instance, instead of waiting for the full turn TTL.
CREATE TABLE IF NOT EXISTS runtime_instances (
    instance_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'process',
    pid INTEGER,
    host TEXT NOT NULL DEFAULT '',
    start_marker TEXT NOT NULL DEFAULT '',
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_runtime_instances_heartbeat ON runtime_instances(heartbeat_at);

-- Agent-requested in-terminal restarts are durable requests with a loop guard
-- (cooldown/rate limit) and an audit trail of who asked and why.
CREATE TABLE IF NOT EXISTS runtime_restart_requests (
    request_id TEXT PRIMARY KEY,
    session_id UUID REFERENCES sessions(id) ON DELETE SET NULL,
    turn_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'applied', 'failed', 'expired')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    handled_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_runtime_restart_requests_created
    ON runtime_restart_requests(created_at DESC);
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM schema_meta WHERE key = 'maintenance:session_claim_status_v1'
    ) THEN
        UPDATE sessions SET status = 'active' WHERE status = 'running';
        ALTER TABLE sessions DROP CONSTRAINT IF EXISTS sessions_status_check;
        ALTER TABLE sessions ADD CONSTRAINT sessions_status_check
            CHECK (status IN ('active', 'idle', 'archived'));
        INSERT INTO schema_meta(key, value)
            VALUES ('maintenance:session_claim_status_v1', 'done')
            ON CONFLICT (key) DO NOTHING;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_sessions_claim ON sessions(claim_expires_at) WHERE claim_owner IS NOT NULL;

-- Persist routing independently of live permission grants. Legacy sessions
-- migrate to ask; changing the global default affects only new sessions.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS execution_mode TEXT NOT NULL DEFAULT 'ask';
-- User forks are independent conversation branches: the marker lets usage
-- accounting skip ancestor budgets and lets the UI keep them out of the
-- subagent family while parent_session_id/ancestor ids remain available for
-- artifact ACL provenance.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS is_fork BOOLEAN NOT NULL DEFAULT FALSE;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'sessions'::regclass
                     AND conname = 'sessions_execution_mode_check') THEN
        ALTER TABLE sessions ADD CONSTRAINT sessions_execution_mode_check
            CHECK (execution_mode IN ('ask', 'workspace', 'sandbox', 'full'));
    END IF;
END $$;

-- Composite index for list_sessions query: WHERE status = $1 ORDER BY last_activity DESC
CREATE INDEX IF NOT EXISTS idx_sessions_status_last_activity ON sessions(status, last_activity DESC);
-- Index for get_last_active query: WHERE status = 'active' ORDER BY last_activity DESC
CREATE INDEX IF NOT EXISTS idx_sessions_active_last_activity ON sessions(status, last_activity DESC) WHERE status = 'active';
-- Keep the simple status index for other status-only lookups
CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);
-- FTS index for session title search/recall (session.py search, session_recall title branch).
CREATE INDEX IF NOT EXISTS idx_sessions_title_fts
    ON sessions USING GIN (to_tsvector('english', COALESCE(title, '')));

-- ─── Context Chunks ─────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS context_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    chunk_type TEXT NOT NULL CHECK (chunk_type IN (
        'tool_call', 'result', 'memory', 'heartbeat', 'system', 'user', 'assistant',
        'user_message', 'assistant_message', 'document', 'compression_summary'
    )),
    payload_msgpack BYTEA NOT NULL,
    embedding vector(1536),
    search_text TEXT,
    token_count INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT now(),
    accessed_at TIMESTAMPTZ
);

-- Migration for existing databases: CREATE TABLE IF NOT EXISTS does not update
-- the CHECK constraint, so re-create it to allow 'compression_summary'.
ALTER TABLE context_chunks DROP CONSTRAINT IF EXISTS context_chunks_chunk_type_check;
ALTER TABLE context_chunks ADD CONSTRAINT context_chunks_chunk_type_check CHECK (chunk_type IN (
    'tool_call', 'result', 'memory', 'heartbeat', 'system', 'user', 'assistant',
    'user_message', 'assistant_message', 'document', 'compression_summary'
));

-- Composite index for get_chunks query: WHERE session_id = $1 [AND chunk_type = $2] ORDER BY created_at DESC
CREATE INDEX IF NOT EXISTS idx_context_chunks_session_type_created ON context_chunks(session_id, chunk_type, created_at DESC);
-- Keep the simple session+created index for queries without chunk_type filter
CREATE INDEX IF NOT EXISTS idx_context_chunks_session ON context_chunks(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_context_chunks_session_eviction
    ON context_chunks(session_id,
        (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz)), id);
CREATE INDEX IF NOT EXISTS idx_context_chunks_embedding ON context_chunks
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
-- Stable document identity (do not count serialized payloads): one source may
-- own many chunks; identical payloads from distinct sources are distinct docs.
ALTER TABLE context_chunks ADD COLUMN IF NOT EXISTS document_source TEXT;
CREATE INDEX IF NOT EXISTS idx_context_chunks_doc_source ON context_chunks(document_source)
    WHERE chunk_type = 'document';

-- HELD-55: durable event ordinal. Every row written by one batch INSERT shares
-- the transaction's created_at, so retrieval that tie-breaks on the random
-- client-side UUID replays a batch's user/tool/assistant events out of order
-- (resumed prompts, exports, consolidation). event_seq is assigned in original
-- event order at write time; created_at remains primary and the UUID (id) stays
-- the final fallback. The runtime migration path in connection.py applies the
-- same additive DDL to existing databases (schema.sql never runs there).
CREATE SEQUENCE IF NOT EXISTS context_chunks_event_seq;
ALTER TABLE context_chunks ADD COLUMN IF NOT EXISTS event_seq BIGINT;
ALTER TABLE context_chunks ALTER COLUMN event_seq
    SET DEFAULT nextval('context_chunks_event_seq');
ALTER SEQUENCE context_chunks_event_seq OWNED BY context_chunks.event_seq;
CREATE INDEX IF NOT EXISTS idx_context_chunks_session_created_event
    ON context_chunks(session_id, created_at DESC, event_seq DESC NULLS LAST, id DESC);

-- Latest image context lives in image_context_schema.sql so both fresh
-- installs (initialize_schema) and existing installations
-- (initialize_runtime_schema) apply it; schema.sql alone never runs on
-- existing databases.

-- ─── Context Archive (reversible eviction) ─────────────────────────────────

CREATE TABLE IF NOT EXISTS context_archive (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    chunk_id UUID NOT NULL,
    payload_msgpack BYTEA NOT NULL,
    embedding vector(1536),
    archived_at TIMESTAMPTZ DEFAULT NOW(),
    archive_reason TEXT,
    resurrection_count INT DEFAULT 0,
    last_resurrected TIMESTAMPTZ
);

ALTER TABLE context_archive ADD COLUMN IF NOT EXISTS agent_id TEXT;
ALTER TABLE context_archive ADD COLUMN IF NOT EXISTS chunk_type TEXT;
ALTER TABLE context_archive ADD COLUMN IF NOT EXISTS token_count INT NOT NULL DEFAULT 0;
ALTER TABLE context_archive ADD COLUMN IF NOT EXISTS original_created_at TIMESTAMPTZ;
ALTER TABLE context_archive ADD COLUMN IF NOT EXISTS search_text TEXT;

-- Stable transcript/cursor position across live-to-archive moves, including
-- old writers that do not pass the new fields. Known NULL timestamps differ
-- from legacy archives whose original timestamp was never recorded. Keep the
-- guarded, one-time backfill in sync with connection.py's runtime migration.
DO $migration$
DECLARE
    order_columns_added BOOLEAN := false;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = 'context_archive'::regclass
          AND attname = 'original_event_seq' AND NOT attisdropped
    ) THEN
        ALTER TABLE context_archive ADD COLUMN original_event_seq BIGINT;
        order_columns_added := true;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = 'context_archive'::regclass
          AND attname = 'original_order_known' AND NOT attisdropped
    ) THEN
        ALTER TABLE context_archive
            ADD COLUMN original_order_known BOOLEAN NOT NULL DEFAULT false;
        order_columns_added := true;
    END IF;
    IF order_columns_added THEN
        UPDATE context_archive a
        SET original_event_seq = c.event_seq,
            original_created_at = c.created_at,
            original_order_known = true
        FROM context_chunks c
        WHERE c.id = a.chunk_id AND c.session_id = a.session_id
          AND NOT a.original_order_known
          AND (a.original_created_at IS NULL
               OR a.original_created_at IS NOT DISTINCT FROM c.created_at)
          AND (a.original_event_seq IS NULL
               OR a.original_event_seq IS NOT DISTINCT FROM c.event_seq);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgrelid = 'context_archive'::regclass
          AND tgname = 'context_archive_preserve_order' AND NOT tgisinternal
    ) THEN
        CREATE OR REPLACE FUNCTION preserve_context_archive_order()
        RETURNS trigger LANGUAGE plpgsql AS $function$
        DECLARE
            source_order RECORD;
        BEGIN
            IF NOT NEW.original_order_known THEN
                SELECT event_seq, created_at INTO source_order
                FROM context_chunks
                WHERE id = NEW.chunk_id AND session_id = NEW.session_id;
                IF FOUND
                   AND (NEW.original_created_at IS NULL
                        OR NEW.original_created_at IS NOT DISTINCT FROM source_order.created_at)
                   AND (NEW.original_event_seq IS NULL
                        OR NEW.original_event_seq IS NOT DISTINCT FROM source_order.event_seq) THEN
                    NEW.original_event_seq := source_order.event_seq;
                    NEW.original_created_at := source_order.created_at;
                    NEW.original_order_known := true;
                END IF;
            END IF;
            RETURN NEW;
        END;
        $function$;
        CREATE TRIGGER context_archive_preserve_order
            BEFORE INSERT ON context_archive
            FOR EACH ROW EXECUTE FUNCTION preserve_context_archive_order();
    END IF;
END;
$migration$;

-- Older installations created this table without the session foreign key.
-- Make migration idempotent: only delete if orphan rows exist, and log the count.
DO $$
DECLARE
    deleted_count INT;
BEGIN
    -- Count orphan rows before deletion
    SELECT COUNT(*) INTO deleted_count
    FROM context_archive a
    WHERE NOT EXISTS (SELECT 1 FROM sessions s WHERE s.id = a.session_id);

    IF deleted_count > 0 THEN
        RAISE NOTICE 'context_archive migration: deleting % orphan rows', deleted_count;
        DELETE FROM context_archive a WHERE NOT EXISTS (
            SELECT 1 FROM sessions s WHERE s.id = a.session_id
        );
    END IF;
END $$;
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'context_archive'::regclass
          AND confrelid = 'sessions'::regclass AND contype = 'f'
    ) THEN
        ALTER TABLE context_archive ADD CONSTRAINT context_archive_session_fk
            FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_context_archive_session ON context_archive(session_id);
-- Text recall probes live+archive membership by this pair; without it the
-- correlated NOT EXISTS scans the session archive per candidate.
CREATE INDEX IF NOT EXISTS idx_context_archive_session_chunk
    ON context_archive(session_id, chunk_id);
CREATE INDEX IF NOT EXISTS idx_context_archive_fts ON context_archive
    USING GIN (to_tsvector('english', COALESCE(search_text, '')));
CREATE INDEX IF NOT EXISTS idx_context_archive_embedding ON context_archive
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- ─── Long-Term Memories ────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS memories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID REFERENCES sessions(id) ON DELETE SET NULL,
    agent_id TEXT NOT NULL,
    content TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN (
        'preference', 'decision', 'fact', 'event', 'transient'
    )),
    importance FLOAT NOT NULL DEFAULT 0.5 CHECK (importance >= 0.0 AND importance <= 1.0),
    base_strength FLOAT NOT NULL DEFAULT 1.0,
    access_count INT NOT NULL DEFAULT 0,
    embedding vector(1536),
    -- H08: identifier of the embedding space (backend kind/model/width, and
    -- endpoint for API backends) that produced ``embedding``. NULL marks rows
    -- written before this column existed; dense retrieval treats NULL as a
    -- compatible legacy vector (documented fallback) until re-embedded.
    embedding_space TEXT,
    explicitly_important BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT now(),
    last_accessed TIMESTAMPTZ,
    quarantined BOOLEAN NOT NULL DEFAULT FALSE
);

ALTER TABLE memories ADD COLUMN IF NOT EXISTS quarantined BOOLEAN NOT NULL DEFAULT FALSE;

-- H08: additive embedding-space identity for existing installations (same
-- idempotent DDL is applied lazily by MemoryStore on initialized databases
-- that predate the column). No backfill: pre-existing rows keep NULL and stay
-- retrievable through the documented fallback until re-embedded.
ALTER TABLE memories ADD COLUMN IF NOT EXISTS embedding_space TEXT;
CREATE INDEX IF NOT EXISTS idx_memories_embedding_space ON memories(embedding_space);

-- Index for agent+category filtering
CREATE INDEX IF NOT EXISTS idx_memories_agent_category ON memories(agent_id, category);
-- Composite index for MemoryStore.search(): WHERE agent_id = $1 AND quarantined = FALSE ORDER BY importance DESC, created_at DESC
CREATE INDEX IF NOT EXISTS idx_memories_agent_importance_created ON memories(agent_id, importance DESC, created_at DESC);
-- Partial index: every search filters quarantined = FALSE
CREATE INDEX IF NOT EXISTS idx_memories_quarantined_false ON memories(quarantined) WHERE quarantined = FALSE;
-- HNSW index for vector similarity search
CREATE INDEX IF NOT EXISTS idx_memories_embedding ON memories
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
-- Index for importance-based eviction queries
CREATE INDEX IF NOT EXISTS idx_memories_importance ON memories(importance ASC);
-- Index for session-based cleanup
CREATE INDEX IF NOT EXISTS idx_memories_session ON memories(session_id);

-- GIN trigram index for ILIKE pattern matching (fixes full table scan)
CREATE INDEX IF NOT EXISTS idx_memories_content_trgm ON memories
    USING GIN (content gin_trgm_ops);

-- FTS index for the memories keyword arm (matches the context_chunks
-- pattern): without it the FTS half of the OR predicate is a full scan
-- with a per-row to_tsvector evaluation, rechecking rows the trigram
-- index could never serve through the disjunction.
CREATE INDEX IF NOT EXISTS idx_memories_fts ON memories
    USING GIN (to_tsvector('english', content));

-- Full-text search index for BM25 hybrid search
CREATE INDEX IF NOT EXISTS idx_context_chunks_fts ON context_chunks
    USING GIN (to_tsvector('english', search_text));

-- Temporal/entity graph over durable memories. Entity mentions are the
-- durable graph nodes per memory; explicit relation edges connect entities
-- mentioned together in the same memory or by a simple subject-relation-
-- object extraction. The graph is an additive retrieval expansion, never a
-- second source of truth for memory content.
CREATE TABLE IF NOT EXISTS memory_entities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    normalized_name TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'term',
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS memory_entity_mentions (
    memory_id UUID NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    entity_id UUID NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (memory_id, entity_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_entity_mentions_entity
    ON memory_entity_mentions(entity_id, created_at DESC);

CREATE TABLE IF NOT EXISTS memory_edges (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_entity_id UUID NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    target_entity_id UUID NOT NULL REFERENCES memory_entities(id) ON DELETE CASCADE,
    relation TEXT NOT NULL,
    memory_id UUID NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    weight FLOAT NOT NULL DEFAULT 1.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_entity_id, target_entity_id, relation, memory_id),
    CHECK (source_entity_id <> target_entity_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_edges_source
    ON memory_edges(source_entity_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_edges_target
    ON memory_edges(target_entity_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_edges_memory ON memory_edges(memory_id);

-- ─── Pending Memories (Approval Gate) ───────────────────────────────────────

CREATE TABLE IF NOT EXISTS pending_memories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    memory_id UUID REFERENCES memories(id) ON DELETE SET NULL,
    content TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN (
        'preference', 'decision', 'fact', 'event', 'transient'
    )),
    importance FLOAT NOT NULL DEFAULT 0.5 CHECK (importance >= 0.0 AND importance <= 1.0),
    agent_id TEXT NOT NULL DEFAULT 'harness',
    session_id UUID REFERENCES sessions(id) ON DELETE SET NULL,
    redactions TEXT[] NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    explicitly_important BOOLEAN NOT NULL DEFAULT FALSE,
    base_strength FLOAT NOT NULL DEFAULT 1.0,
    quarantined BOOLEAN NOT NULL DEFAULT FALSE,
    embedding vector(1536),
    -- H08 follow-up: identifier of the embedding space (see memories.embedding_space)
    -- that produced ``embedding`` at submission time. Approval completes the
    -- vector under this ORIGINAL space even if the configured embedder changed
    -- while the row was pending. NULL marks rows submitted before this column
    -- existed; their completion follows the configured space (documented fallback).
    embedding_space TEXT,
    created_at TIMESTAMPTZ DEFAULT now(),
    reviewed_at TIMESTAMPTZ,
    review_note TEXT
);

-- H08 follow-up: additive submission-space identity for existing installations
-- (same idempotent DDL is applied lazily by MemoryApprovalGate on databases
-- that predate the column).
ALTER TABLE pending_memories ADD COLUMN IF NOT EXISTS embedding_space TEXT;
ALTER TABLE pending_memories ADD COLUMN IF NOT EXISTS quarantined BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_pending_memories_status ON pending_memories(status);
CREATE INDEX IF NOT EXISTS idx_pending_memories_agent ON pending_memories(agent_id);
CREATE INDEX IF NOT EXISTS idx_pending_memories_session ON pending_memories(session_id);
CREATE INDEX IF NOT EXISTS idx_pending_memories_created ON pending_memories(created_at DESC);
-- Composite index for list_pending: WHERE status = $1 [AND agent_id = $2] ORDER BY created_at DESC
CREATE INDEX IF NOT EXISTS idx_pending_memories_status_agent_created ON pending_memories(status, agent_id, created_at DESC);

-- ─── User Profiles ──────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS user_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    preferences JSONB NOT NULL DEFAULT '{}',
    interaction_count INT NOT NULL DEFAULT 0,
    topics JSONB NOT NULL DEFAULT '{}',
    last_topics JSONB NOT NULL DEFAULT '[]',
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_user_profiles_user_id ON user_profiles(user_id);
CREATE INDEX IF NOT EXISTS idx_user_profiles_updated ON user_profiles(updated_at DESC);

-- ─── Agents (Phase 5: multi-agent) ──────────────────────────────────────────

CREATE TABLE IF NOT EXISTS agents (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    system_prompt TEXT NOT NULL DEFAULT '',
    tools JSONB NOT NULL DEFAULT '[]',       -- allowed tool names ([] = all)
    model TEXT,
    provider TEXT,
    source TEXT NOT NULL DEFAULT 'db',        -- 'db' or 'builtin'
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

-- R4-025: max_iterations was dead configuration (validated and stored, never
-- enforced by either agent loop). Fresh installs never create the column;
-- this drops it from pre-existing databases. Idempotent.
ALTER TABLE IF EXISTS agents DROP COLUMN IF EXISTS max_iterations;

-- Messages passed between agents during orchestration.
CREATE TABLE IF NOT EXISTS agent_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID REFERENCES sessions(id) ON DELETE CASCADE,
    child_session_id UUID,
    from_agent TEXT NOT NULL,
    to_agent TEXT NOT NULL,
    task TEXT NOT NULL,
    response TEXT,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'pending', 'complete', 'error', 'cancelled', 'waiting_approval', 'interrupted')),
    tokens_used INT DEFAULT 0,                -- NULL = spend unknown, never zero (R4-029)
    created_at TIMESTAMPTZ DEFAULT now(),
    completed_at TIMESTAMPTZ
);

-- Delegation status upgrades are applied by delegation_schema.sql.

CREATE INDEX IF NOT EXISTS idx_agent_messages_session ON agent_messages(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_messages_to ON agent_messages(to_agent, status);

-- No FK from agent_messages to agents(name): from_agent/to_agent also cover
-- built-in names ('harness', 'orchestrator', 'delegate-tool') and YAML-defined
-- agents that are not rows in the agents table.
ALTER TABLE agent_messages DROP CONSTRAINT IF EXISTS agent_messages_from_agent_fk;
ALTER TABLE agent_messages DROP CONSTRAINT IF EXISTS agent_messages_to_agent_fk;

-- ─── Scheduled Jobs (Phase 6a: scheduler) ───────────────────────────────────

-- Sanitized security and lifecycle events. The async writer never stores raw
-- credentials; audit_log redacts values before enqueueing them.
CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    event TEXT NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_audit_events_created ON audit_events(created_at DESC);

CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('heartbeat', 'interval', 'cron')),
    session_id UUID REFERENCES sessions(id) ON DELETE CASCADE,
    agent_name TEXT NOT NULL DEFAULT 'harness',
    model TEXT,
    provider TEXT,
    no_agent BOOLEAN NOT NULL DEFAULT FALSE,
    script_path TEXT,
    prompt TEXT NOT NULL,
    interval_seconds INT NOT NULL CHECK (interval_seconds >= 10),
    cron_expression TEXT,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    status TEXT NOT NULL DEFAULT 'idle' CHECK (status IN ('idle', 'running', 'error')),
    last_run_at TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error TEXT,
    run_count INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT now()
);

-- AH-026: unique claim token/generation fences stale owners. renew/finish
-- must present the token from claim_due; a stale worker cannot mutate a
-- newer claim.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS claim_token UUID;
-- AH-AUDIT-021: durable approval-paused state. A job awaiting human
-- approval is parked here (linked to its approval request) and excluded
-- from due claims until an explicit human resume. Restart-safe.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS paused_for_approval TEXT;
CREATE INDEX IF NOT EXISTS idx_jobs_pause ON jobs(status) WHERE status = 'paused_approval';
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_status_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_status_check CHECK (
    status IN ('idle', 'running', 'error', 'paused_approval')
);

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS cron_expression TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS model TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS provider TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS no_agent BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS script_path TEXT;
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check CHECK (kind IN ('heartbeat', 'interval', 'cron'));

-- The runner polls for due, enabled jobs by next_run_at.
CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(next_run_at) WHERE enabled;
CREATE INDEX IF NOT EXISTS idx_jobs_session ON jobs(session_id);

-- ─── Persona Memories (Gap 3: dual-stream memory) ───────────────────────────

CREATE TABLE IF NOT EXISTS persona_memories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    fact_id UUID REFERENCES memories(id) ON DELETE CASCADE,
    persona_id TEXT NOT NULL,
    interpretation TEXT NOT NULL,
    emotional_valence FLOAT NOT NULL DEFAULT 0.0 CHECK (emotional_valence >= -1.0 AND emotional_valence <= 1.0),
    emotional_arousal FLOAT NOT NULL DEFAULT 0.0 CHECK (emotional_arousal >= 0.0 AND emotional_arousal <= 1.0),
    confidence FLOAT NOT NULL DEFAULT 0.5 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_persona_memories_fact ON persona_memories(fact_id);
CREATE INDEX IF NOT EXISTS idx_persona_memories_persona ON persona_memories(persona_id);
CREATE INDEX IF NOT EXISTS idx_persona_memories_fact_persona_rank
    ON persona_memories(fact_id, persona_id, confidence DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_persona_memories_valence ON persona_memories(emotional_valence);

-- ─── LLM usage (Phase 7: durable accounting and budgets) ────────────────────

-- INTENTIONAL: session_id has NO foreign key to sessions(id). Usage rows must
-- survive session deletion so agent-wide budgets and operational totals do not
-- silently reset. No prompts, completions, or credentials live in this table.
-- Orphaned rows are acceptable: they represent real token consumption that
-- occurred during the session's lifetime.
CREATE TABLE IF NOT EXISTS llm_usage (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL,
    agent_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('reserved', 'complete', 'error')),
    reserved_tokens INT NOT NULL CHECK (reserved_tokens >= 0),
    accounted_tokens INT NOT NULL CHECK (accounted_tokens >= 0),
    prompt_tokens INT CHECK (prompt_tokens >= 0),
    completion_tokens INT CHECK (completion_tokens >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ
);
-- Token-efficiency ledger upgrades (2026-10-16). Existing databases are
-- upgraded by the runtime migration in db/connection.py; keep both in sync.
-- requested_model differs from model when the provider resolves an alias;
-- cache categories are NULL when the provider did not report them (unknown is
-- not zero); usage_basis distinguishes provider-reported from estimates;
-- cost_usd is a dated estimate (NULL when the price snapshot cannot cover the
-- used categories); accepted marks the turn-final call of a successful turn.
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS requested_model TEXT;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT 'agent';
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cache_read_tokens INT CHECK (cache_read_tokens >= 0);
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cache_write_tokens INT CHECK (cache_write_tokens >= 0);
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS usage_basis TEXT;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION CHECK (cost_usd >= 0);
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS price_version TEXT;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS accepted BOOLEAN;
ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS cache_source TEXT;
CREATE INDEX IF NOT EXISTS idx_llm_usage_session ON llm_usage(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_llm_usage_agent ON llm_usage(agent_id, created_at DESC);
-- Delegation attribution upgrades are applied by delegation_schema.sql.
-- Composite index for UsageStore.summary(): WHERE session_id = $1 [FILTER status]
CREATE INDEX IF NOT EXISTS idx_llm_usage_session_status ON llm_usage(session_id, status);
-- Composite index for UsageStore.summary(): WHERE agent_id = $1 [FILTER status]
CREATE INDEX IF NOT EXISTS idx_llm_usage_agent_status ON llm_usage(agent_id, status);
-- Startup reservation cleanup and retention filter by status/created_at;
-- the totals scrape aggregates the whole ledger. Keep the lifecycle scans
-- indexable instead of seq-scanning every boot/scrape.
CREATE INDEX IF NOT EXISTS idx_llm_usage_status_created
    ON llm_usage(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_llm_usage_reserved_created
    ON llm_usage(created_at) WHERE status = 'reserved';

-- ─── Durable Tool Artifacts (token-efficiency T2) ─────────────────────────
-- Immutable originals for oversized tool results. The model sees a bounded
-- view plus a handle; every read re-authorizes against the caller's session
-- ancestry, and expiry returns "unavailable" honestly. Rows cascade with the
-- session. Content is text-only: tool results are already text.
CREATE TABLE IF NOT EXISTS tool_artifacts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    source_version TEXT,
    status TEXT,
    summary TEXT,
    content TEXT NOT NULL,
    content_bytes INT NOT NULL CHECK (content_bytes >= 0),
    token_estimate INT NOT NULL DEFAULT 0,
    -- B0 completeness metadata. NULL means unknown (legacy rows), never
    -- silently complete; `complete` is true only when the producer's output
    -- was not upstream-truncated and the store kept the content verbatim.
    -- `content_revision` is the artifact revision cursors and verified-view
    -- lookups bind (derived content hash unless the caller supplies one).
    complete BOOLEAN,
    upstream_truncated BOOLEAN,
    stored_truncated BOOLEAN,
    record_count INT CHECK (record_count >= 0),
    content_revision TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ,
    access_count INT NOT NULL DEFAULT 0
);
-- Additive completeness metadata for databases created before that column set
-- existed. Kept in sync with _TOOL_ARTIFACTS_MIGRATION in db/connection.py.
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS complete BOOLEAN;
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS upstream_truncated BOOLEAN;
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS stored_truncated BOOLEAN;
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS record_count INT CHECK (record_count >= 0);
ALTER TABLE tool_artifacts ADD COLUMN IF NOT EXISTS content_revision TEXT;
CREATE INDEX IF NOT EXISTS idx_tool_artifacts_session
    ON tool_artifacts(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tool_artifacts_expiry
    ON tool_artifacts(expires_at) WHERE expires_at IS NOT NULL;

-- Structural chunks are an index over the retained original, not a second
-- evidence store: every row is an exact substring span of tool_artifacts
-- content, cascades with the artifact, and carries no independent ACL.
-- tsvector + trigram power ranked search; the original remains authoritative.
CREATE TABLE IF NOT EXISTS tool_artifact_chunks (
    id BIGSERIAL PRIMARY KEY,
    artifact_id UUID NOT NULL REFERENCES tool_artifacts(id) ON DELETE CASCADE,
    chunk_index INT NOT NULL CHECK (chunk_index >= 0),
    char_start INT NOT NULL CHECK (char_start >= 0),
    char_end INT NOT NULL CHECK (char_end >= char_start),
    heading_path TEXT NOT NULL DEFAULT '',
    chunk_kind TEXT NOT NULL DEFAULT 'text',
    content TEXT NOT NULL,
    search_text TEXT NOT NULL,
    token_estimate INT NOT NULL DEFAULT 0 CHECK (token_estimate >= 0),
    search_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', search_text)) STORED,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (artifact_id, chunk_index)
);
ALTER TABLE tool_artifact_chunks
    ADD COLUMN IF NOT EXISTS search_tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('english', search_text)) STORED;
CREATE INDEX IF NOT EXISTS idx_tool_artifact_chunks_fts
    ON tool_artifact_chunks USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_tool_artifact_chunks_trgm
    ON tool_artifact_chunks USING GIN (content gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_tool_artifact_chunks_artifact
    ON tool_artifact_chunks(artifact_id, chunk_index);

-- ─── Optimization: semantic response cache (Tier 2) ───────────────────────
-- Fixed 1536 width matches the existing pgvector storage width; embedding
-- backends zero-pad to it. Only scope/task/tool hashes and response text are
-- stored — never prompts, previews, or credentials. session_id has no FK so
-- cache rows can be vacuumed independently of session deletion.
CREATE TABLE IF NOT EXISTS semantic_cache_entries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_fingerprint TEXT NOT NULL,
    session_id UUID,
    agent_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    task_class TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    tool_schema_hash TEXT NOT NULL DEFAULT '',
    workspace_root TEXT NOT NULL DEFAULT '',
    embedding_space TEXT NOT NULL,
    embedding vector(1536) NOT NULL,
    response_content TEXT NOT NULL,
    response_model TEXT NOT NULL,
    finish_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_hit_at TIMESTAMPTZ,
    hit_count INT NOT NULL DEFAULT 0 CHECK (hit_count >= 0),
    UNIQUE (scope_fingerprint, request_hash, embedding_space)
);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_scope_expiry
    ON semantic_cache_entries(scope_fingerprint, expires_at);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_session
    ON semantic_cache_entries(session_id);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_embedding
    ON semantic_cache_entries USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_semantic_cache_expiry
    ON semantic_cache_entries(expires_at);
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS workspace_root TEXT NOT NULL DEFAULT '';
-- Audit-drift columns: present in some live DBs, absent from older DDL.
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS authority_fingerprint TEXT NOT NULL DEFAULT '';
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS input_revision TEXT NOT NULL DEFAULT '';
ALTER TABLE semantic_cache_entries
    ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT '';
-- Prune path: WHERE workspace_root=$2 ORDER BY created_at ASC OFFSET $1.
CREATE INDEX IF NOT EXISTS idx_semantic_cache_workspace_created
    ON semantic_cache_entries(workspace_root, created_at ASC, id);

-- ─── Optimization: bounded shadow telemetry ────────────────────────────────
-- Hashes, counts, and decisions only. No prompt or response bodies.
CREATE TABLE IF NOT EXISTS optimization_shadow_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subsystem TEXT NOT NULL,
    mode TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason_codes TEXT[] NOT NULL DEFAULT '{}',
    session_id UUID,
    agent_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    task_class TEXT NOT NULL DEFAULT '',
    request_hash TEXT NOT NULL DEFAULT '',
    tokens_before INT NOT NULL DEFAULT 0 CHECK (tokens_before >= 0),
    tokens_after INT NOT NULL DEFAULT 0 CHECK (tokens_after >= 0),
    similarity DOUBLE PRECISION,
    latency_ms DOUBLE PRECISION,
    estimated_savings_usd DOUBLE PRECISION,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_optimization_shadow_created
    ON optimization_shadow_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_optimization_shadow_subsystem
    ON optimization_shadow_events(subsystem, created_at DESC);
-- Audit-drift column: present in some live DBs, absent from older DDL.
ALTER TABLE optimization_shadow_events
    ADD COLUMN IF NOT EXISTS estimated_savings_usd DOUBLE PRECISION;

-- ─── Agent Beliefs (Gap 2: Identity Model) ─────────────────────────────────

CREATE TABLE IF NOT EXISTS agent_beliefs (
    agent_id TEXT PRIMARY KEY,
    belief JSONB NOT NULL,
    version INT NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_agent_beliefs_updated ON agent_beliefs(updated_at DESC);

CREATE TABLE IF NOT EXISTS agent_belief_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id TEXT NOT NULL,
    from_version INT NOT NULL,
    to_version INT NOT NULL,
    before_belief JSONB,
    proposed_belief JSONB NOT NULL,
    drift_score DOUBLE PRECISION NOT NULL,
    causal_memory_ids UUID[] NOT NULL DEFAULT '{}',
    contained BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_agent_belief_history_agent
    ON agent_belief_history(agent_id, created_at DESC);

-- ─── Memory Provenance (Gap 2: Identity Propagation Defense) ───────────────

CREATE TABLE IF NOT EXISTS memory_provenance (
    memory_id UUID PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
    source_agent TEXT NOT NULL,
    signature TEXT NOT NULL,
    parent_memory_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM schema_meta WHERE key = 'maintenance:memory_provenance_fk_v1'
    ) THEN
        DELETE FROM memory_provenance p WHERE NOT EXISTS (
            SELECT 1 FROM memories m WHERE m.id = p.memory_id
        );
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'memory_provenance'::regclass
              AND confrelid = 'memories'::regclass AND contype = 'f'
        ) THEN
            ALTER TABLE memory_provenance ADD CONSTRAINT memory_provenance_memory_fk
                FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE;
        END IF;
        INSERT INTO schema_meta(key, value)
            VALUES ('maintenance:memory_provenance_fk_v1', 'done')
            ON CONFLICT (key) DO NOTHING;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_memory_provenance_source ON memory_provenance(source_agent);
CREATE INDEX IF NOT EXISTS idx_memory_provenance_parent ON memory_provenance(parent_memory_id);

-- Cross-agent delivery receipts. A source can be delivered to each recipient
-- once; rejected and quarantined attempts remain visible for audit.
CREATE TABLE IF NOT EXISTS shared_memory_deliveries (
    source_memory_id UUID NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    recipient_agent TEXT NOT NULL,
    target_memory_id UUID REFERENCES memories(id) ON DELETE SET NULL,
    status TEXT NOT NULL CHECK (status IN ('accepted', 'rejected', 'quarantined')),
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_memory_id, recipient_agent)
);
CREATE INDEX IF NOT EXISTS idx_shared_memory_deliveries_recipient
    ON shared_memory_deliveries(recipient_agent, created_at DESC);

-- Bounded post-turn learning. Proposals that pass validation publish as
-- enabled learned skills by default (auto-applied); pending rows remain the
-- manual fallback, 'reverted' records an undone approval. Fingerprints avoid
-- paying for and staging the same turn twice after retries.
CREATE TABLE IF NOT EXISTS learning_reviews (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    turn_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('reviewing', 'none', 'pending', 'approved', 'rejected', 'reverted', 'error')),
    name TEXT,
    description TEXT,
    triggers JSONB NOT NULL DEFAULT '[]',
    content TEXT,
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    reviewed_at TIMESTAMPTZ,
    auto_applied BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (session_id, turn_hash)
);
CREATE INDEX IF NOT EXISTS idx_learning_reviews_agent
    ON learning_reviews(agent_id, created_at DESC);

-- Lease-based recovery: a 'reviewing' row whose lease has expired is orphaned
-- (process died mid-call) and can be re-claimed by a new process.
ALTER TABLE learning_reviews ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;
-- Claim-owner fence: a worker may only complete the row while it still owns
-- this token. Reclaims rotate it, so an expired worker's late completion
-- cannot overwrite its successor's result.
ALTER TABLE learning_reviews ADD COLUMN IF NOT EXISTS lease_token TEXT;
CREATE INDEX IF NOT EXISTS idx_learning_reviews_lease
    ON learning_reviews(status, lease_expires_at) WHERE status = 'reviewing';

-- Auto-apply upgrade for existing databases: 'reverted' is a terminal
-- post-approval outcome (post-hoc revert), and auto_applied records whether
-- the approval path was the automatic publisher. Mirrors the additive
-- constraint-replacement idiom used for permission_approvals below.
ALTER TABLE learning_reviews ADD COLUMN IF NOT EXISTS auto_applied BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE learning_reviews DROP CONSTRAINT IF EXISTS learning_reviews_status_check;
ALTER TABLE learning_reviews ADD CONSTRAINT learning_reviews_status_check CHECK (
    status IN ('reviewing', 'none', 'pending', 'approved', 'rejected', 'reverted', 'error')
);

-- ─── Permissions (Phase 5: broker grants + approvals) ──────────────────────

CREATE TABLE IF NOT EXISTS permission_grants (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID REFERENCES sessions(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    capability TEXT NOT NULL,
    scope_path TEXT,
    digest TEXT NOT NULL,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_permission_grants_session ON permission_grants(session_id, revoked);

CREATE TABLE IF NOT EXISTS permission_approvals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id TEXT NOT NULL UNIQUE,
    session_id UUID REFERENCES sessions(id) ON DELETE CASCADE,
    turn_id TEXT,
    agent_id TEXT NOT NULL,
    principal TEXT NOT NULL,
    operation TEXT NOT NULL,
    target TEXT NOT NULL,
    digest TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'denied', 'expired', 'cancelled')),
    consumed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_permission_approvals_session ON permission_approvals(session_id, status);

-- LP-01/02 corrective: separate human decision from atomic execution
-- consumption. approved → claimed → completed/failed/cancelled. Decision
-- resolution and execution claiming are distinct conditional transitions.
ALTER TABLE permission_approvals DROP CONSTRAINT IF EXISTS permission_approvals_status_check;
ALTER TABLE permission_approvals ADD CONSTRAINT permission_approvals_status_check CHECK (
    status IN ('pending', 'approved', 'denied', 'expired', 'cancelled', 'claimed', 'completed', 'failed')
);
ALTER TABLE permission_grants ADD COLUMN IF NOT EXISTS scope_type TEXT NOT NULL DEFAULT 'file';
ALTER TABLE permission_grants ADD COLUMN IF NOT EXISTS grant_kind TEXT NOT NULL DEFAULT 'session';
-- AH-AUDIT-005: durable reviewable proposals. proposal is the versioned
-- canonical action (argv/cwd/backend/timeout/network/content identity);
-- display holds the sanitized human-review representation (redacted preview,
-- never raw secrets). Legacy rows predate these columns: their proposals
-- are incomplete and must fail closed (fresh approval), never be silently
-- reconstructed from guesses.
ALTER TABLE permission_approvals ADD COLUMN IF NOT EXISTS proposal JSONB;
ALTER TABLE permission_approvals ADD COLUMN IF NOT EXISTS display TEXT;
-- A resolved approval is executable only until this timestamp. Legacy rows
-- have no expiry and therefore fail closed (fresh review) in the resume and
-- claim paths.
ALTER TABLE permission_approvals ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_permission_approvals_resume
    ON permission_approvals(session_id, digest, agent_id, created_at DESC)
    WHERE status = 'approved' AND consumed = FALSE;

-- ─── Remote / mobile clients ───────────────────────────────────────────────
-- Keep in sync with remote_schema.sql (applied to existing databases).

-- Paired phone/browser credentials. Only a SHA-256 hash of the bearer token is
-- stored; token_prefix is the public lookup key, never enough to authenticate.
CREATE TABLE IF NOT EXISTS client_devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    principal TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    scopes TEXT[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_client_devices_prefix
    ON client_devices(token_prefix);
CREATE INDEX IF NOT EXISTS idx_client_devices_active
    ON client_devices(revoked_at) WHERE revoked_at IS NULL;
ALTER TABLE client_devices ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
-- Legacy paired devices predate the TTL. Give active rows a bounded window
-- instead of letting them remain valid forever; revoked rows stay dead.
UPDATE client_devices SET expires_at = now() + interval '30 days'
WHERE expires_at IS NULL AND revoked_at IS NULL;

-- Semantic turn events for SSE replay. seq is monotonic per session,
-- allocated from the dedicated cursor row so reconnecting clients never see
-- gaps or reordered events; the hot sessions row is not locked per event.
CREATE TABLE IF NOT EXISTS turn_events (
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq BIGINT NOT NULL,
    turn_id TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_turn_events_turn
    ON turn_events(session_id, turn_id);

-- A2A message-id idempotency: a retried message/send must return the task it
-- already created instead of starting a second turn.
CREATE TABLE IF NOT EXISTS a2a_messages (
    message_id TEXT PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    claim_token UUID NOT NULL DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_a2a_messages_session ON a2a_messages(session_id);
ALTER TABLE a2a_messages ADD COLUMN IF NOT EXISTS claim_token UUID NOT NULL
    DEFAULT gen_random_uuid();

-- One allocator row per session. Existing installations are backfilled once;
-- the allocator itself advances past any pre-existing event if a cursor is
-- missing or behind (partial restore / mixed-version writer).
CREATE TABLE IF NOT EXISTS turn_event_cursors (
    session_id UUID PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    next_seq BIGINT NOT NULL DEFAULT 1
);
INSERT INTO turn_event_cursors (session_id, next_seq)
SELECT s.id, COALESCE(MAX(e.seq) + 1, 1)
FROM sessions s
LEFT JOIN turn_events e ON e.session_id = s.id
WHERE NOT EXISTS (
    SELECT 1 FROM turn_event_cursors c WHERE c.session_id = s.id
)
GROUP BY s.id
ON CONFLICT (session_id) DO NOTHING;
