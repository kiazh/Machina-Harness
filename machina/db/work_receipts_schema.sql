-- Work Receipts v0.1: durable per-turn capture and portable receipt rows.
-- Additive and idempotent for existing installations (applied by
-- machina/db/connection.py runtime schema migrations).

CREATE TABLE IF NOT EXISTS turn_receipts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    agent_id TEXT NOT NULL DEFAULT '',
    surface TEXT NOT NULL DEFAULT 'gateway',
    workspace_root TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'final', 'failed')),
    provenance_level TEXT NOT NULL DEFAULT 'runtime_bound',
    receipt_version TEXT NOT NULL DEFAULT 'work-receipt-v0.1',
    prompt_sha256 TEXT NOT NULL DEFAULT '',
    prompt_excerpt TEXT NOT NULL DEFAULT '',
    base_commit TEXT NOT NULL DEFAULT '',
    base_ref TEXT NOT NULL DEFAULT '',
    workspace_hash TEXT NOT NULL DEFAULT '',
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finalized_at TIMESTAMPTZ,
    outcome TEXT NOT NULL DEFAULT '',
    receipt_hash TEXT NOT NULL DEFAULT '',
    receipt JSONB,
    limits_disclosed JSONB NOT NULL DEFAULT '[]'::jsonb,
    coverage_gaps JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, turn_id)
);
CREATE INDEX IF NOT EXISTS idx_turn_receipts_session_finalized
    ON turn_receipts(session_id, finalized_at DESC NULLS LAST, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_turn_receipts_status
    ON turn_receipts(status, created_at DESC);

-- Append-only per-turn capture journal written during the turn (authorized
-- actions, tool results, context/compaction summaries). event_key makes
-- concurrent/retried capture idempotent.
CREATE TABLE IF NOT EXISTS turn_receipt_events (
    id BIGSERIAL PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    event_key TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('action', 'check', 'context', 'compaction', 'approval', 'note')),
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, turn_id, event_key)
);
CREATE INDEX IF NOT EXISTS idx_turn_receipt_events_turn
    ON turn_receipt_events(session_id, turn_id, id);
