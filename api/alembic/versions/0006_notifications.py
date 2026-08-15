"""M7: notifications table (in-app drawer feed)

Revision ID: 0006_notifications
Revises: 0005_activity_log
Create Date: 2026-08-15

Mirrors `database/migrations/021_create_notifications.sql` from `main`,
verified against the live shared DB to already exist there (created outside
Alembic before this branch adopted it) — `CREATE TABLE IF NOT EXISTS` makes
replaying it here a safe no-op on that DB and the real bootstrap path for any
fresh one.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0006_notifications"
down_revision: Union[str, None] = "0005_activity_log"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS notifications (
            id            UUID         NOT NULL DEFAULT gen_random_uuid(),
            tenant_id     VARCHAR(100) NOT NULL,
            user_id       VARCHAR(100),
            type          VARCHAR(30)  NOT NULL,
            title         VARCHAR(255) NOT NULL,
            message       TEXT,
            payload       JSONB,
            is_read       BOOLEAN      NOT NULL DEFAULT FALSE,
            created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_notifications  PRIMARY KEY (id),
            CONSTRAINT chk_notif_type    CHECK (type IN (
                'schema_drift', 'insight_ready', 'insight_failed', 'security_alert'
            ))
        );

        CREATE INDEX IF NOT EXISTS idx_notifications_tenant_time
            ON notifications (tenant_id, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_notifications_unread
            ON notifications (tenant_id, user_id, is_read);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS notifications;")
