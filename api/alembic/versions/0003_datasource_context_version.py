"""C1: shared context_version counter on datasources (result-cache invalidation)

Revision ID: 0003_context_version
Revises: 0002_column_types
Create Date: 2026-08-14

The NL->SQL result cache keys on this counter. Bumping it makes every
previously-cached key unreachable across ALL uvicorn workers at once — which
clearing an in-process dict cannot do, since that only affects the one worker
that handled the request.

Mirrors database/migrations/020_datasource_context_version.sql, which is what a
FRESH database gets via the 0001 baseline. Both must stay in step.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0003_context_version"
down_revision: Union[str, None] = "0002_column_types"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # IF NOT EXISTS so this is a no-op on a fresh database, where the 0001
    # baseline already replayed 020_datasource_context_version.sql.
    op.execute("""
        ALTER TABLE datasources
            ADD COLUMN IF NOT EXISTS context_version INTEGER NOT NULL DEFAULT 0;
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE datasources DROP COLUMN IF EXISTS context_version;")
