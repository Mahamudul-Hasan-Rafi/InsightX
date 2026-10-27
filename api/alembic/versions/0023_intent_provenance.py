"""M3 intent: decision provenance on chat_messages

Revision ID: 0023_intent_provenance
Revises: 0022_m3_column_identity_index
Create Date: 2026-10-03

WHY THIS EXISTS
───────────────
chat_messages already stored WHAT the intent layer decided for each turn
(`route`, `relation`, migration 0014) but not WHY. The reasons — which stage
decided it, which alarms summoned the verifier, which deterministic rules
overrode the small model — were computed on every turn, written to a log line
(IntentDecision.log_fields) and discarded.

So explaining one misrouted turn in production meant reconstructing it from the
stored SQL. The filter-leak bug (an employee-scoped filter inherited by a
workforce-wide question) had to be diagnosed exactly that way. With these four
columns it is one SELECT:

    SELECT route, relation, intent_source, intent_escalations, intent_notes
      FROM chat_messages WHERE id = :id;

COLUMNS
───────
  intent_source          deterministic | lightweight | verifier |
                         lightweight_unverified | fallback | legacy
  intent_escalations     JSONB list of alarm codes, e.g. ["cautious_relation:correction"]
  intent_notes           JSONB list of override / detector codes,
                         e.g. ["relation_forced_new_topic"]
  intent_prompt_version  contract.PROMPT_VERSION in force, e.g. "intent-v6"

The two JSONB lists hold STABLE CODES ONLY, never user text — the same
guarantee log_fields() already relies on (pinned by a unit test).

All nullable: rows written before this revision, and turns no router decided,
simply read NULL. Nothing to backfill.

⚠ REVISION CHAIN — READ BEFORE UPGRADING
───────────────────────────────────────
Numbered 0023, not 0021, on purpose. The shared metadata database is already
stamped `0022_m3_column_identity_index`, applied from work (0021, 0022) that
is not yet committed to any branch. Claiming 0021 here would collide with it.

Historically `down_revision` was 0020 because that was the newest revision
present in this branch. The original 0022 was supplied on 2026-10-11, so this
revision now follows it as originally intended, keeping history linear rather
than creating a merge. Its original 0021_normalized_annotations parent must also
be present before Alembic can resolve and apply the chain.

Do not skip or fabricate the missing parent or stamp a newer revision to hide
it. The DDL remains idempotent for databases where it was applied directly.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0023_intent_provenance"
down_revision: Union[str, None] = "0022_m3_column_identity_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE chat_messages
            ADD COLUMN IF NOT EXISTS intent_source         VARCHAR(30),
            ADD COLUMN IF NOT EXISTS intent_escalations    JSONB,
            ADD COLUMN IF NOT EXISTS intent_notes          JSONB,
            ADD COLUMN IF NOT EXISTS intent_prompt_version VARCHAR(20);
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE chat_messages
            DROP COLUMN IF EXISTS intent_prompt_version,
            DROP COLUMN IF EXISTS intent_notes,
            DROP COLUMN IF EXISTS intent_escalations,
            DROP COLUMN IF EXISTS intent_source;
    """)
