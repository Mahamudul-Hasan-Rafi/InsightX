"""
app/db/models/notification.py

M7 — Notifications & Alerts (Feature 107131, User Stories 116898 / 116899 / 116900).

One in-app notification. Every M7 type shares this table rather than getting
its own, because the drawer renders them as a single merged, time-ordered feed
and the only per-type difference is which icon/tint the frontend picks and
where clicking the row deep-links to.

BROADCAST ROWS: user_id IS NULL
───────────────────────────────
Story 116898 specifies user_id as "nullable = broadcast to all admins". That is
a READ-TIME filter, not a fan-out write: one NULL-user row is inserted, and
service.list_notifications() includes those rows in a caller's feed only when
the caller holds the `insightx-admin` realm role.

Inserting one row per admin isn't possible here — identity comes exclusively
from the caller's Keycloak JWT and there is no users table anywhere in
app/db/models/, so the admin roster cannot be enumerated at write time.
(app/core/keycloak_roles.py talks to Keycloak's Admin API, but only to PUBLISH
roles, never to list role members.)

Consequence, accepted deliberately: `is_read` lives on the row exactly as the
story's schema specifies, so one admin marking a broadcast row read marks it
read for every admin. Per-viewer read state would need a second
notification_reads(notification_id, user_id) table, which the story doesn't ask
for and which isn't worth it at this deployment's admin count.

WHY NOT REUSE insight_audit_log: that table records what HAPPENED to one
insight, for compliance review. This one records what a USER still needs to
SEE, and carries mutable per-user state (is_read). Different lifetime,
different consumer, different shape.

See database/migrations/019_create_notifications.sql — the canonical DDL.
"""
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base

# Single source of truth for the allowed types, so the service layer can
# validate against the same tuple the CHECK constraint enforces instead of
# repeating string literals and drifting. Mirrors chk_notif_type in
# 019_create_notifications.sql, and the DeviationType-style union in
# web/lib/types/interface/features/notification.interface.ts.
NOTIFICATION_TYPES = (
    "schema_drift",    # M2 deviation detection found DDL drift (US 116898)
    "insight_ready",   # a long-running chat query finished OK (US 116899)
    "insight_failed",  # ...or errored
    "security_alert",  # the suspicious-activity rule engine fired (US 116900)
)


class Notification(Base):
    __tablename__ = "notifications"

    __table_args__ = (
        CheckConstraint(
            "type IN ('schema_drift', 'insight_ready', 'insight_failed', 'security_alert')",
            name="chk_notif_type",
        ),
        Index("idx_notifications_tenant_time", "tenant_id", "created_at"),
        Index("idx_notifications_unread", "tenant_id", "user_id", "is_read"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Same String(100) tenant column shape every other module uses — the
    # Keycloak claim / realm-fallback string, never a FK.
    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)

    # Keycloak `sub` of the recipient. NULL = broadcast to this tenant's admins
    # (see the module docstring). Deliberately not a FK — there is no users table.
    user_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    type: Mapped[str] = mapped_column(String(30), nullable=False)

    title:   Mapped[str]           = mapped_column(String(255), nullable=False)
    message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Per-type context the frontend needs to build a deep-link, e.g.
    # {"conversation_id": "...", "message_id": "..."} for insight_ready.
    # JSONB rather than sparse typed columns because the shape differs per type
    # and is only ever read back for display/linking, never filtered on.
    payload: Mapped[Optional[Any]] = mapped_column(JSONB, nullable=True)

    is_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
    )

    # DateTime(timezone=True) is MANDATORY here — suspicious_activity.py's
    # cooldown checks compare this against datetime.now(timezone.utc)
    # (tz-aware), and asyncpg rejects an aware value bound to a naive column
    # ("can't subtract offset-naive and offset-aware datetimes"). Same trap
    # and same fix as app/db/models/api_key.py's last_used_at/revoked_at,
    # insight_share.py's expires_at/revoked_at, and glossary.py's
    # last_applied_at.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
