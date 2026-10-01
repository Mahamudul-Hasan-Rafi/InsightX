"""Record which model produced each vector; index the heading channel

Revision ID: 0017_retrieval_index_integrity
Revises: 0016_hybrid_retrieval
Create Date: 2026-09-24

Mirrors `database/migrations/027_retrieval_index_integrity.sql`.

WHY — embed_model
─────────────────
`needs_reembed()` compares the document that WOULD be embedded against
`embedded_text`, the document that WAS, and its docstring calls this
authoritative "because the vector is a pure function of the document". It is a
pure function of (document, MODEL).

M9 lets an admin switch the embedding model from the Settings modal
(app/core/model_allowlist.py offers snowflake-arctic-embed2, bge-large,
mxbai-embed-large). That changes no document, so every table is judged
unchanged and every stored vector survives — leaving one index holding vectors
from two models whose cosine distances are not comparable. Nothing errors and
nothing is logged; retrieval simply degrades, and the only cure is a
`force: true` reindex nobody knows to run.

Stored as "{provider}:{model}" because the same model name served by Ollama
and by OpenRouter is not guaranteed to produce identical vectors.

NULL, not backfilled. Backfilling with the currently configured model would
assert something unverifiable about rows indexed weeks ago. NULL means
"unknown provenance"; needs_reembed() treats it as stale and the next run
records the truth.

WHY — ix_m3_emb_heading_hnsw
────────────────────────────
0016 added `heading_embedding`, but the only HNSW index covers `embedding`, so
the heading channel of select_relevant_tables() sequential-scans with exact
distance computation. Free at 93 rows, and therefore easy to leave broken;
at a few thousand tables it becomes the slowest of the three channels and the
cost gets blamed on the fusion instead of on a missing index.

Partial on `heading_embedding IS NOT NULL` — pre-0016 rows are excluded from
that channel's query anyway, so there is no reason to carry them.

Idempotent in both directions.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0017_retrieval_index_integrity"
down_revision: Union[str, None] = "0016_hybrid_retrieval"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE m3_table_embeddings "
        "ADD COLUMN IF NOT EXISTS embed_model VARCHAR(128)"
    )
    op.execute(
        "COMMENT ON COLUMN m3_table_embeddings.embed_model IS "
        "'provider:model that produced embedding and heading_embedding. "
        "NULL = unknown provenance, treated as stale by needs_reembed(). "
        "A vector is a pure function of (document, model), so the document "
        "alone cannot decide staleness.'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_m3_emb_heading_hnsw "
        "ON m3_table_embeddings "
        "USING hnsw (heading_embedding vector_cosine_ops) "
        "WITH (m = '16', ef_construction = '128') "
        "WHERE heading_embedding IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_m3_emb_heading_hnsw")
    op.execute(
        "ALTER TABLE m3_table_embeddings DROP COLUMN IF EXISTS embed_model"
    )
