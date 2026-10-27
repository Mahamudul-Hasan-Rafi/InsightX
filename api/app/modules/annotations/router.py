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
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import (
    APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Response,
    UploadFile, status,
)
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.guards import get_allowed_datasources, get_allowed_tables, require_role
# FIX: import AsyncSessionLocal (the sessionmaker instance), not async_session_factory.
# AsyncSessionLocal is defined in session.py as:
#   AsyncSessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, ...)
from app.db.session import AsyncSessionLocal, get_db
from app.modules.annotations import service
from app.modules.datasources.service import get_datasource_name
from app.modules.annotations import comment_import, deviation_detector, service, transfer_service
from app.modules.annotations.schemas import (
    ANNOTATION_EXPORT_FORMAT,
    SUPPORTED_IMPORT_VERSIONS,
    AnnotationExport,
    ColumnCommentImportRequest,
    ColumnCommentImportResponse,
    ColumnCommentPreviewRequest,
    ColumnCommentPreviewResponse,
    ImportTableAnnotationsResponse,
    DeviationReport,
    DriftSummaryResponse,
    GenerateAnnotationsRequest,
    ImportAnnotationsResponse,
    MarkReviewedPayload,
    MarkReviewedResponse,
    ReconcileResponse,
    RelationshipCreatePayload,
    RelationshipJoinRulePatch,
    RelationshipListResponse,
    RelationshipResponse,
    TableAnnotationPutPayload,
    TableAnnotationResponse,
)

logger = logging.getLogger(__name__)

CurrentUser = Annotated[dict, Depends(require_role("api:datasource:read"))]
DB          = Annotated[AsyncSession, Depends(get_db)]

# Gates every WRITE endpoint below (save annotations, relationships, delete
# stale metadata, reconcile) on top of CurrentUser's coarse read check and
# _require_table_access's per-table visibility check. NOT auto-provisioned by
# keycloak_roles.py — same as feat:annotation:generate below, it must be
# created and assigned manually in Keycloak. insightx-admin bypasses it
# automatically (require_role()'s own admin bypass). Until this role exists
# for a given tenant/user, only insightx-admin can write annotations —
# assign feat:annotation:edit to whichever non-admin users should keep
# editing after this gate went in.
EditPerm = Annotated[dict, Depends(require_role("feat:annotation:edit"))]

router = APIRouter()


async def _require_datasource_access(current_user: dict, datasource_id: str) -> None:
    """
    Raise 403 unless the caller may use ``datasource_id`` at all — i.e. holds
    ``feat:{datasource_name}:read`` (or is unrestricted / insightx-admin).

    The SCHEMA-scoped routes below (relationships, detect-deviations, reconcile,
    drift-summary) have no single ``table_name``, so _require_table_access does
    not apply to them — and they previously applied no fine-grained check at
    all, gating only on the coarse ``api:datasource:read`` role. That let any
    authenticated holder of that role enumerate and MUTATE annotation metadata
    for a datasource they hold no grant on.

    This is the same check ``datasources/router.py::list_datasources`` already
    performs, and it reads the same auto-provisioned ``feat:{name}:read`` roles
    — so a caller who can see a datasource in the list can also use it here.
    """
    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed = get_allowed_datasources(current_user)
    # `allowed is None` = unrestricted. A falsy ds_name for a restricted caller
    # is deny-by-default, matching get_allowed_tables' documented behaviour.
    if allowed is not None and (not ds_name or ds_name not in allowed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to access this datasource.",
        )


async def _require_table_access(current_user: dict, datasource_id: str, table_name: str) -> None:
    """
    Raise 403 unless the caller may read ``table_name`` WITHIN ``datasource_id``
    — i.e. holds ``{datasource_name}:table:{table_name}:read`` (or is
    unrestricted / insightx-admin).

    Resolves the datasource name in a short-lived session so access is scoped to
    the correct datasource; the same table name in another datasource does not
    grant access here.

    THIS GATES VISIBILITY ONLY — which tables a caller may see/target. It says
    nothing about whether they may MODIFY what they see. Every mutating
    endpoint below additionally requires ``feat:annotation:edit`` (see
    _EditPerm) — the same "two separate authorization checks, both required"
    split /generate already established: a table:read-only caller (e.g. a
    reviewer holding only the roles from the Keycloak screenshot this was
    written against) can browse every permitted table's annotations but 403s
    on every write, since they hold table:read grants but not the edit role.
    """
    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed = get_allowed_tables(current_user, ds_name)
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
    from app.modules.nl_query.result_cache import (
        bump_context_version, get_cache as get_result_cache,
    )

    # ── C1 — invalidate the result cache ────────────────────────────────────
    # An annotation change alters the DDL the model is shown: column
    # descriptions, and via B3 the types and key flags, all feed
    # build_schema_context(). Every cached answer was produced from the OLD
    # context, so serving one now would return a number generated from a schema
    # description that no longer exists.
    #
    # Scoped to THIS datasource+schema, not global. Two different questions:
    # which TABLES a change affects is unknowable from the key (a cached answer
    # may join several, and the key records only question + scope), but which
    # DATASOURCE it affects is precisely known. Editing an HR annotation must
    # not discard EKYC's cached answers — nothing about HR changes EKYC's DDL.
    #
    # Done FIRST, before the re-embed: the invalidation must happen even if the
    # Ollama embedding call below fails, since the annotation itself is already
    # committed regardless.
    get_result_cache().invalidate_datasource(datasource_id, schema_name)

    # AsyncSessionLocal() creates a new async session with autoclose context manager.
    async with AsyncSessionLocal() as db:
        # Version bump carries the invalidation to the OTHER uvicorn workers,
        # whose in-process caches this request never touched, and stops an
        # in-flight query from writing its (now stale) result back afterwards.
        await bump_context_version(datasource_id, db)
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


