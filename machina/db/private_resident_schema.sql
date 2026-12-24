-- Maki private resident boundaries: receipts, budget envelopes, encrypted vault
-- metadata, channel pairing/scopes/outbox, voice preferences, Web Push.
-- Additive only; applied by initialize_runtime_schema on existing databases.
-- No plaintext secrets belong in these tables: channel secrets and outbox
-- bodies live in the encrypted local vault and are referenced by opaque ids.

-- ─── Tamper-evident resident receipts (append-only hash chain per profile) ───
CREATE TABLE IF NOT EXISTS resident_receipts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    profile_key TEXT NOT NULL DEFAULT 'default',
    seq BIGINT NOT NULL CHECK (seq >= 1),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    kind TEXT NOT NULL,
    action TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    session_id UUID,
    grant_id UUID,
    approval_id TEXT,
    approval_digest TEXT NOT NULL DEFAULT '',
    budget_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    action_detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    artifact_hash TEXT NOT NULL DEFAULT '',
    artifact_size BIGINT NOT NULL DEFAULT 0 CHECK (artifact_size >= 0),
    outcome TEXT NOT NULL DEFAULT '',
    limits_disclosed JSONB NOT NULL DEFAULT '[]'::jsonb,
    redaction JSONB NOT NULL DEFAULT '{}'::jsonb,
    provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    payload_hash TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    chain_hash TEXT NOT NULL,
    signature TEXT NOT NULL DEFAULT '',
    signature_status TEXT NOT NULL DEFAULT 'unsigned-local'
        CHECK (signature_status IN ('unsigned-local', 'signed-local')),
    signer_key_id TEXT NOT NULL DEFAULT '',
    source_ref TEXT NOT NULL DEFAULT '',
    UNIQUE (profile_key, seq)
);
CREATE INDEX IF NOT EXISTS idx_resident_receipts_recent
    ON resident_receipts(profile_key, seq DESC);
CREATE INDEX IF NOT EXISTS idx_resident_receipts_kind
    ON resident_receipts(profile_key, kind, seq DESC);
CREATE INDEX IF NOT EXISTS idx_resident_receipts_approval
    ON resident_receipts(profile_key, approval_id) WHERE approval_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_resident_receipts_source
    ON resident_receipts(profile_key, source_ref) WHERE source_ref <> '';

-- ─── Hard per-day budget envelopes, reservations, and cooldowns ─────────────
CREATE TABLE IF NOT EXISTS resident_budgets (
    profile_key TEXT PRIMARY KEY REFERENCES resident_profile(profile_key) ON DELETE CASCADE,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    daily_tokens BIGINT NOT NULL DEFAULT 200000 CHECK (daily_tokens >= 0),
    daily_cost_micros BIGINT NOT NULL DEFAULT 2000000 CHECK (daily_cost_micros >= 0),
    daily_actions INT NOT NULL DEFAULT 500 CHECK (daily_actions >= 0),
    daily_storage_bytes BIGINT NOT NULL DEFAULT 67108864 CHECK (daily_storage_bytes >= 0),
    cooldown_seconds INT NOT NULL DEFAULT 0 CHECK (cooldown_seconds BETWEEN 0 AND 86400),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS resident_budget_usage (
    profile_key TEXT NOT NULL DEFAULT 'default',
    day DATE NOT NULL,
    tokens BIGINT NOT NULL DEFAULT 0 CHECK (tokens >= 0),
    cost_micros BIGINT NOT NULL DEFAULT 0 CHECK (cost_micros >= 0),
    actions INT NOT NULL DEFAULT 0 CHECK (actions >= 0),
    storage_bytes BIGINT NOT NULL DEFAULT 0 CHECK (storage_bytes >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (profile_key, day)
);

CREATE TABLE IF NOT EXISTS resident_budget_reservations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    profile_key TEXT NOT NULL DEFAULT 'default',
    day DATE NOT NULL,
    kind TEXT NOT NULL,
    action_key TEXT NOT NULL DEFAULT '',
    tokens BIGINT NOT NULL DEFAULT 0 CHECK (tokens >= 0),
    cost_micros BIGINT NOT NULL DEFAULT 0 CHECK (cost_micros >= 0),
    actions INT NOT NULL DEFAULT 0 CHECK (actions >= 0),
    storage_bytes BIGINT NOT NULL DEFAULT 0 CHECK (storage_bytes >= 0),
    status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'settled', 'released')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    settled_at TIMESTAMPTZ,
    actual_tokens BIGINT,
    actual_cost_micros BIGINT,
    actual_storage_bytes BIGINT
);
CREATE INDEX IF NOT EXISTS idx_resident_budget_reservations_day
    ON resident_budget_reservations(profile_key, day, created_at DESC);

