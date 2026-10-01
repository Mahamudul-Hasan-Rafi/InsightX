-- 027_retrieval_index_integrity.sql
-- ─────────────────────────────────
-- Two defects in the retrieval index that are invisible until they are not.
--
-- 1. THE INDEX DOES NOT RECORD WHICH MODEL PRODUCED EACH VECTOR
-- ─────────────────────────────────────────────────────────────
-- `needs_reembed()` decides staleness by comparing the document that WOULD be
-- embedded against `embedded_text`, the document that WAS. Its docstring
-- justifies this as authoritative "because the vector is a pure function of
-- the document". It is not. A vector is a pure function of (document, model).
--
-- M9 lets an admin change the embedding model from the Settings modal —
-- app/core/model_allowlist.py currently offers snowflake-arctic-embed2,
-- bge-large and mxbai-embed-large. Changing it alters no document, so
-- `needs_reembed` returns False for every table and every stored vector
-- survives. The index then holds vectors from two different models whose
-- cosine distances are not comparable, and table selection degrades toward
-- random for any pair that straddles the change.
--
-- Nothing errors. No log line. The only symptom is "the AI got worse", and
-- the only cure is a `force: true` reindex nobody knows to run.
--
-- `embed_model` stores "{provider}:{model}" — the provider is part of the
-- fingerprint because the same model name served by Ollama and by OpenRouter
-- is not guaranteed to produce identical vectors.
--
-- Deliberately left NULL rather than backfilled with the CURRENTLY configured
-- model. Backfilling would assert something unverifiable about rows indexed
-- weeks ago. NULL means "unknown provenance", `needs_reembed` treats it as
-- stale, and the next index run replaces the vector and records the truth.
--
-- 2. THE HEADING CHANNEL HAS NO VECTOR INDEX
-- ──────────────────────────────────────────
-- 026 added `heading_embedding` and the GIN index for the lexical channel,
-- but the only HNSW index (`idx_m3_emb_hnsw`) covers `embedding`. So the
-- heading channel of select_relevant_tables() sequential-scans and computes
-- exact distances for every row.
--
-- Free today (93 rows across three schemas) and therefore easy to leave
-- broken; at a few thousand tables it becomes the slowest of the three
-- channels, and the cost would be blamed on the fusion rather than on a
-- missing index.
--
-- Partial index: rows indexed before 026 have a NULL heading_embedding and
-- are excluded from that channel's query anyway, so there is no reason to
-- carry them in the index.
--
-- Idempotent.

ALTER TABLE m3_table_embeddings
    ADD COLUMN IF NOT EXISTS embed_model VARCHAR(128);

COMMENT ON COLUMN m3_table_embeddings.embed_model IS
    'provider:model that produced embedding and heading_embedding. NULL = unknown provenance, treated as stale by needs_reembed(). A vector is a pure function of (document, model), so the document alone cannot decide staleness.';

CREATE INDEX IF NOT EXISTS ix_m3_emb_heading_hnsw
    ON m3_table_embeddings
    USING hnsw (heading_embedding vector_cosine_ops)
    WITH (m = '16', ef_construction = '128')
    WHERE heading_embedding IS NOT NULL;
