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
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import get_current_user
from app.db.session import get_db
from app.modules.artifacts import service
from app.modules.artifacts.schemas import (
    ArtifactDownloadResponse,
    ArtifactListResponse,
    ArtifactSummary,
    CsvArtifactCreate,
)

CurrentUser = Annotated[dict, Depends(get_current_user)]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()

# Chart images are rendered client-side (see web/lib/utils/chart-image.utils.ts)
# and uploaded directly rather than server-generated — unlike CSV/chart-spec
# archiving, this is a real, arbitrary-sized file from the browser, so it
# gets a size cap. Reuses the same MAX_UPLOAD_SIZE_MB setting M1's
# cert/wallet/keytab uploads already use (app/modules/datasources/router.py),
# for one consistent upload-size policy across the app rather than a second,
# separate limit just for this endpoint.
_MAX_CHART_IMAGE_BYTES = settings.max_upload_size_mb * 1024 * 1024


@router.get(
    "/",
    response_model=ArtifactListResponse,
    summary="List the current user's shared chat artifacts (CSV exports, chart specs)",
)
async def list_artifacts(
    current_user:    CurrentUser,
    db:              DB,
    limit:           int = Query(30, ge=1, le=100),
    offset:          int = Query(0, ge=0),
    conversation_id: Optional[str] = Query(
        None,
        description=(
            "Filter to artifacts created inside this specific conversation. "
            "When omitted, returns every artifact the caller owns across all "
            "conversations. Used by the Insight page's Shared Files drawer "
            "to scope the listing to the currently open chat."
        ),
    ),
) -> ArtifactListResponse:
    result = await service.list_artifacts(
        tenant_id=current_user["tenant_id"],
        user_id=current_user["id"],
        limit=limit,
        offset=offset,
        db=db,
        conversation_id=conversation_id,
    )
    return ArtifactListResponse(**result)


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


@router.post(
    "/chart-image",
    response_model=ArtifactSummary,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a client-rendered chart image (PNG) as a shared artifact",
)
async def upload_chart_image(
    current_user:    CurrentUser,
    db:              DB,
    file:            UploadFile = File(...),
    title:           str = Form(...),
    message_id:      str = Form(...),
    conversation_id: Optional[str] = Form(None),
) -> ArtifactSummary:
    """
    Called from web/app/insight/page.tsx's DownloadOrSharePopup right after
    a chat turn's chart renders and the user chooses "Save to Shared
    files" — the browser rasterizes the chart to a PNG (there's no
    server-side chart-rendering pipeline here) and posts the bytes
    directly. A failure here IS surfaced to the caller as an HTTP error —
    this is a direct action the user is actively waiting on, not a
    fire-and-forget side effect.
    """
    if file.content_type not in ("image/png", "image/jpeg", "image/webp"):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported image type: {file.content_type!r}. Expected PNG, JPEG, or WEBP.",
        )

    data = await file.read()
    if len(data) > _MAX_CHART_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Chart image exceeds the {settings.max_upload_size_mb}MB upload limit.",
        )
    if not data:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Empty file upload.")

    try:
        result = await service.save_chart_image_artifact(
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            conversation_id=conversation_id,
            message_id=message_id,
            title=title,
            data=data,
            mime_type=file.content_type,
            db=db,
        )
        await db.commit()
        return ArtifactSummary(**result)
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to store chart image: {exc}",
        )


@router.post(
    "/csv",
    response_model=ArtifactSummary,
    status_code=status.HTTP_201_CREATED,
    summary="Save a result table to Shared files as a CSV",
)
async def upload_csv(
    payload:      CsvArtifactCreate,
    current_user: CurrentUser,
    db:           DB,
) -> ArtifactSummary:
    """
    Called when someone presses the download button on a result table and
    chooses "Save to Shared files" instead of a plain local download (see
    web/app/insight/page.tsx's DownloadOrSharePopup). The frontend sends
    the raw columns/rows it already has on screen; the backend builds the
    CSV bytes (reusing the same _rows_to_csv_bytes() the old auto-archiving
    path used) rather than the browser building and uploading a file.
    """
    if not payload.columns or not payload.rows:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="No data to save.")
    try:
        result = await service.save_csv_artifact(
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            conversation_id=payload.conversation_id,
            message_id=payload.message_id,
            title=payload.title,
            columns=payload.columns,
            rows=payload.rows,
            db=db,
        )
        await db.commit()
        return ArtifactSummary(**result)
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to save CSV: {exc}",
        )
