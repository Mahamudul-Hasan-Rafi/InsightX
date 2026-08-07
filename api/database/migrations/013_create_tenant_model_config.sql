-- ─────────────────────────────────────────────────────────────────────────────
-- 013_create_tenant_model_config.sql
--
-- M9 — Model Configuration (Ollama + OpenRouter).
--
-- Stores one row per tenant with:
--   1. The chosen LOCAL (Ollama) models for each of the four LLM tasks
--      the codebase uses (sql, narrative, annotation, embed) and the
--      base URL to talk to Ollama at.
--   2. Optional CLOUD (OpenRouter) picks for the three non-embedding
--      tasks (embedding stays local — the pgvector column is dim-locked;
--      see 003_create_nl_query.sql).
--   3. Per-task provider switches (`provider_sql`, `provider_narrative`,
--      `provider_annotation`) that say which side (Ollama vs OpenRouter)
--      the LLM factory should pick for THIS tenant, THIS request.
--   4. An encrypted OpenRouter API key (AES-256-GCM, same
--      `iv:tag:ciphertext` hex format as datasource credentials — see
--      app/modules/datasources/credential_encryptor.py). NEVER returned
--      to the frontend; only a `has_api_key` boolean is surfaced.
--
-- Written idempotently, matching 009_create_glossary.sql's style. Also
-- mirrored by app/main.py's startup create_all() from
-- app/db/models/model_config.py — this file is the canonical, reviewable DDL.
--
-- IMPORTANT — read this before running:
-- If your metadata DB user is NOT the same role that owns your other
-- InsightX tables, GRANT it access after creating the table, e.g.:
--   GRANT ALL PRIVILEGES ON TABLE tenant_model_config TO <your_api_db_user>;
-- (Same gotcha that bit chat_artifacts/insights before.)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS tenant_model_config (
    id                            UUID         NOT NULL DEFAULT gen_random_uuid(),

    -- One config row per tenant. This is a per-tenant admin setting — the
    -- Settings modal in the frontend is gated on the `insightx-admin`
    -- realm role for writes; reads are open to everyone in the tenant.
    tenant_id                     VARCHAR(100) NOT NULL,

    -- ── Local (Ollama) picks — always present; act as fallback if cloud disabled ──
    -- These four correspond 1:1 to the `settings.ollama_*_model` env vars in
    -- app/core/config.py, which act as the initial seed values when a tenant
    -- has no row yet (see service.get_effective_config's bootstrap path).
    ollama_base_url               VARCHAR(500) NOT NULL,
    ollama_sql_model              VARCHAR(200) NOT NULL,
    ollama_narrative_model        VARCHAR(200) NOT NULL,
    ollama_annotation_model       VARCHAR(200) NOT NULL,
    -- Restricted to a hardcoded allow-list of 1024-dim producing models in
    -- app/core/model_allowlist.py — the m3_table_embeddings.embedding
    -- column is vector(1024) and swapping to a differently-sized model
    -- invalidates every existing row. Allow-list is enforced in
    -- service.upsert_config() and defense-in-depth-filtered on the
    -- frontend picker.
    ollama_embed_model            VARCHAR(200) NOT NULL,

    -- ── Cloud (OpenRouter) picks — nullable; only meaningful when use_cloud=TRUE ──
    use_cloud                     BOOLEAN      NOT NULL DEFAULT FALSE,
    -- Custom base URL for OpenRouter, e.g. a self-hosted proxy. NULL falls
    -- back to settings.openrouter_default_endpoint (https://openrouter.ai/api/v1).
    openrouter_endpoint           VARCHAR(500),
    -- AES-256-GCM ciphertext in the format "iv_hex:tag_hex:ciphertext_hex",
    -- produced by app/modules/datasources/credential_encryptor.py::encrypt().
    -- Same key material (CREDENTIAL_ENCRYPTION_KEY env var) as datasource
    -- credential encryption. NEVER returned in any response payload — the
    -- API only surfaces a boolean `has_api_key`. Encoded as TEXT (not
    -- BYTEA) so it's identical to how encrypted_credentials is stored on
    -- the `datasources` table.
    openrouter_encrypted_api_key  TEXT,
    openrouter_sql_model          VARCHAR(200),
    openrouter_narrative_model    VARCHAR(200),
    openrouter_annotation_model   VARCHAR(200),

    -- ── Per-task provider switch ──
    -- Whether the LLM factory picks the Ollama model or the OpenRouter
    -- model for this specific task. Embedding is intentionally NOT
    -- switchable (see the vector(1024) constraint above), so there is
    -- no provider_embed column.
    provider_sql                  VARCHAR(20)  NOT NULL DEFAULT 'ollama',
    provider_narrative            VARCHAR(20)  NOT NULL DEFAULT 'ollama',
    provider_annotation           VARCHAR(20)  NOT NULL DEFAULT 'ollama',

    created_at                    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at                    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_tenant_model_config          PRIMARY KEY (id),
    CONSTRAINT uq_tenant_model_config_tenant   UNIQUE (tenant_id),
    CONSTRAINT chk_tmc_provider_sql            CHECK (provider_sql        IN ('ollama','openrouter')),
    CONSTRAINT chk_tmc_provider_narrative      CHECK (provider_narrative  IN ('ollama','openrouter')),
    CONSTRAINT chk_tmc_provider_annotation     CHECK (provider_annotation IN ('ollama','openrouter'))
);

CREATE INDEX IF NOT EXISTS idx_tenant_model_config_tenant ON tenant_model_config (tenant_id);

-- Reuses update_updated_at_column(), defined by 001_create_datasources.sql.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname  = 'trg_tenant_model_config_updated_at'
          AND tgrelid = 'tenant_model_config'::regclass
    ) THEN
        CREATE TRIGGER trg_tenant_model_config_updated_at
        BEFORE UPDATE ON tenant_model_config
        FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    END IF;
END $$;
