# api/app/modules/datasources/router.py
#
# PURPOSE:
#   HTTP layer — FastAPI APIRouter with 6 endpoints.
#   Parses requests, delegates to service.py, and shapes responses.
#   Does NOT contain business logic — only HTTP concerns (status codes,
#   request parsing, response serialization, dependency injection).
#
# ENDPOINTS:
#   POST  /test          Pre-save connection test (plaintext credentials from form)
#   POST  /upload        Upload TLS cert, Oracle Wallet, or Kerberos keytab
#   POST  /              Create and save a datasource with encrypted credentials
#   GET   /              List all datasources for the current tenant
#   POST  /{id}/test     Re-test a SAVED datasource (uses decrypted stored credentials)
#   GET   /{id}/schema   Discover schema objects for a saved datasource (US 107151)
#
# AUTHENTICATION:
#   CurrentUser dependency from app.core.security resolves the caller from the
#   access_token HttpOnly cookie (BFF flow) or an Authorization: Bearer header.
#
# NOTE ON /test RESPONSE CODE:
#   Both test endpoints always return HTTP 200 — even when the DB connection fails.
#   A failed DB connection is a valid, expected result, not an HTTP error.
#   Using HTTP 5xx here would confuse error-handling middleware.

import logging
import time
import secrets
from pathlib import Path
from typing import Annotated, TypeAlias

