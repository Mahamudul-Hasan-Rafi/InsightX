"""
app/modules/artifacts/service.py

Backs the "Shared files" sidebar drawer — a per-user index of every
downloadable thing a chat turn has produced (CSV exports of a result table,
the JSON chart spec behind a visualization, and client-rendered PNGs of
charts), stored in MinIO and indexed in the `chat_artifacts` table
(app/db/models/artifact.py).

Every artifact here is EXPLICIT and user-initiated — pressing the small
download button on a table or chart and choosing "Save to Shared files"
(see web/app/insight/page.tsx's DownloadOrSharePopup). Nothing is archived
automatically anymore: an earlier version of this module auto-saved a CSV
+ chart-spec after every successful chat turn, which was removed on
request (every save is now a deliberate action, not a background side
effect the user didn't ask for).

  - save_csv_artifact()         — 'csv',        POST /api/v1/artifacts/csv
  - save_chart_image_artifact() — 'chart_image', POST /api/v1/artifacts/chart-image

Unlike the old best-effort auto-archiving, failures here ARE surfaced to
the caller (as an HTTP error) rather than logged and swallowed — these are
direct actions the user is actively waiting on, not a side effect of an
already-successful chat turn.
"""
from __future__ import annotations

import csv
import io
import logging
import uuid
from typing import Any, Optional

from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.object_storage import delete_object, presigned_download_url, upload_bytes
from app.db.models.artifact import ChatArtifact

logger = logging.getLogger(__name__)


