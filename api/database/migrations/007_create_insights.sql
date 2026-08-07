-- ─────────────────────────────────────────────────────────────────────────────
-- 007_create_insights.sql
--
-- M4 — Create Insight / US 111863: Insight Data Model, Persistence & Save
-- from Chat Query.
--
-- Written idempotently (CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT
-- EXISTS / guarded trigger creation), matching the style of
-- 001_create_datasources.sql / 002_create_annotations.sql. Also mirrored by
-- app/main.py's startup `create_all()` (SQLAlchemy will create this table
-- automatically from app/db/models/insight.py if this migration is never
-- run manually) — this file is the canonical, reviewable DDL for it.
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS insights (
    id             UUID         NOT NULL DEFAULT gen_random_uuid(),
    tenant_id      VARCHAR(100) NOT NULL,
    user_id        VARCHAR(100) NOT NULL,

    title          VARCHAR(255) NOT NULL,
    nl_query       TEXT         NOT NULL,
    sql            TEXT         NOT NULL,

    datasource_id  UUID         NOT NULL,
    schema_name    VARCHAR(255),

    chart_type     VARCHAR(50)  NOT NULL DEFAULT 'data_table',

    -- Point-in-time result snapshot: {columns, rows, row_count, visualization}.
    -- See app/modules/insights/service.py's MAX_SNAPSHOT_ROWS for why this
    -- is capped rather than storing the complete result set.
    result_schema  JSONB        NOT NULL DEFAULT '{}'::jsonb,

    -- Optional traceability back to the originating chat turn. No FK
    -- constraint on purpose — an insight must survive its source
    -- conversation being deleted later (chat_conversations cascades
    -- message deletes; an insight is its own independent artifact once saved).
    source_conversation_id UUID,
    source_message_id      UUID,

    created_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_insights PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_insights_tenant_user ON insights (tenant_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_insights_datasource   ON insights (datasource_id, tenant_id);

-- Reuses update_updated_at_column(), defined by 001_create_datasources.sql.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_insights_updated_at'
          AND tgrelid = 'insights'::regclass
    ) THEN
        CREATE TRIGGER trg_insights_updated_at
        BEFORE UPDATE ON insights
        FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    END IF;
END $$;
