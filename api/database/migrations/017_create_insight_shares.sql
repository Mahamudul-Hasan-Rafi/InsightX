-- ─────────────────────────────────────────────────────────────────────────────
-- 017_create_insight_shares.sql
--
-- M6 — Export Insight (Feature 107130, User Stories 115259 + 115260).
--
-- A revocable, optionally-expiring share token for one insight. Backs BOTH the
-- shareable-link story (115259) and the embed/iframe story (115260) — 115260's
-- acceptance criteria state outright that it "reuses the insight_shares model
-- from the shareable-link story", so there is one token per share and the
-- /share/{token} page and /embed/{token} widget are two renderings of it.
--
-- SECURITY POSTURE — READ THIS
-- ────────────────────────────
-- visibility='public' means genuinely ANONYMOUS: anyone holding the URL can
-- read the insight without an InsightX session. That is exactly what Story
-- 115259's AC requires ("Public links are viewable by anyone with the URL"),
-- and it was explicitly confirmed as the intended posture for this banking
-- deployment before implementation. The controls that make it acceptable:
--
--   1. share_token is 43 chars of secrets.token_urlsafe(32) — 256 bits of
--      entropy. Not guessable, not enumerable.
--   2. revoked_at is checked on EVERY resolution, so a leaked link is killable
--      instantly and permanently.
--   3. expires_at lets a share be time-boxed at creation.
--   4. Resolution is centralised in ONE function
--      (app/modules/insights/share_service.py::resolve_share) that applies
--      revocation → expiry → visibility in that order. No public endpoint
--      re-implements those checks.
--
-- CAVEAT on point 2 — "instantly and permanently" is true for the TOKEN:
-- resolve_share() stops returning the insight the moment revoked_at is set,
-- so a revoked token can never mint a NEW presigned PDF URL. It does NOT
-- retroactively invalidate a presigned URL already handed to a viewer's
-- browser before revocation — that URL is a bare MinIO signature, valid
-- against MinIO directly for up to minio_presigned_url_expiry_seconds
-- (1hr default) regardless of this row's state, since MinIO has no
-- knowledge of insight_shares. See app/modules/public_share/service.py::
-- get_public_view's docstring for the full explanation. Accepted tradeoff
-- of normal presigned-URL behaviour, not a bug.
--
-- visibility='private' additionally requires the viewer to be authenticated
-- AND for their token email to appear in allowed_emails.
--
-- SOFT REVOKE, NEVER DELETE. A revoked share keeps its row so the audit trail
-- in insight_audit_log stays joinable and "this token was revoked on DATE by
-- PERSON" remains answerable. DELETE /share/{token} sets revoked_at; it does
-- not remove the row.
--
-- Written idempotently, matching 013_create_tenant_model_config.sql's style.
-- Mirrored by app/db/models/insight_share.py — this file is the canonical,
-- reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE insight_shares TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS insight_shares (
    id                       UUID         NOT NULL DEFAULT gen_random_uuid(),

    -- CASCADE: a share link to a deleted insight is dead weight, and leaving
    -- orphaned tokens resolvable would be a security bug, not a feature.
    insight_id               UUID         NOT NULL,

    -- Denormalised from the parent insight so the public resolution path can
    -- scope its lookup without joining through `insights` on every anonymous
    -- request.
    tenant_id                VARCHAR(100) NOT NULL,

    -- secrets.token_urlsafe(32) → 43 URL-safe chars. VARCHAR(64) leaves room
    -- to lengthen it later without another migration.
    share_token              VARCHAR(64)  NOT NULL,

    visibility               VARCHAR(10)  NOT NULL DEFAULT 'private',

    -- JSON array of lowercased email addresses. NULL/empty for public shares.
    -- Stored as JSONB rather than TEXT[] to match the codebase's existing
    -- preference for JSONB on small structured blobs that are never filtered
    -- inside (chat_messages.visualization, insights.result_schema) — the
    -- membership test happens in Python after the row is loaded.
    allowed_emails           JSONB,

    -- Story 115260: "Watermark option (small 'Powered by InsightX' badge,
    -- toggleable) per the M6 branding requirement in spec."
    watermark                BOOLEAN      NOT NULL DEFAULT TRUE,

    -- NO refresh_interval_seconds. Story 115260 originally described the
    -- embed as "auto-refreshing data every 5 minutes (configurable)" — that
    -- made sense when an insight was a re-runnable query. Now that an insight
    -- IS a PDF report, "refresh" means "did the owner save a new version" —
    -- which the embed picks up automatically the next time the host page
    -- loads it (each mount presigns the CURRENT head's PDF). No client-side
    -- poll needed, no interval to configure, no risk of a mis-set interval
    -- hammering MinIO for large PDFs.

    -- Both nullable and both TIMESTAMPTZ. These are the two columns written
    -- from Python with timezone-AWARE datetimes, which is why the ORM model
    -- must declare them DateTime(timezone=True) explicitly — asyncpg rejects
    -- an aware value bound to a naive column ("can't subtract offset-naive and
    -- offset-aware datetimes"). See app/db/models/glossary.py's
    -- last_applied_at for the same trap and its write-up.
    expires_at               TIMESTAMPTZ,
    revoked_at               TIMESTAMPTZ,

    created_by               VARCHAR(100) NOT NULL,
    created_at               TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at               TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_insight_shares            PRIMARY KEY (id),
    CONSTRAINT uq_insight_shares_token      UNIQUE (share_token),
    CONSTRAINT chk_is_visibility            CHECK (visibility IN ('public', 'private')),
    CONSTRAINT fk_insight_shares_insight    FOREIGN KEY (insight_id)
        REFERENCES insights (id) ON DELETE CASCADE
);

-- The hot path: anonymous token resolution. UNIQUE above already creates an
-- index on share_token, so this covers the OTHER direction — "list all shares
-- for this insight" in the Share modal.
CREATE INDEX IF NOT EXISTS idx_insight_shares_insight
    ON insight_shares (insight_id, created_at DESC);

-- Reuses update_updated_at_column(), defined by 001_create_datasources.sql.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname  = 'trg_insight_shares_updated_at'
          AND tgrelid = 'insight_shares'::regclass
    ) THEN
        CREATE TRIGGER trg_insight_shares_updated_at
        BEFORE UPDATE ON insight_shares
        FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    END IF;
END $$;