-- ─────────────────────────────────────────────────────────────────────────────
-- 005b_create_chat_sessions.sql
--
-- Chat session tables (M3): chat_conversations + chat_messages.
--
-- WHY THIS FILE EXISTS (and why the odd "005b" number)
-- ────────────────────────────────────────────────────
-- These two tables historically had NO numbered migration — in the pre-Alembic
-- era they were created implicitly by app/main.py's startup
-- Base.metadata.create_all() from app/db/models/chat.py, so nobody ever wrote
-- the SQL. Once create_all() stopped running for PostgreSQL (the Alembic pivot),
-- a fresh `alembic upgrade head` had no way to create them — and worse,
-- 006_create_chat_artifacts.sql declares a FOREIGN KEY to chat_conversations,
-- so a fresh build failed outright. This file closes that gap.
--
-- The "005b" prefix (rather than the next free number) is deliberate: the
-- baseline replays these files in sorted filename order, and chat_conversations
-- MUST exist before 006 runs. "005b" sorts after 005_… and before 006_…, which
-- is exactly the slot these tables need.
--
-- The DDL below mirrors app/db/models/chat.py exactly (column types, nullability,
-- server defaults, index names) so a freshly-built database is identical to what
-- create_all() produced in production — and so `alembic revision --autogenerate`
-- sees no drift against the ORM. Written idempotently (IF NOT EXISTS), matching
-- 001_create_datasources.sql's style, so it is a harmless no-op on any database
-- that already has these tables.
-- ─────────────────────────────────────────────────────────────────────────────

-- ── chat_conversations ───────────────────────────────────────────────────────
-- One conversation per user session on a datasource + schema. Note: id/title
-- have Python-side defaults in the ORM (uuid4 / "New conversation"), NOT server
-- defaults, so no DEFAULT is emitted here — the application always supplies them.
-- datasource_id is a plain UUID column (the ORM declares no FK on it).
CREATE TABLE IF NOT EXISTS chat_conversations (
    id             UUID         NOT NULL,
    datasource_id  UUID         NOT NULL,
    schema_name    VARCHAR(255) NOT NULL,
    tenant_id      VARCHAR(100) NOT NULL,
    user_id        VARCHAR(100) NOT NULL,
    title          VARCHAR(255) NOT NULL,
    created_at     TIMESTAMP    NOT NULL DEFAULT now(),
    updated_at     TIMESTAMP    NOT NULL DEFAULT now(),

    CONSTRAINT pk_chat_conversations PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_conv_tenant_user ON chat_conversations (tenant_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_conv_datasource  ON chat_conversations (datasource_id, tenant_id);


-- ── chat_messages ────────────────────────────────────────────────────────────
-- Individual turns. Assistant-only fields are nullable (NULL for user turns).
-- narrative_summary + visualization are also (idempotently) re-added by the
-- baseline's lifespan-shim block; creating them here makes that a no-op.
CREATE TABLE IF NOT EXISTS chat_messages (
    id                UUID        NOT NULL,
    conversation_id   UUID        NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
    role              VARCHAR(20) NOT NULL,   -- "user" | "assistant"
    content           TEXT        NOT NULL,

    -- Assistant-only fields (NULL for user messages)
    intent            VARCHAR(50),
    sql               TEXT,
    columns           TEXT[],
    rows              TEXT,                    -- JSON-encoded list[list]
    row_count         INTEGER,
    exec_ms           INTEGER,
    tables_used       TEXT[],
    query_id          UUID,                    -- soft FK to nl_query_history.id (no constraint by design)
    error_message     TEXT,
    narrative_summary TEXT,
    visualization     JSONB,

    created_at        TIMESTAMP   NOT NULL DEFAULT now(),

    CONSTRAINT pk_chat_messages PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_msg_conversation ON chat_messages (conversation_id, created_at);
