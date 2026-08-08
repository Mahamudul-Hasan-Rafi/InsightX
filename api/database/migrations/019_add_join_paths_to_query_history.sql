-- =============================================================================
-- Migration 019: Capture the KG join-path actually used by each query
-- =============================================================================
--
-- WHY THIS EXISTS
-- ────────────────
-- app/modules/nl_query/agent/nodes/sql_generator.py already computes the
-- Apache AGE join path for every query (via context_builder.build_schema_context
-- -> schema_graph.find_join_paths_sync) and carries it on NLQueryState as
-- `join_paths` -- but until this migration, nothing downstream of the graph
-- ever persisted it. Both app/modules/nl_query/service.py::run_query() and
-- app/modules/chat/service.py::run_message_pipeline() discarded it the
-- moment the graph run finished, keeping it only long enough to build the
-- LLM prompt text. This is the exact "KG is computed, then discarded"
-- pattern the research this schema supports argues against -- found live in
-- this codebase's own NL-to-SQL pipeline.
--
-- Adds one nullable JSONB column to both tables that persist a query turn:
--   nl_query_history -- the REST /nl-query/{id}/query audit trail
--   chat_messages     -- the live chat conversation transcript
--
-- Shape: a JSON array of {from_table, from_column, to_table, to_column,
-- relationship_type} objects -- the exact edge list AGE (or the flat-SQL
-- fallback) resolved for that query, in the order returned. Frontend uses
-- this to highlight the traversed subgraph against the full schema graph
-- (GET /api/v1/knowledge-graph/{ds_id}/graph).
--
-- NULL means: no join was needed (single-table query) OR the query predates
-- this migration -- both are legitimate, not an error state.
-- =============================================================================

ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS join_paths JSONB;
ALTER TABLE chat_messages    ADD COLUMN IF NOT EXISTS join_paths JSONB;

COMMENT ON COLUMN nl_query_history.join_paths IS
    'KG join path actually used for this query -- array of {from_table, from_column, to_table, to_column, relationship_type}. NULL = no join needed or pre-migration row.';
COMMENT ON COLUMN chat_messages.join_paths IS
    'KG join path actually used for this assistant turn -- same shape as nl_query_history.join_paths.';
