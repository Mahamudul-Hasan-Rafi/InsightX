"""
app/db/models/insight.py

M4 — Create Insight. REDESIGNED: an Insight is now a whole-conversation PDF
REPORT, not a single-query snapshot. Pressing "Save as Insight" hands the
entire chat history to the narrative LLM (the same one used for per-turn
narratives — see app/core/report_generator.py) to write a longer-form
summary of everything discussed, which is then assembled into a PDF via
reportlab and stored in MinIO. This model is the metadata row pointing at
that PDF — the actual report content lives in the object, not this table.

Previously this table stored a per-query snapshot (nl_query, sql,
chart_type, result_schema). That data model is gone — see
database/migrations/011_insights_become_reports.sql for the transition.
"""
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class Insight(Base):
    __tablename__ = "insights"

    __table_args__ = (
        Index("idx_insights_tenant_user", "tenant_id", "user_id", "created_at"),
        Index("idx_insights_conversation", "conversation_id"),
    )

    id:        Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str]       = mapped_column(String(100), nullable=False)
    user_id:   Mapped[str]       = mapped_column(String(100), nullable=False,
                                                  comment="Owner — reports are listed and fetched per-user (see app/modules/insights/service.py).")

    title: Mapped[str] = mapped_column(String(255), nullable=False)

    # The conversation this report summarises. Nullable + ON DELETE SET NULL
    # (not CASCADE, not NOT NULL) even though the API always requires it at
    # creation time — matches ChatArtifact.conversation_id's reasoning: a
    # finished report is a self-contained PDF that shouldn't vanish just
    # because its source conversation was later deleted; it just loses the
    # "jump back to this chat" link.
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Bare UUID (no FK), same as the old design — lets
    # app/modules/insights/service.py reuse the exact
    # get_allowed_datasources() ABAC check chat/insights already applied,
    # and lets the list/detail views show a datasource badge without an
    # extra join through chat_conversations every time.
    datasource_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)

    pdf_object_key:  Mapped[str] = mapped_column(Text, nullable=False,
                                                  comment="MinIO object key within settings.minio_bucket.")
    pdf_filename:    Mapped[str] = mapped_column(String(255), nullable=False)
    pdf_size_bytes:  Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
