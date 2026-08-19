"""
app/db/models/activity_log.py

M7 — Notifications & Alerts (Feature 107131, User Story 116900).

System-wide, append-only record of who did what and when, across every module.
Two consumers, both named by the story:
  1. GET /api/v1/activity-log/ — admin-only compliance review, filterable by
     user / action / date range.
  2. app/modules/notifications/suspicious_activity.py — the rule engine reads
     recent rows back to decide whether to raise a 'security_alert'
     notification.

Consumer 2 is why this is a table and not just log lines: a rule like "more
than N exports in 5 minutes" has to COUNT prior events, which means they have
to be queryable.

WHY A SEPARATE TABLE FROM insight_audit_log
───────────────────────────────────────────
app/db/models/insight_audit.py deliberately took the `insight_` prefix and left
the generic name free, reasoning that a system-wide audit log was a separate
concern that would want it later. This is that table, so it takes the generic
name as that model intended.

They stay separate because they answer different questions at different grains.
InsightAuditLog is per-insight and FK-CASCADEs with its insight — delete the
insight and its trail goes with it, correct for a personal artifact's own
history. This is per-tenant, has no FK to anything, and must SURVIVE deletion
of whatever it references: "user X deleted datasource Y" is exactly what a
compliance review needs after Y is gone.

That does mean insight create/share/export actions are recorded twice, once in
each table. Accepted deliberately — they serve different queries ("everything
that happened to THIS insight" vs. "everything THIS user did"), and neither can
answer the other's question without the duplication.

`details`, NOT `metadata`
─────────────────────────
Story 116900's schema calls this column `metadata`. That name is unusable as a
SQLAlchemy Declarative attribute — `Base.metadata` is the MetaData registry and
declaring a mapped column named `metadata` raises InvalidRequestError at import
time. Renamed to `details`, which is also what InsightAuditLog.details (same
free-form-JSONB-context role) is already called.

See database/migrations/020_create_activity_log.sql — the canonical DDL.
"""
import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import CheckConstraint, DateTime, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.base import Base

# Single source of truth for the allowed actions, so log_activity() can
# validate against the same tuple the CHECK constraint enforces instead of
# call sites repeating string literals and drifting. Mirrors chk_al_action in
# 020_create_activity_log.sql.
ACTIVITY_ACTIONS = (
    # ── M10 — auth ──────────────────────────────────────────────────────────
    "login",
    # NOTE: 'login_failed' can only ever be raised for OAuth-callback failures
    # (CSRF/PKCE/token-exchange), never for a wrong password — Keycloak hosts
    # the login form itself and re-renders it without the browser ever
    # reaching this backend. See suspicious_activity.py's FAILED_LOGIN rule.
    "login_failed",
    "logout",
    # ── M3 — NL-to-SQL ──────────────────────────────────────────────────────
    "query_executed",
    # ── M1 — datasources ────────────────────────────────────────────────────
    "datasource_created",
    "datasource_updated",   # connection repointed at a different database
    "datasource_deleted",
    # ── M4 / M6 — insights ──────────────────────────────────────────────────
    "insight_created",
    "insight_shared",
    "export_downloaded",
)

# ─────────────────────────────────────────────────────────────────────────
# Two audiences, one table.
#
# The product splits this trail across two pages: /activity-log answers
# "what did people DO in the product" (queries, reports, data sources, API
# keys), while /users answers "who signed in, when, from where". Mixing them
# made the activity log mostly login noise and buried the actual work.
#
# This is a READ-SIDE classification only — one table, one write path, one
# CHECK constraint. No migration, so historical rows classify correctly too,
# and the suspicious-activity rules (which key off failed logins) are
# untouched.
#
# ACCESS_ACTIONS is the explicit list; USER_ACTIONS is everything else, so a
# newly added action shows up on the activity log by default rather than
# silently vanishing from both views.
# ─────────────────────────────────────────────────────────────────────────
ACCESS_ACTIONS = (
    "login",
    "login_failed",
    "logout",
)

USER_ACTIONS = tuple(a for a in ACTIVITY_ACTIONS if a not in ACCESS_ACTIONS)


class ActivityLog(Base):
    __tablename__ = "activity_log"

    __table_args__ = (
        CheckConstraint(
            "action IN ("
            "'login', 'login_failed', 'logout', "
            "'query_executed', "
            "'datasource_created', 'datasource_updated', 'datasource_deleted', "
            "'insight_created', 'insight_shared', 'export_downloaded'"
            ")",
            name="chk_al_action",
        ),
        Index("idx_activity_log_tenant_time", "tenant_id", "created_at"),
        Index("idx_activity_log_tenant_action_time", "tenant_id", "action", "created_at"),
        Index("idx_activity_log_tenant_user_time", "tenant_id", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Same String(100) tenant column shape every other module uses.
    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False)

    # Keycloak `sub` of the actor, plus their display name captured at write
    # time. The name is denormalised deliberately, same reason
    # InsightAuditLog.performed_by_name is: an audit trail has to stay readable
    # after the actor is renamed or removed from the realm.
    user_id:   Mapped[str]           = mapped_column(String(100), nullable=False)
    user_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    action: Mapped[str] = mapped_column(String(40), nullable=False)

    # What the action was performed ON, when meaningful. Free-form strings
    # rather than FKs precisely because this table must outlive the rows it
    # points at. Both NULL for actions with no object, e.g. 'login'.
    resource_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    resource_id:   Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # 45 chars is the longest possible IPv6 text form. Nullable: the value comes
    # from the HTTP request, and service-layer/background callers have none —
    # see the module docstring in app/modules/notifications/activity_service.py.
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)

    # Free-form per-action context, e.g. {"engine": "postgresql"}. Named
    # `details`, not `metadata` — see the module docstring.
    details: Mapped[Optional[Any]] = mapped_column(JSONB, nullable=True)

    # DateTime(timezone=True) is MANDATORY here — suspicious_activity.py's
    # velocity checks compare this against datetime.now(timezone.utc)
    # (tz-aware), and asyncpg rejects an aware value bound to a naive column
    # ("can't subtract offset-naive and offset-aware datetimes"). Same trap
    # and same fix as app/db/models/api_key.py's last_used_at/revoked_at and
    # app/db/models/notification.py's created_at.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
