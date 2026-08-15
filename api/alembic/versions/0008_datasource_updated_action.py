"""Add 'datasource_updated' to activity_log's chk_al_action vocabulary

Revision ID: 0008_datasource_updated_action
Revises: 0007_api_keys
Create Date: 2026-08-15

Mirrors `database/migrations/023_add_datasource_updated_action.sql` from
`main` (connection-update feature: PUT /api/v1/datasources/{id}/connection).
Verified against the live shared DB — chk_al_action already includes
'datasource_updated' there. DROP + re-ADD is idempotent regardless of which
variant of the constraint currently exists.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0008_datasource_updated_action"
down_revision: Union[str, None] = "0007_api_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE activity_log DROP CONSTRAINT IF EXISTS chk_al_action;

        ALTER TABLE activity_log ADD CONSTRAINT chk_al_action CHECK (action IN (
            'login', 'login_failed', 'logout',
            'query_executed',
            'datasource_created', 'datasource_updated', 'datasource_deleted',
            'insight_created', 'insight_shared', 'export_downloaded'
        ));
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE activity_log DROP CONSTRAINT IF EXISTS chk_al_action;

        ALTER TABLE activity_log ADD CONSTRAINT chk_al_action CHECK (action IN (
            'login', 'login_failed', 'logout',
            'query_executed',
            'datasource_created', 'datasource_deleted',
            'insight_created', 'insight_shared', 'export_downloaded'
        ));
    """)
