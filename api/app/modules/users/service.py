"""
app/modules/users/service.py

Read-only listing of realm users, via Keycloak's Admin REST API.

WHY KEYCLOAK IS THE SOURCE OF TRUTH (and there is no `users` table)
───────────────────────────────────────────────────────────────────
This app has never stored users. Identity comes entirely from Keycloak
(BFF OIDC flow, see app/modules/auth/router.py), authorization comes from
realm/client roles, and `keycloak_roles.py` already treats Keycloak as
authoritative by syncing derived roles INTO it on every startup. Mirroring
users into Postgres would create a second copy that goes stale the moment
someone is added or disabled in Keycloak's own console — the classic
two-sources-of-truth failure — for no benefit, since every read here is a
listing.

The admin credentials are the SAME service account keycloak_roles.py already
uses (`settings.keycloak_admin_*`), and `_get_admin_token` is imported from
there rather than reimplemented, so there is exactly one place that knows how
this app authenticates to Keycloak's admin API.

DELIBERATELY READ-ONLY. No create, no disable, no role assignment, no password
reset. Those all exist in Keycloak's own admin console, which has the audit
trail, the confirmation flows and the permission model for them — reproducing
a worse version here would be a genuine security regression, and it matches
the documented M10 posture that role assignment happens in Keycloak.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# Keycloak's admin API caps page size server-side anyway; this is the ceiling
# we ask for so a large realm can't stall the page on one request.
_MAX_PAGE = 200
_HTTP_TIMEOUT = 15.0


def _iso_from_millis(value: Any) -> Optional[str]:
    """Keycloak's createdTimestamp is epoch MILLIseconds, not seconds."""
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _to_directory_user(raw: dict) -> dict:
    """
    Project Keycloak's user representation down to the four identity fields
    the directory shows. Everything else — credentials metadata, attributes,
    required actions, federation links — is dropped here, on purpose.
    """
    return {
        "id":         str(raw.get("id") or ""),
        "username":   str(raw.get("username") or ""),
        "email":      raw.get("email") or None,
        "first_name": raw.get("firstName") or None,
        "last_name":  raw.get("lastName") or None,
        "enabled":    bool(raw.get("enabled", True)),
        "created_at": _iso_from_millis(raw.get("createdTimestamp")),
    }


async def list_directory_users(
    *,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """
    List realm users. Never raises — an unreachable or unconfigured Keycloak
    returns `directory_available=False` with a reason, so the page can explain
    itself instead of showing an empty table that looks like "no users exist".
    """
    if not settings.keycloak_url:
        # Dev mode (KEYCLOAK_URL empty) runs on a hardcoded identity and has
        # no realm to query. This is an expected configuration, not an error.
        return {
            "items": [], "total": 0,
            "directory_available": False,
            "unavailable_reason":
                "Keycloak is not configured, so there is no user directory to "
                "read. This is expected in local development.",
        }

    if not (settings.keycloak_admin_username and settings.keycloak_admin_password):
        return {
            "items": [], "total": 0,
            "directory_available": False,
            "unavailable_reason":
                "No Keycloak admin service account is configured "
                "(KEYCLOAK_ADMIN_USERNAME / KEYCLOAK_ADMIN_PASSWORD), so the "
                "directory cannot be read.",
        }

    # Imported from keycloak_roles so this module does not become a second
    # place that knows how to authenticate to the Keycloak admin API.
    from app.core.keycloak_roles import _get_admin_token

    params: dict[str, Any] = {"first": offset, "max": min(limit, _MAX_PAGE)}
    count_params: dict[str, Any] = {}
    if search:
        # Keycloak matches this against username, first/last name and email.
        params["search"] = search
        count_params["search"] = search

    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            token = await _get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}"}
            base = f"{settings.keycloak_url}/admin/realms/{settings.keycloak_realm}"

            resp = await client.get(f"{base}/users", params=params, headers=headers)
            resp.raise_for_status()
            raw_users = resp.json() or []

            # Separate endpoint — /users returns only the current page, so
            # paginating off len(raw_users) would report a total that shrinks
            # as you page through.
            total = len(raw_users)
            try:
                count_resp = await client.get(
                    f"{base}/users/count", params=count_params, headers=headers,
                )
                count_resp.raise_for_status()
                total = int(count_resp.json())
            except Exception:
                # Non-fatal: a wrong total is a pagination annoyance, an
                # exception here would lose the user list entirely.
                logger.warning("Keycloak /users/count failed; falling back to page size")

        return {
            "items": [_to_directory_user(u) for u in raw_users],
            "total": total,
            "directory_available": True,
            "unavailable_reason": None,
        }

    except Exception as exc:
        logger.warning("Could not read the Keycloak user directory: %s", exc)
        return {
            "items": [], "total": 0,
            "directory_available": False,
            "unavailable_reason": (
                "Could not reach Keycloak to read the user directory. Check "
                "that it is running and that the admin service account is valid."
            ),
        }
