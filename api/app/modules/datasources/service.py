# api/app/modules/datasources/service.py
#
# PURPOSE:
#   Business logic layer. No HTTP awareness — no Request/Response objects.
#   Called by the router; calls the encryptor, tester, and ORM.
#
# PUBLIC FUNCTIONS:
#   test_datasource_connection()   — test before save (plaintext credentials from form)
#   create_datasource()            — encrypt + persist a new datasource
#   list_datasources()             — tenant-scoped list, credentials always stripped
#   retest_saved_datasource()      — re-test a SAVED datasource using stored credentials
#   get_datasource_schema()        — discover schema objects for a saved datasource
#
# WHY retest_saved_datasource() IS IMPORTANT:
#   The /test endpoint tests BEFORE saving (credentials come from the form in plaintext).
#   After saving, the user may want to re-test the connection (e.g., after a DB restart,
#   or from the list page) WITHOUT re-entering credentials.
#   retest_saved_datasource() loads the saved record, decrypts credentials, and re-tests.
#   This is also the function called after an app restart — the saved credentials
#   survive restarts because they are stored encrypted in the metadata DB.

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select, update as sql_update, delete as sa_delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.datasource import Datasource
from app.core.datasource_pool import pool_manager
from app.modules.datasources.credential_encryptor import encrypt, decrypt
from app.modules.datasources.connection_tester import test_connection, classify_error
from app.modules.datasources.schema_inspector import discover_schema, browse_schema_tables as _browse_tables, search_schema_tables as _search_tables, inspect_table_columns as _inspect_columns
from app.modules.datasources.schemas import DatasourcePayload

logger = logging.getLogger(__name__)


# =============================================================================
# Exceptions
# =============================================================================

class DatasourceInactiveError(ValueError):
    """
    Raised when a runtime operation is attempted on a deactivated datasource.
    The single raise site is _datasource_runtime_config — every caller inherits
    this check automatically without needing explicit guards.
    """


class DatasourceConnectionError(RuntimeError):
    """
    Raised when a LIVE operation against the target datasource (schema
    discovery, table browse/search, column introspection) fails at the
    driver/network level — e.g. the target DB is down, the listener has no
    matching service registered, credentials were rotated, etc.

    str(exc) is already a clean, classified, user-safe message (see
    connection_tester.classify_error) — the same category/message shape the
    /test endpoint returns. Routers should surface str(exc) directly rather
    than the raw underlying driver exception, which routinely contains
    vendor error codes, connection IDs and multi-line driver internals that
    have no business reaching an end user (see _run_live_schema_op below).
    """


async def _run_live_schema_op(engine: str, coro):
    """
    Await a coroutine that talks to a LIVE target datasource, translating
    any raised exception into a DatasourceConnectionError with a clean,
    classified message instead of letting the raw driver exception propagate
    (previously surfaced verbatim in HTTP error bodies — e.g. Oracle's
    "DPY-6005: cannot connect to database (CONNECTION_ID=...)\n DPY-6001:
    Service 'x' is not registered with the listener..." shown straight to
    the end user). The raw exception is still logged server-side — that
    detail is exactly what someone debugging the actual outage needs, it
    just doesn't belong in a user-facing error message.
    """
    try:
        return await coro
    except TimeoutError as exc:
        # A timeout here is NOT a connection-attempt timeout, which is all
        # classify_error knows how to describe ("timed out after 10 seconds"
        # for any message containing "timeout"). Two kinds reach this point:
        #   - the pool's own acquire timeout, whose message we wrote ourselves
        #     in datasource_pool._acquire_message and which already names the
        #     right cause (busy pool vs. unreachable server) — show it as is;
        #   - an asyncio.wait_for deadline in schema_inspector, which carries
        #     an EMPTY message, so the user previously got nothing useful.
        # (On Python 3.11+ asyncio.TimeoutError IS TimeoutError, so this one
        # clause covers both.)
        logger.warning(
            "Live schema operation timed out (engine=%s): %s", engine, exc or "deadline",
        )
        raise DatasourceConnectionError(
            str(exc)
            or "The database did not answer in time. It may be busy or slow to "
               "reach; try again in a moment."
        ) from exc
    except Exception as exc:
        classified = classify_error(engine, exc)
        logger.exception(
            "Live schema operation failed (engine=%s, category=%s)",
            engine, classified["category"],
        )
        raise DatasourceConnectionError(classified["message"]) from exc


class MissingCredentialFileError(ValueError):
    """
    A file-backed credential (Oracle wallet, Kerberos keytab) has no path in
    the request AND none stored to fall back on.

    Its own class so the router can answer 400 (the caller must upload a file)
    rather than the 404 a bare ValueError maps to — "data source not found" is
    a actively misleading answer to "you didn't attach a wallet".

    Subclasses ValueError, so it MUST be caught before ValueError in routers —
    the same ordering constraint DatasourceInactiveError and
    ConnectionUpdateBlockedError already carry.
    """


# =============================================================================
# Public Service Functions
# =============================================================================

async def test_datasource_connection(payload: DatasourcePayload) -> dict:
    """
    Tests a connection WITHOUT saving anything.
    Called by POST /test — credentials come from the wizard form in plaintext.

    This is the "pre-save test": the user has filled the form but hasn't saved yet.
    We test the connection to give immediate feedback, then they can save.

    Args:
        payload: Validated DatasourcePayload with plaintext credentials

    Returns:
        Connection test result dict from connection_tester.test_connection()
    """
    # Convert Pydantic model to plain dict for the driver layer
    config = payload.model_dump()
    return await test_connection(config)


async def get_datasource_name(
    datasource_id: str,
    tenant_id:     str,
    db:            AsyncSession,
) -> str | None:
    """
    Resolve a datasource's human name from its id, scoped to the tenant.

    Used by authorization: table access is granted via datasource-scoped client
    roles named ``{datasource_name}:table:{table_name}:read`` (see
    app/core/guards.py::get_allowed_tables), so the caller must translate the
    datasource_id it holds into the name that forms the role prefix.

    Returns None if no such datasource exists for this tenant — which makes
    get_allowed_tables() deny all tables by default (safe for a bad/foreign id).
    """
    try:
        ds_uuid = uuid.UUID(datasource_id)
    except (ValueError, AttributeError):
        return None
    result = await db.execute(
        select(Datasource.name).where(
            Datasource.id == ds_uuid,
            Datasource.tenant_id == tenant_id,
        )
    )
    return result.scalar_one_or_none()


