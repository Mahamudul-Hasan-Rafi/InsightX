"""B3: physical column metadata (type, nullability, key role) on column_annotations

Revision ID: 0002_column_types
Revises: 0001_baseline
Create Date: 2026-08-14

WHY
───
`build_schema_context()` renders the CREATE TABLE context handed to the SQL
model from `column_annotations`, which stored only a name and an optional human
description. The model therefore saw bare column names with NO types:

    CREATE TABLE EKYC.applicant (
        createDate   -- when the record was created
        status
    );

It could not know `createDate` is a DATE (so date arithmetic and casts were
guesswork — the baseline's ORA-00932 "expected NUMBER got INTERVAL DAY TO
SECOND" failure came from exactly this), that `status` is a VARCHAR rather than
a number, or which column is the primary key it should join on.

WHAT IT DOES NOT DO
───────────────────
It does not populate the columns. The values live in the CUSTOMER's database and
must be introspected over a live connection, which a migration cannot do:
  * new/edited annotations pick them up automatically on save;
  * `scripts/backfill_column_types.py` is the one-time catch-up for tables
    annotated before this revision.
Until a column is backfilled its `data_type` is NULL, which the DDL renders as
an explicit `/* type unknown */` marker rather than silently omitting — so
"not yet introspected" can never be mistaken for "this column has no type".

Mirrors `database/migrations/019_column_type_metadata.sql`, which is what a
FRESH database gets via the 0001 baseline. Both must stay in step.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0002_column_types"
down_revision: Union[str, None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # IF NOT EXISTS so this is a no-op on a fresh database, where the 0001
    # baseline already replayed 019_column_type_metadata.sql. Without the
    # guard, `upgrade head` on a new install would fail on a duplicate column.
    op.execute("""
        ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS data_type      VARCHAR(100);
        ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS is_nullable    BOOLEAN;
        ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS is_primary_key BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE column_annotations ADD COLUMN IF NOT EXISTS is_foreign_key BOOLEAN NOT NULL DEFAULT FALSE;
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE column_annotations DROP COLUMN IF EXISTS is_foreign_key;
        ALTER TABLE column_annotations DROP COLUMN IF EXISTS is_primary_key;
        ALTER TABLE column_annotations DROP COLUMN IF EXISTS is_nullable;
        ALTER TABLE column_annotations DROP COLUMN IF EXISTS data_type;
    """)
