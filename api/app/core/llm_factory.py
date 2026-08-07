"""
app/core/llm_factory.py

M9 — the SINGLE seam every LLM call in the InsightX backend now goes
through. Before M9, every node/service instantiated `ChatOllama` /
`OllamaEmbeddings` inline, reading `settings.ollama_*` directly — 17
call sites across 13 files. This module replaces all of that:

    from app.core.llm_factory import get_chat, get_embeddings

    # In an nl_query node:
    llm = await get_chat(
        purpose="sql",
        tenant_id=state["tenant_id"],
        db=config["configurable"]["db"],
        temperature=0,
        num_predict=1024,
        stop=["###", "---", "\\n\\n\\n"],
    )

    # For embedding (always local, never cloud — see below):
    embedder = await get_embeddings(tenant_id, db=db)

RESOLUTION RULES
────────────────
Each call resolves the tenant's effective config via
`model_config.service.get_effective_config` (which auto-seeds the row
from `settings.ollama_*` if no row exists yet — the "first-request
bootstrap" documented in `013_create_tenant_model_config.sql`), then:

- Chat (get_chat):
  - Picks `provider_{sql,narrative,annotation}` from the config row.
  - If provider == "ollama": returns a `ChatOllama` bound to the
    tenant's `ollama_base_url` + `ollama_{purpose}_model`.
  - If provider == "openrouter": returns a `ChatOpenAI` bound to the
    tenant's `openrouter_endpoint` (or the default) + decrypted API key
    + `openrouter_{purpose}_model`. Raises `RuntimeError` if the tenant
    has `provider_*=openrouter` set but has no saved key — this
    shouldn't happen (`upsert_config` refuses that combination) but the
    guard is a defense-in-depth check.

- Embeddings (get_embeddings):
  - Always returns `OllamaEmbeddings` — see `013_*.sql`'s block comment
    for why (pgvector column is dim-locked).

CACHING
───────
The config lookup is NOT cached inside the factory. Each call fires one
`SELECT * FROM tenant_model_config WHERE tenant_id = ?` — Postgres
round-trip is <1ms with the tenant_id index, and freshness matters more
than the tiny savings (if an admin just updated the config, the next
question should use the new model, not a cached old one). Add a
per-request TTL cache here only if this ever shows up in profiling.

CANCEL / STREAMING PRESERVED
────────────────────────────
Both `ChatOllama` and `ChatOpenAI` implement the same LangChain
`Runnable` interface, so `.astream()` and `.ainvoke()` semantics
downstream are identical. The cancel-mid-generation behavior documented
in `sql_generator.py:173-179` (streaming so a broken client connection
is noticed before Ollama finishes the whole response) works the same
way against OpenRouter.

TOOL CALLING
────────────
`langchain-ollama.ChatOllama` and `langchain-openai.ChatOpenAI` both
implement `.bind_tools()`. Whether a given downstream cloud model
actually honors tool calls is a MODEL question, not a client question —
if it doesn't, `export_tool_node.py`'s existing regex fallback still
kicks in. See `app/core/model_allowlist.EXPORT_TOOL_CAPABLE_HINTS` for
the frontend hint that greys out chat-only models when picking `sql`.
"""
from __future__ import annotations

import logging
from typing import Any, Literal, Optional

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_ollama import ChatOllama, OllamaEmbeddings
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

# `langchain-openai` — see the pinned line in api/requirements.txt and
# the "Dependency note" section in the M9 plan file. Import is lazy so
# a broken install doesn't crash Ollama-only tenants.
try:
    from langchain_openai import ChatOpenAI
    _OPENROUTER_IMPORT_ERROR: Optional[Exception] = None
except Exception as exc:  # pragma: no cover — surfaces at runtime if triggered
    ChatOpenAI = None  # type: ignore[assignment]
    _OPENROUTER_IMPORT_ERROR = exc

logger = logging.getLogger(__name__)


Purpose = Literal["sql", "narrative", "annotation"]


# ─────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────