CREATE TABLE IF NOT EXISTS resident_cooldowns (
    profile_key TEXT NOT NULL DEFAULT 'default',
    action_key TEXT NOT NULL,
    next_allowed_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (profile_key, action_key)
);

-- Link personal cycles to their durable unified budget reservation.
ALTER TABLE resident_life_runs ADD COLUMN IF NOT EXISTS budget_reservation_id UUID;

-- ─── Channels: pairing, sender allowlist/scopes, replay/idempotency, outbox ──
CREATE TABLE IF NOT EXISTS resident_channels (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    profile_key TEXT NOT NULL DEFAULT 'default',
    kind TEXT NOT NULL CHECK (kind IN ('email', 'slack', 'telegram', 'webhook')),
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'revoked')),
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    rate_limit_per_minute INT NOT NULL DEFAULT 20
        CHECK (rate_limit_per_minute BETWEEN 1 AND 600),
    max_message_bytes INT NOT NULL DEFAULT 4096
        CHECK (max_message_bytes BETWEEN 1 AND 65536),
    max_attachment_bytes INT NOT NULL DEFAULT 0
        CHECK (max_attachment_bytes BETWEEN 0 AND 8388608),
    cooldown_seconds INT NOT NULL DEFAULT 0
        CHECK (cooldown_seconds BETWEEN 0 AND 86400),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_resident_channels_name
    ON resident_channels(profile_key, lower(name)) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS resident_channel_pairings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id UUID NOT NULL REFERENCES resident_channels(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL UNIQUE,
    sender TEXT NOT NULL,
    scopes JSONB NOT NULL DEFAULT '["read"]'::jsonb,
    label TEXT NOT NULL DEFAULT '',
    max_uses INT NOT NULL DEFAULT 1 CHECK (max_uses BETWEEN 1 AND 10),
    uses INT NOT NULL DEFAULT 0 CHECK (uses >= 0),
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resident_channel_pairings_channel
    ON resident_channel_pairings(channel_id, created_at DESC);

CREATE TABLE IF NOT EXISTS resident_channel_senders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id UUID NOT NULL REFERENCES resident_channels(id) ON DELETE CASCADE,
    sender TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    scopes JSONB NOT NULL DEFAULT '["read"]'::jsonb,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    pairing_id UUID REFERENCES resident_channel_pairings(id) ON DELETE SET NULL,
    paired_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel_id, sender)
);

CREATE TABLE IF NOT EXISTS resident_channel_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id UUID NOT NULL REFERENCES resident_channels(id) ON DELETE CASCADE,
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    external_id TEXT NOT NULL,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL DEFAULT '',
    body_hash TEXT NOT NULL,
    bytes INT NOT NULL DEFAULT 0 CHECK (bytes >= 0),
    status TEXT NOT NULL DEFAULT 'received',
    receipt_id UUID,
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel_id, direction, external_id)
);
CREATE INDEX IF NOT EXISTS idx_resident_channel_messages_recent
    ON resident_channel_messages(channel_id, created_at DESC);

CREATE TABLE IF NOT EXISTS resident_channel_outbox (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id UUID NOT NULL REFERENCES resident_channels(id) ON DELETE CASCADE,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    body_hash TEXT NOT NULL,
    body_ref TEXT NOT NULL,
    approval_id TEXT NOT NULL UNIQUE,
    approval_digest TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval'
        CHECK (status IN ('pending_approval', 'approved', 'sending', 'sent', 'failed',
                          'unknown', 'denied', 'cancelled')),
    approved_by TEXT NOT NULL DEFAULT '',
    approved_at TIMESTAMPTZ,
    error TEXT NOT NULL DEFAULT '',
    transport_id TEXT NOT NULL DEFAULT '',
    receipt_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    UNIQUE (channel_id, idempotency_key)
);

-- ─── Local voice preferences (audio never stored server-side) ───────────────
CREATE TABLE IF NOT EXISTS resident_voice_settings (
    profile_key TEXT PRIMARY KEY REFERENCES resident_profile(profile_key) ON DELETE CASCADE,
    output_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    push_to_talk BOOLEAN NOT NULL DEFAULT TRUE,
    reduced_motion BOOLEAN NOT NULL DEFAULT FALSE,
    privacy_indicator BOOLEAN NOT NULL DEFAULT TRUE,
    voice_id TEXT NOT NULL DEFAULT '',
    rate DOUBLE PRECISION NOT NULL DEFAULT 0.5 CHECK (rate >= 0.2 AND rate <= 3.0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ─── Web Push subscriptions (no external network calls here) ────────────────
CREATE TABLE IF NOT EXISTS resident_push_subscriptions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id UUID NOT NULL REFERENCES client_devices(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_resident_push_subscriptions_device
    ON resident_push_subscriptions(device_id) WHERE revoked_at IS NULL;
