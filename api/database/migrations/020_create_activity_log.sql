-- ─────────────────────────────────────────────────────────────────────────────
-- 020_create_activity_log.sql
--
-- M7 — Notifications & Alerts (Feature 107131, User Story 116900).
--
-- System-wide, append-only record of who did what and when, across every
-- module. Two consumers, both named by the story:
--   1. GET /api/v1/activity-log/ — admin-only compliance review, filterable by
--      user / action / date range.
--   2. app/modules/notifications/suspicious_activity.py — the rule engine reads
--      recent rows back to decide whether to raise a 'security_alert'
--      notification (repeated failed logins, export bursts, off-hours access).
--
-- Consumer 2 is why this is a table and not just log lines: a rule like "more
-- than 5 failed logins in 10 minutes" needs to COUNT prior events, which means
-- they have to be queryable.
--
-- WHY A SEPARATE TABLE FROM insight_audit_log
-- ───────────────────────────────────────────
-- 016_create_insight_audit_log.sql deliberately took the `insight_` prefix and
-- left the generic name free, reasoning that a system-wide audit log was a
-- separate concern that would want it later. This is that table, so it takes
-- the generic name as that migration intended.
--
-- They stay separate because they answer different questions at different
-- grains. insight_audit_log is per-insight and FK-CASCADEs with its insight —
-- delete the insight and its trail goes with it, which is correct for a
-- personal artifact's own history. This table is per-tenant, has no FK to
-- anything, and must SURVIVE the deletion of whatever it references: "user X
-- deleted datasource Y" is precisely the kind of record a compliance review
-- needs after Y is gone. Merging them would force one of those two behaviours
-- onto the other.
--
-- `details`, NOT `metadata`
-- ─────────────────────────
-- Story 116900's schema calls this column `metadata`. That name is unusable as
-- a SQLAlchemy Declarative attribute — `Base.metadata` is the MetaData registry
-- and declaring a mapped column named `metadata` raises InvalidRequestError at
-- import time. Renamed to `details`, which is also what the existing
-- insight_audit_log.details column (same free-form-JSONB-context role) is
-- already called, so the two audit tables read consistently.
--
-- RETENTION: the M7 feature description mentions a 90-day retention target.
-- Nothing is purged today — this repo has no scheduler or cron infrastructure
-- of any kind (the same reason M6's scheduled email export was never built), so
-- a retention job would have nowhere to run. Rows accumulate indefinitely. When
-- a scheduler exists, a `DELETE FROM activity_log WHERE created_at < NOW() -
-- INTERVAL '90 days'` job is all that is needed; idx_activity_log_tenant_time
-- already serves it.
--
-- Written idempotently, matching 013_create_tenant_model_config.sql's style.
-- Mirrored by app/db/models/activity_log.py — this file is the canonical,
-- reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE activity_log TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS activity_log (
    id            UUID         NOT NULL DEFAULT gen_random_uuid(),

    -- Same VARCHAR(100) tenant column shape every other module uses — the
    -- Keycloak claim / realm-fallback string, never a FK.
    tenant_id     VARCHAR(100) NOT NULL,

    -- Keycloak `sub` of the actor, plus their display name captured at write
    -- time. The name is denormalised deliberately, for the same reason
    -- insight_audit_log.performed_by_name is: an audit trail has to stay
    -- readable after the actor is renamed or removed from the realm.
    user_id       VARCHAR(100) NOT NULL,
    user_name     VARCHAR(255),

    action        VARCHAR(40)  NOT NULL,

    -- What the action was performed ON, when that is meaningful. Free-form
    -- strings rather than FKs precisely because this table must outlive the
    -- rows it points at (see the header). Both NULL for actions with no
    -- object, e.g. 'login'.
    resource_type VARCHAR(50),
    resource_id   VARCHAR(255),

    -- 45 chars is the longest possible IPv6 text form (an IPv4-mapped address
    -- like ffff:ffff:...:255.255.255.255). Nullable: the value comes from the
    -- request, so background/system-originated events have none.
    ip_address    VARCHAR(45),

    -- Free-form per-action context, e.g. {"engine": "postgresql"} for a
    -- datasource create or {"format": "pdf"} for an export. JSONB rather than
    -- sparse typed columns because the shape differs per action and is only
    -- ever read back for display, never filtered on. Named `details`, not
    -- `metadata` — see the header.
    details       JSONB,

    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_activity_log   PRIMARY KEY (id),
    CONSTRAINT chk_al_action     CHECK (action IN (
        'login', 'login_failed', 'logout',
        'query_executed',
        'datasource_created', 'datasource_deleted',
        'insight_created', 'insight_shared', 'export_downloaded'
    ))
);

-- Primary access pattern: GET /api/v1/activity-log/ unfiltered, newest first,
-- and the date-range filter. Also the index a future 90-day purge would use.
CREATE INDEX IF NOT EXISTS idx_activity_log_tenant_time
    ON activity_log (tenant_id, created_at DESC);

-- The suspicious-activity rule engine's hot path: "how many rows of action X
-- in this tenant since timestamp T". Runs on every logged action, so it earns
-- its own index despite the write cost on an append-only table.
CREATE INDEX IF NOT EXISTS idx_activity_log_tenant_action_time
    ON activity_log (tenant_id, action, created_at DESC);

-- The per-user filter on the admin review page, and the per-user variants of
-- the rules (e.g. failed logins by one account rather than tenant-wide).
CREATE INDEX IF NOT EXISTS idx_activity_log_tenant_user_time
    ON activity_log (tenant_id, user_id, created_at DESC);