async def get_chat(
    *,
    purpose: Purpose,
    tenant_id: str,
    db: AsyncSession,
    temperature: float = 0.0,
    num_predict: Optional[int] = None,
    stop: Optional[list[str]] = None,
    format: Optional[str] = None,
    # Escape hatch for the rare "additional model kwargs" call site — e.g.
    # a per-purpose sampling knob a specific node wants to pass through.
    # Merged into the OpenAI / Ollama constructor kwargs at build time.
    extra_kwargs: Optional[dict[str, Any]] = None,
) -> BaseChatModel:
    """
    Return the LangChain chat model this tenant has picked for `purpose`.

    Runtime semantics — from the caller's point of view — are identical
    to the pre-M9 `ChatOllama(model=..., base_url=..., temperature=...,
    num_predict=..., stop=..., format=...)` inline instantiation, just
    with the model/base_url/API-key part swapped for the tenant's live
    picks. All streaming, tool-binding, and cancel semantics are the
    same as before.

    M9 Story 115263: the returned model also carries a `TokenUsageTap`
    callback that writes ONE `token_usage_log` row per completed call —
    best-effort (a failed log write never surfaces to the user), attached
    via the `callbacks=` constructor arg so `.bind_tools()` still works
    (the ReAct sub-agent in `export_tool_node` needs that).
    """
    # Local import — avoids a circular dep: service.get_effective_config
    # sits in a module that imports the ORM model, which imports Base,
    # which is imported by the app factory that imports this file.
    from app.modules.model_config import service as model_cfg_service
    from app.core.token_usage_tap import TokenUsageTap

    cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)

    provider = getattr(cfg, f"provider_{purpose}", "ollama")
    kwargs: dict[str, Any] = dict(extra_kwargs or {})

    # Resolve the model name the same way _build_* would, so the tap logs
    # the exact model string — matches what the frontend's per-model
    # breakdown would want to group by.
    use_openrouter = (provider == "openrouter" and cfg.use_cloud)
    if use_openrouter:
        logged_model = getattr(cfg, f"openrouter_{purpose}_model") or ""
        logged_provider = "openrouter"
    else:
        logged_model = getattr(cfg, f"ollama_{purpose}_model")
        logged_provider = "ollama"

    tap = TokenUsageTap(
        tenant_id=tenant_id,
        provider_name=logged_provider,
        use_case=purpose,
        model_name=logged_model,
    )
    # Fold the tap into extra_kwargs so both _build_* branches see it —
    # LangChain's chat models accept `callbacks=[handler]` at construction.
    # Merge with anything the caller passed rather than overwrite.
    existing_callbacks = list(kwargs.get("callbacks") or [])
    kwargs["callbacks"] = existing_callbacks + [tap]

    if use_openrouter:
        return _build_openrouter_chat(
            cfg=cfg,
            purpose=purpose,
            temperature=temperature,
            num_predict=num_predict,
            stop=stop,
            format=format,
            extra_kwargs=kwargs,
        )

    # Fallthrough — always safe. Includes:
    #   provider == "ollama"  (normal)
    #   provider == "openrouter" but use_cloud=False (defensive fallback —
    #     shouldn't happen because upsert_config resets provider_* to
    #     'ollama' when use_cloud is turned off, but if the DB somehow
    #     ended up in that inconsistent state we prefer serving the query
    #     with local models over throwing).
    return _build_ollama_chat(
        cfg=cfg,
        purpose=purpose,
        temperature=temperature,
        num_predict=num_predict,
        stop=stop,
        format=format,
        extra_kwargs=kwargs,
    )


async def resolve_model_name(*, purpose: Purpose, tenant_id: str, db: AsyncSession) -> str:
    """
    Return the exact model-name string the factory would use for this
    purpose right now — Ollama tag when provider is 'ollama',
    OpenRouter model id when provider is 'openrouter'.

    Used by a few call sites (e.g. `sql_generator_node`) that need the
    model name for MODEL-SPECIFIC prompt formatting (sqlcoder / qwen /
    llama3.x heuristics in `context_builder.build_sql_prompt`). Cloud
    models fall through to the generic prompt path in that function,
    which is intentional — those models don't need the local-model
    tag hints.
    """
    from app.modules.model_config import service as model_cfg_service
    cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)
    provider = getattr(cfg, f"provider_{purpose}", "ollama")
    if provider == "openrouter" and cfg.use_cloud:
        cloud_name = getattr(cfg, f"openrouter_{purpose}_model")
        if cloud_name:
            return cloud_name
    return getattr(cfg, f"ollama_{purpose}_model")


async def get_embeddings(*, tenant_id: str, db: AsyncSession) -> Embeddings:
    """
    Return the LangChain embeddings model for this tenant. Always Ollama
    — see this file's module docstring and `013_*.sql`'s block comment
    for why cloud embeddings aren't offered.

    Wrapped in EmbeddingUsageTap (M9 Story 115263) so embedding calls show
    up in the token-usage dashboard's use_case breakdown — see that class's
    docstring for why this can't reuse get_chat's callback-based approach.
    """
    from app.core.token_usage_tap import EmbeddingUsageTap
    from app.modules.model_config import service as model_cfg_service

    cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)
    real = OllamaEmbeddings(
        model=cfg.ollama_embed_model,
        base_url=cfg.ollama_base_url,
    )
    return EmbeddingUsageTap(real, tenant_id=tenant_id, model_name=cfg.ollama_embed_model)


