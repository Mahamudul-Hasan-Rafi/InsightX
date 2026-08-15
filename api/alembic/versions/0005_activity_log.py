"""M7: system-wide activity_log table (compliance review + suspicious-activity rule engine)

Revision ID: 0005_activity_log
Revises: 0004_deviation_tracking
Create Date: 2026-08-15

Mirrors `database/migrations/020_create_activity_log.sql` from `main`,
verified against the live shared DB to already exist there (created outside
Alembic before this branch adopted it) — `CREATE TABLE IF NOT EXISTS` makes
replaying it here a safe no-op on that DB and the real bootstrap path for any
fresh one. The `chk_al_action` constraint here intentionally does NOT include
'datasource_updated' — main added that in a later migration (023), replayed
as its own revision (0008) below, matching main's actual history instead of
folding it in early.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0005_activity_log"
down_revision: Union[str, None] = "0004_deviation_tracking"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS activity_log (
            id            UUID         NOT NULL DEFAULT gen_random_uuid(),
            tenant_id     VARCHAR(100) NOT NULL,
            user_id       VARCHAR(100) NOT NULL,
            user_name     VARCHAR(255),
            action        VARCHAR(40)  NOT NULL,
            resource_type VARCHAR(50),
            resource_id   VARCHAR(255),
            ip_address    VARCHAR(45),
            details       JSONB,
            created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_activity_log   PRIMARY KEY (id),
            CONSTRAINT chk_al_action     CHECK (action IN (
                'login', 'login_failed', 'logout',
                'query_executed',
                'datasource_created', 'datasource_deleted',
                'insight_created', 'insight_shared', 'export_downloaded'
            ))
        );

        CREATE INDEX IF NOT EXISTS idx_activity_log_tenant_time
            ON activity_log (tenant_id, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_activity_log_tenant_action_time
            ON activity_log (tenant_id, action, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_activity_log_tenant_user_time
            ON activity_log (tenant_id, user_id, created_at DESC);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS activity_log;")
