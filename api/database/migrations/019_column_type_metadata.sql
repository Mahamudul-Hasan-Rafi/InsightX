-- ─────────────────────────────────────────────────────────────────────────────
-- 019_column_type_metadata.sql
--
-- B3 — persist physical column metadata (type, nullability, key role) so the
-- DDL handed to the SQL-generation model describes the columns properly.
--
-- WHY
-- ───
-- build_schema_context() renders the LLM's CREATE TABLE context from
-- `column_annotations`, which until now stored only a name and an optional
-- human description. The model therefore saw:
--
--     CREATE TABLE EKYC.applicant (
--         hire_date   -- date of joining
--         status
--     );
--
-- with NO types. It could not know `hire_date` is a DATE (so date arithmetic
-- and casts were guesswork), that `status` is VARCHAR(1) rather than a number,
-- or which column is the primary key it should join on. Baseline failures in
-- exactly those categories (ORA-00932 on an INTERVAL subtraction, a comparison
-- against the wrong literal type) trace back to this missing information.
--
-- The values are introspected from the target database, not authored by users,
-- and are refreshed on every annotation save / re-index.
-- Written idempotently, matching 001_create_datasources.sql's style.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS data_type      VARCHAR(100);
ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS is_nullable    BOOLEAN;
ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS is_primary_key BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS is_foreign_key BOOLEAN NOT NULL DEFAULT FALSE;

-- Deliberately nullable with no backfill default: NULL means "not yet
-- introspected" and is rendered as an explicit marker in the DDL rather than
-- silently omitted, so an un-backfilled column is visible instead of looking
-- like a typeless one.
COMMENT ON COLUMN column_annotations.data_type IS
  'Physical column type from the source DB (e.g. NUMBER(18), VARCHAR2(255), DATE). NULL = not yet introspected.';
