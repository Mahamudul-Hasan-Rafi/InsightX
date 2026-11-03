"""
app/modules/model_config/router.py

M9 — Tenant Model Configuration API.

Mounted at `/api/v1/model-config` in `app/main.py`.

Auth model
──────────
- READS (`GET /`, `GET /available/*`) are open to any authenticated user
  in the tenant — the effective config is useful context even for
  non-admins ("what model is going to answer my question?").
- WRITES (`PUT /`, `DELETE /openrouter-key`, `POST /test-openrouter`)
  are gated on the `insightx-admin` realm role. The `require_role(...)`
  helper's admin bypass (see `app/core/guards.py:39`) makes
  `Depends(require_role("insightx-admin"))` do exactly what we want:
  admins pass, everyone else gets a 403. This mirrors how other modules
  guard mutating operations behind a role name string — no new gating
  primitive needed.

The response body NEVER includes the raw or encrypted OpenRouter API key
— see `schemas.ModelConfigResponse.has_api_key`.
"""
from __future__ import annotations

from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.guards import require_role
from app.core.security import get_current_user
from app.db.session import get_db
from app.modules.model_config import service, token_usage_service
from app.modules.model_config.schemas import (
    AvailableCloudEmbedModelsResponse,
    AvailableCloudModelsResponse,
    AvailableLocalModelsResponse,
    ModelConfigResponse,
    ModelConfigUpsert,
    TestOpenRouterKeyRequest,
    TestOpenRouterKeyResponse,
    UsagePeriod,
    UsageActivityResponse,
    UsageResponse,
)

CurrentUser = Annotated[dict, Depends(get_current_user)]
# Insightx-admin realm role required for writes. `require_role`'s admin
# bypass handles this cleanly — see the module docstring above.
AdminUser   = Annotated[dict, Depends(require_role("insightx-admin"))]
DB          = Annotated[AsyncSession, Depends(get_db)]

router = APIRouter()


# ─────────────────────────────────────────────────────────────────────────
# GET / — read effective config (any authenticated user)
# ─────────────────────────────────────────────────────────────────────────


@router.get(
    "",
    response_model=ModelConfigResponse,
    summary="Get the tenant's effective model configuration",
)
@router.get(
    "/",
    response_model=ModelConfigResponse,
    include_in_schema=False,
)
async def get_config(
    current_user: CurrentUser,
    db:           DB,
) -> ModelConfigResponse:
    row = await service.get_config_view(tenant_id=current_user["tenant_id"], db=db)
    await db.commit()  # persist any bootstrap-seeded row
    return row


# ─────────────────────────────────────────────────────────────────────────
# PUT / — admin upsert
# ─────────────────────────────────────────────────────────────────────────


@router.put(
    "",
    response_model=ModelConfigResponse,
    summary="Update the tenant's model configuration (admin only)",
)
@router.put(
    "/",
    response_model=ModelConfigResponse,
    include_in_schema=False,
)
async def upsert_config(
    payload:      ModelConfigUpsert,
    current_user: AdminUser,
    db:           DB,
) -> ModelConfigResponse:
    try:
        result = await service.upsert_config(
            payload,
            tenant_id=current_user["tenant_id"],
            db=db,
        )
        await db.commit()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# ─────────────────────────────────────────────────────────────────────────
# DELETE /openrouter-key — admin wipe
# ─────────────────────────────────────────────────────────────────────────


@router.delete(
    "/openrouter-key",
    response_model=ModelConfigResponse,
    summary="Wipe the OpenRouter API key and disable cloud (admin only)",
)
async def wipe_openrouter_key(
    current_user: AdminUser,
    db:           DB,
) -> ModelConfigResponse:
    result = await service.wipe_openrouter_key(
        tenant_id=current_user["tenant_id"],
        db=db,
    )
    await db.commit()
    return result


# ─────────────────────────────────────────────────────────────────────────
# GET /available/local — Ollama /api/tags proxy
# ─────────────────────────────────────────────────────────────────────────


@router.get(
    "/available/local",
    response_model=AvailableLocalModelsResponse,
    summary="List models installed on the tenant's configured Ollama",
)
async def list_local_models(
    current_user: CurrentUser,
    db:           DB,
) -> AvailableLocalModelsResponse:
    return await service.list_local_models(
        tenant_id=current_user["tenant_id"],
        db=db,
    )


