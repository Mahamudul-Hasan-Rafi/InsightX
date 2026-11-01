"""
app/modules/external_api/router.py

M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).

HTTP layer only — no business logic.

Two routers ship from this module, with deliberately different auth models:

  admin_router → /api/v1/admin/api-keys   — Keycloak session, admin-only.
                 Mint / list / revoke keys.
  router       → /api/v1/external/nl-query — X-API-Key header, no session.
                 The third-party-facing surface.

They live together because they are two halves of one feature (the thing that
issues credentials and the thing that consumes them), but nothing is shared
between their dependency stacks — an admin token cannot call the external
routes and a key cannot call the admin routes. That separation is the point.

WHY THE EXTERNAL ROUTER IS ITS OWN FILE AND PREFIX
──────────────────────────────────────────────────
Every route under `router` is reachable by anyone holding a valid key, with no
InsightX session and no Keycloak involvement at all. Keeping that blast radius
in one file with a loud docstring is far safer than interleaving key-auth and
session-auth endpoints in an otherwise uniformly-Keycloak-protected router —
the same argument public_share/router.py makes for its unauthenticated routes.

ERROR DETAIL IS DELIBERATELY THINNER ON THE EXTERNAL SURFACE
───────────────────────────────────────────────────────────
The internal NL-query router surfaces `str(exc)` on its 500 branch so the
in-app UI can show a developer the real failure. Here the generic branch
returns a fixed message and logs the detail server-side instead: raw pipeline
exceptions can carry target-database hostnames, ports, driver versions and
schema fragments, none of which should cross a tenant boundary to a
third-party integrator. Same posture public_share/router.py takes.
"""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.core.config import settings
from app.core.guards import require_role
from app.core.rate_limiter import client_ip_key, rate_limiter
from app.core.security import get_current_user
from app.db.models.api_key import (
    API_KEY_SCOPE_LABELS,
    API_KEY_SCOPES,
    SCOPE_DATASOURCE_READ,
    SCOPE_NL_QUERY_EXECUTE,
    ApiKey,
)
from app.db.session import get_db
from app.modules.external_api import activity_bridge, service
from app.modules.external_api.guard import (
    API_KEY_HEADER,
    api_key_rate_limit_key,
    require_api_key,
)
from app.modules.external_api.schemas import (
    ApiKeyCreateRequest,
    ApiKeyCreatedResponse,
    ApiKeyListResponse,
    ApiKeyResponse,
    ApiKeyScopeOption,
    ApiKeyScopesResponse,
    ExternalDatasource,
    ExternalDatasourceListResponse,
    ExternalQueryRequest,
    ExternalQueryResponse,
)

logger = logging.getLogger(__name__)

# Realm role, gated through require_role's admin bypass — the same AdminUser
# alias model_config/router.py uses.
AdminUser = Annotated[dict, Depends(require_role("insightx-admin"))]
DB        = Annotated[AsyncSession, Depends(get_db)]

admin_router = APIRouter()

# Per-key rate limit (Story 116901: "e.g. 60 requests/min"). Applied at router
# level so a future external route inherits it automatically rather than
# needing someone to remember.
router = APIRouter(
    dependencies=[
        Depends(
            rate_limiter(
                max_requests=settings.external_api_rate_limit_max_requests,
                window_seconds=settings.external_api_rate_limit_window_seconds,
                name="external_api",
                key_func=api_key_rate_limit_key,
            )
        ),
        # PLUS a per-IP floor. The per-key limiter above buckets on whatever
        # X-API-Key the caller sent, and it runs BEFORE require_api_key has
        # established that the key is real — so an unauthenticated client could
        # send a fresh random key on every request, land in a brand-new bucket
        # each time, and never trip the limit at all. Each of those requests
        # still costs an indexed SELECT before its 401, and each left a
        # permanent entry in the limiter's dict until the next sweep.
        #
        # Keying this one on the IP closes that: rotating the header changes the
        # per-key bucket but not the source address. Deliberately additive
        # rather than a replacement — legitimate integrators keep their per-key
        # quota (several hosts sharing one key still share it, several keys
        # behind one NAT still get their own), and only abuse from a single
        # origin meets the extra ceiling. It is set well above the per-key limit
        # so normal multi-key traffic from one egress IP is unaffected.
        Depends(
            rate_limiter(
                max_requests=settings.external_api_rate_limit_max_requests * 10,
                window_seconds=settings.external_api_rate_limit_window_seconds,
                name="external_api_ip",
                key_func=client_ip_key,
            )
        ),
    ]
)


def _actor_name(current_user: dict) -> str | None:
    """name → username → email, else None. Mirrors insights/router.py."""
    for key in ("name", "username", "email"):
        value = (current_user.get(key) or "").strip()
        if value:
            return value
    return None


# ─────────────────────────────────────────────────────────────────────────
# Admin — key management (Keycloak, admin-only)
# ─────────────────────────────────────────────────────────────────────────

