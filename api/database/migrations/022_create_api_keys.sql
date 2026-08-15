-- ─────────────────────────────────────────────────────────────────────────────
-- 022_create_api_keys.sql
--
-- M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).
--
-- Long-lived credentials for third-party applications calling the external
-- NL-to-SQL surface at /api/v1/external/nl-query. These are NOT Keycloak
-- tokens: an external integrator has no InsightX session, so the external
-- router authenticates on an `X-API-Key` header validated against this table
-- instead of a bearer token.
--
-- ONLY THE HASH IS STORED
-- ───────────────────────
-- The raw key is generated once, returned exactly once in the POST response,
-- and never persisted. `key_hash` is a plain SHA-256 hex digest of the raw key.
--
-- SHA-256 rather than bcrypt/argon2 deliberately: those exist to make brute
-- force expensive against LOW-ENTROPY human passwords. An API key here is 32
-- bytes of `secrets.token_urlsafe` output — brute-forcing it is already
-- infeasible, so a work factor buys nothing and would add its cost to EVERY
-- authenticated request. It also keeps the lookup a single indexed equality
-- probe instead of a scan-and-verify over every row. (Also: requirements.txt
-- has neither passlib nor bcrypt, and its header is emphatic about not adding
-- dependencies casually — see the pin-drift warning at the top of that file.)
--
-- key_prefix / last_four ARE NOT IN THE STORY'S COLUMN LIST — WHY THEY EXIST
-- ─────────────────────────────────────────────────────────────────────────
-- Story 116901 lists id / tenant_id / key_hash / name / scopes / created_by /
-- last_used_at / revoked_at. The Developers page has to render each key as
-- `ix_live_••••••••8Kd2` so an operator can tell three keys apart in a list,
-- and a hash cannot produce that. These two columns store only the
-- non-secret head and tail of the key — the parts already printed on screen —
-- so displaying them leaks nothing that the UI wasn't showing anyway.
--
-- key_prefix also carries the environment marker (`ix_live_` vs `ix_test_`),
-- which is what lets a reader spot a production key at a glance.
--
-- REVOCATION IS SOFT
-- ──────────────────
-- `revoked_at` is set rather than the row being deleted, for the same reason
-- insight_shares.revoked_at is: a compliance reviewer needs to see that a key
-- existed, who created it, and when it was killed. A hard DELETE would erase
-- exactly the record an incident review needs. Revocation takes effect
-- immediately because every request re-checks the column.
--
-- Written idempotently, matching 013_create_tenant_model_config.sql's style.
-- Mirrored by app/db/models/api_key.py — this file is the canonical,
-- reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE api_keys TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS api_keys (
    id              UUID         NOT NULL DEFAULT gen_random_uuid(),

    -- Same VARCHAR(100) tenant column shape every other module uses — the
    -- Keycloak claim / realm-fallback string, never a FK.
    tenant_id       VARCHAR(100) NOT NULL,

    -- Operator-facing label, e.g. 'Production', 'Reporting service'.
    name            VARCHAR(255) NOT NULL,

    -- SHA-256 hex digest of the raw key — exactly 64 chars. UNIQUE because it
    -- is the lookup key on every external request.
    key_hash        VARCHAR(64)  NOT NULL,

    -- Non-secret display fragments. See the header for why these exist.
    key_prefix      VARCHAR(16)  NOT NULL,
    last_four       VARCHAR(8)   NOT NULL,

    -- Capability list, e.g. ["nl_query:execute"]. JSONB rather than a join
    -- table because it is a short fixed vocabulary read in full on every
    -- request and never queried across rows.
    scopes          JSONB        NOT NULL DEFAULT '[]'::jsonb,

    -- The admin who minted it, plus their display name captured at write time.
    -- Denormalised for the same reason insight_audit_log.performed_by_name is:
    -- the record has to stay readable after the actor leaves the realm.
    created_by      VARCHAR(100) NOT NULL,
    created_by_name VARCHAR(255),

    -- Touched (best-effort) on each successful authentication, so an operator
    -- can spot keys that are no longer in use before rotating them.
    last_used_at    TIMESTAMPTZ,

    -- Non-NULL = revoked. Checked on every request; effect is immediate.
    revoked_at      TIMESTAMPTZ,

    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_api_keys       PRIMARY KEY (id),
    CONSTRAINT uq_api_keys_hash  UNIQUE (key_hash)
);

-- Primary access pattern: GET /api/v1/admin/api-keys — one tenant's keys,
-- newest first.
CREATE INDEX IF NOT EXISTS idx_api_keys_tenant_time
    ON api_keys (tenant_id, created_at DESC);