import aiofiles
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.guards import get_allowed_datasources, get_allowed_tables, require_role
from app.db.session import get_db
from app.modules.datasources import service
from app.modules.notifications.activity_service import record_request_activity
from app.modules.datasources.service import (
    ConnectionUpdateBlockedError,
    DatasourceConnectionError,
    DatasourceInactiveError,
    MissingCredentialFileError,
)
from app.modules.datasources.schemas import (
    AnnotationSummaryResponse,
    ColumnMetaListResponse,
    ConnectionPreviewResponse,
    DatasourceConnectionUpdate,
    DatasourceListResponse,
    DatasourcePayload,
    DatasourceResponse,
    FileUploadResponse,
    SchemaDiscoveryResponse,
    SearchTableResponse,
    TableBrowseResponse,
    TestConnectionResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter()


async def _sync_keycloak_roles_for_new_datasource(datasource_id: str) -> None:
    """
    Background task fired right after a datasource is created — see the
    'Auto-role hook' comment in create_datasource() below.

    Failure is non-fatal: the datasource has already been saved. If Keycloak
    is unreachable or the introspection connection fails (e.g. the datasource
    was saved with credentials that can't actually connect yet), we log and
    move on — a full app restart, or a manual
    scripts/publish_keycloak_roles.py run, will pick it up later.
    """
    from app.core.keycloak_roles import sync_keycloak_roles

    try:
        result = await sync_keycloak_roles(apply=True, only_datasource_id=datasource_id)
        if result.skipped_reason:
            logger.info("Keycloak role sync skipped for datasource %s: %s", datasource_id, result.skipped_reason)
        elif result.failures:
            logger.warning("Keycloak role sync failed for datasource %s: %s", datasource_id, result.failures)
        else:
            logger.info(
                "Keycloak role sync OK for datasource %s: %d created, %d already existed.",
                datasource_id, len(result.created), result.already_existed,
            )
    except Exception:
        logger.exception("Keycloak role sync errored for datasource %s", datasource_id)


async def _purge_keycloak_roles_for_deleted_datasource(datasource_name: str) -> None:
    """
    Background task fired right after a datasource is deleted — the inverse of
    _sync_keycloak_roles_for_new_datasource() above. Removes the client roles
    that datasource owned (feat:{name}:read and every {name}:table:{table}:read)
    so Keycloak doesn't accumulate orphan roles for datasources that no longer
    exist.

    Takes the datasource NAME (not id) because roles are keyed by name and the
    id's row is already gone by the time this runs — the caller resolves the
    name BEFORE issuing the delete.

    Failure is non-fatal: the datasource is already deleted. delete_datasource_roles()
    itself skips (rather than deletes) if another datasource still shares this
    name, and treats "Keycloak not configured" as a normal skip. Any leftover
    roles are cleaned up by the next startup sync's prune pass or a manual
    scripts/publish_keycloak_roles.py --purge.
    """
    from app.core.keycloak_roles import delete_datasource_roles

    try:
        result = await delete_datasource_roles(datasource_name, apply=True)
        if result.skipped_reason:
            logger.info("Keycloak role purge skipped for datasource '%s': %s", datasource_name, result.skipped_reason)
        else:
            logger.info(
                "Keycloak role purge OK for datasource '%s': %d role(s) deleted.",
                datasource_name, len(result.deleted),
            )
    except Exception:
        logger.exception("Keycloak role purge errored for datasource '%s'", datasource_name)

# ---------------------------------------------------------------------------
# Allowed file types for secure uploads
# ---------------------------------------------------------------------------

_ALLOWED_EXTENSIONS = {
    ".pem", ".crt", ".cer", ".key",   # TLS certificates and private keys
    ".p12", ".sso",                   # Oracle Wallet formats
    ".keytab", ".kt",                 # Kerberos keytab files
}

_ALLOWED_UPLOAD_TYPES = {
    "ca_cert", "client_cert", "client_key", "wallet", "keytab"
}

# Create the upload directory at import time.
# In production, this directory must be outside the webroot.
_upload_dir = Path(settings.secure_files_dir)
_upload_dir.mkdir(parents=True, exist_ok=True)


DB: TypeAlias = Annotated[AsyncSession, Depends(get_db)]


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post(
    "/test",
    response_model=TestConnectionResponse,
    summary="Test a connection WITHOUT saving it",
    description=(
        "Tests connection parameters by opening a live connection and running SELECT 1. "
        "Non-destructive — no data is read or written. "
        "Always returns HTTP 200; success/failure is in the response body."
    ),
)
async def test_connection(
    payload:      DatasourcePayload,
    current_user: dict = Depends(require_role("feat:datasource:view")),
) -> TestConnectionResponse:
    """
    Pre-save connection test. Called by the wizard's 'Test Connection' button.
    Credentials come from the form in plaintext — they are NOT stored here.
    """
    # No DB session needed — this test is entirely non-destructive and stateless
    result = await service.test_datasource_connection(payload)
    return TestConnectionResponse(**result)


@router.post(
    "/upload",
    response_model=FileUploadResponse,
    summary="Upload a TLS cert, Oracle Wallet, or Kerberos keytab",
    description=(
        "Stores the uploaded file on the server filesystem outside the webroot. "
        "Returns the server-side file path to embed in the datasource payload. "
        "Accepted types: ca_cert | client_cert | client_key | wallet | keytab."
    ),
)
async def upload_secure_file(
    current_user: dict = Depends(require_role("feat:datasource:create")),
    file: UploadFile = File(..., description="The file to upload"),
    type: str        = Form(..., description="ca_cert | client_cert | client_key | wallet | keytab"),
) -> FileUploadResponse:
    """
    Handles secure file uploads for TLS certs, Oracle Wallets, and Kerberos keytabs.
    Files are stored outside the webroot — they cannot be downloaded via HTTP.
    """
    # --- Validate the upload type ---
    if type not in _ALLOWED_UPLOAD_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid upload type '{type}'. Must be one of: {sorted(_ALLOWED_UPLOAD_TYPES)}",
        )

    # --- Validate the file extension ---
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename is required")

    ext = Path(file.filename).suffix.lower()
    if ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File type '{ext}' is not permitted. Allowed: {sorted(_ALLOWED_EXTENSIONS)}",
        )

    # --- Validate the file size BEFORE writing to disk ---
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    contents  = await file.read()
    if len(contents) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the {settings.max_upload_size_mb} MB limit",
        )

    # --- Generate a non-predictable filename ---
    # Format: tenantId-timestamp-randomHex.ext
    # This prevents filename collisions and makes filenames non-guessable.
    tenant_id     = current_user["tenant_id"]
    ts            = int(time.time() * 1000)
    random_hex    = secrets.token_hex(4)
    safe_filename = f"{tenant_id}-{ts}-{random_hex}{ext}"
    dest_path     = _upload_dir / safe_filename

    # --- Write the file asynchronously (aiofiles avoids blocking the event loop) ---
    async with aiofiles.open(dest_path, "wb") as out:
        await out.write(contents)

    return FileUploadResponse(
        path     = str(dest_path),
        filename = safe_filename,
        type     = type,
    )


