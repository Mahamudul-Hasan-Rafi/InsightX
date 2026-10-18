"""
app/db/models/query_rule.py
───────────────────────────
ORM model for DATASOURCE QUERY RULES (migration `0024_query_rules.py`).

WHY THIS EXISTS
───────────────
Tested with two different SQL models (gpt-oss-120b, glm-5.3-flash), the same
failure shape kept recurring: for a multi-clause business definition ("total
late arrivals in 2023") the model builds ALMOST the right query and drops one
or two clauses — a different one each time — and each missing clause moves
the answer by hundreds. The conventions involved ("a current employee is …",
"division means …", "attendance counts only employees inside their
employment window") apply across many questions and tables, but until now
they could only live inside ONE table's annotation, where they were:

  * absent whenever that table was not the one selected,
  * buried in very long schema text, and
  * invisible to the semantic critic, which caps its schema context.

A query rule is a short, curated convention written by the data team for one
(datasource, tenant, schema). It is NOT retrieved by similarity: it applies
either ALWAYS, or when ANY of its trigger tables is among the selected tables
— deterministic, so it never depends on embeddings. A rule only ADDS TEXT to
the SQL prompt (and to the critic): it never adds tables to the context and
never rewrites SQL. See app/modules/query_rules/.

Server defaults and constraint names are declared to match the migration's
DDL so autogenerate reports zero drift (the convention code_domain.py uses).
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TIMESTAMP,
    UniqueConstraint,
    func,
    text as sa_text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


# When a rule applies. Mirrors chk_m3_query_rules_scope in the migration.
#   always — every SQL generation for this (datasource, tenant, schema)
#   tables — only when at least one trigger table is among the selected tables
RULE_SCOPES: tuple[str, ...] = ("always", "tables")

# Length limits. Enforced by the shared validator (app/modules/query_rules/
# rendering.py::validate_rule_fields) AND by CHECK constraints, so a row can
# never exceed them whichever path wrote it. Kept deliberately small: a rule is
# ONE convention, and every character is paid on every prompt it reaches.
MAX_TITLE_CHARS = 120
MAX_RULE_TEXT_CHARS = 2_000
MAX_EXAMPLE_SQL_CHARS = 4_000
# At most this many rule-required tables per rule (migration 0025). Each one
# can be appended to every prompt the rule applies to, so a careless list must
# not flood the context; settings.query_rules_max_required_tables also caps the
# total appended per question.
MAX_REQUIRED_TABLES = 8


class QueryRule(Base):
    """One curated data-source rule rendered into the SQL prompt."""

    __tablename__ = "m3_query_rules"

    __table_args__ = (
        # A title identifies a rule to humans AND is the upsert key for
        # annotation import (merge mode), so it must be unique per scope.
        UniqueConstraint("datasource_id", "tenant_id", "schema_name", "title",
                         name="uq_m3_query_rules_title"),
        CheckConstraint("scope IN ('always', 'tables')", name="chk_m3_query_rules_scope"),
        CheckConstraint(f"char_length(title) <= {MAX_TITLE_CHARS}", name="chk_m3_query_rules_title_len"),
        CheckConstraint(f"char_length(rule_text) <= {MAX_RULE_TEXT_CHARS}",
                        name="chk_m3_query_rules_text_len"),
        CheckConstraint(f"example_sql IS NULL OR char_length(example_sql) <= {MAX_EXAMPLE_SQL_CHARS}",
                        name="chk_m3_query_rules_example_len"),
        # The one read path (table_selector at generation time, and the tab's
        # list) filters on exactly these columns.
        Index("idx_m3_query_rules_scope", "datasource_id", "tenant_id", "schema_name", "enabled"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True,
        default=uuid.uuid4, server_default=sa_text("gen_random_uuid()"),
    )
    # CASCADE: a rule describes one datasource's data and is meaningless once
    # the datasource is gone (same treatment as annotations and code domains).
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("datasources.id", ondelete="CASCADE"), nullable=False,
    )
    tenant_id:   Mapped[str] = mapped_column(Text, nullable=False)
    schema_name: Mapped[str] = mapped_column(Text, nullable=False)

    title:       Mapped[str]           = mapped_column(Text, nullable=False)
    rule_text:   Mapped[str]           = mapped_column(Text, nullable=False)
    # Optional verified SQL fragment showing the canonical pattern. Rendered
    # as "Verified pattern — adapt, don't copy blindly"; never executed.
    example_sql: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    scope: Mapped[str] = mapped_column(Text, nullable=False)
    # Canonical-cased table names (validated against the scope's current
    # tables on write). Required non-empty for scope='tables'; NULL for 'always'.
    trigger_tables: Mapped[Optional[list[str]]] = mapped_column(JSONB, nullable=True)
    # Canonical-cased tables the rule's CONDITIONS need (migration 0025).
    # When the rule applies they are appended to the selection (capped,
    # permission-filtered) — see table_selector._with_query_rules. Allowed for
    # both scopes; NULL when none.
    required_tables: Mapped[Optional[list[str]]] = mapped_column(JSONB, nullable=True)

    enabled:  Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=sa_text("true"))
    # Lower renders first AND is kept first when the character budget is hit.
    priority: Mapped[int]  = mapped_column(Integer, nullable=False, default=100, server_default=sa_text("100"))

    created_by: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now(),
    )
