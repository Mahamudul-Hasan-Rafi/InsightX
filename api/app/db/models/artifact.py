"""
app/db/models/artifact.py

Chat artifact storage (MinIO-backed) — persists a record of every
file-like thing a chat turn produced (a CSV export of its result rows, or
the JSON chart spec behind its visualization) so it can be listed in the
"Shared files" sidebar drawer (see web/app/component/modal/Modals.tsx's
ArtifactsDrawer) on a per-user basis, the same way Messenger/Teams show a
"Shared files" panel of everything shared across a conversation history.

The actual bytes live in MinIO (see app/core/object_storage.py); this table
is only the index/metadata over them — `object_key` is the pointer.
"""
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class ChatArtifact(Base):
    __tablename__ = "chat_artifacts"

    __table_args__ = (
        CheckConstraint(
            "artifact_type IN ('csv', 'chart_spec', 'chart_image', 'pdf_report', 'excel_export')",
            name="chk_artifact_type",
        ),
        # The sidebar drawer's primary query: "every artifact for this user,
        # newest first" — scoped by tenant for isolation.
        Index("idx_artifacts_tenant_user", "tenant_id", "user_id", "created_at"),
        Index("idx_artifacts_conversation", "conversation_id"),
    )

    id:        Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[str]       = mapped_column(String(100), nullable=False)
    user_id:   Mapped[str]       = mapped_column(String(100), nullable=False,
                                                  comment="Owner — artifacts are listed on a per-user basis.")

    # Traceability back to the chat turn that produced this artifact.
    # ondelete="SET NULL" (not CASCADE): deleting the conversation should
    # NOT delete the artifact out from under the user — it just becomes an
    # orphaned-but-still-listed file, same as Teams/Slack keep shared files
    # around after a channel's message history scrolls away.
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    message_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)

    artifact_type: Mapped[str] = mapped_column(String(20), nullable=False,
                                                comment="'csv' | 'chart_spec' | 'chart_image' | 'pdf_report' | 'excel_export'")
    title:       Mapped[str]           = mapped_column(String(255), nullable=False,
                                                comment="Human label, e.g. the NL question or chart title.")
    filename:    Mapped[str]           = mapped_column(String(255), nullable=False)
    object_key:  Mapped[str]           = mapped_column(Text, nullable=False,
                                                comment="MinIO object key within settings.minio_bucket.")
    mime_type:   Mapped[str]           = mapped_column(String(100), nullable=False)
    size_bytes:  Mapped[int]           = mapped_column(BigInteger, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
