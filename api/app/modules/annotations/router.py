# api/app/modules/annotations/router.py
#
# HTTP layer only — no business logic.
# Route order: /relationships paths MUST appear before /{table_name} paths
# to prevent FastAPI matching the literal string "relationships" as a table_name.

"""
FIX: The previous version tried to import `async_session_factory` from
app.db.session, which does not exist.  The session module exports:
  - engine          (the SQLAlchemy async engine)
  - AsyncSessionLocal  (the async_sessionmaker instance)
  - get_db()        (the FastAPI dependency that yields a session)

The background task needs its own session (the request session closes once
the HTTP response is sent).  We use AsyncSessionLocal() directly here,
which is exactly how get_db() creates sessions internally.
"""

import json
import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.guards import get_allowed_tables, require_role
# FIX: import AsyncSessionLocal (the sessionmaker instance), not async_session_factory.
# AsyncSessionLocal is defined in session.py as:
#   AsyncSessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, ...)
from app.db.session import AsyncSessionLocal, get_db
from app.modules.annotations import service
from app.modules.annotations.schemas import (
    AnnotationSourceListResponse,
    CopyAnnotationsRequest,
    CopyAnnotationsResponse,
    GenerateAnnotationsRequest,
    RelationshipCreatePayload,
    RelationshipListResponse,
    RelationshipResponse,
    TableAnnotationPutPayload,
    TableAnnotationResponse,
)

logger = logging.getLogger(__name__)

CurrentUser = Annotated[dict, Depends(require_role("api:datasource:read"))]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()


def _require_table_access(current_user: dict, table_name: str) -> None:
    """Raise 403 unless the caller holds table:{table_name}:read (or is unrestricted)."""
    allowed = get_allowed_tables(current_user)
    if allowed is not None and table_name not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to access this table.",
        )


# ─────────────────────────────────────────────────────────────────────────────
# Background embedding helper
# ─────────────────────────────────────────────────────────────────────────────

async def _reindex_table_after_annotation_save(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    tenant_id:     str,
) -> None:
    """
    Background task: re-embed a single table after its annotations are saved.

    Why a new session?
      FastAPI closes the request session as soon as it sends the HTTP response.
      BackgroundTasks run AFTER the response.  So we open a fresh session via
      AsyncSessionLocal() — the same factory that get_db() uses internally.

    Why only one table?
      The analyst saved one table.  Re-embedding all 39 tables because one
      description changed is wasteful.  index_single_table() upserts only
      the affected row in m3_table_embeddings.

    Failure is non-fatal.
      The annotation has already been saved to the database.  If the Ollama
      embedding call fails (network issue, model not loaded), we log a warning
      and move on.  The analyst can force a full re-index via the /index API.
    """
    from app.modules.nl_query.context_builder import index_single_table

    # AsyncSessionLocal() creates a new async session with autoclose context manager.
    async with AsyncSessionLocal() as db:
        try:
            success = await index_single_table(
                datasource_id=datasource_id,
                schema_name=schema_name,
                table_name=table_name,
                tenant_id=tenant_id,
                db=db,
            )
            if success:
                await db.commit()
                logger.info(
                    "Background re-index OK: %s.%s (datasource=%s).",
                    schema_name, table_name, datasource_id,
                )
            else:
                logger.debug(
                    "Background re-index skipped %s.%s — no annotations found.",
                    schema_name, table_name,
                )
        except Exception as exc:
            await db.rollback()
            logger.warning(
                "Background re-index FAILED for %s.%s (datasource=%s): %s",
                schema_name, table_name, datasource_id, exc,
            )


# ─────────────────────────────────────────────────────────────────────────────
# Relationships  (must come before /{table_name} routes — FastAPI path order)
# ─────────────────────────────────────────────────────────────────────────────

