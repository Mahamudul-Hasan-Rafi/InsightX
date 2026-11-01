"""Schema exploration: structured answer column on chat_messages

Revision ID: 0029_chat_schema_exploration
Revises: 0028_merge_code_branches

A `@schema-exploration` chat turn answers a question ABOUT the schema (which
tables and columns hold a concept, how they relate) from InsightX's own
metadata, and the frontend renders it as table cards and relationship lists
rather than as prose. chat_messages had no column able to carry that payload
— `content` is the narrative, `rows`/`columns` a query result, `visualization`
the chart envelope — so without this column the structured answer would exist
only for the live socket session and collapse to its text summary on reload.

JSONB for the same reason `visualization` is. NULL for every other kind of
turn and for every pre-existing row; readers treat NULL as "no structured
answer, render the narrative".

This revision was first written as `0021_chat_message_schema_exploration`,
parented on 0020. That id could never have been applied on PostgreSQL: it is
36 characters and alembic_version.version_num is VARCHAR(32). So nothing can be
stamped with it, and renumbering here strands no database. Alembic-only, like
every revision since 0019 (api/database/migrations/ is frozen).

Idempotent (ADD COLUMN IF NOT EXISTS): the shared dev metadata database already
has this column, added by hand from the old .sql file, and there this revision
only records the stamp.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0029_chat_schema_exploration"
down_revision: Union[str, None] = "0028_merge_code_branches"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS schema_exploration JSONB;")
    op.execute(
        "COMMENT ON COLUMN chat_messages.schema_exploration IS "
        "'Validated structured answer of a @schema-exploration turn (tables, columns, "
        "relationships, join paths), per schema_exploration/schemas.py. NULL for every other turn.';"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE chat_messages DROP COLUMN IF EXISTS schema_exploration;")
