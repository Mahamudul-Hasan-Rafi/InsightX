-- ─────────────────────────────────────────────────────────────────────────────
-- 019_create_notifications.sql
--
-- M7 — Notifications & Alerts (Feature 107131, User Stories 116898 / 116899 / 116900).
--
-- One in-app notification. Every M7 notification type shares this table rather
-- than getting its own, because the drawer renders them in a single merged,
-- time-ordered feed and the only per-type difference is which icon/tint the
-- frontend picks and where clicking it deep-links to.
--
-- TYPES
-- ─────
--   'schema_drift'   — M2 deviation detection found DDL drift in a datasource
--                      (User Story 116898). payload carries datasource_id /
--                      schema_name / counts so the row deep-links to the
--                      dictionary view for that schema.
--   'insight_ready'  — a long-running chat query finished successfully
--                      (User Story 116899). payload carries conversation_id
--                      and message_id so the row deep-links to
--                      /insight?chat={conversation_id}.
--   'insight_failed' — the same, but the pipeline errored.
--   'security_alert' — the suspicious-activity rule engine fired
--                      (User Story 116900). payload carries the rule name and
--                      the evidence counts.
--
-- BROADCAST ROWS: user_id IS NULL
-- ───────────────────────────────
-- Story 116898 specifies `user_id` as "nullable = broadcast to all admins".
-- That is implemented as a READ-TIME filter, not a fan-out write: one NULL-user
-- row is inserted, and app/modules/notifications/service.py includes those rows
-- in a caller's feed only when the caller holds the `insightx-admin` realm role.
--
-- The alternative — inserting one row per admin — is not possible in this
-- codebase: identity comes exclusively from the caller's Keycloak JWT and there
-- is no users table or user mirror anywhere in app/db/models/, so the set of
-- admins simply cannot be enumerated at write time. (app/core/keycloak_roles.py
-- talks to Keycloak's Admin API, but only to PUBLISH roles, never to list role
-- members.) The NULL-user sentinel is the only design consistent with that.
--
-- KNOWN TRADE-OFF of that choice: `is_read` lives on the row, exactly as the
-- story's schema specifies, so one admin marking a broadcast row read marks it
-- read for every admin. Per-viewer read state would need a second
-- notification_reads(notification_id, user_id) table, which the story does not
-- ask for and which is not worth it at this deployment's admin count. Revisit
-- if broadcast volume or the admin roster ever grows.
--
-- WHY NOT REUSE insight_audit_log: that table records what HAPPENED to one
-- insight, for compliance review. This table records what a USER still needs to
-- SEE, and carries mutable per-user state (is_read). Different lifetime,
-- different consumer, different shape.
--
-- Written idempotently, matching 013_create_tenant_model_config.sql's style.
-- Mirrored by app/db/models/notification.py — this file is the canonical,
-- reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE notifications TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS notifications (
    id            UUID         NOT NULL DEFAULT gen_random_uuid(),

    -- Same VARCHAR(100) tenant column shape every other module uses — the
    -- Keycloak claim / realm-fallback string, never a FK.
    tenant_id     VARCHAR(100) NOT NULL,

    -- Keycloak `sub` of the recipient. NULL = broadcast to this tenant's
    -- admins (see the header). Deliberately not a FK — there is no users table.
    user_id       VARCHAR(100),

    type          VARCHAR(30)  NOT NULL,

    title         VARCHAR(255) NOT NULL,
    message       TEXT,

    -- Per-type context the frontend needs to build a deep-link, e.g.
    -- {"conversation_id": "...", "message_id": "..."} for insight_ready, or
    -- {"datasource_id": "...", "schema_name": "..."} for schema_drift. JSONB
    -- rather than sparse typed columns because the shape differs per type and
    -- is only ever read back for display/linking, never filtered on.
    payload       JSONB,

    is_read       BOOLEAN      NOT NULL DEFAULT FALSE,

    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_notifications  PRIMARY KEY (id),
    CONSTRAINT chk_notif_type    CHECK (type IN (
        'schema_drift', 'insight_ready', 'insight_failed', 'security_alert'
    ))
);

-- Primary access pattern: GET /api/v1/notifications/, newest first, scoped to
-- one tenant. The recipient filter (user_id = me OR user_id IS NULL) is an OR,
-- so it can't be the leading index column — tenant + time ordering is what
-- actually keeps this query cheap.
CREATE INDEX IF NOT EXISTS idx_notifications_tenant_time
    ON notifications (tenant_id, created_at DESC);

-- Secondary: the unread-count badge, polled far more often than the list
-- itself is opened. Narrower than the index above so the count can be served
-- without touching the heap rows.
CREATE INDEX IF NOT EXISTS idx_notifications_unread
    ON notifications (tenant_id, user_id, is_read);