async def _reindex_schema_after_reconcile(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    reason:        str = "reconcile",
) -> None:
    """
    Background task: full schema-wide re-embed after /reconcile.

    Unlike _reindex_table_after_annotation_save (single-table, used by the
    manual "Save annotations" PUT flow above — left untouched), reconcile can
    touch many tables at once (new/dropped tables, retyped columns across the
    schema), so it triggers the full context_builder.index_schema() instead
    of index_single_table(). Same session/failure-handling pattern as above.
    """
    from app.modules.nl_query.context_builder import index_schema
    from app.modules.nl_query.result_cache import (
        bump_context_version, get_cache as get_result_cache,
    )

    # A reconcile changes the DDL the model is shown — new stub columns, tables
    # newly marked stale — so every cached answer predates it. These two calls
    # were missing here while the annotation-save path above has always had
    # them, which meant a reconcile left the cache serving pre-reconcile
    # context until TTL. Same first-then-index ordering as that path: the
    # reconcile is already committed, so the invalidation must happen even if
    # the embedding call below fails.
    get_result_cache().invalidate_datasource(datasource_id, schema_name)

    async with AsyncSessionLocal() as db:
        await bump_context_version(datasource_id, db)
        try:
            result = await index_schema(
                datasource_id=datasource_id,
                schema_name=schema_name,
                tenant_id=tenant_id,
                db=db,
            )
            await db.commit()
            logger.info(
                "Background full-schema re-index OK after %s: %s (datasource=%s): %s",
                reason, schema_name, datasource_id, result,
            )
        except Exception as exc:
            await db.rollback()
            logger.warning(
                "Background full-schema re-index FAILED after %s for %s (datasource=%s): %s",
                reason, schema_name, datasource_id, exc,
            )


async def _reindex_schema_after_import(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
) -> None:
    """
    Background task: full schema-wide re-embed after an annotation import.

    `force=True` IS NOT DEFENSIVE — the feature is broken without it.
    index_schema gates the AGE join-graph rebuild on
    `if force or pending or evicted:`. An import that carried only
    relationships changes no table's document text, so `pending` is empty,
    `evicted` is zero, and the imported joins would never reach the graph the
    query path actually walks. The import would report success and deliver
    nothing. (tests/test_index_freshness.py pins that gate.)

    Two more reasons the same flag is load-bearing:
      - Nothing else will pick the import up. ensure_index_fresh re-embeds
        inline only when the index is completely empty; a merely incomplete one
        logs "partial" indefinitely.
      - An imported `restricted` tag filters and masks immediately at query time
        (governance is loaded live per request), but the column name stays
        inside the stored m3_table_embeddings.embedded_text until that table is
        re-embedded.
    """
    from app.modules.nl_query.context_builder import index_schema
    from app.modules.nl_query.result_cache import (
        bump_context_version, get_cache as get_result_cache,
    )

    # Before the try, for the same reason the annotation-save path does it: the
    # imported rows are already committed, so a stale cache must be cleared even
    # if the embedding call fails. bump_context_version carries the invalidation
    # to the other uvicorn workers, whose in-process caches this never touched.
    get_result_cache().invalidate_datasource(datasource_id, schema_name)

    async with AsyncSessionLocal() as db:
        await bump_context_version(datasource_id, db)
        try:
            result = await index_schema(
                datasource_id=datasource_id,
                schema_name=schema_name,
                tenant_id=tenant_id,
                db=db,
                force=True,
            )
            await db.commit()
            logger.info(
                "Background re-index OK after annotation import: %s (datasource=%s): %s",
                schema_name, datasource_id, result,
            )
        except Exception as exc:
            await db.rollback()
            logger.warning(
                "Background re-index FAILED after annotation import for %s "
                "(datasource=%s): %s",
                schema_name, datasource_id, exc,
            )


def _content_disposition(filename: str) -> dict[str, str]:
    """
    Attachment header for the export endpoint.

    filename* (RFC 5987) alongside plain filename= so a name containing
    non-ASCII survives — build_export_filename() already strips characters that
    would break header parsing, but a UTF-8 datasource name keeps its accents
    this way. Same shape as insights/router.py's own copy; duplicated rather
    than imported, since reaching across modules for another router's private
    helper is not a pattern this codebase uses.

    NOTE the browser cannot read this header cross-origin: main.py's
    CORSMiddleware sets no `expose_headers`, and Content-Disposition is not
    CORS-safelisted. The frontend therefore builds its own filename. This header
    is still correct and load-bearing for anyone hitting the URL directly.
    """
    ascii_name = filename.encode("ascii", errors="replace").decode("ascii")
    return {
        "Content-Disposition":
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    }


