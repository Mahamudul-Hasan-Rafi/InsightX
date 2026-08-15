"""
app/modules/external_api/service.py

M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).

API key lifecycle: mint, list, revoke, and resolve-on-request. No HTTP
awareness — raises ValueError for not-found / invalid input; the router maps
those to status codes.

THE RAW KEY EXISTS FOR EXACTLY ONE FUNCTION CALL
────────────────────────────────────────────────
`create_api_key` generates it, hashes it, stores the hash, and returns the raw
value to its caller. Nothing else in the system can produce it again. That is
the entire security property of this module, so the raw value is never logged,
never stored in a variable that outlives the request, and never included in
any other response model (see schemas.ApiKeyCreatedResponse — the one place
the field exists).
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.api_key import (
    API_KEY_PREFIXES,
    API_KEY_SCOPES,
    KEY_PREFIX_LIVE,
    KEY_PREFIX_TEST,
    ApiKey,
)

logger = logging.getLogger(__name__)

# 32 bytes → 43 url-safe chars. Same generator and sizing rationale as
# insights/share_service.py's share tokens.
_KEY_BYTES = 32


def _parse_uuid(value: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


def hash_key(raw_key: str) -> str:
    """
    SHA-256 hex digest — the only form of a key that ever reaches storage.

    Unsalted on purpose. A salt defends against precomputed rainbow tables over
    a small input space; the input here is 256 bits of CSPRNG output, so there
    is no space to precompute. Salting would also break the single indexed
    lookup that makes authentication O(1) instead of a scan over every key.
    """
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _generate_key(environment: str) -> tuple[str, str, str]:
    """Return (raw_key, key_prefix, last_four) for a fresh key."""
    prefix = KEY_PREFIX_TEST if environment == "test" else KEY_PREFIX_LIVE
    secret = secrets.token_urlsafe(_KEY_BYTES)
    raw = f"{prefix}{secret}"
    return raw, prefix, raw[-4:]


def _to_response_dict(row: ApiKey) -> dict:
    revoked = row.revoked_at is not None
    return {
        "id":              str(row.id),
        "name":            row.name,
        "key_prefix":      row.key_prefix,
        "last_four":       row.last_four,
        "scopes":          list(row.scopes or []),
        "created_by":      row.created_by,
        "created_by_name": row.created_by_name,
        "last_used_at":    row.last_used_at.isoformat() if row.last_used_at else None,
        "revoked_at":      row.revoked_at.isoformat() if row.revoked_at else None,
        "created_at":      row.created_at.isoformat(),
        "is_active":       not revoked,
    }


# ─────────────────────────────────────────────────────────────────────────
# Admin lifecycle
# ─────────────────────────────────────────────────────────────────────────

async def create_api_key(
    *,
    name:        str,
    scopes:      list[str],
    environment: str,
    tenant_id:   str,
    created_by:  str,
    created_by_name: Optional[str],
    db:          AsyncSession,
) -> tuple[dict, str]:
    """
    Mint a key. Returns (response_dict, raw_key).

    The raw key is returned OUT-OF-BAND from the dict rather than inside it, so
    that a future caller reaching for `_to_response_dict` output can't
    accidentally serialise the secret — the only way to get it is to
    explicitly unpack the second element.
    """
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Key name must not be empty.")

    unknown = [s for s in scopes if s not in API_KEY_SCOPES]
    if unknown:
        raise ValueError(
            f"Unknown scope(s): {', '.join(sorted(unknown))}. "
            f"Valid scopes: {', '.join(API_KEY_SCOPES)}."
        )
    if not scopes:
        raise ValueError("At least one scope is required.")

    prefix_for_env = KEY_PREFIX_TEST if environment == "test" else KEY_PREFIX_LIVE
    if prefix_for_env not in API_KEY_PREFIXES:      # defensive; unreachable today
        raise ValueError(f"Unknown environment: {environment!r}")

    raw_key, key_prefix, last_four = _generate_key(environment)

    row = ApiKey(
        tenant_id=tenant_id,
        name=clean_name,
        key_hash=hash_key(raw_key),
        key_prefix=key_prefix,
        last_four=last_four,
        # De-duplicated while preserving the caller's order, so the stored
        # array reads the way the operator selected it.
        scopes=list(dict.fromkeys(scopes)),
        created_by=created_by,
        created_by_name=created_by_name,
    )
    db.add(row)
    await db.flush()

    logger.info(
        "API key created: id=%s name=%r tenant=%s scopes=%s",
        row.id, clean_name, tenant_id, row.scopes,
    )
    return _to_response_dict(row), raw_key


async def list_api_keys(tenant_id: str, db: AsyncSession) -> dict:
    """
    Every key for the tenant, revoked ones included.

    Revoked keys are deliberately still listed — the Developers page shows them
    struck through so an operator can see that a key existed and was killed,
    which is the point of soft revocation.
    """
    total = (
        await db.execute(
            select(func.count()).select_from(ApiKey).where(ApiKey.tenant_id == tenant_id)
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(ApiKey)
            .where(ApiKey.tenant_id == tenant_id)
            .order_by(ApiKey.revoked_at.is_(None).desc(), ApiKey.created_at.desc())
        )
    ).scalars().all()

    return {"items": [_to_response_dict(r) for r in rows], "total": int(total)}


async def revoke_api_key(key_id: str, tenant_id: str, db: AsyncSession) -> dict:
    """
    Soft-revoke. Effective immediately — resolve_api_key() re-reads
    `revoked_at` on every request, so there is no cache to invalidate.
    """
    row = (
        await db.execute(
            select(ApiKey).where(
                ApiKey.id == _parse_uuid(key_id, "key_id"),
                ApiKey.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()

    if row is None:
        raise ValueError(f"API key {key_id!r} not found")

    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        await db.flush()
        logger.info("API key revoked: id=%s name=%r tenant=%s", row.id, row.name, tenant_id)

    return _to_response_dict(row)


# ─────────────────────────────────────────────────────────────────────────
# Request-time resolution (used by the X-API-Key guard)
# ─────────────────────────────────────────────────────────────────────────

async def resolve_api_key(raw_key: str, db: AsyncSession) -> Optional[ApiKey]:
    """
    Look a raw key up by its hash. Returns None for unknown OR revoked keys —
    the caller cannot distinguish the two, which is intentional: telling an
    attacker "that key exists but is revoked" is free information.

    Not cached. A revocation has to take effect on the very next request, and
    this is one indexed equality probe on a unique column.
    """
    if not raw_key:
        return None

    row = (
        await db.execute(
            select(ApiKey).where(ApiKey.key_hash == hash_key(raw_key))
        )
    ).scalar_one_or_none()

    if row is None or row.revoked_at is not None:
        return None
    return row


async def touch_last_used(key_id: uuid.UUID) -> None:
    """
    Record that a key was used, in its own session, best-effort.

    Separate session because this runs on the hot path of every external
    request: sharing the request's transaction would mean an UPDATE (and its
    row lock) held for the entire duration of an NL-to-SQL pipeline run, which
    can be many seconds. Failures are swallowed — `last_used_at` is an
    operational nicety, and losing it must never fail a query that worked.

    Same fire-and-forget contract as
    model_config/token_usage_service.record_usage_safe().
    """
    from app.db.session import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(select(ApiKey).where(ApiKey.id == key_id))
            ).scalar_one_or_none()
            if row is not None:
                row.last_used_at = datetime.now(timezone.utc)
                await db.commit()
    except Exception:
        logger.warning(
            "Failed to update last_used_at for API key %s (non-fatal).",
            key_id, exc_info=True,
        )
