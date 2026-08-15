"""
app/modules/notifications/router.py

M7 — Notifications & Alerts (Feature 107131).

HTTP layer only — no business logic.

Two routers ship from this one module:
  router          → mounted at /api/v1/notifications  (the drawer's feed)
  activity_router → mounted at /api/v1/activity-log   (admin compliance review)

They live together because they are one feature: the activity trail is what
suspicious_activity.py reads to decide whether to raise a security_alert
notification. Separate router objects only because they need different URL
prefixes.

AUTH
────
The notification feed is a personal resource — plain Depends(get_current_user),
same posture as chat conversations and insights. There is no per-notification
ownership role to check: service._recipient_clauses() scopes every read and
every write to rows the caller may see, and that is enforced in the service so
a future endpoint can't forget it.

`is_admin` is computed HERE, from the caller's realm roles, and passed down as
a bool — the service stays HTTP/identity-unaware. Admins additionally see
broadcast rows (user_id IS NULL), which is how security alerts reach them.

The activity log is admin-only per Story 116900, gated with
require_role("insightx-admin"). That works even though it's a realm rather than
a client role because require_role checks the admin bypass first — the same
trick model_config/router.py's AdminUser alias relies on.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.guards import require_role
from app.core.security import get_current_user
from app.db.models.activity_log import (
    ACCESS_ACTIONS,
    ACTIVITY_ACTIONS,
    USER_ACTIONS,
)
from app.db.session import get_db
from app.modules.notifications import activity_service, service
from app.modules.notifications.schemas import (
    ActivityActionsResponse,
    ActivityLogListResponse,
    MarkReadResponse,
    NotificationListResponse,
    UnreadCountResponse,
)

logger = logging.getLogger(__name__)

CurrentUser = Annotated[dict, Depends(get_current_user)]
# Realm role, gated through require_role's admin bypass — see the module
# docstring and model_config/router.py's identical AdminUser alias.
AdminUser   = Annotated[dict, Depends(require_role("insightx-admin"))]
DB          = Annotated[AsyncSession, Depends(get_db)]

router          = APIRouter()
activity_router = APIRouter()


def _is_admin(current_user: dict) -> bool:
    """
    Realm-role check, matching guards.require_role's own admin test.

    .get("roles", []) rather than ["roles"] because the dev-mode identity dict
    in core/security.py omits some keys — every consumer in this codebase uses
    the defaulted form.
    """
    return "insightx-admin" in current_user.get("roles", [])


# ─────────────────────────────────────────────────────────────────────────
# Notifications — the drawer's feed
# ─────────────────────────────────────────────────────────────────────────

@router.get("")
@router.get(
    "/",
    response_model=NotificationListResponse,
    summary="List the caller's notifications",
    include_in_schema=False,
)
async def list_notifications(
    current_user: CurrentUser,
    db:           DB,
    limit:        int  = Query(30, ge=1, le=100),
    offset:       int  = Query(0, ge=0),
    unread_only:  bool = Query(False, description="Return only unread notifications"),
) -> NotificationListResponse:
    try:
        result = await service.list_notifications(
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            is_admin=_is_admin(current_user),
            limit=limit,
            offset=offset,
            unread_only=unread_only,
            db=db,
        )
        return NotificationListResponse(**result)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not load notifications: {exc}",
        )


@router.get(
    "/unread-count",
    response_model=UnreadCountResponse,
    summary="Unread notification count for the sidebar badge",
)
async def get_unread_count(
    current_user: CurrentUser,
    db:           DB,
) -> UnreadCountResponse:
    """
    Deliberately separate from the list endpoint: the badge polls, the drawer
    doesn't. Fetching 30 rows and their JSONB payloads every poll interval just
    to render one number would be wasteful — this is a single indexed COUNT.
    """
    try:
        unread = await service.count_unread(
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            is_admin=_is_admin(current_user),
            db=db,
        )
        return UnreadCountResponse(unread=unread)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not load unread count: {exc}",
        )


@router.patch(
    "/{notification_id}/read",
    response_model=MarkReadResponse,
    summary="Mark one notification as read",
)
async def mark_notification_read(
    notification_id: str,
    current_user:    CurrentUser,
    db:              DB,
) -> MarkReadResponse:
    try:
        result = await service.mark_read(
            notification_id=notification_id,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            is_admin=_is_admin(current_user),
            db=db,
        )
        await db.commit()
        return MarkReadResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not mark notification read: {exc}",
        )


@router.post(
    "/read-all",
    response_model=MarkReadResponse,
    summary="Mark every visible notification as read",
)
async def mark_all_notifications_read(
    current_user: CurrentUser,
    db:           DB,
) -> MarkReadResponse:
    """
    Backs the drawer's "Mark all read" button. POST rather than PATCH because
    it addresses no single resource.
    """
    try:
        result = await service.mark_all_read(
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            is_admin=_is_admin(current_user),
            db=db,
        )
        await db.commit()
        return MarkReadResponse(**result)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not mark notifications read: {exc}",
        )


# ─────────────────────────────────────────────────────────────────────────
# Activity log — admin-only compliance review (Story 116900)
# ─────────────────────────────────────────────────────────────────────────

@activity_router.get("")
@activity_router.get(
    "/",
    response_model=ActivityLogListResponse,
    summary="Paginated, filterable activity trail (admin only)",
    include_in_schema=False,
)
async def list_activity_log(
    current_user: AdminUser,  # noqa: ARG001 — used purely for auth gating
    db:           DB,
    limit:        int  = Query(50, ge=1, le=200),
    offset:       int  = Query(0, ge=0),
    user_id:      Optional[str] = Query(None, description="Filter by actor's Keycloak sub"),
    action:       Optional[str] = Query(None, description="Filter by action name"),
    category:     Optional[str] = Query(
        "user",
        description=(
            "'user' = product actions (queries, reports, data sources, API "
            "keys) — the Activity Log page. 'access' = sign-in/out events — "
            "the Users page's Access log. 'all' = both."
        ),
    ),
    date_from:    Optional[datetime] = Query(None, description="ISO-8601 lower bound (inclusive)"),
    date_to:      Optional[datetime] = Query(None, description="ISO-8601 upper bound (inclusive)"),
) -> ActivityLogListResponse:
    if action is not None and action not in ACTIVITY_ACTIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown action filter: {action!r}",
        )
    # Defaults to 'user'. Reject an unknown value rather than silently
    # falling back to 'all', which would leak sign-in events onto a page
    # that is meant to have stopped showing them.
    if category not in (None, "user", "access", "all"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown category filter: {category!r}",
        )
    try:
        result = await activity_service.list_activity(
            tenant_id=current_user["tenant_id"],
            limit=limit,
            offset=offset,
            user_id=user_id,
            action=action,
            category=category,
            date_from=date_from,
            date_to=date_to,
            db=db,
        )
        return ActivityLogListResponse(**result)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not load activity log: {exc}",
        )


@activity_router.get(
    "/actions",
    response_model=ActivityActionsResponse,
    summary="The action vocabulary, for the filter dropdown (admin only)",
)
async def list_activity_actions(
    current_user: AdminUser,  # noqa: ARG001 — used purely for auth gating
    category: Optional[str] = Query(
        "user", description="Scope the vocabulary to one page's actions."
    ),
) -> ActivityActionsResponse:
    """
    Served from ACTIVITY_ACTIONS so the frontend filter can't drift from the
    CHECK constraint the way a hardcoded client-side list would.

    Scoped by category for the same reason the list endpoint is: offering
    'Login' in the Activity Log's dropdown would let a user filter to a set
    that page deliberately never shows, and return an empty table with no
    explanation.
    """
    if category == "access":
        actions = list(ACCESS_ACTIONS)
    elif category == "all":
        actions = list(ACTIVITY_ACTIONS)
    else:
        actions = list(USER_ACTIONS)
    return ActivityActionsResponse(actions=actions)
