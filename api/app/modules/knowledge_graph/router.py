"""
api/app/modules/knowledge_graph/router.py
────────────────────────────────────────────
Prefix: /api/v1/knowledge-graph
Tags:   ["Knowledge Graph — Schema Matching"]

Endpoints:
  GET  /health                                  — discovery-backend check (PUBLIC — matches
                                                  the /api/v1/nl-query/health convention;
                                                  never gated so container-level readiness
                                                  probes can hit it without auth)
  POST /{datasource_id}/discover                — run the full pipeline (embed -> candidates -> verify)
  GET  /{datasource_id}/candidates              — list the human review queue
  POST /{datasource_id}/candidates/{id}/approve — materialize into table_relationships
  POST /{datasource_id}/candidates/{id}/reject  — discard

Every non-health endpoint uses `require_role("api:datasource:read")`, matching how the
existing datasources / annotations routers gate their read routes. If a stricter
`feat:knowledge-graph:write` role is later provisioned in Keycloak, tighten the write
endpoints (discover / approve / reject) to that.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.guards import get_allowed_datasources, require_role
from app.db.session import AsyncSessionLocal, get_db
from app.modules.knowledge_graph import graph_store, service
from app.modules.knowledge_graph.schemas import (
    CandidateItem,
    CandidateListResponse,
    DiscoveryRequest,
    DiscoveryResponse,
    ReviewDecisionResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()

DB = Annotated[AsyncSession, Depends(get_db)]



async def _require_datasource_access(current_user: dict, datasource_id: str) -> None:
    """
    Raise 403 unless the caller holds ``feat:{datasource_name}:read`` for this
    datasource (or is unrestricted / insightx-admin).

    Every route in this router previously gated ONLY on the coarse
    ``api:datasource:read`` role and then passed the URL's ``datasource_id``
    straight through to the graph. Two consequences, both real: a holder of that
    role could read another datasource's review queue (table names, column
    names and annotation text), and could `reject` — destroying that queue — or
    `approve`, which writes a row into ``table_relationships`` stamped with the
    CALLER's tenant_id and then feeds the live NL-to-SQL join graph.

    This check remains the DATASOURCE-level boundary and is still required. It
    used to be the ONLY boundary, because Neo4j ``:Column`` nodes carried no
    tenant property at all — the store was tenant-blind by construction, so
    nothing below this line could re-check. That is no longer true: both
    ``kg_column_embeddings`` and ``kg_relationship_candidates`` carry
    ``tenant_id``, and every query in ``graph_store`` filters on it. The two
    layers now reinforce each other rather than one carrying all the weight.

    Opens its own short-lived session, mirroring
    ``annotations/router.py::_require_table_access``. Kept as-is even though all
    four routes now have a ``db`` parameter: reusing the request session here
    would put an authorization read in the same transaction as the mutation it
    guards, for no benefit.
    """
    async with AsyncSessionLocal() as _db:
        from app.modules.datasources.service import get_datasource_name
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed = get_allowed_datasources(current_user)
    if allowed is not None and (not ds_name or ds_name not in allowed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to access this datasource.",
        )


@router.get(
    "/health",
    summary="Check the discovery backend",
    description=(
        "Public — no auth. Returns whether the schema-discovery backend is "
        "usable: pgvector installed and the kg_* tables present. Matches the "
        "convention used by /api/v1/nl-query/health."
    ),
)
async def health(db: DB):
    """
    Reports on Postgres only. Apache AGE is deliberately NOT checked: the AGE
    projection of the discovery graph is a cache, and discovery, review and
    approval all work without it — failing this probe because an optional
    projection is missing would be a false alarm.

    (This used to report `neo4j_reachable`. The field is renamed rather than
    aliased because there is no Neo4j left to be reachable, and a field that
    says "neo4j" while describing Postgres is worse than a rename. The one
    frontend consumer, SchemaDiscoveryTab, is updated in the same change.)
    """
    ok = await graph_store.backend_available(db)
    return {"graph_reachable": ok, "backend": "postgres"}


@router.post(
    "/{datasource_id}/discover",
    response_model=DiscoveryResponse,
    summary="Run schema-matching discovery for a schema",
    description=(
        "Embeds every annotated column, generates semantic candidate "
        "relationships, and verifies each against live data via value "
        "containment. Verified candidates land in the review queue — "
        "nothing here writes to table_relationships directly."
    ),
)
async def discover(
    datasource_id: str,
    payload:       DiscoveryRequest,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> DiscoveryResponse:
    # Outside the try below: these handlers map a bare Exception to 500,
    # which would disguise a deliberate 403 as a server error.
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.run_discovery(
            datasource_id=datasource_id,
            schema_name=payload.schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
        return DiscoveryResponse(**result)
    except Exception as exc:
        # Log the traceback server-side; return a short, generic message
        # to the client rather than exposing internals.
        logger.exception("Discovery run failed for ds=%s schema=%s",
                         datasource_id, payload.schema_name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Discovery run failed: {exc.__class__.__name__}. See server logs for details.",
        )


@router.get(
    "/{datasource_id}/candidates",
    response_model=CandidateListResponse,
    summary="List candidate relationships awaiting human review",
)
async def list_candidates(
    datasource_id: str,
    schema_name:   str,
    db:            DB,
    limit:         int = Query(10, ge=1, le=100),
    offset:        int = Query(0, ge=0),
    search:        str | None = Query(
        None,
        max_length=200,
        description=(
            "Case-insensitive substring filter over the candidate's table and "
            "column names. Applied server-side to both the page and the total "
            "count — the queue is paginated, so a client-side filter would only "
            "ever see the 10 rows of the current page."
        ),
    ),
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> CandidateListResponse:
    # Outside the try below: these handlers map a bare Exception to 500,
    # which would disguise a deliberate 403 as a server error.
    await _require_datasource_access(current_user, datasource_id)
    try:
        items, total = await service.list_review_queue(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
            limit=limit,
            offset=offset,
            search=search,
        )
    except Exception as exc:
        logger.exception("Review-queue listing failed for ds=%s schema=%s",
                         datasource_id, schema_name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not load review queue: {exc.__class__.__name__}.",
        )
    return CandidateListResponse(items=[CandidateItem(**i) for i in items], count=total)


@router.post(
    "/{datasource_id}/candidates/{candidate_id}/approve",
    response_model=ReviewDecisionResponse,
    summary="Approve a candidate — materializes it into table_relationships",
)
async def approve(
    datasource_id:    str,
    candidate_id:     str,
    schema_name:      str,
    background_tasks: BackgroundTasks,
    db:               DB,
    current_user:     dict = Depends(require_role("api:datasource:read")),
) -> ReviewDecisionResponse:
    # Outside the try below: these handlers map a bare Exception to 500,
    # which would disguise a deliberate 403 as a server error.
    await _require_datasource_access(current_user, datasource_id)
    try:
        detail, inserted = await service.approve_candidate(
            candidate_id=candidate_id,
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
        # Auto-rebuild the Apache AGE live-path graph after the response
        # is sent, ONLY when a new row was actually written. Skipping on
        # re-approvals avoids piling up redundant no-op rebuilds when a
        # reviewer clicks through already-materialized candidates. See
        # service.rebuild_age_graph_after_approve for the rationale on
        # rebuild-vs-surgical-add.
        if inserted:
            background_tasks.add_task(
                service.rebuild_age_graph_after_approve,
                datasource_id=datasource_id,
                schema_name=schema_name,
                tenant_id=current_user["tenant_id"],
            )
        return ReviewDecisionResponse(candidate_id=candidate_id, decision="approved", detail=detail)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.post(
    "/{datasource_id}/candidates/{candidate_id}/reject",
    response_model=ReviewDecisionResponse,
    summary="Reject a candidate — discarded, never reaches table_relationships",
)
async def reject(
    datasource_id: str,
    candidate_id:  str,
    schema_name:   str,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> ReviewDecisionResponse:
    # Outside the try below: these handlers map a bare Exception to 500,
    # which would disguise a deliberate 403 as a server error.
    await _require_datasource_access(current_user, datasource_id)
    try:
        await service.reject_candidate(
            candidate_id=candidate_id,
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return ReviewDecisionResponse(candidate_id=candidate_id, decision="rejected", detail="Discarded.")
