"""
app/modules/model_config/service.py

M9 — Business logic for tenant Model Configuration.

Responsibilities
────────────────
1. Resolve the effective config for a tenant (auto-seed from
   `settings.ollama_*` on first request — see `get_effective_config`).
2. Validate + persist an admin's updates from the Settings modal
   (`upsert_config`), including AES-256-GCM encryption of a new
   OpenRouter API key using the shared datasource encryptor.
3. List available local (Ollama) and cloud (OpenRouter) models for the
   frontend pickers.
4. Test a candidate OpenRouter key without persisting it.

Called by `app/modules/model_config/router.py` and, for effective-config
reads, `app/core/llm_factory.py` (which lives outside the module so the
factory doesn't circularly depend on any single module's router).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.model_allowlist import (
    EMBED_MODELS_1024D,
    EXPORT_TOOL_CAPABLE_HINTS,
    intersect_available_embed_models,
)
from app.db.models.model_config import TenantModelConfig
from app.modules.datasources.credential_encryptor import encrypt as encrypt_creds
from app.modules.model_config import openrouter_client
from app.modules.model_config.schemas import (
    AvailableCloudModel,
    AvailableCloudModelsResponse,
    AvailableLocalModel,
    AvailableLocalModelsResponse,
    ModelConfigResponse,
    ModelConfigUpsert,
    TestOpenRouterKeyResponse,
)

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────
# Effective config (auto-seed on first read)
# ─────────────────────────────────────────────────────────────────────────


async def get_effective_config(*, tenant_id: str, db: AsyncSession) -> TenantModelConfig:
    """
    Return the tenant's config row, creating it from `.env` defaults if
    no row exists yet. The bootstrap makes an unconfigured tenant "just
    work" against whatever the operator set in the Ollama env vars —
    consistent with the pre-M9 behavior where every LLM call read the
    same `settings.ollama_*` values directly.

    Returns a live SQLAlchemy ORM object (NOT a dict) — callers may need
    to read specific attributes (`ollama_base_url`, `provider_sql`, etc.)
    without paying for a to-dict conversion. If the caller needs a
    frontend-safe response object, use `_to_response` below.
    """
    row = (
        await db.execute(
            select(TenantModelConfig).where(TenantModelConfig.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()

    if row is not None:
        return row

    # First-request bootstrap. Seed the row from the current .env values so
    # every downstream LLM call resolves identically to the pre-M9 behavior.
    row = TenantModelConfig(
        tenant_id                   = tenant_id,
        ollama_base_url             = settings.ollama_base_url,
        ollama_sql_model            = settings.ollama_sql_model,
        ollama_narrative_model      = settings.ollama_narrative_model,
        ollama_annotation_model     = settings.ollama_annotation_model,
        ollama_embed_model          = settings.ollama_embed_model,
        use_cloud                   = False,
        provider_sql                = "ollama",
        provider_narrative          = "ollama",
        provider_annotation         = "ollama",
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        # A concurrent request beat us to the insert — re-fetch and return
        # whichever row landed first.
        await db.rollback()
        row = (
            await db.execute(
                select(TenantModelConfig).where(TenantModelConfig.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()
        if row is None:  # pragma: no cover
            raise
    return row


# ─────────────────────────────────────────────────────────────────────────
# GET / — return frontend-safe view
# ─────────────────────────────────────────────────────────────────────────


async def get_config_view(*, tenant_id: str, db: AsyncSession) -> ModelConfigResponse:
    row = await get_effective_config(tenant_id=tenant_id, db=db)
    return await _response_with_budget(row, tenant_id=tenant_id, db=db)


async def _response_with_budget(
    row: TenantModelConfig, *, tenant_id: str, db: AsyncSession,
) -> ModelConfigResponse:
    """
    Build the frontend-safe response and attach a FRESH budget-status
    rollup. Every function that returns a `ModelConfigResponse` (get /
    upsert / wipe-key) routes through here so the Settings modal's banner
    is always current on the very next render.

    Lazy import to avoid a cycle: token_usage_service imports THIS module
    (for pricing lookups via get_effective_config).
    """
    from app.modules.model_config.token_usage_service import compute_budget_status
    budget = await compute_budget_status(tenant_id=tenant_id, db=db)
    return _to_response(row, budget_status=budget)


def _to_response(
    row: TenantModelConfig,
    *,
    budget_status: Optional[dict[str, Any]] = None,
) -> ModelConfigResponse:
    return ModelConfigResponse(
        ollama_base_url             = row.ollama_base_url,
        ollama_sql_model            = row.ollama_sql_model,
        ollama_narrative_model      = row.ollama_narrative_model,
        ollama_annotation_model     = row.ollama_annotation_model,
        ollama_embed_model          = row.ollama_embed_model,
        use_cloud                   = row.use_cloud,
        openrouter_endpoint         = row.openrouter_endpoint,
        has_api_key                 = bool(row.openrouter_encrypted_api_key),
        openrouter_sql_model        = row.openrouter_sql_model,
        openrouter_narrative_model  = row.openrouter_narrative_model,
        openrouter_annotation_model = row.openrouter_annotation_model,
        provider_sql                = row.provider_sql,           # type: ignore[arg-type]
        provider_narrative          = row.provider_narrative,     # type: ignore[arg-type]
        provider_annotation         = row.provider_annotation,    # type: ignore[arg-type]
        # `monthly_budget_usd` on the row is Decimal (NUMERIC column); coerce
        # to float for the wire — the response schema types it as float.
        monthly_budget_usd          = (
            float(row.monthly_budget_usd) if row.monthly_budget_usd is not None else None
        ),
        budget_status               = budget_status,   # type: ignore[arg-type]
        updated_at                  = row.updated_at.isoformat(),
    )


# ─────────────────────────────────────────────────────────────────────────
# PUT / — admin upsert
# ─────────────────────────────────────────────────────────────────────────


async def upsert_config(
    payload: ModelConfigUpsert,
    *,
    tenant_id: str,
    db: AsyncSession,
) -> ModelConfigResponse:
    """
    Merge the (partial) payload into the tenant's row. Encrypts a new
    OpenRouter API key on the fly. Validates the embed model against
    the 1024-dim allow-list. Raises `ValueError` for anything the
    frontend should surface as a 400.
    """
    row = await get_effective_config(tenant_id=tenant_id, db=db)

    # ── Local (Ollama) picks ──
    if payload.ollama_base_url is not None:
        row.ollama_base_url = payload.ollama_base_url.strip().rstrip("/")
    if payload.ollama_sql_model is not None:
        row.ollama_sql_model = payload.ollama_sql_model.strip()
    if payload.ollama_narrative_model is not None:
        row.ollama_narrative_model = payload.ollama_narrative_model.strip()
    if payload.ollama_annotation_model is not None:
        row.ollama_annotation_model = payload.ollama_annotation_model.strip()
    if payload.ollama_embed_model is not None:
        embed = payload.ollama_embed_model.strip()
        # Enforce the 1024-dim allow-list at the write boundary — the
        # frontend picker already filters to this list, but a rogue API
        # client would otherwise be able to break the pgvector index.
        if embed not in EMBED_MODELS_1024D:
            raise ValueError(
                f"Embedding model {embed!r} is not in the 1024-dim allow-list "
                f"(see app/core/model_allowlist.py). Changing to a differently-sized "
                f"model would invalidate every row in m3_table_embeddings. "
                f"Allowed: {sorted(EMBED_MODELS_1024D)}"
            )
        row.ollama_embed_model = embed

    # ── Cloud (OpenRouter) picks ──
    if payload.use_cloud is not None:
        row.use_cloud = payload.use_cloud
    if payload.openrouter_endpoint is not None:
        row.openrouter_endpoint = payload.openrouter_endpoint or None
    if payload.openrouter_sql_model is not None:
        row.openrouter_sql_model = payload.openrouter_sql_model.strip() or None
    if payload.openrouter_narrative_model is not None:
        row.openrouter_narrative_model = payload.openrouter_narrative_model.strip() or None
    if payload.openrouter_annotation_model is not None:
        row.openrouter_annotation_model = payload.openrouter_annotation_model.strip() or None

    # None = leave key alone. Empty string = wipe. Non-empty = replace.
    if payload.openrouter_api_key is not None:
        stripped_key = payload.openrouter_api_key.strip()
        if stripped_key == "":
            row.openrouter_encrypted_api_key = None
        else:
            # Wrap in a dict so decrypt() returns {"api_key": "..."} — matches
            # datasource-credential storage convention (encryptor is dict-in/dict-out).
            row.openrouter_encrypted_api_key = encrypt_creds({"api_key": stripped_key})

    # ── Per-task provider switches ──
    if payload.provider_sql is not None:
        row.provider_sql = payload.provider_sql
    if payload.provider_narrative is not None:
        row.provider_narrative = payload.provider_narrative
    if payload.provider_annotation is not None:
        row.provider_annotation = payload.provider_annotation

    # ── M9 Story 115263 — monthly cloud budget threshold ──
    # 0 (or a negative-clamped-to-0 value) → clear the budget (banner off).
    # A positive number → set / replace.
    # None (field omitted) → leave existing budget alone.
    if payload.monthly_budget_usd is not None:
        from decimal import Decimal
        if payload.monthly_budget_usd <= 0:
            row.monthly_budget_usd = None
        else:
            # Quantise to 2 decimal places to match NUMERIC(10,2) column shape
            # — Postgres would round anyway but silent rounding is a footgun
            # for accounting fields.
            row.monthly_budget_usd = Decimal(f"{payload.monthly_budget_usd:.2f}")

    # ── Cross-field consistency ──
    # If cloud is off, force provider_* back to Ollama so a stale
    # provider_sql='openrouter' can't sneak past into a live request.
    if not row.use_cloud:
        row.provider_sql        = "ollama"
        row.provider_narrative  = "ollama"
        row.provider_annotation = "ollama"

    # If cloud is on and a provider is set to openrouter, both a key and
    # a model must exist for that provider — refuse to save an obviously
    # broken combination rather than crash at inference time.
    if row.use_cloud:
        if not row.openrouter_encrypted_api_key:
            raise ValueError(
                "Cannot enable cloud without saving an OpenRouter API key first."
            )
        for purpose in ("sql", "narrative", "annotation"):
            if getattr(row, f"provider_{purpose}") == "openrouter":
                if not getattr(row, f"openrouter_{purpose}_model"):
                    raise ValueError(
                        f"provider_{purpose}='openrouter' but no cloud model chosen for '{purpose}'."
                    )

    await db.flush()
    await db.refresh(row)
    return await _response_with_budget(row, tenant_id=tenant_id, db=db)


async def wipe_openrouter_key(*, tenant_id: str, db: AsyncSession) -> ModelConfigResponse:
    """
    Wipe the encrypted API key and force `use_cloud=False`. Used by the
    DELETE /openrouter-key endpoint.
    """
    row = await get_effective_config(tenant_id=tenant_id, db=db)
    row.openrouter_encrypted_api_key = None
    row.use_cloud                    = False
    row.provider_sql                 = "ollama"
    row.provider_narrative           = "ollama"
    row.provider_annotation          = "ollama"
    await db.flush()
    await db.refresh(row)
    return await _response_with_budget(row, tenant_id=tenant_id, db=db)


# ─────────────────────────────────────────────────────────────────────────
# Available models
# ─────────────────────────────────────────────────────────────────────────


async def list_local_models(*, tenant_id: str, db: AsyncSession) -> AvailableLocalModelsResponse:
    """
    Probe the tenant's configured Ollama at `/api/tags` and return the
    installed model list, plus the subset that qualifies as embedding
    candidates.

    Uses the TENANT'S ollama_base_url (not `settings.ollama_base_url`)
    so a tenant using a different Ollama endpoint sees their own
    installed models.
    """
    row = await get_effective_config(tenant_id=tenant_id, db=db)
    base_url = row.ollama_base_url.rstrip("/")
    url = f"{base_url}/api/tags"

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            body = resp.json()
    except httpx.HTTPError as exc:
        logger.warning("Ollama /api/tags probe failed: %s", exc)
        return AvailableLocalModelsResponse(
            all_models=[],
            embed_candidates=[],
            ollama_reachable=False,
            error_message=f"Could not reach Ollama at {url}: {exc.__class__.__name__}",
        )
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("Ollama /api/tags returned unparsable JSON: %s", exc)
        return AvailableLocalModelsResponse(
            all_models=[],
            embed_candidates=[],
            ollama_reachable=False,
            error_message="Ollama returned an unparsable response.",
        )

    raw_models: list[dict[str, Any]] = body.get("models") or []
    all_models: list[AvailableLocalModel] = []
    for m in raw_models:
        name = m.get("name")
        if not name:
            continue
        all_models.append(
            AvailableLocalModel(
                name=name,
                size=m.get("size"),
                family=(m.get("details") or {}).get("family"),
            )
        )

    # Filter for the embedding picker
    embed_names = intersect_available_embed_models(m.name for m in all_models)
    embed_index = {m.name: m for m in all_models}
    embed_candidates = [embed_index[n] for n in embed_names if n in embed_index]

    return AvailableLocalModelsResponse(
        all_models=all_models,
        embed_candidates=embed_candidates,
        ollama_reachable=True,
    )


async def list_cloud_models(*, tenant_id: str, db: AsyncSession) -> AvailableCloudModelsResponse:
    """
    Fetch the OpenRouter model catalog using the tenant's saved API key.
    Returns an empty catalog with `error_message` set if no key is saved
    or OpenRouter refused the request.
    """
    row = await get_effective_config(tenant_id=tenant_id, db=db)
    if not row.openrouter_encrypted_api_key:
        return AvailableCloudModelsResponse(
            models=[],
            error_message="No OpenRouter API key saved. Add one in Settings to see cloud models.",
        )

    from app.modules.datasources.credential_encryptor import decrypt as decrypt_creds
    decrypted = decrypt_creds(row.openrouter_encrypted_api_key)
    api_key = str(decrypted.get("api_key") or "") if isinstance(decrypted, dict) else str(decrypted)
    if not api_key:
        return AvailableCloudModelsResponse(
            models=[],
            error_message="Saved API key is empty. Re-enter your OpenRouter key in Settings.",
        )

    raw = await openrouter_client.list_catalog(api_key, row.openrouter_endpoint)
    if raw is None:
        return AvailableCloudModelsResponse(
            models=[],
            error_message="Could not reach OpenRouter. Check network access and the endpoint URL.",
        )

    models: list[AvailableCloudModel] = []
    for entry in raw:
        model_id = entry.get("id")
        if not model_id:
            continue
        pricing = entry.get("pricing") or {}
        prompt_price = _safe_float(pricing.get("prompt"))
        completion_price = _safe_float(pricing.get("completion"))
        models.append(
            AvailableCloudModel(
                id=model_id,
                name=entry.get("name") or model_id,
                context_length=entry.get("context_length"),
                prompt_price=prompt_price,
                completion_price=completion_price,
                supports_tools=(model_id in EXPORT_TOOL_CAPABLE_HINTS),
            )
        )
    return AvailableCloudModelsResponse(models=models)


def _safe_float(value: Any) -> Optional[float]:
    """OpenRouter returns per-token prices as strings; parse defensively."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ─────────────────────────────────────────────────────────────────────────
# Test API key (never persists)
# ─────────────────────────────────────────────────────────────────────────


async def test_openrouter_key(
    *, api_key: str, endpoint: Optional[str]
) -> TestOpenRouterKeyResponse:
    result = await openrouter_client.probe_key(api_key, endpoint)
    return TestOpenRouterKeyResponse(**result)
