"""
app/db/models/insight_share.py

M6 — Export Insight (Feature 107130, User Stories 115259 + 115260).

A revocable, optionally-expiring share token for one insight. Backs BOTH the
shareable-link story and the embed/iframe story — 115260's acceptance criteria
state outright that it "reuses the insight_shares model from the shareable-link
story", so there is one token per share and /share/{token} and /embed/{token}
are two renderings of the same record.

SECURITY POSTURE
────────────────
visibility='public' means genuinely ANONYMOUS — anyone with the URL reads the
insight without an InsightX session. That is what Story 115259's AC requires
("Public links are viewable by anyone with the URL") and was explicitly
confirmed as the intended posture before implementation. What makes it
acceptable:

  1. share_token is secrets.token_urlsafe(32) → 256 bits. Not guessable.
  2. revoked_at is checked on EVERY resolution, so a leaked link dies instantly.
  3. expires_at time-boxes a share at creation.
  4. Resolution lives in exactly ONE function
     (app/modules/insights/share_service.py::resolve_share), which applies
     revocation → expiry → visibility in that order. No public endpoint
     re-implements those checks.

visibility='private' additionally requires an authenticated viewer whose token
email appears in allowed_emails.

SOFT REVOKE, NEVER DELETE. DELETE /share/{token} sets revoked_at; the row stays
so "this token was revoked on DATE" remains answerable and the audit trail in
InsightAuditLog stays joinable.

See database/migrations/017_create_insight_shares.sql — the canonical DDL.
"""
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base


class InsightShare(Base):
    __tablename__ = "insight_shares"

    __table_args__ = (
        UniqueConstraint("share_token", name="uq_insight_shares_token"),
        CheckConstraint("visibility IN ('public', 'private')", name="chk_is_visibility"),
        Index("idx_insight_shares_insight", "insight_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # CASCADE: a token pointing at a deleted insight is dead weight, and leaving
    # orphaned tokens resolvable would be a security bug rather than a feature.
    insight_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("insights.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Denormalised so anonymous resolution doesn't have to join through
    # `insights` on every public request.
    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)

    # secrets.token_urlsafe(32) → 43 URL-safe chars. VARCHAR(64) leaves headroom
    # to lengthen it later without another migration.
    share_token: Mapped[str] = mapped_column(String(64), nullable=False)

    visibility: Mapped[str] = mapped_column(
        String(10), nullable=False, default="private", server_default="private",
    )

    # Lowercased email addresses. NULL/empty for public shares. JSONB rather
    # than ARRAY(Text) to match the codebase's preference for JSONB on small
    # structured blobs never filtered inside — membership is tested in Python
    # after the row loads.
    allowed_emails: Mapped[Optional[Any]] = mapped_column(JSONB, nullable=True)

    # Story 115260: toggleable "Powered by InsightX" badge on the embed.
    watermark: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true",
    )

    # NO refresh_interval_seconds. Story 115260 originally described the embed
    # as "auto-refreshing data every 5 minutes (configurable)" — that made
    # sense when an insight was a re-runnable query. Now that an insight IS a
    # PDF report, "refresh" means "did the owner save a new version" — which
    # the embed picks up automatically the next time its host page loads it
    # (each mount presigns the CURRENT head's PDF via the public router). No
    # client-side poll needed, no interval to configure, no risk of a mis-set
    # interval hammering MinIO for large PDFs.

    # DateTime(timezone=True) is MANDATORY on both of these — they are the only
    # columns in this model written from Python with timezone-aware datetimes,
    # and asyncpg rejects an aware value bound to a naive column ("can't
    # subtract offset-naive and offset-aware datetimes"). Same trap and the same
    # fix as app/db/models/glossary.py's last_applied_at.
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_by: Mapped[str] = mapped_column(String(100), nullable=False)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
