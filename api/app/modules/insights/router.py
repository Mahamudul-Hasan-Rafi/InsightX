"""
app/modules/insights/router.py

M4 — Create Insight, extended by M5 (History & Versioning) and M6 (Export,
Share & Embed). Mounted at /api/v1/insights in app/main.py.

Auth pattern: base auth is plain `Depends(get_current_user)` (mirrors
app/modules/chat/router.py) rather than annotations/datasources'
`Depends(require_role(...))` — insights are a personal, per-user artifact
(like chat conversations), not a datasource-administration action, and there
is no `api:insight:*` client role defined anywhere in this codebase's Keycloak
configuration. Gating behind a role that doesn't exist in the realm would
lock out every non-admin user.

On top of that base auth, every endpoint that touches a specific datasource's
insight computes `get_allowed_datasources(current_user)` (the same
feat:{name}:read-derived set list_datasources passes to the service layer)
and threads it into the service, which raises PermissionError if the
insight's datasource isn't in the caller's allowed set.

"Save as Insight" generates a whole-conversation PDF report. Report
VERSIONING is under M5: `POST /{id}/versions` regenerates the PDF from the
current conversation state and appends a new version;
`POST /{id}/versions/{n}/restore` copies an older version back onto head;
`PATCH /{id}` renames without bumping the version.
"""

from __future__ import annotations

from typing import Annotated, Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
# Report synthesis calls the LLM — keep a provider error readable.
from app.core.error_messages import user_facing_error
from app.core.guards import get_allowed_datasources
from app.core.security import get_current_user
from app.db.session import get_db
from app.modules.insights import export_service, service, share_service, versioning_service
from app.modules.notifications.activity_service import record_request_activity
from app.modules.insights.schemas import (
    InsightAuditListResponse,
    InsightDetail,
    InsightDownloadResponse,
    InsightGenerateRequest,
    InsightListResponse,
    InsightRenameRequest,
    InsightVersionListResponse,
    NewVersionRequest,
    ShareCreateRequest,
    ShareListResponse,
    ShareResponse,
)

CurrentUser = Annotated[dict, Depends(get_current_user)]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()


def _actor_name(current_user: dict) -> str | None:
    """
    Human-readable name for version/audit attribution.

    Falls back name → username → email so the timeline shows something usable
    regardless of which claims the realm's token actually carries. Returns
    None rather than "" so the column stays honestly NULL when nothing is
    available.
    """
    return (
        current_user.get("name")
        or current_user.get("username")
        or current_user.get("email")
        or None
    )


def _content_disposition(filename: str) -> dict[str, str]:
    """
    Attachment header for the export endpoint.

    filename* (RFC 5987) alongside plain filename= so a title containing
    non-ASCII survives — build_filename() already strips characters that would
    break header parsing, but a UTF-8 title keeps its accents this way.
    """
    ascii_name = filename.encode("ascii", errors="replace").decode("ascii")
    return {
        "Content-Disposition":
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    }


# ═════════════════════════════════════════════════════════════════════════
# M4 — create / list / read / rename / delete
# ═════════════════════════════════════════════════════════════════════════

@router.post(
    "",
    response_model=InsightDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Save a new report — generates a PDF summarising an entire chat conversation",
)
@router.post("/", response_model=InsightDetail, status_code=status.HTTP_201_CREATED, include_in_schema=False)
async def generate_report(
    payload:          InsightGenerateRequest,
    current_user:     CurrentUser,
    db:               DB,
    background_tasks: BackgroundTasks,
    request:          Request,
) -> InsightDetail:
    """
    Creates a NEW report (version 1). For adding another version to an
    existing report, use POST /{insight_id}/versions instead.
    """
    try:
        result = await service.generate_report(
            payload=payload,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_datasources=get_allowed_datasources(current_user),
            actor_name=_actor_name(current_user),
        )
        await db.commit()

        # M7 Story 116900 — cross-module activity trail. Separate from the
        # per-insight audit row record_initial_version() already wrote: that
        # one answers "what happened to THIS insight", this one answers "what
        # did THIS user do". See app/db/models/activity_log.py.
        record_request_activity(
            background_tasks,
            current_user=current_user,
            request=request,
            action="insight_created",
            resource_type="insight",
            resource_id=result.get("id"),
            details={"title": result.get("title")},
        )

        return InsightDetail(**result)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to generate report: {user_facing_error(exc)}",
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
    conversation_id: Optional[str] = Query(
        None,
        description="Restrict to insights whose CURRENT head version was produced by this conversation.",
    ),
) -> InsightListResponse:
    try:
        result = await service.list_insights(
            tenant_id=current_user["tenant_id"], user_id=current_user["id"],
            limit=limit, offset=offset, conversation_id=conversation_id, db=db,
        )
        return InsightListResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not list insights: {exc}",
        )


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


