-- Remote/mobile devices and durable turn event replay.
-- Additive only; applied by initialize_runtime_schema on existing databases.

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

-- Semantic turn events for replay after a reconnect. seq is monotonic per
-- session (allocated under the session row lock), so a client can resume with
-- ?after=<last seen seq> without gaps or duplicates.
CREATE TABLE IF NOT EXISTS turn_events (
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq BIGINT NOT NULL,
    turn_id TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, seq)
);
CREATE TABLE IF NOT EXISTS turn_event_cursors (
    session_id UUID PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    next_seq BIGINT NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS a2a_messages (
    message_id TEXT PRIMARY KEY,
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    claim_token UUID NOT NULL DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_a2a_messages_session ON a2a_messages(session_id);
ALTER TABLE a2a_messages ADD COLUMN IF NOT EXISTS claim_token UUID NOT NULL
    DEFAULT gen_random_uuid();
CREATE INDEX IF NOT EXISTS idx_turn_events_turn
    ON turn_events(session_id, turn_id);
