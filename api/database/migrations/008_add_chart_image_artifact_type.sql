-- ─────────────────────────────────────────────────────────────────────────────
-- 008_add_chart_image_artifact_type.sql
--
-- Adds 'chart_image' (a client-rendered PNG of a chart — see
-- web/lib/utils/chart-image.utils.ts and api/app/modules/artifacts/
-- router.py's POST /chart-image — alongside the existing 'chart_spec' JSON)
-- to chat_artifacts.artifact_type. Widens the existing CHECK constraint from
-- 006_create_chat_artifacts.sql; installations created fresh already get
-- the widened constraint directly from that file.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE chat_artifacts DROP CONSTRAINT IF EXISTS chk_artifact_type;
ALTER TABLE chat_artifacts ADD CONSTRAINT chk_artifact_type
    CHECK (artifact_type IN ('csv', 'chart_spec', 'chart_image'));
