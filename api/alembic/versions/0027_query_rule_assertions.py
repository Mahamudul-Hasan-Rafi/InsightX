"""m3_query_rules.assertions — machine-checkable clauses of a curated rule.

Revision ID: 0027_rule_assertions
Revises: 0026_merge_dialect_query_rules

A query rule's `rule_text` is prose for the model. `assertions` is the same
rule's SMALL, mechanically checkable core, read by
app/modules/nl_query/rule_checks.py in the semantic critic's deterministic
pre-check band (beside the Cartesian, resolved-code and filter-carry-over
checks) — so a violated rule is caught by a parser rather than argued about by
a reviewer model.

WHY (measured 2026-10-23, ORBHRM). Rule "Leave days and leave categories"
states that days taken come from PYLEVAPR.PYSTRDTE..PYCLSDTE and says in as
many words: "PYFRMDTE..PYENDDTE is the requested range; never use it for days
taken." On the golden set the pipeline used PYLEVDTL.PYFRMDTE/PYENDDTE anyway
on H51 (both arms), and on H52/H76 in the baseline arm — with the rule rendered
FIRST of seven in the prompt and PYLEVAPR already among the selected tables.
Neither more context nor a required-table binding could have fixed it: the
model had everything and disobeyed. Nothing in the pipeline then checked.

Deliberately NOT a new table: an assertion has no identity, lifetime or
permissions of its own — it is part of the rule a data-team member wrote, and
must be created, edited, exported and deleted with it.

Idempotent (ADD / DROP COLUMN IF [NOT] EXISTS) so an operator may apply the
DDL by hand on a database stamped with another branch's revision, after which
this revision is a no-op. Revision id is 21 characters (VARCHAR(32) limit).
"""
from alembic import op

revision = "0027_rule_assertions"
down_revision = "0026_merge_dialect_query_rules"
branch_labels = depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE m3_query_rules ADD COLUMN IF NOT EXISTS assertions JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE m3_query_rules DROP COLUMN IF EXISTS assertions")
