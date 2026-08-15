"""app/modules/notifications/schemas.py — M7 Notifications & Alerts."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

# Mirrors NOTIFICATION_TYPES in app/db/models/notification.py and the
# chk_notif_type CHECK constraint. Keep the three in sync.
NotificationType = Literal[
    "schema_drift", "insight_ready", "insight_failed", "security_alert"
]

# Mirrors ACTIVITY_ACTIONS in app/db/models/activity_log.py and chk_al_action.
ActivityAction = Literal[
    "login", "login_failed", "logout",
    "query_executed",
    "datasource_created", "datasource_updated", "datasource_deleted",
    "insight_created", "insight_shared", "export_downloaded",
]


class NotificationResponse(BaseModel):
    id:         str
    type:       NotificationType
    title:      str
    message:    Optional[str] = None
    # Per-type deep-link context — see app/db/models/notification.py.
    payload:    Optional[dict[str, Any]] = None
    is_read:    bool
    # True when this row is a tenant-wide broadcast (user_id IS NULL) rather
    # than addressed to the caller personally. Surfaced so the drawer can
    # explain why marking it read affects other admins too.
    is_broadcast: bool = False
    created_at: str


class NotificationListResponse(BaseModel):
    items:  list[NotificationResponse]
    total:  int
    # Unread count across the caller's WHOLE feed, not just this page — it
    # drives the sidebar badge, which must not change when paging.
    unread: int
    limit:  int
    offset: int


class UnreadCountResponse(BaseModel):
    """Cheap poll target for the sidebar badge — avoids fetching a full page."""
    unread: int


class MarkReadResponse(BaseModel):
    """Returned by both mark-one-read and mark-all-read."""
    updated: int
    unread:  int


class ActivityLogEntry(BaseModel):
    id:            str
    user_id:       str
    user_name:     Optional[str] = None
    action:        ActivityAction
    resource_type: Optional[str] = None
    resource_id:   Optional[str] = None
    ip_address:    Optional[str] = None
    details:       Optional[dict[str, Any]] = None
    created_at:    str


class ActivityLogListResponse(BaseModel):
    items:  list[ActivityLogEntry]
    total:  int
    limit:  int
    offset: int


class ActivityActionsResponse(BaseModel):
    """
    The action vocabulary, so the admin page's filter dropdown is populated
    from the server rather than hardcoding a list that drifts from
    ACTIVITY_ACTIONS.
    """
    actions: list[str] = Field(default_factory=list)
