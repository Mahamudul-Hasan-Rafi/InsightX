"""M9: token_usage_log cost-accuracy columns (cached_tokens, is_estimated)

Revision ID: 0009_token_usage_cost_accuracy
Revises: 0008_datasource_updated_action
Create Date: 2026-08-15

Mirrors `database/migrations/024_token_usage_cost_accuracy.sql` from `main`.
Verified against the live shared DB — both columns already present there.
`is_estimated` defaults TRUE, the correct reading of every row written
before this migration (all computed locally, not provider-reported).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0009_token_usage_cost_accuracy"
down_revision: Union[str, None] = "0008_datasource_updated_action"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE token_usage_log
            ADD COLUMN IF NOT EXISTS cached_tokens INTEGER;

        ALTER TABLE token_usage_log
            ADD COLUMN IF NOT EXISTS is_estimated BOOLEAN NOT NULL DEFAULT TRUE;

        COMMENT ON COLUMN token_usage_log.cached_tokens IS
            'Prompt-cache hits. A SUBSET of prompt_tokens, billed at the cache rate.';

        COMMENT ON COLUMN token_usage_log.is_estimated IS
            'FALSE when estimated_cost_usd is the provider''s own reported cost; '
            'TRUE when this application computed it from catalog prices.';
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE token_usage_log DROP COLUMN IF EXISTS is_estimated;
        ALTER TABLE token_usage_log DROP COLUMN IF EXISTS cached_tokens;
    """)
