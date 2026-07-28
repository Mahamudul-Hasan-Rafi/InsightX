"""
app/modules/insights/service.py

M4 — Create Insight: saves an entire chat conversation as a named,
server-generated PDF report (app/modules/insights/pdf_generator.py),
stored in MinIO and indexed in the `insights` table
(app/db/models/insight.py). See
api/database/migrations/011_insights_pdf_export.sql for the migration that
moved this table away from a per-query SQL/chart/result_schema snapshot.

PERMISSIONS: every function that touches a specific datasource's insight
accepts an `allowed_datasources: set[str] | None` parameter — the same
value app/core/guards.py's get_allowed_datasources() returns, computed by
the router from the caller's feat:{name}:read client roles. None means
unrestricted (admin bypass, or dev mode). This mirrors
app/modules/datasources/service.py's list_datasources() exactly: an insight
is a saved snapshot OF a specific datasource's data, so the same fine-grained
ABAC that gates live queries against that datasource also gates insights
saved from it — otherwise revoking a user's feat:{name}:read role would
still leave them able to view/re-run everything they'd previously saved
from it, which defeats the point of revoking access.

M4 — Create Insight. "Save as Insight" generates a whole-conversation PDF
report — see app/db/models/insight.py's module docstring for the full
redesign rationale.

USER-SCOPED: every operation here filters by BOTH tenant_id AND user_id —
a report belongs to the person who generated it, not the whole tenant.
(The PREVIOUS single-query-snapshot design only filtered get/delete by
tenant_id, which meant any user in the tenant could look up another user's
insight by ID if they guessed/observed it — tightened here on request.)
"""
from __future__ import annotations

import logging
import json
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import delete as sa_delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.object_storage import delete_object, presigned_download_url, upload_bytes
from app.db.models.chat import ChatMessage, Conversation
from app.db.models.datasource import Datasource
from app.db.models.insight import Insight
from app.core.report_generator import build_report_pdf, generate_synthesis
from app.modules.insights.schemas import InsightGenerateRequest

logger = logging.getLogger(__name__)


