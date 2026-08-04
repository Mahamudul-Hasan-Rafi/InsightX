"""
app/modules/public_share/service.py

M6 — Export Insight (Feature 107130, Stories 115259 + 115260).

Thin orchestration layer over app/modules/insights/share_service.py for the
UNAUTHENTICATED viewing surface. All access control lives in
share_service.resolve_share() — nothing here re-implements a check.

WHAT AN ANONYMOUS VIEWER GETS
─────────────────────────────
Exactly ONE endpoint: the report's PDF URL (presigned per request, so a new
version saved by the owner is picked up the next time the shared page loads).

There is NO polling endpoint anymore. An earlier draft added
`GET /api/v1/public/insights/{token}/data` that re-ran a saved SQL for a
"query_snapshot" insight kind that has since been scoped out. A report is a
PDF, not a re-runnable query, and mounting a poll endpoint on it would either
duplicate the head-PDF resolution (which the shared page can already do by
reloading) or invite abuse (an embed hammering MinIO every N seconds for a
multi-megabyte PDF).

WHY A SERVICE AT ALL RATHER THAN CALLING share_service FROM THE ROUTER
──────────────────────────────────────────────────────────────────────
One thing has to happen between resolving a token and returning a payload:
presigning the report's current head PDF. Keeping that here means the router
stays pure HTTP translation, matching every other module in the codebase.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.object_storage import presigned_download_url
from app.modules.insights import share_service

logger = logging.getLogger(__name__)


async def get_public_view(
    *,
    token:        str,
    db:           AsyncSession,
    viewer_email: Optional[str] = None,
) -> dict:
    """
    GET /api/v1/public/insights/{token}.

    Returns the narrow PublicInsightView shape — see
    share_service.to_public_view() for exactly which fields are withheld and
    why.

    Presigns the CURRENT head PDF. A revoked share is rejected by
    resolve_share before this presign runs, so a revoked link cannot leak a
    still-usable MinIO URL — an anonymous viewer never receives one.
    """
    share, insight = await share_service.resolve_share(
        token=token, db=db, viewer_email=viewer_email,
    )

    # pdf_object_key is NOT NULL on `insights` (see 014's guarantees), so the
    # only failure mode below is MinIO itself being unreachable. Let the
    # exception propagate — the router maps it to a 502, which is the right
    # signal for "storage is down" as opposed to "your link is bad".
    pdf_url = await presigned_download_url(insight.pdf_object_key)

    return share_service.to_public_view(share, insight, pdf_download_url=pdf_url)