@admin_router.get(
    "/scopes",
    response_model=ApiKeyScopesResponse,
    summary="List the API-key scope vocabulary",
)
async def list_scopes(
    current_user: AdminUser,  # noqa: ARG001 — used purely for auth gating
) -> ApiKeyScopesResponse:
    """
    Served from API_KEY_SCOPES so the Developers page's create-key form can't
    offer a scope the backend would reject.

    Declared BEFORE the "" / "/" collection routes purely for readability; it
    is a distinct literal path so ordering does not actually matter here the
    way it does for `/{id}`-style collisions.
    """
    return ApiKeyScopesResponse(
        scopes=[
            ApiKeyScopeOption(scope=s, label=API_KEY_SCOPE_LABELS.get(s, s))
            for s in API_KEY_SCOPES
        ]
    )


@admin_router.get("")
@admin_router.get(
    "/",
    response_model=ApiKeyListResponse,
    summary="List this tenant's API keys",
    include_in_schema=False,
)
async def list_api_keys(
    current_user: AdminUser,
    db:           DB,
) -> ApiKeyListResponse:
    try:
        result = await service.list_api_keys(current_user["tenant_id"], db)
        return ApiKeyListResponse(**result)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not load API keys: {exc}",
        )


@admin_router.post("", status_code=status.HTTP_201_CREATED)
@admin_router.post(
    "/",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Mint a new API key — the raw secret is returned exactly once",
    include_in_schema=False,
)
async def create_api_key(
    payload:      ApiKeyCreateRequest,
    current_user: AdminUser,
    db:           DB,
) -> ApiKeyCreatedResponse:
    """
    The `api_key` field in this response is the ONLY time the secret is ever
    transmitted or visible. It is not stored — losing it means revoking the
    key and minting another.
    """
    try:
        result, raw_key = await service.create_api_key(
            name=payload.name,
            scopes=payload.scopes,
            environment=payload.environment,
            tenant_id=current_user["tenant_id"],
            created_by=current_user["id"],
            created_by_name=_actor_name(current_user),
            db=db,
        )
        await db.commit()
        return ApiKeyCreatedResponse(**result, api_key=raw_key)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not create API key: {exc}",
        )


@admin_router.delete(
    "/{key_id}",
    response_model=ApiKeyResponse,
    summary="Revoke an API key (soft — takes effect immediately)",
)
async def revoke_api_key(
    key_id:       str,
    current_user: AdminUser,
    db:           DB,
) -> ApiKeyResponse:
    """
    Returns the updated key rather than 204, so the caller can render the new
    revoked state without a follow-up fetch. Revocation is soft: the row stays
    for the audit record. Idempotent — revoking twice is not an error.
    """
    try:
        result = await service.revoke_api_key(key_id, current_user["tenant_id"], db)
        await db.commit()
        return ApiKeyResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not revoke API key: {exc}",
        )


# ─────────────────────────────────────────────────────────────────────────
# External — third-party surface (X-API-Key)
# ─────────────────────────────────────────────────────────────────────────

@router.get(
    "/datasources",
    response_model=ExternalDatasourceListResponse,
    summary="List the datasources this key can query",
    description=(
        f"Requires the `{SCOPE_DATASOURCE_READ}` scope on the `{API_KEY_HEADER}` "
        "header's key.\n\n"
        "Returns only identifiers and display metadata — never host, port or "
        "credentials. Exists because the query endpoint is addressed by "
        "`datasource_id`, and an integrator has no other way to discover one."
    ),
)
async def list_external_datasources(
    db:      DB,
    api_key: ApiKey = Depends(require_api_key(SCOPE_DATASOURCE_READ)),
) -> ExternalDatasourceListResponse:
    from app.modules.datasources import service as datasource_service

    try:
        records = await datasource_service.list_datasources(
            tenant_id=api_key.tenant_id, db=db,
        )
    except Exception:
        logger.exception("External datasource listing failed (key=%s)", api_key.name)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not list datasources.",
        )

    items = [
        ExternalDatasource(
            id=str(r.get("id")),
            name=r.get("name") or "",
            engine=str(r.get("engine") or ""),
            default_schema=r.get("default_schema"),
        )
        for r in records
        # Inactive datasources can't be queried, so listing them would only
        # produce confusing downstream failures.
        if r.get("is_active", True)
    ]
    return ExternalDatasourceListResponse(items=items, total=len(items))


