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
import re
from typing import Any, Optional

import json

import httpx
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.model_allowlist import (
    EXPORT_TOOL_CAPABLE_HINTS,
    OLLAMA_EMBED_MODELS_1024D,
    intersect_available_embed_models,
)
from app.db.models.model_config import TenantModelConfig
from app.modules.datasources.credential_encryptor import encrypt as encrypt_creds
from app.modules.model_config import openrouter_client
from app.modules.model_config.schemas import (
    AvailableCloudEmbedModel,
    AvailableCloudEmbedModelsResponse,
    AvailableCloudModel,
    AvailableCloudModelsResponse,
    AvailableLocalModel,
    AvailableLocalModelsResponse,
    ModelConfigResponse,
    ModelConfigUpsert,
    StageDefault,
    StageInfo,
    StageModelChoice,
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
        provider_embed              = "ollama",
    )
    try:
        # Enter before adding the seed: begin_nested() flushes earlier request
        # writes before opening its savepoint. A concurrent bootstrap collision
        # then rolls back only this insert, preserving chat/history writes and
        # any caller-owned enclosing retrieval savepoint.
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        # A concurrent request beat us to the insert — re-fetch and return
        # whichever row landed first. The savepoint already rolled back the
        # seed; session.rollback() here would erase unrelated request writes.
        row = (
            await db.execute(
                select(TenantModelConfig).where(TenantModelConfig.tenant_id == tenant_id)
            )
        ).scalar_one_or_none()
        if row is None:  # pragma: no cover
            raise
    return row


# ─────────────────────────────────────────────────────────────────────────
# Per-stage model choices (app/core/llm_stages.py, migration 0032)
# ─────────────────────────────────────────────────────────────────────────
#
# Stored in tenant_model_config.stage_models, which is deliberately NOT mapped
# on the ORM model: get_effective_config() runs on every LLM call, and a
# mapped column would make every call fail on a database without 0032.
# Reads go through to_jsonb(row) — `-> 'stage_models'` is simply NULL when the
# column does not exist, so the same SQL is valid before and after 0032 and
# can never abort the caller's transaction. Writes use Core SQL.


async def load_stage_models(*, tenant_id: str, db: AsyncSession) -> tuple[dict[str, dict], bool]:
    """
    Return ({stage id: {"provider", "model"}}, column_available).

    Only well-formed entries for known stages are returned, so a hand-edited
    or outdated row can never route a call somewhere unexpected.
    """
    from app.core.llm_stages import STAGE_IDS
    raw = (await db.execute(
        text("SELECT to_jsonb(t) -> 'stage_models' FROM tenant_model_config t WHERE t.tenant_id = :tid"),
        {"tid": tenant_id},
    )).scalar_one_or_none()
    if raw is None:
        # No row yet, or no 0032 column (NOT NULL DEFAULT '{}' makes a real
        # column always yield an object).
        return {}, await _stage_column_exists(db)
    if isinstance(raw, str):              # some drivers return JSONB as text
        raw = json.loads(raw)
    clean: dict[str, dict] = {}
    for stage_id, choice in (raw or {}).items():
        if stage_id not in STAGE_IDS or not isinstance(choice, dict):
            continue
        provider, model = choice.get("provider"), (choice.get("model") or "").strip()
        if provider in ("ollama", "openrouter") and model:
            clean[stage_id] = {"provider": provider, "model": model}
    return clean, True


async def _stage_column_exists(db: AsyncSession) -> bool:
    found = (await db.execute(text(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'tenant_model_config' AND column_name = 'stage_models' LIMIT 1"
    ))).scalar_one_or_none()
    return found is not None


def usable_stage_pick(choice: Optional[dict], cfg: TenantModelConfig) -> Optional[dict]:
    """
    A stored choice that can actually be served right now, else None (the
    stage then keeps its default). A cloud choice needs cloud enabled and a
    saved key — the same conditions the four slots need — so turning cloud
    off sends every stage back to its default rather than failing.
    """
    if not choice:
        return None
    if choice["provider"] == "openrouter":
        return choice if (cfg.use_cloud and cfg.openrouter_encrypted_api_key) else None
    return choice