@router.post(
    "",
    response_model=DatasourceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create and save a new datasource",
    description=(
        "Creates a new datasource record with AES-256-GCM encrypted credentials. "
        "Call this after a successful /test response. "
        "Credentials are never stored in plaintext."
    ),
)
@router.post("/", response_model=DatasourceResponse, status_code=status.HTTP_201_CREATED, include_in_schema=False)
async def create_datasource(
    payload:          DatasourcePayload,
    db:               DB,
    background_tasks: BackgroundTasks,
    request:          Request,
    current_user:     dict = Depends(require_role("api:datasource:create")),
) -> DatasourceResponse:
    """
    Saves a new datasource. The wizard should only call this after a successful /test.
    (We don't enforce this server-side — it's a UI concern, not a data integrity issue.)
    """
    try:
        result = await service.create_datasource(
            payload   = payload,
            tenant_id = current_user["tenant_id"],
            user_id   = current_user["id"],
            db        = db,
        )

        # ── Auto-role hook ──────────────────────────────────────────────────
        # Fires AFTER the 201 response is sent. Registers feat:{name}:read for
        # this datasource plus table:{table}:read for every table its schema
        # introspection finds — no dependency on M2 annotations having run yet.
        background_tasks.add_task(
            _sync_keycloak_roles_for_new_datasource,
            datasource_id=result["id"],
        )

        # M7 Story 116900 — activity trail. Also after the response; never
        # raises (see notifications/activity_service.log_activity).
        record_request_activity(
            background_tasks,
            current_user=current_user,
            request=request,
            action="datasource_created",
            resource_type="datasource",
            resource_id=result["id"],
            details={"name": result.get("name"), "engine": result.get("engine")},
        )

        return DatasourceResponse(**result)

    except ValueError as exc:
        # service raises ValueError for duplicate names
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )


@router.get(
    "",
    response_model=DatasourceListResponse,
    summary="List all datasources for the current tenant",
    description=(
        "Returns all registered datasources for the authenticated tenant. "
        "Credentials and cert paths are NEVER included in the response. "
        "Datasources persist across app restarts."
    ),
)
@router.get("/", response_model=DatasourceListResponse, include_in_schema=False)
async def list_datasources(
    db:           DB,
    current_user: dict = Depends(require_role("feat:datasource:view")),
) -> DatasourceListResponse:
    """
    Lists all saved datasources for the tenant. Safe to call after app restart —
    all registered connections are persisted in the metadata DB.
    """
    print(f"list_datasources called for tenant_id={current_user['tenant_id']}")
    sources = await service.list_datasources(
        tenant_id           = current_user["tenant_id"],
        db                  = db,
        allowed_datasources = get_allowed_datasources(current_user),
    )
    return DatasourceListResponse(
        data  = [DatasourceResponse(**s) for s in sources],
        count = len(sources),
    )


async def _require_datasource_access(
    current_user: dict, datasource_id: str, db: AsyncSession,
) -> None:
    """
    Raise 403 unless the caller holds ``feat:{datasource_name}:read`` for this
    datasource (or is unrestricted / insightx-admin).

    ``list_datasources`` has always filtered on exactly these roles, but the
    per-datasource browse routes below (/schema, /tables, /search) gated only on
    the coarse ``api:datasource:read`` role — so a caller who could not see a
    datasource in the list could still enumerate every table and view in it by
    guessing its id. ``/columns`` already applied the table-level equivalent;
    this closes the same gap one level up.

    Reuses the request's own session rather than opening a new one — every
    caller here already has ``db`` in scope.
    """
    ds_name = await service.get_datasource_name(datasource_id, current_user["tenant_id"], db)
    allowed = get_allowed_datasources(current_user)
    if allowed is not None and (not ds_name or ds_name not in allowed):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to access this datasource.",
        )


