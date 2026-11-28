CREATE TABLE IF NOT EXISTS session_steering (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    position BIGINT GENERATED ALWAYS AS IDENTITY,
    session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn_owner TEXT NOT NULL,
    body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 20000)
);
CREATE INDEX IF NOT EXISTS idx_session_steering_order
    ON session_steering (session_id, position);
