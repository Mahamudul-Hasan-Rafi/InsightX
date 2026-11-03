"""
api/app/modules/nl_query/router.py
───────────────────────────────────
FastAPI router for M3 — NL-to-SQL Generation.

Prefix:  /api/v1/nl-query
Tags:    ["M3 — NL to SQL"]

Endpoints:
  POST /{datasource_id}/query          — combined generate + execute (main flow)
  POST /{datasource_id}/generate       — generate SQL preview only
  POST /{datasource_id}/execute        — execute a previously-generated SQL
  POST /{datasource_id}/index          — build pgvector + AGE index for a schema
  GET  /{datasource_id}/history        — list recent queries for a datasource
  GET  /{datasource_id}/suggestions    — list distinct thumbs-up'd questions (chat empty-state)
  POST /{datasource_id}/feedback/{id}  — record thumbs-up/down on a result
  GET  /health                         — check Ollama availability + model status

All endpoints follow the exact same auth pattern as datasources/ and annotations/:
  - `current_user: dict = Depends(require_role(...))`
  - `db: DB`  (Annotated[AsyncSession, Depends(get_db)] from session.py)
"""

import logging
from typing import Annotated, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status

# Readable form of provider errors (see app/core/error_messages.py).
from app.core.error_messages import user_facing_error
from app.core.guards import get_data_clearance, get_allowed_tables, get_allowed_datasources, require_role
from app.modules.datasources.service import get_datasource_name
from app.db.session import get_db
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query import service
from app.modules.nl_query import llm_client
from app.modules.nl_query.schema_exploration.service import activity_details as schema_activity_details
from app.modules.notifications.activity_service import record_request_activity
from app.modules.nl_query.schemas import (
    ExecuteSQLRequest,
    ExecuteSQLResponse,
    FeedbackRequest,
    GenerateSQLRequest,
    GenerateSQLResponse,
    HistoryResponse,
    HistoryItem,
    IndexSchemaRequest,
    ColumnRetrievalRequest,
    IndexSchemaResponse,
    NLQueryRequest,
    NLQueryResponse,
    OllamaHealthResponse,
    SuggestedQuestion,
    SuggestedQuestionsResponse,
)

logger  = logging.getLogger(__name__)
router  = APIRouter()

# Type alias for the injected async DB session (mirrors all other routers)
DB = Annotated[AsyncSession, Depends(get_db)]


@router.post("/{datasource_id}/columns/retrieve", summary="Experimental M3 column retrieval")
async def retrieve_columns_endpoint(
    datasource_id: str, payload: ColumnRetrievalRequest, db: DB,
    current_user: dict = Depends(require_role("api:datasource:read")),
) -> dict:
    from app.core.config import settings
    from app.modules.nl_query.column_retrieval import retrieve_columns
    ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], db)
    allowed_datasources = get_allowed_datasources(current_user)
    if allowed_datasources is not None and ds_name not in allowed_datasources:
        raise HTTPException(status_code=403, detail="You don't have permission to access this datasource.")
    if not ds_name:
        raise HTTPException(status_code=404, detail="Datasource not found.")
    if not settings.m3_column_index_enabled:
        raise HTTPException(status_code=503, detail="M3 column index is disabled.")
    from app.modules.nl_query.retrieval_errors import RetrievalIndexUnavailable
    try:
        return await retrieve_columns(datasource_id, payload.schema_name, current_user["tenant_id"],
            payload.question, db, allowed_tables=get_allowed_tables(current_user, ds_name),
            top_k=payload.top_k, include_details=payload.include_details)
    except RetrievalIndexUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


# ──────────────────────────────────────────────────────────────────────────────
# Health / readiness
# ──────────────────────────────────────────────────────────────────────────────

@router.get(
    "/health",
    response_model=OllamaHealthResponse,
    summary="Check Ollama connectivity and model availability",
    description=(
        "Pings the local Ollama instance and lists which configured models are available. "
        "Use this to diagnose 'model not found' errors before running queries."
    ),
)
async def ollama_health():
    """Check if Ollama is running and the required models are pulled."""
    from app.core.config import settings

    available_models = await llm_client.list_available_models()
    reachable = available_models is not None
    model_names = available_models or []

    def _ready(model_name: str) -> bool:
        base = model_name.split(":")[0].lower()
        return any(base in m.lower() or m.lower().startswith(base) for m in model_names)

    return OllamaHealthResponse(
        ollama_reachable=reachable,
        available_models=model_names,
        sql_model=settings.ollama_sql_model,
        embed_model=settings.ollama_embed_model,
        narrative_model=settings.ollama_narrative_model,
        sql_model_ready=_ready(settings.ollama_sql_model),
        embed_model_ready=_ready(settings.ollama_embed_model),
    )


# ──────────────────────────────────────────────────────────────────────────────
# Main query endpoint — combined generate + execute
# ──────────────────────────────────────────────────────────────────────────────

