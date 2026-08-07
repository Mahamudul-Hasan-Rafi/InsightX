-- ─────────────────────────────────────────────────────────────────────────────
-- 011_insights_pdf_export.sql
--
-- Insight pivot: from "saved SQL + chart_type + result_schema snapshot" to
-- a server-generated PDF export of an entire chat conversation. Drops the
-- query-snapshot columns, renames source_conversation_id -> conversation_id
-- (now a real FK with ON DELETE SET NULL so deleting a conversation orphans
-- the insight instead of leaving a dangling reference), and adds the
-- pdf_object_key/pdf_filename/pdf_size_bytes trio that mirrors
-- 006_create_chat_artifacts.sql's object_key/filename/size_bytes pattern.
-- Also mirrored by app/db/models/insight.py and app/modules/insights/.
--
-- IDEMPOTENT BUT ONE-TIME-DESTRUCTIVE: existing insights rows predate this
-- shape and have no PDF to backfill, so the TRUNCATE below only fires the
-- FIRST time this migration runs (guarded by "does pdf_object_key already
-- exist") — re-running afterward is a safe no-op. Back up any real saved
-- insights before running this if you need to keep them.
-- ─────────────────────────────────────────────────────────────────────────────

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'insights' AND column_name = 'pdf_object_key'
    ) THEN
        TRUNCATE TABLE insights;

        ALTER TABLE insights DROP COLUMN IF EXISTS nl_query;
        ALTER TABLE insights DROP COLUMN IF EXISTS sql;
        ALTER TABLE insights DROP COLUMN IF EXISTS schema_name;
        ALTER TABLE insights DROP COLUMN IF EXISTS chart_type;
        ALTER TABLE insights DROP COLUMN IF EXISTS result_schema;
        ALTER TABLE insights DROP COLUMN IF EXISTS source_message_id;

        -- source_conversation_id -> conversation_id, and give it the
        -- ON DELETE SET NULL behavior a bare UUID column doesn't have.
        ALTER TABLE insights RENAME COLUMN source_conversation_id TO conversation_id;
        ALTER TABLE insights
            ADD CONSTRAINT fk_insights_conversation
            FOREIGN KEY (conversation_id) REFERENCES chat_conversations(id) ON DELETE SET NULL;

        ALTER TABLE insights ADD COLUMN pdf_object_key  TEXT;
        ALTER TABLE insights ADD COLUMN pdf_filename    VARCHAR(255);
        ALTER TABLE insights ADD COLUMN pdf_size_bytes  BIGINT NOT NULL DEFAULT 0;

        -- Table is empty (just truncated) so these succeed trivially.
        ALTER TABLE insights ALTER COLUMN pdf_object_key SET NOT NULL;
        ALTER TABLE insights ALTER COLUMN pdf_filename   SET NOT NULL;
    END IF;
END $$;

DROP INDEX IF EXISTS idx_insights_datasource;
CREATE INDEX IF NOT EXISTS idx_insights_conversation ON insights (conversation_id);
