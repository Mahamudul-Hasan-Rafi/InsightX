"""Declare each table's human-readable label column

Revision ID: 0018_display_label_column
Revises: 0017_retrieval_index_integrity
Create Date: 2026-09-26

Mirrors `database/migrations/028_display_label_column.sql`.

Migration 0014 added m3_code_lookup_sources.label_column so a discriminated
lookup's code becomes the name a question asked for. Ordinary tables have the
same need and no way to express it.

Measured in eval/phase3_shadow.py: a pruner keeping keys, join columns and
dates plus lexical matches preserves the required columns in 18 of 19 golden
cases and drops PYEMPNAM on the nineteenth — "which employees who joined in
2021 had more than 100 present days" never says "name", so nothing matches, and
PYEMPNAM is not a key, join column or date. It is what a human means by "which
employees", and no selector can infer that from the question text. It has to be
declared.

Nullable, no default, no backfill — a table that declares nothing behaves
exactly as before. Idempotent.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0018_display_label_column"
down_revision: Union[str, None] = "0017_retrieval_index_integrity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE table_annotations "
        "ADD COLUMN IF NOT EXISTS display_label_column VARCHAR(255)"
    )
    op.execute(
        "COMMENT ON COLUMN table_annotations.display_label_column IS "
        "'Column holding this table''s human-readable label (PYEMPMAS -> "
        "PYEMPNAM). The ordinary-table equivalent of "
        "m3_code_lookup_sources.label_column.'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE table_annotations DROP COLUMN IF EXISTS display_label_column")
