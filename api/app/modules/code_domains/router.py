"""
app/modules/code_domains/router.py
──────────────────────────────────
Prefix: /api/v1/code-domains
Tags:   ["M3 — Value Grounding"]

  GET    /{ds}/sources                          list declared lookup sources
  POST   /{ds}/sources                          declare one           (edit)
  DELETE /{ds}/sources/{source_id}              remove one + its domains (edit)
  POST   /{ds}/index?schema_name=               read sources from the target DB,
                                                embed changed domains  (edit)
  GET    /{ds}/domains?schema_name&limit&offset&search[&full_values]
  POST   /{ds}/domains/{id}/propose-label       LLM suggestion -> 'proposed' (edit)
  POST   /{ds}/domains/{id}/approve-label       human approval (+ optional edit) (edit)
  POST   /{ds}/domains/{id}/reject-label        (edit)

AUTHORIZATION — same two layers as the annotations router:
  * every route: coarse `api:datasource:read` + the datasource-level
    `feat:{datasource_name}:read` check (`_require_datasource_access`), which
    sits OUTSIDE each try so a deliberate 403 is never mapped to a 500;
  * every write: `feat:annotation:edit`. Declaring a lookup table and
    approving a domain label both change what the SQL model is told, which is
    the same trust level as editing an annotation.

The index route runs synchronously (a PYCODMAS-sized table is ~10k rows and
one embedding batch), so the caller gets the real summary rather than a 202.
"""

import logging
from typing import Annotated, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.guards import get_allowed_datasources, require_role
from app.db.session import AsyncSessionLocal, get_db
from app.modules.code_domains import indexer, service
from app.modules.code_domains.schemas import (
    ApproveLabelRequest,
    CodeDomainItem,
    CodeDomainListResponse,
    CodeLookupSourceCreate,
    CodeLookupSourceResponse,
    IndexCodeDomainsResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()

DB          = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[dict, Depends(require_role("api:datasource:read"))]
EditPerm    = Annotated[dict, Depends(require_role("feat:annotation:edit"))]


async def _require_datasource_access(current_user: dict, datasource_id: str) -> None:
    """403 unless the caller holds feat:{datasource_name}:read (or is unrestricted)."""
    async with AsyncSessionLocal() as _db:
        from app.modules.datasources.service import get_datasource_name
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed = get_allowed_datasources(current_user)
    if allowed is not None and (not ds_name or ds_name not in allowed):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You don't have permission to access this datasource.")


def _not_found_or_bad(exc: ValueError) -> HTTPException:
    msg = str(exc)
    if "already exists" in msg:
        return HTTPException(status.HTTP_409_CONFLICT, msg)
    if msg.startswith("Invalid"):
        return HTTPException(status.HTTP_400_BAD_REQUEST, msg)
    return HTTPException(status.HTTP_404_NOT_FOUND, msg)


# ── Sources ──────────────────────────────────────────────────────────────────

@router.get("/{datasource_id}/sources", response_model=list[CodeLookupSourceResponse])
async def list_sources(datasource_id: str, db: DB, current_user: CurrentUser,
                       schema_name: Optional[str] = Query(None)):
    await _require_datasource_access(current_user, datasource_id)
    try:
        return await service.list_sources(datasource_id, current_user["tenant_id"], db, schema_name)
    except ValueError as exc:
        raise _not_found_or_bad(exc)


@router.post("/{datasource_id}/sources", response_model=CodeLookupSourceResponse,
             status_code=status.HTTP_201_CREATED)
async def create_source(datasource_id: str, payload: CodeLookupSourceCreate, db: DB,
                        current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.create_source(
            datasource_id, current_user["tenant_id"], current_user["id"],
            payload, db,
        )
        await db.commit()
        return result
    except ValueError as exc:
        raise _not_found_or_bad(exc)


@router.delete("/{datasource_id}/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(datasource_id: str, source_id: str, db: DB,
                        current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        deleted = await service.delete_source(datasource_id, source_id, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Lookup source not found")
    await service.invalidate_grounding_cache(datasource_id, db)
    await db.commit()


# ── Index ────────────────────────────────────────────────────────────────────

@router.post("/{datasource_id}/index", response_model=IndexCodeDomainsResponse)
async def index_domains(datasource_id: str, db: DB, current_user: CurrentUser, _edit: EditPerm,
                        schema_name: str = Query(..., min_length=1, max_length=255)):
    await _require_datasource_access(current_user, datasource_id)
    try:
        summary = await indexer.index_code_domains(datasource_id, schema_name, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Code-domain indexing failed for %s/%s", datasource_id, schema_name)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Code-domain indexing failed: {type(exc).__name__}")
    if summary["embedded"] or summary["deleted"]:
        await service.invalidate_grounding_cache(datasource_id, db)
    await db.commit()
    return summary


# ── Domains ──────────────────────────────────────────────────────────────────

@router.get("/{datasource_id}/domains", response_model=CodeDomainListResponse)
async def list_domains(
    datasource_id: str, db: DB, current_user: CurrentUser,
    schema_name: str = Query(..., min_length=1, max_length=255),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    search: Optional[str] = Query(None, max_length=200),
    full_values: bool = Query(False),
):
    await _require_datasource_access(current_user, datasource_id)
    try:
        return await service.list_domains(datasource_id, current_user["tenant_id"], schema_name, db,
                                          limit=limit, offset=offset, search=search, full_values=full_values)
    except ValueError as exc:
        raise _not_found_or_bad(exc)


@router.post("/{datasource_id}/domains/{domain_id}/propose-label", response_model=CodeDomainItem)
async def propose_label(datasource_id: str, domain_id: str, db: DB,
                        current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.propose_label(datasource_id, domain_id, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    except Exception as exc:  # noqa: BLE001 — LLM failures
        logger.exception("Label proposal failed for domain %s", domain_id)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Label proposal failed: {type(exc).__name__}")
    await db.commit()
    return result


@router.post("/{datasource_id}/domains/{domain_id}/approve-label", response_model=CodeDomainItem)
async def approve_label(datasource_id: str, domain_id: str, payload: ApproveLabelRequest,
                        background_tasks: BackgroundTasks, db: DB,
                        current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.approve_label(datasource_id, domain_id, current_user["tenant_id"], payload.label, db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    await db.commit()
    background_tasks.add_task(_reembed_after_label_change, datasource_id, domain_id, current_user["tenant_id"])
    return result


@router.post("/{datasource_id}/domains/{domain_id}/reject-label", response_model=CodeDomainItem)
async def reject_label(datasource_id: str, domain_id: str, background_tasks: BackgroundTasks, db: DB,
                       current_user: CurrentUser, _edit: EditPerm):
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.reject_label(datasource_id, domain_id, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    await db.commit()
    # Rejecting can withdraw an APPROVED label, which changes the document.
    background_tasks.add_task(_reembed_after_label_change, datasource_id, domain_id, current_user["tenant_id"])
    return result


async def _reembed_after_label_change(datasource_id: str, domain_id: str, tenant_id: str) -> None:
    """
    Background task: the approved label is part of the embedded document, so
    re-embed the one domain. Fresh session (the request session is closed by
    the time this runs), errors logged not raised — the label change itself is
    already committed and the next full index would re-sync anyway.
    """
    async with AsyncSessionLocal() as db:
        try:
            await indexer.reembed_domain(domain_id, tenant_id, db)
            await service.invalidate_grounding_cache(datasource_id, db)
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            logger.warning("Re-embed after label change failed for domain %s: %s", domain_id, exc)
