"""M2: schema-drift tracking columns on table/column annotations

Revision ID: 0004_deviation_tracking
Revises: 0003_context_version
Create Date: 2026-08-15

WHY THIS REVISION EXISTS (read before touching data_type below)
─────────────────────────────────────────────────────────────
This mirrors `database/migrations/019_add_deviation_tracking.sql` from the
`main` branch, which was developed in parallel with this branch's own Alembic
adoption and applied directly (outside Alembic) to the shared metadata DB.
Two branches independently touched `column_annotations` under migration
number "019": this branch's 0002 revision added physical column metadata
(data_type VARCHAR(100), is_nullable, is_primary_key, is_foreign_key) for
SQL-generation context; main's 019 added drift-detection columns
(data_type VARCHAR(255), last_verified_at, needs_review, is_stale) for the
deviation detector. Both used the SAME column name `data_type` for a
related-but-distinct purpose, at DIFFERENT widths.

Verified against the live shared DB before writing this revision (its
alembic_version was already `0003_context_version`, yet `column_annotations.
data_type` was ALREADY VARCHAR(255) with last_verified_at/needs_review/
is_stale all present) — main's raw SQL had been applied there directly,
independently of Alembic, and 0002's own `ADD COLUMN IF NOT EXISTS
data_type VARCHAR(100)` had silently no-op'd against it.

`IF NOT EXISTS` cannot widen an already-existing column, so a naive copy of
main's `ADD COLUMN IF NOT EXISTS data_type VARCHAR(255)` here would be a
no-op on any FRESH database that ran 0002 first in this chain (0002 always
runs before this revision — down_revision below guarantees it) — leaving
data_type permanently stuck at VARCHAR(100) on every fresh install, while
the shared dev DB silently kept the correct 255. That divergence would have
been invisible until an Oracle/MSSQL native type string (routinely over 100
characters, e.g. "NUMBER(38,0) NOT NULL DEFAULT ...") got truncated or
rejected. This revision instead uses `ALTER COLUMN ... TYPE`, which correctly
widens the column whether it currently sits at 100 (fresh DB) or is already
255 (this shared DB) — safe either way because 0002 guarantees the column
exists by the time this revision runs.

Mirrors `database/migrations/019_add_deviation_tracking.sql`.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0004_deviation_tracking"
down_revision: Union[str, None] = "0003_context_version"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Widen, not ADD IF NOT EXISTS — see the module docstring for why. Safe
    # to run whether the column is currently VARCHAR(100) or already 255.
    op.execute("""
        ALTER TABLE column_annotations
            ALTER COLUMN data_type TYPE VARCHAR(255);
    """)

    # These have no equivalent on this branch's own chain — genuinely new,
    # so IF NOT EXISTS is the right (and sufficient) guard.
    op.execute("""
        ALTER TABLE column_annotations
            ADD COLUMN IF NOT EXISTS last_verified_at  TIMESTAMPTZ;
        ALTER TABLE column_annotations
            ADD COLUMN IF NOT EXISTS needs_review       BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE column_annotations
            ADD COLUMN IF NOT EXISTS is_stale           BOOLEAN NOT NULL DEFAULT FALSE;

        ALTER TABLE table_annotations
            ADD COLUMN IF NOT EXISTS needs_review       BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE table_annotations
            ADD COLUMN IF NOT EXISTS is_stale           BOOLEAN NOT NULL DEFAULT FALSE;

        CREATE INDEX IF NOT EXISTS idx_tannot_stale  ON table_annotations  (datasource_id, is_stale);
        CREATE INDEX IF NOT EXISTS idx_cannot_stale  ON column_annotations (datasource_id, is_stale);
        CREATE INDEX IF NOT EXISTS idx_cannot_review ON column_annotations (datasource_id, needs_review);
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX IF EXISTS idx_cannot_review;
        DROP INDEX IF EXISTS idx_cannot_stale;
        DROP INDEX IF EXISTS idx_tannot_stale;

        ALTER TABLE table_annotations  DROP COLUMN IF EXISTS is_stale;
        ALTER TABLE table_annotations  DROP COLUMN IF EXISTS needs_review;

        ALTER TABLE column_annotations DROP COLUMN IF EXISTS is_stale;
        ALTER TABLE column_annotations DROP COLUMN IF EXISTS needs_review;
        ALTER TABLE column_annotations DROP COLUMN IF EXISTS last_verified_at;
    """)
    # Narrow back to what 0002 created — matches this branch's own history.
    op.execute("""
        ALTER TABLE column_annotations
            ALTER COLUMN data_type TYPE VARCHAR(100);
    """)
