"""Add join_condition to table_relationships for composite/derived keys

Revision ID: 0015_relationship_join_condition
Revises: 0014_chat_message_route_relation
Create Date: 2026-09-20

Mirrors `database/migrations/025_relationship_join_condition.sql`.

WHY
───
A relationship row says "A.col = B.col". Legacy schemas routinely join on a
DERIVED key. ORBHRM's code master is the measured case: the lookup table
stores the code WITHOUT its type prefix ('310') while the fact table stores it
WITH one ('DV0310'), and the same lookup serves divisions ('DV'),
designations ('DG') and grades ('GR'), so the type is part of the join:

    PYCODMAS.PYHDRCDE || PYCODMAS.PYSOFCDE = PYATNYER.PYDIVCDE
    AND PYCODMAS.PYHDRCDE = 'DV'

Recorded as a plain column pair, that renders in the prompt as
`PYATNYER.PYDIVCDE = PYCODMAS.PYSOFCDE`, which matches nothing — worse than no
hint. With no hint at all, three of fourteen complex questions came back with
raw codes ("DV0310") where the question asked for names ("FINTECH").

context_builder's join block already supported a free-text condition; this
column is where one can now be stored, and it takes precedence over the column
pair precisely because such a relationship is not an equality.

SAFETY
──────
Nullable TEXT, no default: metadata-only on PostgreSQL, and NULL (every
existing row, every foreign key) keeps the current rendering exactly.
Idempotent.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0015_relationship_join_condition"
down_revision: Union[str, None] = "0014_chat_message_route_relation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE table_relationships ADD COLUMN IF NOT EXISTS join_condition TEXT"
    )
    op.execute(
        "COMMENT ON COLUMN table_relationships.join_condition IS "
        "'Optional verbatim JOIN condition for relationships that are not a "
        "plain column equality (composite or derived keys). NULL means from/to "
        "columns join with =.'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE table_relationships DROP COLUMN IF EXISTS join_condition")