async def _read_annotation_upload(file: UploadFile) -> AnnotationExport:
    """
    Read and validate an uploaded annotation export — shared by the schema and
    the single-table import so the two can never disagree on what a valid file
    is. Raises HTTPException (400 / 413 / 422) for anything unusable.
    """
    if not file.filename or Path(file.filename).suffix.lower() != ".json":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Import expects a .json file produced by the export endpoint.",
        )

    raw = await file.read()
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the {settings.max_upload_size_mb} MB limit",
        )
    # Never written to disk, unlike /datasources/upload: this payload is
    # consumed entirely in-process, and annotation text routinely describes PII
    # columns. Leaving a copy in the upload directory would create an unmanaged
    # second copy of the data dictionary.

    try:
        document = AnnotationExport.model_validate_json(raw)
    except ValidationError as exc:
        # include_input=False is load-bearing, not tidiness. On malformed JSON
        # pydantic reports the offending value, and here that value is the raw
        # uploaded BYTES — which FastAPI then cannot serialise into the 422
        # body, turning a clean validation error into a 500. It also keeps the
        # file's contents out of an error payload, which matters when the file
        # describes PII columns.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "This file is not a valid annotation export.",
                "errors": exc.errors(
                    include_input=False, include_url=False, include_context=False,
                )[:20],
            },
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not read this file as JSON.",
        )

    if document.format != ANNOTATION_EXPORT_FORMAT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"This is not an InsightX annotation export "
                f"(found format {document.format!r})."
            ),
        )
    if document.format_version not in SUPPORTED_IMPORT_VERSIONS:
        # Never best-effort-parse an unknown version. A future format that
        # renamed a field would otherwise import hundreds of blank columns and
        # report success.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"This file is format version {document.format_version}; this "
                f"server reads {sorted(SUPPORTED_IMPORT_VERSIONS)}. Upgrade "
                f"InsightX, or re-export from a matching version."
            ),
        )
    return document


async def _probe_live_schema(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    wanted_tables: set[str],
) -> tuple[set[str] | None, dict[str, set[str]] | None, list[str]]:
    """
    Ask the TARGET database which of the file's tables and columns actually
    exist, so an import cannot write annotations for things that are not there.

    This is the guard against recreating the phantom-table incident, where
    annotations for tables that no longer existed sat in the dictionary and
    poisoned NL-to-SQL retrieval until someone noticed.

    Cost scales with the FILE, not the schema: only tables the file names and
    that exist live get a column inspection. Importing 12 curated tables into a
    118-table Oracle schema costs one schema call plus 12 column calls, not the
    full ~18s drift scan.

    NEVER RAISES. `(None, None, [warning])` means "could not check" — a good
    file must not be blocked behind an unreachable database, and the caller
    reports the degraded state rather than hiding it.
    """
    from app.modules.datasources.schema_inspector import (
        discover_schema, inspect_table_columns,
    )
    from app.modules.datasources.service import get_datasource_runtime_config

    try:
        async with AsyncSessionLocal() as _db:
            config = await get_datasource_runtime_config(datasource_id, tenant_id, _db)

        discovered = await discover_schema(config, schema_name)
        namespaces = [
            ns for ns in (discovered.get("namespaces") or [])
            if ns.get("name") == schema_name
        ]
        if not namespaces:
            return None, None, [
                f"Schema {schema_name!r} was not found in the target database, so "
                f"nothing could be checked against the live schema."
            ]
        ns = namespaces[0]
        live_tables = {
            obj["name"]
            for key in ("tables", "views")
            for obj in (ns.get(key) or [])
            if obj.get("name")
        }

        live_columns: dict[str, set[str]] = {}
        for table in sorted(wanted_tables & live_tables):
            try:
                cols = await inspect_table_columns(config, schema_name, table)
                live_columns[table] = {c["name"] for c in cols if c.get("name")}
            except Exception as exc:
                # One unreadable table must not void the whole check. Omitting
                # it from live_columns means "columns unknown here", and the
                # importer then judges only the table, not its columns.
                logger.warning(
                    "Could not inspect columns of %s.%s during import (non-fatal): %s",
                    schema_name, table, exc,
                )
        return live_tables, live_columns, []
    except Exception as exc:
        logger.warning(
            "Live-schema probe failed for ds=%s schema=%s (non-fatal): %s",
            datasource_id, schema_name, exc,
        )
        return None, None, [
            f"The target database could not be introspected ({exc}). The import "
            f"proceeded without checking the live schema."
        ]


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
    # Fine-grained gate. MUST sit outside the try below: these handlers map
    # a bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)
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
    _edit_perm:    EditPerm,
) -> RelationshipResponse:
    # Fine-grained gate. MUST sit outside the try below: these handlers map
    # a bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)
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


@router.patch(
    "/{datasource_id}/{schema_name}/relationships/{relationship_id}",
    response_model=RelationshipResponse,
    summary="Set or clear a relationship's join rule",
    description=(
        "Phase C2 — a human-authored join condition for a transformed join "
        "(composite code concatenation, padded codes, company-code traps). "
        "Rendered into the SQL-generation prompt in place of the plain column "
        "equality. Metadata only — never executed."
    ),
)
async def patch_relationship_join_rule(
    datasource_id:   str,
    schema_name:     str,
    relationship_id: str,
    payload:         RelationshipJoinRulePatch,
    current_user:    CurrentUser,
    db:              DB,
    _edit_perm:      EditPerm,
) -> RelationshipResponse:
    # Outside the try — a deliberate 403 must not become a 502.
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.update_relationship_join_rule(
            datasource_id=datasource_id,
            schema_name=schema_name,
            relationship_id=relationship_id,
            tenant_id=current_user["tenant_id"],
            join_condition=payload.join_condition,
            db=db,
        )
        # The rule changes future SQL prompts, so cached answers are stale.
        from app.modules.nl_query.result_cache import bump_context_version, get_cache
        get_cache().invalidate_datasource(datasource_id)
        await bump_context_version(datasource_id, db)
        return RelationshipResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to update join rule: {exc}")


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
    _edit_perm:      EditPerm,
) -> None:
    # Fine-grained gate. MUST sit outside the try below: these handlers map
    # a bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)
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
# Schema deviation detection & reconciliation (US 116892)
# Must come before /{table_name} routes — same reason as /relationships above:
# FastAPI would otherwise match "detect-deviations"/"reconcile" as a table_name.
# Both routes are schema-scoped (no single table_name), so — following the
# /relationships precedent exactly — neither calls _require_table_access.
# ─────────────────────────────────────────────────────────────────────────────

