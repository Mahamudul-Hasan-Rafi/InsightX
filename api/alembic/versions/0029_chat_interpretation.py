"""M3 chat: persisted request interpretation on chat_messages

Revision ID: 0029_chat_interpretation
Revises: 0028_merge_code_branches
Create Date: 2026-10-29

WHY THIS EXISTS
───────────────
A follow-up such as "Show me only the details of active employees[name, blood
group, mobile no]" may be rewritten into a standalone question, or judged a
new topic, before SQL generation. Neither the user nor a captured prompt could
see which happened: the stored row kept route/relation (0014) and their
reasons (0023), but not WHAT request was actually answered. A turn that
silently dropped an earlier restriction ("excellent English") was therefore
undiagnosable after the fact, and the chat UI could not say "Interpreted as …"
when a conversation was reopened.

COLUMN
──────
  interpretation  JSONB, nullable — app/modules/nl_query/intent/interpretation.py
                  request_interpretation(): {question, effective_question,
                  rewritten, relation, followup_resolved, refinement_reviewed,
                  route}. Written on the assistant row of SQL turns.

Unlike intent_notes this holds user text (the question and its rewrite) —
the same text chat_messages.content already stores for the user row.

Nullable with no backfill: rows written before this revision and turns that
never reached the question resolver (conversational replies, exports) read NULL.
Idempotent DDL, matching the earlier chat_messages revisions.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0029_chat_interpretation"
down_revision: Union[str, None] = "0028_merge_code_branches"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS interpretation JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE chat_messages DROP COLUMN IF EXISTS interpretation")
