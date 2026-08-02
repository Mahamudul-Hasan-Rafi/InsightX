"""
app/modules/insights/router.py

M4 — Create Insight. Mounted at /api/v1/insights in app/main.py.

Auth pattern: base auth is plain `Depends(get_current_user)` (mirrors
app/modules/chat/router.py) rather than annotations/datasources' `Depends
(require_role("api:datasource:read"))` — insights are a personal, per-user
artifact (like chat conversations), not a datasource-administration action,
and there is no `api:insight:*` client role defined anywhere in this
codebase's Keycloak configuration. Gating behind a role that doesn't exist
in the realm would lock out every non-admin user.

On top of that base auth, every endpoint that touches a SPECIFIC datasource's
insight computes `get_allowed_datasources(current_user)` (the same
feat:{name}:read-derived set app/modules/datasources/router.py's
list_datasources passes to the service layer) and threads it into
app/modules/insights/service.py, which raises PermissionError if the
insight's datasource isn't in it. This is the same fine-grained check
app/modules/chat/socket_handlers.py applies to live chat queries via
get_allowed_tables — an insight is a saved snapshot of exactly that kind of
query, so it inherits the same access boundary.

"Save as Insight" generates a whole-conversation PDF report — see
app/db/models/insight.py's module docstring.

Auth: plain `Depends(get_current_user)` (personal data, same as chat), plus
the same feat:{datasource_name}:read ABAC check the previous per-query
design used — a report about a datasource you no longer have access to
shouldn't be generatable/re-viewable, same reasoning as before.
"""

from __future__ import annotations

from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.guards import get_allowed_datasources
from app.core.security import get_current_user
from app.db.session import get_db
from app.modules.insights import service
from app.modules.insights.schemas import (
    InsightDetail,
    InsightDownloadResponse,
    InsightGenerateRequest,
    InsightListResponse,
)

CurrentUser = Annotated[dict, Depends(get_current_user)]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()


@router.post(
    "",
    response_model=InsightDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a PDF report summarising an entire chat conversation",
)
@router.post("/", response_model=InsightDetail, status_code=status.HTTP_201_CREATED, include_in_schema=False)
async def generate_report(
    payload:      InsightGenerateRequest,
    current_user: CurrentUser,
    db:           DB,
) -> InsightDetail:
    try:
        result = await service.generate_report(
            payload=payload,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_datasources=get_allowed_datasources(current_user),
        )
        await db.commit()
        return InsightDetail(**result)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to generate report: {exc}",
        )


@router.get(
    "",
    response_model=InsightListResponse,
    summary="List the current user's saved report insights",
)
@router.get("/", response_model=InsightListResponse, include_in_schema=False)
async def list_insights(
    current_user: CurrentUser,
    db:           DB,
    limit:        int = Query(20, ge=1, le=100),
    offset:       int = Query(0, ge=0),
) -> InsightListResponse:
    result = await service.list_insights(
        tenant_id=current_user["tenant_id"], user_id=current_user["id"],
        limit=limit, offset=offset, db=db,
    )
    return InsightListResponse(**result)


@router.get(
    "/{insight_id}",
    response_model=InsightDetail,
    summary="Get one report insight, including a fresh pre-signed PDF download URL",
)
async def get_insight(
    insight_id:   str,
    current_user: CurrentUser,
    db:           DB,
) -> InsightDetail:
    try:
        result = await service.get_insight(insight_id, current_user["tenant_id"], current_user["id"], db)
        return InsightDetail(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach object storage: {exc}",
        )


@router.get(
    "/{insight_id}/download",
    response_model=InsightDownloadResponse,
    summary="Get a short-lived, pre-signed download URL for the insight's PDF",
)
async def get_download_url(
    insight_id:   str,
    current_user: CurrentUser,
    db:           DB,
) -> InsightDownloadResponse:
    try:
        url = await service.get_download_url(
            insight_id, current_user["tenant_id"], db,
            allowed_datasources=get_allowed_datasources(current_user),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach object storage: {exc}",
        )
    return InsightDownloadResponse(
        download_url=url,
        expires_in_seconds=settings.minio_presigned_url_expiry_seconds,
    )


@router.delete(
    "/{insight_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,   # 204 responses must not have a response body/model
    summary="Delete a saved report insight (and its PDF)",
)
async def delete_insight(
    insight_id:   str,
    current_user: CurrentUser,
    db:           DB,
) -> Response:
    try:
        deleted = await service.delete_insight(insight_id, current_user["tenant_id"], current_user["id"], db)
        await db.commit()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Insight not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
