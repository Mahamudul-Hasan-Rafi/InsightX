"""
app/modules/feedback_review/router.py
─────────────────────────────────────
Prefix: /api/v1/feedback-review
Tags:   ["M3 — Feedback Review"]

  GET  /{ds}?schema_name=&status=pending|reviewed|all&limit=   the queue
  POST /{ds}/{query_id}/resolve?schema_name=                   known_mistake |
                                                               query_rule | dismissed  (edit)
  POST /{ds}/{query_id}/reopen?schema_name=                    undo a resolution      (edit)

AUTHORIZATION — the Query Rules router's two layers, because a resolution
changes what the SQL model is told, the same trust level as writing a rule:
  * every route: coarse `api:datasource:read` + the datasource-level
    `feat:{datasource_name}:read` check;
  * every write: `feat:annotation:edit`.
The queue shows other users' questions, SQL and comments, so reading it needs
datasource access like every other curation surface; comments may contain
personal data (see migration 0030).
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.core.guards import require_role
from app.modules.feedback_review import service
from app.modules.feedback_review.schemas import (
    FeedbackItem,
    FeedbackListResponse,
    ResolveRequest,
    ReviewFilter,
)
from app.modules.query_rules.router import _require_datasource_access
from app.modules.query_rules.service import invalidate_rules_cache

logger = logging.getLogger(__name__)
router = APIRouter()

DB          = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[dict, Depends(require_role("api:datasource:read"))]
EditPerm    = Annotated[dict, Depends(require_role("feat:annotation:edit"))]
SchemaName  = Annotated[str, Query(min_length=1)]


def _http_error(exc: Exception) -> HTTPException:
    """Service errors onto HTTP; subclasses before their bases."""
    if isinstance(exc, service.ReviewNeedsConfirmation):
        # Structured, so the dialog can list the values and offer "keep them".
        return HTTPException(status.HTTP_409_CONFLICT, {
            "code": "specific_values", "message": str(exc), "findings": exc.findings,
        })
    if isinstance(exc, service.ReviewInvalid):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    if isinstance(exc, service.ReviewConflict):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.get("/{datasource_id}", response_model=FeedbackListResponse)
async def list_feedback(datasource_id: str, schema_name: SchemaName, db: DB, current_user: CurrentUser,
                        status_filter: Annotated[ReviewFilter, Query(alias="status")] = "pending",
                        limit: Annotated[int, Query(ge=1, le=500)] = 100):
    await _require_datasource_access(current_user, datasource_id)
    try:
        return await service.list_feedback(datasource_id, current_user["tenant_id"], schema_name,
                                           status_filter, limit, db)
    except (ValueError, LookupError) as exc:
        raise _http_error(exc)
    except ProgrammingError as exc:
        # The review columns do not exist yet: say what to do instead of a 500.
        logger.warning("Feedback review queue unavailable (%s) — is migration 0031 applied?", type(exc).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "The feedback review queue needs database migration 0031 (alembic upgrade head).")


@router.post("/{datasource_id}/{query_id}/resolve", response_model=FeedbackItem)
async def resolve(datasource_id: str, query_id: str, schema_name: SchemaName, payload: ResolveRequest,
                  db: DB, current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        item = await service.resolve(datasource_id, current_user["tenant_id"], schema_name, query_id,
                                     current_user.get("id"), payload, db)
    except (ValueError, LookupError, service.ReviewConflict) as exc:
        raise _http_error(exc)
    # A known mistake or example changes future prompts: drop cached answers
    # built without it BEFORE the commit, as the Query Rules router does. (A
    # linked rule already did this when it was created.)
    if service.changes_prompts(payload.action):
        await invalidate_rules_cache(datasource_id, db)
    await db.commit()
    return item


@router.post("/{datasource_id}/{query_id}/reopen", response_model=FeedbackItem)
async def reopen(datasource_id: str, query_id: str, schema_name: SchemaName, db: DB,
                 current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        item, undone = await service.reopen(datasource_id, current_user["tenant_id"], schema_name,
                                            query_id, db)
    except (ValueError, LookupError, service.ReviewConflict) as exc:
        raise _http_error(exc)
    if service.changes_prompts(None, undone):
        await invalidate_rules_cache(datasource_id, db)
    await db.commit()
    return item
