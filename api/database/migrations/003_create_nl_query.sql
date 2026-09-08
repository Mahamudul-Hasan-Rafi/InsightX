-- =============================================================================
-- 003_create_nl_query.sql  —  M3: NL-to-SQL tables
-- =============================================================================
-- Run order: after 001_create_datasources.sql and 002_create_annotations.sql
--
-- Creates:
--   m3_table_embeddings  — pgvector embeddings of table+column descriptions
--                          used for semantic table selection at query time
--   nl_query_history     — immutable record of every NL query executed
--
-- Prerequisites:
--   PostgreSQL 14+  with  pgvector  AND  Apache AGE  extensions installed.
--   pgvector install:  https://github.com/pgvector/pgvector
--   Apache AGE install: https://age.apache.org/
--
-- CHANGELOG
-- ─────────
--   v2 (this version):
--     - embedding column changed from vector(768) to vector(1024).
--       The embedding model was switched from nomic-embed-text (768-dim)
--       to snowflake-arctic-embed2:latest (1024-dim). If you deploy fresh
--       against this migration, the column dimension now matches the
--       CURRENT embedding model's output size out of the box — previously
--       this mismatch caused every single embedding INSERT to fail with
--       pgvector's "expected 768 dimensions, not 1024" error.
--       If you switch embedding models again, this column's dimension
--       MUST be updated to match (see the ALTER COLUMN note below).
--     - Added best-effort GRANTs so the application's runtime role
--       (insightx_app) can actually use Apache AGE. Without these, AGE
--       queries fail at connection time with "access to library 'age' is
--       not allowed" for any non-superuser role — a hard PostgreSQL
--       security restriction, not an AGE limitation. These GRANTs alone
--       are NOT sufficient — see the deployment note further down for the
--       filesystem step that must also be done manually, once, per server.
-- =============================================================================


-- ---------------------------------------------------------------------------
-- 0.  Extensions
-- ---------------------------------------------------------------------------

-- pgvector: stores and searches high-dimensional float vectors.
-- Dimension used by this migration: 1024, matching snowflake-arctic-embed2's
-- output size. See the embedding column definition below for details.
-- NOTE: requires superuser or pg_extension privilege.
CREATE EXTENSION IF NOT EXISTS vector;

-- Apache AGE: property-graph layer for schema join-path traversal.
-- Falls back gracefully if unavailable (context_builder catches the error).
CREATE EXTENSION IF NOT EXISTS age;


-- ---------------------------------------------------------------------------
-- 1.  pgvector embedding store for table descriptions
-- ---------------------------------------------------------------------------
--
-- One row per table that has at least one annotation (table description OR
-- at least one column annotation). Built offline by the /index endpoint
-- and kept in sync when M2 annotations change.
--
-- Dimensionality: 1024 — matches snowflake-arctic-embed2:latest's output.
--
-- IMPORTANT — if you change embedding models later:
--   The column dimension here MUST match the new model's output size, or
--   every embedding INSERT will fail identically (this happened in
--   production: switching to a differently-sized model without updating
--   this column caused indexed_tables=0 on every /index call, with the
--   real cause masked behind a later, unrelated-looking error until the
--   per-table transaction SAVEPOINT fix — see context_builder.py — made
--   the underlying pgvector dimension error visible).
--
--   To migrate an EXISTING deployment to a new embedding dimension:
--     DROP INDEX IF EXISTS idx_m3_emb_hnsw;
--     ALTER TABLE m3_table_embeddings ALTER COLUMN embedding TYPE vector(N);
--     CREATE INDEX idx_m3_emb_hnsw ON m3_table_embeddings
--         USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 128);
--   Existing rows must be re-embedded afterward — a dimension change
--   invalidates every previously stored vector.
--
-- Known model dimensions (Ollama):
--   nomic-embed-text          -> 768
--   snowflake-arctic-embed2   -> 1024   (current default, this migration)
--   mxbai-embed-large         -> 1024
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS m3_table_embeddings (
    id              UUID         NOT NULL DEFAULT gen_random_uuid(),
    datasource_id   UUID         NOT NULL,
    tenant_id       VARCHAR(100) NOT NULL,
    schema_name     VARCHAR(255) NOT NULL,
    table_name      VARCHAR(255) NOT NULL,
    -- The exact text that was fed to the embedding model — stored for
    -- debugging and to detect stale embeddings.
    embedded_text   TEXT         NOT NULL,
    -- The 1024-dimensional vector produced by snowflake-arctic-embed2.
    -- See CHANGELOG and the note above if this ever needs to change again.
    embedding       vector(1024) NOT NULL,
    indexed_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_m3_table_embeddings PRIMARY KEY (id),
    -- Only one embedding per table per datasource per tenant.
    CONSTRAINT uq_m3_table_embeddings
        UNIQUE (datasource_id, tenant_id, schema_name, table_name)
);

