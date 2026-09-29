# api/app/core/session_store.py
#
# Server-side storage for BFF login sessions.
#
# THE CONTRACT
# ────────────
# The browser holds ONE opaque cookie, `insightx_session` (43 chars, fixed
# size). Everything Keycloak issued — access_token, refresh_token, id_token —
# lives in the `auth_sessions` table, encrypted, keyed by the SHA-256 of that
# cookie value.
#
# Why not keep the tokens in cookies (the old design)? Because a Keycloak
# access token carries every client role the user holds, InsightX provisions
# one client role PER TABLE, and browsers silently drop any cookie over 4096
# bytes. A user with a few dozen table grants therefore could never keep a
# session and looped between /api/auth/me and Keycloak forever. See
# app/db/models/auth_session.py for the full write-up.
#
# WHO CALLS THIS
# ──────────────
#   auth/router.py        — create on /callback, rotate on /refresh,
#                           read on /me, delete on /logout
#   core/security.py      — session_access_token(): the cookie → access token
#                           lookup behind get_current_user()
#   chat/socket_handlers  — same lookup for the Socket.IO handshake
#
# FAILURE SEMANTICS (load-bearing)
# ────────────────────────────────
# A DB error raises SessionStoreUnavailable, which callers turn into a 503 —
# NEVER a 401. The frontend answers 401 by redirecting to Keycloak, and
# Keycloak's live SSO session answers straight back, so reporting an
# infrastructure outage as "not authenticated" would recreate exactly the
# redirect loop this module exists to remove. "No such session" / "expired" /
# "undecryptable" are genuine signed-out states and return None (→ 401).
#
# Each function opens its own AsyncSessionLocal() and commits it — a login
# session is its own unit of work, never part of a request's transaction.
# Same isolated-session pattern activity_service.log_activity() uses.

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, update

from app.db.models.auth_session import AuthSession
from app.db.session import AsyncSessionLocal
from app.modules.datasources.credential_encryptor import decrypt, encrypt

logger = logging.getLogger(__name__)

# The only auth cookie the browser holds from now on.
SESSION_COOKIE = "insightx_session"

# Session lifetime when Keycloak's token response omits refresh_expires_in or
# reports 0 (it does for offline tokens). 1800 s is Keycloak's default
# "SSO Session Idle" and what the old refresh_token cookie fell back to.
_DEFAULT_SESSION_TTL = 1800

# The three token fields worth persisting. Keycloak's token response also
# carries expires_in, token_type, session_state, scope, ... — none of which
# anything downstream reads, so they are not stored.
_TOKEN_KEYS = ("access_token", "refresh_token", "id_token")


class SessionStoreUnavailable(RuntimeError):
    """The auth_sessions table could not be read or written (DB down, or the
    0014_auth_sessions migration not applied). Callers map this to 503."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _hash(raw_sid: str) -> str:
    """Primary key for a raw session id. The raw value is never persisted."""
    return hashlib.sha256(raw_sid.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime) -> datetime:
    """
    asyncpg returns TIMESTAMPTZ as an aware datetime, but the SQLite
    local/test fallback returns naive ones. Normalise to aware-UTC so the
    expiry comparison below works on both instead of raising TypeError.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def session_ttl_seconds(tokens: dict) -> int:
    """
    How long a session built from this Keycloak token response should live.

    Tied to the REFRESH token's lifetime, not the access token's: the access
    token is short-lived by design (minutes) and is rotated via /refresh; the
    session is only truly over when the refresh token can no longer be used.
    Used for both the DB row's expires_at and the cookie's Max-Age, so the two
    always agree.
    """
    try:
        ttl = int(tokens.get("refresh_expires_in") or 0)
    except (TypeError, ValueError):
        ttl = 0
    return ttl if ttl > 0 else _DEFAULT_SESSION_TTL