def _parse_uuid(value: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


def _object_key(tenant_id: str, user_id: str, conversation_id: Optional[str], artifact_id: uuid.UUID, ext: str) -> str:
    # Hierarchical key: partitions naturally by tenant/user/conversation for
    # anyone browsing the bucket directly with an S3 client, and guarantees
    # uniqueness via the artifact's own UUID regardless of naming collisions
    # in `title`.
    conv_part = conversation_id or "adhoc"
    return f"{tenant_id}/{user_id}/{conv_part}/{artifact_id}.{ext}"


def _rows_to_csv_bytes(columns: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(["" if cell is None else cell for cell in row])
    return buf.getvalue().encode("utf-8")


async def _save_artifact(
    *,
    tenant_id: str,
    user_id: str,
    conversation_id: Optional[str],
    message_id: Optional[str],
    artifact_type: str,
    title: str,
    filename: str,
    data: bytes,
    mime_type: str,
    ext: str,
    db: AsyncSession,
) -> dict:
    artifact_id = uuid.uuid4()
    object_key = _object_key(tenant_id, user_id, conversation_id, artifact_id, ext=ext)

    await upload_bytes(object_key, data, content_type=mime_type)

    row = ChatArtifact(
        id=artifact_id,
        tenant_id=tenant_id,
        user_id=user_id,
        conversation_id=_parse_uuid(conversation_id) if conversation_id else None,
        message_id=_parse_uuid(message_id) if message_id else None,
        artifact_type=artifact_type,
        title=title[:255],
        filename=filename[:255],
        object_key=object_key,
        mime_type=mime_type,
        size_bytes=len(data),
    )
    db.add(row)
    await db.flush()
    return _to_summary_dict(row)


async def save_csv_artifact(
    *,
    tenant_id:       str,
    user_id:         str,
    conversation_id: Optional[str],
    message_id:      str,
    title:           str,
    columns:         list[str],
    rows:            list[list[Any]],
    db:              AsyncSession,
) -> dict:
    """
    Explicit, user-initiated CSV save — called from
    POST /api/v1/artifacts/csv when someone presses the download button on
    a result table and chooses "Save to Shared files" rather than a plain
    local download. A failure here IS surfaced to the caller as an HTTP
    error, unlike the old best-effort auto-archiving this replaced.
    """
    safe_title = (title or "Query result").strip()[:200] or "Query result"
    csv_bytes = _rows_to_csv_bytes(columns, rows)
    return await _save_artifact(
        tenant_id=tenant_id, user_id=user_id,
        conversation_id=conversation_id, message_id=message_id,
        artifact_type="csv",
        title=safe_title,
        filename=f"{_slugify(safe_title)}.csv",
        data=csv_bytes,
        mime_type="text/csv",
        ext="csv",
        db=db,
    )


async def save_chart_image_artifact(
    *,
    tenant_id:       str,
    user_id:         str,
    conversation_id: Optional[str],
    message_id:      str,
    title:           str,
    data:            bytes,
    mime_type:       str = "image/png",
    db:              AsyncSession,
) -> dict:
    """
    Stores a chart image the FRONTEND already rendered client-side (there's
    no server-side chart rendering pipeline in this codebase) — called
    directly from app/modules/artifacts/router.py's
    POST /api/v1/artifacts/chart-image, not from the automatic
    create_artifacts_for_message() path above. Unlike that path, a failure
    here IS surfaced to the caller (as an HTTP error, by the router) rather
    than swallowed — this is a direct, user-initiated upload, not a
    best-effort side effect of an already-successful chat turn.
    """
    safe_title = (title or "Chart").strip()[:200] or "Chart"
    return await _save_artifact(
        tenant_id=tenant_id, user_id=user_id,
        conversation_id=conversation_id, message_id=message_id,
        artifact_type="chart_image",
        title=safe_title,
        filename=f"{_slugify(safe_title)}.png",
        data=data,
        mime_type=mime_type,
        ext="png",
        db=db,
    )


async def save_report_artifact(
    *,
    tenant_id:       str,
    user_id:         str,
    conversation_id: Optional[str],
    message_id:      Optional[str],
    artifact_type:   str,
    title:           str,
    filename:        str,
    data:            bytes,
    mime_type:       str,
    ext:             str,
    db:              AsyncSession,
) -> dict:
    """
    Public entry point for report-export artifacts ('pdf_report' /
    'excel_export') generated by the NL-query agent's export tool loop (see
    app/modules/nl_query/agent/nodes/export_tool_node.py) — a thin wrapper
    over the SAME object-key/MinIO-upload/chat_artifacts-row logic every
    other artifact type already uses. Called from app/modules/chat/service.py
    AFTER the chat turn's own commit, in its own isolated session — same
    best-effort pattern as create_artifacts_for_message() above.
    """
    return await _save_artifact(
        tenant_id=tenant_id, user_id=user_id,
        conversation_id=conversation_id, message_id=message_id,
        artifact_type=artifact_type, title=title, filename=filename,
        data=data, mime_type=mime_type, ext=ext, db=db,
    )


def _slugify(text: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return (slug or "artifact")[:80]


async def list_artifacts(
    tenant_id:       str,
    user_id:         str,
    limit:           int,
    offset:          int,
    db:              AsyncSession,
    conversation_id: Optional[str] = None,
) -> dict:
    """
    List the caller's shared artifacts.

    conversation_id (optional): when provided, restrict to artifacts
    created inside that specific chat conversation. This lets the
    "Shared files" drawer show a per-chat view instead of one global
    listing — matches the reviewer expectation that opening the drawer
    while chat A is active shouldn't show files that belong to chat B.

    An invalid UUID silently degrades to "no filter" rather than
    erroring — the drawer is a soft UX affordance, not a security
    boundary (tenant_id + user_id remain the actual ownership gate).
    """
    where_clauses = [
        ChatArtifact.tenant_id == tenant_id,
        ChatArtifact.user_id   == user_id,
    ]
    if conversation_id:
        try:
            conv_uuid = _parse_uuid(conversation_id, "conversation_id")
            where_clauses.append(ChatArtifact.conversation_id == conv_uuid)
        except ValueError:
            # Malformed conversation_id — ignore rather than 400; the
            # listing is UI convenience, and returning an empty (or
            # unfiltered) list is preferable to breaking the sidebar.
            pass

    total = (
        await db.execute(
            select(func.count()).select_from(
                select(ChatArtifact.id).where(*where_clauses).subquery()
            )
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(ChatArtifact)
            .where(*where_clauses)
            .order_by(ChatArtifact.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()

    return {
        "items":  [_to_summary_dict(r) for r in rows],
        "total":  int(total),
        "limit":  limit,
        "offset": offset,
    }


async def get_download_url(artifact_id: str, tenant_id: str, user_id: str, db: AsyncSession) -> str:
    row = await _get_owned_artifact(artifact_id, tenant_id, user_id, db)
    return await presigned_download_url(row.object_key)


async def delete_artifact(artifact_id: str, tenant_id: str, user_id: str, db: AsyncSession) -> None:
    row = await _get_owned_artifact(artifact_id, tenant_id, user_id, db)
    await delete_object(row.object_key)
    await db.execute(sa_delete(ChatArtifact).where(ChatArtifact.id == row.id))


async def _get_owned_artifact(artifact_id: str, tenant_id: str, user_id: str, db: AsyncSession) -> ChatArtifact:
    art_uuid = _parse_uuid(artifact_id, "artifact_id")
    row = (
        await db.execute(
            select(ChatArtifact).where(
                ChatArtifact.id == art_uuid,
                ChatArtifact.tenant_id == tenant_id,
                ChatArtifact.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise ValueError(f"Artifact {artifact_id!r} not found")
    return row


def _to_summary_dict(row: ChatArtifact) -> dict:
    return {
        "id":               str(row.id),
        "artifact_type":    row.artifact_type,
        "title":            row.title,
        "filename":         row.filename,
        "mime_type":        row.mime_type,
        "size_bytes":       row.size_bytes,
        "conversation_id":  str(row.conversation_id) if row.conversation_id else None,
        "created_at":       row.created_at.isoformat(),
    }