@router.get(
    "/{datasource_id}/{schema_name}/relationships",
    response_model=RelationshipListResponse,
    summary="List all relationships for a schema",
)
async def list_relationships(
    datasource_id: str,
    schema_name:   str,
    current_user:  CurrentUser,
    db:            DB,
) -> RelationshipListResponse:
    try:
        result = await service.get_schema_relationships(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
        return RelationshipListResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to list relationships: {exc}")


@router.post(
    "/{datasource_id}/{schema_name}/relationships",
    response_model=RelationshipResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a relationship",
)
async def create_relationship(
    datasource_id: str,
    schema_name:   str,
    payload:       RelationshipCreatePayload,
    current_user:  CurrentUser,
    db:            DB,
) -> RelationshipResponse:
    try:
        result = await service.create_relationship(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            payload=payload,
            db=db,
        )
        return RelationshipResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to create relationship: {exc}")


@router.delete(
    "/{datasource_id}/{schema_name}/relationships/{relationship_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a relationship",
)
async def delete_relationship(
    datasource_id:   str,
    schema_name:     str,
    relationship_id: str,
    current_user:    CurrentUser,
    db:              DB,
) -> None:
    try:
        await service.delete_relationship(
            datasource_id=datasource_id,
            schema_name=schema_name,
            relationship_id=relationship_id,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to delete relationship: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
# Table annotations  (after /relationships routes)
# ─────────────────────────────────────────────────────────────────────────────

@router.get(
    "/{datasource_id}/{schema_name}/{table_name}",
    response_model=TableAnnotationResponse,
    summary="Get annotations for a table",
)
async def get_table_annotations(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    current_user:  CurrentUser,
    db:            DB,
) -> TableAnnotationResponse:
    _require_table_access(current_user, table_name)
    try:
        result = await service.get_table_annotations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            table_name=table_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
        return TableAnnotationResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to fetch annotations: {exc}")


@router.put(
    "/{datasource_id}/{schema_name}/{table_name}",
    response_model=TableAnnotationResponse,
    summary="Save annotations for a table",
    description=(
        "Saves table and column annotations.  After saving, a background task "
        "re-embeds this table in pgvector so M3 NL-to-SQL stays in sync "
        "with the latest annotations automatically."
    ),
)
async def put_table_annotations(
    datasource_id:    str,
    schema_name:      str,
    table_name:       str,
    payload:          TableAnnotationPutPayload,
    background_tasks: BackgroundTasks,   # FastAPI injects the BG runner
    current_user:     CurrentUser,
    db:               DB,
) -> TableAnnotationResponse:
    _require_table_access(current_user, table_name)
    try:
        result = await service.put_table_annotations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            table_name=table_name,
            tenant_id=current_user["tenant_id"],
            payload=payload,
            db=db,
        )

        # ── Auto-reindex hook ─────────────────────────────────────────────────
        # Fires AFTER the 200 OK response is sent to the client.
        # Updates only the embedding for this specific table — not the whole schema.
        background_tasks.add_task(
            _reindex_table_after_annotation_save,
            datasource_id=datasource_id,
            schema_name=schema_name,
            table_name=table_name,
            tenant_id=current_user["tenant_id"],
        )

        return TableAnnotationResponse(**result)

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to save annotations: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
# AI-assisted annotation generation
# ─────────────────────────────────────────────────────────────────────────────

def _sse(event: str, data: dict) -> str:
    """Format one Server-Sent Event.  The trailing \\n\\n is the event separator."""
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post(
    "/generate",
    summary="AI-generate table + column annotations",
    description=(
        "Generates a table description and per-column annotations via a local "
        "Ollama model, explicitly steered to avoid wording that collides with "
        "other tables already documented in the same schema. Columns that "
        "already have a manual annotation are left untouched unless "
        "overwrite=true. Streams progress as Server-Sent Events; results are "
        "persisted through the same upsert path the manual 'Save annotations' "
        "PUT endpoint uses, and the table is re-embedded for M3 afterward."
    ),
)
async def generate_table_annotations(
    payload:      GenerateAnnotationsRequest,
    current_user: CurrentUser,
    _generate_perm: dict = Depends(require_role("feat:annotation:generate")),
) -> StreamingResponse:
    """
    Uses its own DB session per event (via service.generate_annotations),
    NOT the request-scoped `db` dependency — FastAPI tears down `Depends(get_db)`
    as soon as this endpoint function returns the StreamingResponse object,
    which happens before the streamed generator has finished running. This is
    the same reason chat's run_message_pipeline() opens its own session
    (see api/app/modules/chat/service.py).

    Two separate authorization checks, both required:
      - feat:annotation:generate (Depends above) — can this user generate AI
        annotations AT ALL. Unlike table:/feat:{name}:read roles, this one is
        NOT auto-provisioned by keycloak_roles.py — it must be created and
        assigned manually in Keycloak.
      - table:{table_name}:read (_require_table_access below) — even with the
        generate permission, a user still can't generate (or view) annotations
        for a specific table they don't otherwise have read access to.
    """
    _require_table_access(current_user, payload.table_name)

    async def event_stream():
        async for event_name, data in service.generate_annotations(
            datasource_id=payload.datasource_id,
            schema_name=payload.schema_name,
            table_name=payload.table_name,
            tenant_id=current_user["tenant_id"],
            overwrite=payload.overwrite,
            column_name=payload.column_name,
        ):
            yield _sse(event_name, data)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ─────────────────────────────────────────────────────────────────────────────
# Copy annotations across datasources
# ─────────────────────────────────────────────────────────────────────────────
#
# Two new endpoints. Both are single-segment paths so they never collide
# with the existing three-segment /{datasource_id}/{schema}/{table} routes
# — but registering them AFTER those routes is still fine because
# FastAPI's router matches on path arity first.

@router.get(
    "/copy-sources",
    response_model=AnnotationSourceListResponse,
    summary="List (datasource, schema) pairs that have any annotations",
    description=(
        "Powers the 'Copy from another datasource' picker. Returns every "
        "combination of (datasource, schema) the tenant owns that has at "
        "least one annotation row, with per-table column counts."
    ),
)
async def list_copy_sources(
    current_user: CurrentUser,
    db:           DB,
    exclude_datasource_id: str | None = None,
) -> AnnotationSourceListResponse:
    try:
        sources = await service.list_annotation_sources(
            tenant_id=current_user["tenant_id"],
            db=db,
            exclude_datasource_id=exclude_datasource_id,
        )
        return AnnotationSourceListResponse(sources=sources, count=len(sources))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to list annotation sources: {exc}")


@router.post(
    "/copy",
    response_model=CopyAnnotationsResponse,
    summary="Copy annotations from one datasource to another",
    description=(
        "Copies table and column annotations from "
        "(source_datasource_id, source_schema) to "
        "(destination_datasource_id, destination_schema). Table and column "
        "matching is case-insensitive by NAME; columns that don't exist on "
        "the destination are reported in `unmatched_columns` and skipped. "
        "By default, any destination table that already has annotations is "
        "left untouched (set `overwrite=true` to replace)."
    ),
)
async def copy_annotations(
    payload:          CopyAnnotationsRequest,
    background_tasks: BackgroundTasks,
    current_user:     CurrentUser,
    db:               DB,
) -> CopyAnnotationsResponse:
    try:
        result = await service.copy_annotations(
            source_datasource_id      = payload.source_datasource_id,
            source_schema             = payload.source_schema,
            destination_datasource_id = payload.destination_datasource_id,
            destination_schema        = payload.destination_schema,
            tenant_id                 = current_user["tenant_id"],
            overwrite                 = payload.overwrite,
            table_name_map            = payload.table_name_map,
            only_tables               = payload.only_tables,
            db                        = db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to copy annotations: {exc}")

    # Schedule per-table pgvector re-embeds AFTER the response is sent, so
    # M3 NL-to-SQL stays in sync with the freshly-copied annotations. Uses
    # the exact same background task machinery as put_table_annotations()
    # so behaviour on failure (log warning, don't error the request) is
    # identical.
    for tbl in result.pop("_tables_to_reindex", []):
        background_tasks.add_task(
            _reindex_table_after_annotation_save,
            datasource_id = payload.destination_datasource_id,
            schema_name   = payload.destination_schema,
            table_name    = tbl,
            tenant_id     = current_user["tenant_id"],
        )

    return CopyAnnotationsResponse(**result)