@router.post(
    "/{datasource_id}/query",
    response_model=NLQueryResponse,
    status_code=status.HTTP_200_OK,
    summary="Run a natural language query (generate SQL + execute)",
    description=(
        "The primary M3 endpoint. Takes a plain-English question, selects relevant tables "
        "via pgvector semantic search, builds schema context from M2 annotations, "
        "generates SQL via local Ollama LLM, validates it with sqlglot, executes it on "
        "the target datasource, and returns results with a generated narrative.\n\n"
        "**Prerequisite:** run POST /{datasource_id}/index first to build the embedding index."
    ),
)
async def run_nl_query(
    datasource_id:    str,
    payload:          NLQueryRequest,
    db:               DB,
    background_tasks: BackgroundTasks,
    request:          Request,
    current_user:     dict = Depends(require_role("api:datasource:read")),
) -> NLQueryResponse:
    """Full NL-to-SQL pipeline in a single request."""
    try:
        # Datasource-scoped table access: resolve the datasource name first,
        # then derive the tables this user may touch WITHIN it.
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], db)
        result = await service.run_query(
            datasource_id=datasource_id,
            schema_name=payload.schema_name,
            question=payload.question,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_tables=get_allowed_tables(current_user, ds_name),
            clearance=get_data_clearance(current_user, ds_name),
            # feat:{ds}:read — consumed by the @schema-exploration node.
            allowed_datasources=get_allowed_datasources(current_user),
            # This route records the call itself, just below.
            audit_schema_exploration=False,
        )

        # M7 Story 116900 — activity trail. NOTE: this covers the REST surface
        # only. Chat-originated questions never reach run_query() — chat's
        # pipeline writes its own NLQueryHistory row — so they are logged
        # separately in chat/service.py. Both are needed for full coverage.
        record_request_activity(
            background_tasks,
            current_user=current_user,
            request=request,
            action="query_executed",
            resource_type="datasource",
            resource_id=datasource_id,
            details={
                "schema_name": payload.schema_name,
                "row_count":   result.get("row_count"),
                "exec_ms":     result.get("exec_ms"),
                "source":      "rest",
                **schema_activity_details(result.get("schema_exploration")),
            },
        )

        return NLQueryResponse(**result)

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except RuntimeError as exc:
        # Surface pipeline errors with 422 so the frontend can display them.
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        logger.exception("Unexpected error in run_nl_query")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=user_facing_error(exc),
        )


# ──────────────────────────────────────────────────────────────────────────────
# Two-step flow: generate preview → user edits → execute
# ──────────────────────────────────────────────────────────────────────────────

@router.post(
    "/{datasource_id}/generate",
    response_model=GenerateSQLResponse,
    summary="Generate SQL from NL (preview, no execution)",
    description=(
        "Generates SQL from a natural language question but does NOT execute it. "
        "Returns the SQL for user review and optional editing. "
        "Follow up with POST /{datasource_id}/execute to run the (possibly edited) SQL."
    ),
)
async def generate_sql_preview(
    datasource_id: str,
    payload:       GenerateSQLRequest,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> GenerateSQLResponse:
    """Generate SQL without executing it — for the review step."""
    try:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], db)
        result = await service.generate_sql_preview(
            datasource_id=datasource_id,
            schema_name=payload.schema_name,
            question=payload.question,
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_tables=get_allowed_tables(current_user, ds_name),
            clearance=get_data_clearance(current_user, ds_name),
        )
        return GenerateSQLResponse(**result)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        logger.exception("Error in generate_sql_preview")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=user_facing_error(exc))


@router.post(
    "/{datasource_id}/execute",
    response_model=ExecuteSQLResponse,
    summary="Execute a previously-generated (optionally edited) SQL",
    description=(
        "Executes a SQL statement returned by POST /{datasource_id}/generate. "
        "The user may have edited the SQL — it is re-validated before execution. "
        "Only SELECT statements are permitted."
    ),
)
async def execute_sql(
    datasource_id: str,
    payload:       ExecuteSQLRequest,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> ExecuteSQLResponse:
    """Execute a previously-generated (and optionally user-edited) SQL statement."""
    try:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], db)
        result = await service.execute_confirmed_sql(
            query_id=payload.query_id,
            sql=payload.sql,
            datasource_id=datasource_id,
            schema_name="",   # schema_name not needed for execute — already baked into SQL
            tenant_id=current_user["tenant_id"],
            user_id=current_user["id"],
            db=db,
            allowed_tables=get_allowed_tables(current_user, ds_name),
            clearance=get_data_clearance(current_user, ds_name),
        )
        return ExecuteSQLResponse(**result)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        logger.exception("Error in execute_sql")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=user_facing_error(exc))


# ──────────────────────────────────────────────────────────────────────────────
# Schema indexing (offline step — must run before /query)
# ──────────────────────────────────────────────────────────────────────────────

