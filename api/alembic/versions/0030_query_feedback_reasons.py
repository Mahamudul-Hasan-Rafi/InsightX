"""M3 feedback: reasons and comment on a thumbs-down

Revision ID: 0030_query_feedback_reasons
Revises: 0029_chat_interpretation
Create Date: 2026-10-30

WHY THIS EXISTS
───────────────
A thumbs-down only set nl_query_history.is_correct = FALSE. That says the
answer was wrong but not which part, so known_mistakes.py deliberately never
shows such a row to the SQL model (a bare "wrong" made it distrust SQL that may
have been correct). Every thumbs-down was therefore lost as a learning signal.

The chat now asks why (a multi-select of reasons plus an optional comment).
This revision stores the answer. Phase 1 only RECORDS it — nothing reads these
columns into a prompt; a later, human-reviewed phase decides what becomes a
known mistake.

COLUMNS (all nullable, no backfill)
───────
  feedback_reasons  TEXT[]     codes from app/db/models/nl_query.py
                               FEEDBACK_REASONS (no CHECK constraint, like
                               error_kind — the API validates them)
  feedback_comment  TEXT       the user's own words, ≤ 1000 chars (API-enforced)
  feedback_at       TIMESTAMP  when the rating was last recorded

The comment is user-written free text and may contain personal data; treat it
like chat_messages.content.

Idempotent DDL, matching the earlier nl_query_history revisions.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0030_query_feedback_reasons"
down_revision: Union[str, None] = "0029_chat_interpretation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_reasons TEXT[]")
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_comment TEXT")
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_at TIMESTAMP")


def downgrade() -> None:
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_at")
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_comment")
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_reasons")