@router.post(
    "/{datasource_id}/{schema_name}/detect-deviations",
    response_model=DeviationReport,
    summary="Detect schema drift for a schema (read-only)",
    description=(
        "Diffs the live target-database schema against stored table/column "
        "annotations and returns the deviations found (new_table, "
        "dropped_table, new_column, dropped_column, type_changed), grouped "
        "by type. Purely read-only — does not modify any annotation data."
    ),
)
async def detect_deviations(
    datasource_id: str,
    schema_name:   str,
    current_user:  CurrentUser,
    db:            DB,
) -> DeviationReport:
    # Fine-grained gate. MUST sit outside the try below: these handlers map
    # a bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await deviation_detector.detect_deviations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
        return DeviationReport(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to detect deviations: {exc}")


@router.post(
    "/{datasource_id}/{schema_name}/reconcile",
    response_model=ReconcileResponse,
    summary="Re-detect and apply all schema deviations for a schema",
    description=(
        "Re-detects schema drift fresh and applies every deviation found in "
        "one commit: stubs in new tables/columns (needs_review=true), marks "
        "dropped tables/columns is_stale=true (never hard-deleted), and "
        "updates data_type + needs_review=true for retyped columns. Prior "
        "annotation text/PII/sensitivity tags on revived rows are preserved "
        "untouched. After applying, a background task re-embeds the WHOLE "
        "schema for M3 (not just one table, since reconciliation can touch "
        "many at once) so NL-to-SQL context stays in sync."
    ),
)
async def reconcile_deviations(
    datasource_id:    str,
    schema_name:      str,
    background_tasks: BackgroundTasks,
    current_user:     CurrentUser,
    db:               DB,
    _edit_perm:       EditPerm,
) -> ReconcileResponse:
    # Fine-grained gate. MUST sit outside the try below: these handlers map
    # a bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await deviation_detector.reconcile_deviations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )

        background_tasks.add_task(
            _reindex_schema_after_reconcile,
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
        )

        return ReconcileResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to reconcile deviations: {exc}")


@router.get(
    "/{datasource_id}/{schema_name}/drift-summary",
    response_model=DriftSummaryResponse,
    summary="Per-table drift flags for a schema (stale / needs-review)",
    description=(
        "Cheap, read-only per-table summary of schema-drift state, used by the "
        "Data Source page's table grid.\n\n"
        "The grid itself is built from a LIVE schema browse, so a table marked "
        "stale is absent from it and would otherwise disappear from the "
        "dictionary — this is how the UI learns those tables still exist as "
        "annotations, and which live tables have review-pending changes."
    ),
)
async def get_drift_summary(
    datasource_id: str,
    schema_name:   str,
    current_user:  CurrentUser,
    db:            DB,
) -> DriftSummaryResponse:
    # Fine-grained gate. MUST sit outside the try below: these handlers map
    # a bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)
    try:
        result = await service.get_schema_drift_summary(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
        return DriftSummaryResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to load drift summary: {exc}")


@router.post(
    "/{datasource_id}/{schema_name}/mark-reviewed",
    response_model=MarkReviewedResponse,
    summary="Clear pending review flags for a schema (or specific tables)",
    description=(
        "Clears `needs_review` on this schema's annotations. Pass "
        "`table_names` to scope it to specific tables; omit it to clear "
        "the whole schema. "
        "Writes that one boolean and nothing else - annotation text, PII "
        "and sensitivity tags, `is_stale`, `data_type` and "
        "`last_verified_at` are all left untouched, so this cannot "
        "resurrect a dropped table or destroy the drift baseline. "
        "This is a review-state acknowledgement, not a schema operation: "
        "it does NOT re-scan, reconcile, or re-index."
    ),
)
async def mark_reviewed(
    datasource_id: str,
    schema_name:   str,
    payload:       MarkReviewedPayload,
    current_user:  CurrentUser,
    db:            DB,
    _edit_perm:    EditPerm,
) -> MarkReviewedResponse:
    """
    Registered BEFORE the `/{table_name}` routes below — FastAPI matches in
    declaration order, so the literal "mark-reviewed" would otherwise be taken
    as a table name by the GET/PUT/DELETE handlers (the same hazard this
    module's header calls out for /relationships).
    """
    # Fine-grained gate. MUST sit outside the try below: these handlers map a
    # bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)

    # Per-table visibility scoping. reconcile/detect gate only on the
    # datasource, which is defensible for a whole-schema structural scan; this
    # endpoint WRITES per-table state, so a caller holding only a subset of
    # `{ds}:table:{name}:read` grants must not clear review state on tables
    # they cannot even see. `None` is the unrestricted sentinel.
    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed_tables = get_allowed_tables(current_user, ds_name)

    try:
        result = await service.clear_needs_review(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            payload=payload,
            db=db,
            allowed_tables=allowed_tables,
        )
        return MarkReviewedResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to clear review flags: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
# Annotation portability — export / import
#
# THESE MUST STAY ABOVE the /{table_name} routes below. FastAPI matches in
# declaration order, so moving them down makes GET .../export resolve to
# get_table_annotations with table_name="export" — a 404 that reads as "this
# table has no annotations" and takes a while to recognise. Same hazard the
# module header calls out for /relationships.
# ─────────────────────────────────────────────────────────────────────────────

@router.get(
    "/{datasource_id}/{schema_name}/export",
    response_class=Response,
    summary="Download this schema's annotations as a portable JSON file",
    description=(
        "Exports table descriptions, column annotations and their PII/sensitivity "
        "tags, plus manually-created and human-approved relationships, as a "
        "versioned JSON file that `POST .../import` can read back — into this "
        "schema or another one.\n\n"
        "Carries human-authored content ONLY. Drift-tracking state "
        "(`last_verified_at`, `is_stale`, `needs_review`) and introspected "
        "physical metadata (`data_type`, key flags) are deliberately excluded: "
        "they describe the source database and are owned by the target's own "
        "schema scan.\n\n"
        "FK relationships discovered by Sync are not exported — the target "
        "regenerates those from its own foreign keys."
    ),
)
async def export_annotations(
    datasource_id: str,
    schema_name:   str,
    current_user:  CurrentUser,
    db:            DB,
) -> Response:
    """
    Read-only, so no EditPerm: a reviewer who can already read these annotations
    one table at a time gains nothing new by downloading them together, and
    requiring the edit role would block exactly the person you want handing a
    curated file to an admin.

    It DOES apply per-table scoping, which the sibling bulk reads
    (/relationships, /drift-summary) do not. Those leak a little structure; this
    returns every description and column annotation in the schema, so a caller
    holding only some `{ds}:table:{name}:read` grants must not be handed the
    rest.
    """
    # Fine-grained gate. MUST sit outside the try below: these handlers map a
    # bare Exception to 502, which would turn a deliberate 403 into a
    # misleading gateway error.
    await _require_datasource_access(current_user, datasource_id)

    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed_tables = get_allowed_tables(current_user, ds_name)

    try:
        payload = await transfer_service.export_schema_annotations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            datasource_name=ds_name,
            engine=None,
            db=db,
            allowed_tables=allowed_tables,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to export annotations: {exc}")

    return Response(
        content=payload.body,
        media_type=payload.media_type,
        headers=_content_disposition(payload.filename),
    )


@router.post(
    "/{datasource_id}/{schema_name}/import",
    response_model=ImportAnnotationsResponse,
    summary="Import an annotation export file into this schema",
    description=(
        "Accepts a file produced by `GET .../export`, for this schema or a "
        "different one — carrying a dictionary from a test database to the live "
        "one is the point.\n\n"
        "`mode=merge` (the default) upserts: anything already annotated but "
        "absent from the file is left alone, and a blank field in the file never "
        "erases an existing value. `mode=replace` deletes this schema's "
        "annotations first, so the result matches the file exactly.\n\n"
        "Tables and columns that do not exist in the TARGET database are skipped "
        "and named in the response rather than written — annotations for tables "
        "that are not there displace real ones out of NL-to-SQL retrieval."
    ),
)
async def import_annotations(
    datasource_id:    str,
    schema_name:      str,
    background_tasks: BackgroundTasks,
    current_user:     CurrentUser,
    db:               DB,
    _edit_perm:       EditPerm,
    file: UploadFile = File(..., description="A JSON file produced by the export endpoint"),
    mode: str        = Form("merge", description="merge | replace"),
) -> ImportAnnotationsResponse:
    # Outside the try, as above — and deliberately BEFORE the body is read:
    # there is no reason to buffer a 5 MB upload from a caller who gets a 403.
    await _require_datasource_access(current_user, datasource_id)

    if mode not in ("merge", "replace"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid mode {mode!r}. Must be 'merge' or 'replace'.",
        )

    document = await _read_annotation_upload(file)

    # Per-table scoping for a schema-wide WRITE — the mark-reviewed template.
    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed_tables = get_allowed_tables(current_user, ds_name)

    live_tables, live_columns, warnings = await _probe_live_schema(
        datasource_id,
        schema_name,
        current_user["tenant_id"],
        # Relationship endpoints too, not just documented tables. A relationship
        # can legitimately reference a table nobody has annotated, and without
        # its columns here the importer has nothing to validate that edge
        # against.
        {t.table_name for t in document.tables}
        | {r.from_table for r in document.relationships}
        | {r.to_table for r in document.relationships}
        # Format v7 — declared lookup tables, whose structure columns are
        # validated against the live table like annotated columns are.
        | {c.table_name for c in (document.code_lookups or [])},
    )

    try:
        result = await transfer_service.import_schema_annotations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            document=document,
            db=db,
            mode=mode,
            allowed_tables=allowed_tables,
            live_tables=live_tables,
            live_columns=live_columns,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to import annotations: {exc}")

    result["warnings"] = warnings + list(result.get("warnings") or [])

    # Re-embed the schema and rebuild the join graph. Not optional — see the
    # task's own docstring for why `force=True` is what makes an imported
    # relationship reach the query path at all.
    background_tasks.add_task(
        _reindex_schema_after_import,
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=current_user["tenant_id"],
    )
    return ImportAnnotationsResponse(**result)


# ─────────────────────────────────────────────────────────────────────────────
# Import from DDL column comments (2026-10-27)
#
# ORDER MATTERS TWICE. These are above the /{table_name} catch-alls like the
# routes above, AND above the single-table routes below:
# POST .../column-comments/import has the same shape as
# POST .../{table_name}/import, so declared later it would be swallowed as an
# import into a table called "column-comments".
# ─────────────────────────────────────────────────────────────────────────────

async def _read_live_comments(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
) -> tuple[dict[str, dict[str, str]], dict[str, list[dict]] | None]:
    """
    Read the target database's column comments, plus (best-effort) its column
    list so the preview can say how many columns have no comment at all.

    Unlike _probe_live_schema this DOES raise: the comments ARE the content of
    this feature, so with the database unreachable there is nothing to preview
    and the user must be told why. Errors become readable HTTP errors — a
    timeout is 504 with the snapshot's own message, a driver failure is 502
    with the same classified, user-safe message the /test endpoint gives.
    """
    from app.modules.datasources.connection_tester import classify_error
    from app.modules.datasources.schema_inspector import (
        discover_column_comments, discover_schema_columns,
    )
    from app.modules.datasources.service import get_datasource_runtime_config

    try:
        async with AsyncSessionLocal() as _db:
            config = await get_datasource_runtime_config(datasource_id, tenant_id, _db)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    try:
        comments = await discover_column_comments(config, schema_name)
    except TimeoutError as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc))
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        classified = classify_error(str(config.get("engine", "")), exc)
        logger.warning(
            "Reading column comments failed for ds=%s schema=%s (%s): %s",
            datasource_id, schema_name, classified.get("category"), exc,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not read column comments from the database: {classified['message']}",
        )

    # Only for the "N columns have no comment" figure — never fatal.
    try:
        live_columns: dict[str, list[dict]] | None = await discover_schema_columns(config, schema_name)
    except Exception as exc:
        logger.info("Column list unavailable for the comment preview (non-fatal): %s", exc)
        live_columns = None
    return comments, live_columns


