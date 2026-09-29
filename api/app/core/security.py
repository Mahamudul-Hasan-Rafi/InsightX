# api/app/core/security.py
#
# FastAPI dependency — resolves the authenticated caller's identity.
#
# Token resolution order:
#   1. insightx_session HttpOnly cookie → server-side session → access token
#      (BFF Authorization Code flow; see app/core/session_store.py for why the
#      token itself is no longer a cookie)
#   2. Authorization: Bearer header  (service-to-service calls)
#
# Dev mode (KEYCLOAK_URL is empty): returns a hardcoded dev user so every
# endpoint works without a running Keycloak instance.

from __future__ import annotations

import base64
import json
import logging
import time
from typing import Annotated, Mapping, Optional

import httpx
from fastapi import Depends, HTTPException, Request, status

from app.core.config import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# JWKS cache
# ---------------------------------------------------------------------------

_jwks_cache: list[dict] = []
_jwks_fetched_at: float = 0.0
_JWKS_TTL = 3600.0  # re-fetch public keys once per hour


async def _get_jwks(*, force_refresh: bool = False) -> list[dict]:
    global _jwks_cache, _jwks_fetched_at
    if not force_refresh and _jwks_cache and (time.time() - _jwks_fetched_at) < _JWKS_TTL:
        return _jwks_cache
    url = (
        f"{settings.keycloak_url.rstrip('/')}/realms/{settings.keycloak_realm}"
        "/protocol/openid-connect/certs"
    )
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, timeout=5.0)
        resp.raise_for_status()
    _jwks_cache = resp.json().get("keys", [])
    _jwks_fetched_at = time.time()
    logger.info("Fetched %d JWKS signing key(s) from Keycloak (kids=%s).",
                len(_jwks_cache), [k.get("kid") for k in _jwks_cache])
    return _jwks_cache


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------

def _b64pad(s: str) -> bytes:
    """Base64url-decode a segment that may be missing padding."""
    return base64.urlsafe_b64decode(s + "=" * (4 - len(s) % 4))


def _jwt_header(token: str) -> dict:
    try:
        return json.loads(_b64pad(token.split(".")[0]))
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")


async def _verify_token(token: str) -> dict:
    """
    Verify JWT signature against Keycloak JWKS and return claims.

    Uses PyJWT for RS256/ES256 signature + expiry + issuer checks.
    Falls back to an unverified payload decode when PyJWT is unavailable
    (useful in early local dev before all dependencies are installed).
    """
    try:
        import jwt as pyjwt
        from jwt.algorithms import ECAlgorithm, RSAAlgorithm

        header = _jwt_header(token)
        kid = header.get("kid")
        alg = header.get("alg", "RS256")

        keys = await _get_jwks()
        jwk = next((k for k in keys if k.get("kid") == kid), None)
        if jwk is None:
            # kid not in our cached key set — most likely Keycloak rotated its
            # signing key since we last fetched (or the token predates a
            # backend restart that reset the in-memory cache). Force a
            # refresh and retry ONCE before giving up. Previously this fell
            # back to keys[0] (an arbitrary, possibly wrong-purpose key —
            # e.g. an "enc" key instead of "sig", or a different algorithm),
            # which fails signature verification with a misleading generic
            # error instead of a clear "stale key" message.
            logger.info("kid=%s not in cached JWKS (%d keys) — forcing refresh.", kid, len(keys))
            keys = await _get_jwks(force_refresh=True)
            jwk = next((k for k in keys if k.get("kid") == kid), None)
            if jwk is None:
                raise HTTPException(
                    status_code=401,
                    detail=f"No signing key found for kid={kid!r} even after refresh.",
                )

        cls = RSAAlgorithm if alg.startswith("RS") else ECAlgorithm
        public_key = cls.from_jwk(jwk)

        claims: dict = pyjwt.decode(
            token,
            public_key,
            algorithms=[alg],
            options={"verify_aud": False},
            # Keycloak (10.11.200.99) and this machine's clocks aren't
            # perfectly synced — PyJWT checks iat/exp/nbf against the LOCAL
            # clock with zero tolerance by default, so any drift makes a
            # freshly-issued token look "not yet valid" here
            # (ImmatureSignatureError). Measured ~170s of local clock drift
            # during development (this machine's clock was running behind
            # real time) — 300s leeway gives comfortable margin above that
            # without meaningfully weakening expiry enforcement. The real
            # fix is syncing this machine's system clock; this is a
            # tolerance, not a substitute for that.
            leeway=300,
        )
        expected_iss = (
            f"{settings.keycloak_url.rstrip('/')}/realms/{settings.keycloak_realm}"
        )
        if claims.get("iss", "").rstrip("/") != expected_iss.rstrip("/"):
            logger.warning("Token issuer mismatch: got %r, expected %r.", claims.get("iss"), expected_iss)
            raise HTTPException(status_code=401, detail="Invalid token issuer")
        return claims

    except HTTPException:
        raise
    except ImportError:
        # PyJWT unavailable — decode without signature verification (dev only)
        try:
            return json.loads(_b64pad(token.split(".")[1]))
        except Exception:
            raise HTTPException(status_code=401, detail="Malformed token payload")
    except Exception as exc:
        # Previously swallowed silently — logged here since "Token
        # verification failed" alone gives no way to tell an expired token
        # apart from a JWKS/key mismatch, a decode error, etc.
        logger.warning("Token verification failed: %s: %s", type(exc).__name__, exc)
        raise HTTPException(status_code=401, detail="Token verification failed") from exc


