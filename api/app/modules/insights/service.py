"""
app/modules/insights/service.py

M4 — Create Insight: saves an entire chat conversation as a named,
server-generated PDF report and indexes it in the `insights` table
(app/db/models/insight.py).

Extended by M5 (History & Versioning) and M6 (Export, Share & Embed). Both
extensions live in sibling service modules (versioning_service.py,
export_service.py, share_service.py) rather than growing this file — the split
mirrors how nl_query/ keeps executor.py / context_builder.py separate from its
own service.py.

PERMISSIONS
───────────
Every function that touches a specific datasource's insight accepts an
`allowed_datasources: set[str] | None` parameter — the same value
app/core/guards.py's get_allowed_datasources() returns, computed by the router
from the caller's feat:{name}:read client roles. None means unrestricted
(admin bypass, or dev mode). This mirrors
app/modules/datasources/service.py's list_datasources() exactly: an insight
is a saved snapshot OF a specific datasource's data, so the same fine-grained
ABAC that gates live queries against that datasource also gates reports saved
from it — otherwise revoking a user's feat:{name}:read role would still leave
them able to view/re-run everything they'd previously saved from it, which
defeats the point of revoking access.

USER-SCOPED
───────────
Every operation here filters by BOTH tenant_id AND user_id — a report belongs
to the person who generated it, not the whole tenant.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.object_storage import delete_object, presigned_download_url, upload_bytes
from app.core.report_generator import build_report_pdf, generate_synthesis
from app.db.models.chat import ChatMessage, Conversation, message_order
from app.db.models.datasource import Datasource
from app.db.models.insight import Insight
from app.modules.nl_query.intent.deterministic import strip_schema_exploration_token
from app.modules.insights.schemas import InsightGenerateRequest

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────
# Small helpers
# ─────────────────────────────────────────────────────────────────────────

def _parse_uuid(value: str, field: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid {field}: {value!r}")


def _check_datasource_allowed(
    ds_name: Optional[str], allowed_datasources: Optional[set[str]],
) -> None:
    """
    Raises PermissionError unless the caller holds feat:{ds_name}:read (or is
    unrestricted). Mirrors annotations/router.py's _require_table_access
    pattern.
    """
    if allowed_datasources is None:
        return  # unrestricted (admin bypass / dev mode)
    if ds_name is None or ds_name not in allowed_datasources:
        raise PermissionError(
            "You don't have permission to access insights for this datasource."
        )


async def _require_datasource_access(
    datasource_id:        uuid.UUID,
    tenant_id:            str,
    db:                   AsyncSession,
    allowed_datasources:  Optional[set[str]],
    action:               str,
) -> Optional[str]:
    """
    Resolves a datasource's name and applies the feat:{name}:read ABAC check in
    one step, returning the name for logging / response use. Extracted because
    create + new-version + restore + share all need the same lookup+gate pair.
    """
    ds = (
        await db.execute(
            select(Datasource).where(
                Datasource.id == datasource_id, Datasource.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    ds_name = ds.name if ds else None
    if allowed_datasources is not None and (ds_name is None or ds_name not in allowed_datasources):
        raise PermissionError(
            f"You don't have permission to {action} for this datasource."
        )
    return ds_name


def _slugify(text: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return (slug or "insight")[:80]


def object_key(tenant_id: str, user_id: str, conv_uuid: uuid.UUID,
               insight_id: uuid.UUID, version_number: int) -> str:
    """
    Hierarchical MinIO key: `{tenant}/{user}/{conv}/{insight}/v{n}.pdf`.

    Exposed (not underscore-prefixed) because versioning_service.create_new_version
    needs to build a key for a NEW version, keeping the "one place decides how
    keys are shaped" property.
    """
    return f"{tenant_id}/{user_id}/{conv_uuid}/{insight_id}/v{version_number}.pdf"


# ─────────────────────────────────────────────────────────────────────────
# Public API — create / read / rename / delete
# ─────────────────────────────────────────────────────────────────────────

async def generate_report(
    payload:              InsightGenerateRequest,
    tenant_id:            str,
    user_id:              str,
    db:                   AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
    actor_name:           Optional[str] = None,
) -> dict:
    """
    POST /api/v1/insights/ — creates a NEW report (v1).

    For adding another version to an existing report, use
    versioning_service.create_new_version instead.

    Synchronous end-to-end: fetch the conversation, synthesize a narrative
    across ALL of it via the narrative LLM, assemble a PDF, upload it, and
    create the Insight row + its v1 InsightVersion + the 'create' audit entry.
    Deliberately blocking (not a background job with a status column) — see
    app/core/report_generator.py's docstring for why. Long conversations can
    take real time; the frontend shows a loading state for the duration.
    """
    conv_uuid = _parse_uuid(payload.conversation_id, "conversation_id")
    conversation = await _load_owned_conversation(conv_uuid, tenant_id, user_id, db)

    ds_name = await _require_datasource_access(
        conversation.datasource_id, tenant_id, db, allowed_datasources,
        action="generate a report",
    )

    turns, synthesis, pdf_bytes = await _regenerate_pdf(
        conversation=conversation,
        title=payload.title.strip(),
        datasource_name=ds_name,
        tenant_id=tenant_id,
        db=db,
    )

    insight_id = uuid.uuid4()
    filename = f"{_slugify(payload.title)}.pdf"
    key = object_key(tenant_id, user_id, conv_uuid, insight_id, version_number=1)
    await upload_bytes(key, pdf_bytes, content_type="application/pdf")

    row = Insight(
        id=insight_id,
        tenant_id=tenant_id,
        user_id=user_id,
        title=payload.title.strip(),
        conversation_id=conv_uuid,
        # `chat_conversations.datasource_id` has NO foreign key, so a
        # conversation outlives the datasource it was created against. Since
        # 0010 added a real FK here, passing that dangling id through would
        # raise ForeignKeyViolationError at the flush below — AFTER the PDF
        # has already been uploaded, leaving an orphaned MinIO object that
        # nothing ever reclaims. `ds_name is None` is precisely the "no such
        # datasource in this tenant" signal (_require_datasource_access only
        # returns rather than raises for an unrestricted/admin caller), so
        # store NULL instead: that is exactly the state ON DELETE SET NULL
        # would have produced, and it keeps saving a report from an orphaned
        # conversation working the way it did before the FK existed.
        datasource_id=conversation.datasource_id if ds_name is not None else None,
        pdf_object_key=key,
        pdf_filename=filename,
        pdf_size_bytes=len(pdf_bytes),
        current_version=1,
    )
    db.add(row)
    await db.flush()

    # Version 1 + the 'create' audit entry. Imported here rather than at
    # module scope because versioning_service imports THIS module's
    # _get_owned_insight — a top-level import either way would be circular.
    from app.modules.insights import versioning_service

    await versioning_service.record_initial_version(
        insight=row,
        synthesis=synthesis,
        turn_count=len(turns),
        source_conversation_id=conv_uuid,
        actor_id=user_id, actor_name=actor_name,
        db=db,
    )
    return await get_insight(str(row.id), tenant_id, user_id, db)


async def _load_owned_conversation(
    conv_uuid: uuid.UUID, tenant_id: str, user_id: str, db: AsyncSession,
) -> Conversation:
    conversation = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conv_uuid,
                Conversation.tenant_id == tenant_id,
                Conversation.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise ValueError(f"Conversation {str(conv_uuid)!r} not found")
    return conversation


async def _regenerate_pdf(
    *,
    conversation:    Conversation,
    title:           str,
    datasource_name: Optional[str],
    tenant_id:       str,
    db:              AsyncSession,
) -> tuple[list[dict], str, bytes]:
    """
    Shared body between create-report and create-new-version.

    Returns `(turns, synthesis, pdf_bytes)` so the caller can persist
    turn_count and synthesis into the version row without re-computing them.
    """
    messages = (
        (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == conversation.id)
                # _pair_up_turns() below pairs each question with the answer
                # that follows it, so an inverted pair mis-pairs the REPORT.
                .order_by(*message_order())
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
        title=title,
        datasource_name=datasource_name or "Unknown data source",
        conversation_title=conversation.title,
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        synthesis=synthesis,
        turns=turns,
    )
    return turns, synthesis, pdf_bytes


def _pair_up_turns(messages: list[ChatMessage]) -> list[dict]:
    """
    Walks the message list and pairs each user question with the assistant
    reply that immediately follows it. Turns that ended in an error are
    skipped — nothing meaningful to report on for those.
    """
    turns: list[dict] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg.role != "user":
            i += 1
            continue
        # The mode token is an instruction to InsightX, not part of the question,
        # so it does not belong in a report heading or the synthesis prompt.
        question = strip_schema_exploration_token(msg.content or "")[1]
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
            # Schema-exploration turns do not have SQL rows or a
            # visualization. Their useful result lives in this JSONB payload,
            # so carry it into the report builder instead of silently reducing
            # the turn to an empty query-result shell.
            "schema_exploration": getattr(reply, "schema_exploration", None),
            "visualization": reply.visualization,
            "columns":       reply.columns or [],
            "rows":          rows,
            "row_count":     reply.row_count or 0,
            # SQL is deliberately NOT included — build_report_pdf() would
            # ignore it anyway (the PDF never shows raw SQL, by design of
            # app/core/report_generator.py), and no downstream code needs it
            # any more now that per-turn snapshots are gone.
        })
    return turns


async def list_insights(
    tenant_id: str, user_id: str, limit: int, offset: int, db: AsyncSession,
    conversation_id: Optional[str] = None,
) -> dict:
    """
    conversation_id, when given, restricts the list to insights whose
    CURRENT head version was produced by that conversation — used by
    SaveInsightModal's "update existing" picker so it isn't bounded by a
    fixed page size the way client-side filtering over a plain page was
    (an eligible-but-older insight could previously fall past the cutoff).
    """
    where_clauses = [Insight.tenant_id == tenant_id, Insight.user_id == user_id]
    if conversation_id:
        where_clauses.append(Insight.conversation_id == _parse_uuid(conversation_id, "conversation_id"))

    # COUNT in the database, not len() over every fetched id — copied from
    # app/modules/artifacts/service.py::list_artifacts.
    total_count = (
        await db.execute(
            select(func.count()).select_from(Insight).where(*where_clauses)
        )
    ).scalar_one()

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
            "datasource_id":    str(insight.datasource_id) if insight.datasource_id else None,
            "datasource_name":  ds_name,
            "conversation_id":  str(insight.conversation_id) if insight.conversation_id else None,
            "current_version":  insight.current_version,
            "created_at":       insight.created_at.isoformat(),
        }
        for insight, ds_name in rows
    ]
    return {"items": items, "total": total_count, "limit": limit, "offset": offset}


async def get_insight(insight_id: str, tenant_id: str, user_id: str, db: AsyncSession) -> dict:
    insight, ds_name = await _get_owned_insight(insight_id, tenant_id, user_id, db)
    return await _to_detail_dict(insight, ds_name)


async def _to_detail_dict(insight: Insight, ds_name: Optional[str]) -> dict:
    """
    The single place an Insight becomes an InsightDetail-shaped dict.

    Always presigns — a report always has a PDF (pdf_object_key is NOT NULL
    for every insight in the current design).
    """
    download_url = await presigned_download_url(insight.pdf_object_key)
    return {
        "id":                str(insight.id),
        "title":             insight.title,
        "datasource_id":     str(insight.datasource_id) if insight.datasource_id else None,
        "datasource_name":   ds_name,
        "conversation_id":   str(insight.conversation_id) if insight.conversation_id else None,
        "current_version":   insight.current_version,
        "pdf_filename":      insight.pdf_filename,
        "pdf_size_bytes":    insight.pdf_size_bytes,
        "pdf_download_url":  download_url,
        "created_at":        insight.created_at.isoformat(),
        "updated_at":        insight.updated_at.isoformat(),
    }


async def get_download_url(
    insight_id:           str,
    tenant_id:            str,
    user_id:              str,
    db:                   AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
) -> str:
    ins_uuid = _parse_uuid(insight_id, "insight_id")
    stmt = (
        select(Insight, Datasource.name)
        .join(Datasource, Datasource.id == Insight.datasource_id, isouter=True)
        # tenant AND user. This filtered on tenant alone, while every sibling
        # goes through _get_owned_insight, which filters both — so a peer in
        # the same tenant who knew an insight's UUID could mint a working
        # pre-signed MinIO URL for someone else's report PDF. Same cross-user
        # shape that was closed in the chat module; an insight is a personal
        # resource, and this module's own docstring already claims every
        # operation filters by both.
        .where(
            Insight.id        == ins_uuid,
            Insight.tenant_id == tenant_id,
            Insight.user_id   == user_id,
        )
    )
    result = (await db.execute(stmt)).first()
    if result is None:
        raise ValueError(f"Insight {insight_id!r} not found")
    insight, ds_name = result
    _check_datasource_allowed(ds_name, allowed_datasources)
    return await presigned_download_url(insight.pdf_object_key)


async def rename_insight(
    *,
    insight_id:  str,
    new_title:   str,
    tenant_id:   str,
    user_id:     str,
    db:          AsyncSession,
    actor_name:  Optional[str] = None,
) -> dict:
    """
    PATCH /api/v1/insights/{id} — updates the title only.

    Does NOT bump the version and does NOT rewrite past version rows: those
    keep their historical title so the timeline shows the original name.
    Records an 'update' audit entry so a rename is still visible in the trail.
    """
    from app.modules.insights import versioning_service

    insight, ds_name = await _get_owned_insight(insight_id, tenant_id, user_id, db)

    new_title = new_title.strip()
    if not new_title:
        raise ValueError("Insight title must not be empty.")
    if new_title == insight.title:
        # No-op: no audit noise, response reflects current state.
        return await _to_detail_dict(insight, ds_name)

    old_title = insight.title
    insight.title = new_title
    await db.flush()

    await versioning_service.record_audit(
        insight=insight, action="update",
        actor_id=user_id, actor_name=actor_name, db=db,
        details={"field": "title", "from": old_title, "to": new_title},
    )

    # onupdate=func.now() is server-side — the in-session object still holds
    # the stale value until it's re-read. Same MissingGreenlet trap documented
    # in glossary/service.py.
    await db.refresh(insight)
    return await _to_detail_dict(insight, ds_name)


async def delete_insight(insight_id: str, tenant_id: str, user_id: str, db: AsyncSession) -> bool:
    """
    Deletes the insight, its every version's PDF object, and (via CASCADE) all
    insight_versions / insight_audit_log / insight_shares rows for it.

    No datasource-access check here on purpose — an insight is the user's OWN
    saved artifact, so they can always remove their own reference to it even
    if their access to the underlying datasource was since revoked. Access to
    VIEW or DOWNLOAD it is what's gated, not cleanup.
    """
    from app.db.models.insight_version import InsightVersion

    insight, _ = await _get_owned_insight(insight_id, tenant_id, user_id, db)

    # Collect every object key across every version BEFORE the row goes away,
    # so we can best-effort clean up MinIO even if the CASCADE has already
    # removed the child rows by the time we try. Using a set because restore
    # can produce two version rows pointing at the same object.
    version_keys = {
        row[0]
        for row in (
            await db.execute(
                select(InsightVersion.pdf_object_key)
                .where(InsightVersion.insight_id == insight.id)
            )
        ).all()
        if row[0]
    }
    version_keys.add(insight.pdf_object_key)

    for key in version_keys:
        try:
            await delete_object(key)
        except Exception:
            logger.warning(
                "Failed to delete PDF object %r from storage (continuing with row delete).",
                key, exc_info=True,
            )

    # insight_versions, insight_audit_log and insight_shares all FK to
    # insights.id with ON DELETE CASCADE, so the child rows go with it.
    result = await db.execute(
        sa_delete(Insight).where(
            Insight.id == insight.id,
            Insight.tenant_id == tenant_id,
            Insight.user_id == user_id,
        )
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
