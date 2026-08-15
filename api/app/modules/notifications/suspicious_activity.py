"""
app/modules/notifications/suspicious_activity.py

M7 — Notifications & Alerts (Feature 107131, User Story 116900).

Simple rule-based detection over `activity_log`. When a rule fires, a
`security_alert` notification is broadcast to the tenant's admins (see
service.notify_security_alert — broadcast, never to the user who tripped it).

WHEN THIS RUNS
──────────────
Inline, at the end of every log_activity() call, on that call's own session.
Not on a schedule — this repo has no scheduler or cron infrastructure of any
kind (the same reason M6's scheduled email export was never built), so a
periodic evaluator would have nowhere to run.

Evaluating inline is a good fit anyway: every rule is "has this action happened
more than N times in the last W minutes", which is exactly the question a new
occurrence of that action prompts. The cost is one indexed COUNT per logged
event (idx_activity_log_tenant_action_time is there for precisely this), and
rules only run for actions they care about — see _RULES_BY_ACTION.

THE COOLDOWN IS LOAD-BEARING
────────────────────────────
Once a threshold is crossed it stays crossed for the rest of the window, so a
naive implementation raises a fresh alert on EVERY subsequent event — a burst
of 20 exports would produce 11 identical notifications. _recently_alerted()
suppresses a repeat of the same rule, for the same subject, within
settings.suspicious_alert_cooldown_minutes.

A LIMITATION WORTH KNOWING — FAILED LOGINS
──────────────────────────────────────────
The FAILED_LOGIN rule cannot see a wrong password. Keycloak hosts the login
form itself; on bad credentials it re-renders its own page and the browser
never reaches this backend, so no 'login_failed' row is ever written for that
case. What DOES reach /api/auth/callback as a failure is the OAuth-protocol
class: state/CSRF mismatch, a missing PKCE verifier, and token-exchange
rejection. Those are the events this rule actually watches, and none of them
carries a user identity — only an IP — so the rule is keyed on IP, not user.

That still catches something worth catching (someone replaying or forging
callbacks), but it is NOT credential-stuffing detection. Real failed-password
telemetry would need Keycloak's admin events API or an event-listener SPI,
neither of which exists in this repo. Documented here so nobody later assumes
this rule provides coverage it doesn't.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.activity_log import ActivityLog
from app.db.models.notification import Notification
from app.modules.notifications import service as notification_service

logger = logging.getLogger(__name__)

# Rule identifiers — stored in the notification's payload["rule"] so the
# frontend and any future tuning can tell them apart.
RULE_FAILED_LOGIN  = "failed_login_burst"
RULE_EXPORT_BURST  = "export_burst"
RULE_OFF_HOURS     = "off_hours_access"

# Which rules are worth evaluating for a given action. Anything not listed
# here costs nothing — evaluate() returns immediately.
_RULES_BY_ACTION: dict[str, tuple[str, ...]] = {
    "login_failed":      (RULE_FAILED_LOGIN,),
    "export_downloaded": (RULE_EXPORT_BURST, RULE_OFF_HOURS),
    "login":             (RULE_OFF_HOURS,),
    "query_executed":    (RULE_OFF_HOURS,),
}


async def evaluate(
    *,
    tenant_id:  str,
    user_id:    str,
    user_name:  Optional[str],
    action:     str,
    ip_address: Optional[str],
    db:         AsyncSession,
) -> None:
    """
    Run whichever rules apply to `action`. Never raises — a rule bug must not
    cost the caller its already-committed audit row (see activity_service).
    """
    rules = _RULES_BY_ACTION.get(action)
    if not rules:
        return

    try:
        if RULE_FAILED_LOGIN in rules:
            await _check_failed_logins(tenant_id=tenant_id, ip_address=ip_address, db=db)
        if RULE_EXPORT_BURST in rules:
            await _check_export_burst(
                tenant_id=tenant_id, user_id=user_id, user_name=user_name, db=db
            )
        if RULE_OFF_HOURS in rules:
            await _check_off_hours(
                tenant_id=tenant_id, user_id=user_id, user_name=user_name,
                action=action, db=db,
            )
    except Exception:
        logger.warning(
            "Suspicious-activity evaluation failed for action=%r tenant=%s (non-fatal).",
            action, tenant_id, exc_info=True,
        )


# ─────────────────────────────────────────────────────────────────────────
# Rules
# ─────────────────────────────────────────────────────────────────────────

async def _check_failed_logins(
    *, tenant_id: str, ip_address: Optional[str], db: AsyncSession
) -> None:
    """More than N failed OAuth callbacks from one IP within W minutes."""
    threshold = settings.suspicious_failed_login_threshold
    window    = settings.suspicious_failed_login_window_minutes
    if threshold <= 0 or not ip_address:
        # No IP means nothing to correlate on — see the module docstring.
        return

    since = _now() - timedelta(minutes=window)
    count = await _count_since(
        db, tenant_id=tenant_id, action="login_failed", since=since, ip_address=ip_address
    )
    if count <= threshold:
        return

    subject = f"ip:{ip_address}"
    if await _recently_alerted(db, tenant_id=tenant_id, rule=RULE_FAILED_LOGIN, subject=subject):
        return

    await notification_service.notify_security_alert(
        tenant_id=tenant_id,
        rule=RULE_FAILED_LOGIN,
        title="Repeated failed sign-in attempts",
        message=(
            f"{count} failed sign-in attempts from {ip_address} in the last "
            f"{window} minutes."
        ),
        details={"subject": subject, "ip_address": ip_address,
                 "count": count, "window_minutes": window},
    )


async def _check_export_burst(
    *, tenant_id: str, user_id: str, user_name: Optional[str], db: AsyncSession
) -> None:
    """More than N exports by one user within W minutes — possible bulk exfiltration."""
    threshold = settings.suspicious_export_threshold
    window    = settings.suspicious_export_window_minutes
    if threshold <= 0:
        return

    since = _now() - timedelta(minutes=window)
    count = await _count_since(
        db, tenant_id=tenant_id, action="export_downloaded", since=since, user_id=user_id
    )
    if count <= threshold:
        return

    subject = f"user:{user_id}"
    if await _recently_alerted(db, tenant_id=tenant_id, rule=RULE_EXPORT_BURST, subject=subject):
        return

    who = user_name or user_id
    await notification_service.notify_security_alert(
        tenant_id=tenant_id,
        rule=RULE_EXPORT_BURST,
        title="Unusual export volume",
        message=(
            f"{who} downloaded {count} exports in the last {window} minutes."
        ),
        details={"subject": subject, "user_id": user_id, "user_name": user_name,
                 "count": count, "window_minutes": window},
    )


async def _check_off_hours(
    *, tenant_id: str, user_id: str, user_name: Optional[str],
    action: str, db: AsyncSession,
) -> None:
    """
    Activity outside the configured business-hours window.

    The hours are interpreted in `settings.suspicious_business_timezone`, NOT
    the server's local time.

    This used to read `datetime.now().hour` — naive local time — on the
    reasoning that an on-prem server shares a timezone with the branch staff.
    That is false in a container: nothing sets TZ, so the process runs UTC and
    the whole window shifts by the deployment's offset. On a UTC+6 deployment
    with the 07:00–21:00 defaults it inverted the rule — every user tripped it
    right through the local working morning (07:00 local = 01:00 UTC, outside
    the window), while genuine 22:00 activity (16:00 UTC) sat inside it and
    was never flagged. Since the cooldown is per-user, that produced a steady
    drip of false alerts, which is how a security signal gets ignored.

    Set both bounds to 0 in settings to disable.
    """
    start = settings.suspicious_business_hours_start
    end   = settings.suspicious_business_hours_end
    if start == 0 and end == 0:
        return
    if start >= end:
        # A misconfigured window would flag everything or nothing; refuse
        # rather than spam.
        logger.debug(
            "Off-hours rule disabled — business hours window is invalid (%s–%s).",
            start, end,
        )
        return

    hour = _business_hour()
    if start <= hour < end:
        return

    # One alert per user per cooldown, regardless of which action tripped it —
    # a user working late trips this on every query otherwise.
    subject = f"user:{user_id}"
    if await _recently_alerted(db, tenant_id=tenant_id, rule=RULE_OFF_HOURS, subject=subject):
        return

    who = user_name or user_id
    await notification_service.notify_security_alert(
        tenant_id=tenant_id,
        rule=RULE_OFF_HOURS,
        title="Off-hours activity",
        message=(
            f"{who} was active at {hour:02d}:00, outside the configured "
            f"{start:02d}:00–{end:02d}:00 window ({action.replace('_', ' ')})."
        ),
        details={"subject": subject, "user_id": user_id, "user_name": user_name,
                 "action": action, "hour": hour,
                 "window": f"{start:02d}:00-{end:02d}:00"},
    )


# ─────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _business_hour() -> int:
    """
    Current hour (0-23) in the configured business timezone.

    Falls back to UTC with a warning rather than raising: a typo in
    SUSPICIOUS_BUSINESS_TIMEZONE must not take down log_activity()'s write
    path, which calls into evaluate() on every audited action. A wrong-but-
    working window beats a silently disabled audit trail.

    NOTE: `zoneinfo` reads the SYSTEM tz database, which Windows does not
    have — so `tzdata` is a hard requirement in requirements.txt for local
    development, not an optional extra. Without it every lookup lands in the
    fallback below and the rule quietly reverts to the exact UTC behaviour
    this function exists to replace.
    """
    name = (settings.suspicious_business_timezone or "UTC").strip()
    if name.upper() == "UTC":
        return _now().hour
    try:
        return _now().astimezone(ZoneInfo(name)).hour
    except Exception:
        logger.warning(
            "Unknown SUSPICIOUS_BUSINESS_TIMEZONE %r — falling back to UTC. "
            "Off-hours alerts will be offset by your local UTC offset until "
            "this is corrected to a valid IANA name (e.g. 'Asia/Dhaka').",
            name,
        )
        return _now().hour


async def _count_since(
    db: AsyncSession,
    *,
    tenant_id:  str,
    action:     str,
    since:      datetime,
    user_id:    Optional[str] = None,
    ip_address: Optional[str] = None,
) -> int:
    where_clauses = [
        ActivityLog.tenant_id  == tenant_id,
        ActivityLog.action     == action,
        ActivityLog.created_at >= since,
    ]
    if user_id:
        where_clauses.append(ActivityLog.user_id == user_id)
    if ip_address:
        where_clauses.append(ActivityLog.ip_address == ip_address)

    total = (
        await db.execute(
            select(func.count()).select_from(ActivityLog).where(*where_clauses)
        )
    ).scalar_one()
    return int(total)


async def _recently_alerted(
    db: AsyncSession, *, tenant_id: str, rule: str, subject: str
) -> bool:
    """
    True if this rule already alerted about this subject inside the cooldown.

    Queried off the notifications table itself rather than a separate
    counter/cache so the suppression survives a restart — an in-process dict
    would re-alert on every deploy, which for a security signal is worse than
    a missed duplicate.
    """
    cooldown = settings.suspicious_alert_cooldown_minutes
    if cooldown <= 0:
        return False

    since = _now() - timedelta(minutes=cooldown)
    existing = (
        await db.execute(
            select(Notification.id)
            .where(
                Notification.tenant_id  == tenant_id,
                Notification.type       == "security_alert",
                Notification.created_at >= since,
                # JSONB ->> on the payload we wrote in notify_security_alert.
                Notification.payload["rule"].astext    == rule,
                Notification.payload["subject"].astext == subject,
            )
            .limit(1)
        )
    ).first()
    return existing is not None