def _parse_uuid(value: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


def _check_datasource_allowed(
    ds_name: Optional[str], allowed_datasources: Optional[set[str]],
) -> None:
    """
    Raises PermissionError unless the caller holds feat:{ds_name}:read (or
    is unrestricted). Mirrors annotations/router.py's _require_table_access
    pattern.
    """
    if allowed_datasources is None:
        return  # unrestricted (admin bypass / dev mode)
    if ds_name is None or ds_name not in allowed_datasources:
        raise PermissionError(
            "You don't have permission to access insights for this datasource."
        )


def _object_key(tenant_id: str, user_id: str, insight_id: uuid.UUID) -> str:
    # Hierarchical key mirrors app/modules/artifacts/service.py's
    # _object_key — partitions naturally by tenant/user for anyone browsing
    # the bucket directly, and is unique via the insight's own UUID.
    return f"{tenant_id}/{user_id}/insights/{insight_id}.pdf"


def _slugify(text: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return (slug or "insight")[:80]




async def generate_report(
    payload:              InsightGenerateRequest,
    tenant_id:            str,
    user_id:               str,
    db:                    AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
) -> dict:
    """
    Synchronous end-to-end: fetch the conversation, synthesize a narrative
    across ALL of it via the narrative LLM, assemble a PDF, upload it, and
    create the Insight row. Deliberately blocking (not a background job
    with a status column) — see app/core/report_generator.py's module
    docstring for why that's an acceptable simplification for a "basic
    implementation, improved later" first pass. For a long conversation
    this could take a while (one LLM call over the whole transcript, plus
    PDF assembly) — the frontend shows a loading state for the duration.
    """
    conv_uuid = _parse_uuid(payload.conversation_id, "conversation_id")
    conversation = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conv_uuid,
                Conversation.tenant_id == tenant_id,
                Conversation.user_id == user_id,   # ownership check — not just tenant-wide
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise ValueError(f"Conversation {payload.conversation_id!r} not found")

    ds = (
        await db.execute(
            select(Datasource).where(
                Datasource.id == conversation.datasource_id, Datasource.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    ds_name = ds.name if ds else None
    if allowed_datasources is not None and (ds_name is None or ds_name not in allowed_datasources):
        raise PermissionError("You don't have permission to generate a report for this datasource.")

    messages = (
        (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == conv_uuid)
                .order_by(ChatMessage.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    turns = _pair_up_turns(messages)

    synthesis = await generate_synthesis(
        [{"question": t["question"], "narrative": t["narrative"]} for t in turns],
        tenant_id=tenant_id,
        db=db,
    )

    pdf_bytes = build_report_pdf(
        title=payload.title.strip(),
        datasource_name=ds_name or "Unknown data source",
        conversation_title=conversation.title,
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        synthesis=synthesis,
        turns=turns,
    )

    insight_id = uuid.uuid4()
    filename = f"{_slugify(payload.title)}.pdf"
    object_key = f"{tenant_id}/{user_id}/{conv_uuid}/{insight_id}.pdf"
    await upload_bytes(object_key, pdf_bytes, content_type="application/pdf")

    row = Insight(
        id=insight_id,
        tenant_id=tenant_id,
        user_id=user_id,
        title=payload.title.strip(),
        conversation_id=conv_uuid,
        datasource_id=conversation.datasource_id,
        pdf_object_key=object_key,
        pdf_filename=filename,
        pdf_size_bytes=len(pdf_bytes),
    )
    db.add(row)
    await db.flush()
    return await get_insight(str(row.id), tenant_id, user_id, db)


def _pair_up_turns(messages: list[ChatMessage]) -> list[dict]:
    """
    Walks the message list and pairs each user question with the assistant
    reply that immediately follows it — mirrors chat/service.py's
    findResolvedReply()-adjacent pairing logic on the frontend, but simpler
    since we have the whole, already-complete history in hand. Turns that
    ended in an error (error_message set, no real narrative) are skipped —
    nothing meaningful to report on for those.
    """
    turns: list[dict] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg.role != "user":
            i += 1
            continue
        question = msg.content
        reply = messages[i + 1] if i + 1 < len(messages) else None
        i += 2 if reply is not None else 1
        if reply is None or reply.role != "assistant" or reply.error_message:
            continue

        rows: list = []
        if reply.rows:
            try:
                rows = json.loads(reply.rows)
            except (ValueError, TypeError):
                rows = []

        turns.append({
            "question":      question,
            "narrative":     reply.content or "",
            "visualization": reply.visualization,
            "columns":       reply.columns or [],
            "rows":          rows,
            "row_count":     reply.row_count or 0,
        })
    return turns


async def list_insights(tenant_id: str, user_id: str, limit: int, offset: int, db: AsyncSession) -> dict:
    where_clauses = [Insight.tenant_id == tenant_id, Insight.user_id == user_id]

    total = (
        await db.execute(
            select(Insight.id).where(*where_clauses)
        )
    ).all()
    total_count = len(total)

    rows = (
        await db.execute(
            select(Insight, Datasource.name)
            .join(Datasource, Datasource.id == Insight.datasource_id, isouter=True)
            .where(*where_clauses)
            .order_by(Insight.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    items = [
        {
            "id":               str(insight.id),
            "title":            insight.title,
            "datasource_id":    str(insight.datasource_id),
            "datasource_name":  ds_name,
            "conversation_id":  str(insight.conversation_id) if insight.conversation_id else None,
            "created_at":       insight.created_at.isoformat(),
        }
        for insight, ds_name in rows
    ]
    return {"items": items, "total": total_count, "limit": limit, "offset": offset}


async def get_insight(insight_id: str, tenant_id: str, user_id: str, db: AsyncSession) -> dict:
    insight, ds_name = await _get_owned_insight(insight_id, tenant_id, user_id, db)
    download_url = await presigned_download_url(insight.pdf_object_key)
    return {
        "id":                str(insight.id),
        "title":             insight.title,
        "datasource_id":     str(insight.datasource_id),
        "datasource_name":   ds_name,
        "conversation_id":   str(insight.conversation_id) if insight.conversation_id else None,
        "pdf_filename":      insight.pdf_filename,
        "pdf_size_bytes":    insight.pdf_size_bytes,
        "pdf_download_url":  download_url,
        "created_at":        insight.created_at.isoformat(),
        "updated_at":        insight.updated_at.isoformat(),
    }


async def get_download_url(
    insight_id:           str,
    tenant_id:             str,
    db:                    AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
) -> str:
    ins_uuid = _parse_uuid(insight_id, "insight_id")
    stmt = (
        select(Insight, Datasource.name)
        .join(Datasource, Datasource.id == Insight.datasource_id, isouter=True)
        .where(Insight.id == ins_uuid, Insight.tenant_id == tenant_id)
    )
    result = (await db.execute(stmt)).first()
    if result is None:
        raise ValueError(f"Insight {insight_id!r} not found")
    insight, ds_name = result
    _check_datasource_allowed(ds_name, allowed_datasources)
    return await presigned_download_url(insight.pdf_object_key)


async def delete_insight(insight_id: str, tenant_id: str, user_id: str, db: AsyncSession) -> bool:
    # No datasource-access check here on purpose — an insight is the user's
    # OWN saved artifact (already scoped to tenant_id + implicitly to the
    # owning user via the router), so they can always remove their own
    # reference to it even if their access to the underlying datasource was
    # since revoked. Access to VIEW or DOWNLOAD it is what's gated, not
    # cleanup.
    insight, _ = await _get_owned_insight(insight_id, tenant_id, user_id, db)
    try:
        await delete_object(insight.pdf_object_key)
    except Exception:
        logger.warning("Failed to delete PDF object %r from storage (continuing with row delete).",
                        insight.pdf_object_key, exc_info=True)
    result = await db.execute(
        sa_delete(Insight).where(Insight.id == insight.id, Insight.tenant_id == tenant_id, Insight.user_id == user_id)
    )
    return result.rowcount > 0


async def _get_owned_insight(
    insight_id: str, tenant_id: str, user_id: str, db: AsyncSession,
) -> tuple[Insight, Optional[str]]:
    ins_uuid = _parse_uuid(insight_id, "insight_id")
    row = (
        await db.execute(
            select(Insight, Datasource.name)
            .join(Datasource, Datasource.id == Insight.datasource_id, isouter=True)
            .where(Insight.id == ins_uuid, Insight.tenant_id == tenant_id, Insight.user_id == user_id)
        )
    ).first()
    if row is None:
        raise ValueError(f"Insight {insight_id!r} not found")
    insight, ds_name = row
    return insight, ds_name


async def _get_datasource_engine_and_name(
    datasource_id: str, tenant_id: str, db: AsyncSession,
) -> tuple[Optional[str], Optional[str]]:
    try:
        ds_uuid = _parse_uuid(datasource_id, "datasource_id")
    except ValueError:
        return None, None
    result = await db.execute(
        select(Datasource.engine, Datasource.name).where(
            Datasource.id == ds_uuid, Datasource.tenant_id == tenant_id,
        )
    )
    row = result.first()
    return (row[0], row[1]) if row else (None, None)


def _to_summary_dict(insight: Insight, ds_name: Optional[str]) -> dict:
    return {
        "id":               str(insight.id),
        "title":            insight.title,
        "datasource_id":    str(insight.datasource_id),
        "datasource_name":  ds_name,
        "conversation_id":  str(insight.conversation_id) if insight.conversation_id else None,
        "pdf_filename":     insight.pdf_filename,
        "pdf_size_bytes":   insight.pdf_size_bytes,
        "created_at":       insight.created_at.isoformat(),
    }


def _to_detail_dict(insight: Insight, ds_name: Optional[str]) -> dict:
    return {
        **_to_summary_dict(insight, ds_name),
        "tenant_id":  insight.tenant_id,
        "user_id":    insight.user_id,
        "updated_at": insight.updated_at.isoformat(),
    }