-- Fast lookup when re-indexing a datasource.
CREATE INDEX IF NOT EXISTS idx_m3_emb_datasource
    ON m3_table_embeddings (datasource_id, tenant_id, schema_name);

-- HNSW index for fast approximate nearest-neighbour search using cosine distance.
-- HNSW (hierarchical navigable small world) is preferred over IVFFlat for
-- our use case because it:
--   - requires no minimum row count to build
--   - offers better recall at the same query latency
--   - supports incremental inserts without rebuild
-- ef_construction=128 and m=16 are good defaults for tables of <100k rows.
CREATE INDEX IF NOT EXISTS idx_m3_emb_hnsw
    ON m3_table_embeddings
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 128);


-- ---------------------------------------------------------------------------
-- 2.  NL query history
-- ---------------------------------------------------------------------------
--
-- Append-only audit trail of every NL query processed by M3.
-- Useful for:
--   - Debugging (see what SQL was generated for a question)
--   - Building few-shot examples (queries with is_correct=true)
--   - Audit trail for financial systems
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS nl_query_history (
    id              UUID         NOT NULL DEFAULT gen_random_uuid(),
    datasource_id   UUID         NOT NULL,
    tenant_id       VARCHAR(100) NOT NULL,
    user_id         VARCHAR(100) NOT NULL,
    schema_name     VARCHAR(255) NOT NULL,

    -- The raw question as the user typed it.
    question        TEXT         NOT NULL,

    -- The SQL generated by the LLM (before any user edit).
    generated_sql   TEXT,

    -- The SQL that was actually executed (may differ if the user edited it).
    executed_sql    TEXT,

    -- Which tables the context builder selected for the prompt.
    tables_selected TEXT[]       DEFAULT '{}',

    -- Which Ollama model produced the SQL.
    model_used      VARCHAR(100),

    -- Execution results.
    row_count       INTEGER,
    exec_ms         INTEGER,

    -- Human feedback — NULL = not yet rated.
    is_correct      BOOLEAN,

    -- NULL on success; populated on pipeline or execution error.
    error_message   TEXT,

    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

    CONSTRAINT pk_nl_query_history PRIMARY KEY (id)
);

-- Lookup by datasource (list recent queries for a source).
CREATE INDEX IF NOT EXISTS idx_nlq_datasource
    ON nl_query_history (datasource_id, tenant_id, created_at DESC);

-- Lookup by user (personal query history).
CREATE INDEX IF NOT EXISTS idx_nlq_user
    ON nl_query_history (user_id, tenant_id, created_at DESC);


