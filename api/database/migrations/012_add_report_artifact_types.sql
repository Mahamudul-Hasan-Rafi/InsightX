-- ─────────────────────────────────────────────────────────────────────────────
-- 012_add_report_artifact_types.sql
--
-- Extends chat_artifacts.artifact_type to include the two new export
-- formats produced by the NL-query agent's report-export tool loop (see
-- api/app/modules/nl_query/agent/nodes/export_tool_node.py):
--   pdf_report    — insight-narrative PDF with an embedded chart
--   excel_export  — formatted .xlsx workbook of the result rows
-- Both are stored via the SAME chat_artifacts table/MinIO bucket as the
-- existing csv/chart_spec/chart_image types (see
-- app/modules/artifacts/service.py's save_report_artifact()). Also mirrored
-- by app/db/models/artifact.py's CheckConstraint.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE chat_artifacts DROP CONSTRAINT IF EXISTS chk_artifact_type;

ALTER TABLE chat_artifacts
    ADD CONSTRAINT chk_artifact_type
    CHECK (artifact_type IN ('csv', 'chart_spec', 'chart_image', 'pdf_report', 'excel_export'));
