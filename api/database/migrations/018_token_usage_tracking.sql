-- ─────────────────────────────────────────────────────────────────────────────
-- 018_token_usage_tracking.sql
--
-- M9 — Model Configuration, User Story 115263 (Token Usage Tracking &
-- Budget Alerts).
--
-- Two changes, in one migration because they are one feature:
--
--   1. `token_usage_log` — one row per LLM call, written by the
--      logging tap inside `app/core/llm_factory.py::get_chat` right after
--      the LangChain response completes.
--   2. `tenant_model_config.monthly_budget_usd` — the admin's spending
--      threshold. When the running total for the current month reaches
--      80% of this value, the Settings modal shows a banner (Story
--      115263's "in-app notification"); at 100% the same banner turns
--      red. NULL means "no budget set" and no banner ever fires.
--
-- WHY BUDGET LIVES ON `tenant_model_config` RATHER THAN A NEW TABLE
-- ─────────────────────────────────────────────────────────────────
-- The story reads "per provider" but the shipped M9 model is one row per
-- tenant with per-task provider switches — there's no per-provider
-- config row to hang a budget off. A single tenant-wide "monthly cloud
-- budget" is the simplest signal that matches the actual data model
-- (only cloud calls have a cost anyway; local Ollama tokens are free),
-- keeps the Settings modal to one budget field instead of N, and can be
-- widened to per-provider later by adding a JSONB column without
-- rewriting the alert code. Confirmed with the shipped tenant_model_config
-- shape from 013.
--
-- WHY NO estimated_cost_usd COLUMN DEFAULT
-- ────────────────────────────────────────
-- OpenRouter's per-model prices come from its catalog endpoint (see
-- `openrouter_client.list_catalog`) and change over time. The logging
-- code computes the cost with the CATALOG PRICE AT REQUEST TIME (looked
-- up per-call) and stores the dollar amount in this row so the running
-- total stays stable even if OpenRouter later changes its pricing. Local
-- Ollama calls store 0.00.
--
-- Written idempotently, matching 013_create_tenant_model_config.sql's
-- style. Mirrored by app/db/models/token_usage.py — this file is the
-- canonical, reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE token_usage_log TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

-- ── 1. Budget threshold on the tenant config row ──
ALTER TABLE tenant_model_config
    ADD COLUMN IF NOT EXISTS monthly_budget_usd NUMERIC(10, 2);

-- ── 2. Per-call usage log ──
CREATE TABLE IF NOT EXISTS token_usage_log (
    id                UUID          NOT NULL DEFAULT gen_random_uuid(),

    -- Same VARCHAR(100) tenant column shape every other module uses — the
    -- Keycloak claim / realm-fallback string, never a FK.
    tenant_id         VARCHAR(100)  NOT NULL,

    -- Free-text (not a CHECK constraint) so a future third provider can
    -- start logging usage without a migration. Two live values today:
    --   'ollama'       — local; estimated_cost_usd = 0.00
    --   'openrouter'   — cloud; cost looked up from OpenRouter catalog at write time
    provider_name     VARCHAR(50)   NOT NULL,

    -- Which LLM task this call was for. Same set as the tenant_model_config
    -- per-task switches (`provider_sql` / `provider_narrative` /
    -- `provider_annotation`), plus 'embed' for completeness. Free-text for
    -- the same reason provider_name is — new task purposes shouldn't
    -- require a schema change.
    use_case          VARCHAR(30)   NOT NULL,

    -- Model tag / OpenRouter model id. Useful for per-model breakdowns
    -- (e.g. "which model is burning the most tokens").
    model_name        VARCHAR(200)  NOT NULL,

    -- Token counts as reported by the provider. Nullable because some
    -- streaming call paths don't produce a final usage report — a NULL
    -- row still counts as "one call happened" but doesn't inflate the
    -- token total.
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    total_tokens      INTEGER,

    -- USD, computed at write time from the catalog price × tokens.
    -- 0.00 for local Ollama calls. NUMERIC not FLOAT — accounting math.
    estimated_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,

    created_at        TIMESTAMPTZ   NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_token_usage_log     PRIMARY KEY (id)
);

-- The primary aggregation query: "total for THIS tenant in THIS month".
CREATE INDEX IF NOT EXISTS idx_token_usage_tenant_time
    ON token_usage_log (tenant_id, created_at DESC);

-- Secondary: per-provider daily bucket series for the chart.
CREATE INDEX IF NOT EXISTS idx_token_usage_tenant_provider_time
    ON token_usage_log (tenant_id, provider_name, created_at);