@router.post(
    "/{datasource_id}/test",
    response_model=TestConnectionResponse,
    summary="Re-test a saved datasource using stored credentials",
    description=(
        "Tests an already-saved datasource WITHOUT requiring the user to re-enter credentials. "
        "Decrypts stored AES-256-GCM credentials at runtime, runs SELECT 1, then discards the plaintext. "
        "Works after app restarts — stored credentials survive in the metadata DB. "
        "Always returns HTTP 200; success/failure is in the response body."
    ),
)
async def retest_saved_datasource(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("feat:datasource:view")),
) -> TestConnectionResponse:
    """
    Post-save re-test. Called from the datasource list page to check connectivity.
    The user does NOT need to re-enter credentials — they are stored encrypted.
    Updates last_tested_at and last_test_status on the saved record.
    """
    try:
        result = await service.retest_saved_datasource(
            datasource_id = datasource_id,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return TestConnectionResponse(**result)

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    except Exception as exc:
        # Decryption failure (wrong key, tampered data) should surface clearly
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to decrypt credentials for datasource '{datasource_id}': {exc}",
        )


@router.get(
    "/{datasource_id}/schema",
    response_model=SchemaDiscoveryResponse,
    summary="Discover schema objects for a saved datasource (US 107151)",
    description=(
        "Returns the schemas, tables, and views accessible to the datasource's credentials. "
        "Uses the same stored credentials as re-test — no re-entry required. "
        "Introspects only metadata tables (information_schema, ALL_TABLES, etc.) — no user data is read."
    ),
)
async def get_datasource_schema(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
) -> SchemaDiscoveryResponse:
    """
    Permission-scoped object browser for a saved datasource.
    Returns only the objects the datasource's authenticated user can see.
    """
    # Outside the try below: these handlers map a bare Exception to 502,
    # which would disguise a deliberate 403 as a gateway failure.
    await _require_datasource_access(current_user, datasource_id, db)
    try:
        result = await service.get_datasource_schema(
            datasource_id = datasource_id,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return SchemaDiscoveryResponse(**result)

    except DatasourceInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    # str(exc) is already a clean, classified message — see
    # DatasourceConnectionError / service._run_live_schema_op.
    except DatasourceConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    except Exception:
        logger.exception("Unexpected error during schema discovery")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Schema discovery failed. Please try again or contact your administrator.",
        )


@router.get(
    "/{datasource_id}/tables",
    response_model=TableBrowseResponse,
    summary="Browse tables/views for a single schema with pagination",
    description=(
        "Returns a paginated list of tables and views for one schema in a saved datasource. "
        "Use offset/limit for 'Load more' pagination. "
        "total_tables and total_views reflect the full schema counts, not just this page."
    ),
)
async def browse_schema_tables(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
    schema_name:   str           = Query(..., min_length=1, description="Schema/owner name to browse"),
    offset:        int           = Query(0,   ge=0,         description="Objects to skip"),
    limit:         int           = Query(10,  ge=1, le=200, description="Max objects per page"),
) -> TableBrowseResponse:
    """
    Paginated table browser for a single schema.
    Called when the object browser opens and on each 'Load more' click.
    """
    # Outside the try below: these handlers map a bare Exception to 502,
    # which would disguise a deliberate 403 as a gateway failure.
    await _require_datasource_access(current_user, datasource_id, db)
    try:
        result = await service.browse_datasource_tables(
            datasource_id = datasource_id,
            schema_name   = schema_name,
            offset        = offset,
            limit         = limit,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return TableBrowseResponse(**result)

    except DatasourceInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    except DatasourceConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    except Exception:
        logger.exception("Unexpected error while browsing tables")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Table browsing failed. Please try again or contact your administrator.",
        )


@router.get(
    "/{datasource_id}/search",
    response_model=SearchTableResponse,
    summary="Search for tables by name in a schema",
    description=(
        "Searches for tables and views by name using case-insensitive partial matching. "
        "No pagination — returns all matches."
    ),
)
async def search_datasource_tables(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:read")),
    schema_name:   str = Query(..., min_length=1, description="Schema/owner name to search in"),
    query:         str = Query(..., min_length=1, description="Table name search term (partial, case-insensitive)"),
) -> SearchTableResponse:
    """
    Search for tables by name within a schema.
    Returns all matching tables and views.
    """
    # Outside the try below: these handlers map a bare Exception to 502,
    # which would disguise a deliberate 403 as a gateway failure.
    await _require_datasource_access(current_user, datasource_id, db)
    try:
        result = await service.search_datasource_tables(
            datasource_id = datasource_id,
            schema_name   = schema_name,
            search_query  = query,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return SearchTableResponse(**result)

    except DatasourceInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    except DatasourceConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    except Exception:
        logger.exception("Unexpected error while searching tables")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Table search failed. Please try again or contact your administrator.",
        )


