"""
app/modules/users/router.py

M10 — GET /api/v1/users. Backs the Directory tab on the Users page.

Admin-gated with `insightx-admin`, matching every other admin surface in this
app (the activity log, API-key management, model configuration). A user
directory is exactly the kind of listing that shouldn't be readable by every
authenticated caller: it enumerates who has an account, which is useful for
targeting even without any other privilege.

Read-only by design — see service.py's docstring for why creating, disabling
and role-assigning stay in Keycloak's own console.
"""
from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query

from app.core.guards import require_role
from app.modules.users import service
from app.modules.users.schemas import DirectoryListResponse

router = APIRouter()

# Same alias shape as notifications/router.py and model_config/router.py.
AdminUser = Annotated[dict, Depends(require_role("insightx-admin"))]


@router.get("")
@router.get(
    "/",
    response_model=DirectoryListResponse,
    summary="List realm users (admin only)",
    include_in_schema=False,
)
async def list_users(
    current_user: AdminUser,  # noqa: ARG001 — used purely for auth gating
    search: Optional[str] = Query(
        None, description="Matches username, first/last name or email."
    ),
    limit:  int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> DirectoryListResponse:
    """
    Always HTTP 200. A missing or unreachable Keycloak is reported in the body
    as `directory_available: false` with a human-readable reason, not as a 5xx
    — the directory being unavailable is a configuration state the page should
    explain, not a request failure the user can act on by retrying.
    """
    result = await service.list_directory_users(
        search=search, limit=limit, offset=offset,
    )
    return DirectoryListResponse(**result)
