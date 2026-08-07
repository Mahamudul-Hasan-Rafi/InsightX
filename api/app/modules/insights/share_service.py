"""
app/modules/insights/share_service.py

M6 — Export Insight (Feature 107130).
  Story 115259 — shareable link generation (public/private) with access control
  Story 115260 — embed/iframe widget code generation

One InsightShare row backs BOTH stories: 115260's acceptance criteria state
that embedding "reuses the insight_shares model from the shareable-link story",
so /share/{token} and /embed/{token} are two renderings of the same record and
a single revoke kills both.

═══════════════════════════════════════════════════════════════════════════
THE ONE PLACE ACCESS IS DECIDED
═══════════════════════════════════════════════════════════════════════════
resolve_share() below is the ONLY function that turns a token into an insight.
Every public endpoint goes through it; none re-implements any part of the
check. The order is fixed and matters:

    1. token exists?        → no  → ShareNotFoundError (404)
    2. revoked_at set?      → yes → ShareGoneError     (410)
    3. expires_at passed?   → yes → ShareGoneError     (410)
    4. visibility private?  → yes → viewer email must be in allowed_emails,
                                    else ShareForbiddenError (403)

Revocation is checked before expiry so a revoked-and-expired link reports the
deliberate action rather than the incidental one. 410 Gone rather than 404 for
both revoked and expired: the token was real, the resource is deliberately no
longer available, and 410 tells a caching layer not to retry — while still
leaking nothing about whether the underlying insight exists.

WHY CUSTOM EXCEPTIONS HERE, WHEN THE REST OF THE CODEBASE USES ValueError
────────────────────────────────────────────────────────────────────────
Everywhere else, a service raises ValueError and the router maps it to 404 (or
sniffs the message for 409). That works when there are two outcomes. Here there
are four distinct HTTP statuses (404 / 410 / 403 / 200) and getting one wrong
is a security bug, not a cosmetic one — a 404 where a 403 belongs tells an
anonymous prober that a token is invalid rather than that they are not on the
recipient list. Message-sniffing is too fragile for that, so this module
defines three narrow exception types. PermissionError is still used for the
OWNER-side ABAC check, consistent with the rest of the module.
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.insight import Insight
from app.db.models.insight_share import InsightShare
from app.modules.insights.schemas import ShareCreateRequest

logger = logging.getLogger(__name__)

# 32 bytes → 43 URL-safe characters, 256 bits of entropy. Sized so a public
# link is not enumerable even under sustained scanning.
_TOKEN_BYTES = 32


class ShareNotFoundError(Exception):
    """No share row with this token. → 404"""


class ShareGoneError(Exception):
    """The token existed but has been revoked or has expired. → 410"""


class ShareForbiddenError(Exception):
    """A private share, and this viewer is not on the recipient list. → 403"""


# ─────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────

def _frontend_base() -> str:
    """settings.frontend_url without a trailing slash, so joins never double up."""
    return (settings.frontend_url or "").rstrip("/")


def _parse_expiry(raw: Optional[str]) -> Optional[datetime]:
    """
    ISO-8601 string → timezone-AWARE datetime, or None.

    Two things worth knowing:
      • A naive input is interpreted as UTC rather than rejected. Browsers and
        date pickers routinely submit 'YYYY-MM-DDTHH:MM' with no offset, and
        failing those would make the Share modal's expiry field unusable.
      • The return value is always aware, which is exactly why
        InsightShare.expires_at must be DateTime(timezone=True) — asyncpg
        rejects an aware value bound to a naive column.
    """
    if not raw:
        return None
    text = raw.strip()
    # fromisoformat handles 'Z' only from Python 3.11; normalise for safety.
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(
            f"Invalid expiry timestamp: {raw!r}. Expected an ISO-8601 datetime."
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if parsed <= datetime.now(timezone.utc):
        raise ValueError("Share expiry must be in the future.")
    return parsed


def _is_active(share: InsightShare, *, now: Optional[datetime] = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if share.revoked_at is not None:
        return False
    if share.expires_at is not None and share.expires_at <= now:
        return False
    return True


def _to_share_dict(share: InsightShare) -> dict:
    """
    InsightShare → ShareResponse-shaped dict.

    share_url/embed_url are assembled here rather than on the frontend so a
    deployment behind a different public hostname produces correct links
    without a frontend rebuild — settings.frontend_url is the single source.
    """
    base = _frontend_base()
    return {
        "id":             str(share.id),
        "insight_id":     str(share.insight_id),
        "share_token":    share.share_token,
        "visibility":     share.visibility,
        "allowed_emails": list(share.allowed_emails or []) or None,
        "watermark":      share.watermark,
        "expires_at":     share.expires_at.isoformat() if share.expires_at else None,
        "revoked_at":     share.revoked_at.isoformat() if share.revoked_at else None,
        "is_active":      _is_active(share),
        "share_url":      f"{base}/share/{share.share_token}",
        "embed_url":      f"{base}/embed/{share.share_token}",
        "created_by":     share.created_by,
        "created_at":     share.created_at.isoformat(),
    }


# ─────────────────────────────────────────────────────────────────────────
# Owner-side operations (authenticated)
# ─────────────────────────────────────────────────────────────────────────

async def create_share(
    *,
    insight_id:          str,
    payload:             ShareCreateRequest,
    tenant_id:           str,
    user_id:             str,
    db:                  AsyncSession,
    allowed_datasources: Optional[set[str]] = None,
    actor_name:          Optional[str] = None,
) -> dict:
    """POST /api/v1/insights/{id}/share — Story 115259."""
    from app.modules.insights import service, versioning_service

    insight, ds_name = await service._get_owned_insight(insight_id, tenant_id, user_id, db)
    service._check_datasource_allowed(ds_name, allowed_datasources)

    expires_at = _parse_expiry(payload.expires_at)

    share = InsightShare(
        insight_id=insight.id,
        tenant_id=tenant_id,
        share_token=secrets.token_urlsafe(_TOKEN_BYTES),
        visibility=payload.visibility,
        # Stored as None rather than [] for a public share, so "no recipient
        # list" and "an empty recipient list" can't be confused at read time.
        allowed_emails=payload.allowed_emails if payload.visibility == "private" else None,
        watermark=payload.watermark,
        expires_at=expires_at,
        created_by=user_id,
    )
    db.add(share)
    await db.flush()

    await versioning_service.record_audit(
        insight=insight, action="share", actor_id=user_id, actor_name=actor_name, db=db,
        details={
            "visibility":     payload.visibility,
            "recipients":     len(payload.allowed_emails or []),
            "expires_at":     expires_at.isoformat() if expires_at else None,
            # Deliberately NOT the token itself — the audit log is readable by
            # anyone who can read the insight, and a token in it would turn a
            # log view into a credential leak.
            "share_id":       str(share.id),
        },
    )

    logger.info(
        "Created %s share for insight %s (expires %s)",
        payload.visibility, insight.id, expires_at,
    )
    return _to_share_dict(share)


async def list_shares(
    *,
    insight_id: str,
    tenant_id:  str,
    user_id:    str,
    db:         AsyncSession,
) -> dict:
    """
    GET /api/v1/insights/{id}/shares.

    Returns revoked and expired links too, not just live ones — the Share modal
    shows history so an owner can see that a link they handed out was already
    killed, rather than wondering whether it ever existed.
    """
    from app.modules.insights import service

    insight, _ = await service._get_owned_insight(insight_id, tenant_id, user_id, db)

    total = (
        await db.execute(
            select(func.count()).select_from(InsightShare)
            .where(InsightShare.insight_id == insight.id)
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(InsightShare)
            .where(InsightShare.insight_id == insight.id)
            .order_by(InsightShare.created_at.desc())
        )
    ).scalars().all()

    return {"items": [_to_share_dict(row) for row in rows], "total": total}


async def revoke_share(
    *,
    insight_id: str,
    token:      str,
    tenant_id:  str,
    user_id:    str,
    db:         AsyncSession,
    actor_name: Optional[str] = None,
) -> dict:
    """
    DELETE /api/v1/insights/{id}/share/{token} — Story 115259.

    SOFT revoke: sets revoked_at, keeps the row. A deleted row would make the
    audit trail unjoinable and "when was this link killed, and by whom" would
    become unanswerable — which is the opposite of what a revocation feature is
    for. Re-revoking an already-revoked link is a no-op rather than an error,
    so a double-click can't produce a confusing failure.

    No datasource ABAC check here, matching delete_insight()'s reasoning:
    withdrawing access you previously granted should never be blocked by your
    own access having since been narrowed.
    """
    from app.modules.insights import service, versioning_service

    insight, _ = await service._get_owned_insight(insight_id, tenant_id, user_id, db)

    share = (
        await db.execute(
            select(InsightShare).where(
                InsightShare.insight_id == insight.id,
                InsightShare.share_token == token,
            )
        )
    ).scalar_one_or_none()
    if share is None:
        raise ValueError(f"Share link not found for insight {insight_id!r}")

    if share.revoked_at is None:
        share.revoked_at = datetime.now(timezone.utc)
        await db.flush()
        await versioning_service.record_audit(
            insight=insight, action="revoke_share", actor_id=user_id,
            actor_name=actor_name, db=db,
            details={"share_id": str(share.id), "visibility": share.visibility},
        )
        logger.info("Revoked share %s for insight %s", share.id, insight.id)

    await db.refresh(share)
    return _to_share_dict(share)


# ─────────────────────────────────────────────────────────────────────────
# Public-side resolution (UNAUTHENTICATED callers reach this)
# ─────────────────────────────────────────────────────────────────────────

async def resolve_share(
    *,
    token:        str,
    db:           AsyncSession,
    viewer_email: Optional[str] = None,
) -> tuple[InsightShare, Insight]:
    """
    Token → (share, insight), applying every access rule. See the module
    docstring for the fixed check order and why each status was chosen.

    `viewer_email` is None for an anonymous caller. Public shares ignore it
    entirely; private shares require it to match a recipient.

    This is the ONLY path from a token to an insight. If you find yourself
    writing another query against InsightShare.share_token, use this instead.
    """
    row = (
        await db.execute(
            select(InsightShare, Insight)
            .join(Insight, Insight.id == InsightShare.insight_id)
            .where(InsightShare.share_token == token)
        )
    ).first()
    if row is None:
        raise ShareNotFoundError("This link is not valid.")

    share, insight = row

    if share.revoked_at is not None:
        raise ShareGoneError("This link has been revoked by its owner.")

    if share.expires_at is not None and share.expires_at <= datetime.now(timezone.utc):
        raise ShareGoneError("This link has expired.")

    if share.visibility == "private":
        recipients = {str(e).strip().lower() for e in (share.allowed_emails or [])}
        if not viewer_email:
            raise ShareForbiddenError(
                "This is a private link. Sign in with the email address it was "
                "shared with to view it."
            )
        if viewer_email.strip().lower() not in recipients:
            raise ShareForbiddenError(
                "This link was not shared with your account."
            )

    return share, insight


def to_public_view(
    share: InsightShare, insight: Insight, *, pdf_download_url: str,
) -> dict:
    """
    (share, insight) → PublicInsightView-shaped dict.

    Deliberately NARROWER than the authenticated InsightDetail. Absent on
    purpose: `datasource_id`, `datasource_name`, `conversation_id`,
    `current_version`, `tenant_id`, `user_id`. A share link grants "look at
    this report", not "learn what workspace it came from or what else exists
    in that workspace" — even the version number would leak info about how
    much editing the report has seen.

    `pdf_download_url` is always the CURRENT head PDF (freshly presigned by
    the caller in public_share.service.get_public_view). If the owner saves a
    new version, the next load of the shared page picks it up automatically.
    """
    return {
        "title":            insight.title,
        "watermark":        share.watermark,
        "pdf_download_url": pdf_download_url,
        "created_at":       insight.created_at.isoformat(),
    }
