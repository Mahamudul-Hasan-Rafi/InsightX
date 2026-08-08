"""
api/app/modules/knowledge_graph/router.py
────────────────────────────────────────────
Prefix: /api/v1/knowledge-graph
Tags:   ["Knowledge Graph — Schema Matching"]

Endpoints:
  GET  /health                                  — Neo4j connectivity check (PUBLIC — matches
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

from app.core.guards import require_role
from app.db.session import get_db
from app.modules.knowledge_graph import service
from app.modules.knowledge_graph.neo4j_client import verify_connectivity
from app.modules.knowledge_graph.schemas import (
    CandidateItem,
    CandidateListResponse,
    DiscoveryRequest,
    DiscoveryResponse,
    FullGraphResponse,
    ReviewDecisionResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()

DB = Annotated[AsyncSession, Depends(get_db)]


@router.get(
    "/health",
    summary="Check Neo4j connectivity",
    description=(
        "Public — no auth. Returns whether the discovery-graph Neo4j is "
        "reachable. Matches the convention used by /api/v1/nl-query/health."
    ),
)
async def health():
    ok = await verify_connectivity()
    return {"neo4j_reachable": ok}


@router.get(
    "/{datasource_id}/graph",
    response_model=FullGraphResponse,
    summary="Export the entire current schema knowledge graph",
    description=(
        "Every table node and JOINS_ON edge Apache AGE currently holds for "
        "this datasource, regardless of which query touched them. Powers "
        "the frontend's 'View knowledge graph' visualizer — rendered as the "
        "backdrop, with a specific query's persisted join_paths (see "
        "NLQueryHistory.join_paths / ChatMessage.join_paths) highlighted "
        "as the traversed subgraph on top."
    ),
)
async def get_full_graph(
    datasource_id: str,
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> FullGraphResponse:
    try:
        graph = await service.get_full_graph(datasource_id)
        return FullGraphResponse(datasource_id=datasource_id, **graph)
    except Exception as exc:
        logger.exception("Full graph export failed for ds=%s", datasource_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not export knowledge graph: {exc.__class__.__name__}.",
        )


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
    limit:         int = Query(10, ge=1, le=100),
    offset:        int = Query(0, ge=0),
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> CandidateListResponse:
    try:
        items, total = await service.list_review_queue(datasource_id, schema_name, limit, offset)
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
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> ReviewDecisionResponse:
    try:
        await service.reject_candidate(candidate_id, datasource_id, schema_name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return ReviewDecisionResponse(candidate_id=candidate_id, decision="rejected", detail="Discarded.")
