"""
app/db/models/insight.py

M4 — Create Insight, extended by M5 (History & Versioning) and M6 (Export,
Share & Embed).

An insight is a whole-conversation PDF REPORT. "Save as Insight" hands the
entire chat history to the narrative LLM (the same one used for per-turn
narratives — see app/core/report_generator.py) to write a longer-form summary,
which is then assembled into a PDF via reportlab and stored in MinIO. The row
in this table is the METADATA pointing at the current head version's PDF; the
actual bytes live in the object, and the version history lives in
`insight_versions` (M5, see 015_create_insight_versions.sql).

`pdf_object_key`, `pdf_filename`, `pdf_size_bytes` always describe the CURRENT
HEAD VERSION. `current_version` is the head version number; the matching
version row in `insight_versions` carries the SAME `pdf_object_key`, plus
every past version's own pointer.

Previously this table stored a per-query snapshot (`nl_query`, `sql`,
`chart_type`, `result_schema`). Migration `011_insights_pdf_export.sql` moved
this table to the report-only design; an intermediate M5/M6 draft briefly
re-added those columns for a per-turn "query_snapshot" kind that was scoped
out on user review. See `014_insight_query_snapshot.sql` (its header explains
why the filename is kept despite the misleading name).
"""
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class Insight(Base):
    __tablename__ = "insights"

    __table_args__ = (
        Index("idx_insights_tenant_user", "tenant_id", "user_id", "created_at"),
        Index("idx_insights_conversation", "conversation_id"),
        # Mirrors the index migration 0010 creates. Declaring it changes no
        # runtime behaviour (SQLAlchemy never needs to know about a DB index to
        # use it, and alembic/env.py's include_object already protects a
        # reflected index that has no metadata counterpart from being dropped)
        # — it just keeps the ORM honest about the real schema, and means the
        # SQLite create_all dev fallback builds the same indexes as Postgres.
        # Every other index added by 0010 was already mirrored here.
        Index("idx_insights_datasource", "datasource_id"),
    )

    id:        Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str]       = mapped_column(String(100), nullable=False)
    user_id:   Mapped[str]       = mapped_column(String(100), nullable=False,
                                                  comment="Owner — reports are listed and fetched per-user (see app/modules/insights/service.py).")

    title: Mapped[str] = mapped_column(String(255), nullable=False)

    # The conversation the CURRENT head version was rendered from. Nullable +
    # ON DELETE SET NULL (not CASCADE, not NOT NULL) even though the API
    # always requires it at creation time — matches ChatArtifact.conversation_id's
    # reasoning: a finished report is a self-contained PDF that shouldn't
    # vanish just because its source conversation was later deleted; it just
    # loses the "jump back to this chat" link.
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Nullable + ON DELETE SET NULL (not CASCADE, not NOT NULL) — a report is
    # a self-contained PDF snapshot that must outlive its source datasource
    # being deleted, same reasoning as conversation_id above. Used by
    # app/modules/insights/service.py to reuse the exact
    # get_allowed_datasources() ABAC check chat/insights already applied,
    # and lets the list/detail views show a datasource badge without an
    # extra join through chat_conversations every time — that access
    # pattern is unaffected by adding the FK, only the "bare, no FK" framing
    # was ever accurate. Reading this column MUST go through the same
    # `if insight.datasource_id else None` guard conversation_id already
    # gets (see insights/service.py's _to_detail_dict/list_insights) — a
    # bare `str(insight.datasource_id)` would silently produce the literal
    # string "None" once a referenced datasource is deleted.
    datasource_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("datasources.id", ondelete="SET NULL"),
        nullable=True,
    )

    # These three describe the CURRENT HEAD VERSION only. A new version
    # regenerates the PDF under a fresh object key, then UPDATEs these three
    # columns to point at it. The previous head's object is preserved because
    # its `insight_versions` row still references it.
    pdf_object_key:  Mapped[str] = mapped_column(Text, nullable=False,
                                                  comment="MinIO object key for the CURRENT head-version PDF.")
    pdf_filename:    Mapped[str] = mapped_column(String(255), nullable=False)
    pdf_size_bytes:  Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    # ── M5: head version pointer ────────────────────────────────────────────
    # Denormalised from insight_versions — matches the MAX(version_number) for
    # this insight and lets list/detail responses show "v3" without a
    # correlated subquery on every read. The versioning service still
    # allocates new numbers with MAX(version_number)+1 against the versions
    # table itself, never by trusting this value — so a drifted counter can't
    # collide two versions onto one number.
    current_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1",
    )

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
