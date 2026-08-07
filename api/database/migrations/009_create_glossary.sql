-- ─────────────────────────────────────────────────────────────────────────────
-- 008_create_glossary.sql
--
-- M8 — Tools Glossary (partial implementation). See app/db/models/glossary.py
-- for the full field-by-field rationale.
--
-- Written idempotently, matching 001_create_datasources.sql's style. Also
-- mirrored by app/main.py's startup create_all() from
-- app/db/models/glossary.py — this file is the canonical, reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE glossary_terms TO <your_api_db_user>;
-- (This bit InsightX before — see chat_artifacts/insights, which needed the
-- same grant after being created by a different Postgres role than the one
-- the API actually connects as.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS glossary_terms (
    id              UUID         NOT NULL DEFAULT gen_random_uuid(),
    tenant_id       VARCHAR(100) NOT NULL,

    keyword         VARCHAR(100) NOT NULL,
    long_form       VARCHAR(255),
    description     TEXT         NOT NULL,
    category        VARCHAR(50),

    -- Soft hint list of table names this term relates to — see
    -- app/db/models/glossary.py's comment on why this isn't a hard FK.
    related_tables  JSONB        NOT NULL DEFAULT '[]'::jsonb,

    last_applied_at TIMESTAMPTZ,

    created_by      VARCHAR(100) NOT NULL,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_glossary_terms PRIMARY KEY (id),
    CONSTRAINT uq_glossary_tenant_keyword UNIQUE (tenant_id, keyword)
);

CREATE INDEX IF NOT EXISTS idx_glossary_tenant ON glossary_terms (tenant_id);

-- Reuses update_updated_at_column(), defined by 001_create_datasources.sql.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_glossary_terms_updated_at'
          AND tgrelid = 'glossary_terms'::regclass
    ) THEN
        CREATE TRIGGER trg_glossary_terms_updated_at
        BEFORE UPDATE ON glossary_terms
        FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    END IF;
END $$;