async def _comment_scope(
    current_user:  dict,
    datasource_id: str,
    table_names:   list[str] | None,
) -> tuple[set[str] | None, set[str] | None]:
    """
    (allowed_tables, requested_tables). A request naming a table the caller may
    not see is refused outright (403) rather than silently previewed as empty —
    the single-table view always names exactly one, and "no comments" would be
    a confidently wrong answer there. A schema-wide request simply never sees
    ungranted tables (plan_comment_import filters them before counting).
    """
    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed = get_allowed_tables(current_user, ds_name)
    requested = {t for t in table_names} if table_names else None
    if allowed is not None and requested is not None:
        permitted = {t.upper() for t in allowed}
        if any(t.upper() not in permitted for t in requested):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to access this table.",
            )
    return allowed, requested


@router.post(
    "/{datasource_id}/{schema_name}/column-comments/preview",
    response_model=ColumnCommentPreviewResponse,
    summary="Preview importing the database's DDL column comments as annotations",
    description=(
        "Reads the column comments stored in the target database's own data "
        "dictionary (Oracle `COMMENT ON COLUMN`, PostgreSQL `col_description`, SQL "
        "Server `MS_Description`) and reports, per column, whether importing them "
        "would fill an empty annotation, conflict with text already written, or "
        "change nothing. Writes nothing."
    ),
)
async def preview_column_comments(
    datasource_id: str,
    schema_name:   str,
    payload:       ColumnCommentPreviewRequest,
    current_user:  CurrentUser,
    db:            DB,
    _edit_perm:    EditPerm,
) -> ColumnCommentPreviewResponse:
    # EditPerm even though this only reads: it is the first step of a write,
    # and a caller who cannot apply it has no use for the preview.
    await _require_datasource_access(current_user, datasource_id)
    allowed, requested = await _comment_scope(current_user, datasource_id, payload.table_names)

    comments, live_columns = await _read_live_comments(
        datasource_id, schema_name, current_user["tenant_id"],
    )
    stored_cols, stored_tbls = await comment_import.load_stored_annotations(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=current_user["tenant_id"], db=db,
    )
    plan = comment_import.plan_comment_import(
        comments=comments, stored_columns=stored_cols, stored_tables=stored_tbls,
        allowed_tables=allowed, table_names=requested, live_columns=live_columns,
    )
    return ColumnCommentPreviewResponse(
        datasource_id=datasource_id, schema_name=schema_name,
        **comment_import.summarize_plan(plan),
    )


