-- ─────────────────────────────────────────────────────────────────────────────
-- 010_glossary_datasource_scoped.sql
--
-- M8 Tools Glossary — makes glossary terms datasource-specific instead of
-- tenant-wide: drops the free-text related_tables hint, adds a mandatory
-- datasource_id (FK to datasources, ON DELETE CASCADE), and re-scopes the
-- keyword uniqueness constraint to be per-datasource instead of per-tenant
-- (the same keyword can mean something different in two different systems).
--
-- IDEMPOTENT BUT ONE-TIME-DESTRUCTIVE: existing glossary_terms rows (from
-- before datasource_id existed) have no sensible datasource to backfill
-- automatically. The TRUNCATE below only fires the FIRST time this
-- migration runs (guarded by "does datasource_id already exist") — re-running
-- it afterward is a safe no-op and will NOT wipe out real terms added since.
-- If you already have real definitions you need to keep, back them up
-- before running this and re-add them with a datasource selected.
-- ─────────────────────────────────────────────────────────────────────────────

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'glossary_terms' AND column_name = 'datasource_id'
    ) THEN
        TRUNCATE TABLE glossary_terms;
        ALTER TABLE glossary_terms ADD COLUMN datasource_id UUID;
    END IF;
END $$;

ALTER TABLE glossary_terms DROP CONSTRAINT IF EXISTS uq_glossary_tenant_keyword;
ALTER TABLE glossary_terms DROP COLUMN IF EXISTS related_tables;

-- Safe now: either the table is empty (first run, just truncated above) or
-- datasource_id already has no NULLs (a prior run already enforced this).
ALTER TABLE glossary_terms ALTER COLUMN datasource_id SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_glossary_datasource'
    ) THEN
        ALTER TABLE glossary_terms
            ADD CONSTRAINT fk_glossary_datasource
            FOREIGN KEY (datasource_id) REFERENCES datasources(id) ON DELETE CASCADE;
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'uq_glossary_tenant_ds_keyword'
    ) THEN
        ALTER TABLE glossary_terms
            ADD CONSTRAINT uq_glossary_tenant_ds_keyword
            UNIQUE (tenant_id, datasource_id, keyword);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_glossary_datasource ON glossary_terms (datasource_id);