async def stage_pick_for(*, stage_id: str, cfg: TenantModelConfig, tenant_id: str,
                         db: AsyncSession) -> Optional[dict]:
    """The choice llm_factory.get_chat(model_stage=...) should apply, or None."""
    choices, _ = await load_stage_models(tenant_id=tenant_id, db=db)
    return usable_stage_pick(choices.get(stage_id), cfg)


def _stage_infos(cfg: TenantModelConfig) -> list[StageInfo]:
    from app.core.llm_stages import STAGES, default_for
    return [StageInfo(id=s.id, label=s.label, description=s.description,
                      default=StageDefault(**default_for(s, cfg))) for s in STAGES]


def _validate_stage_choice(stage_id: str, choice: StageModelChoice, row: TenantModelConfig) -> None:
    if choice.provider == "openrouter":
        if not row.use_cloud:
            raise ValueError(f"Stage '{stage_id}': turn on cloud models before choosing a cloud model.")
        if not row.openrouter_encrypted_api_key:
            raise ValueError(f"Stage '{stage_id}': save an OpenRouter API key before choosing a cloud model.")
        # The factory refuses an Ollama tag sent to OpenRouter; refuse it here
        # instead of saving a choice that would fail on every call.
        if ":" in choice.model and "/" not in choice.model:
            raise ValueError(f"Stage '{stage_id}': {choice.model!r} looks like a local Ollama tag, "
                             "not an OpenRouter model id.")


async def _store_stage_models(*, tenant_id: str, choices: dict[str, dict], db: AsyncSession) -> None:
    try:
        async with db.begin_nested():
            await db.execute(
                text("UPDATE tenant_model_config SET stage_models = CAST(:v AS jsonb) WHERE tenant_id = :tid"),
                {"v": json.dumps(choices, sort_keys=True), "tid": tenant_id},
            )
    except DBAPIError as exc:
        logger.warning("Could not store stage models (%s) — is migration 0032 applied?", type(exc).__name__)
        raise ValueError("Saving per-stage models needs database migration 0032 "
                         "(alembic upgrade head).") from None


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
    choices, available = await load_stage_models(tenant_id=tenant_id, db=db)
    return _to_response(row, budget_status=budget, stage_models=choices,
                        stage_models_available=available)


