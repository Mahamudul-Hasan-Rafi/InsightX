"""
app/modules/query_rules/router.py
─────────────────────────────────
Prefix: /api/v1/query-rules
Tags:   ["M3 — Query Rules"]

  GET    /{ds}?schema_name=                 list rules + budget figures
  POST   /{ds}?schema_name=                 create a rule                (edit)
  PATCH  /{ds}/{rule_id}?schema_name=       presence-aware update        (edit)
  DELETE /{ds}/{rule_id}?schema_name=       delete                       (edit)
  POST   /{ds}/preview?schema_name=         which rules would apply to the given
                                            tables + the exact rendered block

AUTHORIZATION — exactly the code_domains router's two layers:
  * every route: coarse `api:datasource:read` + the datasource-level
    `feat:{datasource_name}:read` check (`_require_datasource_access`), which
    sits OUTSIDE each try so a deliberate 403 is never remapped;
  * every write: `feat:annotation:edit`. A rule changes what the SQL model is
    told, the same trust level as editing an annotation.

Every write invalidates the result cache and bumps the context version
BEFORE the commit, so a cached answer built without the rule is never served.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.guards import get_allowed_datasources, require_role
from app.db.session import AsyncSessionLocal, get_db
from app.modules.query_rules import service
from app.modules.query_rules.rendering import QueryRuleInvalid
from app.modules.query_rules.schemas import (
    QueryRuleCreate,
    QueryRuleListResponse,
    QueryRulePreviewRequest,
    QueryRulePreviewResponse,
    QueryRuleResponse,
    QueryRuleUpdate,
)

logger = logging.getLogger(__name__)
router = APIRouter()

DB          = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[dict, Depends(require_role("api:datasource:read"))]
EditPerm    = Annotated[dict, Depends(require_role("feat:annotation:edit"))]
SchemaName  = Annotated[str, Query(min_length=1)]


async def _datasource_name(datasource_id: str, tenant_id: str):
    """Own short-lived session, like code_domains — split out so tests can stub it."""
    async with AsyncSessionLocal() as _db:
        from app.modules.datasources.service import get_datasource_name
        return await get_datasource_name(datasource_id, tenant_id, _db)


async def _require_datasource_access(current_user: dict, datasource_id: str) -> None:
    """403 unless the caller holds feat:{datasource_name}:read (or is unrestricted)."""
    ds_name = await _datasource_name(datasource_id, current_user["tenant_id"])
    allowed = get_allowed_datasources(current_user)
    if allowed is not None and (not ds_name or ds_name not in allowed):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You don't have permission to access this datasource.")


def _http_error(exc: Exception) -> HTTPException:
    """Map service errors onto HTTP. Order matters: subclasses first."""
    if isinstance(exc, QueryRuleInvalid):          # includes UnknownTriggerTables
        return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    if isinstance(exc, service.DuplicateRuleTitle):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.get("/{datasource_id}", response_model=QueryRuleListResponse)
async def list_rules(datasource_id: str, schema_name: SchemaName, db: DB, current_user: CurrentUser):
    await _require_datasource_access(current_user, datasource_id)
    try:
        return await service.list_rules(datasource_id, current_user["tenant_id"], schema_name, db)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{datasource_id}/preview", response_model=QueryRulePreviewResponse)
async def preview_rules(datasource_id: str, schema_name: SchemaName, payload: QueryRulePreviewRequest,
                        db: DB, current_user: CurrentUser):
    # Read-only (no edit role): previewing shows nothing the list does not.
    await _require_datasource_access(current_user, datasource_id)
    try:
        return await service.preview_rules(datasource_id, current_user["tenant_id"], schema_name,
                                           payload.selected_tables, db)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{datasource_id}", response_model=QueryRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_rule(datasource_id: str, schema_name: SchemaName, payload: QueryRuleCreate, db: DB,
                      current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.create_rule(datasource_id, current_user["tenant_id"], schema_name,
                                           current_user.get("id"), payload, db)
    except (ValueError, LookupError) as exc:
        raise _http_error(exc)
    await service.invalidate_rules_cache(datasource_id, db)
    await db.commit()
    return result


@router.patch("/{datasource_id}/{rule_id}", response_model=QueryRuleResponse)
async def update_rule(datasource_id: str, rule_id: str, schema_name: SchemaName, payload: QueryRuleUpdate,
                      db: DB, current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.update_rule(datasource_id, current_user["tenant_id"], schema_name, rule_id,
                                           current_user.get("id"), payload, db)
    except (ValueError, LookupError) as exc:
        raise _http_error(exc)
    await service.invalidate_rules_cache(datasource_id, db)
    await db.commit()
    return result


@router.delete("/{datasource_id}/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(datasource_id: str, rule_id: str, schema_name: SchemaName, db: DB,
                      current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        await service.delete_rule(datasource_id, current_user["tenant_id"], schema_name, rule_id, db)
    except (ValueError, LookupError) as exc:
        raise _http_error(exc)
    await service.invalidate_rules_cache(datasource_id, db)
    await db.commit()
