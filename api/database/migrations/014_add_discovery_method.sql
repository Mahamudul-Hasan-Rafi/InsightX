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
