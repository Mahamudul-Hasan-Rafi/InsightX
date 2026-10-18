"""nl_query_history.error_kind; no backfill. (companion_tables: withdrawn.)

Revision ID: 0023_error_kind_companions
Revises: 0022_m3_column_identity_index

One nullable column:

  nl_query_history.error_kind  TEXT
      WHY a turn failed — one word from ERROR_KINDS in
      app/db/models/nl_query.py (timeout, object_not_found, permission,
      db_error, cancelled, critic_blocked, provider_error, other).
      error_message holds the friendly text the user saw, which cannot tell a
      timeout or a cancellation apart from a logic mistake, so
      knowledge_base/known_mistakes.py could not stop teaching future prompts
      to "avoid" queries that were merely slow. NULL on success and on every
      existing row — legacy rows are deliberately NOT backfilled; an operator
      can tag chosen rows by hand (the SQL is in CLAUDE.local.md).

WITHDRAWN (2026-10-17): table_annotations.companion_tables
──────────────────────────────────────────────────────────
This revision originally also added `table_annotations.companion_tables`
(JSONB): a curated list of tables that table_selector appended after the
semantic top-k. The feature was withdrawn before this revision ran anywhere
under Alembic, and the column was removed from it, because:
  * in later test runs the SQL models used the rule tables even when retrieval
    had NOT selected them — table presence was not the binding constraint,
    the business rules were;
  * auto-appended tables reach the context whether relevant or not, enlarging
    every prompt that touches the parent table;
  * datasource Query Rules (m3_query_rules, revision 0024) replace it: they add
    guidance text, never tables.
The revision id is UNCHANGED (the file name still says "companions") so that
nothing chained after it has to move. Databases where the column was added by
hand keep it until an operator drops it — deliberately not done here, because
dropping it before the new code is deployed breaks every select(TableAnnotation)
of the old code. The manual step, AFTER deploying and restarting the new code:

    ALTER TABLE table_annotations DROP COLUMN IF EXISTS companion_tables;

Idempotent in both directions (ADD/DROP COLUMN IF [NOT] EXISTS), the same
style as 0021, so a re-run or a later re-parenting is a no-op.

ALEMBIC COORDINATION — a second branch also starts at 0020
────────────────────────────────────────────────────────────
Another developer's schema-exploration work adds
`0021_chat_message_schema_exploration` (down_revision "0020_auth_sessions",
adds chat_messages.schema_exploration). It is not in this tree, so this
revision cannot name it (Alembic would fail with "Can't locate revision" and
tests/test_alembic_migrations.py's single-head check would break). When the
branches meet there will be TWO HEADS:

    0020 ─┬─ 0021_normalized_annotations ─ 0022_m3_column_identity_index ─ 0023 (this)
          └─ 0021_chat_message_schema_exploration

Resolve with the rule CLAUDE.md records for the previous collision: the
revision that is NOT yet applied anywhere moves. 0021/0022 here are already
applied to the shared dev metadata DB, so:

  * if the schema-exploration revision is unapplied everywhere, re-parent it
    onto this chain's head (today `0024_query_rules`, which follows this
    revision) and renumber file + id together to the next free number;
  * if it has been applied somewhere, add a merge revision instead, with
    down_revision = (<this chain's head>,
                     "0021_chat_message_schema_exploration").

Both revisions only ADD COLUMN IF NOT EXISTS on unrelated tables, so either
order is safe.

OBSERVED 2026-10-14 (read-only check): the shared dev metadata DB is stamped
`0024_datasource_profile` — a revision that exists in NO local branch. Other
branches have therefore already applied revisions past 0022 there (very likely
including their own `0023_…`). Until those branches are merged into this one,
`alembic upgrade head` from here fails against that DB with "Can't locate
revision identified by '0024_datasource_profile'". This revision — and
`0024_query_rules`, which now depends on it — have been applied nowhere, so
they are the ones that move on merge: re-parent this one onto the merged head
and renumber BOTH files + ids together, keeping their order. Because both are
idempotent, an operator may also run their DDL by hand before the merge; the
revisions are then no-ops when they finally run.

Also note: `0021_chat_message_schema_exploration` is 36 characters, but
alembic/env.py keeps Alembic's default alembic_version table, whose
version_num column is VARCHAR(32). On PostgreSQL the version write will most
likely fail ("value too long") and roll that migration back — keep revision
ids at 32 characters or fewer (this one is 26).
"""
from alembic import op

revision = "0023_error_kind_companions"
down_revision = "0022_m3_column_identity_index"
branch_labels = depends_on = None

# (table, column, type) — applied in order, removed in reverse order.
# Only error_kind: companion_tables was withdrawn (see the docstring).
COLUMNS = (
    ("nl_query_history", "error_kind", "TEXT"),
)


def upgrade():
    for table, name, kind in COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {kind}")


def downgrade():
    for table, name, _kind in reversed(COLUMNS):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {name}")
