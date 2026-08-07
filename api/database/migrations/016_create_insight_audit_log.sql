-- ─────────────────────────────────────────────────────────────────────────────
-- 016_create_insight_audit_log.sql
--
-- M5 — Insight History & Versioning (Feature 107129, User Story 115257).
--
-- Append-only record of every state-changing action taken on an insight.
-- Story 115257's acceptance criteria name the restore case specifically —
-- "audit_log table records: action=restore, insight_id, restored_version,
-- performed_by, timestamp" — but scoping the table to restores alone would
-- make it useless for the compliance review the story is actually about. So
-- every mutation is recorded: create, update, new_version, restore, share,
-- revoke_share, export, delete.
--
-- Two edit-shaped actions live side by side on purpose:
--   'update'      — metadata-only, currently just a title rename via
--                    PATCH /api/v1/insights/{id}. Does NOT bump the version;
--                    the PDF content is unchanged.
--   'new_version' — POST /api/v1/insights/{id}/versions regenerated the PDF
--                    from the current conversation and it became the head.
--                    Row's `details` records the new version_number.
--
-- NAMED `insight_audit_log`, NOT `audit_log`
-- ─────────────────────────────────────────
-- The story says "audit_log". That name is claimed here with an `insight_`
-- prefix on purpose: M10 (Auth & RBAC) has its own, entirely separate
-- "audit log for authentication events" in its feature scope, and this
-- codebase currently has NO audit infrastructure of any kind (the only
-- append-only precedent is nl_query_history). Taking the bare `audit_log`
-- name for one module's events would force M10 to either share a table with
-- an unrelated schema or pick a worse name later.
--
-- WHY A SEPARATE TABLE FROM insight_versions
-- ──────────────────────────────────────────
-- They answer different questions. insight_versions answers "what did this
-- insight look like at version N" — it holds content. This table answers "who
-- did what, when" — it holds events, including ones that produce no new
-- version at all (share, revoke, export, delete). A share link being revoked
-- is an auditable act with no content change; a version row would be the wrong
-- shape for it.
--
-- RETENTION: rows survive the insight itself only if you drop the FK. As
-- written, `ON DELETE CASCADE` means deleting an insight also erases its audit
-- trail. That is the correct default for a per-user personal artifact in a
-- system with no legal-hold requirement yet — but if compliance later requires
-- surviving deletion records, change this FK to `ON DELETE SET NULL`, make
-- insight_id nullable, and add a denormalised insight_title column so the
-- orphaned rows stay readable.
--
-- Written idempotently, matching 013_create_tenant_model_config.sql's style.
-- Mirrored by app/db/models/insight_audit.py — this file is the canonical,
-- reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE insight_audit_log TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS insight_audit_log (
    id                UUID         NOT NULL DEFAULT gen_random_uuid(),

    insight_id        UUID         NOT NULL,

    -- Denormalised from the parent insight. Unlike insight_versions (which
    -- reaches tenant scoping through its insight), this table is queried
    -- directly for tenant-wide compliance review, so it carries its own
    -- tenant_id to keep that query a single indexed scan.
    tenant_id         VARCHAR(100) NOT NULL,

    action            VARCHAR(30)  NOT NULL,

    -- Only populated for action='restore' — the version number that was
    -- restored FROM. Named exactly as Story 115257's AC specifies.
    restored_version  INTEGER,

    -- Free-form per-action context, e.g. {"format": "xlsx"} for an export,
    -- {"visibility": "public", "token": "..."} for a share. JSONB rather than
    -- a set of sparse typed columns because the shape differs per action and
    -- is only ever read back for display, never filtered on.
    details           JSONB,

    -- Keycloak `sub` plus display name captured at write time. The name is
    -- denormalised deliberately — an audit trail must stay readable after the
    -- actor is renamed or removed from the realm. Same reasoning as
    -- insight_versions.created_by_name.
    performed_by      VARCHAR(100) NOT NULL,
    performed_by_name VARCHAR(255),

    created_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_insight_audit_log      PRIMARY KEY (id),
    CONSTRAINT chk_ial_action            CHECK (action IN (
        'create', 'update', 'new_version', 'restore',
        'share', 'revoke_share', 'export', 'delete'
    )),
    CONSTRAINT fk_insight_audit_insight  FOREIGN KEY (insight_id)
        REFERENCES insights (id) ON DELETE CASCADE
);

-- Primary access pattern: GET /api/v1/insights/{id}/audit-log, newest first.
CREATE INDEX IF NOT EXISTS idx_insight_audit_insight
    ON insight_audit_log (insight_id, created_at DESC);

-- Secondary: tenant-wide compliance review across all insights.
CREATE INDEX IF NOT EXISTS idx_insight_audit_tenant
    ON insight_audit_log (tenant_id, created_at DESC);