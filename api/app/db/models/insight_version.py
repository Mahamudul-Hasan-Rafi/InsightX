"""
app/db/models/insight_version.py

M5 — Insight History & Versioning (Feature 107129, User Story 115255).

One row per saved VERSION of a REPORT insight. Each row carries its own PDF
pointer, so it is a self-contained downloadable artifact.

WHY EACH VERSION HAS ITS OWN PDF POINTER
────────────────────────────────────────
A "version" of a report is a re-render of the whole conversation as it looked
at save time. The conversation may have grown or been edited between saves,
and the LLM synthesis is non-deterministic — regenerating from just the
version's metadata later would give a different document than what the user
saved. So we store the bytes and remember which object key each version owns.

RELATIONSHIP TO `insights`
─────────────────────────
`insights.pdf_object_key` always points at the CURRENT head version's object.
`insight_versions.pdf_object_key` on the row where version_number == current
version is the SAME key. Past versions carry their own separately.

On restore, the new head version row and the restored-from version row share
the same object key — we do NOT duplicate PDF bytes for a restore.

No `tenant_id` column on purpose: every access path reaches a version through
its parent insight, which is already scoped by tenant_id AND user_id in
`app/modules/insights/service.py::_get_owned_insight`. Duplicating tenant_id
here would be a second source of truth that could drift.

See `database/migrations/015_create_insight_versions.sql` — that file is the
canonical, reviewable DDL and documents the write order for create /
new_version / restore.
"""
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class InsightVersion(Base):
    __tablename__ = "insight_versions"

    __table_args__ = (
        # The real guard against two concurrent edits allocating the same
        # number — MAX(version_number)+1 alone is racy under concurrency.
        UniqueConstraint("insight_id", "version_number",
                          name="uq_insight_versions_insight_version"),
        Index("idx_insight_versions_insight", "insight_id", "version_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # CASCADE, unlike insights.conversation_id's SET NULL: a version has no
    # standalone meaning. Deleting the insight takes its whole history.
    insight_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("insights.id", ondelete="CASCADE"),
        nullable=False,
    )

    version_number: Mapped[int] = mapped_column(Integer, nullable=False)

    # The title AT THIS VERSION. Copied from insights.title when the row is
    # written. A later rename via PATCH /insights/{id} does NOT rewrite past
    # rows — the timeline shows the historical title.
    title: Mapped[str] = mapped_column(String(255), nullable=False)

    # ── Per-version PDF pointer ────────────────────────────────────────────
    # MinIO object key, filename and size for THIS version's PDF. On restore,
    # the newly-inserted version row points at the SAME object key as the
    # version being restored — no re-upload, no duplicated bytes.
    pdf_object_key: Mapped[str] = mapped_column(Text,         nullable=False)
    pdf_filename:   Mapped[str] = mapped_column(String(255),  nullable=False)
    pdf_size_bytes: Mapped[int] = mapped_column(BigInteger,   nullable=False, default=0)

    # ── Diff & summary payload ─────────────────────────────────────────────
    # The LLM-generated synthesis for THIS version, stored as plain text so
    # the compare view can do a line-level diff between two versions WITHOUT
    # re-running the LLM (Story 115256's diff would otherwise be prohibitively
    # expensive and non-deterministic).
    synthesis: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # How many assistant turns this version was rendered from — the other
    # half of "what changed" between two versions: v2 covering 15 turns vs v1
    # covering 12 immediately explains size-of-change without diffing text.
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    # Which conversation this version was generated from. Nullable + no FK
    # (soft link) because a conversation may be deleted after a version was
    # saved from it — same reasoning as Insight.conversation_id's ON DELETE
    # SET NULL. The version itself remains self-contained via its PDF pointer.
    source_conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)

    # Keycloak `sub` of whoever saved this version. The display name is
    # DENORMALISED deliberately — an audit record must keep showing who did it
    # even after the user is renamed or removed from the realm.
    created_by:      Mapped[str]           = mapped_column(String(100), nullable=False)
    created_by_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # One-line timeline summary, e.g. "Initial version — 12 turns" /
    # "Regenerated — 15 turns (+3)" / "Restored from v2". Computed
    # deterministically in Python — NOT an LLM call, so restore stays well
    # inside Story 115257's 30-second performance requirement.
    change_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
