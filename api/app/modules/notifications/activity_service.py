"""
app/modules/notifications/activity_service.py

M7 — Notifications & Alerts (Feature 107131, User Story 116900).

The shared `log_activity()` helper plus the admin-facing read side of
`activity_log`.

WHY log_activity() ALWAYS USES ITS OWN SESSION
──────────────────────────────────────────────
Story 116900 says to call this "from existing service functions across M1, M3,
M4/M6 and M10 — reuse existing service call sites, no new cross-cutting
middleware". Those call sites are wildly inconsistent about what's in scope:
some are services with a request-scoped `db`, some are routers, some
(chat/service.py) run in a detached asyncio.Task with their own session, and
auth/router.py has no database session at all.

Rather than have four shapes of this helper, there is one, and it opens its own
AsyncSessionLocal every time. That buys three things:

  1. It is callable from literally anywhere, including auth/router.py, with no
     plumbing — which is what makes "no new cross-cutting middleware" viable.
  2. It genuinely cannot break its caller. A failed INSERT inside a SHARED
     PostgreSQL transaction aborts that entire transaction, so a "best-effort"
     write on the caller's session would take the user's actual operation down
     with it — the exact opposite of best-effort. An isolated session is what
     makes the guarantee real.
  3. Audit rows survive a caller rollback. If a datasource create is logged and
     then something later in that request fails, the attempt is still recorded,
     which is what a compliance trail wants.

The cost is one extra connection checkout per logged action. Acceptable: these
are human-paced events, not per-row work.

Structure and contract match token_usage_service.record_usage_safe() — the
repo's existing fire-and-forget append-only logger.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.activity_log import ACCESS_ACTIONS, ACTIVITY_ACTIONS, ActivityLog

logger = logging.getLogger(__name__)


def client_ip(request: Any) -> Optional[str]:
    """
    Best-effort client IP from a FastAPI/Starlette Request.

    Lifted from app/core/rate_limiter.py, the only other place in this codebase
    that derives an IP — same first-XFF-hop → request.client.host precedence,
    same caveat: X-Forwarded-For is client-settable and only trustworthy behind
    a proxy that OVERWRITES rather than appends it. Good enough for an audit
    trail's "where did this come from" column; explicitly NOT a security
    boundary, and never used for authorization.

    Returns None (not "unknown") when nothing is available, so the column stays
    honestly NULL rather than storing a placeholder string.
    """
    if request is None:
        return None
    try:
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            return forwarded_for.split(",")[0].strip()[:45]
        if request.client and request.client.host:
            return str(request.client.host)[:45]
    except Exception:
        # A malformed/absent scope must never break the action being logged.
        return None
    return None


def client_ip_from_environ(environ: Any) -> Optional[str]:
    """
    Best-effort client IP from a raw ASGI `environ` dict — the Socket.IO
    sibling of client_ip(), which needs a Starlette Request.

    python-socketio's `connect(sid, environ, auth)` handler gets the raw ASGI
    environ, not a Request, because the chat pipeline runs entirely over
    Socket.IO rather than HTTP (see socket_handlers.py's module docstring on
    why FastAPIInstrumentor can't see this traffic either). Same precedence
    as client_ip(): first X-Forwarded-For hop, then the raw peer address.

    This is WHY the "IP" column has always read "—" for chat-originated
    activity rows: log_activity() has accepted ip_address since M7 shipped,
    but nothing on the Socket.IO path ever had an IP to give it — the REST
    endpoints pass a Starlette Request through client_ip(), and chat has no
    such object anywhere in its call chain.
    """
    if not environ:
        return None
    try:
        forwarded_for = environ.get("HTTP_X_FORWARDED_FOR")
        if forwarded_for:
            return forwarded_for.split(",")[0].strip()[:45]

        # `environ["REMOTE_ADDR"]` is USELESS here — engineio's ASGI→WSGI
        # translation (async_drivers/asgi.py) hardcodes it to the literal
        # string "127.0.0.1" for every connection, never reading the real
        # peer address out of the ASGI scope. Falling back to it (as
        # client_ip() does for a genuine WSGI/Starlette environ, where the
        # value IS real) would silently record every chat user as localhost.
        # The actual address lives in `asgi.scope["client"]`, a (host, port)
        # tuple set by uvicorn itself.
        scope = environ.get("asgi.scope") or {}
        client = scope.get("client")
        if client:
            return str(client[0])[:45]
    except Exception:
        return None
    return None


def actor_name(current_user: dict) -> Optional[str]:
    """
    Display name for the trail: name → username → email, else None.

    Same precedence (and the same "None, not empty string" contract) as
    insights/router.py::_actor_name, so an actor reads identically across both
    audit tables.
    """
    for key in ("name", "username", "email"):
        value = (current_user.get(key) or "").strip()
        if value:
            return value
    return None


def record_request_activity(
    background_tasks: Any,
    *,
    current_user:  dict,
    request:       Any = None,
    action:        str,
    resource_type: Optional[str] = None,
    resource_id:   Optional[str] = None,
    details:       Optional[dict[str, Any]] = None,
) -> None:
    """
    Router-facing convenience: schedule a log_activity() call to run AFTER the
    response is sent.

    This is the form nearly every call site wants, and centralising it here
    means eight routers across five modules don't each re-derive tenant/user/
    name/IP from the request context and drift.

    Deliberately uses BackgroundTasks rather than awaiting inline: the audit
    write plus the suspicious-activity COUNT queries would otherwise sit on the
    user's response latency for an action that has already succeeded. Same
    reasoning as the Keycloak role sync in datasources/router.py and the
    re-index hook in annotations/router.py.

    `background_tasks` and `request` are typed Any rather than imported from
    FastAPI on purpose — this module is otherwise HTTP-unaware, and a hard
    import would drag the web framework into the service layer for two type
    hints. Both are duck-typed and both tolerate None.
    """
    if background_tasks is None:
        return
    background_tasks.add_task(
        log_activity,
        tenant_id=current_user.get("tenant_id", ""),
        user_id=current_user.get("id", ""),
        user_name=actor_name(current_user),
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        ip_address=client_ip(request),
        details=details,
    )


async def log_activity(
    *,
    tenant_id:     str,
    user_id:       str,
    action:        str,
    user_name:     Optional[str] = None,
    resource_type: Optional[str] = None,
    resource_id:   Optional[str] = None,
    ip_address:    Optional[str] = None,
    details:       Optional[dict[str, Any]] = None,
    run_rules:     bool = True,
) -> None:
    """
    Record one auditable action. Fire-and-forget: opens its own session,
    commits it, and swallows every exception.

    run_rules=False skips the suspicious-activity evaluation for this write.
    Used to stop a rule that itself logs (or a high-frequency action) from
    re-triggering evaluation in a loop.
    """
    # Local imports to sidestep circular deps — app.main imports this module's
    # router, and suspicious_activity imports back into this module's reads.
    from app.db.session import AsyncSessionLocal
    from app.modules.notifications import suspicious_activity

    if action not in ACTIVITY_ACTIONS:
        # Fail loud in dev rather than writing a row the CHECK constraint will
        # reject anyway — same posture as versioning_service.record_audit().
        logger.warning("Unknown activity action %r — not logged.", action)
        return

    try:
        async with AsyncSessionLocal() as db:
            db.add(
                ActivityLog(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    user_name=user_name,
                    action=action,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    ip_address=ip_address,
                    details=details,
                )
            )
            await db.commit()

            if run_rules:
                # Evaluated on the SAME session, after the commit, so the row
                # just written is visible to the rules' COUNT queries. Its own
                # failures are swallowed inside evaluate() — a rule bug must
                # not lose the audit row that was already committed above.
                await suspicious_activity.evaluate(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    user_name=user_name,
                    action=action,
                    ip_address=ip_address,
                    db=db,
                )
    except Exception:
        logger.warning(
            "Failed to log activity action=%r tenant=%s user=%s (non-fatal). "
            "If you see 'permission denied for table activity_log', run: "
            "GRANT ALL PRIVILEGES ON TABLE activity_log TO <your_db_user>; "
            "as a PostgreSQL superuser.",
            action, tenant_id, user_id, exc_info=True,
        )


# ─────────────────────────────────────────────────────────────────────────
# Reads — admin compliance review
# ─────────────────────────────────────────────────────────────────────────

def _to_entry_dict(row: ActivityLog) -> dict:
    return {
        "id":            str(row.id),
        "user_id":       row.user_id,
        "user_name":     row.user_name,
        "action":        row.action,
        "resource_type": row.resource_type,
        "resource_id":   row.resource_id,
        "ip_address":    row.ip_address,
        "details":       row.details,
        "created_at":    row.created_at.isoformat(),
    }


async def list_activity(
    tenant_id: str,
    limit:     int,
    offset:    int,
    db:        AsyncSession,
    user_id:   Optional[str] = None,
    action:    Optional[str] = None,
    category:  Optional[str] = None,
    date_from: Optional[datetime] = None,
    date_to:   Optional[datetime] = None,
) -> dict:
    """
    Paginated, filterable audit trail — Story 116900's compliance-review
    endpoint. Filters are built as a where_clauses list, matching
    glossary/service.py::list_terms.

    `category` splits the one table between its two audiences:
      'user'   — what people did in the product (the Activity Log page)
      'access' — sign-in / sign-out events (the Users page's Access log)
      'all'/None — unsplit, the original behaviour
    See ACCESS_ACTIONS in db/models/activity_log.py.
    """
    where_clauses = [ActivityLog.tenant_id == tenant_id]
    if user_id:
        where_clauses.append(ActivityLog.user_id == user_id)
    if action:
        where_clauses.append(ActivityLog.action == action)
    if category == "access":
        where_clauses.append(ActivityLog.action.in_(ACCESS_ACTIONS))
    elif category == "user":
        where_clauses.append(ActivityLog.action.notin_(ACCESS_ACTIONS))
    if date_from is not None:
        where_clauses.append(ActivityLog.created_at >= date_from)
    if date_to is not None:
        where_clauses.append(ActivityLog.created_at <= date_to)

    total = (
        await db.execute(
            select(func.count()).select_from(ActivityLog).where(*where_clauses)
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(ActivityLog)
            .where(*where_clauses)
            .order_by(ActivityLog.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()

    return {
        "items":  [_to_entry_dict(r) for r in rows],
        "total":  int(total),
        "limit":  limit,
        "offset": offset,
    }
