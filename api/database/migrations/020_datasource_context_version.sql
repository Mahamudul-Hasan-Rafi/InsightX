-- ─────────────────────────────────────────────────────────────────────────────
-- 020_datasource_context_version.sql
--
-- C1 — shared context version for the NL→SQL result cache.
--
-- WHY A DATABASE COLUMN AND NOT PROCESS MEMORY
-- ────────────────────────────────────────────
-- The result cache invalidates by clearing entries, but under
-- `uvicorn --workers N` that clears only the worker that handled the request.
-- The other workers keep serving answers built from the OLD schema description
-- until their TTL expires, and nothing warns anyone — a stale number delivered
-- with full confidence.
--
-- The cache key includes this counter, so bumping it makes every previously
-- cached key unreachable in EVERY process at once, without the processes having
-- to share the cache itself. It also closes an in-flight race: a query that
-- started before a re-index writes its result under the old version's key,
-- which no later reader ever computes.
--
-- GRANULARITY: per DATASOURCE, not per schema. Coarser than strictly necessary
-- (an annotation edit on one schema invalidates the datasource's other schemas
-- too), and deliberately so — over-invalidation costs a few slow queries, while
-- under-invalidation serves wrong numbers. A per-schema counter would need its
-- own table for what is, in practice, almost always a single active schema.
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE datasources
    ADD COLUMN IF NOT EXISTS context_version INTEGER NOT NULL DEFAULT 0;

COMMENT ON COLUMN datasources.context_version IS
  'Bumped whenever the schema description shown to the LLM changes (annotation save, re-index). Part of the NL-to-SQL result cache key.';
