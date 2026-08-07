"""
app/db/models/insight_audit.py

M5 — Insight History & Versioning (Feature 107129, User Story 115257).

Append-only record of every state-changing action taken on an insight:
create, update (title rename), new_version, restore, share, revoke_share,
export, delete.

The two edit-shaped actions are DIFFERENT on purpose:
  'update'      — metadata-only, currently just a title rename via
                  PATCH /api/v1/insights/{id}. Does NOT bump the version;
                  the PDF content is unchanged.
  'new_version' — POST /api/v1/insights/{id}/versions regenerated the PDF from
                  the current conversation and it became the head. `details`
                  records the new version_number.

Story 115257's acceptance criteria only name the restore case ("audit_log table
records: action=restore, insight_id, restored_version, performed_by,
timestamp"), but scoping the table to restores alone would make it useless for
the compliance review the story exists for — so every mutation is recorded.

NAMED `insight_audit_log`, NOT `audit_log`. M10 (Auth & RBAC) has its own
"audit log for authentication events" in its feature scope, and this codebase
has no audit infrastructure yet (the only append-only precedent is
NLQueryHistory). Claiming the bare `audit_log` name for one module's events
would force M10 to either share a table with an unrelated schema or settle for
a worse name later.

WHY NOT JUST USE insight_versions? They answer different questions.
InsightVersion holds CONTENT — "what did this look like at version N".
This holds EVENTS — "who did what, when" — including actions that produce no
new version at all. Revoking a share link is auditable but changes no content;
a version row would be the wrong shape for it.

See database/migrations/016_create_insight_audit_log.sql — that file is the
canonical, reviewable DDL, and documents the retention trade-off in the FK
(currently CASCADE; switch to SET NULL if legal hold is ever required).
"""
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base

# Single source of truth for the allowed actions, so the service layer can
# validate against the same tuple the CHECK constraint enforces instead of
# repeating string literals and drifting.
AUDIT_ACTIONS = (
    "create",
    "update",       # metadata-only (currently: title rename)
    "new_version",  # a fresh PDF was generated and became the head
    "restore",
    "share",
    "revoke_share",
    "export",
    "delete",
)


class InsightAuditLog(Base):
    __tablename__ = "insight_audit_log"

    __table_args__ = (
        CheckConstraint(
            "action IN ('create', 'update', 'new_version', 'restore', "
            "'share', 'revoke_share', 'export', 'delete')",
            name="chk_ial_action",
        ),
        Index("idx_insight_audit_insight", "insight_id", "created_at"),
        Index("idx_insight_audit_tenant", "tenant_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    insight_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("insights.id", ondelete="CASCADE"),
        nullable=False,
    )

    # Denormalised from the parent insight. Unlike InsightVersion (which reaches
    # tenant scoping through its insight), this table is also queried directly
    # for tenant-wide compliance review, so it carries its own tenant_id to keep
    # that a single indexed scan.
    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)

    action: Mapped[str] = mapped_column(String(30), nullable=False)

    # Only set for action='restore' — the version number restored FROM. Named
    # exactly as Story 115257's acceptance criteria specify.
    restored_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Per-action context, e.g. {"format": "xlsx"} or {"visibility": "public"}.
    # JSONB rather than sparse typed columns because the shape differs per
    # action and is only ever read back for display, never filtered on.
    details: Mapped[Optional[Any]] = mapped_column(JSONB, nullable=True)

    # Keycloak `sub` plus display name captured at write time. Denormalising the
    # name is deliberate — an audit trail must stay readable after the actor is
    # renamed or removed from the realm.
    performed_by:      Mapped[str]           = mapped_column(String(100), nullable=False)
    performed_by_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
