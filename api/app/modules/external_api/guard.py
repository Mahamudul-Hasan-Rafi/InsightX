"""
app/modules/external_api/guard.py

M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).

The `X-API-Key` authentication dependency for the external surface, and the
per-key rate-limit bucket function.

WHY THIS IS NOT `core/security.py`
──────────────────────────────────
`get_current_user` resolves a Keycloak session and returns an identity dict
with realm/client roles. Nothing in that flow applies here: an external
integrator has no session, no roles, and no user record. Putting a second,
credential-shaped auth path into that module would make it much easier to
accidentally use the wrong one — the whole point of Story 116901's separate
router is that the external blast radius stays visibly separate. Same
reasoning `public_share` gives for keeping its unauthenticated routes in
their own module.

WHAT AN API KEY IS AND IS NOT SCOPED TO
───────────────────────────────────────
A key is scoped to its TENANT and to its CAPABILITY list (`scopes`). It is not
scoped to particular datasources or tables: `run_query` is called with
`allowed_tables=None`, i.e. unrestricted within the tenant, because an API key
carries no Keycloak `table:{name}:read` roles to derive a set from.

That is a deliberate, documented limit of this story, not an oversight — the
story scopes keys by capability only. If per-datasource restriction is needed
later, the natural shape is an `allowed_datasource_ids` JSONB column on
`api_keys` checked in `require_api_key`, plus a table-scope variant feeding
`allowed_tables`. Until then, treat issuing a key as granting read access to
everything in that tenant, and say so when handing one out.
"""
from __future__ import annotations

import logging
from typing import Annotated, Callable

from fastapi import BackgroundTasks, Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.api_key import ApiKey
from app.db.session import get_db
from app.modules.external_api import service

logger = logging.getLogger(__name__)

# Header name, as specified by Story 116901. Declared once so the router's
# OpenAPI description and the dependency can't disagree.
API_KEY_HEADER = "X-API-Key"


def api_key_rate_limit_key(request: Request) -> str:
    """
    Rate-limit bucket: the API key itself, not the caller's IP.

    Buckets on a hash rather than the raw key so a throttle log line can never
    contain a live credential. Truncated to 16 hex chars — still 64 bits, far
    beyond collision risk for an in-memory counter dict, and short enough to
    read in a log.

    Falls back to the IP when no key was supplied, so unauthenticated hammering
    of the endpoint is still bounded rather than sharing one "missing" bucket.
    """
    raw = request.headers.get(API_KEY_HEADER)
    if not raw:
        from app.core.rate_limiter import client_ip_key
        return f"anon:{client_ip_key(request)}"
    return f"key:{service.hash_key(raw)[:16]}"


def require_api_key(scope: str) -> Callable:
    """
    Dependency factory: authenticate the `X-API-Key` header and require one
    capability from the key's `scopes`.

    Returns the `ApiKey` row so the route can read `tenant_id` / `created_by`
    without a second lookup.

    Mirrors `core/guards.require_role`'s shape (factory returning a checker,
    with a unique `__name__` so FastAPI generates distinct dependency keys),
    which is the established convention for parameterised auth in this codebase.
    """

    async def _checker(
        background_tasks: BackgroundTasks,
        x_api_key: Annotated[str | None, Header(alias=API_KEY_HEADER)] = None,
        db: AsyncSession = Depends(get_db),
    ) -> ApiKey:
        if not x_api_key:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Missing {API_KEY_HEADER} header.",
                headers={"WWW-Authenticate": API_KEY_HEADER},
            )

        key = await service.resolve_api_key(x_api_key, db)
        if key is None:
            # Unknown and revoked are deliberately indistinguishable — see
            # service.resolve_api_key.
            logger.info("External API auth failed (unknown or revoked key).")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or revoked API key.",
                headers={"WWW-Authenticate": API_KEY_HEADER},
            )

        if scope not in (key.scopes or []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"This API key does not have the '{scope}' scope. "
                    f"Granted scopes: {', '.join(key.scopes or []) or 'none'}."
                ),
            )

        # After the response, so an operational timestamp never sits on the
        # latency path of the query itself.
        background_tasks.add_task(service.touch_last_used, key.id)
        return key

    _checker.__name__ = f"require_api_key_{scope.replace(':', '_')}"
    return _checker