@router.post(
    "/{datasource_id}/{schema_name}/column-comments/import",
    response_model=ColumnCommentImportResponse,
    summary="Copy the database's DDL column comments into column annotations",
    description=(
        "`mode=fill_empty` (default) writes a comment only where a column has no "
        "annotation text; `mode=overwrite` also replaces text that differs. Only "
        "the annotation text is written — PII flags, sensitivity tags, structured "
        "metadata and drift-tracking fields are never touched. The comments are "
        "re-read at apply time; a previous preview is never replayed."
    ),
)
async def import_column_comments(
    datasource_id:    str,
    schema_name:      str,
    payload:          ColumnCommentImportRequest,
    background_tasks: BackgroundTasks,
    current_user:     CurrentUser,
    db:               DB,
    _edit_perm:       EditPerm,
) -> ColumnCommentImportResponse:
    await _require_datasource_access(current_user, datasource_id)
    allowed, requested = await _comment_scope(current_user, datasource_id, payload.table_names)

    # Re-plan from a fresh read — see comment_import's module docstring.
    comments, _ = await _read_live_comments(datasource_id, schema_name, current_user["tenant_id"])
    stored_cols, stored_tbls = await comment_import.load_stored_annotations(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=current_user["tenant_id"], db=db,
    )
    plan = comment_import.plan_comment_import(
        comments=comments, stored_columns=stored_cols, stored_tables=stored_tbls,
        allowed_tables=allowed, table_names=requested,
    )
    try:
        result = await comment_import.apply_comment_import(
            plan=plan, mode=payload.mode, datasource_id=datasource_id,
            schema_name=schema_name, tenant_id=current_user["tenant_id"], db=db,
            selected=(
                {(c.table_name, c.column_name) for c in payload.columns}
                if payload.columns is not None else None
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to import column comments: {exc}")

    # Re-embed what changed. One table -> the single-table task the manual save
    # uses; several -> the incremental schema re-index (no force: only document
    # text changed, no relationships, so the join graph needs no rebuild).
    touched = result["tables_touched"]
    if len(touched) == 1:
        background_tasks.add_task(
            _reindex_table_after_annotation_save,
            datasource_id=datasource_id, schema_name=schema_name,
            table_name=touched[0], tenant_id=current_user["tenant_id"],
        )
    elif touched:
        background_tasks.add_task(
            _reindex_schema_after_reconcile,
            datasource_id=datasource_id, schema_name=schema_name,
            tenant_id=current_user["tenant_id"], reason="column-comment import",
        )
    return ColumnCommentImportResponse(
        datasource_id=datasource_id, schema_name=schema_name, **result,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Single-table export / import (2026-10-27)
#
# The schema export/import narrowed to one table — same file format, same
# write path (transfer_service.import_table_annotations hands the actual writes
# to import_schema_annotations with scope_tables). Above the /{table_name}
# catch-alls for the same reason as everything in this block.
# ─────────────────────────────────────────────────────────────────────────────

@router.get(
    "/{datasource_id}/{schema_name}/{table_name}/export",
    response_class=Response,
    summary="Download one table's annotations as a portable JSON file",
    description=(
        "The schema export narrowed to one table: its description, column "
        "annotations and tags, the hand-curated relationships touching it, and "
        "its lookup-table declaration. Query rules are schema-level and are not "
        "included. `POST .../{table_name}/import` reads it back — into this table "
        "or a differently named one."
    ),
)
async def export_table_annotations(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    current_user:  CurrentUser,
    db:            DB,
) -> Response:
    # Read-only, so no EditPerm — the same reasoning as the schema export.
    # Guards outside the try (a bare Exception maps to 502 there).
    await _require_datasource_access(current_user, datasource_id)
    await _require_table_access(current_user, datasource_id, table_name)

    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    # Still needed for the relationships: the far endpoint of an edge must be
    # a table the caller may see, or the file would leak its existence.
    allowed_tables = get_allowed_tables(current_user, ds_name)

    try:
        payload = await transfer_service.export_schema_annotations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            datasource_name=ds_name,
            engine=None,
            db=db,
            allowed_tables=allowed_tables,
            only_table=table_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to export annotations: {exc}")

    return Response(
        content=payload.body,
        media_type=payload.media_type,
        headers=_content_disposition(payload.filename),
    )


@router.post(
    "/{datasource_id}/{schema_name}/{table_name}/import",
    response_model=ImportTableAnnotationsResponse,
    summary="Import an annotation file into one table (with a dry-run preview)",
    description=(
        "Accepts a single-table export (applied to this table even under a "
        "different name — the response says so) or a schema export (the table "
        "with this name is taken from it). Columns are matched to the live table, "
        "case-insensitively when needed; columns the file has but the table "
        "lacks, and columns the file leaves out, are reported in `column_diff`.\n\n"
        "`dry_run=true` runs the real import inside a savepoint and rolls it "
        "back, returning exactly what would change. `mode=replace` clears only "
        "THIS table's annotations (and the hand-curated relationships touching "
        "it) before writing."
    ),
)
async def import_table_annotations(
    datasource_id:    str,
    schema_name:      str,
    table_name:       str,
    background_tasks: BackgroundTasks,
    current_user:     CurrentUser,
    db:               DB,
    _edit_perm:       EditPerm,
    file:    UploadFile = File(..., description="A JSON file produced by an export endpoint"),
    mode:    str        = Form("merge", description="merge | replace"),
    dry_run: bool       = Form(False, description="Preview only: write nothing"),
) -> ImportTableAnnotationsResponse:
    # Guards first and outside any try — before the body is even read.
    await _require_datasource_access(current_user, datasource_id)
    await _require_table_access(current_user, datasource_id, table_name)

    if mode not in ("merge", "replace"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid mode {mode!r}. Must be 'merge' or 'replace'.",
        )

    document = await _read_annotation_upload(file)

    async with AsyncSessionLocal() as _db:
        ds_name = await get_datasource_name(datasource_id, current_user["tenant_id"], _db)
    allowed_tables = get_allowed_tables(current_user, ds_name)

    live_tables, live_columns, warnings = await _probe_live_schema(
        datasource_id,
        schema_name,
        current_user["tenant_id"],
        # The target (its columns drive the diff) plus every relationship
        # endpoint and lookup table, as in the schema import.
        {table_name}
        | {r.from_table for r in document.relationships}
        | {r.to_table for r in document.relationships}
        | {c.table_name for c in (document.code_lookups or [])},
    )
    if live_tables is not None and table_name not in live_tables:
        # A dropped (stale) table keeps its annotations readable, but writing
        # new ones for a table that no longer exists recreates the phantom-table
        # problem the live check exists to prevent.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Table {table_name!r} does not exist in the live schema "
                f"{schema_name!r}, so annotations cannot be imported into it."
            ),
        )

    try:
        result = await transfer_service.import_table_annotations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=current_user["tenant_id"],
            target_table=table_name,
            document=document,
            db=db,
            mode=mode,
            dry_run=dry_run,
            allowed_tables=allowed_tables,
            live_tables=live_tables,
            live_columns=live_columns,
        )
    except transfer_service.TableImportError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to import annotations: {exc}")

    result["warnings"] = warnings + list(result.get("warnings") or [])

    if not dry_run:
        # Relationship or lookup changes need the join graph rebuilt — the
        # forced schema re-index, for the reason _reindex_schema_after_import
        # documents. Otherwise only this table's document changed.
        graph_changed = any(result.get(k) for k in (
            "relationships_created", "relationships_deleted",
            "code_lookups_created", "code_lookups_updated", "code_lookups_deleted",
        ))
        wrote = any(result.get(k) for k in (
            "tables_created", "tables_updated", "tables_deleted",
            "columns_created", "columns_updated", "columns_deleted",
            "code_row_annotations_imported",
        ))
        if graph_changed:
            background_tasks.add_task(
                _reindex_schema_after_import,
                datasource_id=datasource_id, schema_name=schema_name,
                tenant_id=current_user["tenant_id"],
            )
        elif wrote:
            background_tasks.add_task(
                _reindex_table_after_annotation_save,
                datasource_id=datasource_id, schema_name=schema_name,
                table_name=table_name, tenant_id=current_user["tenant_id"],
            )
    return ImportTableAnnotationsResponse(**result)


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
    await _require_table_access(current_user, datasource_id, table_name)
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
    _edit_perm:       EditPerm,
) -> TableAnnotationResponse:
    await _require_table_access(current_user, datasource_id, table_name)
    try:
        result = await service.put_table_annotations(
            datasource_id=datasource_id,
            schema_name=schema_name,
            table_name=table_name,
            tenant_id=current_user["tenant_id"],
            payload=payload,
            db=db,
        )

        # Phase C1 — data-quality flags change the DDL warnings and narrative
        # caveats but NOT the embedded document, so the re-index below will
        # not invalidate the result cache on its own. Invalidate explicitly
        # whenever the payload carried any data-quality field, so a newly
        # flagged "masked" column cannot keep being answered from a cached,
        # un-caveated result.
        if "data_quality_flag" in payload.model_fields_set or any(
            "data_quality_flag" in a.model_fields_set or "coverage_note" in a.model_fields_set
            for a in payload.annotations
        ):
            from app.modules.nl_query.result_cache import bump_context_version, get_cache
            get_cache().invalidate_datasource(datasource_id)
            await bump_context_version(datasource_id, db)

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
# Stale annotation metadata deletion (US 116892 follow-up) — hard-deletes a
# dropped table's/column's annotation row entirely. Only ever valid on rows
# the deviation detector already marked is_stale=true; service raises
# AnnotationNotStaleError (-> 409) if the target is still live.
# ─────────────────────────────────────────────────────────────────────────────

