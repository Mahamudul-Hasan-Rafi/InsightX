"""
app/modules/insights/versioning_service.py

M5 — Insight History & Versioning (Feature 107129).
  Story 115255 — version snapshot model + auto-snapshot on save
  Story 115256 — timeline + narrative diff (this module supplies the data)
  Story 115257 — restore to a previous version + audit trail

Split out of service.py because that file is already ~450 lines of report
creation and CRUD, and versioning/audit is a cohesive concern with its own
vocabulary. Same reasoning as nl_query/ keeping executor.py and
context_builder.py alongside its own service.py.

═══════════════════════════════════════════════════════════════════════════
THE VERSIONING MODEL — read this before changing anything here
═══════════════════════════════════════════════════════════════════════════

An `Insight` row is a REPORT FILE. Its `pdf_object_key` always points at the
CURRENT head version's PDF; its `current_version` tracks that head.

`insight_versions` is an append-only log. Every version is a self-contained
downloadable artifact: it carries its own `pdf_object_key`, `pdf_filename`,
`pdf_size_bytes`, the narrative synthesis text (for the compare view's line
diff), and the turn count that PDF was rendered from.

    Save as new report (v1)   → INSERT insight; INSERT versions v1;
                                audit 'create'.
    Add new version (v{n+1})  → regenerate PDF from the same/updated
                                conversation; upload under a fresh object key;
                                INSERT versions v{n+1}; UPDATE insights head
                                pointers + current_version; audit 'new_version'.
    Restore v{k}              → INSERT versions v{n+1} pointing at v{k}'s
                                object key (same bytes, no re-upload);
                                UPDATE insights head pointers to v{k}'s; audit
                                'restore', details.restored_version = k.

Old versions are NEVER deleted, overwritten, or truncated. That is what makes
the history tamper-evident and satisfies Story 115257's "never destructively
rewritten" requirement.

ONE CONVERSATION OWNS EACH REPORT. `create_new_version()` only accepts a
`conversation_id` equal to the report's CURRENT `insights.conversation_id` —
a report can never be versioned by a chat conversation other than the one
that produced its most recent version. This keeps a report's history
meaningful (every version is a snapshot of one ongoing conversation, not a
mash-up of unrelated chats) and was an explicit, confirmed product decision:
reports from different chats must not update/version each other. See the
check at the top of `create_new_version()` for the enforcement.

TRANSACTIONALITY. Story 115255 requires the write of a version and the update
to the parent insight to share a transaction. That is automatic: nothing in
this module commits. Services flush; the router owns the single
`await db.commit()`. Do NOT add a `commit()` to this file.

PERFORMANCE. `change_summary` is a plain-Python string derived from the turn
count and (for restore) the target version. No LLM call anywhere. Story
115257's 30-second ceiling on restore is comfortably met.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.object_storage import presigned_download_url, upload_bytes
from app.db.models.insight import Insight
from app.db.models.insight_audit import AUDIT_ACTIONS, InsightAuditLog
from app.db.models.insight_version import InsightVersion

logger = logging.getLogger(__name__)

# Raised (wrapped in a ValueError) when the UNIQUE(insight_id, version_number)
# constraint catches two concurrent writers racing _next_version_number()'s
# unlocked SELECT MAX. Exported as a constant so router.py's message-sniffing
# ValueError branch (see that file's create_new_version/restore_version) and
# this string never drift apart.
VERSION_CONFLICT_MESSAGE = (
    "A newer version of this report was just saved by someone else. "
    "Please refresh and try again."
)


# ─────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────

async def _next_version_number(insight_id: uuid.UUID, db: AsyncSession) -> int:
    """
    MAX(version_number) + 1 for this insight.

    Deliberately reads insight_versions rather than trusting
    insights.current_version — that column is a denormalised convenience for
    list responses, and allocating from it would turn any drift into two rows
    colliding on one number. The UNIQUE(insight_id, version_number) is the
    ultimate backstop under concurrency; this keeps the common case correct.
    """
    current_max = (
        await db.execute(
            select(func.max(InsightVersion.version_number))
            .where(InsightVersion.insight_id == insight_id)
        )
    ).scalar_one_or_none()
    return (current_max or 0) + 1


async def record_audit(
    *,
    insight:          Insight,
    action:           str,
    actor_id:         str,
    actor_name:       Optional[str],
    db:               AsyncSession,
    restored_version: Optional[int] = None,
    details:          Optional[dict[str, Any]] = None,
) -> None:
    """
    Appends one row to insight_audit_log.

    Called from this module AND from share_service / export_service / the
    router's rename path — the single writer for the audit trail, so every
    action lands in the same shape. Never commits; the caller's transaction
    owns it.
    """
    if action not in AUDIT_ACTIONS:
        # Fail loud in dev: a typo in a call site is easier to fix than a
        # silent audit gap.
        raise ValueError(f"Unknown audit action: {action!r}")

    db.add(
        InsightAuditLog(
            insight_id=insight.id,
            tenant_id=insight.tenant_id,
            action=action,
            restored_version=restored_version,
            details=details,
            performed_by=actor_id,
            performed_by_name=actor_name,
        )
    )
    await db.flush()


def _new_version_summary(prev_turns: Optional[int], next_turns: int) -> str:
    """
    Human summary for a NEW_VERSION event. Uses the delta in turn count
    because that is the most legible signal the versions differ (and diffing
    synthesis text on the fly would be too slow to show in a list).
    """
    if prev_turns is None:
        return f"Regenerated — {next_turns} turns"
    delta = next_turns - prev_turns
    if delta == 0:
        return f"Regenerated — {next_turns} turns (unchanged count)"
    sign = "+" if delta > 0 else ""
    return f"Regenerated — {next_turns} turns ({sign}{delta})"


async def _load_head_version(
    insight_id: uuid.UUID, db: AsyncSession,
) -> Optional[InsightVersion]:
    """
    Returns the current head version row, or None if none exists yet (which
    can only happen briefly during create_report between the Insight INSERT
    and record_initial_version).
    """
    return (
        await db.execute(
            select(InsightVersion)
            .where(InsightVersion.insight_id == insight_id)
            .order_by(InsightVersion.version_number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


# ─────────────────────────────────────────────────────────────────────────
# Public API — create / new-version / restore / list
# ─────────────────────────────────────────────────────────────────────────

async def record_initial_version(
    *,
    insight:                Insight,
    synthesis:              str,
    turn_count:             int,
    source_conversation_id: Optional[uuid.UUID],
    actor_id:               str,
    actor_name:             Optional[str],
    db:                     AsyncSession,
) -> None:
    """
    Writes version 1 plus the 'create' audit entry, at insight-creation time.

    Called from service.generate_report so the History tab is populated from
    the moment an insight exists. Copies the PDF pointer from the just-created
    insight (the caller uploaded exactly one object at this point).
    """
    row = InsightVersion(
        insight_id=insight.id,
        version_number=1,
        title=insight.title,
        pdf_object_key=insight.pdf_object_key,
        pdf_filename=insight.pdf_filename,
        pdf_size_bytes=insight.pdf_size_bytes,
        synthesis=synthesis,
        turn_count=turn_count,
        source_conversation_id=source_conversation_id,
        created_by=actor_id,
        created_by_name=actor_name,
        change_summary=f"Initial version — {turn_count} turns",
    )
    db.add(row)
    # insight.current_version defaults to 1; setting it explicitly here is a
    # no-op but keeps the invariant "the row you just wrote matches head".
    insight.current_version = 1
    await db.flush()

    await record_audit(
        insight=insight, action="create",
        actor_id=actor_id, actor_name=actor_name, db=db,
        details={"turn_count": turn_count},
    )


async def create_new_version(
    *,
    insight_id:           str,
    conversation_id:      str,
    tenant_id:            str,
    user_id:              str,
    db:                   AsyncSession,
    allowed_datasources:  Optional[set[str]] = None,
    actor_id:             str,
    actor_name:           Optional[str] = None,
) -> dict:
    """
    POST /api/v1/insights/{id}/versions — regenerates the report PDF from the
    current state of the conversation and appends it as a new version.

    The title stays put (that's what makes it "an update to the same file").
    Uploads to a FRESH object key under `.../v{n}.pdf`, so the previous head's
    object stays untouched and downloadable via its version's own PDF pointer.

    ONE-CONVERSATION-PER-REPORT RULE. A report may only be versioned by the
    SAME chat conversation that produced its current version — never by an
    unrelated conversation, even one on the same datasource. `insight.
    conversation_id` is repointed to `conv_uuid` on every successful call
    (see below), so in steady state it always equals "the conversation that
    owns this report," and this check is what keeps that invariant true: the
    very first `generate_report()` call fixes the owning conversation, and
    every subsequent `create_new_version()` call must match it exactly.
    Confirmed with the project owner: reports from different chats must not
    be able to update/version each other, so this is enforced HERE (the real
    boundary) rather than only hidden from the frontend picker — a
    same-datasource-but-different-chat request would otherwise still 200
    without this check, since a shared datasource alone was the only
    constraint the pre-existing check applied.
    """
    # Lazy import — service.py imports THIS module in its own lazy hop.
    from app.modules.insights import service

    ins_uuid = service._parse_uuid(insight_id, "insight_id")
    conv_uuid = service._parse_uuid(conversation_id, "conversation_id")

    insight, ds_name = await service._get_owned_insight(insight_id, tenant_id, user_id, db)
    service._check_datasource_allowed(ds_name, allowed_datasources)

    if insight.conversation_id != conv_uuid:
        raise PermissionError(
            "This report can only be updated from the chat conversation it "
            "was created in. Save this conversation as a new report instead, "
            "or switch back to the original chat to add a new version here."
        )

    # Ownership check (tenant_id + user_id) on the conversation itself. Given
    # the identity check above already confirmed conv_uuid == insight.
    # conversation_id, and the insight is already confirmed to belong to this
    # caller, this can only fail if the conversation row itself was deleted —
    # still worth a clean error rather than an AttributeError further down.
    conversation = await service._load_owned_conversation(conv_uuid, tenant_id, user_id, db)

    turns, synthesis, pdf_bytes = await service._regenerate_pdf(
        conversation=conversation,
        title=insight.title,
        datasource_name=ds_name,
        tenant_id=tenant_id,
        db=db,
    )

    version_number = await _next_version_number(insight.id, db)
    key = service.object_key(tenant_id, user_id, conv_uuid, insight.id, version_number)
    filename = f"{service._slugify(insight.title)}-v{version_number}.pdf"
    await upload_bytes(key, pdf_bytes, content_type="application/pdf")

    prev_head = await _load_head_version(insight.id, db)
    prev_turns = prev_head.turn_count if prev_head else None

    row = InsightVersion(
        insight_id=insight.id,
        version_number=version_number,
        title=insight.title,
        pdf_object_key=key,
        pdf_filename=filename,
        pdf_size_bytes=len(pdf_bytes),
        synthesis=synthesis,
        turn_count=len(turns),
        source_conversation_id=conv_uuid,
        created_by=actor_id,
        created_by_name=actor_name,
        change_summary=_new_version_summary(prev_turns, len(turns)),
    )
    db.add(row)

    # Update the insight's head pointers.
    insight.pdf_object_key = key
    insight.pdf_filename = filename
    insight.pdf_size_bytes = len(pdf_bytes)
    insight.current_version = version_number
    insight.conversation_id = conv_uuid  # keep "jump to source" pointing at the latest conversation
    try:
        await db.flush()
    except IntegrityError as exc:
        # _next_version_number() is an unlocked SELECT MAX — two concurrent
        # calls for the same insight can both compute the same next number.
        # UNIQUE(insight_id, version_number) is the real backstop; this turns
        # its violation into a clean, retriable error instead of a raw 500.
        logger.warning("IntegrityError saving new version for insight %s: %s", insight.id, exc)
        await db.rollback()
        raise ValueError(VERSION_CONFLICT_MESSAGE) from exc

    await record_audit(
        insight=insight, action="new_version",
        actor_id=actor_id, actor_name=actor_name, db=db,
        details={"version_number": version_number, "turn_count": len(turns)},
    )

    logger.info(
        "Saved insight %s version %s (turns %s) by %s",
        insight.id, version_number, len(turns), actor_id,
    )

    await db.refresh(insight)
    return await service._to_detail_dict(insight, ds_name)


async def list_versions(
    *,
    insight_id: str,
    tenant_id:  str,
    user_id:    str,
    limit:      int,
    offset:     int,
    db:         AsyncSession,
) -> dict:
    """
    GET /api/v1/insights/{id}/versions — newest first, paginated (the UI
    defaults to 20/page per Story 115256).

    Presigns each version's PDF at list time so the timeline can offer a
    per-row Download button without a follow-up fetch per version.
    """
    from app.modules.insights import service

    insight, _ = await service._get_owned_insight(insight_id, tenant_id, user_id, db)

    total = (
        await db.execute(
            select(func.count()).select_from(InsightVersion)
            .where(InsightVersion.insight_id == insight.id)
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(InsightVersion)
            .where(InsightVersion.insight_id == insight.id)
            .order_by(InsightVersion.version_number.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()

    items = []
    for row in rows:
        items.append({
            "id":               str(row.id),
            "insight_id":       str(row.insight_id),
            "version_number":   row.version_number,
            "title":            row.title,
            "pdf_filename":     row.pdf_filename,
            "pdf_size_bytes":   row.pdf_size_bytes,
            "pdf_download_url": await presigned_download_url(row.pdf_object_key),
            "synthesis":        row.synthesis,
            "turn_count":       row.turn_count,
            "created_by":       row.created_by,
            "created_by_name":  row.created_by_name,
            "change_summary":   row.change_summary,
            "created_at":       row.created_at.isoformat(),
        })

    return {"items": items, "total": total, "limit": limit, "offset": offset}


async def get_version_download_url(
    *,
    insight_id:     str,
    version_number: int,
    tenant_id:      str,
    user_id:        str,
    db:             AsyncSession,
) -> tuple[str, str]:
    """
    GET /api/v1/insights/{id}/versions/{n}/download — a fresh pre-signed URL
    for that ONE version's PDF, plus its filename so the caller can hint at it.

    Ownership is still verified through the parent insight.
    """
    from app.modules.insights import service

    insight, _ = await service._get_owned_insight(insight_id, tenant_id, user_id, db)

    version = (
        await db.execute(
            select(InsightVersion).where(
                InsightVersion.insight_id == insight.id,
                InsightVersion.version_number == version_number,
            )
        )
    ).scalar_one_or_none()
    if version is None:
        raise ValueError(f"Version {version_number} not found for insight {insight_id!r}")

    return await presigned_download_url(version.pdf_object_key), version.pdf_filename


async def restore_version(
    *,
    insight_id:          str,
    version_number:      int,
    tenant_id:           str,
    user_id:             str,
    db:                  AsyncSession,
    allowed_datasources: Optional[set[str]] = None,
    actor_id:            str,
    actor_name:          Optional[str] = None,
) -> dict:
    """
    POST /api/v1/insights/{id}/versions/{n}/restore — Story 115257.

    Appends a NEW version whose PDF pointer is the target version's PDF
    pointer, then updates `insights` head to match. Non-destructive: newer
    versions than the restored one stay in the history.

    Pure DB work — no LLM call, no PDF regeneration, no MinIO upload — so
    this completes in milliseconds, comfortably inside the AC's 30-second
    ceiling. The bytes for the restored version are already in MinIO under a
    stable key; both the target row and the new head row point at that same
    key.
    """
    from app.modules.insights import service

    insight, ds_name = await service._get_owned_insight(insight_id, tenant_id, user_id, db)
    service._check_datasource_allowed(ds_name, allowed_datasources)

    target = (
        await db.execute(
            select(InsightVersion).where(
                InsightVersion.insight_id == insight.id,
                InsightVersion.version_number == version_number,
            )
        )
    ).scalar_one_or_none()
    if target is None:
        raise ValueError(f"Version {version_number} not found for insight {insight_id!r}")

    if target.version_number == insight.current_version:
        # Restoring the head is a no-op — audit records the attempt but no
        # new version row is written. Keeps the timeline free of spurious
        # duplicates when the user double-clicks Restore on the current row.
        await record_audit(
            insight=insight, action="restore",
            actor_id=actor_id, actor_name=actor_name,
            db=db, restored_version=version_number,
            details={"new_version": insight.current_version, "no_op": True},
        )
        return await service._to_detail_dict(insight, ds_name)

    new_version_number = await _next_version_number(insight.id, db)
    new_row = InsightVersion(
        insight_id=insight.id,
        version_number=new_version_number,
        title=target.title,
        # Same object key as the target — no upload, no duplicated bytes.
        pdf_object_key=target.pdf_object_key,
        pdf_filename=target.pdf_filename,
        pdf_size_bytes=target.pdf_size_bytes,
        synthesis=target.synthesis,
        turn_count=target.turn_count,
        source_conversation_id=target.source_conversation_id,
        created_by=actor_id,
        created_by_name=actor_name,
        change_summary=f"Restored from v{target.version_number}",
    )
    db.add(new_row)

    # Head pointers now match the restored version.
    insight.title = target.title
    insight.pdf_object_key = target.pdf_object_key
    insight.pdf_filename = target.pdf_filename
    insight.pdf_size_bytes = target.pdf_size_bytes
    insight.current_version = new_version_number
    try:
        await db.flush()
    except IntegrityError as exc:
        # Same race as create_new_version — see that function's comment.
        logger.warning("IntegrityError restoring version for insight %s: %s", insight.id, exc)
        await db.rollback()
        raise ValueError(VERSION_CONFLICT_MESSAGE) from exc

    await record_audit(
        insight=insight, action="restore",
        actor_id=actor_id, actor_name=actor_name,
        db=db, restored_version=target.version_number,
        details={"new_version": new_version_number},
    )

    logger.info(
        "Restored insight %s to v%s (new head v%s) by %s",
        insight.id, target.version_number, new_version_number, actor_id,
    )

    await db.refresh(insight)
    return await service._to_detail_dict(insight, ds_name)


async def list_audit_log(
    *,
    insight_id: str,
    tenant_id:  str,
    user_id:    str,
    limit:      int,
    offset:     int,
    db:         AsyncSession,
) -> dict:
    """GET /api/v1/insights/{id}/audit-log — newest first, paginated."""
    from app.modules.insights import service

    insight, _ = await service._get_owned_insight(insight_id, tenant_id, user_id, db)

    total = (
        await db.execute(
            select(func.count()).select_from(InsightAuditLog)
            .where(InsightAuditLog.insight_id == insight.id)
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(InsightAuditLog)
            .where(InsightAuditLog.insight_id == insight.id)
            .order_by(InsightAuditLog.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()

    return {
        "items": [
            {
                "id":                str(row.id),
                "insight_id":        str(row.insight_id),
                "action":            row.action,
                "restored_version":  row.restored_version,
                "details":           row.details,
                "performed_by":      row.performed_by,
                "performed_by_name": row.performed_by_name,
                "created_at":        row.created_at.isoformat(),
            }
            for row in rows
        ],
        "total":  total,
        "limit":  limit,
        "offset": offset,
    }
