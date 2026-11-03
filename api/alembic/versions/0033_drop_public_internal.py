"""M2 governance: drop the 'public' and 'internal' sensitivity levels

Revision ID: 0033_drop_public_internal
Revises: 0032_stage_models
Create Date: 2026-11-02

WHY THIS EXISTS
───────────────
column_annotations.sensitivity_tag offered four levels. Only two of them do
anything: 'confidential' masks values without the confidential role, and
'restricted' hides and refuses a column without the restricted role. 'public'
and 'internal' behaved exactly like an unset tag — no role needed, nothing
masked, nothing hidden — so they were labels without behaviour. Product
decision (2026-11-02): remove them.

WHAT IT DOES
────────────
  1. Every 'public' / 'internal' tag becomes NULL ("not classified"). This
     changes no query result, because NULL already meant the same thing.
     It also leaves no row empty: measured before the change, every one of
     the 3,810 affected rows on the shared metadata DB carried other content
     (a description, a business description or drift tracking), and the tag
     is not part of the indexed table text, so nothing needs re-embedding.
  2. The CHECK constraint is narrowed to ('confidential', 'restricted').

Order matters: the UPDATE runs first, or the narrower CHECK would reject the
existing rows.

DOWNGRADE restores the four-value CHECK only. Which columns were 'public' or
'internal' is not recoverable from the database after the upgrade.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0033_drop_public_internal"
down_revision: Union[str, None] = "0032_stage_models"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Retired levels → "not classified" (identical behaviour).
    op.execute("""
        UPDATE column_annotations
           SET sensitivity_tag = NULL
         WHERE sensitivity_tag IN ('public', 'internal')
    """)
    # 2. Narrow the CHECK. DROP ... IF EXISTS keeps this re-runnable.
    op.execute("ALTER TABLE column_annotations DROP CONSTRAINT IF EXISTS chk_column_sensitivity_tag")
    op.execute("""
        ALTER TABLE column_annotations
            ADD CONSTRAINT chk_column_sensitivity_tag
            CHECK (sensitivity_tag IN ('confidential', 'restricted'))
    """)


def downgrade() -> None:
    # Widen back to the original four values; the cleared tags stay NULL.
    op.execute("ALTER TABLE column_annotations DROP CONSTRAINT IF EXISTS chk_column_sensitivity_tag")
    op.execute("""
        ALTER TABLE column_annotations
            ADD CONSTRAINT chk_column_sensitivity_tag
            CHECK (sensitivity_tag IN ('public', 'internal', 'confidential', 'restricted'))
    """)