# ─────────────────────────────────────────────────────────────────────────
# Builders — split out so the two branches read linearly rather than as
# one deeply nested conditional in get_chat().
# ─────────────────────────────────────────────────────────────────────────


def _build_ollama_chat(
    *,
    cfg,
    purpose: Purpose,
    temperature: float,
    num_predict: Optional[int],
    stop: Optional[list[str]],
    format: Optional[str],
    extra_kwargs: dict[str, Any],
) -> ChatOllama:
    model_name = getattr(cfg, f"ollama_{purpose}_model")
    # Only pass optional kwargs when set — ChatOllama defaults them to
    # None or its own internal fallback, but forwarding an explicit
    # `stop=None` triggers "None is not iterable" in some LangChain versions.
    kwargs: dict[str, Any] = {
        "model":       model_name,
        "base_url":    cfg.ollama_base_url,
        "temperature": temperature,
    }
    if num_predict is not None:
        kwargs["num_predict"] = num_predict
    if stop:
        kwargs["stop"] = stop
    if format:
        kwargs["format"] = format
    kwargs.update(extra_kwargs)
    return ChatOllama(**kwargs)


def _build_openrouter_chat(
    *,
    cfg,
    purpose: Purpose,
    temperature: float,
    num_predict: Optional[int],
    stop: Optional[list[str]],
    format: Optional[str],
    extra_kwargs: dict[str, Any],
) -> "ChatOpenAI":
    if ChatOpenAI is None:  # pragma: no cover
        raise RuntimeError(
            "langchain-openai is not installed but tenant is configured to use OpenRouter. "
            f"Import failure: {_OPENROUTER_IMPORT_ERROR!r}"
        )

    encrypted_key = cfg.openrouter_encrypted_api_key
    if not encrypted_key:
        raise RuntimeError(
            f"Tenant is configured with provider_{purpose}='openrouter' but has no saved "
            "API key. Save an OpenRouter API key in Settings before enabling cloud."
        )

    # Reuse the datasources encryptor — same CREDENTIAL_ENCRYPTION_KEY, same
    # iv:tag:ciphertext-hex storage format. See app/db/models/model_config.py
    # for why we deliberately share the encryptor with datasources.
    from app.modules.datasources.credential_encryptor import decrypt as decrypt_creds

    plaintext_key: str
    decrypted = decrypt_creds(encrypted_key)
    if isinstance(decrypted, dict):
        # We store `{"api_key": "<key>"}` — see model_config service.
        plaintext_key = str(decrypted.get("api_key") or "")
    else:  # pragma: no cover — belt-and-braces path
        plaintext_key = str(decrypted)

    if not plaintext_key:
        raise RuntimeError("Decrypted OpenRouter API key is empty — refusing to send request.")

    model_name = getattr(cfg, f"openrouter_{purpose}_model")
    if not model_name:
        raise RuntimeError(
            f"Tenant is configured with provider_{purpose}='openrouter' but has no cloud "
            f"model chosen for '{purpose}'. Pick a model in Settings before enabling cloud."
        )

    base_url = cfg.openrouter_endpoint or settings.openrouter_default_endpoint

    kwargs: dict[str, Any] = {
        "model":       model_name,
        "api_key":     plaintext_key,
        "base_url":    base_url,
        "temperature": temperature,
        # OpenRouter honors these two X-headers for attribution / rate-limit
        # tier assignment. Non-load-bearing but nice-to-have.
        "default_headers": {
            "HTTP-Referer": settings.frontend_url or "http://localhost:3000",
            "X-Title":      "InsightX",
        },
    }
    if num_predict is not None:
        kwargs["max_tokens"] = num_predict
    if stop:
        # ChatOpenAI accepts `stop` at call time via .bind() rather than
        # constructor. Pass through model_kwargs so both routes converge.
        kwargs.setdefault("model_kwargs", {})["stop"] = stop
    if format == "json":
        # Translate Ollama's `format="json"` to OpenAI's response_format.
        # Underlying-model support varies; JSON mode is best-effort — the
        # intent-classifier node (the main JSON consumer) already has a
        # heuristic fallback that recovers from a non-JSON response.
        kwargs.setdefault("model_kwargs", {})["response_format"] = {"type": "json_object"}
    kwargs.update(extra_kwargs)
    return ChatOpenAI(**kwargs)