# ─────────────────────────────────────────────────────────────────────────
# GET /available/cloud — OpenRouter /api/v1/models proxy
# ─────────────────────────────────────────────────────────────────────────


@router.get(
    "/available/cloud",
    response_model=AvailableCloudModelsResponse,
    summary="List OpenRouter models available with the tenant's saved API key",
)
async def list_cloud_models(
    current_user: CurrentUser,
    db:           DB,
) -> AvailableCloudModelsResponse:
    return await service.list_cloud_models(
        tenant_id=current_user["tenant_id"],
        db=db,
    )


# ─────────────────────────────────────────────────────────────────────────
# GET /available/cloud-embed — OpenRouter /api/v1/embeddings/models proxy
#
# Deliberately a SEPARATE endpoint from /available/cloud, not a query param
# on it — the chat catalog (GET /api/v1/models) doesn't list embedding
# models at all; OpenRouter exposes them at a different endpoint entirely,
# with a different response shape (dimensions instead of context_length/
# tool-support). See service.list_cloud_embed_models.
# ─────────────────────────────────────────────────────────────────────────


@router.get(
    "/available/cloud-embed",
    response_model=AvailableCloudEmbedModelsResponse,
    summary="List OpenRouter EMBEDDING models available with the tenant's saved API key",
)
async def list_cloud_embed_models(
    current_user: CurrentUser,
    db:           DB,
) -> AvailableCloudEmbedModelsResponse:
    return await service.list_cloud_embed_models(
        tenant_id=current_user["tenant_id"],
        db=db,
    )


# ─────────────────────────────────────────────────────────────────────────
# POST /test-openrouter — validate a candidate key without persisting it
# ─────────────────────────────────────────────────────────────────────────


@router.post(
    "/test-openrouter",
    response_model=TestOpenRouterKeyResponse,
    summary="Validate an OpenRouter API key (admin only, never persisted)",
)
async def test_openrouter_key(
    payload:      TestOpenRouterKeyRequest,
    current_user: AdminUser,  # noqa: ARG001 — used purely for auth gating
) -> TestOpenRouterKeyResponse:
    return await service.test_openrouter_key(
        api_key=payload.api_key,
        endpoint=payload.endpoint,
    )


# ─────────────────────────────────────────────────────────────────────────
# GET /usage — token usage aggregates for the Settings modal (Story 115263)
# ─────────────────────────────────────────────────────────────────────────


@router.get(
    "/usage",
    response_model=UsageResponse,
    summary=(
        "Aggregated LLM token usage & estimated cost for the caller's tenant. "
        "Any authenticated user can read (non-admins see the usage panel too)."
    ),
)
async def get_usage(
    current_user: CurrentUser,
    db:           DB,
    period:       UsagePeriod = Query(
        "month",
        description="Aggregation window. Month = current calendar month (matches the budget reset).",
    ),
) -> UsageResponse:
    """
    Returns totals + per-provider breakdown + a zero-filled daily bucket
    series (see `token_usage_service.get_usage` for the response shape).

    Read is intentionally NOT admin-only — a non-admin using the platform
    benefits from seeing "the SQL you just ran cost $0.003" too. Writes
    (budget threshold) remain admin-gated via PUT /model-config/.
    """
    return await token_usage_service.get_usage(
        tenant_id=current_user["tenant_id"], period=period, db=db,
    )


@router.get(
    "/usage/activity",
    response_model=UsageActivityResponse,
    summary="Activity of the tenant's OpenRouter key, OpenRouter-style, from the app's own log",
)
async def get_usage_activity(
    current_user: CurrentUser,
    db:           DB,
    days: int = Query(30, ge=1, le=token_usage_service.ACTIVITY_MAX_DAYS,
                      description="Rolling window of whole days ending today (1 = today)."),
    tz:   str = Query("UTC", max_length=64,
                      description="IANA time zone the days are counted in, e.g. Asia/Dhaka."),
) -> UsageActivityResponse:
    """
    Spend, requests, tokens, cache-hit rate and blended $/1M for calls made
    with the tenant's OpenRouter key, with the previous window of the same
    length for comparison, and daily spend stacked by model. Read access
    matches GET /usage (any authenticated user).
    """
    try:
        return await token_usage_service.get_activity(
            tenant_id=current_user["tenant_id"], days=days, tz_name=tz, db=db)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# The unused `Response` import is kept for parity with other routers'
# 204 patterns — future endpoints (e.g. a "revalidate cache" no-content
# action) will need it. Silence linters if they complain.
_ = Response
