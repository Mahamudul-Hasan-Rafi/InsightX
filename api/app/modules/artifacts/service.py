"""
app/modules/artifacts/service.py

Backs the "Shared files" sidebar drawer — a per-user index of every
downloadable thing a chat turn has produced (CSV exports of query results,
the JSON chart spec behind any visualization, and a client-rendered PNG of
the chart), stored in MinIO and indexed in the `chat_artifacts` table
(app/db/models/artifact.py).

Two artifacts are created AUTOMATICALLY, best-effort, at the end of every
successful chat turn — see app/modules/chat/service.py's
`run_message_pipeline()`, which calls `create_artifacts_for_message()`
below after it commits the assistant's ChatMessage:
  - a CSV export of the result rows, if the query returned any rows
  - a JSON snapshot of the chart spec, if the turn produced a visualization

A third type, 'chart_image', is created on a SEPARATE, explicit path — the
frontend renders the chart to a PNG client-side (there's no server-side
rendering pipeline for this) and uploads it directly via
`POST /api/v1/artifacts/chart-image` — see `save_chart_image_artifact()`
below and app/modules/artifacts/router.py.

Nothing here ever blocks or fails a chat turn — artifact creation runs
AFTER the chat message is already committed, and any failure (MinIO down,
etc.) is logged and swallowed rather than surfaced to the user, since the
chat answer itself already succeeded independently of whether its artifact
got archived.
"""
from __future__ import annotations

import csv
import io
import json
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


async def create_artifacts_for_message(
    *,
    tenant_id:       str,
    user_id:         str,
    conversation_id: str,
    message_id:      str,
    title:           str,
    columns:         Optional[list[str]],
    rows:            Optional[list[list[Any]]],
    visualization:   Optional[dict],
    db:              AsyncSession,
) -> None:
    """
    Best-effort: creates a CSV artifact (if there are rows) and a chart-spec
    artifact (if there's a visualization) for one finished chat turn. Called
    from app/modules/chat/service.py's run_message_pipeline() AFTER the
    assistant ChatMessage is already committed — any failure here is logged
    and swallowed, never raised, so a MinIO outage cannot break chat itself.

    Each artifact type is saved in its own try/except with an explicit
    rollback on failure. This is important because both saves share the same
    SQLAlchemy session (passed in from the caller): if the CSV INSERT fails
    (e.g. 'permission denied for table chat_artifacts'), SQLAlchemy marks the
    session as PendingRollbackError. Without a rollback between the two saves,
    the chart-spec attempt immediately fails with that secondary error rather
    than the real one, and the exception propagates in a confusing way. An
    explicit rollback resets the session state so each artifact gets a clean
    attempt.
    """
    safe_title = (title or "Query result").strip()[:200] or "Query result"

    if columns and rows:
        try:
            csv_bytes = _rows_to_csv_bytes(columns, rows)
            await _save_artifact(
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
        except Exception:
            logger.exception(
                "Failed to archive CSV artifact for message %s (non-fatal).", message_id,
            )
            # Rollback so the session is clean for the chart-spec attempt below.
            try:
                await db.rollback()
            except Exception:
                pass

    if visualization:
        try:
            viz_bytes = json.dumps(visualization, default=str, indent=2).encode("utf-8")
            viz_title = visualization.get("title") or safe_title
            await _save_artifact(
                tenant_id=tenant_id, user_id=user_id,
                conversation_id=conversation_id, message_id=message_id,
                artifact_type="chart_spec",
                title=viz_title,
                filename=f"{_slugify(viz_title)}.json",
                data=viz_bytes,
                mime_type="application/json",
                ext="json",
                db=db,
            )
        except Exception:
            logger.exception(
                "Failed to archive chart-spec artifact for message %s (non-fatal).", message_id,
            )
            try:
                await db.rollback()
            except Exception:
                pass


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


def _slugify(text: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return (slug or "artifact")[:80]


async def list_artifacts(tenant_id: str, user_id: str, limit: int, offset: int, db: AsyncSession) -> dict:
    total = (
        await db.execute(
            select(func.count()).select_from(
                select(ChatArtifact.id)
                .where(ChatArtifact.tenant_id == tenant_id, ChatArtifact.user_id == user_id)
                .subquery()
            )
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(ChatArtifact)
            .where(ChatArtifact.tenant_id == tenant_id, ChatArtifact.user_id == user_id)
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
