"""Add heading embedding + full-text index for hybrid table retrieval

Revision ID: 0016_hybrid_retrieval
Revises: 0015_relationship_join_condition
Create Date: 2026-09-21

Mirrors `database/migrations/026_hybrid_retrieval.sql`.

WHY
───
Table selection scored ONE vector per table document — identity, description
and every column's prose averaged into a single embedding. Document length
then decided the ranking: PYADDMAS is 427 characters, PYCODMAS is 17,514.

Measured on ORBHRM, asking "How many employees are there in the employee
master?", a question naming the table whose document opens "DESCRIPTION: The
Employee Master table: one row per employee":

    whole-document vector   PYEMPMAS rank 24 of 29   <- outside the 12 sent
    title+description       PYEMPMAS rank  1
    lexical overlap         PYEMPMAS rank  6

That defect produced a wrong ANSWER, not just a poor prompt: "employees who
joined in 2021 with >100 present days" returned 0 (truth 18) because PYEMPMAS
never reached the model and the joining date could not be read from its
master.

No channel wins everywhere — for "late arrivals by division name", where the
match lives in column detail, the whole-document vector ranks PYCODMAS 5th and
the heading 9th. So all three are fused by reciprocal rank rather than one
replacing another. Benchmarked over 12 questions with Oracle-verified required
tables: recall@12 83.3% -> 100%, mean rank 6.2 -> 3.4.

SAFETY
──────
Both columns are NULLABLE. A row indexed before this revision simply does not
participate in the heading channel (the query excludes NULLs) until the next
index run, so the change is safe to apply before re-indexing. vector(1024)
matches m3_table_embeddings.embedding; the embed model is dimension-locked by
app/core/model_allowlist.py. Idempotent.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0016_hybrid_retrieval"
down_revision: Union[str, None] = "0015_relationship_join_condition"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE m3_table_embeddings "
        "ADD COLUMN IF NOT EXISTS heading_text TEXT, "
        "ADD COLUMN IF NOT EXISTS heading_embedding vector(1024)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_m3_embeddings_fts "
        "ON m3_table_embeddings "
        "USING GIN (to_tsvector('english', coalesce(embedded_text, '')))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_m3_embeddings_fts")
    op.execute(
        "ALTER TABLE m3_table_embeddings "
        "DROP COLUMN IF EXISTS heading_embedding, "
        "DROP COLUMN IF EXISTS heading_text"
    )
