-- Maki: task-centric chat threads.
-- Additive only; applied by initialize_runtime_schema on existing databases.

ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS thread_id UUID;
CREATE INDEX IF NOT EXISTS idx_agent_messages_thread
    ON agent_messages(thread_id) WHERE thread_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS resident_chat_threads (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    resident_session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task', 'resident')),
    title TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'working'
        CHECK (status IN ('working', 'waiting', 'done', 'failed')),
    origin_turn_id TEXT,
    unread BOOLEAN NOT NULL DEFAULT FALSE,
    opened_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_resident_chat_threads_resident
    ON resident_chat_threads(resident_session_id) WHERE kind = 'resident';
CREATE UNIQUE INDEX IF NOT EXISTS idx_resident_chat_threads_origin_turn
    ON resident_chat_threads(resident_session_id, origin_turn_id)
    WHERE kind = 'task' AND origin_turn_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_resident_chat_threads_recent
    ON resident_chat_threads(resident_session_id, updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS resident_chat_turns (
    thread_id UUID NOT NULL REFERENCES resident_chat_threads(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (thread_id, turn_id)
);
CREATE INDEX IF NOT EXISTS idx_resident_chat_turns_turn
    ON resident_chat_turns(turn_id);

CREATE TABLE IF NOT EXISTS resident_chat_messages (
    id UUID PRIMARY KEY,
    thread_id UUID NOT NULL REFERENCES resident_chat_threads(id) ON DELETE CASCADE,
    seq BIGSERIAL NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'worker', 'system')),
    kind TEXT NOT NULL DEFAULT 'message',
    content TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resident_chat_messages_thread
    ON resident_chat_messages(thread_id, seq);

CREATE TABLE IF NOT EXISTS resident_chat_folders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    resident_session_id UUID NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT 'Folder',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_resident_chat_folders_resident
    ON resident_chat_folders(resident_session_id, position, created_at);

ALTER TABLE resident_chat_threads
    ADD COLUMN IF NOT EXISTS folder_id UUID REFERENCES resident_chat_folders(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_resident_chat_threads_folder
    ON resident_chat_threads(folder_id);