def _pick_tokens(tokens: dict) -> dict:
    """Only the fields worth persisting, dropping any Keycloak omitted."""
    return {k: tokens[k] for k in _TOKEN_KEYS if tokens.get(k)}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def create_session(tokens: dict, *, user_sub: str | None) -> str:
    """
    Persist a fresh Keycloak token response and return the RAW session id
    for the caller to put in the `insightx_session` cookie.

    Also sweeps expired rows while it has the table open. Sign-ins are
    infrequent relative to reads, so this keeps the table bounded without a
    scheduler (the repo has none) and without taxing the hot read path.
    """
    raw_sid = secrets.token_urlsafe(32)   # 256 bits → 43 url-safe chars
    now = _now()
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(AuthSession).where(AuthSession.expires_at < now))
            db.add(
                AuthSession(
                    id=_hash(raw_sid),
                    user_sub=user_sub[:100] if user_sub else None,
                    tokens=encrypt(_pick_tokens(tokens)),
                    expires_at=now + timedelta(seconds=session_ttl_seconds(tokens)),
                    created_at=now,
                    updated_at=now,
                )
            )
            await db.commit()
    except Exception as exc:
        # The hint matters: on a dev box the likeliest cause is simply that
        # `alembic upgrade head` hasn't been run since this table was added.
        logger.exception(
            "Could not create a login session. Is the auth_sessions table "
            "migrated? (run `alembic upgrade head`)"
        )
        raise SessionStoreUnavailable("Login session could not be saved") from exc
    return raw_sid


async def load_session(raw_sid: str | None) -> dict | None:
    """
    Return the stored tokens ({access_token, refresh_token, id_token}) for a
    raw session-id cookie value, or None when the caller is signed out:
    no cookie, unknown id, expired, or undecryptable.

    Raises SessionStoreUnavailable if the DB itself cannot be reached.
    """
    if not raw_sid:
        return None

    try:
        async with AsyncSessionLocal() as db:
            row = await db.get(AuthSession, _hash(raw_sid))
    except Exception as exc:
        logger.exception("Could not read login session from auth_sessions.")
        raise SessionStoreUnavailable("Login session store unavailable") from exc

    if row is None:
        return None

    # Expired but not yet swept — treat exactly like a missing row.
    if _as_aware(row.expires_at) <= _now():
        return None

    try:
        return decrypt(row.tokens)
    except Exception:
        # InvalidTag / malformed blob — almost always CREDENTIAL_ENCRYPTION_KEY
        # was rotated. The row is useless either way; the user just signs in
        # again and gets a new one encrypted under the current key.
        logger.warning("Undecryptable login session (encryption key rotated?) — treating as signed out.")
        return None


async def update_session(raw_sid: str, tokens: dict) -> bool:
    """
    Store a rotated token set after a successful Keycloak refresh, and push
    the session's expiry forward. Returns False if the session no longer
    exists (e.g. signed out in another tab mid-refresh).

    MERGES rather than replaces: Keycloak's refresh response always carries a
    new access_token, and normally a new refresh_token and id_token, but a
    field it omits must keep its previous value instead of being wiped —
    losing the id_token would make /me 401 and log the user out.

    Raises SessionStoreUnavailable if the DB itself cannot be reached.
    """
    current = await load_session(raw_sid)
    if current is None:
        return False

    merged = {**current, **_pick_tokens(tokens)}
    now = _now()
    try:
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                update(AuthSession)
                .where(AuthSession.id == _hash(raw_sid))
                .values(
                    tokens=encrypt(merged),
                    expires_at=now + timedelta(seconds=session_ttl_seconds(tokens)),
                    updated_at=now,
                )
            )
            await db.commit()
    except Exception as exc:
        logger.exception("Could not update login session in auth_sessions.")
        raise SessionStoreUnavailable("Login session could not be updated") from exc
    return (result.rowcount or 0) > 0


async def delete_session(raw_sid: str | None) -> None:
    """
    Remove a session (sign-out, or a refresh token Keycloak rejected).

    Best-effort and never raises: it runs on sign-out paths that must always
    finish clearing the browser's cookie. A row that survives a failed delete
    is harmless — its cookie is gone, and it expires on its own schedule.
    """
    if not raw_sid:
        return
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(AuthSession).where(AuthSession.id == _hash(raw_sid)))
            await db.commit()
    except Exception:
        logger.warning("Could not delete login session (non-fatal).", exc_info=True)


def token_subject(tokens: dict) -> str | None:
    """
    Best-effort Keycloak `sub` for the user_sub column, read from the token
    payload WITHOUT signature verification. Safe here only because the tokens
    were just received server-to-server from Keycloak's token endpoint; the
    value is used for operator lookup, never for an access decision.
    """
    for key in ("id_token", "access_token"):
        token = tokens.get(key)
        if not token:
            continue
        try:
            raw = token.split(".")[1]
            raw += "=" * (-len(raw) % 4)   # restore base64 padding
            sub =json.loads(base64.urlsafe_b64decode(raw)).get("sub")
        except Exception:
            continue
        if sub:
            return str(sub)
    return None
