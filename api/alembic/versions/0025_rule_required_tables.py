"""m3_query_rules.required_tables — tables a rule's conditions need.

Revision ID: 0025_rule_required_tables
Revises: 0024_query_rules

One nullable JSONB column, the same type as trigger_tables: the canonical
names of the tables a query rule's CONDITIONS need (e.g. a holiday table for a
"working day" definition). When the rule applies, table_selector appends them
to the selection, so the model is allowed to use them and the validators know
their columns.

WHY (measured 2026-10-18, six attendance questions, gpt-oss-120b): when a
rule's table WAS listed in the prompt the model applied the rule's clause every
time; when it was NOT, in 1 of 15 cases — the manifest ("ONLY use these") and
rules 2/3 forbid unlisted tables. The holiday and movement tables the rules
name were never selected by retrieval and never used in 6 of 6 runs.

Not the withdrawn companion-tables feature: it is tied to a curated rule the
data team wrote, applies only when that rule applies, is visible in the rule,
is capped (settings.query_rules_max_required_tables) and respects permissions.

Idempotent (ADD / DROP COLUMN IF [NOT] EXISTS), so an operator may run the DDL
by hand on the shared dev DB (stamped with another branch's revision) and this
revision is then a no-op. Revision id 25 characters (VARCHAR(32) limit).
"""
from alembic import op

revision = "0025_rule_required_tables"
down_revision = "0024_query_rules"
branch_labels = depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE m3_query_rules ADD COLUMN IF NOT EXISTS required_tables JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE m3_query_rules DROP COLUMN IF EXISTS required_tables")
