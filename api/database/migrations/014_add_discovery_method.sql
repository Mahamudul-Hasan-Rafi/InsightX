-- ─────────────────────────────────────────────────────────────────────────────
-- 014_add_discovery_method.sql
--
-- Knowledge-Graph schema-matching pipeline: audit-provenance column on
-- table_relationships. Every row now records HOW the relationship was
-- established — so a reviewer looking at any relationship can tell
-- whether it came from a real database FK constraint, a hand-authored
-- M2 annotation, or the automated value-overlap-verified discovery
-- pipeline (see api/app/modules/knowledge_graph/).
--
-- Idempotent: safe to run repeatedly. Following the same "IF NOT EXISTS"
-- discipline as 005_add_column_pii_sensitivity.sql / 013_create_tenant_model_config.sql.
--
-- IMPORTANT — read this before running:
-- The default value for existing rows is 'fk_constraint' because that's
-- what every previously-inserted row was — either an auto-discovered FK
-- or a hand-annotated relationship pointing at what looks like an FK.
-- The M2 manual-annotation path in api/app/modules/annotations/service.py
-- does NOT currently stamp discovery_method — it just uses the column
-- default. That's a soft-lie for those rows (should say 'manual'), but
-- backfilling that is out of scope here; the primary consumer of this
-- column is the new discovery pipeline which writes 'value_overlap_verified'
-- on every promotion.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE table_relationships
    ADD COLUMN IF NOT EXISTS discovery_method VARCHAR(50) DEFAULT 'fk_constraint';

COMMENT ON COLUMN table_relationships.discovery_method IS
    'fk_constraint | manual | value_overlap_verified — audit provenance for how this relationship was established. See api/app/modules/knowledge_graph/service.py::approve_candidate for the value_overlap_verified write path.';

-- ─────────────────────────────────────────────────────────────────────────────
-- 014_insight_query_snapshot.sql
--
-- M5 groundwork — adds a version pointer to the existing `insights` table so
-- multiple PDF versions of the same report can be tracked.
--
-- WHAT THIS DOES, AND WHAT IT DOES NOT
-- ────────────────────────────────────
-- Adds exactly one column:
--
--   insights.current_version INTEGER NOT NULL DEFAULT 1
--
-- That is the head-version pointer for a report; the actual per-version PDF
-- lives in `insight_versions` (see 015).
--
-- Explicitly NOT changed here:
--   • `pdf_object_key` / `pdf_filename` stay NOT NULL — every insight is still
--     a PDF report (the M4 design). Report versioning does not introduce a
--     "kind" discriminator; there is only one kind.
--   • No `insight_kind`, `nl_query`, `sql`, `chart_type`, `result_schema`,
--     `visualization`, `message_id` columns. An earlier iteration of this file
--     added them for a per-turn snapshot feature that was scoped out on user
--     review — versioning applies to reports, not to individual chat turns.
--
-- Existing rows keep their meaning: `current_version` defaults to 1, which is
-- what a never-versioned report has. This migration is purely additive to live
-- data, no TRUNCATE, no backfill.
--
-- FILENAME KEPT AS 014_insight_query_snapshot.sql on purpose.
-- The name is now misleading (there is no "query snapshot" here anymore), but
-- keeping the numeric prefix stable matters more than a perfect filename:
-- teammates who applied a pre-scope-reduction version of this file against
-- their DB need this same prefix to reapply cleanly, and renaming would fork
-- migration history across dev machines. The design intent lives in this
-- header, not in the filename.
--
-- Written idempotently (ADD COLUMN IF NOT EXISTS), matching
-- 013_create_tenant_model_config.sql's style. Mirrored by
-- app/db/models/insight.py — this file is the canonical, reviewable DDL.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE insights
    ADD COLUMN IF NOT EXISTS current_version INTEGER NOT NULL DEFAULT 1;