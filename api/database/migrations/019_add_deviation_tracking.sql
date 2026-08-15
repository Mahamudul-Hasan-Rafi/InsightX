-- ─────────────────────────────────────────────────────────────────────────────
-- 019_add_deviation_tracking.sql
--
-- M2 — Data Deviation Detection, User Story 116892.
--
-- Adds schema-drift tracking columns so a live target-DB schema can be
-- diffed against the stored data dictionary and reconciled without ever
-- hard-deleting annotation history:
--   column_annotations.data_type        VARCHAR(255)  — last known live type
--                                                        string (e.g. "VARCHAR(50)"),
--                                                        captured by the
--                                                        deviation detector.
--                                                        type_changed is
--                                                        diffed against this.
--   column_annotations.last_verified_at TIMESTAMPTZ    — when a scan last
--                                                        confirmed this
--                                                        column's live type.
--   {table,column}_annotations.needs_review BOOLEAN    — true after
--                                                        reconciliation
--                                                        created/revived/
--                                                        retyped this row and
--                                                        an admin hasn't
--                                                        saved over it yet.
--   {table,column}_annotations.is_stale     BOOLEAN    — true if this
--                                                        table/column no
--                                                        longer exists live.
--                                                        Soft-deleted, not
--                                                        hard-deleted, by
--                                                        reconciliation.
--
-- Written to be safely re-runnable (IF NOT EXISTS everywhere), matching the
-- idempotent style of 005_add_column_pii_sensitivity.sql, so app/main.py's
-- startup migration shim can also re-issue the plain ALTER TABLE ADD COLUMN
-- statements harmlessly on every boot (see main.py's `_new_columns` list)
-- without this file ever needing to run. No CHECK constraint needed here —
-- plain booleans, not an enum like sensitivity_tag.
--
-- Mirrored by app/db/models/annotation.py — this file is the canonical DDL.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE column_annotations
    ADD COLUMN IF NOT EXISTS data_type         VARCHAR(255);

ALTER TABLE column_annotations
    ADD COLUMN IF NOT EXISTS last_verified_at  TIMESTAMPTZ;

ALTER TABLE column_annotations
    ADD COLUMN IF NOT EXISTS needs_review      BOOLEAN     NOT NULL DEFAULT FALSE;

ALTER TABLE column_annotations
    ADD COLUMN IF NOT EXISTS is_stale          BOOLEAN     NOT NULL DEFAULT FALSE;

ALTER TABLE table_annotations
    ADD COLUMN IF NOT EXISTS needs_review      BOOLEAN     NOT NULL DEFAULT FALSE;

ALTER TABLE table_annotations
    ADD COLUMN IF NOT EXISTS is_stale          BOOLEAN     NOT NULL DEFAULT FALSE;

-- Lets the reconciliation UI and the M3 context builder cheaply filter for
-- "every stale row for this datasource" / "every row needing review" without
-- a full table scan.
CREATE INDEX IF NOT EXISTS idx_tannot_stale  ON table_annotations  (datasource_id, is_stale);
CREATE INDEX IF NOT EXISTS idx_cannot_stale  ON column_annotations (datasource_id, is_stale);
CREATE INDEX IF NOT EXISTS idx_cannot_review ON column_annotations (datasource_id, needs_review);