def _to_response(
    row: TenantModelConfig,
    *,
    budget_status: Optional[dict[str, Any]] = None,
    stage_models: Optional[dict[str, dict]] = None,
    stage_models_available: bool = True,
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
        openrouter_embed_model      = row.openrouter_embed_model,
        provider_sql                = row.provider_sql,           # type: ignore[arg-type]
        provider_narrative          = row.provider_narrative,     # type: ignore[arg-type]
        provider_annotation         = row.provider_annotation,    # type: ignore[arg-type]
        provider_embed              = row.provider_embed,         # type: ignore[arg-type]
        # `monthly_budget_usd` on the row is Decimal (NUMERIC column); coerce
        # to float for the wire — the response schema types it as float.
        monthly_budget_usd          = (
            float(row.monthly_budget_usd) if row.monthly_budget_usd is not None else None
        ),
        budget_status               = budget_status,   # type: ignore[arg-type]
        stage_models                = {k: StageModelChoice(**v) for k, v in (stage_models or {}).items()},
        stages                      = _stage_infos(row),
        stage_models_available      = stage_models_available,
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
        if embed not in OLLAMA_EMBED_MODELS_1024D:
            raise ValueError(
                f"Embedding model {embed!r} is not in the 1024-dim allow-list "
                f"(see app/core/model_allowlist.py). Changing to a differently-sized "
                f"model would invalidate every row in m3_table_embeddings. "
                f"Allowed: {sorted(OLLAMA_EMBED_MODELS_1024D)}"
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
    if payload.openrouter_embed_model is not None:
        row.openrouter_embed_model = payload.openrouter_embed_model.strip() or None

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
    if payload.provider_embed is not None:
        row.provider_embed = payload.provider_embed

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
        row.provider_embed      = "ollama"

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

        # Embed gets a STRONGER check than the three above: a wrong
        # dimension silently breaks the pgvector column and the Neo4j
        # knowledge-graph index, rather than just degrading gracefully
        # the way a wrong tool-calling pick does for sql/narrative/
        # annotation. So beyond "is a model chosen", the chosen model's
        # actual output dimension is verified against OpenRouter's live
        # GET /embeddings/models catalog before the save is allowed to
        # persist — see _verify_openrouter_embed_dimension below.
        if row.provider_embed == "openrouter":
            if not row.openrouter_embed_model:
                raise ValueError(
                    "provider_embed='openrouter' but no cloud embedding model chosen."
                )
            await _verify_openrouter_embed_dimension(
                model_id=row.openrouter_embed_model,
                encrypted_api_key=row.openrouter_encrypted_api_key,
                endpoint=row.openrouter_endpoint,
            )

    await db.flush()
    await _apply_stage_models(payload, row, tenant_id=tenant_id, db=db)
    await db.refresh(row)
    return await _response_with_budget(row, tenant_id=tenant_id, db=db)


async def _apply_stage_models(payload: ModelConfigUpsert, row: TenantModelConfig, *,
                              tenant_id: str, db: AsyncSession) -> None:
    """
    Merge the payload's per-stage choices (null = back to Default), validated
    against the row's FINAL cloud state. With cloud off, cloud choices are
    dropped — the same reset the four slots get above. Written only when
    something changed, so a database without 0032 can still save everything
    else.
    """
    from app.core.llm_stages import STAGE_IDS
    current, _ = await load_stage_models(tenant_id=tenant_id, db=db)
    merged = dict(current)
    for stage_id, choice in (payload.stage_models or {}).items():
        if stage_id not in STAGE_IDS:
            raise ValueError(f"Unknown pipeline stage {stage_id!r}.")
        if choice is None:
            merged.pop(stage_id, None)
            continue
        _validate_stage_choice(stage_id, choice, row)
        merged[stage_id] = {"provider": choice.provider, "model": choice.model}
    if not row.use_cloud:
        merged = {k: v for k, v in merged.items() if v["provider"] != "openrouter"}
    if merged != current:
        await _store_stage_models(tenant_id=tenant_id, choices=merged, db=db)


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
    row.provider_embed               = "ollama"
    await db.flush()
    # Cloud stage choices go with the key, like the four slots' providers.
    current, available = await load_stage_models(tenant_id=tenant_id, db=db)
    local_only = {k: v for k, v in current.items() if v["provider"] != "openrouter"}
    if available and local_only != current:
        await _store_stage_models(tenant_id=tenant_id, choices=local_only, db=db)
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


# Matches a run of one or more numbers (comma- and/or "and"-separated)
# immediately preceding the word "dimension(s)". Handles both the common
# single-value phrasing ("...into a 1024-dimensional dense vector...",
# where the connector is a bare hyphen) and the list phrasing multi-size
# models use ("...supports embeddings in 2048, 1024, 512, and 256
# dimensions...", where the connector between the last number and the word
# is a space, not a hyphen) — verified against real catalog description
# text for both shapes before shipping; a plain single-number pattern
# missed every entry in the list-phrasing shape entirely (it only matched
# the LAST number before "dimensions", silently excluding this codebase's
# real target models like the voyage-4 family that list 1024 alongside
# other sizes).
_DIMENSION_MENTION_PATTERN = re.compile(
    r"((?:\d{2,5}\s*,?\s*(?:and\s+)?[\s-]*)+)dimension", re.IGNORECASE,
)


def _extract_dimensions_from_description(description: Optional[str]) -> list[int]:
    """
    Best-effort dimension extraction from an OpenRouter embedding model's
    free-text `description`.

    OpenRouter's `GET /embeddings/models` catalog has NO structured
    dimensions field at all — confirmed by inspecting the live response
    directly (an earlier design assumed one existed, was wrong, and
    silently filtered out every real model as a result). Descriptions
    reliably mention output size in prose instead — either a single value
    ("...into a 1024-dimensional dense vector space...") or, for
    configurable models, a list ("...supports embeddings in 2048, 1024,
    512, and 256 dimensions..."). Returns every number found in whichever
    shape matches — a list because some models support several selectable
    sizes. Returns [] when nothing parses; that is NOT proof the model is
    incompatible, just unconfirmed by this heuristic (see
    AvailableCloudEmbedModel.dimensions's docstring for how callers should
    treat an empty result).
    """
    if not description:
        return []
    match = _DIMENSION_MENTION_PATTERN.search(description)
    if not match:
        return []
    return [int(n) for n in re.findall(r"\d{2,5}", match.group(1))]


async def list_cloud_embed_models(*, tenant_id: str, db: AsyncSession) -> AvailableCloudEmbedModelsResponse:
    """
    Fetch OpenRouter's EMBEDDING catalog using the tenant's saved API key.

    Mirrors `list_cloud_models` exactly, but calls the separate embeddings-
    catalog endpoint (see `openrouter_client.list_embed_catalog` — the chat
    catalog `GET /api/v1/models` doesn't list embedding models at all) and
    exposes each entry's best-effort `dimensions` (parsed from its
    description — see `_extract_dimensions_from_description`) instead of
    chat-only fields. The frontend picker shows a model unless its
    dimensions are CONFIRMED to exclude 1024 (empty/unconfirmed models are
    shown, not hidden); `upsert_config` separately re-verifies the chosen
    model's ACTUAL dimension with a real embed call at save time (see
    `_verify_openrouter_embed_dimension`) rather than trusting this
    listing alone.
    """
    row = await get_effective_config(tenant_id=tenant_id, db=db)
    if not row.openrouter_encrypted_api_key:
        return AvailableCloudEmbedModelsResponse(
            models=[],
            error_message="No OpenRouter API key saved. Add one in Settings to see cloud embedding models.",
        )

    from app.modules.datasources.credential_encryptor import decrypt as decrypt_creds
    decrypted = decrypt_creds(row.openrouter_encrypted_api_key)
    api_key = str(decrypted.get("api_key") or "") if isinstance(decrypted, dict) else str(decrypted)
    if not api_key:
        return AvailableCloudEmbedModelsResponse(
            models=[],
            error_message="Saved API key is empty. Re-enter your OpenRouter key in Settings.",
        )

    raw = await openrouter_client.list_embed_catalog(api_key, row.openrouter_endpoint)
    if raw is None:
        return AvailableCloudEmbedModelsResponse(
            models=[],
            error_message="Could not reach OpenRouter. Check network access and the endpoint URL.",
        )

    models: list[AvailableCloudEmbedModel] = []
    for entry in raw:
        model_id = entry.get("id")
        if not model_id:
            continue
        pricing = entry.get("pricing") or {}
        models.append(
            AvailableCloudEmbedModel(
                id=model_id,
                name=entry.get("name") or model_id,
                dimensions=_extract_dimensions_from_description(entry.get("description")),
                prompt_price=_safe_float(pricing.get("prompt")),
            )
        )
    return AvailableCloudEmbedModelsResponse(models=models)


def _decrypt_api_key(encrypted: Optional[str]) -> Optional[str]:
    """
    Decrypt a stored OpenRouter key, returning None if absent or empty.
    Shared by call sites that need the plaintext key to hit OpenRouter's
    API directly at save/verify time (as opposed to `list_cloud_models`/
    `list_cloud_embed_models`, which keep their own inline decrypt so they
    can distinguish "no key saved" from "saved key decrypts empty" in their
    user-facing error messages).
    """
    if not encrypted:
        return None
    from app.modules.datasources.credential_encryptor import decrypt as decrypt_creds
    decrypted = decrypt_creds(encrypted)
    api_key = str(decrypted.get("api_key") or "") if isinstance(decrypted, dict) else str(decrypted)
    return api_key or None


async def _verify_openrouter_embed_dimension(
    *, model_id: str, encrypted_api_key: Optional[str], endpoint: Optional[str],
) -> None:
    """
    Confirms `model_id` ACTUALLY produces a 1024-dimensional embedding
    before `upsert_config` is allowed to persist it.

    This makes one REAL embedding call with a trivial test string and
    measures the returned vector's length — the only source of truth
    OpenRouter actually gives us. An earlier version of this function
    trusted a `dimensions` field on the `GET /embeddings/models` catalog
    entry; that field doesn't exist (confirmed by inspecting the live
    response directly), so that version silently rejected every model,
    always. Catalog descriptions mention dimension count in free text
    (see `_extract_dimensions_from_description`), which is good enough for
    the frontend picker's best-effort filter, but not rigorous enough for
    a hard save-time gate — a live, measured vector length is.

    This is a genuine, small, billed API call (unlike the metadata-only
    GETs elsewhere in this module), but `upsert_config` is an infrequent
    admin action, and correctness here directly protects the pgvector
    columns (m3_table_embeddings and kg_column_embeddings) from a silent
    dimension
    mismatch. Raises `ValueError` (mapped to a 400 by the router, same as
    every other validation failure in this module) if the key can't be
    decrypted, OpenRouter can't be reached, the response is unparsable, or
    the measured dimension isn't 1024.
    """
    api_key = _decrypt_api_key(encrypted_api_key)
    if not api_key:
        raise ValueError("Cannot verify an OpenRouter embedding model without a saved API key.")

    base_url = (endpoint or settings.openrouter_default_endpoint).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{base_url}/embeddings",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "HTTP-Referer": settings.frontend_url or "http://localhost:3000",
                    "X-Title": "InsightX",
                },
                # Probe with the SAME request the runtime will send, including
                # the requested width — otherwise this check measures a
                # different call than production makes. A Matryoshka model
                # (OpenAI's text-embedding-3-*) returns its native 1536/3072
                # by default and exactly `dimensions` when asked, so without
                # this the probe rejected a model `_OpenRouterEmbeddings` now
                # handles correctly. Measured 2026-10-22:
                # openai/text-embedding-3-small -> 1536 bare, 1024 with the
                # parameter. A model that ignores the parameter still returns
                # its native width and is still rejected below, which is the
                # behaviour this check exists for.
                json={"model": model_id, "input": "dimension check",
                      "dimensions": settings.openrouter_embed_dimensions},
            )
            # A natively-1024 model (baai/bge-large-en-v1.5) REJECTS the
            # parameter with a 4xx rather than ignoring it, so probing only
            # with it would refuse models that previously worked. Mirror the
            # runtime client's fallback: retry once bare, then measure.
            if 400 <= resp.status_code < 500:
                resp = await client.post(
                    f"{base_url}/embeddings",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "HTTP-Referer": settings.frontend_url or "http://localhost:3000",
                        "X-Title": "InsightX",
                    },
                    json={"model": model_id, "input": "dimension check"},
                )
            resp.raise_for_status()
            body = resp.json()
    except httpx.HTTPError as exc:
        raise ValueError(
            f"Could not verify OpenRouter embedding model {model_id!r}: "
            f"{exc.__class__.__name__}. Check the model id and your network "
            f"access, then try again."
        ) from exc

    try:
        vector = body["data"][0]["embedding"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(
            f"OpenRouter returned an unexpected response while verifying "
            f"{model_id!r} — could not read its embedding vector."
        ) from exc

    if len(vector) != 1024:
        raise ValueError(
            f"OpenRouter embedding model {model_id!r} produced a "
            f"{len(vector)}-dimensional vector, not 1024. Using a "
            f"differently-sized embedder would invalidate every row in "
            f"m3_table_embeddings and kg_column_embeddings. Pick "
            f"a model that produces exactly 1024 dimensions instead (e.g. "
            f"baai/bge-m3)."
        )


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
