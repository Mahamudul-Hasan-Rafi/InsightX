"""D1 nullable human-curated annotation metadata; no data backfill.

Revision ID: 0021_normalized_annotations
Revises: 0020_auth_sessions
"""
from alembic import op

revision = "0021_normalized_annotations"
down_revision = "0020_auth_sessions"
branch_labels = depends_on = None

FIELDS = {
    "table_annotations": {"business_description": "TEXT", "synonyms": "JSONB",
        "grain": "TEXT", "semantic_role": "VARCHAR(100)", "business_domains": "JSONB",
        "extended_annotation": "TEXT"},
    "column_annotations": {"business_description": "TEXT", "synonyms": "JSONB",
        "semantic_role": "VARCHAR(100)", "unit": "VARCHAR(255)",
        "temporal_role": "VARCHAR(100)", "value_semantics": "JSONB", "extended_annotation": "TEXT"},
}


def upgrade():
    for table, fields in FIELDS.items():
        for name, kind in fields.items():
            op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {kind}")


def downgrade():
    for table, fields in reversed(list(FIELDS.items())):
        for name in reversed(list(fields)):
            op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {name}")
