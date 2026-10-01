"""Add route + relation to chat_messages for multi-turn intent classification

Revision ID: 0014_chat_message_route_relation
Revises: 0013_repair_age_join_graph
Create Date: 2026-09-17

WHY
───
The structured intent classifier (app/modules/nl_query/intent/) decides, per
turn, a ROUTE (where the turn went) and a RELATION (new_topic, continuation,
refinement, correction, topic_switch). Both have to survive the turn:

  * `route` is shown to the classifier for earlier turns in its compact history
    ("<previous_route>sql_query</previous_route>").
  * `relation` marks topic boundaries. SQL generation for "now break that down
    by district" must only see the turns since the most recent new_topic /
    topic_switch — otherwise SQL from an abandoned topic leaks into the prompt.
    That boundary cannot be recomputed later; it must be recorded when decided.

SAFETY
──────
Both columns are NULLABLE with no default, so the change is metadata-only on
PostgreSQL (no table rewrite) and backward compatible: code that predates this
revision never selects them. Apply this migration BEFORE deploying the code
that reads them — the ORM maps both columns, so new code against an
unmigrated database fails on every chat_messages SELECT.

Existing rows keep NULL. History falls back to the legacy `intent` label for
their route, and a NULL relation simply never acts as a topic boundary.

Idempotent (`IF NOT EXISTS` / `IF EXISTS`), matching 0011's discipline.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0014_chat_message_route_relation"
down_revision: Union[str, None] = "0013_repair_age_join_graph"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE chat_messages
            ADD COLUMN IF NOT EXISTS route    VARCHAR(40),
            ADD COLUMN IF NOT EXISTS relation VARCHAR(20);
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE chat_messages
            DROP COLUMN IF EXISTS relation,
            DROP COLUMN IF EXISTS route;
    """)
