"""M11: api_keys table (external NL-to-SQL API authentication)

Revision ID: 0007_api_keys
Revises: 0006_notifications
Create Date: 2026-08-15

Mirrors `database/migrations/022_create_api_keys.sql` from `main`, verified
against the live shared DB to already exist there (created outside Alembic
before this branch adopted it) — `CREATE TABLE IF NOT EXISTS` makes replaying
it here a safe no-op on that DB and the real bootstrap path for any fresh one.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0007_api_keys"
down_revision: Union[str, None] = "0006_notifications"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS api_keys (
            id              UUID         NOT NULL DEFAULT gen_random_uuid(),
            tenant_id       VARCHAR(100) NOT NULL,
            name            VARCHAR(255) NOT NULL,
            key_hash        VARCHAR(64)  NOT NULL,
            key_prefix      VARCHAR(16)  NOT NULL,
            last_four       VARCHAR(8)   NOT NULL,
            scopes          JSONB        NOT NULL DEFAULT '[]'::jsonb,
            created_by      VARCHAR(100) NOT NULL,
            created_by_name VARCHAR(255),
            last_used_at    TIMESTAMPTZ,
            revoked_at      TIMESTAMPTZ,
            created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),

            CONSTRAINT pk_api_keys       PRIMARY KEY (id),
            CONSTRAINT uq_api_keys_hash  UNIQUE (key_hash)
        );

        CREATE INDEX IF NOT EXISTS idx_api_keys_tenant_time
            ON api_keys (tenant_id, created_at DESC);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS api_keys;")
