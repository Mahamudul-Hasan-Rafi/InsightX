"""
app/modules/external_api/activity_bridge.py

M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).

Story 116901 requires: "Every external call writes a row to `activity_log`
(reusing the table from the Activity Log story) tagged with the API key's name,
so external usage is auditable."

THE TABLE ISN'T ON THIS BRANCH
──────────────────────────────
`activity_log` belongs to M7 Story 116900, which lives on its own unmerged
branch. Creating it here too would mean two branches each shipping their own
`activity_log` DDL under different migration numbers — a guaranteed conflict,
and the worse kind, because both would "work" in isolation and only collide at
merge time.

So this module writes the row IF the table exists and silently does nothing if
it doesn't. The moment M7 merges, external calls start appearing in the trail
with no code change here and no code change there. Until then the external API
is still auditable through `api_keys.last_used_at` and the application log line
below.

The existence check is cached after the first call: a per-request
information_schema lookup on the hot path would be silly, and a table is not
going to appear and disappear during a process's lifetime. A restart re-checks,
which is exactly when the answer could have changed (a migration ran).

Write shape matches M7's own `log_activity()`: its own session, commits
itself, swallows everything. A failed audit write must never fail an
already-successful external query.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional

from sqlalchemy import text

logger = logging.getLogger(__name__)

# None = not yet checked. Set to True/False on first use.
_activity_log_available: Optional[bool] = None


async def _table_exists(db) -> bool:
    global _activity_log_available
    if _activity_log_available is not None:
        return _activity_log_available

    try:
        result = await db.execute(
            text(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_name = 'activity_log' LIMIT 1"
            )
        )
        _activity_log_available = result.first() is not None
    except Exception:
        _activity_log_available = False

    if not _activity_log_available:
        logger.info(
            "activity_log table not present — external API calls will be logged to "
            "the application log only. This resolves itself once M7 (Story 116900) "
            "is merged; no code change is needed here."
        )
    return _activity_log_available


async def record_external_call(
    *,
    tenant_id:     str,
    api_key_id:    str,
    api_key_name:  str,
    acting_user:   str,
    action:        str = "query_executed",
    resource_type: Optional[str] = None,
    resource_id:   Optional[str] = None,
    details:       Optional[dict[str, Any]] = None,
    ip_address:    Optional[str] = None,
) -> None:
    """
    Best-effort audit row for one external API call.

    `acting_user` is the API key's `created_by` (the admin who minted it) —
    activity_log.user_id is NOT NULL and an API key is not a user, so the
    responsible human is the honest attribution. The key itself is identified
    in `details`, which is what the story means by "tagged with the API key's
    name".
    """
    from app.db.session import AsyncSessionLocal

    payload = {
        "via":          "external_api",
        "api_key_id":   api_key_id,
        "api_key_name": api_key_name,
        **(details or {}),
    }

    # Always emit a log line, so external usage is traceable even when the
    # table is absent.
    logger.info(
        "External API call: action=%s key=%r tenant=%s resource=%s",
        action, api_key_name, tenant_id, resource_id,
    )

    try:
        async with AsyncSessionLocal() as db:
            if not await _table_exists(db):
                return
            await db.execute(
                text(
                    """
                    INSERT INTO activity_log
                        (id, tenant_id, user_id, user_name, action,
                         resource_type, resource_id, ip_address, details)
                    VALUES
                        (:id, :tenant_id, :user_id, :user_name, :action,
                         :resource_type, :resource_id, :ip_address,
                         CAST(:details AS JSONB))
                    """
                ),
                {
                    # ActivityLog.id's default=uuid.uuid4 is a Python-side ORM
                    # default — it only fires through the ORM/Core insert
                    # path, not a hand-written text() INSERT like this one.
                    # Without this, id was never supplied at all and every
                    # external-API activity write failed NOT NULL, silently
                    # (caught below) — the audit trail Story 116901 asks for
                    # never actually worked.
                    "id":            uuid.uuid4(),
                    "tenant_id":     tenant_id,
                    "user_id":       acting_user,
                    "user_name":     f"API key: {api_key_name}",
                    "action":        action,
                    "resource_type": resource_type,
                    "resource_id":   resource_id,
                    "ip_address":    ip_address,
                    "details":       json.dumps(payload, default=str),
                },
            )
            await db.commit()
    except Exception:
        logger.warning(
            "Failed to write activity_log row for external call (non-fatal).",
            exc_info=True,
        )
