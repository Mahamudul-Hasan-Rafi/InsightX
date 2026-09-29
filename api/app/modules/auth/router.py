# api/app/modules/auth/router.py
#
# BFF (Backend-for-Frontend) Authorization Code + PKCE flow with Keycloak.
#
# The backend drives the entire OAuth dance:
#   GET  /auth/login     → redirect browser to Keycloak login page (PKCE S256)
#   GET  /auth/callback  → exchange code + PKCE verifier for tokens, open a server-side session
#   GET  /auth/me        → return caller identity from the session's tokens
#   POST /auth/refresh   → rotate the session's tokens using its stored refresh_token
#   GET  /auth/logout    → revoke session in Keycloak, delete it, clear auth cookies
#
# TOKENS NEVER LEAVE THE SERVER. Keycloak's tokens are stored encrypted in the
# auth_sessions table (app/core/session_store.py); the browser holds only an
# opaque, fixed-size `insightx_session` id in an HttpOnly, SameSite=Lax cookie.
#
# That is a deliberate change from the original design, which put the three
# raw tokens in cookies. A Keycloak access token lists every client role the
# user holds, InsightX grants tables via one client role EACH, and browsers
# silently drop any cookie over 4096 bytes — so a user with a few dozen table
# grants had their access_token cookie discarded on every sign-in and looped
# between /me (401) and Keycloak forever. A session id's size never changes.

import base64
import hashlib
import json
import logging
import os
import secrets
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Cookie, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from app.core import session_store
from app.core.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Cookie name constants
# ---------------------------------------------------------------------------

_STATE_COOKIE   = "oauth_state"
_PKCE_COOKIE    = "pkce_verifier"

# The ONLY long-lived auth cookie: an opaque id resolved server-side.
_SESSION_COOKIE = session_store.SESSION_COOKIE

# Cookies the BFF used to put raw tokens in, before tokens moved server-side.
# Nothing reads them any more. They are still deleted on sign-in, failed
# refresh and sign-out so a browser carrying them from before this change
# gets cleaned up. (_ACCESS_COOKIE is also still the dev-mode placeholder
# /login sets — harmless, nothing reads it in dev mode either.)
_ACCESS_COOKIE  = "access_token"
_ID_COOKIE      = "id_token"
_REFRESH_COOKIE = "refresh_token"
_LEGACY_TOKEN_COOKIES = (_ACCESS_COOKIE, _ID_COOKIE, _REFRESH_COOKIE)

# Shown when the session table can't be reached. Surfaced as 503 — never
# 401, which the frontend would answer with a Keycloak redirect that
# Keycloak's live SSO session bounces straight back (a redirect loop).
_SESSION_STORE_DOWN = "Sign-in service is temporarily unavailable. Please try again shortly."

# state + PKCE cookies' lifetime. Was 15 min (covers a slow login/2FA) but
# that was too tight in practice — a browser tab left open for a while
# before the user actually completes the Keycloak login form would have the
# state/pkce_verifier cookies expire before the /callback round trip
# finished, surfacing as "Invalid or missing OAuth state — possible CSRF
# attempt" even though nothing was actually wrong. Stretched to 1 day.
# Trade-off: this widens the window during which a captured/leaked `state`
# value could theoretically be replayed, from 15 min to 24h — acceptable
# here since `state` is single-use per login attempt and this is an
# internal tool, but worth knowing if this code is ever reused somewhere
# more exposed.
_STATE_TTL      = 86400


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _kc_oidc_base() -> str:
    return (
        f"{settings.keycloak_url.rstrip('/')}/realms/{settings.keycloak_realm}"
        "/protocol/openid-connect"
    )


def _auth_cookie_kwargs(max_age: int | None = None) -> dict:
    """Common attributes shared by all long-lived auth cookies."""
    kw: dict = {
        "httponly": True,
        "secure":   settings.cookie_secure,
        "samesite": settings.cookie_samesite,
        "path":     "/",
    }
    if max_age is not None:
        kw["max_age"] = max_age
    return kw