@router.post(
    "/{datasource_id}/index",
    response_model=IndexSchemaResponse,
    status_code=status.HTTP_200_OK,
    summary="Build pgvector embeddings + AGE graph for a schema",
    description=(
        "Reads all table annotations and column annotations from M2 for the given schema, "
        "embeds them with nomic-embed-text (via Ollama), and stores vectors in "
        "m3_table_embeddings for fast semantic table selection. "
        "Also rebuilds the Apache AGE schema graph from table_relationships. "
        "This must be run at least once before POST /{datasource_id}/query can work. "
        "Re-run after annotation updates to keep the index fresh."
    ),
)
async def index_schema(
    datasource_id:   str,
    payload:         IndexSchemaRequest,
    background_tasks: BackgroundTasks,
    db:              DB,
    current_user:    dict = Depends(require_role("api:datasource:read")),
) -> IndexSchemaResponse:
    """
    Index a schema's annotations into pgvector + Apache AGE.

    Runs synchronously (within the request).  For very large schemas (1000+
    annotated tables) consider moving to a BackgroundTask — but for typical
    enterprise schemas (100-500 tables) synchronous is fine and gives
    immediate feedback.
    """

    # ── C1 — invalidate the result cache, but only if anything CHANGED ──────
    # A re-index that rebuilds embeddings or the AGE join graph changes both
    # the tables retrieved for a question and the join paths shown to the
    # model, so every cached answer predates it and must go.
    #
    # This used to run unconditionally, BEFORE indexing. That was harmless
    # while indexing always did work, but the chat page calls this endpoint on
    # every datasource+schema selection and indexing is now incremental — so
    # an unconditional bump would discard every cached answer for the
    # datasource on a run that did nothing at all, cancelling out the saving.
    # Moved after the index and gated on real work.
    from app.modules.nl_query.result_cache import (
        bump_context_version, get_cache as get_result_cache,
    )

    try:
        result = await service.index_schema(
            datasource_id=datasource_id,
            schema_name=payload.schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
            force=payload.force,
        )
        if result.get("reembedded_tables", 0) or result.get("evicted_tables", 0):
            get_result_cache().invalidate_datasource(datasource_id, payload.schema_name)
            await bump_context_version(datasource_id, db)
        return IndexSchemaResponse(
            datasource_id=datasource_id,
            schema_name=payload.schema_name,
            **result,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        logger.exception("Error indexing schema")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=user_facing_error(exc))


# ──────────────────────────────────────────────────────────────────────────────
# History
# ──────────────────────────────────────────────────────────────────────────────

@router.get(
    "/{datasource_id}/history",
    response_model=HistoryResponse,
    summary="List recent NL queries for a datasource",
    description="Returns the N most recent NL queries for audit and debugging.",
)
async def get_history(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
    limit:         int = Query(20, ge=1, le=100, description="Max items to return"),
) -> HistoryResponse:
    """Recent query history for a datasource."""
    items = await service.get_query_history(
        datasource_id=datasource_id,
        tenant_id=current_user["tenant_id"],
        limit=limit,
        db=db,
    )
    return HistoryResponse(items=[HistoryItem(**i) for i in items], count=len(items))


@router.get(
    "/{datasource_id}/suggestions",
    response_model=SuggestedQuestionsResponse,
    summary="List distinct, previously thumbs-up'd questions for chat empty-state suggestions",
    description=(
        "Returns up to `limit` distinct questions on this datasource/schema "
        "that a user explicitly marked correct (thumbs-up), most recent "
        "first — for populating 'suggested prompt' cards with real, "
        "validated queries instead of generic hardcoded examples."
    ),
)
async def get_suggestions(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
    schema_name:   str = Query(..., min_length=1, max_length=30),
    limit:         int = Query(4, ge=1, le=20, description="Max items to return"),
) -> SuggestedQuestionsResponse:
    """Distinct previously-successful (thumbs-up'd) questions, most recent first."""
    items = await service.get_suggested_questions(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=current_user["tenant_id"],
        limit=limit,
        db=db,
    )
    return SuggestedQuestionsResponse(items=[SuggestedQuestion(**i) for i in items])


# ──────────────────────────────────────────────────────────────────────────────
# Feedback
# ──────────────────────────────────────────────────────────────────────────────

@router.post(
    "/{datasource_id}/feedback/{query_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Record thumbs-up/down on a query result",
    description=(
        "Records whether a query result was correct. "
        "Correct results (is_correct=True) are candidates for few-shot training examples."
    ),
)
async def record_feedback(
    datasource_id: str,
    query_id:      str,
    payload:       FeedbackRequest,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> None:
    """Record user feedback on a query result."""
    try:
        await service.record_feedback(
            query_id=query_id,
            is_correct=payload.is_correct,
            tenant_id=current_user["tenant_id"],
            db=db,
            user_id=current_user["id"],
            reasons=list(payload.reasons),
            comment=payload.comment,
        )
    except PermissionError as exc:
        # Oracle (and potentially other engines) raise Python's PermissionError
        # when the connecting user lacks SELECT privilege on the queried tables.
        # This is distinct from a SQL error and maps to HTTP 403 so the analyst
        # knows to contact their DBA, not re-phrase the question.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except Exception as exc:
        logger.exception("Unexpected error in run_nl_query")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=user_facing_error(exc),
        )
