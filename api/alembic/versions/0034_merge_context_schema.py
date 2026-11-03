"""Merge context-refinement and schema-exploration migration histories.

Revision ID: 0034_merge_context_schema
Revises: 0033_drop_public_internal, 0029_chat_schema_exploration

Both branches have independent, potentially deployed revisions. Keep their
identities and parents unchanged: upgrading either branch applies the missing
history before this no-op merge restores a single deployment head.
"""
from __future__ import annotations

from typing import Sequence, Union

revision: str = "0034_merge_context_schema"
down_revision: Union[str, Sequence[str], None] = (
    "0033_drop_public_internal",
    "0029_chat_schema_exploration",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Both parents own their schema changes; only merge their histories."""


def downgrade() -> None:
    """Leave the independent parent revisions intact."""
