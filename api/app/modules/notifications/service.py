"""
app/modules/notifications/service.py

M7 — Notifications & Alerts (Feature 107131).

Business logic for the in-app notification feed. No HTTP awareness — raises
ValueError for not-found cases, and takes `is_admin` as a plain bool rather
than inspecting a user dict, so the router owns every identity decision.

TWO WAYS TO CREATE A NOTIFICATION, and picking the wrong one breaks things:

  create_notification(...)       — writes into the CALLER'S transaction via
                                   db.flush(). Use only when the caller already
                                   owns a request-scoped session and a failure
                                   SHOULD roll the whole thing back.

  create_notification_safe(...)  — opens its own AsyncSessionLocal, commits it,
                                   and swallows every exception. Use from
                                   anywhere else — background tasks, the chat
                                   pipeline, post-commit hooks.

`_safe` is the default choice for M7. A notification is a courtesy, never the
point of the operation that triggered it: failing a chat answer that was
already computed and persisted, purely because a notification INSERT didn't
land, would be a strictly worse outcome than a missing bell icon. This mirrors
token_usage_service.record_usage_safe(), which exists for the same reason.

Note also that a failed INSERT inside a shared PostgreSQL transaction aborts
that whole transaction — so a "best-effort" write that shares the caller's
session isn't best-effort at all. The isolated session is what actually makes
the guarantee true.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from sqlalchemy import func, or_, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.notification import NOTIFICATION_TYPES, Notification

logger = logging.getLogger(__name__)


def _parse_uuid(value: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


def _recipient_clauses(tenant_id: str, user_id: str, is_admin: bool) -> list:
    """
    The "which rows may this caller see" filter, shared by every read and every
    mark-as-read so they can never disagree.

    Broadcast rows (user_id IS NULL) are visible ONLY to admins — that is what
    Story 116898's "nullable = broadcast to all admins" means in practice, and
    it is enforced here rather than at the call site so a new endpoint can't
    forget it and leak security_alert rows to a regular analyst.
    """
    clauses = [Notification.tenant_id == tenant_id]
    if is_admin:
        clauses.append(
            or_(Notification.user_id == user_id, Notification.user_id.is_(None))
        )
    else:
        clauses.append(Notification.user_id == user_id)
    return clauses


def _to_response_dict(row: Notification) -> dict:
    return {
        "id":           str(row.id),
        "type":         row.type,
        "title":        row.title,
        "message":      row.message,
        "payload":      row.payload,
        "is_read":      bool(row.is_read),
        "is_broadcast": row.user_id is None,
        "created_at":   row.created_at.isoformat(),
    }


# ─────────────────────────────────────────────────────────────────────────
# Reads
# ─────────────────────────────────────────────────────────────────────────

async def list_notifications(
    tenant_id: str,
    user_id:   str,
    is_admin:  bool,
    limit:     int,
    offset:    int,
    db:        AsyncSession,
    unread_only: bool = False,
) -> dict:
    where_clauses = _recipient_clauses(tenant_id, user_id, is_admin)
    if unread_only:
        where_clauses.append(Notification.is_read.is_(False))

    # COUNT in the database, not len() over every fetched id — same reasoning
    # as insights/service.py::list_insights.
    total = (
        await db.execute(
            select(func.count()).select_from(Notification).where(*where_clauses)
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(Notification)
            .where(*where_clauses)
            .order_by(Notification.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()

    return {
        "items":  [_to_response_dict(r) for r in rows],
        "total":  int(total),
        # Deliberately the WHOLE feed's unread count, not this page's — it
        # drives the sidebar badge, which must not change as the user pages.
        "unread": await count_unread(tenant_id, user_id, is_admin, db),
        "limit":  limit,
        "offset": offset,
    }


async def count_unread(
    tenant_id: str,
    user_id:   str,
    is_admin:  bool,
    db:        AsyncSession,
) -> int:
    total = (
        await db.execute(
            select(func.count())
            .select_from(Notification)
            .where(
                *_recipient_clauses(tenant_id, user_id, is_admin),
                Notification.is_read.is_(False),
            )
        )
    ).scalar_one()
    return int(total)


# ─────────────────────────────────────────────────────────────────────────
# Writes — read state
# ─────────────────────────────────────────────────────────────────────────

async def mark_read(
    notification_id: str,
    tenant_id:       str,
    user_id:         str,
    is_admin:        bool,
    db:              AsyncSession,
) -> dict:
    """
    Marks one notification read. Scoped through the same recipient filter as
    the list, so a caller cannot flip the flag on a row they can't see.
    """
    notif_uuid = _parse_uuid(notification_id, "notification_id")

    row = (
        await db.execute(
            select(Notification).where(
                *_recipient_clauses(tenant_id, user_id, is_admin),
                Notification.id == notif_uuid,
            )
        )
    ).scalar_one_or_none()

    if row is None:
        raise ValueError(f"Notification {notification_id!r} not found")

    updated = 0
    if not row.is_read:
        row.is_read = True
        updated = 1
        await db.flush()

    return {
        "updated": updated,
        "unread":  await count_unread(tenant_id, user_id, is_admin, db),
    }


async def mark_all_read(
    tenant_id: str,
    user_id:   str,
    is_admin:  bool,
    db:        AsyncSession,
) -> dict:
    """
    Backs the drawer's "Mark all read" button. A bulk UPDATE rather than a
    fetch-then-loop — the whole point is that the row count is unbounded.
    """
    result = await db.execute(
        sa_update(Notification)
        .where(
            *_recipient_clauses(tenant_id, user_id, is_admin),
            Notification.is_read.is_(False),
        )
        .values(is_read=True)
    )
    await db.flush()

    return {
        "updated": int(result.rowcount or 0),
        "unread":  await count_unread(tenant_id, user_id, is_admin, db),
    }


# ─────────────────────────────────────────────────────────────────────────
# Writes — creation
# ─────────────────────────────────────────────────────────────────────────

async def create_notification(
    *,
    tenant_id: str,
    user_id:   Optional[str],
    type:      str,
    title:     str,
    message:   Optional[str] = None,
    payload:   Optional[dict[str, Any]] = None,
    db:        AsyncSession,
) -> Notification:
    """
    Appends one notification INSIDE the caller's transaction. Never commits —
    the caller's transaction owns it. See the module docstring for when to use
    this instead of create_notification_safe().

    user_id=None means "broadcast to this tenant's admins" (see
    app/db/models/notification.py).
    """
    if type not in NOTIFICATION_TYPES:
        # Fail loud in dev: a typo in a call site is easier to fix than a
        # notification that silently never appears. Same posture as
        # versioning_service.record_audit().
        raise ValueError(f"Unknown notification type: {type!r}")

    row = Notification(
        tenant_id=tenant_id,
        user_id=user_id,
        type=type,
        title=title,
        message=message,
        payload=payload,
    )
    db.add(row)
    await db.flush()
    return row


async def create_notification_safe(
    *,
    tenant_id: str,
    user_id:   Optional[str],
    type:      str,
    title:     str,
    message:   Optional[str] = None,
    payload:   Optional[dict[str, Any]] = None,
) -> None:
    """
    Fire-and-forget notification insert in its OWN session.

    Swallows every exception (logged as a warning): a failed notification write
    must never surface as a user-visible error in whatever triggered it. Same
    contract and structure as token_usage_service.record_usage_safe().
    """
    # Local import to sidestep a circular dep at module-import time — app.main
    # imports this module's router, and app.db.session pulls in engine config.
    from app.db.session import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            await create_notification(
                tenant_id=tenant_id,
                user_id=user_id,
                type=type,
                title=title,
                message=message,
                payload=payload,
                db=db,
            )
            await db.commit()
    except Exception:
        logger.warning(
            "Failed to create %r notification for tenant=%s user=%s (non-fatal). "
            "If you see 'permission denied for table notifications', run: "
            "GRANT ALL PRIVILEGES ON TABLE notifications TO <your_db_user>; "
            "as a PostgreSQL superuser.",
            type, tenant_id, user_id, exc_info=True,
        )


# ─────────────────────────────────────────────────────────────────────────
# Typed emitters — one per notification type
#
# These exist so call sites across the codebase never hand-assemble a title,
# a message or a payload shape. The frontend's deep-link logic reads specific
# payload keys (web/app/component/modal/Modals.tsx::notificationHref), so the
# payload contract lives here, in one place, rather than at N call sites.
# ─────────────────────────────────────────────────────────────────────────

async def notify_schema_drift(
    *,
    tenant_id:       str,
    user_id:         Optional[str],
    datasource_id:   str,
    datasource_name: Optional[str],
    schema_name:     str,
    deviation_count: int,
    summary:         Optional[str] = None,
) -> None:
    """
    User Story 116898 — raised when M2's deviation-detection reconcile flow
    finds schema drift.

    Called from api/app/modules/annotations/deviation_detector.py::
    reconcile_deviations(), once per reconcile, only when it applied at
    least one GENUINE deviation (dropped/retyped/revived items — NOT
    brand-new stub rows on tables nobody has ever annotated, which aren't
    drift and would otherwise spam this on a schema's first-ever reconcile).
    """
    where = f"{datasource_name or datasource_id} · {schema_name}"
    await create_notification_safe(
        tenant_id=tenant_id,
        user_id=user_id,
        type="schema_drift",
        title="Schema drift detected",
        message=summary or (
            f"{deviation_count} schema change"
            f"{'' if deviation_count == 1 else 's'} detected in {where}."
        ),
        payload={
            "datasource_id":   datasource_id,
            "datasource_name": datasource_name,
            "schema_name":     schema_name,
            "deviation_count": deviation_count,
        },
    )


async def notify_insight_ready(
    *,
    tenant_id:       str,
    user_id:         str,
    conversation_id: str,
    message_id:      str,
    question:        str,
    elapsed_seconds: float,
) -> None:
    """User Story 116899 — a long-running chat turn finished successfully."""
    await create_notification_safe(
        tenant_id=tenant_id,
        user_id=user_id,
        type="insight_ready",
        title="Your insight is ready",
        message=(
            f"{_truncate(question, 120)} — finished in {elapsed_seconds:.0f}s."
        ),
        payload={
            "conversation_id": conversation_id,
            "message_id":      message_id,
            "elapsed_seconds": round(elapsed_seconds, 1),
        },
    )


async def notify_insight_failed(
    *,
    tenant_id:       str,
    user_id:         str,
    conversation_id: str,
    question:        str,
    error:           str,
    elapsed_seconds: float,
) -> None:
    """User Story 116899 — a long-running chat turn failed."""
    await create_notification_safe(
        tenant_id=tenant_id,
        user_id=user_id,
        type="insight_failed",
        title="Your insight could not be completed",
        message=f"{_truncate(question, 90)} — {_truncate(error, 140)}",
        payload={
            "conversation_id": conversation_id,
            "elapsed_seconds": round(elapsed_seconds, 1),
        },
    )


async def notify_security_alert(
    *,
    tenant_id: str,
    rule:      str,
    title:     str,
    message:   str,
    details:   Optional[dict[str, Any]] = None,
) -> None:
    """
    User Story 116900 — a suspicious-activity rule fired.

    Always a BROADCAST (user_id=None): a security alert is for whoever is
    administering the tenant, not for the user who happened to trip the rule —
    telling them would be exactly the wrong audience.
    """
    await create_notification_safe(
        tenant_id=tenant_id,
        user_id=None,
        type="security_alert",
        title=title,
        message=message,
        payload={"rule": rule, **(details or {})},
    )


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
