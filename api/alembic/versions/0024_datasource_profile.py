"""datasource_profiles — one business-level description per datasource/schema

Revision ID: 0024_datasource_profile
Revises: 0023_intent_provenance
Create Date: 2026-10-07

WHAT THIS IS FOR
────────────────
A cache of something derivable: the business summary, subject list and example
questions a model writes once from a schema's table inventory
(app/modules/nl_query/datasource_profile.py).

MEASURED REASON IT EXISTS. Before it, three places described a datasource by
concatenating per-table text, and on EKYC — 45 tables, 39 described, ZERO
business_domain tags — the user-facing refusal read:

    "Sorry — I can only answer questions about the data in this source: Static
     reference data for Bangladesh's top-level administrative; Represents the
     actual bank product/account being opened through the."

The generated profile for the same schema reads "A banking system that manages
customer onboarding, account opening, loan applications, and related compliance
and audit records."

THE TABLE IS OPTIONAL, BY DESIGN
────────────────────────────────
`datasource_profile.py` never assumes this table exists: a missing table is
caught once and the profile is held in process memory instead. So the feature
works before this migration is applied and merely stops surviving a restart.
That is also why nothing here is NOT NULL beyond the keys — a half-filled
profile is a normal degraded state, not a constraint violation.

NUMBERING — READ BEFORE APPLYING
────────────────────────────────
`down_revision` is "0023_intent_provenance", the newest revision in THIS branch.
Historically 0023 pointed at 0020 while the shared development database was
stamped 0022_m3_column_identity_index. On 2026-10-11 the original 0022 was added
and 0023 was repointed to it. The original 0021_normalized_annotations parent
must also be present to resolve this linear chain. Do not merge heads or stamp
past a missing revision.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024_datasource_profile"
down_revision: Union[str, None] = "0023_intent_provenance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "datasource_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("datasource_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("schema_name", sa.String(length=255), nullable=False),
        # One business sentence, a comma-separated subject list, and up to four
        # {topic, question} examples. All nullable: a model may produce a good
        # summary and unusable questions, and half a profile still beats none.
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("subjects", sa.Text(), nullable=True),
        sa.Column("questions", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        # SHA-256 of the table inventory the profile was built from. The profile
        # is a pure function of that text, so an unchanged fingerprint means an
        # unchanged profile and no model call — the same test `index_schema`
        # applies to `embedded_text`.
        sa.Column("source_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("NOW()"), nullable=False),
        # CASCADE like every other per-datasource artifact since 0010: a profile
        # describes a datasource and is meaningless once it is gone.
        sa.ForeignKeyConstraint(["datasource_id"], ["datasources.id"], ondelete="CASCADE"),
        # The upsert in save_profile() targets (datasource_id, schema_name), so
        # this constraint is what makes ON CONFLICT resolvable at all. tenant_id
        # is deliberately NOT in the key: a datasource belongs to one tenant, and
        # including it would permit two rows for one schema.
        sa.UniqueConstraint("datasource_id", "schema_name", name="uq_datasource_profile"),
    )


def downgrade() -> None:
    op.drop_table("datasource_profiles")
