"""
app/modules/artifacts/router.py

Backs the "Shared files" sidebar drawer. Mounted at /api/v1/artifacts in
app/main.py. Auth pattern mirrors app/modules/insights/router.py and
app/modules/chat/router.py — plain `Depends(get_current_user)`, since
artifacts are a personal, per-user listing (see the module docstring on
app/db/models/artifact.py: "shared" describes the UI panel, not that
artifacts are visible across different users).
"""
from __future__ import annotations

from typing import Annotated, Optional
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import get_current_user
from app.db.session import get_db
from app.modules.artifacts import service
from app.modules.artifacts.schemas import (
    ArtifactDownloadResponse,
    ArtifactListResponse,
    ArtifactSummary,
)

CurrentUser = Annotated[dict, Depends(get_current_user)]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()


@router.get(
    "/",
    response_model=ArtifactListResponse,
    summary="List the current user's shared chat artifacts (CSV exports, chart specs)",
)
async def list_artifacts(
    current_user: CurrentUser,
    db:           DB,
    limit:        int = Query(30, ge=1, le=100),
    offset:       int = Query(0, ge=0),
) -> ArtifactListResponse:
    result = await service.list_artifacts(
        tenant_id=current_user["tenant_id"],
        user_id=current_user["id"],
        limit=limit,
        offset=offset,
        db=db,
    )
    return ArtifactListResponse(**result)


@router.post(
    "/chart-image",
    response_model=ArtifactSummary,
    summary="Archive a client-rendered chart PNG (vega-lite) as a Shared files artifact",
    description=(
        "The frontend renders each turn's visualization to a PNG with "
        "vega-lite (see web/lib/utils/chart-image.utils.ts) and uploads the "
        "resulting image here right after the chat turn completes — this "
        "endpoint never renders anything itself, it only stores bytes the "
        "caller already produced."
    ),
)
async def upload_chart_image(
    current_user:    CurrentUser,
    db:               DB,
    file:             UploadFile = File(..., description="Rendered chart PNG"),
    title:            str        = Form(...),
    conversation_id:  Optional[str] = Form(None),
    message_id:       Optional[str] = Form(None),
) -> ArtifactSummary:
    if file.content_type not in ("image/png", "image/jpeg", "application/octet-stream"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported content type '{file.content_type}' — expected an image.",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty file")

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the {settings.max_upload_size_mb} MB limit",
        )

    try:
        result = await service.save_chart_image_artifact(
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            conversation_id=conversation_id,
            message_id=message_id,
            title=title,
            data=data,
            db=db,
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not store chart image: {exc}",
        )
    return ArtifactSummary(**result)


@router.get(
    "/{artifact_id}/download",
    response_model=ArtifactDownloadResponse,
    summary="Get a short-lived, pre-signed download URL for one artifact",
)
async def get_download_url(
    artifact_id:  str,
    current_user: CurrentUser,
    db:           DB,
) -> ArtifactDownloadResponse:
    try:
        url = await service.get_download_url(
            artifact_id, current_user["tenant_id"], current_user["id"], db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach object storage: {exc}",
        )
    return ArtifactDownloadResponse(
        download_url=url,
        expires_in_seconds=settings.minio_presigned_url_expiry_seconds,
    )


@router.delete(
    "/{artifact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,   # Newer FastAPI asserts 204 must not have a response
    summary="Delete one shared artifact",
)
async def delete_artifact(
    artifact_id:  str,
    current_user: CurrentUser,
    db:           DB,
) -> Response:
    try:
        await service.delete_artifact(
            artifact_id, current_user["tenant_id"], current_user["id"], db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return Response(status_code=status.HTTP_204_NO_CONTENT)