@router.post(
    "/{datasource_id}/query",
    response_model=ExternalQueryResponse,
    summary="Ask a natural-language question and get SQL + results back",
    description=(
        f"Requires the `{SCOPE_NL_QUERY_EXECUTE}` scope on the "
        f"`{API_KEY_HEADER}` header's key.\n\n"
        "Runs the same NL-to-SQL pipeline the InsightX chat uses, including "
        "the read-only SQL safety guard — generated SQL that is not a plain "
        "SELECT is rejected before execution.\n\n"
        "Rate limited per key; exceeding it returns 429."
    ),
)
async def external_query(
    datasource_id:    str,
    payload:          ExternalQueryRequest,
    request:          Request,
    background_tasks: BackgroundTasks,
    db:               DB,
    api_key:          ApiKey = Depends(require_api_key(SCOPE_NL_QUERY_EXECUTE)),
) -> ExternalQueryResponse:
    """
    Wraps `nl_query.service.run_query` rather than reimplementing anything —
    the safety validator, the retry cycles, the executor and the narrative
    generator are all the internal ones, so the external surface can never
    drift into being less safe than the internal one.
    """
    from app.core.rate_limiter import client_ip_key
    from app.modules.nl_query import service as nl_query_service
    from app.modules.nl_query.schema_exploration.service import activity_details as schema_activity_details

    try:
        result = await nl_query_service.run_query(
            datasource_id=datasource_id,
            schema_name=payload.schema_name,
            question=payload.question,
            tenant_id=api_key.tenant_id,
            # An API key is not a user. Attributing history to the admin who
            # minted the key keeps NLQueryHistory.user_id a real identity; the
            # key itself is identified in the activity trail below.
            user_id=api_key.created_by,
            db=db,
            # Labels the Langfuse trace as an external-API call (tracing only).
            trace_entry="external_api",
            # See guard.py: a key carries no per-table Keycloak roles, so there
            # is no set to derive. Keys are tenant- and capability-scoped only.
            allowed_tables=None,
            # And no DATA clearance either — explicitly, not by omission.
            #
            # Note the asymmetry with the line above: allowed_tables=None means
            # UNRESTRICTED, while Clearance.none() means the strictest possible
            # treatment. That is deliberate. An API key is an unattended
            # integration with no human accountable at request time, so it may
            # reach any table this tenant exposes but never reads a value the
            # governance policy masks. Granting clearance to a key would need a
            # new API-key scope and a deliberate decision; it is not something
            # to inherit by default.
            clearance=Clearance.none(),
            # Every call is recorded below, tagged with the key's name.
            audit_schema_exploration=False,
        )
        await db.commit()

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc))
    except RuntimeError as exc:
        # Pipeline-level failure (no SQL could be produced). Safe to surface —
        # this is the model's own explanation, not an internal stack detail.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        )
    except Exception:
        logger.exception(
            "External NL query failed (key=%s datasource=%s)", api_key.name, datasource_id
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The query could not be completed.",
        )

    # Story 116901: every external call is auditable, tagged with the key name.
    # After the response; never raises (see activity_bridge).
    background_tasks.add_task(
        activity_bridge.record_external_call,
        tenant_id=api_key.tenant_id,
        api_key_id=str(api_key.id),
        api_key_name=api_key.name,
        acting_user=api_key.created_by,
        resource_type="datasource",
        resource_id=datasource_id,
        ip_address=client_ip_key(request),
        details={
            "schema_name": payload.schema_name,
            "row_count":   result.get("row_count"),
            "exec_ms":     result.get("exec_ms"),
            **schema_activity_details(result.get("schema_exploration")),
        },
    )

    # The internal pipeline (executors/base.py's ExecutionResult, all three
    # engine executors, sql_executor_node, run_query) consistently returns
    # rows as list[list[Any]] — positional values with no keys, matching
    # nl_query/schemas.py's internal NLQueryResponse.rows: List[List[Any]].
    # The external contract is deliberately friendlier for third-party
    # callers: rows keyed by column name, matching `columns` already being
    # self-describing {name, type} objects. Nothing upstream builds that
    # shape, so it's assembled here from the same column-name list used for
    # the `columns` field below.
    raw_columns = result.get("columns") or []
    column_names = [
        c.get("name", "") if isinstance(c, dict) else str(c)
        for c in raw_columns
    ]
    columns = [
        {"name": name, "type": c.get("type") if isinstance(c, dict) else None}
        for name, c in zip(column_names, raw_columns)
    ]
    raw_rows = result.get("rows") or []
    rows = [dict(zip(column_names, row)) for row in raw_rows]

    return ExternalQueryResponse(
        sql=result.get("sql", ""),
        columns=columns,
        rows=rows,
        row_count=result.get("row_count", 0),
        narrative=result.get("narrative", ""),
    )


@router.get(
    "/health",
    summary="Verify an API key is valid without running a query",
    description=(
        f"Requires a valid, unrevoked key with the `{SCOPE_NL_QUERY_EXECUTE}` "
        "scope — i.e. it answers \"can this key actually run a query?\", not "
        "merely \"does this key exist?\", which is the question an integration "
        "smoke test wants. Costs no LLM call and touches no target database."
    ),
)
async def external_health(
    response: Response,
    api_key:  ApiKey = Depends(require_api_key(SCOPE_NL_QUERY_EXECUTE)),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {
        "ok":     True,
        "key":    api_key.name,
        "scopes": list(api_key.scopes or []),
    }