def _set_session_cookie(response: Response, raw_sid: str, tokens: dict) -> None:
    """
    Write the opaque session-id cookie. Its Max-Age tracks the refresh
    token's lifetime (the session's real end) — the same value the DB row's
    expires_at uses — and is re-issued on every refresh to slide it forward.
    """
    response.set_cookie(
        _SESSION_COOKIE,
        raw_sid,
        max_age=session_store.session_ttl_seconds(tokens),
        **_auth_cookie_kwargs(),
    )


def _clear_auth_cookies(response: Response, *, keep_session: bool = False) -> None:
    """
    Delete the session cookie and any legacy raw-token cookies.

    keep_session=True clears only the legacy ones — used by /callback, which
    sets a fresh session cookie on the same response and must not also emit
    a competing deletion for it.
    """
    names = _LEGACY_TOKEN_COOKIES if keep_session else (_SESSION_COOKIE, *_LEGACY_TOKEN_COOKIES)
    for name in names:
        response.delete_cookie(
            name,
            path="/",
            secure=settings.cookie_secure,
            samesite=settings.cookie_samesite,
        )


async def _load_session_tokens(request: Request) -> dict | None:
    """
    The caller's stored Keycloak tokens, or None if they have no live session.
    Raises 503 (not 401 — see _SESSION_STORE_DOWN) if the store is unreachable.
    """
    try:
        return await session_store.load_session(request.cookies.get(_SESSION_COOKIE))
    except session_store.SessionStoreUnavailable:
        raise HTTPException(status_code=503, detail=_SESSION_STORE_DOWN)


def _decode_jwt_payload(token: str) -> dict:
    """Decode the payload segment of a JWT without verifying the signature.

    Used only for reading identity claims from tokens that were already
    verified server-side by Keycloak during the code exchange.
    """
    try:
        raw = token.split(".")[1]
        raw += "=" * (4 - len(raw) % 4)   # restore base64 padding
        return json.loads(base64.b64decode(raw))
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or malformed token")


# ---------------------------------------------------------------------------
# M7 — activity-trail helpers (Story 116900)
#
# This module is otherwise database-free, so these are the only DB touchpoints
# in the auth router. All three are best-effort: log_activity() opens its own
# session and swallows every exception, so an audit failure can never block a
# sign-in or sign-out.
# ---------------------------------------------------------------------------

async def _log_login_failed(
    request: Request, *, reason: str, detail: str | None = None
) -> None:
    """
    Record a failed OAuth callback.

    activity_log.user_id is NOT NULL but no identity exists on these paths (see
    the callback docstring), so the actor is the literal 'anonymous'. The IP is
    the only correlatable field, which is exactly what the failed-login rule in
    suspicious_activity.py keys on.
    """
    from app.modules.notifications.activity_service import client_ip, log_activity

    await log_activity(
        tenant_id=settings.keycloak_realm,
        user_id="anonymous",
        user_name=None,
        action="login_failed",
        ip_address=client_ip(request),
        details={"reason": reason, **({"detail": detail} if detail else {})},
    )


async def _log_login_success(request: Request, tokens: dict) -> None:
    """Record a successful sign-in, resolving identity from the fresh tokens."""
    from app.core.security import resolve_user
    from app.modules.notifications.activity_service import (
        actor_name, client_ip, log_activity,
    )

    try:
        user = await resolve_user(tokens["access_token"])
    except Exception:
        # A token we cannot resolve is not worth failing the login over — the
        # exchange already succeeded, so the user is legitimately signed in.
        logger.warning("Could not resolve user for login audit (non-fatal).", exc_info=True)
        return

    await log_activity(
        tenant_id=user["tenant_id"],
        user_id=user["id"],
        user_name=actor_name(user),
        action="login",
        ip_address=client_ip(request),
    )