async def create_datasource(
    payload:   DatasourcePayload,
    tenant_id: str,
    user_id:   str,
    db:        AsyncSession,
) -> dict:
    """
    Creates and persists a new datasource record.

    The plaintext credentials are ENCRYPTED before the DB write.
    The raw credentials dict never touches the datasources table.

    Args:
        payload:   Validated DatasourcePayload (credentials in plaintext)
        tenant_id: From the authenticated session — never from the request body
        user_id:   For the created_by audit field
        db:        Injected AsyncSession from get_db()

    Returns:
        Safe datasource dict (all sensitive fields stripped)

    Raises:
        ValueError: If a datasource with this name already exists for the tenant
    """
    # Check for duplicate name within the tenant first.
    # The DB UNIQUE constraint also enforces this, but this gives a friendlier message.
    existing = await db.execute(
        select(Datasource).where(
            Datasource.tenant_id == tenant_id,
            Datasource.name      == payload.name,
        )
    )
    if existing.scalar_one_or_none():
        raise ValueError(f"A data source named '{payload.name}' already exists for this tenant.")

    # Encrypt credentials — the ONLY place encryption happens for new datasources
    encrypted_creds = encrypt(payload.credentials.model_dump())

    tls = payload.tls

    datasource = Datasource(
        id                    = uuid.uuid4(),
        name                  = payload.name,
        tenant_id             = tenant_id,
        engine                = payload.engine.value,
        host                  = payload.host,
        port                  = payload.port,
        database_name         = payload.database,
        oracle_connection_type= payload.oracle_connection_type.value if payload.oracle_connection_type else None,
        auth_method           = payload.auth_method.value,
        encrypted_credentials = encrypted_creds,
        tls_enabled           = tls.enabled            if tls else False,
        tls_verify_server_cert= tls.verify_server_cert if tls else True,
        tls_mode              = tls.mode               if tls else None,
        tls_ca_cert_path      = tls.ca_cert_path       if tls else None,
        tls_client_cert_path  = tls.client_cert_path   if tls else None,
        tls_client_key_path   = tls.client_key_path    if tls else None,
        default_schema        = payload.default_schema or None,
        created_by            = user_id,
    )

    db.add(datasource)
    # flush() sends the INSERT to the DB within the open transaction.
    # The session in get_db() calls commit() after the route handler returns.
    await db.flush()

    return _mask_sensitive_fields(datasource)


async def list_datasources(
    tenant_id: str,
    db: AsyncSession,
    allowed_datasources: set[str] | None = None,
) -> list[dict]:
    """
    Returns all datasources registered under a given tenant.
    Credentials and cert paths are ALWAYS stripped from the response.

    After an app restart, this function returns the full list of previously
    registered datasources — connections do NOT disappear on restart because
    they are persisted in the metadata DB.

    Args:
        tenant_id:           From the authenticated session
        db:                  Injected AsyncSession
        allowed_datasources: Datasource names to include (from
                              guards.get_allowed_datasources() — feat:{name}:read
                              client roles). None means unrestricted (admin
                              bypass) — every tenant datasource is returned.

    Returns:
        List of safe datasource dicts (most recent first)
    """
    result = await db.execute(
        select(Datasource)
        .where(Datasource.tenant_id == tenant_id)
        .order_by(Datasource.created_at.desc())
    )
    datasources = result.scalars().all()
    if allowed_datasources is not None:
        datasources = [ds for ds in datasources if ds.name in allowed_datasources]
    return [_mask_sensitive_fields(ds) for ds in datasources]