-- ---------------------------------------------------------------------------
-- 3.  Apache AGE — create the schema-graph (idempotent)
-- ---------------------------------------------------------------------------
--
-- The graph stores Table nodes and JOINS_ON edges built from
-- table_relationships. Built/refreshed by the /index endpoint.
--
-- This block runs as whatever role executes the migration — normally a
-- superuser or the database owner, which is why bare LOAD 'age' is used
-- here rather than the plugins-path form (see section 4 below for why the
-- APPLICATION's runtime role needs different handling).
--
-- If AGE is not installed the DO block catches the error and logs it so
-- the rest of the migration still succeeds.
-- ---------------------------------------------------------------------------

DO $$
BEGIN
    -- Load AGE into this session.
    EXECUTE 'LOAD ''age''';
    -- Set the search path so AGE functions are visible.
    EXECUTE 'SET search_path = ag_catalog, "$user", public';
    -- create_graph is idempotent — returns NULL if the graph already exists.
    PERFORM ag_catalog.create_graph('insightx_schema_graph');
    RAISE NOTICE 'Apache AGE: graph insightx_schema_graph ready.';
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'Apache AGE not available (%). Schema-graph features disabled.', SQLERRM;
END;
$$;

-- The AGE block above sets search_path via a plain (non-LOCAL) SET, which is
-- NOT scoped to the DO block or even to the current transaction — it changes
-- the session's search_path for as long as the session lives. When this file
-- is replayed as part of a single long-running migration session (see the
-- 0001_baseline Alembic revision, which executes every file in
-- api/database/migrations/ back-to-back over one connection), that leak
-- silently redirected every later unqualified `CREATE TABLE` (004 onward:
-- chat_conversations, insights, glossary_terms, tenant_model_config,
-- api_keys, notifications, activity_log, ...) into the ag_catalog schema
-- instead of public, because ag_catalog now sorted before public in
-- search_path and the migration role has CREATE rights there. Restore the
-- default search_path immediately so nothing downstream is affected.
SET search_path = "$user", public;


-- ---------------------------------------------------------------------------
-- 4.  Apache AGE — allow the application's runtime role to use AGE
-- ---------------------------------------------------------------------------
--
-- PostgreSQL restricts non-superuser LOAD to libraries whose path begins
-- with exactly "$libdir/plugins/" (https://www.postgresql.org/docs/current/sql-load.html).
-- insightx_app (the application's runtime connection role, not this
-- migration's role) is not a superuser, so its own AGE session calls use
-- LOAD '$libdir/plugins/age' — see api/app/modules/nl_query/schema_graph.py.
--
-- Two things are required for that to work, and only ONE of them is SQL:
--
--   (a) SQL — GRANTs on ag_catalog, applied automatically below.
--
--   (b) FILESYSTEM — a symlink from AGE's installed .so file into
--       PostgreSQL's $libdir/plugins/ directory. This is an OS-level step
--       that no SQL migration can perform, and MUST be run once, manually,
--       by a server administrator, on every PostgreSQL host this
--       migration is applied to:
--
--         PG_LIBDIR=$(pg_config --pkglibdir)
--         sudo mkdir -p "$PG_LIBDIR/plugins"
--         sudo ln -sf "$PG_LIBDIR/age.so" "$PG_LIBDIR/plugins/age.so"
--
--       Without step (b), insightx_app's AGE calls fail with
--       "access to library 'age' is not allowed" even after this
--       migration's GRANTs are applied — the two are independent
--       requirements, not alternatives.
--
-- This block is wrapped in exception handling (matching the style of
-- section 3) so a fresh deployment where insightx_app doesn't exist yet,
-- or where AGE isn't installed at all, doesn't fail the whole migration.
-- ---------------------------------------------------------------------------

DO $$
BEGIN
    EXECUTE 'GRANT USAGE ON SCHEMA ag_catalog TO insightx_app';
    EXECUTE 'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA ag_catalog TO insightx_app';
    EXECUTE 'GRANT SELECT ON ALL TABLES IN SCHEMA ag_catalog TO insightx_app';
    RAISE NOTICE 'Apache AGE: ag_catalog grants applied to insightx_app. '
                 'Remember the filesystem symlink step (see comment above) — '
                 'GRANTs alone are not sufficient for non-superuser LOAD.';
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'Apache AGE grants for insightx_app skipped (%). '
                 'Run manually once insightx_app and the age extension both exist.', SQLERRM;
END;
$$;