# ---------------------------------------------------------------------------
# FastAPI dependency
# ---------------------------------------------------------------------------

async def resolve_user(token: str | None) -> dict:
    """
    Transport-agnostic identity resolution — takes a raw bearer/cookie token
    string and returns the caller as a plain dict with keys:
      id, tenant_id, email, roles, client_roles, name, username

    Extracted from get_current_user() so both the HTTP dependency (which
    pulls the token from a Request) and the Socket.IO `connect` handler
    (which has no Request object — it parses the session cookie from the raw
    ASGI environ's Cookie header and resolves it via session_access_token())
    share the exact same verification logic.
    """
    if not settings.keycloak_url:
        return {
            "id":        "dev-user-001",
            "tenant_id": "dev-tenant-001",
            "email":     "dev@insightx.local",
            "roles":     ["insightx-admin"],
            "name":      "Dev User",
            "username":  "dev",
        }

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    claims = await _verify_token(token)

    realm_roles: list[str] = claims.get("realm_access", {}).get("roles", [])
    client_roles: list[str] = []
    for client_data in claims.get("resource_access", {}).values():
        client_roles.extend(client_data.get("roles", []))

    return {
        "id":           claims.get("sub", ""),
        "tenant_id":    claims.get("tenant_id") or settings.keycloak_realm,
        "email":        claims.get("email", ""),
        "roles":        realm_roles,
        "client_roles": list(dict.fromkeys(client_roles)),
        "name":         claims.get("name", ""),
        "username":     claims.get("preferred_username", ""),
    }


async def session_access_token(cookies: Mapping[str, str]) -> str | None:
    """
    Resolve the caller's access token from their BFF session cookie.

    The browser holds only an opaque `insightx_session` id; the Keycloak tokens
    live server-side in auth_sessions (see app/core/session_store.py — they
    moved there because a token carrying many per-table roles outgrew the
    browser's 4 KB cookie limit and was silently dropped).

    Takes a plain cookie mapping rather than a Request so the Socket.IO
    handshake — which has only a raw ASGI environ — shares this exact lookup.

    Returns None when there is no usable session (→ caller answers 401).
    Raises 503, NOT 401, when the session store itself is unreachable: the
    frontend treats 401 as "go to Keycloak", and Keycloak's live SSO session
    would bounce straight back — an outage must not masquerade as signed-out.
    """
    if not settings.keycloak_url:
        # Dev mode — resolve_user() returns the hardcoded dev user without a
        # token, so don't make local dev depend on the auth_sessions table.
        return None

    # Local import keeps this module free of an import-time dependency on the
    # DB engine / ORM (security.py is imported almost everywhere).
    from app.core import session_store

    try:
        tokens = await session_store.load_session(cookies.get(session_store.SESSION_COOKIE))
    except session_store.SessionStoreUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sign-in service is temporarily unavailable. Please try again shortly.",
        )
    return (tokens or {}).get("access_token")


async def get_current_user(request: Request) -> dict:
    """
    Returns the authenticated caller as a plain dict with keys:
      id, tenant_id, email, roles, name, username

    Resolves from the insightx_session cookie's server-side session (BFF
    flow) first, then from an Authorization: Bearer header
    (service-to-service).
    """
    token = await session_access_token(request.cookies)
    if not token:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]

    return await resolve_user(token)


async def get_optional_user(request: Request) -> Optional[dict]:
    """
    Like get_current_user(), but returns None instead of raising when the
    caller is anonymous or presents an unusable token.

    Added for M6's public share/embed surface (app/modules/public_share/), which
    genuinely serves both audiences from the same endpoint: a `public` share is
    readable with no session at all, while a `private` share needs the viewer's
    authenticated email to match its recipient list. Neither
    Depends(get_current_user) (401s anonymous callers) nor omitting auth
    entirely (loses the identity private shares need) can express that on its
    own.

    Swallowing every exception is deliberate here and is NOT a weakening of
    auth: this dependency never grants access by itself. It only supplies an
    identity that share_service.resolve_share() may then require. A malformed,
    expired, or forged token simply yields None, which resolve_share treats
    exactly as it treats an anonymous viewer — public shares still resolve,
    private ones still 403.

    IMPORTANT: do not reach for this anywhere else. Every other endpoint in the
    codebase should keep using get_current_user / require_role.
    """
    try:
        return await get_current_user(request)
    except Exception as exc:
        # Debug only, and behaviour is IDENTICAL regardless of what's logged
        # here (always returns None) — this must never become a signal an
        # attacker probing share links could distinguish from the outside.
        # It exists purely so a legitimate "why does my share link treat me
        # as anonymous" report has a server-side trail to check.
        logger.debug("resolve_share_viewer: token rejected (%s)", type(exc).__name__)
        return None


# Type alias — routes declare `current_user: CurrentUser` instead of the full Annotated form
CurrentUser = Annotated[dict, Depends(get_current_user)]
