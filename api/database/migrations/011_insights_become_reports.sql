-- ─────────────────────────────────────────────────────────────────────────────
-- 011_insights_become_reports.sql
--
-- M4 — "Save as Insight" now generates a whole-conversation PDF report
-- (via the narrative LLM + reportlab — see app/core/report_generator.py)
-- instead of snapshotting one query. This is a full reshape of the table:
-- drops nl_query/sql/schema_name/chart_type/result_schema/source_message_id,
-- renames source_conversation_id -> conversation_id (now mandatory at the
-- API layer, nullable at the DB layer for ON DELETE SET NULL), and adds
-- pdf_object_key/pdf_filename/pdf_size_bytes.
--
-- IDEMPOTENT BUT ONE-TIME-DESTRUCTIVE: existing insights rows (single-query
-- snapshots) have no PDF to backfill — there's nothing sensible to convert
-- them into. The TRUNCATE below only fires the FIRST time this migration
-- runs (guarded by "does pdf_object_key already exist") — re-running it
-- afterward is a safe no-op and will NOT wipe out real reports generated
-- since. If you have saved insights you want to keep some record of,
-- export them before running this.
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