@router.get(
    "/{datasource_id}/columns",
    response_model=ColumnMetaListResponse,
    summary="Get column metadata for a table",
    description=(
        "Returns column names, formatted types, nullability, and PK/FK flags "
        "for a single table or view within a saved datasource."
    ),
)
async def get_table_columns(
    datasource_id: str,
    db:        DB,
    current_user: dict = Depends(require_role("api:datasource:read")),
    schema_name:   str = Query(..., min_length=1, description="Schema/owner name"),
    table_name:    str = Query(..., min_length=1, description="Table or view name"),
) -> ColumnMetaListResponse:
    ds_name = await service.get_datasource_name(datasource_id, current_user["tenant_id"], db)
    allowed = get_allowed_tables(current_user, ds_name)
    if allowed is not None and table_name not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You don't have permission to access this table.",
        )
    try:
        result = await service.get_table_columns(
            datasource_id = datasource_id,
            schema_name   = schema_name,
            table_name    = table_name,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return ColumnMetaListResponse(**result)

    except DatasourceInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    except DatasourceConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    except Exception:
        logger.exception("Unexpected error while fetching column metadata")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Column metadata fetch failed. Please try again or contact your administrator.",
        )


@router.post(
    "/{datasource_id}/sync-relationships",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger background FK relationship discovery",
    description=(
        "Resolves datasource credentials then dispatches a background task that "
        "introspects FK constraints in the target schema and syncs them to the "
        "table_relationships table (is_discovered=True rows only). "
        "Returns 202 immediately — discovery runs after the response is sent."
    ),
)
async def sync_relationships(
    datasource_id:    str,
    background_tasks: BackgroundTasks,
     db:               DB,
    current_user:     dict = Depends(require_role("api:datasource:read")),
    schema_name:      str = Query(..., min_length=1, description="Schema to discover FK relationships in"),
) -> dict:
    try:
        config = await service.get_datasource_runtime_config(
            datasource_id = datasource_id,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
    except DatasourceInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    from app.modules.annotations.service import run_sync_in_background
    background_tasks.add_task(
        run_sync_in_background,
        datasource_id = datasource_id,
        schema_name   = schema_name,
        tenant_id     = current_user["tenant_id"],
        config        = config,
    )
    return {"status": "accepted", "datasource_id": datasource_id, "schema_name": schema_name}


# ─────────────────────────────────────────────────────────────────────────────
# Connection update — repoint an existing datasource (preview, then apply)
#
# Registered BEFORE the /{datasource_id} DELETE route is irrelevant here (the
# paths don't collide), but note both routes carry a literal suffix so they
# can never be mistaken for a path parameter.
#
# ROLE CHOICE: both use "api:datasource:create". There is no *:update role
# anywhere in this codebase, and inventing one would need it provisioned in
# Keycloak before anybody could use the feature. Repointing a datasource is
# strictly more powerful than creating one, so reusing the create role is the
# conservative reading rather than a loosening.
# ─────────────────────────────────────────────────────────────────────────────

@router.post(
    "/{datasource_id}/connection-preview",
    response_model=ConnectionPreviewResponse,
    summary="Dry-run a connection change and report annotation overlap",
    description=(
        "Tests the supplied connection details against an EXISTING datasource "
        "and reports how much of its current annotation work would survive "
        "the change — without writing anything or disturbing the live "
        "connection pool.\n\n"
        "The `verdict` field drives the UI: `safe` to apply, `warn` to apply "
        "with visible consequences, `blocked` to refuse. A blocked verdict is "
        "re-checked independently by PUT /{id}/connection, so ignoring it "
        "client-side achieves nothing.\n\n"
        "Always HTTP 200 for a reachable datasource — a failed database "
        "connection is a valid result reported in the body, not an HTTP error."
    ),
)
async def preview_connection_update(
    datasource_id: str,
    payload:       DatasourceConnectionUpdate,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:create")),
) -> ConnectionPreviewResponse:
    try:
        result = await service.preview_connection_update(
            datasource_id = datasource_id,
            payload       = payload,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return ConnectionPreviewResponse(**result)

    # Before ValueError — MissingCredentialFileError subclasses it, and a
    # missing wallet upload is a 400 the caller can act on, not a 404.
    except MissingCredentialFileError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to preview connection change: {exc}",
        )


@router.put(
    "/{datasource_id}/connection",
    response_model=DatasourceResponse,
    summary="Repoint a datasource at a different database, keeping its annotations",
    description=(
        "Applies new connection details to an existing datasource. Existing "
        "table/column annotations are PRESERVED (they are keyed by datasource "
        "and schema, not by host), and are re-keyed automatically if the "
        "schema name changed.\n\n"
        "Re-runs the preview server-side and returns 409 if the change would "
        "orphan every annotation — in that case the data source should be "
        "onboarded fresh instead.\n\n"
        "After applying, run schema-drift detection "
        "(POST /api/v1/annotations/{ds}/{schema}/detect-deviations) to see "
        "exactly what changed in the new database."
    ),
)
async def apply_connection_update(
    datasource_id:    str,
    payload:          DatasourceConnectionUpdate,
    db:               DB,
    background_tasks: BackgroundTasks,
    request:          Request,
    current_user:     dict = Depends(require_role("api:datasource:create")),
) -> DatasourceResponse:
    try:
        result = await service.apply_connection_update(
            datasource_id = datasource_id,
            payload       = payload,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )

    # ConnectionUpdateBlockedError subclasses ValueError, so it MUST be caught
    # first or a blocked update would surface as a 404.
    except ConnectionUpdateBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except MissingCredentialFileError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to update connection: {exc}",
        )

    datasource = result["datasource"]
    preview    = result["preview"]
    new_schema = datasource.get("default_schema")

    # Roles are derived from the live table list, so a repoint can expose
    # tables that have no table:{name}:read role yet. Same helper the create
    # path uses; it already accepts only_datasource_id.
    #
    # Known limitation (pre-existing): the sync is create-only, so roles for
    # tables that disappeared are left dangling. Harmless — they simply grant
    # access to nothing — but worth knowing before auditing Keycloak.
    background_tasks.add_task(
        _sync_keycloak_roles_for_new_datasource,
        datasource_id=datasource_id,
    )

    # Re-embed the NEW schema for M3. This is the same full-schema job
    # /reconcile schedules, and it is what evicts embeddings describing the
    # old database (context_builder deletes rows for tables not in the fresh
    # keep-list) and rebuilds the AGE join graph that _purge_stale_graphs
    # just cleared.
    if new_schema:
        background_tasks.add_task(
            _reindex_schema_after_connection_update,
            datasource_id=datasource_id,
            schema_name=new_schema,
            tenant_id=current_user["tenant_id"],
        )

    record_request_activity(
        background_tasks,
        current_user=current_user,
        request=request,
        action="datasource_updated",
        resource_type="datasource",
        resource_id=datasource_id,
        details={
            "name":                datasource.get("name"),
            "engine":              datasource.get("engine"),
            "host":                datasource.get("host"),
            "database":            datasource.get("database_name"),
            "schema":              new_schema,
            "verdict":             preview.get("verdict"),
            "matched_tables":      preview.get("overlap", {}).get("matched_count"),
            "missing_tables":      preview.get("overlap", {}).get("missing_count"),
            "annotations_rekeyed": result.get("annotations_rekeyed", 0),
        },
    )

    return DatasourceResponse(**datasource)


