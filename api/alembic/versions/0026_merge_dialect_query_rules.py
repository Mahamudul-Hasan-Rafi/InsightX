"""Merge the two 0023-0025 chains into a single head (no schema change).

Revision ID: 0026_merge_dialect_query_rules
Revises: 0025_datasource_dialect, 0025_rule_required_tables

WHY THIS EXISTS
───────────────
Two branches each added three revisions on top of
0022_m3_column_identity_index, independently and with overlapping numbers:

  dev/context-management   0023_intent_provenance
                           -> 0024_datasource_profile
                           -> 0025_datasource_dialect
  main                     0023_error_kind_companions
                           -> 0024_query_rules
                           -> 0025_rule_required_tables

After the branch merge both chains exist on disk with the same parent, so
Alembic sees two heads and `alembic upgrade head` refuses to run ("Multiple
head revisions are present"). That would stop every container start, because
api/entrypoint.sh migrates before serving. tests/test_alembic_migrations.py
(test_alembic_config_loads_with_single_head) pins the single-head invariant.

This revision only joins the two heads. It creates and alters nothing: the two
chains touch disjoint objects — intent provenance columns, the persisted
datasource profile and datasource_dialects on one side; error-kind companions,
m3_query_rules and its required_tables column on the other — so the order in
which a database applies them does not matter. A database that already ran
either chain upgrades through the other and then stamps this revision.

Revision id 30 characters (alembic_version.version_num is VARCHAR(32)).
"""
from __future__ import annotations

from typing import Sequence, Union

revision: str = "0026_merge_dialect_query_rules"
down_revision: Union[str, Sequence[str], None] = (
    "0025_datasource_dialect",
    "0025_rule_required_tables",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Nothing to do: a merge point only (see the module docstring)."""


def downgrade() -> None:
    """Nothing to undo: downgrading from here splits back into the two heads."""
