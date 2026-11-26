"""
app/modules/code_domains/router.py
──────────────────────────────────
Prefix: /api/v1/code-domains
Tags:   ["M3 — Value Grounding"]

  GET    /{ds}/table-options?schema_name=       live tables a lookup may be declared on
  GET    /{ds}/sources                          list declared lookup sources
  POST   /{ds}/sources                          declare one (validated live) (edit)
  PATCH  /{ds}/sources/{source_id}              replace its structure hints  (edit)
  DELETE /{ds}/sources/{source_id}              remove one + domains + row notes (edit)
  GET    /{ds}/data?schema_name&table&...       TOAD-like page of a DECLARED table
  GET    /{ds}/sources/{source_id}/rows         row annotations (incl. stale)
  PUT    /{ds}/sources/{source_id}/rows         annotate one row        (edit)
  POST   /{ds}/sources/{source_id}/rows/generate  AI-suggest notes for every row
                                                (SSE; drafts only, writes nothing) (generate)
  DELETE /{ds}/sources/{source_id}/rows/{hash}  remove a row annotation (edit)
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

import json
import logging
from typing import Annotated, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import async_jobs
from app.core.async_jobs import JobAccepted, JobStatus
from app.core.guards import get_allowed_datasources, get_allowed_tables, get_data_clearance, require_role
from app.db.session import AsyncSessionLocal, get_db
from app.modules.code_domains import data_browser, declarations, indexer, row_annotations, row_generation, service
from app.modules.code_domains.schemas import (
    ApproveLabelRequest,
    CodeDomainItem,
    CodeDomainListResponse,
    CodeLookupSourceCreate,
    CodeLookupSourceResponse,
    CodeLookupSourceUpdate,
    DataPageResponse,
    GenerateRowAnnotationsRequest,
    IndexCodeDomainsResponse,
    RowAnnotationItem,
    RowAnnotationUpsert,
    TableOptionsResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()

DB          = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[dict, Depends(require_role("api:datasource:read"))]
EditPerm    = Annotated[dict, Depends(require_role("feat:annotation:edit"))]
# Same role as the column-level "Generate with AI" (annotations router): it
# decides who may send table contents to the configured annotation model.
GeneratePerm = Annotated[dict, Depends(require_role("feat:annotation:generate"))]


async def _require_datasource_access(current_user: dict, datasource_id: str) -> Optional[str]:
    """
    403 unless the caller holds feat:{datasource_name}:read (or is
    unrestricted). Returns the datasource name, which table-level scoping
    (get_allowed_tables) needs.
    """
    async with AsyncSessionLocal() as _db:
        from app.modules.datasources.service import get_datasource_name
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed = get_allowed_datasources(current_user)
    if allowed is not None and (not ds_name or ds_name not in allowed):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You don't have permission to access this datasource.")
    return ds_name


def _require_table_access(current_user: dict, ds_name: Optional[str], table_name: str) -> None:
    """
    Table-level scoping for anything that reads a lookup table's ROWS. None
    from get_allowed_tables is the unrestricted (admin) sentinel.
    """
    allowed = get_allowed_tables(current_user, ds_name)
    if allowed is not None and table_name.upper() not in {t.upper() for t in allowed}:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"You don't have permission to access table {table_name}.")


def _live_failure(exc: Exception, what: str) -> HTTPException:
    """A target-database failure is a 502 with a readable cause, never a 500."""
    logger.warning("%s failed: %s", what, exc)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, f"{what} failed: {type(exc).__name__}: {str(exc)[:200]}")


def _not_found_or_bad(exc: ValueError) -> HTTPException:
    msg = str(exc)
    if "already exists" in msg or "already declared" in msg:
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


@router.get("/{datasource_id}/table-options", response_model=TableOptionsResponse)
async def table_options(datasource_id: str, db: DB, current_user: CurrentUser,
                        schema_name: str = Query(..., min_length=1, max_length=255)):
    """Live tables of the schema the caller may see — feeds the declare dropdown."""
    ds_name = await _require_datasource_access(current_user, datasource_id)
    try:
        tables = await declarations.list_table_options(
            datasource_id, current_user["tenant_id"], schema_name,
            get_allowed_tables(current_user, ds_name), db,
        )
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    except Exception as exc:  # noqa: BLE001 — target DB unreachable / slow
        raise _live_failure(exc, "Reading the schema")
    return {"tables": tables}


@router.post("/{datasource_id}/sources", response_model=CodeLookupSourceResponse,
             status_code=status.HTTP_201_CREATED)
async def create_source(datasource_id: str, payload: CodeLookupSourceCreate, db: DB,
                        current_user: CurrentUser, _edit: EditPerm):
    ds_name = await _require_datasource_access(current_user, datasource_id)
    try:
        # Only a table that EXISTS live may be declared; names are canonicalised.
        payload.table_name = await declarations.validate_declaration(
            payload, datasource_id=datasource_id, tenant_id=current_user["tenant_id"],
            schema_name=payload.schema_name, table_name=payload.table_name,
            allowed_tables=get_allowed_tables(current_user, ds_name), db=db,
        )
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    except Exception as exc:  # noqa: BLE001
        raise _live_failure(exc, "Checking the table against the database")
    try:
        result = await service.create_source(
            datasource_id, current_user["tenant_id"], current_user["id"],
            payload, db,
        )
        await db.commit()
        return result
    except ValueError as exc:
        raise _not_found_or_bad(exc)


@router.patch("/{datasource_id}/sources/{source_id}", response_model=CodeLookupSourceResponse)
async def update_source(datasource_id: str, source_id: str, payload: CodeLookupSourceUpdate, db: DB,
                        current_user: CurrentUser, _edit: EditPerm):
    """Replace the structure hints of a declaration (the table stays the same)."""
    ds_name = await _require_datasource_access(current_user, datasource_id)
    try:
        src = await service.get_source(datasource_id, source_id, current_user["tenant_id"], db)
        await declarations.validate_declaration(
            payload, datasource_id=datasource_id, tenant_id=current_user["tenant_id"],
            schema_name=src.schema_name, table_name=src.table_name,
            allowed_tables=get_allowed_tables(current_user, ds_name), db=db,
        )
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    except Exception as exc:  # noqa: BLE001
        raise _live_failure(exc, "Checking the table against the database")
    result, changed = await service.update_source(datasource_id, source_id, current_user["tenant_id"], payload, db)
    if changed:
        data_browser.forget_columns(datasource_id)
        await service.invalidate_grounding_cache(datasource_id, db)
    await db.commit()
    return result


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

@router.post("/{datasource_id}/index",
             status_code=status.HTTP_202_ACCEPTED,
             response_model=JobAccepted,
             summary="Start code-domain indexing for a schema",
             description=(
                 "Returns 202 with a job id; poll GET /{datasource_id}/jobs/{job_id} "
                 "for progress and the final summary. This used to run inside the "
                 "request, capping a run at whatever the browser would wait for "
                 "(10 minutes) even on runs the server would have completed."
             ))
async def index_domains(datasource_id: str, background_tasks: BackgroundTasks,
                        db: DB, current_user: CurrentUser, _edit: EditPerm,
                        schema_name: str = Query(..., min_length=1, max_length=255)):
    await _require_datasource_access(current_user, datasource_id)
    tenant_id = current_user["tenant_id"]

    # Idempotent button -- see the matching guard in knowledge_graph/router.py.
    existing = await async_jobs.find_unfinished(
        tenant_id=tenant_id, job_type=async_jobs.JOB_CODE_DOMAIN_INDEX,
        datasource_id=datasource_id, schema_name=schema_name, db=db,
    )
    if existing is not None:
        return JobAccepted(job_id=existing.job_id, status=existing.status, reused=True)

    job_id = await async_jobs.create_job(
        tenant_id=tenant_id, job_type=async_jobs.JOB_CODE_DOMAIN_INDEX,
        datasource_id=datasource_id, schema_name=schema_name,
        created_by=current_user.get("sub"), db=db,
    )
    # Explicit: the client may poll before get_db()'s teardown commit lands.
    await db.commit()

    async def work(session: AsyncSession) -> dict:
        await async_jobs.set_progress(job_id, f"Indexing lookup sources in {schema_name}")
        try:
            summary = await indexer.index_code_domains(
                datasource_id, schema_name, tenant_id, session,
            )
        except Exception:
            # index_code_domains() commits per source, so a failure can still
            # have landed domains. Bump the grounding cache regardless, or
            # those committed changes keep being answered from a stale cached
            # context until the next successful run. Then re-raise so
            # run_in_background records the failure on the job row.
            await session.rollback()
            await service.invalidate_grounding_cache(datasource_id, session)
            await session.commit()
            raise
        if summary["embedded"] or summary["deleted"] or summary["rows_embedded"] or summary["rows_stale"]:
            await service.invalidate_grounding_cache(datasource_id, session)
        return summary

    background_tasks.add_task(async_jobs.run_in_background, job_id, work)
    logger.info("Code-domain index job %s queued for %s/%s", job_id, datasource_id, schema_name)
    return JobAccepted(job_id=job_id, status="queued")


@router.get("/{datasource_id}/jobs/{job_id}",
            response_model=JobStatus,
            summary="Poll a code-domain index run started by POST /index",
            description=(
                "Terminal when `terminal` is true: `result` then holds the same "
                "IndexCodeDomainsResponse summary the endpoint used to return "
                "synchronously, or `error` holds a short reason."
            ))
async def index_job(datasource_id: str, job_id: str, db: DB, current_user: CurrentUser) -> JobStatus:
    await _require_datasource_access(current_user, datasource_id)
    job = await async_jobs.get_job(
        job_id=job_id, tenant_id=current_user["tenant_id"], db=db,
    )
    # One 404 for every miss, so the response never distinguishes "not yours"
    # from "not there".
    if (
        job is None
        or job.job_type != async_jobs.JOB_CODE_DOMAIN_INDEX
        or not async_jobs.same_datasource(job.datasource_id, datasource_id)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Index job not found")
    return job


# ── Domains ──────────────────────────────────────────────────────────────────

@router.get("/{datasource_id}/domains", response_model=CodeDomainListResponse)
async def list_domains(
    datasource_id: str, db: DB, current_user: CurrentUser,
    schema_name: str = Query(..., min_length=1, max_length=255),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    search: Optional[str] = Query(None, max_length=200),
    full_values: bool = Query(False),
    domain_kind: Optional[str] = Query(None, pattern="^(category|hierarchy)$"),
):
    await _require_datasource_access(current_user, datasource_id)
    try:
        return await service.list_domains(datasource_id, current_user["tenant_id"], schema_name, db,
                                          limit=limit, offset=offset, search=search, full_values=full_values,
                                          domain_kind=domain_kind)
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


# ── Row data + row annotations (0026) ─────────────────────────────────────────

@router.get("/{datasource_id}/data", response_model=DataPageResponse)
async def browse_data(
    datasource_id: str, db: DB, current_user: CurrentUser,
    schema_name: str = Query(..., min_length=1, max_length=255),
    table: str = Query(..., min_length=1, max_length=255),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=data_browser.MAX_PAGE_ROWS),
    sort: Optional[str] = Query(None, max_length=255),
    order: str = Query("asc", pattern="^(asc|desc)$"),
    filter_column: Optional[str] = Query(None, max_length=255),
    filter_text: Optional[str] = Query(None, max_length=data_browser.FILTER_TEXT_MAX),
    apply_filters: bool = Query(True),
):
    """
    One page of a DECLARED lookup table (undeclared -> 404), governed for the
    caller: restricted columns are not selected, confidential/PII masked.
    Each row carries its stored annotation, if any.
    """
    ds_name = await _require_datasource_access(current_user, datasource_id)
    tenant_id = current_user["tenant_id"]
    try:
        src = await service.get_source_by_table(datasource_id, schema_name, table, tenant_id, db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    _require_table_access(current_user, ds_name, src.table_name)
    try:
        from app.modules.datasources.service import get_datasource_runtime_config
        config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
        config["schema_name"] = schema_name
        page = await data_browser.browse(
            config=config, schema_name=schema_name, source=service.source_view(src),
            tenant_id=tenant_id, clearance=get_data_clearance(current_user, ds_name), db=db,
            offset=offset, limit=limit, sort=sort, descending=(order == "desc"),
            filter_column=filter_column, filter_text=filter_text, apply_filters=apply_filters,
        )
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    except Exception as exc:  # noqa: BLE001 — target DB unreachable / slow
        raise _live_failure(exc, "Reading the table")
    notes = await row_annotations.annotations_by_hash(
        str(src.id), [r["row_key_hash"] for r in page["rows"]], db,
    )
    for r in page["rows"]:
        r["annotation"] = notes.get(r["row_key_hash"])
    return page


@router.get("/{datasource_id}/sources/{source_id}/rows", response_model=list[RowAnnotationItem])
async def list_row_annotations(datasource_id: str, source_id: str, db: DB, current_user: CurrentUser):
    ds_name = await _require_datasource_access(current_user, datasource_id)
    try:
        src = await service.get_source(datasource_id, source_id, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    _require_table_access(current_user, ds_name, src.table_name)
    return await row_annotations.list_row_annotations(str(src.id), current_user["tenant_id"], db)


@router.put("/{datasource_id}/sources/{source_id}/rows", response_model=RowAnnotationItem)
async def upsert_row_annotation(datasource_id: str, source_id: str, payload: RowAnnotationUpsert, db: DB,
                                current_user: CurrentUser, _edit: EditPerm):
    """Annotate one row. The row is re-read live by its key before anything is stored."""
    ds_name = await _require_datasource_access(current_user, datasource_id)
    try:
        src = await service.get_source(datasource_id, source_id, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    _require_table_access(current_user, ds_name, src.table_name)
    try:
        item = await row_annotations.upsert_row_annotation(
            datasource_id=datasource_id, source=service.source_view(src),
            tenant_id=current_user["tenant_id"], user_id=current_user["id"],
            row_key=payload.row_key, annotation=payload.annotation, synonyms=payload.synonyms, db=db,
        )
    except LookupError as exc:
        # The grid is stale (row changed / key changed) — the client reloads.
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    except Exception as exc:  # noqa: BLE001 — target DB / embedder failure
        raise _live_failure(exc, "Saving the row annotation")
    await service.invalidate_grounding_cache(datasource_id, db)
    await db.commit()
    return item


@router.post("/{datasource_id}/sources/{source_id}/rows/generate")
async def generate_row_annotations(datasource_id: str, source_id: str,
                                   payload: GenerateRowAnnotationsRequest, db: DB,
                                   current_user: CurrentUser, _gen: GeneratePerm) -> StreamingResponse:
    """
    Stream AI-suggested annotations for the declared table's rows (SSE:
    start, row, progress, warning, done, error). WRITES NOTHING — the grid
    shows each suggestion as a draft and saves the kept ones through the
    ordinary PUT above. Access is checked here, before streaming starts, so a
    403/404 is a real HTTP status rather than an `error` event.
    """
    ds_name = await _require_datasource_access(current_user, datasource_id)
    try:
        src = await service.get_source(datasource_id, source_id, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    _require_table_access(current_user, ds_name, src.table_name)

    async def event_stream():
        # Own session inside the generator: the request session is torn down
        # as soon as this function returns the StreamingResponse.
        async for event, data in row_generation.generate_row_annotations(
            datasource_id=datasource_id, source_id=source_id,
            tenant_id=current_user["tenant_id"], overwrite=payload.overwrite,
            apply_filters=payload.apply_filters,
        ):
            yield f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.delete("/{datasource_id}/sources/{source_id}/rows/{row_key_hash}",
               status_code=status.HTTP_204_NO_CONTENT)
async def delete_row_annotation(datasource_id: str, source_id: str, row_key_hash: str, db: DB,
                                current_user: CurrentUser, _edit: EditPerm):
    ds_name = await _require_datasource_access(current_user, datasource_id)
    try:
        src = await service.get_source(datasource_id, source_id, current_user["tenant_id"], db)
    except ValueError as exc:
        raise _not_found_or_bad(exc)
    _require_table_access(current_user, ds_name, src.table_name)
    if not await row_annotations.delete_row_annotation(str(src.id), row_key_hash, current_user["tenant_id"], db):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Row annotation not found")
    await service.invalidate_grounding_cache(datasource_id, db)
    await db.commit()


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
