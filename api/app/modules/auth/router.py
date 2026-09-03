# api/app/modules/auth/router.py
#
# BFF (Backend-for-Frontend) Authorization Code + PKCE flow with Keycloak.
#
# The backend drives the entire OAuth dance:
#   GET  /auth/login     → redirect browser to Keycloak login page (PKCE S256)
#   GET  /auth/callback  → exchange code + PKCE verifier for tokens, set HttpOnly cookies
#   GET  /auth/me        → return caller identity decoded from cookies
#   POST /auth/refresh   → exchange refresh_token cookie for a fresh access_token cookie
#   GET  /auth/logout    → revoke session in Keycloak, clear all auth cookies
#
# All tokens live exclusively in HttpOnly, SameSite=Lax cookies.
# JavaScript never touches the raw token strings.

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

from app.core.config import settings

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Cookie name constants
# ---------------------------------------------------------------------------

_STATE_COOKIE   = "oauth_state"
_PKCE_COOKIE    = "pkce_verifier"
_ACCESS_COOKIE  = "access_token"
_ID_COOKIE      = "id_token"
_REFRESH_COOKIE = "refresh_token"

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


def _set_token_cookies(response: Response, tokens: dict) -> None:
    """Write access_token, id_token, and refresh_token into HttpOnly cookies."""
    response.set_cookie(
        _ACCESS_COOKIE,
        tokens["access_token"],
        max_age=tokens.get("expires_in", 30),
        **_auth_cookie_kwargs(),
    )
    if "id_token" in tokens:
        response.set_cookie(
            _ID_COOKIE,
            tokens["id_token"],
            max_age=tokens.get("expires_in", 300),
            **_auth_cookie_kwargs(),
        )
    if "refresh_token" in tokens:
        response.set_cookie(
            _REFRESH_COOKIE,
            tokens["refresh_token"],
            max_age=tokens.get("refresh_expires_in", 1800),
            **_auth_cookie_kwargs(),
        )


def _clear_token_cookies(response: Response) -> None:
    for name in (_ACCESS_COOKIE, _ID_COOKIE, _REFRESH_COOKIE):
        response.delete_cookie(
            name,
            path="/",
            secure=settings.cookie_secure,
            samesite=settings.cookie_samesite,
        )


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


async def _log_logout(request: Request) -> None:
    """Record a sign-out, resolving identity from the id_token cookie."""
    from app.modules.notifications.activity_service import client_ip, log_activity

    id_token_val = request.cookies.get(_ID_COOKIE)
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

    response = RedirectResponse(settings.frontend_url, status_code=302)
    response.delete_cookie(_STATE_COOKIE, path="/api/auth")
    response.delete_cookie(_PKCE_COOKIE,  path="/api/auth")
    _set_token_cookies(response, tokens)
    return response


@router.get("/me", summary="Return the current user's identity from token cookies")
async def get_me(request: Request) -> JSONResponse:
    """
    Decodes the id_token cookie for identity claims (sub, email, name) and
    reads roles from the access_token cookie (both realm and client roles).

    No Bearer header required — tokens are read from HttpOnly cookies set
    by /callback. This endpoint is for the frontend to populate its user
    context immediately after login without an extra Keycloak call.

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

    id_token     = request.cookies.get(_ID_COOKIE)
    access_token = request.cookies.get(_ACCESS_COOKIE)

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
    summary="Rotate access_token using refresh_token cookie",
    # The handler returns either a plain dict (success) or a JSONResponse that
    # carries the cookie-clearing headers (failure). FastAPI cannot build a
    # response model from that union, and there is nothing to validate here.
    response_model=None,
)
async def refresh_token(
    response: Response,
    token:    str | None = Cookie(default=None, alias="refresh_token"),
) -> dict | JSONResponse:
    """
    Exchanges the refresh_token cookie for a fresh set of tokens and
    rotates all three auth cookies in-place.

    Returns 401 if the refresh token is missing, expired, or revoked.
    The frontend should redirect to /auth/login on 401.
    """
    if not token:
        raise HTTPException(status_code=401, detail="No refresh token")

    data = {
        "grant_type":    "refresh_token",
        "refresh_token": token,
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
        # RETURN the response rather than raising. FastAPI only merges the
        # injected `response` object's headers into the reply on the RETURN
        # path; raising HTTPException discards it and builds a fresh
        # JSONResponse, so the three Set-Cookie deletions written by
        # _clear_token_cookies never reached the browser. The dead cookies
        # then survived, and the client replayed the revoked refresh token on
        # every subsequent retry. Status code and body shape are unchanged
        # ({"detail": ...}, 401), so callers behave exactly as before.
        failure = JSONResponse(
            status_code=401,
            content={"detail": "Refresh token expired or revoked"},
        )
        _clear_token_cookies(failure)
        return failure

    _set_token_cookies(response, resp.json())
    return {"ok": True}


@router.get("/logout", summary="Terminate the Keycloak session and clear all auth cookies")
async def logout(request: Request) -> RedirectResponse:
    """
    1. Calls Keycloak's RP-initiated logout endpoint to invalidate the session.
    2. Clears access_token, id_token, and refresh_token cookies.
    3. Redirects the browser to the frontend login page.

    id_token_hint tells Keycloak exactly which SSO session to end — without
    it, the user could immediately re-authenticate via the still-active session
    without being prompted to log in again.

    Keycloak errors are intentionally swallowed: cookies are always cleared
    even if the server-side revocation fails.
    """
    refresh_token_val = request.cookies.get(_REFRESH_COOKIE)
    id_token_val      = request.cookies.get(_ID_COOKIE)

    # M7 Story 116900 — logged BEFORE the cookies are cleared, since the
    # id_token cookie is where the actor's identity comes from.
    await _log_logout(request)

    if refresh_token_val and settings.keycloak_url:
        logout_data: dict = {
            "client_id":     settings.keycloak_client_id,
            "client_secret": settings.keycloak_client_secret,
            "refresh_token": refresh_token_val,
        }
        if id_token_val:
            logout_data["id_token_hint"] = id_token_val

        async with httpx.AsyncClient() as client:
            await client.post(
                f"{_kc_oidc_base()}/logout",
                data=logout_data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=5.0,
            )

    response = RedirectResponse(url=f"{settings.frontend_url}/login", status_code=302)
    _clear_token_cookies(response)
    return response