@router.patch(
    "/{insight_id}",
    response_model=InsightDetail,
    summary="M5 — Rename a report (does not bump the version)",
)
async def rename_insight(
    insight_id:   str,
    payload:      InsightRenameRequest,
    current_user: CurrentUser,
    db:           DB,
) -> InsightDetail:
    """
    Currently only supports renaming. Records an 'update' audit entry so the
    trail still shows the change, but does NOT bump `current_version` — the
    PDF content is unchanged. To save a fresh PDF from the current conversation
    state, use POST /{insight_id}/versions instead.
    """
    try:
        result = await service.rename_insight(
            insight_id=insight_id, new_title=payload.title,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db, actor_name=_actor_name(current_user),
        )
        await db.commit()
        return InsightDetail(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to rename insight: {exc}",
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
            insight_id, current_user["tenant_id"], current_user["id"], db,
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
    summary="Delete a saved report insight (and every version's PDF)",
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
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to delete insight: {exc}",
        )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Insight not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ═════════════════════════════════════════════════════════════════════════
# M5 — Insight History & Versioning (Feature 107129)
# ═════════════════════════════════════════════════════════════════════════

@router.post(
    "/{insight_id}/versions",
    response_model=InsightDetail,
    status_code=status.HTTP_201_CREATED,
    summary="M5 — Save the current conversation as a new version of an existing report",
)
async def create_new_version(
    insight_id:   str,
    payload:      NewVersionRequest,
    current_user: CurrentUser,
    db:           DB,
) -> InsightDetail:
    """
    Regenerates the report PDF from the given conversation and appends it as
    the new head version. The title is kept from the parent insight — that is
    what makes this an update to the same file rather than a new report.

    The given conversation must be the SAME conversation that produced the
    report's current version, or the service raises `PermissionError` (403) —
    a report can only ever be versioned by the chat it belongs to, never by an
    unrelated conversation even on the same datasource.
    """
    try:
        result = await versioning_service.create_new_version(
            insight_id=insight_id,
            conversation_id=payload.conversation_id,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_datasources=get_allowed_datasources(current_user),
            actor_id=current_user["id"],
            actor_name=_actor_name(current_user),
        )
        await db.commit()
        return InsightDetail(**result)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        message = str(exc)
        code = (
            status.HTTP_409_CONFLICT if message == versioning_service.VERSION_CONFLICT_MESSAGE
            else status.HTTP_404_NOT_FOUND if "not found" in message.lower()
            else status.HTTP_422_UNPROCESSABLE_ENTITY
        )
        raise HTTPException(status_code=code, detail=message)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to save new version: {user_facing_error(exc)}",
        )


@router.get(
    "/{insight_id}/versions",
    response_model=InsightVersionListResponse,
    summary="M5 — List a report's version history, newest first",
)
async def list_versions(
    insight_id:   str,
    current_user: CurrentUser,
    db:           DB,
    limit:        int = Query(20, ge=1, le=100),
    offset:       int = Query(0, ge=0),
) -> InsightVersionListResponse:
    """
    Defaults to 20 per page, matching Story 115256's "Timeline paginates at 20
    versions per page". Each entry carries a fresh per-version pre-signed PDF
    URL so the timeline can offer per-version downloads without follow-up
    fetches.
    """
    try:
        result = await versioning_service.list_versions(
            insight_id=insight_id,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            limit=limit, offset=offset, db=db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not list versions: {exc}",
        )
    return InsightVersionListResponse(**result)


@router.get(
    "/{insight_id}/versions/{version_number}/download",
    response_model=InsightDownloadResponse,
    summary="M5 — Get a pre-signed download URL for ONE specific version's PDF",
)
async def get_version_download(
    insight_id:     str,
    version_number: int,
    current_user:   CurrentUser,
    db:             DB,
) -> InsightDownloadResponse:
    try:
        url, _filename = await versioning_service.get_version_download_url(
            insight_id=insight_id, version_number=version_number,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"], db=db,
        )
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


@router.post(
    "/{insight_id}/versions/{version_number}/restore",
    response_model=InsightDetail,
    summary="M5 — Restore a report to a previous version (appends a new head; non-destructive)",
)
async def restore_version(
    insight_id:     str,
    version_number: int,
    current_user:   CurrentUser,
    db:             DB,
) -> InsightDetail:
    try:
        result = await versioning_service.restore_version(
            insight_id=insight_id,
            version_number=version_number,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_datasources=get_allowed_datasources(current_user),
            actor_id=current_user["id"],
            actor_name=_actor_name(current_user),
        )
        await db.commit()
        return InsightDetail(**result)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        message = str(exc)
        code = (
            status.HTTP_409_CONFLICT if message == versioning_service.VERSION_CONFLICT_MESSAGE
            else status.HTTP_404_NOT_FOUND
        )
        raise HTTPException(status_code=code, detail=message)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to restore version: {exc}",
        )


@router.get(
    "/{insight_id}/audit-log",
    response_model=InsightAuditListResponse,
    summary="M5 — Full audit trail (create/update/new_version/restore/share/export/delete)",
)
async def get_audit_log(
    insight_id:   str,
    current_user: CurrentUser,
    db:           DB,
    limit:        int = Query(50, ge=1, le=200),
    offset:       int = Query(0, ge=0),
) -> InsightAuditListResponse:
    try:
        result = await versioning_service.list_audit_log(
            insight_id=insight_id,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            limit=limit, offset=offset, db=db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not load audit log: {exc}",
        )
    return InsightAuditListResponse(**result)