async def retest_saved_datasource(
    datasource_id: str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Re-tests a SAVED datasource using its stored (encrypted) credentials.

    This is the "post-save re-test": the user doesn't need to re-enter credentials.
    The stored AES-256-GCM blob is decrypted at call time, used for the test, and
    never written anywhere or returned in any response.

    This function also works after an app restart — the encrypted credentials
    survive in the metadata DB and are decrypted on demand.

    Args:
        datasource_id: UUID of the saved datasource
        tenant_id:     From the authenticated session (enforces tenant isolation)
        db:            Injected AsyncSession

    Returns:
        Connection test result dict (same shape as test_datasource_connection)

    Raises:
        ValueError: If the datasource is not found or doesn't belong to this tenant
    """
    ds = await _get_datasource(datasource_id, tenant_id, db)
    # check_active=False: re-test is the intended path to reactivate a deactivated
    # datasource, so it must bypass the active-check that guards all other callers.
    config = _datasource_runtime_config(ds, check_active=False)

    try:
        test_result = await test_connection(config)
    except Exception as exc:
        test_result = {
            "success":    False,
            "latency_ms": 0,
            "category":   "UNKNOWN",
            "message":    str(exc),
        }

    # Persist audit fields using a Core SQL UPDATE — avoids ORM attribute expiry
    # and server-default refresh issues (onupdate=func.now() on updated_at) that
    # cause MissingGreenlet errors when doing ORM flush after a long async operation.
    values: dict = {
        "last_tested_at":   datetime.now(timezone.utc).replace(tzinfo=None),
        "last_test_status": "success" if test_result["success"] else "failed",
    }
    if test_result["success"]:
        values["is_active"] = True

    await db.execute(
        sql_update(Datasource)
        .where(
            Datasource.id        == uuid.UUID(datasource_id),
            Datasource.tenant_id == tenant_id,
        )
        .values(**values)
    )

    return test_result


async def get_datasource_schema(
    datasource_id: str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Discovers the schema objects accessible to a saved datasource's credentials.
    Implements US 107151: Permission-Scoped Object Browser.

    Decrypts stored credentials, connects to the target DB, runs introspection
    queries, then disconnects. No user data is read — only schema metadata.

    Args:
        datasource_id: UUID of the saved datasource
        tenant_id:     From the authenticated session
        db:            Injected AsyncSession

    Returns:
        Schema discovery result with namespaces, tables, views, and summary counts

    Raises:
        ValueError: If the datasource is not found or doesn't belong to this tenant
    """
    ds = await _get_datasource(datasource_id, tenant_id, db)
    config = _datasource_runtime_config(ds)

    schema_data = await _run_live_schema_op(ds.engine, discover_schema(config))

    return {
        "datasource_id":   datasource_id,
        "datasource_name": ds.name,
        "engine":          ds.engine,
        **schema_data,
    }


async def browse_datasource_tables(
    datasource_id: str,
    schema_name:   str,
    offset:        int,
    limit:         int,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Returns a paginated list of tables/views for a single schema within a saved datasource.

    Args:
        datasource_id: UUID of the saved datasource
        schema_name:   The schema to browse (must not be empty)
        offset:        Objects to skip (pagination cursor)
        limit:         Max objects to return per page
        tenant_id:     From the authenticated session
        db:            Injected AsyncSession

    Returns:
        {datasource_id, datasource_name, engine, schema_name, objects,
         total_tables, total_views, offset, limit, has_more}

    Raises:
        ValueError: If the datasource is not found or schema_name is empty
    """
    if not schema_name or not schema_name.strip():
        raise ValueError("schema_name must not be empty")

    ds = await _get_datasource(datasource_id, tenant_id, db)
    config = _datasource_runtime_config(ds)

    browse_data = await _run_live_schema_op(
        ds.engine, _browse_tables(config, schema_name.strip(), offset, limit),
    )

    return {
        "datasource_id":   datasource_id,
        "datasource_name": ds.name,
        "engine":          ds.engine,
        "schema_name":     schema_name.strip(),
        **browse_data,
    }


async def get_table_columns(
    datasource_id: str,
    schema_name:   str,
    table_name:    str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    if not schema_name or not schema_name.strip():
        raise ValueError("schema_name must not be empty")
    if not table_name or not table_name.strip():
        raise ValueError("table_name must not be empty")

    ds = await _get_datasource(datasource_id, tenant_id, db)
    config = _datasource_runtime_config(ds)

    columns = await _run_live_schema_op(
        ds.engine, _inspect_columns(config, schema_name.strip(), table_name.strip()),
    )

    return {
        "datasource_id":   datasource_id,
        "datasource_name": ds.name,
        "engine":          ds.engine,
        "schema_name":     schema_name.strip(),
        "table_name":      table_name.strip(),
        "columns":         columns,
    }


async def search_datasource_tables(
    datasource_id: str,
    schema_name:   str,
    search_query:  str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Searches for tables/views by name within a saved datasource's schema.

    Args:
        datasource_id: UUID of the saved datasource
        schema_name:   The schema to search in
        search_query:  Partial table name to search for (case-insensitive)
        tenant_id:     From the authenticated session
        db:            Injected AsyncSession

    Returns:
        {datasource_id, datasource_name, engine, schema_name, objects, total}

    Raises:
        ValueError: If the datasource is not found, schema_name is empty, or search_query is empty
    """
    if not schema_name or not schema_name.strip():
        raise ValueError("schema_name must not be empty")
    if not search_query or not search_query.strip():
        raise ValueError("search_query must not be empty")

    ds = await _get_datasource(datasource_id, tenant_id, db)
    config = _datasource_runtime_config(ds)

    search_data = await _run_live_schema_op(
        ds.engine, _search_tables(config, schema_name.strip(), search_query.strip()),
    )

    return {
        "datasource_id":   datasource_id,
        "datasource_name": ds.name,
        "engine":          ds.engine,
        "schema_name":     schema_name.strip(),
        **search_data,
    }


async def deactivate_datasource(
    datasource_id: str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Deactivates a saved datasource without deleting it.
    Sets is_active=False, preventing schema/table browsing until re-tested successfully.

    Raises:
        ValueError: If the datasource is not found or doesn't belong to this tenant
    """
    ds = await _get_datasource(datasource_id, tenant_id, db)
    ds.is_active = False
    await db.flush()
    await db.refresh(ds)
    await pool_manager.invalidate(datasource_id)
    return _mask_sensitive_fields(ds)


async def get_datasource_runtime_config(
    datasource_id: str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Returns the runtime connection config (with decrypted credentials) for a datasource.
    Used by other modules that need to open a connection without needing the ORM object.

    Raises:
        ValueError: If the datasource is not found or doesn't belong to this tenant
    """
    ds = await _get_datasource(datasource_id, tenant_id, db)
    return _datasource_runtime_config(ds)


async def get_annotation_summary(
    datasource_id: str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    How much annotation work exists on this datasource right now — table and
    column counts, across every schema it's ever had.

    Purely a metadata-DB count (no live target-DB connection involved), so
    it works even when the datasource is unreachable/failed — the exact
    state a user is most likely to be in right when they're tempted to
    delete-and-recreate instead of using Edit/connection-preview. Powers the
    delete confirmation dialog: showing "12 tables, 84 columns will be
    permanently deleted" is what a generic "this cannot be undone" caption
    can't convey, and is why this exists — see the incident where a user
    deleted and re-created a datasource by hand instead of repointing its
    connection, silently losing every annotation with no warning of scale.
    """
    from app.db.models.annotation import ColumnAnnotation, TableAnnotation

    # Existence + tenant-ownership check only; the datasource row itself
    # carries nothing this needs.
    await _get_datasource(datasource_id, tenant_id, db)
    ds_uuid = uuid.UUID(datasource_id)

    table_count = await db.scalar(
        select(func.count()).select_from(TableAnnotation).where(
            TableAnnotation.datasource_id == ds_uuid,
            TableAnnotation.tenant_id     == tenant_id,
        )
    )
    column_count = await db.scalar(
        select(func.count()).select_from(ColumnAnnotation).where(
            ColumnAnnotation.datasource_id == ds_uuid,
            ColumnAnnotation.tenant_id     == tenant_id,
        )
    )
    return {"table_count": table_count or 0, "column_count": column_count or 0}


async def delete_datasource(
    datasource_id: str,
    tenant_id:     str,
    db:            AsyncSession,
) -> str:
    """
    Permanently deletes a saved datasource and its encrypted credentials.
    Also cascades deletion to all annotation data (table/column annotations and
    relationships) since those tables have no FK constraint to datasources.

    Args:
        datasource_id: UUID of the datasource to delete
        tenant_id:     From the authenticated session (enforces tenant isolation)
        db:            Injected AsyncSession

    Returns:
        The deleted datasource's name, captured before the DELETE. The router
        writes it into the M7 activity trail (Story 116900) — that table has no
        FK to datasources precisely so a "who deleted what" record outlives the
        row, and an id alone would be unreadable once the row is gone.

    Raises:
        ValueError: If the datasource is not found or doesn't belong to this tenant
    """
    from app.modules.annotations.service import delete_datasource_annotations

    ds = await _get_datasource(datasource_id, tenant_id, db)
    # Read the name BEFORE the delete — after db.delete()/flush() the instance
    # is expired and touching it would re-query a row that no longer exists.
    deleted_name = ds.name

    # Which schemas did this datasource have graph state under? Collected
    # BEFORE the delete, because the CASCADE below removes the very rows that
    # record the answer. `default_schema` alone is not enough: a repoint can
    # leave annotations under a previous schema name, and each one has its own
    # slice of the AGE join graph.
    graph_schemas = await _schemas_with_state(datasource_id, tenant_id, db)
    if ds.default_schema:
        graph_schemas.add(ds.default_schema)

    # Remove all M2 annotation data for this datasource before deleting the record.
    await delete_datasource_annotations(datasource_id, db)

    await db.delete(ds)
    await db.flush()

    # Purge the GRAPHS. The relational tables look after themselves — seven of
    # them carry ON DELETE CASCADE since migration 0010 — but Apache AGE stores
    # datasource_id inside an `agtype` property on a label table, so there is no
    # foreign key and there cannot be one. Nothing else in the delete path
    # touches it.
    #
    # THIS IS NOT HOUSEKEEPING. Orphaned vertices are what caused the join-path
    # outage repaired in migration 0013: 49 of 91 Table vertices belonged to
    # datasources that no longer existed, and duplicate graphids among that dead
    # weight made AGE's variable-length-edge engine abort EVERY traversal, for
    # every datasource, with `insert_vertex_entry: failed due to duplicate`.
    # A deleted datasource's leftovers break the live ones.
    #
    # Best-effort, matching the repoint path this reuses: the row is already
    # gone, and a graph left behind is recoverable (re-run the purge, or
    # re-index) whereas a delete that fails half-way is not.
    await _purge_stale_graphs(datasource_id, tenant_id, *graph_schemas)

    # Close and forget the connection pool — its credentials are about to be
    # gone, so nothing should keep talking to the target database with them.
    await pool_manager.invalidate(datasource_id)

    return deleted_name


async def _schemas_with_state(
    datasource_id: str, tenant_id: str, db: AsyncSession,
) -> set[str]:
    """
    Every schema name this datasource has left state under.

    Unions the annotation, embedding and relationship tables rather than
    trusting `default_schema` alone: a connection repoint rewrites `schema_name`
    on the annotation rows, and an older name can still own a slice of the AGE
    graph that nothing else would ever point at again. The caller adds
    `default_schema` so a datasource with no annotations at all still gets its
    (probably empty) slice purged.

    Must be called BEFORE the row is deleted — the CASCADE removes the very
    rows that record the answer.
    """
    from sqlalchemy import text as _text

    rows = (await db.execute(
        _text("""
            SELECT schema_name FROM table_annotations
             WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
            UNION
            SELECT schema_name FROM m3_table_embeddings
             WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
            UNION
            SELECT schema_name FROM table_relationships
             WHERE datasource_id = CAST(:ds AS uuid) AND tenant_id = :tid
        """),
        {"ds": str(datasource_id), "tid": tenant_id},
    )).all()
    return {r[0] for r in rows if r[0]}


# =============================================================================
# Internal helpers
# =============================================================================

async def _get_datasource(datasource_id: str, tenant_id: str, db: AsyncSession) -> Datasource:
    result = await db.execute(
        select(Datasource).where(
            Datasource.id        == uuid.UUID(datasource_id),
            Datasource.tenant_id == tenant_id,
        )
    )
    ds = result.scalar_one_or_none()
    if ds is None:
        raise ValueError(f"Data source '{datasource_id}' not found.")
    return ds


def _build_runtime_config(
    *,
    pool_key:               str,
    engine:                 str,
    host:                   str,
    port:                   int,
    database:               str,
    oracle_connection_type: Optional[str],
    auth_method:            str,
    credentials:            dict,
    tls:                    Optional[dict],
) -> dict:
    """
    THE runtime connection config shape — one definition, two sources.

    Consumed by schema_inspector, connection_tester and the pool manager. It
    used to be hand-built in two places: once from a saved ORM row
    (_datasource_runtime_config) and once from an unsaved payload
    (_candidate_runtime_config, for the connection-update preview).

    That duplication was a silent-failure trap rather than mere repetition.
    Adding a connection field later — a timeout, a search_path override, a new
    auth parameter — only forces an edit to whichever function the author
    happens to know about. Miss the preview's copy and the dry run introspects
    with a config that no longer matches what apply persists, which breaks the
    "preview honestly predicts apply" property the entire two-step design
    rests on. Nothing would fail; the preview would just quietly start lying.

    `pool_key` rather than `datasource_id` in the signature because the
    preview deliberately passes a SYNTHETIC key (see _preview_pool_key) so a
    dry run cannot read through — or replace — the live pool. The dict key
    stays "datasource_id" because that is what every consumer reads.
    """
    return {
        # Lets app/core/datasource_pool.py key connection pools per-datasource.
        # Every code path that runs a live query or browses a schema builds
        # its config through this function, so this is the single place needed
        # to make pooling work everywhere at once (see
        # app/modules/nl_query/executor.py and schema_inspector.py).
        "datasource_id":          pool_key,
        "engine":                 engine,
        "host":                   host,
        "port":                   port,
        "database":               database,
        "oracle_connection_type": oracle_connection_type,
        "auth_method":            auth_method,
        "credentials":            credentials,
        "tls": tls if (tls and tls.get("enabled")) else {"enabled": False},
    }


def _datasource_runtime_config(datasource: Datasource, *, check_active: bool = True) -> dict:
    """
    Runtime connection config for a SAVED datasource.

    check_active=True (default): raises DatasourceInactiveError if the datasource is
    deactivated — this is the single enforcement point for all runtime DB operations.
    Pass check_active=False ONLY from retest_saved_datasource, which is the intended
    path to reactivate a deactivated connection.

    The active check lives HERE rather than in _build_runtime_config because
    it is this path's concern: a candidate config being previewed has no
    is_active to speak of.
    """
    if check_active and not datasource.is_active:
        raise DatasourceInactiveError(
            "Datasource is inactive. Reactivate or re-test the datasource before using it."
        )

    return _build_runtime_config(
        pool_key               = str(datasource.id),
        engine                 = datasource.engine,
        host                   = datasource.host,
        port                   = datasource.port,
        database               = datasource.database_name,
        oracle_connection_type = datasource.oracle_connection_type,
        auth_method            = datasource.auth_method,
        credentials            = decrypt(datasource.encrypted_credentials),
        tls                    = {
            "enabled":            datasource.tls_enabled,
            "verify_server_cert": datasource.tls_verify_server_cert,
            "mode":               datasource.tls_mode,
            "ca_cert_path":       datasource.tls_ca_cert_path,
            "client_cert_path":   datasource.tls_client_cert_path,
            "client_key_path":    datasource.tls_client_key_path,
        } if datasource.tls_enabled else None,
    )


def _mask_sensitive_fields(datasource: Datasource) -> dict:
    """
    Converts an ORM Datasource instance to a safe API-response dict.

    Fields stripped (NEVER returned to any client):
      encrypted_credentials  — AES-256-GCM blob
      tls_*_cert_path        — Server-side filesystem paths

    Fields added (presence indicators only):
      has_credentials  — True if credentials are stored (without revealing them)
      has_ca_cert      — True if a CA cert file is configured
      has_client_cert  — True if a client cert file is configured

    Args:
        datasource: Raw ORM model instance from a DB query

    Returns:
        Safe dict ready for the DatasourceResponse Pydantic model
    """
    return {
        "id":                     str(datasource.id),
        "name":                   datasource.name,
        "tenant_id":              datasource.tenant_id,
        "engine":                 datasource.engine,
        "host":                   datasource.host,
        "port":                   datasource.port,
        "database_name":          datasource.database_name,
        "oracle_connection_type": datasource.oracle_connection_type,
        "auth_method":            datasource.auth_method,
        "tls_enabled":            datasource.tls_enabled,
        "tls_mode":               datasource.tls_mode,
        "created_at":             datasource.created_at.isoformat() if datasource.created_at else None,
        "updated_at":             datasource.updated_at.isoformat() if datasource.updated_at else None,
        "created_by":             datasource.created_by,
        "last_tested_at":         datasource.last_tested_at.isoformat() if datasource.last_tested_at else None,
        "last_test_status":       datasource.last_test_status,
        "default_schema":         datasource.default_schema,
        "is_active":              datasource.is_active,
        # Presence flags only — never the actual values
        "has_credentials":        bool(datasource.encrypted_credentials),
        "has_ca_cert":            bool(datasource.tls_ca_cert_path),
        "has_client_cert":        bool(datasource.tls_client_cert_path),
    }



# =============================================================================
# Connection update — repoint an EXISTING datasource at a different database
# =============================================================================
#
# WHY THIS EXISTS
#   Connection details used to be write-once: the only way to change a host,
#   database or password was DELETE + re-create, and delete_datasource() calls
#   delete_datasource_annotations(), which HARD-DELETES every table/column
#   annotation and relationship for that datasource. The real workflow —
#   annotate a partial sample DB, then receive the live one — therefore threw
#   away all annotation work.
#
# WHY IT IS SAFE TO REPOINT
#   Every downstream artifact is keyed on
#   (datasource_id, schema_name, table_name[, column_name]) and NOTHING is
#   keyed on host/port/database/username — uq_table_annotation,
#   uq_column_annotation, uq_m3_table_embeddings and uq_kg_column_embeddings
#   key all agree on this. Keeping datasource_id fixed therefore preserves the
#   annotations, and M2's existing drift detector then reports what changed.
#
# THE FOUR HAZARDS, and where each is handled:
#   1. The connection pool is keyed by datasource_id alone and is NEVER
#      re-validated against the config it was built from
#      (core/datasource_pool.py) — stale pooled connections would keep serving
#      the OLD database. -> apply_connection_update invalidates it.
#   2. schema_inspector._connect_pooled() REQUIRES config["datasource_id"], so
#      a dry run must pass one — and passing the real one would hit that same
#      stale pool. -> the preview uses a synthetic key (_preview_pool_key).
#   3. The Apache AGE join graph is MERGE-only with no delete path anywhere, so
#      old JOINS_ON edges would feed wrong join hints to NL-to-SQL forever.
#      -> apply purges the graph for the old schema before the reindex.
#   4. Annotations are keyed by schema NAME, so a rename (EKYC_TEST -> EKYC)
#      orphans them. -> apply re-keys schema_name across the three tables.

# Below this fraction of surviving annotated tables the update still applies,
# but the preview flags it so the user sees the damage before confirming.
_OVERLAP_WARN_THRESHOLD = 0.5


def _preview_pool_key(datasource_id: str) -> str:
    """
    Pool key for a DRY RUN against candidate credentials.

    Deliberately NOT the real datasource_id: pools are cached per id and never
    compared against the config they were built with, so reusing the real key
    would either read the old database through the stale pool or replace the
    live pool as a side effect of a preview the user may well cancel.
    """
    return f"{datasource_id}::preview"


# Which auth method OWNS each file-backed credential path. Carrying a path
# forward without checking this is how a wallet path ends up inside password
# credentials — see _merge_retained_file_credentials.
_FILE_CREDENTIAL_OWNER = {
    "wallet_location": "wallet",
    "keytab_path":     "kerberos",
}

# Human-readable "you must upload this" message per method, used when neither
# the request nor the stored blob has a path.
_MISSING_FILE_MESSAGE = {
    "wallet":   "No Oracle Wallet is stored for this data source — upload the wallet file.",
    "kerberos": "No Kerberos keytab is stored for this data source — upload the keytab file.",
}


def _merge_retained_file_credentials(incoming: dict, stored: dict) -> dict:
    """
    Carry forward file-backed credentials the user did not re-upload.

    Oracle wallets and Kerberos keytabs live on disk (uploaded via
    POST /upload) and the credential blob holds only their path. Someone
    changing just a port should not have to re-locate the original .sso file,
    so an absent/blank path field means "keep what is stored".

    encrypt() replaces the whole blob, so the merged dict must be complete.

    TWO RULES, both of which matter:

    1. A path is only carried forward when the INCOMING method actually owns
       it. Without this check, switching a wallet datasource to password auth
       injected the stale `wallet_location` into a PasswordCredentials dict
       and encrypt() persisted the combination. Harmless at connect time (the
       password driver ignores it), but switching back to wallet later would
       silently resurrect a path pointing at a file nobody uploaded in that
       session — a credential store that quietly remembers things it was told
       to forget is not one you can reason about.

    2. This function is where "absent means keep stored" is ENFORCED, not just
       applied. The update schema makes the path optional so the request can
       omit it (see CredentialsUpdate); if there is also nothing stored to
       fall back on, that has to fail HERE with a message that says what to
       do. Otherwise it surfaces much later as a bare KeyError from
       oracle_driver.py's `credentials["wallet_location"]`.
    """
    merged = dict(incoming)
    method = merged.get("method")

    for path_field, owner_method in _FILE_CREDENTIAL_OWNER.items():
        if method != owner_method:
            # Not this method's field. Drop any inherited value rather than
            # letting it ride along into the encrypted blob.
            merged.pop(path_field, None)
            continue

        if not merged.get(path_field):
            # Gate on the INCOMING method only. On the stored side the
            # presence of the path is itself the signal — a blob carrying a
            # `wallet_location` is a wallet blob, whether or not it also
            # records `method` (older rows may predate the discriminator).
            retained = stored.get(path_field)
            if not retained:
                raise MissingCredentialFileError(_MISSING_FILE_MESSAGE[owner_method])
            merged[path_field] = retained

    return merged


def _candidate_runtime_config(
    payload, stored_credentials: dict, *, pool_key: str, credentials: Optional[dict] = None,
) -> dict:
    """
    Runtime config for the CANDIDATE connection — the same shape as
    _datasource_runtime_config(), built from an unsaved payload, with the pool
    key supplied by the caller (see _preview_pool_key). Both go through
    _build_runtime_config so the two can never drift apart.

    `credentials` lets a caller pass an ALREADY-merged credential dict rather
    than paying for the merge twice on the apply path.
    """
    merged = credentials if credentials is not None else _merge_retained_file_credentials(
        payload.credentials.model_dump(), stored_credentials
    )
    tls = payload.tls
    return _build_runtime_config(
        pool_key               = pool_key,
        engine                 = payload.engine.value,
        host                   = payload.host,
        port                   = payload.port,
        database               = payload.database,
        oracle_connection_type = (
            payload.oracle_connection_type.value if payload.oracle_connection_type else None
        ),
        auth_method            = payload.auth_method.value,
        credentials            = merged,
        tls                    = {
            "enabled":            tls.enabled,
            "verify_server_cert": tls.verify_server_cert,
            "mode":               tls.mode,
            "ca_cert_path":       tls.ca_cert_path,
            "client_cert_path":   tls.client_cert_path,
            "client_key_path":    tls.client_key_path,
        } if (tls and tls.enabled) else None,
    )


async def _annotated_table_names(
    datasource_id: str, schema_name: str, tenant_id: str, db: AsyncSession,
) -> set[str]:
    """
    Tables that currently carry annotation work, under `schema_name`.

    Includes tables that only have ColumnAnnotation rows: put_table_annotations
    creates the parent TableAnnotation row only when a description is supplied,
    so column-only tables are a real, reachable case and their annotations are
    just as much work to lose.
    """
    from app.db.models.annotation import ColumnAnnotation, TableAnnotation

    ds_uuid = uuid.UUID(datasource_id)
    names: set[str] = set()

    for model in (TableAnnotation, ColumnAnnotation):
        rows = await db.execute(
            select(model.table_name).where(
                model.datasource_id == ds_uuid,
                model.schema_name   == schema_name,
                model.tenant_id     == tenant_id,
                model.is_stale      == False,  # noqa: E712
            )
        )
        names.update(r[0] for r in rows.all())

    return names


async def preview_connection_update(
    datasource_id: str,
    payload,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    DRY RUN for repointing a datasource. Writes NOTHING and leaves the live
    connection pool untouched, so a cancelled preview is a complete no-op.

    Returns a ConnectionPreviewResponse-shaped dict whose `verdict` is:
      blocked — connection failed, the new schema is not there, or the swap
                would orphan EVERY existing annotation
      warn    — applies, but a material share of annotations will not survive
                (or the engine changed, which retypes every column)
      safe    — go ahead

    Raises ValueError if the datasource does not exist for this tenant.
    """
    ds = await _get_datasource(datasource_id, tenant_id, db)

    # No is_active check on purpose: fixing the credentials of a datasource
    # that was deactivated because it stopped connecting is a primary use case.
    stored_credentials = decrypt(ds.encrypted_credentials)
    old_schema = ds.default_schema or ""
    new_schema = payload.default_schema

    pool_key = _preview_pool_key(datasource_id)
    config = _candidate_runtime_config(payload, stored_credentials, pool_key=pool_key)

    annotated = await _annotated_table_names(datasource_id, old_schema, tenant_id, db)
    engine_changed = ds.engine != payload.engine.value
    schema_renamed = old_schema != new_schema

    def _result(verdict, reason, connection, live_tables=None):
        live = live_tables or set()
        matched = sorted(annotated & live)
        missing = sorted(annotated - live)
        added = sorted(live - annotated)
        return {
            "verdict": verdict,
            "reason": reason,
            "connection": connection,
            "current": {
                "schema_name": old_schema,
                "annotated_table_count": len(annotated),
                "live_table_count": 0,
            },
            "incoming": {
                "schema_name": new_schema,
                "annotated_table_count": 0,
                "live_table_count": len(live),
            },
            "overlap": {
                "matched": matched,
                "missing": missing,
                "added": added,
                "matched_count": len(matched),
                "missing_count": len(missing),
                "added_count": len(added),
                "matched_pct": (len(matched) / len(annotated)) if annotated else 0.0,
            },
            "schema_renamed": schema_renamed,
            "engine_changed": engine_changed,
        }

    # --- 1. Can we even reach it? test_connection does its own dialling and
    #        never touches the pool, so this is safe to run first. ------------
    connection = await test_connection(config)
    if not connection.get("success"):
        return _result(
            "blocked",
            connection.get("message") or "Unable to connect with the provided details. Please verify your connection settings.",
            connection,
        )

    # --- 2. Introspect the candidate under the SYNTHETIC pool key, and always
    #        drop that pool afterwards so a preview leaves nothing behind. ----
    try:
        # Scoped to the candidate schema — see discover_schema()'s docstring.
        # This preview only ever reads the one `new_schema` namespace out of
        # the result, so there is no reason to pay for every other schema on
        # the instance (and, on Oracle, real reason not to — see the ABC).
        live = await discover_schema(config, new_schema)
        namespace = next(
            (ns for ns in live.get("namespaces", []) if ns.get("name") == new_schema),
            None,
        )
    except Exception as exc:
        # Same principle as DatasourceConnectionError elsewhere in this module:
        # the raw exception (driver internals, connection IDs) has no business
        # reaching an end user, so it's classified into a clean message here
        # too rather than interpolated directly (as this line previously did).
        classified = classify_error(ds.engine, exc)
        logger.exception("Preview schema read failed (engine=%s)", ds.engine)
        return _result("blocked", classified["message"], connection)
    finally:
        await pool_manager.invalidate(pool_key)

    if namespace is None:
        return _result(
            "blocked",
            f"The schema '{new_schema}' was not found on the new database. "
            f"Please verify the schema name in your connection settings.",
            connection,
        )

    # Views count too: TableAnnotation does not distinguish them, and neither
    # does the drift detector.
    live_tables = (
        {t["name"] for t in namespace.get("tables", [])}
        | {v["name"] for v in namespace.get("views", [])}
    )

    # --- 3. Verdict ---------------------------------------------------------
    matched_count = len(annotated & live_tables)

    if annotated and matched_count == 0:
        return _result(
            "blocked",
            f"None of the {len(annotated)} documented tables were found in "
            f"'{new_schema}'. This looks like a different database rather than "
            f"a newer version of the same one — please add it as a new "
            f"connection instead.",
            connection, live_tables,
        )

    if not annotated:
        return _result(
            "safe",
            "Nothing is annotated on this data source yet, so there is no "
            "annotation work to lose.",
            connection, live_tables,
        )

    matched_pct = matched_count / len(annotated)

    if engine_changed:
        return _result(
            "warn",
            f"The database engine will change from {ds.engine} to "
            f"{payload.engine.value}. Every annotated column will be flagged "
            f"for review on the next schema drift scan, since data types are "
            f"stored differently across engines.",
            connection, live_tables,
        )

    if matched_pct < _OVERLAP_WARN_THRESHOLD:
        return _result(
            "warn",
            f"Only {matched_count} of {len(annotated)} annotated tables "
            f"({matched_pct:.0%}) were found in the new database. The remaining "
            f"tables will be marked as stale — their annotations are kept for "
            f"reference but no longer used.",
            connection, live_tables,
        )

    return _result(
        "safe",
        f"{matched_count} of {len(annotated)} annotated tables carry over"
        + (f", and the schema is renamed to '{new_schema}'." if schema_renamed else "."),
        connection, live_tables,
    )


class ConnectionUpdateBlockedError(ValueError):
    """
    The requested repoint would orphan every existing annotation (or cannot
    connect at all). Router maps this to 409 CONFLICT.

    Subclasses ValueError so it must be caught BEFORE ValueError in routers —
    same ordering constraint DatasourceInactiveError already has.
    """


async def _rekey_annotations_schema(
    datasource_id: str, old_schema: str, new_schema: str, tenant_id: str, db: AsyncSession,
) -> int:
    """
    Move every annotation row from `old_schema` to `new_schema`.

    Annotations are keyed by schema NAME (uq_table_annotation is
    (datasource_id, schema_name, table_name)), so a test->live cutover that
    also renames the schema — EKYC_TEST -> EKYC — would otherwise strand all of
    them under a name nobody browses, and the drift detector would 404 because
    _scan() cannot find the configured schema live.

    Safe against the unique constraints: the caller has already confirmed via
    preview that the datasource has no rows under the new schema name (it is a
    rename, not a merge).

    Returns the number of rows moved, for the audit trail.
    """
    from app.db.models.annotation import ColumnAnnotation, TableAnnotation, TableRelationship

    ds_uuid = uuid.UUID(datasource_id)
    moved = 0

    for model in (TableAnnotation, ColumnAnnotation, TableRelationship):
        result = await db.execute(
            sql_update(model)
            .where(
                model.datasource_id == ds_uuid,
                model.schema_name   == old_schema,
                model.tenant_id     == tenant_id,
            )
            .values(schema_name=new_schema)
        )
        moved += int(result.rowcount or 0)

    return moved


async def apply_connection_update(
    datasource_id: str,
    payload,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    """
    Repoint a datasource at a different database, preserving its annotations.

    Re-runs the preview SERVER-SIDE and refuses a blocked verdict — the
    client's own preview result is never trusted, so a caller that skips the
    UI or ignores the warning still cannot orphan an annotation set.

    Returns {"datasource": <masked dict>, "preview": <preview dict>,
             "annotations_rekeyed": int} so the caller can report what happened.

    Raises:
        ValueError                     — datasource not found for this tenant
        ConnectionUpdateBlockedError   — verdict was "blocked"
    """
    preview = await preview_connection_update(datasource_id, payload, tenant_id, db)
    if preview["verdict"] == "blocked":
        raise ConnectionUpdateBlockedError(preview["reason"])

    # Yes, this re-fetches and re-decrypts what preview_connection_update
    # already resolved. Kept deliberately: preview is re-run server-side as a
    # SECURITY boundary (the client's verdict is never trusted), and threading
    # its internals back out would couple the two functions in a way that
    # makes it easy to accidentally skip the re-check later. The cost is one
    # SELECT — which the identity map largely absorbs — plus one AES decrypt,
    # on an action an admin performs a handful of times a year. Not worth
    # trading that isolation away.
    ds = await _get_datasource(datasource_id, tenant_id, db)
    old_schema = ds.default_schema or ""
    new_schema = payload.default_schema

    stored_credentials = decrypt(ds.encrypted_credentials)
    merged_credentials = _merge_retained_file_credentials(
        payload.credentials.model_dump(), stored_credentials
    )

    tls = payload.tls
    tls_enabled = bool(tls and tls.enabled)

    try:
        # Core SQL UPDATE rather than ORM attribute mutation: this runs AFTER
        # an awaited connection test, and service.retest_saved_datasource
        # documents that an ORM flush in that position raises MissingGreenlet.
        #
        # last_tested_at/last_test_status/is_active mirror the retest path —
        # we only get here on a successful connection, and repointing a
        # deactivated datasource at a working database should revive it.
        await db.execute(
            sql_update(Datasource)
            .where(Datasource.id == uuid.UUID(datasource_id))
            .values(
                engine=payload.engine.value,
                host=payload.host,
                port=payload.port,
                database_name=payload.database,
                oracle_connection_type=(
                    payload.oracle_connection_type.value
                    if payload.oracle_connection_type else None
                ),
                default_schema=new_schema,
                auth_method=payload.auth_method.value,
                encrypted_credentials=encrypt(merged_credentials),
                tls_enabled=tls_enabled,
                tls_verify_server_cert=(tls.verify_server_cert if tls_enabled else True),
                tls_mode=(tls.mode if tls_enabled else None),
                tls_ca_cert_path=(tls.ca_cert_path if tls_enabled else None),
                tls_client_cert_path=(tls.client_cert_path if tls_enabled else None),
                tls_client_key_path=(tls.client_key_path if tls_enabled else None),
                last_tested_at=datetime.now(timezone.utc).replace(tzinfo=None),
                last_test_status="success",
                is_active=True,
            )
        )

        rekeyed = 0
        if old_schema and old_schema != new_schema:
            rekeyed = await _rekey_annotations_schema(
                datasource_id, old_schema, new_schema, tenant_id, db
            )

        # M3 question-to-column vectors describe the previous connection.
        # Purge independently of KG discovery and rebuild on an explicit index.
        from app.db.models.nl_query import M3ColumnEmbedding
        await db.execute(sa_delete(M3ColumnEmbedding).where(
            M3ColumnEmbedding.datasource_id == uuid.UUID(datasource_id),
            M3ColumnEmbedding.tenant_id == tenant_id,
        ))

        await db.flush()
    finally:
        # MANDATORY, and in a finally so a half-applied update can never leave
        # a cached pool that disagrees with the stored row.
        #
        # Pools are keyed by datasource_id alone and _get_pool() never compares
        # the incoming config against the one the pool was built from, so
        # WITHOUT this every subsequent read — schema browsing, drift
        # detection, live NL-to-SQL — keeps hitting the OLD database and the
        # whole feature silently appears to do nothing. invalidate() is a
        # no-op when no pool exists, so the redundant call costs nothing.
        await pool_manager.invalidate(datasource_id)

    # Reload the ORM object from the database.
    #
    # NOT optional, and NOT what a second _get_datasource() would do. A plain
    # select() returns the IDENTITY-MAPPED object without overwriting its
    # already-loaded attributes (that is what populate_existing() exists to
    # override), so re-selecting here would return this same instance and
    # refresh nothing — pure wasted I/O that merely looks like a reload.
    #
    # The connection fields happen to be correct anyway, but only because
    # SQLAlchemy 2.0 defaults ORM-enabled UPDATE to synchronize_session="auto"
    # and every value above is a plain Python literal, so the "evaluate"
    # strategy writes them onto the in-memory object. That is an undocumented
    # dependency one edit from breaking: switch any value to a SQL expression
    # (e.g. last_tested_at=func.now()), add a non-evaluable WHERE, or pass
    # synchronize_session=False as a "performance tweak", and this endpoint
    # silently starts returning the OLD host and port after a successful
    # update.
    #
    # `updated_at` is ALREADY wrong without this: it comes from
    # onupdate=func.now(), a Core-level default appended by the compiler and
    # therefore absent from .values(), so "evaluate" never reconciles it — the
    # 200 response reported an updated_at that contradicted the stored row.
    #
    # deactivate_datasource() already does exactly this for the same reason.
    await db.refresh(ds)

    # The AGE join graph is MERGE-only with no delete path, so the old
    # database's JOINS_ON edges would otherwise survive forever and keep
    # feeding NL-to-SQL join hints for relationships that no longer exist.
    # Non-fatal: the row is already updated, and a stale graph degrades SQL
    # generation rather than breaking it.
    await _purge_stale_graphs(datasource_id, tenant_id, old_schema, new_schema)

    return {
        "datasource": _mask_sensitive_fields(ds),
        "preview": preview,
        "annotations_rekeyed": rekeyed,
    }


async def _purge_stale_graphs(
    datasource_id: str, tenant_id: str, *schemas: str,
) -> None:
    """
    Drop this datasource's graph state for the given schema(s).

    Called from two places with different reasons and the same mechanics:
      - a connection REPOINT, where the graphs describe the old database; and
      - a DELETE, where nothing should describe the datasource at all any more.
        AGE stores datasource_id inside an `agtype` property, so no ON DELETE
        CASCADE can reach it — see delete_datasource for what orphaned vertices
        did to the join graph.

    Best-effort throughout — both graphs are derived caches that the next
    index/discovery run rebuilds.

    Apache AGE: build_schema_graph_sync only ever MERGEs, so without an
    explicit purge the previous database's join edges persist indefinitely and
    find_join_paths_sync (which filters only on datasource_id) will keep
    handing them to the SQL generator.

    Schema discovery: kg_column_embeddings holds embeddings built from the OLD
    database's annotations, and kg_relationship_candidates holds containment
    ratios MEASURED against the OLD database's actual rows. Leaving those makes
    the review queue actively misleading rather than merely stale — a reviewer
    would see "97% containment, exact" on a candidate whose numbers came from a
    database this datasource no longer points at. The FKs on both tables are ON
    DELETE CASCADE, but a repoint is not a delete, so this purge has to be
    explicit.
    """
    import asyncio
    import logging as _logging

    _log = _logging.getLogger(__name__)

    for schema_name in {s for s in schemas if s}:
        try:
            from app.core.config import settings
            from app.modules.nl_query.schema_graph import purge_schema_graph_sync

            # Sync psycopg2 under the hood (AGE needs the LOAD/search_path
            # session setup), hence to_thread — same pattern context_builder
            # uses for build_schema_graph_sync.
            await asyncio.to_thread(
                purge_schema_graph_sync,
                settings.database_url.replace("+asyncpg", ""),
                datasource_id,
                tenant_id,
                schema_name,
            )
        except Exception:
            _log.warning(
                "AGE graph purge failed for datasource=%s schema=%s (non-fatal)",
                datasource_id, schema_name, exc_info=True,
            )

    try:
        from app.db.session import AsyncSessionLocal
        from app.modules.knowledge_graph import age_mirror, graph_store

        # Own session: this runs as a background step after the connection
        # update's own request session has already committed and closed, the
        # same pattern the annotation auto-reindex and the AGE rebuild use.
        async with AsyncSessionLocal() as _db:
            purged = await graph_store.purge_datasource(
                datasource_id=datasource_id, db=_db,
            )
            await _db.commit()
        if purged:
            _log.info(
                "Purged %d stale discovery column embedding(s) for datasource=%s",
                purged, datasource_id,
            )
        # And the AGE projection of the same data, which has no cascade at all.
        await age_mirror.purge_discovery_graph(datasource_id=datasource_id)
    except Exception:
        # Best-effort, like the AGE purge above: the discovery tables are a
        # derived cache that the next discovery run rebuilds, and a failure
        # here must not fail the datasource update.
        _log.info(
            "Discovery-graph purge skipped/failed for datasource=%s (non-fatal)",
            datasource_id, exc_info=True,
        )
