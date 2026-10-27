"""Join generic lookup and rule-assertion migration paths without changing schema.

Revision ID: 0028_merge_code_branches
Revises: 0026_generic_code_lookups, 0027_rule_assertions

The two revisions were applied independently after their branches diverged.
The metadata database is already stamped at 0027_rule_assertions, while another
environment may be stamped at 0026_generic_code_lookups. A merge revision keeps
both existing revision identities intact: upgrading either database applies
the other path before recording this single head.
"""
from __future__ import annotations

from typing import Sequence, Union

revision: str = "0028_merge_code_branches"
down_revision: Union[str, Sequence[str], None] = (
    "0026_generic_code_lookups",
    "0027_rule_assertions",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Both parents own their DDL; this revision only joins their histories."""


def downgrade() -> None:
    """Downgrading to this point leaves both parent revisions as heads."""
