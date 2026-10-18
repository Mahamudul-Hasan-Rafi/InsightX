"""
app/db/models/glossary.py

M8 — Tools Glossary (partial implementation, no formal user stories yet —
built directly from the feature owner's functional spec, cross-checked
against Feature 107132's overview/scope in Module_Details.md).

A GlossaryTerm is DATASOURCE-SCOPED, not tenant-wide — each term belongs to
exactly one registered datasource (and, via its default_schema, one
schema). This replaced an earlier tenant-wide design with a free-text
related_tables hint: the same acronym can mean something different in two
different connected systems, so "which database is this term FOR" needs to
be an unambiguous, structural fact, not an optional hint. A GlossaryTerm is
used two ways:
  1. Displayed on the /glossary page for browsing/reference (every term,
     across every datasource, each showing which one it belongs to).
  2. Optionally attached to a chat message (via the composer's "@" picker,
     scoped to the CURRENT conversation's datasource only — see
     app/modules/glossary/service.py's list_terms() datasource_id filter)
     to inject its definition into the SQL-generation prompt, removing
     ambiguity the LLM would otherwise have to guess at — see
     app/modules/nl_query/agent/nodes/sql_generator.py.
"""
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class GlossaryTerm(Base):
    __tablename__ = "glossary_terms"

    __table_args__ = (
        # Uniqueness is scoped PER DATASOURCE, not just per tenant — the
        # same keyword ("NPL") can carry a different definition in two
        # different connected systems, so both are allowed to coexist.
        UniqueConstraint("tenant_id", "datasource_id", "keyword", name="uq_glossary_tenant_ds_keyword"),
        Index("idx_glossary_tenant", "tenant_id"),
        Index("idx_glossary_datasource", "datasource_id"),
    )

    id:        Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str]       = mapped_column(String(100), nullable=False)

    # Which registered datasource (and, via its default_schema, which
    # schema) this term belongs to — mandatory. ON DELETE CASCADE: unlike
    # Insight.datasource_id (a saved snapshot that should outlive its
    # source being removed), a glossary definition IS a pointer to that
    # database's vocabulary and has no independent meaning once the
    # datasource is gone.
    datasource_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("datasources.id", ondelete="CASCADE"),
        nullable=False,
    )

    keyword:     Mapped[str] = mapped_column(String(100), nullable=False,
                                              comment="Short form, e.g. 'NPL', 'CASA'.")
    long_form:   Mapped[Optional[str]] = mapped_column(String(255), nullable=True,
                                              comment="Optional expanded form, e.g. 'Non-Performing Loan'.")
    description: Mapped[str] = mapped_column(Text, nullable=False,
                                              comment="Mandatory definition/business rule for this term.")

    # Free-text label shown as a colour-coded pill on the glossary card
    # (e.g. 'Risk', 'Deposits', 'Accounts', 'Segments' in the mockup).
    # Intentionally NOT an enum — banking glossaries span more categories
    # than any fixed list would anticipate; the frontend derives a
    # consistent pill colour from the string itself (see
    # web/app/glossary/page.tsx's categoryTint()).
    category: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)

    # Set (to NOW()) by app/modules/glossary/service.py's mark_applied()
    # whenever a chat message references this term via the composer's "@"
    # picker — see app/modules/chat/service.py's run_message_pipeline().
    # NULL = never used in chat yet. The frontend shows the "Applied in
    # chat" badge purely based on whether this is set, not a usage count.
    #
    # DateTime(timezone=True) is required here (unlike created_at/updated_at
    # below, which are server_default=func.now()-computed and never have a
    # Python value bound for them): mark_applied() sets this explicitly from
    # Python as datetime.now(timezone.utc) — a timezone-AWARE value. Without
    # this annotation, SQLAlchemy defaults to a naive DateTime mapping and
    # asks asyncpg to bind it as TIMESTAMP WITHOUT TIME ZONE regardless of
    # the column's actual (correct, TIMESTAMPTZ) type in Postgres — asyncpg
    # then rejects the aware value with "can't subtract offset-naive and
    # offset-aware datetimes".
    last_applied_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # ── Structured code binding (Phase B2, migration 0014) ─────────────────
    # Optional. When set, this term is matched AUTOMATICALLY against every
    # question for its datasource (app/modules/glossary/resolution.py) and
    # injected into SQL generation as a hard constraint, e.g.
    #   {"table": "PYCODMAS", "discriminator": "PYHDRCDE",
    #    "discriminator_value": "LV", "code_column": "PYSOFCDE",
    #    "codes": ["003"],
    #    "note": "Org convention: sick leave means Medical Leave (003)."}
    # Shape is validated by glossary/schemas.py::ResolvesTo. This exists
    # because WHICH code a business phrase means is organisational convention
    # that no amount of retrieval can recover. Terms WITHOUT a binding keep
    # their original behaviour (explicit "@" attachment only).
    resolves_to: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    created_by: Mapped[str] = mapped_column(String(100), nullable=False,
                                             comment="User ID of the admin who created this term.")
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
