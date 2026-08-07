-- ─────────────────────────────────────────────────────────────────────────────
-- 005_add_column_pii_sensitivity.sql
--
-- M2 — Data Dictionary Generation / US 111857 extension.
--
-- Adds the two data-governance columns to column_annotations:
--   pii_flag         BOOLEAN      — "does this column contain PII?"
--   sensitivity_tag  VARCHAR(20)  — public | internal | confidential | restricted
--
-- Written to be safely re-runnable (IF NOT EXISTS everywhere, and the CHECK
-- constraint is only added if it doesn't already exist) so it matches the
-- idempotent style of 001_create_datasources.sql / 002_create_annotations.sql,
-- and so app/main.py's startup migration shim can also re-issue the plain
-- ALTER TABLE ADD COLUMN statements harmlessly on every boot (see main.py's
-- `_new_columns` list) without this file ever needing to run.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE column_annotations
    ADD COLUMN IF NOT EXISTS pii_flag        BOOLEAN     NOT NULL DEFAULT FALSE;

ALTER TABLE column_annotations
    ADD COLUMN IF NOT EXISTS sensitivity_tag VARCHAR(20);

-- CHECK constraints have no "IF NOT EXISTS" shorthand in Postgres, so guard
-- it manually the same way 002_create_annotations.sql guards its triggers.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'chk_column_sensitivity_tag'
    ) THEN
        ALTER TABLE column_annotations
            ADD CONSTRAINT chk_column_sensitivity_tag
            CHECK (sensitivity_tag IN ('public', 'internal', 'confidential', 'restricted'));
    END IF;
END $$;

-- Lets the M3 prompt-context builder cheaply fetch "every PII column for this
-- datasource" without a full table scan (see context_builder.py's schema
-- context assembly, which should instruct the LLM to exclude PII columns).
CREATE INDEX IF NOT EXISTS idx_cannot_pii ON column_annotations (datasource_id, pii_flag);
