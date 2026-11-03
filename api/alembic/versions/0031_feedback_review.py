"""M3 feedback: human review of thumbs-down feedback

Revision ID: 0031_feedback_review
Revises: 0030_query_feedback_reasons
Create Date: 2026-10-30

WHY THIS EXISTS
───────────────
0030 records WHY a user rejected an answer (reasons + comment). Nothing could
act on it: known_mistakes.py only reads rows carrying an execution error, and a
thumbs-down on a query that ran has none — measured on 2026-10-30, all 23
thumbs-downs across five datasources lacked one, so none ever reached a prompt.

Feedback is not fed to the SQL model directly: a comment is unverified, applies
to every user of the datasource once it is in a prompt, and is a prompt-
injection surface. A curator reviews each thumbs-down instead and resolves it
into one of the EXISTING curated stores, each of which already has a prompt
reader with its own relevance filters:

  known_mistake  a written diagnosis -> m3_known_mistakes (optional corrected
                 SQL -> nl_query_examples as a reviewed example)
  query_rule     a standing convention -> m3_query_rules (created through the
                 Query Rules API; only its id is recorded here)
  dismissed      not an SQL problem, or the feedback was wrong

COLUMNS on nl_query_history (all nullable, no backfill)
───────
  feedback_review_status  TEXT         NULL = not reviewed; else one of the three
                                       values above (API-validated, no CHECK,
                                       like error_kind)
  feedback_reviewed_by    TEXT         curator's user id
  feedback_reviewed_at    TIMESTAMPTZ
  feedback_review_note    TEXT         curator's note (dismissal reason etc.)
  feedback_review_refs    JSONB        ids of what the review created, so a
                                       reopen can remove exactly that:
                                       {"known_mistake_id", "example_id",
                                        "query_rule_id"}

ALSO: feedback_at TIMESTAMP -> TIMESTAMPTZ. 0030 declared it without a time
zone, so now() was stored in the database session's local time (observed
11:39 for a rating given at 05:39 UTC) while created_at is UTC. Existing values
are reinterpreted in the session time zone they were written in. Guarded so a
second run is a no-op.

None of these columns is mapped on the NLQueryHistory ORM model — see
NL_QUERY_FEEDBACK in app/db/models/nl_query.py for why (a mapped nullable
column is named in every ORM INSERT, which breaks an un-upgraded database).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0031_feedback_review"
down_revision: Union[str, None] = "0030_query_feedback_reasons"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_review_status TEXT")
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_reviewed_by TEXT")
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_reviewed_at TIMESTAMPTZ")
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_review_note TEXT")
    op.execute("ALTER TABLE nl_query_history ADD COLUMN IF NOT EXISTS feedback_review_refs JSONB")
    # The review queue lists a datasource's unreviewed thumbs-downs.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_nl_query_history_feedback_review
        ON nl_query_history (datasource_id, schema_name, feedback_review_status)
        WHERE is_correct = FALSE
    """)
    op.execute("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name = 'nl_query_history' AND column_name = 'feedback_at'
                       AND data_type = 'timestamp without time zone') THEN
            ALTER TABLE nl_query_history
              ALTER COLUMN feedback_at TYPE TIMESTAMPTZ
              USING feedback_at AT TIME ZONE current_setting('TimeZone');
          END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM information_schema.columns
                     WHERE table_name = 'nl_query_history' AND column_name = 'feedback_at'
                       AND data_type = 'timestamp with time zone') THEN
            ALTER TABLE nl_query_history
              ALTER COLUMN feedback_at TYPE TIMESTAMP
              USING feedback_at AT TIME ZONE current_setting('TimeZone');
          END IF;
        END $$
    """)
    op.execute("DROP INDEX IF EXISTS idx_nl_query_history_feedback_review")
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_review_refs")
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_review_note")
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_reviewed_at")
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_reviewed_by")
    op.execute("ALTER TABLE nl_query_history DROP COLUMN IF EXISTS feedback_review_status")
