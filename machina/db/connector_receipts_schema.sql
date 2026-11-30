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
-- Guarded so a second boot is a no-op (no ACCESS EXCLUSIVE revalidation).
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'connector_action_receipts_status_check'
          AND conrelid = 'connector_action_receipts'::regclass
          AND pg_get_constraintdef(oid) = 'CHECK ((status = ANY (ARRAY[''dispatching''::text, ''acknowledged''::text, ''confirmed''::text, ''rejected''::text, ''unknown''::text])))'
    ) THEN
        ALTER TABLE connector_action_receipts DROP CONSTRAINT IF EXISTS connector_action_receipts_status_check;
        ALTER TABLE connector_action_receipts ADD CONSTRAINT connector_action_receipts_status_check
            CHECK (status IN ('dispatching','acknowledged','confirmed','rejected','unknown'));
    END IF;
END $$;
