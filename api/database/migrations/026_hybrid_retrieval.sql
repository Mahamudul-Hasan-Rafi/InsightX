-- 026_hybrid_retrieval.sql
-- ─────────────────────────
-- Adds the two signals dense whole-document similarity cannot provide.
--
-- MEASURED PROBLEM
-- ────────────────
-- Table selection scored ONE vector per table document. A document is the
-- table's identity, description and EVERY column's prose, so its length varies
-- from 427 chars (PYADDMAS) to 17,514 (PYCODMAS). One vector over a long
-- document is an average that washes out the description, and short documents
-- win by default.
--
-- Measured on ORBHRM, asking "How many employees are there in the employee
-- master?" — a question naming the table, whose document literally opens
-- "DESCRIPTION: The Employee Master table: one row per employee":
--
--     whole-document vector (today)   PYEMPMAS rank 24 of 29   <- never selected
--     title+description vector        PYEMPMAS rank  1
--     lexical term overlap            PYEMPMAS rank  6
--
-- The better a table is documented, the worse it ranked. That defect produced
-- a wrong ANSWER: "employees who joined in 2021 with >100 present days" said
-- 0 (truth 18) because PYEMPMAS ranked 19th, outside the 12-table window, so
-- the model could not join it.
--
-- No single channel wins everywhere — the title vector is worse when the match
-- lives in column detail (PYCODMAS: rank 5 whole-doc vs 9 title). Hence three
-- channels fused by reciprocal rank, rather than replacing one with another.
--
-- WHAT THIS ADDS
--   heading_text       the identity+description slice, stored for debugging
--   heading_embedding  its own vector — the "what is this table" signal
--   a GIN index        for the lexical channel (ts_rank_cd over embedded_text)
--
-- Both columns are NULLABLE: rows indexed before this migration keep working
-- and simply contribute nothing to the heading channel until re-indexed.
-- vector(1024) matches m3_table_embeddings.embedding exactly — the embed model
-- is pinned to 1024 dimensions by app/core/model_allowlist.py.
--
-- Idempotent.

ALTER TABLE m3_table_embeddings
    ADD COLUMN IF NOT EXISTS heading_text      TEXT,
    ADD COLUMN IF NOT EXISTS heading_embedding vector(1024);

COMMENT ON COLUMN m3_table_embeddings.heading_text IS
    'TABLE/SCHEMA/DESCRIPTION slice of the embedding document - the "what is this table" signal, embedded separately so a long column list cannot dilute it.';

-- Lexical channel. to_tsvector is IMMUTABLE for the 2-argument form with a
-- literal config, which is what makes this indexable.
CREATE INDEX IF NOT EXISTS ix_m3_embeddings_fts
    ON m3_table_embeddings
    USING GIN (to_tsvector('english', coalesce(embedded_text, '')));
