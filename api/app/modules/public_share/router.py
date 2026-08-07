"""
app/modules/public_share/router.py

╔═══════════════════════════════════════════════════════════════════════════╗
║  NO AUTH — EVERY ROUTE IN THIS FILE IS REACHABLE ANONYMOUSLY.             ║
║  Do not add an endpoint here unless it is genuinely meant to be public.   ║
╚═══════════════════════════════════════════════════════════════════════════╝

M6 — Export Insight (Feature 107130). Mounted at /api/v1/public in
app/main.py. Backs two frontend routes:

  /share/{token}  — read-only insight page (Story 115259)
  /embed/{token}  — chrome-less report widget for iframes (Story 115260)

Both routes load the SAME payload and reload it on host-page navigation — a
report is a static PDF, not a re-runnable query, so there is no poll endpoint.

WHY A SEPARATE MODULE INSTEAD OF MORE PATHS ON insights/router.py
────────────────────────────────────────────────────────────────
Every other route in app/modules/insights/router.py carries
Depends(get_current_user). Interleaving unauthenticated routes among them would
mean the difference between "public" and "private" is a single missing
parameter on one decorator, several hundred lines into a file where every
neighbour has it. Isolating the public surface in its own file — with this
banner at the top — makes the blast radius obvious to a reviewer and makes
"which endpoints does an anonymous caller reach?" answerable by listing one
directory.

AUTH MODEL
──────────
Routes use Depends(get_optional_user), which yields the caller's identity when
they happen to have a valid session and None otherwise. That identity is NOT
what grants access — it is only forwarded to
share_service.resolve_share(), which requires it solely for `private` shares
(the viewer's email must be on the recipient list). A `public` share resolves
with no session at all.

ERROR MAPPING. resolve_share raises three narrow exception types so this router
can return the right status without sniffing message text:

  ShareNotFoundError  → 404  the token does not exist
  ShareGoneError      → 410  it existed but is revoked or expired
  ShareForbiddenError → 403  private share, viewer not a recipient

410 (not 404) for revoked/expired is deliberate: it tells caches and clients
the resource is intentionally gone rather than possibly-mistyped, while still
revealing nothing about whether the underlying insight exists.
"""
from __future__ import annotations

import logging
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limiter import rate_limiter
from app.core.security import get_optional_user
from app.db.session import get_db
from app.modules.insights.schemas import PublicInsightView
from app.modules.insights.share_service import (
    ShareForbiddenError,
    ShareGoneError,
    ShareNotFoundError,
)
from app.modules.public_share import service

logger = logging.getLogger(__name__)

# Deliberately NOT `CurrentUser` — this is the optional-identity variant, and
# naming it differently keeps the two impossible to confuse at a call site.
OptionalUser = Annotated[Optional[dict], Depends(get_optional_user)]
DB           = Annotated[AsyncSession, Depends(get_db)]

# Router-level (not per-route) so any endpoint added later to this
# deliberately-all-public file is rate-limited by construction — see
# app/core/rate_limiter.py for why this is a hand-rolled, in-process,
# per-IP limiter rather than a library like slowapi.
router = APIRouter(
    dependencies=[
        Depends(
            rate_limiter(
                max_requests=settings.public_share_rate_limit_max_requests,
                window_seconds=settings.public_share_rate_limit_window_seconds,
                name="public_share",
            )
        )
    ]
)


def _viewer_email(viewer: Optional[dict]) -> Optional[str]:
    """
    The signed-in viewer's email, or None.

    `or None` rather than a bare .get(): get_current_user returns "" for a
    token with no email claim, and an empty string must not be mistaken for a
    real identity when matched against a recipient list.
    """
    if not viewer:
        return None
    return viewer.get("email") or None


def _raise_for_share_error(exc: Exception) -> None:
    """
    Single translation point for the three resolution failures, so both routes
    below map them identically. Re-raises anything it doesn't recognise.
    """
    if isinstance(exc, ShareNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ShareGoneError):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc))
    if isinstance(exc, ShareForbiddenError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    raise exc


# ─────────────────────────────────────────────────────────────────────────
# GET /{token} — the shared report
# ─────────────────────────────────────────────────────────────────────────

@router.get(
    "/insights/{token}",
    response_model=PublicInsightView,
    summary="M6 — View a shared report by its share token (no authentication required)",
)
async def get_shared_insight(
    token:  str,
    viewer: OptionalUser,
    db:     DB,
) -> PublicInsightView:
    try:
        result = await service.get_public_view(
            token=token, db=db, viewer_email=_viewer_email(viewer),
        )
    except (ShareNotFoundError, ShareGoneError, ShareForbiddenError) as exc:
        _raise_for_share_error(exc)
    except Exception as exc:
        # Fixed, generic detail only — this endpoint is fully anonymous, and
        # the real exception (which could contain internal hostnames, ports,
        # or object keys, e.g. from a MinIO connection failure) must never
        # reach an unauthenticated caller. The real detail goes to the
        # server log instead.
        logger.exception("Failed to load shared insight token=%s", token)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="This report could not be loaded. Please try again later.",
        )
    return PublicInsightView(**result)