async def _reindex_schema_after_connection_update(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
) -> None:
    """
    Background re-embed of the whole schema after a repoint.

    Own AsyncSessionLocal because background tasks run after the request's
    session has committed and closed — the same pattern annotations' auto-
    reindex and the M7 activity writer already use. Never raises: the
    datasource row is already updated, and a failed reindex is recoverable by
    the next explicit /index or /reconcile.
    """
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.context_builder import index_schema

    async with AsyncSessionLocal() as db:
        try:
            result = await index_schema(
                datasource_id = datasource_id,
                schema_name   = schema_name,
                tenant_id     = tenant_id,
                db            = db,
            )
            await db.commit()
            logger.info(
                "Reindexed after connection update: datasource=%s schema=%s result=%s",
                datasource_id, schema_name, result,
            )
        except Exception as exc:
            await db.rollback()
            logger.warning(
                "Reindex after connection update failed (non-fatal): "
                "datasource=%s schema=%s err=%s",
                datasource_id, schema_name, exc,
            )


@router.patch(
    "/{datasource_id}/deactivate",
    response_model=DatasourceResponse,
    summary="Deactivate a saved datasource",
    description=(
        "Sets is_active=False on a datasource without deleting it. "
        "Schema browsing is blocked until the connection is re-tested successfully. "
        "Re-test (POST /{id}/test) re-activates the connection if it succeeds."
    ),
)
async def deactivate_datasource(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("feat:datasource:create")),
) -> DatasourceResponse:
    """Deactivates a saved datasource. Re-test to reactivate."""
    try:
        result = await service.deactivate_datasource(
            datasource_id = datasource_id,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )
        return DatasourceResponse(**result)

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.get(
    "/{datasource_id}/annotation-summary",
    response_model=AnnotationSummaryResponse,
    summary="Count of tables/columns annotated on this datasource",
    description=(
        "Read-only counts from the metadata DB only — no live target-DB connection "
        "involved, so it works even when the datasource is unreachable. Powers the "
        "delete-confirmation dialog so 'this cannot be undone' comes with real numbers."
    ),
)
async def get_annotation_summary(
    datasource_id: str,
    db:            DB,
    current_user:  dict = Depends(require_role("api:datasource:delete")),
) -> AnnotationSummaryResponse:
    try:
        result = await service.get_annotation_summary(
            datasource_id, current_user["tenant_id"], db,
        )
        return AnnotationSummaryResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.delete(
    "/{datasource_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a saved datasource",
    description=(
        "Permanently removes a datasource record and its encrypted credentials. "
        "This action is irreversible — the connection will need to be re-added manually."
    ),
)
async def delete_datasource(
    datasource_id:    str,
    db:               DB,
    background_tasks: BackgroundTasks,
    request:          Request,
    current_user:     dict = Depends(require_role("api:datasource:delete")),
) -> None:
    """
    Deletes a saved datasource. Returns 204 No Content on success.
    """
    try:
        # Resolve the name BEFORE deleting — the Keycloak roles this datasource
        # owns are keyed by name, and after the delete the row (and its name) is
        # gone. Returns None if the id doesn't belong to this tenant; the delete
        # below then raises the ValueError that 404s the request.
        ds_name = await service.get_datasource_name(
            datasource_id, current_user["tenant_id"], db,
        )

        deleted_name = await service.delete_datasource(
            datasource_id = datasource_id,
            tenant_id     = current_user["tenant_id"],
            db            = db,
        )

        # ── C1 — invalidate the result cache ────────────────────────────────
        # The datasource is gone; any cached answer derived from it is now
        # unreachable data. Cheap insurance against a deleted-then-recreated
        # datasource reusing an id and serving the old tenant's rows.
        from app.modules.nl_query.result_cache import get_cache as get_result_cache
        get_result_cache().invalidate_datasource(datasource_id)

        # ── Auto-role purge hook ────────────────────────────────────────────
        # Inverse of the create hook: fires AFTER the 204, removing
        # feat:{name}:read and every {name}:table:{table}:read this datasource
        # owned. Best-effort — see _purge_keycloak_roles_for_deleted_datasource.
        if ds_name:
            background_tasks.add_task(
                _purge_keycloak_roles_for_deleted_datasource,
                datasource_name=ds_name,
            )
        # M7 Story 116900 — activity trail. The name is carried in details
        # because the id points at a row that no longer exists.
        record_request_activity(
            background_tasks,
            current_user=current_user,
            request=request,
            action="datasource_deleted",
            resource_type="datasource",
            resource_id=datasource_id,
            details={"name": deleted_name},
        )

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