@router.delete(
    "/{datasource_id}/{schema_name}/{table_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Permanently delete a dropped table's annotation metadata",
)
async def delete_table_annotation(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    current_user:  CurrentUser,
    db:            DB,
    _edit_perm:    EditPerm,
) -> None:
    # FIX: was missing `await` and the required `datasource_id` argument —
    # both a TypeError (wrong arg count) and a no-op access check (fire-and-
    # forget coroutine) had it ever gotten that far. Neither bug is
    # hypothetical: this endpoint raised on every call before this fix.
    await _require_table_access(current_user, datasource_id, table_name)
    try:
        await service.delete_stale_table_annotation(
            datasource_id=datasource_id,
            schema_name=schema_name,
            table_name=table_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
    except service.AnnotationNotStaleError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to delete table annotation: {exc}")


@router.delete(
    "/{datasource_id}/{schema_name}/{table_name}/columns/{column_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Permanently delete a dropped column's annotation metadata",
)
async def delete_column_annotation(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    column_name:   str,
    current_user:  CurrentUser,
    db:            DB,
    _edit_perm:    EditPerm,
) -> None:
    # FIX: same missing-await/missing-arg bug as delete_table_annotation above.
    await _require_table_access(current_user, datasource_id, table_name)
    try:
        await service.delete_stale_column_annotation(
            datasource_id=datasource_id,
            schema_name=schema_name,
            table_name=table_name,
            column_name=column_name,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
    except service.AnnotationNotStaleError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Failed to delete column annotation: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
# AI-assisted annotation generation
# ─────────────────────────────────────────────────────────────────────────────

def _sse(event: str, data: dict) -> str:
    """Format one Server-Sent Event.  The trailing \\n\\n is the event separator."""
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post(
    "/generate",
    summary="AI-suggest table + column annotations (drafts; writes nothing)",
    description=(
        "Suggests the table description, per-column descriptions AND the "
        "structured metadata (business description, synonyms, roles, grain, "
        "domains, unit, temporal role, value semantics) from the schema plus a "
        "governed data sample: restricted columns are never read, PII and "
        "confidential columns contribute statistics only, everything else a few "
        "frequent and random values. Steered to avoid wording that collides "
        "with other tables already documented in the schema. Only EMPTY fields "
        "are suggested unless overwrite=true. Streams Server-Sent Events "
        "(profile, table, column, skipped, done, error). Nothing is persisted: "
        "the suggestions become unsaved drafts in the editor (2026-10-27)."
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
    await _require_table_access(current_user, payload.datasource_id, payload.table_name)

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