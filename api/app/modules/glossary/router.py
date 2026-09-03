"""
app/modules/glossary/router.py

M8 — Tools Glossary. Mounted at /api/v1/glossary in app/main.py.

AUTH — deliberately permissive for this first pass: every endpoint (reads
AND writes) only requires `Depends(get_current_user)`, same as chat/
insights. M8's spec describes this as "Admin-managed," which would
normally mean gating POST/PUT/DELETE behind a role check the same way
`app/modules/datasources/router.py` gates create behind
`require_role("feat:datasource:create")` — but that role has to exist and
be assigned in your actual Keycloak realm before it'll work, and unlike
`feat:{datasource_name}:read`/`table:{table_name}:read`, nothing
auto-provisions a `feat:glossary:manage`-style role today. Locking this
down before you've verified your own admin account actually holds
whatever role you pick would just trade a working feature for a 403.

To restrict mutations later, once you've decided on a role name and
created it in Keycloak: change `CurrentUser` on the three mutating routes
below to `Annotated[dict, Depends(require_role("feat:glossary:manage"))]`
(import `require_role` from `app.core.guards`) — same one-line change
`datasources/router.py` uses.
"""
from __future__ import annotations

from typing import Annotated, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user
from app.db.session import get_db
from app.modules.glossary import service
from app.modules.glossary.schemas import (
    GlossaryTermCreate,
    GlossaryTermListResponse,
    GlossaryTermResponse,
    GlossaryTermUpdate,
)

CurrentUser = Annotated[dict, Depends(get_current_user)]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()

@router.post("")
@router.post(
    "/",
    response_model=GlossaryTermResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a glossary term",
)
async def create_term(
    payload:      GlossaryTermCreate,
    current_user: CurrentUser,
    db:           DB,
) -> GlossaryTermResponse:
    try:
        result = await service.create_term(
            payload, tenant_id=current_user["tenant_id"], user_id=current_user["id"], db=db,
        )
        await db.commit()
        return GlossaryTermResponse(**result)
    except ValueError as exc:
        # Two different failures share ValueError here: a duplicate keyword
        # (409) and _get_datasource's "not found" (404). Blanket-409 reported an
        # unknown datasource_id as "keyword already taken", which sent the user
        # looking for a conflicting term that does not exist. update_term
        # already distinguishes them by sniffing the message; match it.
        detail = str(exc)
        raise HTTPException(
            status_code=(
                status.HTTP_409_CONFLICT if "already exists" in detail
                else status.HTTP_404_NOT_FOUND
            ),
            detail=detail,
        )

@router.get("")
@router.get(
    "/",
    response_model=GlossaryTermListResponse,
    summary="List glossary terms for this tenant, optionally scoped to one datasource",
)
async def list_terms(
    current_user:  CurrentUser,
    db:            DB,
    datasource_id: Optional[str] = Query(
        None, description="Scope to one datasource — used by the chat composer's @ picker.",
    ),
) -> GlossaryTermListResponse:
    result = await service.list_terms(
        tenant_id=current_user["tenant_id"], db=db, datasource_id=datasource_id,
    )
    return GlossaryTermListResponse(**result)


@router.get(
    "/{term_id}",
    response_model=GlossaryTermResponse,
    summary="Get one glossary term",
)
async def get_term(
    term_id:      str,
    current_user: CurrentUser,
    db:           DB,
) -> GlossaryTermResponse:
    try:
        result = await service.get_term(term_id, current_user["tenant_id"], db)
        return GlossaryTermResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.put(
    "/{term_id}",
    response_model=GlossaryTermResponse,
    summary="Edit a glossary term",
)
async def update_term(
    term_id:      str,
    payload:      GlossaryTermUpdate,
    current_user: CurrentUser,
    db:           DB,
) -> GlossaryTermResponse:
    try:
        result = await service.update_term(term_id, payload, current_user["tenant_id"], db)
        await db.commit()
        return GlossaryTermResponse(**result)
    except ValueError as exc:
        status_code = (
            status.HTTP_409_CONFLICT if "already exists" in str(exc)
            else status.HTTP_404_NOT_FOUND
        )
        raise HTTPException(status_code=status_code, detail=str(exc))


@router.delete(
    "/{term_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,   # 204 responses must not have a response body/model
    summary="Delete a glossary term",
)
async def delete_term(
    term_id:      str,
    current_user: CurrentUser,
    db:           DB,
) -> Response:
    try:
        deleted = await service.delete_term(term_id, current_user["tenant_id"], db)
        await db.commit()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Glossary term not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