# ═════════════════════════════════════════════════════════════════════════
# M6 — Export Insight (Feature 107130)
# ═════════════════════════════════════════════════════════════════════════

@router.get(
    "/{insight_id}/export",
    response_class=Response,
    summary="M6 — Export the head version as PDF with the Story 115258 filename pattern",
)
async def export_insight(
    insight_id:       str,
    current_user:     CurrentUser,
    db:               DB,
    background_tasks: BackgroundTasks,
    request:          Request,
    format:           str = Query("pdf", description="Only 'pdf' is supported — reports have no other exportable form"),
):
    """
    Returns the report's head-version PDF with a per-request
    Content-Disposition filename matching Story 115258
    (`{title}_pdf_{date}.pdf`).

    Only `format=pdf` is accepted — see export_service's module docstring for
    why the other four formats the story listed don't fit a report. Any other
    value returns 400 with an actionable message rather than a stale error.
    """
    if format != "pdf":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unsupported export format: {format!r}. A report can only be "
                f"exported as PDF."
            ),
        )

    try:
        insight, _ds_name = await service._get_owned_insight(
            insight_id, current_user["tenant_id"], current_user["id"], db,
        )
        result = await export_service.export_pdf(insight=insight)

        # Best-effort audit. Deliberately not fatal: failing an export that
        # already produced valid bytes, purely because the log write didn't
        # land, would be a worse outcome than a gap in the trail.
        try:
            await versioning_service.record_audit(
                insight=insight, action="export",
                actor_id=current_user["id"],
                actor_name=_actor_name(current_user),
                db=db, details={"format": "pdf"},
            )
            await db.commit()
        except Exception:
            await db.rollback()

        # M7 Story 116900 — also feeds the suspicious-activity export-burst
        # rule, so it must fire for EVERY successful export, including ones
        # whose per-insight audit row above failed to land.
        record_request_activity(
            background_tasks,
            current_user=current_user,
            request=request,
            action="export_downloaded",
            resource_type="insight",
            resource_id=insight_id,
            details={"format": "pdf", "title": insight.title},
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Export failed: {exc}",
        )

    return Response(
        content=result.body,
        media_type=result.media_type,
        headers=_content_disposition(result.filename),
    )


@router.post(
    "/{insight_id}/share",
    response_model=ShareResponse,
    status_code=status.HTTP_201_CREATED,
    summary="M6 — Create a shareable link (public or private) for a report",
)
async def create_share(
    insight_id:       str,
    payload:          ShareCreateRequest,
    current_user:     CurrentUser,
    db:               DB,
    background_tasks: BackgroundTasks,
    request:          Request,
) -> ShareResponse:
    """
    A `public` link resolves for anyone holding the URL, with no InsightX
    session. A `private` link additionally requires the viewer's authenticated
    email to appear in `allowed_emails`. Both honour `expires_at`, and either
    can be killed instantly with DELETE .../share/{token}.
    """
    try:
        result = await share_service.create_share(
            insight_id=insight_id,
            payload=payload,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_datasources=get_allowed_datasources(current_user),
            actor_name=_actor_name(current_user),
        )
        await db.commit()

        # M7 Story 116900 — cross-module activity trail.
        record_request_activity(
            background_tasks,
            current_user=current_user,
            request=request,
            action="insight_shared",
            resource_type="insight",
            resource_id=insight_id,
            details={"visibility": result.get("visibility")},
        )

        return ShareResponse(**result)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        code = (
            status.HTTP_404_NOT_FOUND if "not found" in str(exc).lower()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to create share: {exc}",
        )


@router.get(
    "/{insight_id}/shares",
    response_model=ShareListResponse,
    summary="M6 — List every share link for a report, including revoked and expired ones",
)
async def list_shares(
    insight_id:   str,
    current_user: CurrentUser,
    db:           DB,
) -> ShareListResponse:
    try:
        result = await share_service.list_shares(
            insight_id=insight_id,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not list shares: {exc}",
        )
    return ShareListResponse(**result)


@router.delete(
    "/{insight_id}/share/{token}",
    response_model=ShareResponse,
    summary="M6 — Revoke a share link immediately (soft revoke — the row is kept for the audit trail)",
)
async def revoke_share(
    insight_id:   str,
    token:        str,
    current_user: CurrentUser,
    db:           DB,
) -> ShareResponse:
    """
    Returns the updated share rather than 204, so the frontend can show the
    revoked state without a follow-up fetch. Revoking an already-revoked link
    is a no-op, not an error.
    """
    try:
        result = await share_service.revoke_share(
            insight_id=insight_id,
            token=token,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            actor_name=_actor_name(current_user),
        )
        await db.commit()
        return ShareResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to revoke share: {exc}",
        )