async def _log_logout(request: Request, id_token_val: str | None) -> None:
    """Record a sign-out, resolving identity from the session's id_token."""
    from app.modules.notifications.activity_service import client_ip, log_activity

    if not id_token_val:
        # Nothing to attribute the event to — a cookie-less logout is a no-op
        # for the trail rather than an 'anonymous' row that says nothing.
        return
    try:
        claims = _decode_jwt_payload(id_token_val)
    except Exception:
        return

    await log_activity(
        tenant_id=claims.get("tenant_id") or settings.keycloak_realm,
        user_id=claims.get("sub", ""),
        user_name=(claims.get("name") or claims.get("preferred_username") or None),
        action="logout",
        ip_address=client_ip(request),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/login", summary="Redirect browser to Keycloak login page (PKCE S256)")
async def login() -> RedirectResponse:
    """
    Step 1 of the Authorization Code + PKCE flow.

    Generates:
      - state  : random token stored in a short-lived HttpOnly cookie (CSRF protection)
      - code_verifier  : random secret stored in a short-lived HttpOnly cookie
      - code_challenge : SHA-256(code_verifier) sent to Keycloak

    Keycloak will echo `state` back in the callback URL so we can verify it.
    Keycloak will verify the `code_challenge` when we submit the `code_verifier`
    in the token exchange — proving both requests came from the same client.

    Dev mode (KEYCLOAK_URL empty): skips Keycloak and redirects straight to
    the frontend with a placeholder cookie so local dev works without SSO.
    """
    if not settings.keycloak_url:
        response = RedirectResponse(settings.frontend_url, status_code=302)
        response.set_cookie(_ACCESS_COOKIE, "dev-bypass", max_age=86400, **_auth_cookie_kwargs())
        logger.info("Dev mode: skipping Keycloak login, setting dev-bypass cookie")
        return response

    state = secrets.token_urlsafe(32)

    # PKCE S256: verifier is random bytes (base64url-encoded); challenge is its SHA-256 hash
    code_verifier  = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
    code_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(code_verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")

    params = {
        "response_type":         "code",
        "client_id":             settings.keycloak_client_id,
        "redirect_uri":          settings.redirect_uri,
        "scope":                 "openid profile email",
        "state":                 state,
        "code_challenge":        code_challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{_kc_oidc_base()}/auth?{urlencode(params)}"
    response = RedirectResponse(auth_url, status_code=302)

    # Scope temporary cookies to /api/auth so they're not sent on every API request.
    # The router is mounted at /api/auth, so path must start with /api/auth
    # for the browser to include these cookies on the /api/auth/callback request.
    response.set_cookie(
        _STATE_COOKIE, state, max_age=_STATE_TTL,
        httponly=True, secure=settings.cookie_secure,
        samesite=settings.cookie_samesite, path="/api/auth",
    )
    response.set_cookie(
        _PKCE_COOKIE, code_verifier, max_age=_STATE_TTL,
        httponly=True, secure=settings.cookie_secure,
        samesite=settings.cookie_samesite, path="/api/auth",
    )

    # The full auth_url carries state and code_challenge; log only the
    # destination so login flows stay traceable without putting live OAuth
    # parameters into the log store.
    logger.info("Redirecting to Keycloak login page")
    return response


@router.get("/callback", summary="OAuth2 callback — exchange code + PKCE verifier for tokens")
async def callback(
    request:       Request,
    code:          str       = Query(..., description="Authorization code from Keycloak"),
    state:         str       = Query(..., description="State parameter for CSRF validation"),
    error:         str | None = Query(default=None),
    error_description: str | None = Query(default=None),
    stored_state:  str | None = Cookie(default=None, alias="oauth_state"),
    code_verifier: str | None = Cookie(default=None, alias="pkce_verifier"),
) -> RedirectResponse:
    """
    Step 2 of the Authorization Code + PKCE flow.

    Keycloak redirects the browser here with ?code=<code>&state=<state>.
    1. Validates the state cookie (CSRF check).
    2. Validates the PKCE verifier cookie is present.
    3. Exchanges the code + verifier for tokens (server-to-server call).
    4. Stores access_token, id_token, and refresh_token in HttpOnly cookies.
    5. Clears the temporary state and PKCE cookies.
    6. Redirects to the frontend application.

    M7 Story 116900 note — every failure branch below logs 'login_failed', and
    all of them are OAuth-PROTOCOL failures (CSRF, PKCE, token exchange). A
    wrong password never reaches this endpoint: Keycloak hosts the login form
    and re-renders it itself, so the browser never gets redirected back here.
    That is why the failed-login rule in suspicious_activity.py is keyed on IP
    rather than user — there is no user identity available on these paths.
    """
    if error:
        await _log_login_failed(request, reason="keycloak_error", detail=error)
        raise HTTPException(
            status_code=400,
            detail=f"Keycloak error: {error} — {error_description}",
        )

    if not stored_state or stored_state != state:
        await _log_login_failed(request, reason="state_mismatch")
        raise HTTPException(
            status_code=400,
            detail="Invalid or missing OAuth state — possible CSRF attempt",
        )

    if not code_verifier:
        await _log_login_failed(request, reason="pkce_missing")
        raise HTTPException(
            status_code=400,
            detail="PKCE verifier missing — please try logging in again",
        )

    # NEVER log `code`. It is a single-use OAuth credential, and this line
    # previously wrote it to stdout on every successful login — which this
    # deployment ships to Loki, putting live credentials in a searchable store.
    logger.info("Exchanging authorization code for tokens with Keycloak")

    data = {
        "grant_type":    "authorization_code",
        "code":          code,
        "redirect_uri":  settings.redirect_uri,
        "client_id":     settings.keycloak_client_id,
        "client_secret": settings.keycloak_client_secret,
        "code_verifier": code_verifier,   # proves this is the same client that started the flow
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{_kc_oidc_base()}/token",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10.0,
        )

    if resp.status_code != 200:
        await _log_login_failed(request, reason="token_exchange_failed")
        raise HTTPException(
            status_code=502,
            # Keycloak's raw body is logged for operators but NOT reflected to
            # the browser — it can carry client/realm internals the caller has
            # no business seeing.
            detail="Authentication failed while exchanging the login code. Please try again.",
        )

    tokens   = resp.json()

    # M7 Story 116900 — successful sign-in. Awaited rather than deferred to a
    # BackgroundTask because this handler returns a RedirectResponse built by
    # hand; there is no BackgroundTasks instance attached to it, and the error
    # branches above raise, where background tasks would not run at all.
    # log_activity() swallows its own failures, so this can never block a login.
    await _log_login_success(request, tokens)

    # Keep the tokens server-side and hand the browser only a session id. The
    # tokens can be any size (they grow with the user's role count); the
    # cookie is always 43 characters. See the module header for the bug this
    # replaced.
    #
    # A browser signing in again may still carry a previous session id —
    # retire that row now rather than leaving it to expire (best-effort).
    await session_store.delete_session(request.cookies.get(_SESSION_COOKIE))
    try:
        raw_sid = await session_store.create_session(
            tokens, user_sub=session_store.token_subject(tokens),
        )
    except session_store.SessionStoreUnavailable:
        # Keycloak accepted the user but we can't remember them. Fail visibly
        # with 503 instead of redirecting on without a session — that would
        # just 401 at /me and restart the login round trip.
        raise HTTPException(status_code=503, detail=_SESSION_STORE_DOWN)

    response = RedirectResponse(settings.frontend_url, status_code=302)
    response.delete_cookie(_STATE_COOKIE, path="/api/auth")
    response.delete_cookie(_PKCE_COOKIE,  path="/api/auth")
    # Drop any pre-session-store token cookies this browser still carries.
    _clear_auth_cookies(response, keep_session=True)
    _set_session_cookie(response, raw_sid, tokens)
    return response


@router.get("/me", summary="Return the current user's identity from the login session")
async def get_me(request: Request) -> JSONResponse:
    """
    Decodes the session's id_token for identity claims (sub, email, name) and
    reads roles from its access_token (both realm and client roles).

    No Bearer header required — the tokens are looked up server-side from the
    insightx_session cookie set by /callback. This endpoint is for the
    frontend to populate its user context immediately after login without an
    extra Keycloak call.

    401 = no live session (frontend refreshes, then re-logs-in).
    503 = session store unreachable (frontend shows an error; must NOT be a
          401, or the Keycloak round trip would loop).

    Dev mode (KEYCLOAK_URL empty): returns a hardcoded dev identity so
    local development works without a running Keycloak instance.
    """
    if not settings.keycloak_url:
        return JSONResponse({
            "sub":        "dev-user-001",
            "username":   "dev",
            "email":      "dev@insightx.local",
            "name":       "Dev User",
            "given_name": "Dev",
            "roles":      ["insightx-admin"],
            "tenant_id":  "dev-tenant-001",
        })

    tokens       = await _load_session_tokens(request) or {}
    id_token     = tokens.get("id_token")
    access_token = tokens.get("access_token")

    if not id_token or not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    # VERIFY the access token before trusting anything in it. This endpoint used
    # to base64-decode both cookies with no signature, expiry or issuer check,
    # which meant (a) an expired session still reported itself as live, so the
    # frontend never refreshed or re-logged-in while every real API call 401'd,
    # and (b) `roles` below — which gates admin-only UI — came from a payload
    # anyone could hand-craft. _verify_token is the same JWKS-backed check
    # get_current_user applies to every other authenticated request.
    #
    # Imported locally, matching how _log_login_success already imports from
    # app.core.security, to keep this module free of an import-time dependency
    # on the JWKS machinery.
    from app.core.security import _verify_token

    access_payload = await _verify_token(access_token)
    # The id_token carries only cosmetic display claims (name/email/given_name)
    # and is decoded, not verified — but only AFTER the access token above has
    # proven the session is genuine and live, so a forged id_token cannot be
    # presented on its own.
    id_payload = _decode_jwt_payload(id_token)

    # Collect roles from both realm_access (realm-level) and resource_access (client-level).
    # Keycloak places roles differently depending on admin configuration; reading both
    # ensures the app works regardless.
    # Realm-level roles (e.g. insightx-admin)
    realm_roles = access_payload.get("realm_access", {}).get("roles", [])

    # Client-level roles — collect from ALL clients in resource_access so that
    # feat:* roles defined on the frontend client (e.g. "InsightX") are included
    # even if keycloak_client_id points to a different backend client.
    client_roles: list[str] = []
    for client_data in access_payload.get("resource_access", {}).values():
        client_roles.extend(client_data.get("roles", []))

    all_roles = list(dict.fromkeys(realm_roles + client_roles))  # dedup, preserve order

    return JSONResponse({
        "sub":        id_payload.get("sub"),
        "username":   id_payload.get("preferred_username"),
        "email":      id_payload.get("email"),
        "name":       id_payload.get("name"),
        "given_name": id_payload.get("given_name"),
        "roles":      all_roles,
        "tenant_id":  access_payload.get("tenant_id") or settings.keycloak_realm,
        "exp":        id_payload.get("exp"),
    })


@router.post(
    "/refresh",
    summary="Rotate the login session's tokens using its stored refresh_token",
    # The handler returns either a plain dict (success) or a JSONResponse that
    # carries the cookie-clearing headers (failure). FastAPI cannot build a
    # response model from that union, and there is nothing to validate here.
    response_model=None,
)
async def refresh_token(request: Request, response: Response) -> dict | JSONResponse:
    """
    Exchanges the session's stored refresh_token for a fresh set of tokens,
    stores them back into the same session, and slides the session cookie's
    expiry forward. The session id itself does not change.

    Returns 401 (and clears the auth cookies) if there is no session or
    Keycloak rejects the refresh token. The frontend redirects to
    /auth/login on 401. Returns 503 if the session store is unreachable.
    """
    raw_sid = request.cookies.get(_SESSION_COOKIE)
    tokens  = await _load_session_tokens(request) or {}
    stored_refresh = tokens.get("refresh_token")

    if not stored_refresh:
        return _refresh_failure("No active session")

    data = {
        "grant_type":    "refresh_token",
        "refresh_token": stored_refresh,
        "client_id":     settings.keycloak_client_id,
        "client_secret": settings.keycloak_client_secret,
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{_kc_oidc_base()}/token",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10.0,
        )

    if resp.status_code != 200:
        # Lost-race check before declaring the session dead. Two tabs can
        # refresh the same session at once; if Keycloak rotates refresh
        # tokens, the slower call presents an already-used token and is
        # rejected even though the faster call succeeded. If the stored
        # refresh token has changed since we read it, that is what happened —
        # the session is fine, so report success instead of logging the user
        # out of every tab.
        try:
            latest = await session_store.load_session(raw_sid)
        except session_store.SessionStoreUnavailable:
            latest = None
        if latest and latest.get("refresh_token") not in (None, stored_refresh):
            return {"ok": True}

        await session_store.delete_session(raw_sid)
        return _refresh_failure("Refresh token expired or revoked")

    new_tokens = resp.json()
    try:
        still_live = await session_store.update_session(raw_sid, new_tokens)
    except session_store.SessionStoreUnavailable:
        raise HTTPException(status_code=503, detail=_SESSION_STORE_DOWN)
    if not still_live:
        # Signed out (e.g. in another tab) while this refresh was in flight.
        return _refresh_failure("Session ended")

    _set_session_cookie(response, raw_sid, new_tokens)
    return {"ok": True}


def _refresh_failure(detail: str) -> JSONResponse:
    """
    401 for a refresh that cannot succeed, with the auth cookies cleared.

    RETURNED rather than raised: FastAPI only merges an injected `response`
    object's headers into the reply on the RETURN path; raising
    HTTPException builds a fresh JSONResponse and would discard the
    Set-Cookie deletions, leaving a dead cookie the client keeps replaying.
    Status code and body shape ({"detail": ...}, 401) are what callers expect.
    """
    failure = JSONResponse(status_code=401, content={"detail": detail})
    _clear_auth_cookies(failure)
    return failure


@router.get("/logout", summary="Terminate the Keycloak session and clear all auth cookies")
async def logout(request: Request) -> RedirectResponse:
    """
    1. Calls Keycloak's RP-initiated logout endpoint to invalidate the session.
    2. Deletes the server-side session and clears the auth cookies.
    3. Redirects the browser to the frontend login page.

    id_token_hint tells Keycloak exactly which SSO session to end — without
    it, the user could immediately re-authenticate via the still-active session
    without being prompted to log in again.

    Keycloak and session-store errors are intentionally swallowed: the
    browser's cookies are always cleared even if server-side revocation fails.
    """
    raw_sid = request.cookies.get(_SESSION_COOKIE)
    try:
        tokens = await session_store.load_session(raw_sid) or {}
    except session_store.SessionStoreUnavailable:
        tokens = {}
    refresh_token_val = tokens.get("refresh_token")
    id_token_val      = tokens.get("id_token")

    # M7 Story 116900 — logged BEFORE the session is deleted, since its
    # id_token is where the actor's identity comes from.
    await _log_logout(request, id_token_val)

    if refresh_token_val and settings.keycloak_url:
        logout_data: dict = {
            "client_id":     settings.keycloak_client_id,
            "client_secret": settings.keycloak_client_secret,
            "refresh_token": refresh_token_val,
        }
        if id_token_val:
            logout_data["id_token_hint"] = id_token_val

        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    f"{_kc_oidc_base()}/logout",
                    data=logout_data,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    timeout=5.0,
                )
        except httpx.HTTPError:
            # Network failure reaching Keycloak. Previously this escaped and
            # skipped the cookie clearing below, contradicting the docstring.
            logger.warning("Keycloak logout call failed (non-fatal).", exc_info=True)

    await session_store.delete_session(raw_sid)

    response = RedirectResponse(url=f"{settings.frontend_url}/login", status_code=302)
    _clear_auth_cookies(response)
    return response
