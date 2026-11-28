CREATE TABLE IF NOT EXISTS connector_action_receipts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    key_hash TEXT NOT NULL,
    digest TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    UNIQUE (session_id, key_hash)
);
ALTER TABLE connector_action_receipts DROP CONSTRAINT IF EXISTS connector_action_receipts_status_check;
ALTER TABLE connector_action_receipts ADD CONSTRAINT connector_action_receipts_status_check
    CHECK (status IN ('dispatching','acknowledged','confirmed','rejected','unknown'));
