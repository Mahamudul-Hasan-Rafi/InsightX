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

    # For embedding (Ollama or OpenRouter, 1024-dim only — see below):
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
  - Picks `provider_embed` from the config row, same `use_cloud` override
    as the chat purposes.
  - If provider == "ollama": returns `OllamaEmbeddings`.
  - If provider == "openrouter": returns `_OpenRouterEmbeddings` (a direct
    httpx client, not `OpenAIEmbeddings` — see that class for why).
  - EITHER WAY the model must produce 1024 dimensions. The pgvector
    columns are dim-locked and `upsert_config` refuses a cloud embedding
    model that fails a live dimension probe, so a mismatch can never reach
    the index. See `0011_openrouter_embed_provider.py` and
    `app/core/model_allowlist.py`.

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
from typing import Any, Literal, Optional, Union

import httpx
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


def _reasoning_text(payload: Any) -> str:
    """The reasoning text in one OpenRouter message/delta dict, or "".

    OpenRouter returns a reasoning model's chain of thought beside `content`:
    as a `reasoning` string, as `reasoning_content` on some upstreams, and/or
    as a structured `reasoning_details` list. The plain string is preferred
    because the details list repeats the same text in another shape.
    """
    if not isinstance(payload, dict):
        return ""
    for key in ("reasoning", "reasoning_content"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    details = payload.get("reasoning_details")
    if isinstance(details, list):
        parts = [d.get("text") or d.get("summary") or "" for d in details if isinstance(d, dict)]
        return "".join(p for p in parts if isinstance(p, str))
    return ""


class _ReasoningMixin:
    """Mixed into ChatOpenAI: KEEPS the reasoning text OpenRouter returns.

    WHY THIS EXISTS. langchain-openai 1.1.0 builds each message's
    additional_kwargs from `function_call` only (see its
    `_convert_delta_to_message_chunk` / `_convert_dict_to_message`), so the
    `reasoning` field OpenRouter sends beside `content` was discarded before
    any callback could see it. Two consequences: the model's chain of
    thought was invisible to Langfuse, and sql_generator's
    `reasoning_chars` empty-output diagnostic (which reads
    `additional_kwargs["reasoning"]`) could only ever report 0.

    The text is copied to `additional_kwargs["reasoning"]` on both the
    streamed path (each delta; LangChain concatenates string values when it
    merges chunks) and the non-streamed path. langchain-openai never sends
    that key back to a provider — `_convert_message_to_dict` reads only
    name / tool_calls / function_call / audio from additional_kwargs — so
    a message that is replayed (the export ReAct agent) is unchanged on
    the wire. Any failure here leaves the stock result untouched.
    """

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class,
                                           base_generation_info):
        generation = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info)
        try:
            choices = chunk.get("choices") or chunk.get("chunk", {}).get("choices") or []
            if generation is not None and choices:
                text = _reasoning_text(choices[0].get("delta") or {})
                if text:
                    generation.message.additional_kwargs["reasoning"] = text
            # The final usage-only chunk of a stream carries OpenRouter's own
            # billed `cost`; stock langchain-openai keeps only the token counts
            # (usage_metadata). Kept under a key of its own so nothing that
            # already reads `token_usage` changes behaviour; the Langfuse
            # handler reads it to show the real cost of streamed calls.
            usage = chunk.get("usage")
            if generation is not None and isinstance(usage, dict) and usage.get("cost") is not None:
                generation.message.response_metadata["openrouter_usage"] = dict(usage)
        except Exception:
            pass
        return generation

    def _create_chat_result(self, response, generation_info=None):
        result = super()._create_chat_result(response, generation_info)
        try:
            body = response if isinstance(response, dict) else response.model_dump()
            for generation, choice in zip(result.generations, body.get("choices") or []):
                text = _reasoning_text((choice or {}).get("message") or {})
                if text:
                    generation.message.additional_kwargs["reasoning"] = text
        except Exception:
            pass
        return result


# One subclass per ChatOpenAI base, built from the module-level name AT CALL
# TIME. Binding it at import would bypass tests (and any caller) that
# substitute `llm_factory.ChatOpenAI` — tests/test_critic_correctness.py
# patches it with a capture class to assert the exact constructor kwargs.
_REASONING_CLASSES: dict[Any, Any] = {}


def _reasoning_chat_class() -> Any:
    base = ChatOpenAI
    cls = _REASONING_CLASSES.get(base)
    if cls is None:
        try:
            cls = type("_ReasoningAwareChatOpenAI", (_ReasoningMixin, base), {})
        except TypeError:  # pragma: no cover — base cannot be subclassed
            cls = base
        _REASONING_CLASSES[base] = cls
    return cls


# The real-ChatOpenAI subclass, for direct use and tests.
_ReasoningAwareChatOpenAI = _reasoning_chat_class() if ChatOpenAI is not None else None


Purpose = Literal["sql", "narrative", "annotation"]

# Extra max_tokens granted to OpenRouter calls so a reasoning model's hidden
# chain-of-thought cannot consume the caller's content budget and return an
# empty `content` field. See the block comment in _build_openrouter_chat().
#
# Sized from measurement, not guesswork: with effort="low", gpt-oss-120b spent
# 7 reasoning tokens on a SQL prompt and ~233 at the default effort. 512 leaves
# roughly 2x the observed worst case, and costs nothing when unused — max_tokens
# is a ceiling, not an allocation, so a model that stops early is never billed
# for the headroom.
#
# RAISED 2048 -> 8192, because 2048 was sized against ONE model and the TYPICAL
# case, and the failure it misses is silent.
#
# What went wrong: an eval run on z-ai/glm-5.2 logged
#   "Empty streamed completion (prompt 34764 chars, 1252 chunks, finish='length')"
# three times inside a single case. finish='length' with empty content means the
# model spent its entire budget on hidden reasoning and never reached the
# answer. gpt-oss-120b, which this constant was calibrated on, produced ZERO
# empties across all 30 cases.
#
# What it is NOT: a typical-case shortfall. Measured directly on a real
# 57,581-char DDL prompt at effort="low" — bigger than the one that failed —
# both models finished comfortably inside the old ceiling:
#
#   z-ai/glm-5.2         completion 826   reasoning 558   finish=stop
#   openai/gpt-oss-120b  completion 414   reasoning 202   finish=stop
#
# So reasoning length is highly variable per call, and the old ceiling was
# roughly 5x the median spend but still inside the tail. A ceiling sized on the
# median of one model is not a ceiling.
#
# Why raising it is nearly free: max_tokens is a ceiling, not an allocation
# (the paragraph above), so an unused 8192 is never billed. It is charged
# against the model's context window, where there is ample room — glm-5.2
# offers 1,048,576 tokens and gpt-oss-120b 131,072, against prompts measured
# here at ~17k.
#
# Why the failure is worth this much care: an exhausted budget does not raise.
# It returns empty content, which sql_generator retries (once non-streamed,
# then through the graph's retry cycle), so the symptom is a slow, expensive
# run with degraded answers — and, if it happens during an evaluation, a
# MODEL that looks worse than it is. Any reasoning-heavy model swapped in via
# the M9 Settings modal hits this the same way.
_REASONING_HEADROOM_TOKENS = 8192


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
    # "json" for JSON mode, or a JSON Schema dict for schema-constrained
    # output (the intent classifier). Ollama receives either natively; the
    # OpenRouter builder translates both to OpenAI's response_format.
    format: Optional[Union[str, dict[str, Any]]] = None,
    # OpenRouter reasoning-model effort. "low" (default) keeps hidden
    # chain-of-thought from eating the content budget — correct for generation,
    # which is grounded by explicit context. REVIEW/judgement tasks (the V2
    # semantic critic) need real deliberation and must raise this, otherwise a
    # careful step-by-step review prompt has no tokens to actually think with.
    # Ignored by Ollama and by non-reasoning models.
    reasoning_effort: str = "low",
    # Two-tier model routing. When True, this call uses the tenant's LOCAL
    # Ollama model even if their configured provider for `purpose` is cloud.
    #
    # For cheap, high-frequency, non-user-facing sub-tasks (R1's keyword
    # expansion) a cloud round-trip is the wrong trade: it costs money per
    # query and, measured here, exceeded a 6s timeout for what is a one-line
    # keyword list — so the feature silently degraded to a no-op on every
    # request. A local 8B model answers in a fraction of that, and the output
    # never reaches the user or the SQL prompt, so quality demands are low.
    #
    # Falls back to the tenant's configured provider if no local base URL is
    # available, so a cloud-only deployment still works.
    prefer_local: bool = False,
    # Pin a specific model name, ignoring the tenant's configured pick for
    # `purpose`. Honoured on BOTH providers.
    #
    # It used to apply only to the Ollama path, which made a cloud switch a silent
    # downgrade: a caller that pinned a small model and then stopped forcing local
    # got the tenant's full-size `openrouter_{purpose}_model` instead, with no
    # error and no log line. For the intent layer that is not merely expensive —
    # the lightweight classifier would become the SAME model as the verifier, so
    # escalating to a "second opinion" would re-ask the identical model.
    #
    # Exists because "the tenant's narrative model" is the wrong axis for a
    # cheap sub-task: that model is chosen for answer QUALITY (here it is an 8B
    # granite), while R1's keyword expansion needs SPEED and is never shown to
    # anyone. Measured warm on this deployment: granite/llama3.1:8b ~2000ms vs
    # llama3.2:3b ~460ms for identical output quality at this task.
    model_override: Optional[str] = None,
    # Escape hatch for the rare "additional model kwargs" call site — e.g.
    # a per-purpose sampling knob a specific node wants to pass through.
    # Merged into the OpenAI / Ollama constructor kwargs at build time.
    extra_kwargs: Optional[dict[str, Any]] = None,
    # Client-side request deadline in seconds for the OpenRouter (ChatOpenAI)
    # path — `ChatOpenAI(timeout=...)`, the alias of `request_timeout` in the
    # pinned langchain-openai 1.1.0. Added 2026-10-18 for the semantic critic,
    # whose OpenRouter reviews ran 18-233 s with no client timeout at all.
    # None (the default) leaves every existing caller exactly as before. The
    # Ollama path ignores it: its client already carries
    # settings.ollama_timeout_seconds via client_kwargs.
    #
    # NAMED timeout_seconds, not timeout. Every call site in the codebase
    # (intent/classifier.py, agent/nodes/question_resolver.py,
    # intent/diagnostics.py) and tests/test_intent_timeouts.py all pass
    # `timeout_seconds=`. This parameter was added as `timeout`, so each of
    # those calls raised TypeError: get_chat() got an unexpected keyword
    # argument 'timeout_seconds' — fatal for EVERY intent classification, which
    # then fell back to clarification_required on every question.
    timeout_seconds: Optional[float] = None,
    # Which configurable pipeline stage is calling (app/core/llm_stages.py:
    # "intent_classifier", "semantic_critic", ...). When the tenant has chosen
    # a model for that stage in the Settings modal, that choice wins over
    # `purpose`, `prefer_local` and `model_override`. With no usable choice
    # (none stored, a cloud choice while cloud is off, a database without
    # migration 0032) the call resolves exactly as it did before.
    model_stage: Optional[str] = None,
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
    from app.core.llm_span_tap import LlmSpanTap
    from app.core.token_usage_tap import TokenUsageTap

    cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)

    provider = getattr(cfg, f"provider_{purpose}", "ollama")
    kwargs: dict[str, Any] = dict(extra_kwargs or {})

    # Resolve the model name the same way _build_* would, so the tap logs
    # the exact model string — matches what the frontend's per-model
    # breakdown would want to group by.
    use_openrouter = (provider == "openrouter" and cfg.use_cloud and not prefer_local)
    # The admin's per-stage choice, applied as provider + pinned model. The
    # rest of this function (metering, tracing, timeouts, builders) already
    # honours model_override on both paths, so nothing below needs to know
    # where the model came from.
    stage_pick = None
    if model_stage:
        stage_pick = await model_cfg_service.stage_pick_for(
            stage_id=model_stage, cfg=cfg, tenant_id=tenant_id, db=db)
    if stage_pick:
        use_openrouter = stage_pick["provider"] == "openrouter"
        model_override = stage_pick["model"]
        if use_openrouter:
            # A stage pinned local by .env sends Ollama-only options
            # (conversational_gate.ollama_only_options); a cloud choice must
            # not ship them to OpenRouter as unknown request fields.
            kwargs.pop("keep_alive", None)
            kwargs.pop("num_ctx", None)
    # A dedicated override can outlive a provider change in .env. Reject a
    # stale Ollama tag before metering/network rather than issuing repeated 400s.
    if use_openrouter and model_override and ":" in model_override and "/" not in model_override:
        raise ValueError("An Ollama model tag cannot be used with OpenRouter. "
                         "Set a provider-qualified OpenRouter model ID or prefer_local=True.")
    # Per-call deadline, delivered ONCE, through extra_kwargs on both paths.
    #
    # The nesting differs because the two clients take it differently:
    #   OpenRouter -> ChatOpenAI(timeout=...), a constructor kwarg
    #   Ollama     -> client_kwargs={"timeout": ...}, replacing that client's
    #                 default settings.ollama_timeout_seconds for THIS call
    #
    # It used to be set here for Ollama only, with OpenRouter receiving it
    # separately as _build_openrouter_chat(timeout=...). That is the "twice
    # through two routes" the previous comment warned about, and it left the
    # cloud deadline invisible to anything that inspects extra_kwargs —
    # including tests/test_intent_timeouts.py, which asserts exactly this.
    if timeout_seconds is not None:
        if use_openrouter:
            kwargs["timeout"] = timeout_seconds
        else:
            kwargs["client_kwargs"] = {
                **kwargs.get("client_kwargs", {}), "timeout": timeout_seconds,
            }
    if use_openrouter:
        # model_override included, or the cost dashboard and the latency
        # histogram would both attribute a pinned small model's calls to the
        # tenant's full-size pick — the per-model breakdown would be wrong in
        # exactly the place it is used to spot an expensive call site.
        logged_model = model_override or getattr(cfg, f"openrouter_{purpose}_model") or ""
        logged_provider = "openrouter"
    else:
        logged_model = model_override or getattr(cfg, f"ollama_{purpose}_model")
        logged_provider = "ollama"

    tap = TokenUsageTap(
        tenant_id=tenant_id,
        provider_name=logged_provider,
        use_case=purpose,
        model_name=logged_model,
    )
    # Story 116917 — LLM call latency, as a span + histogram. A SECOND
    # callback rather than a wrapper, for exactly the reason token_usage_tap's
    # docstring gives: wrapping changes the return type from BaseChatModel to
    # Runnable and breaks .bind_tools(), which export_tool_node's ReAct
    # sub-agent depends on. Appending a callback here covers every LLM call
    # site in the backend, since this factory is the single seam they all go
    # through.
    span_tap = LlmSpanTap(
        provider_name=logged_provider,
        use_case=purpose,
        model_name=logged_model,
    )
    # Fold the taps into extra_kwargs so both _build_* branches see them —
    # LangChain's chat models accept `callbacks=[handler]` at construction.
    # Merge with anything the caller passed rather than overwrite.
    existing_callbacks = list(kwargs.get("callbacks") or [])
    # Langfuse prompt-quality tracing (app/core/langfuse_tracing.py). Returns
    # [] when tracing is off, AND inside a traced graph run — there the
    # run-level handler already records this call with its stage context, so
    # a second handler here would double-record it. Outside a graph run it
    # returns a handler that records the call under the active operation or
    # as its own trace. Never raises.
    from app.core import langfuse_tracing, prompt_archive
    kwargs["callbacks"] = (existing_callbacks + [tap, span_tap]
                           + langfuse_tracing.model_callbacks(purpose=purpose)
                           # Elasticsearch full-text archive of every prompt
                           # and reply (app/core/prompt_archive.py). Attached
                           # here, the one seam every call passes through, so
                           # each call is archived exactly once. [] when off.
                           + prompt_archive.model_callbacks(purpose=purpose))
    # Runnable metadata reaches every callback's on_*_start. The Langfuse
    # handler uses it to name a call that has no enclosing pipeline stage and
    # to show provider/model/purpose on each generation.
    kwargs["metadata"] = {
        **(kwargs.get("metadata") or {}),
        "insightx_purpose": purpose,
        "insightx_provider": logged_provider,
        "insightx_model": logged_model,
        "insightx_reasoning_effort": reasoning_effort if use_openrouter else None,
        "insightx_prefer_local": prefer_local,
        "insightx_model_stage": model_stage,
        "insightx_model_source": "stage_setting" if stage_pick else "default",
    }

    if use_openrouter:
        return _build_openrouter_chat(
            reasoning_effort=reasoning_effort,
            cfg=cfg,
            purpose=purpose,
            model_override=model_override,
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
        model_override=model_override,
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
    Return the LangChain embeddings model for this tenant. Either Ollama or
    OpenRouter, but 1024-dim ONLY on both sides — see
    `0011_openrouter_embed_provider.py` and `app/core/model_allowlist.py` for
    how each side enforces that. The dimension lock is not a style choice: it
    is what stops a provider switch from invalidating every stored vector.

    Wrapped in EmbeddingUsageTap (M9 Story 115263) so embedding calls show
    up in the token-usage dashboard's use_case breakdown — see that class's
    docstring for why this can't reuse get_chat's callback-based approach.
    """
    from app.core.token_usage_tap import EmbeddingUsageTap
    from app.modules.model_config import service as model_cfg_service

    cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)

    # The global cloud kill-switch overrides the per-task switch, exactly as
    # it does for sql/narrative/annotation in get_chat().
    use_openrouter = (cfg.provider_embed == "openrouter" and cfg.use_cloud)
    if use_openrouter:
        real: Embeddings = _build_openrouter_embeddings(cfg)
        model_name = cfg.openrouter_embed_model
        provider_name = "openrouter"
    else:
        real = OllamaEmbeddings(
            model=cfg.ollama_embed_model,
            base_url=cfg.ollama_base_url,
            # See the matching comment in _build_ollama_chat(): without this the
            # underlying httpx client has no timeout at all, so a busy Ollama host
            # hangs table selection (which embeds every question) forever.
            #
            # embed_timeout_seconds, NOT ollama_timeout_seconds: every bulk
            # caller goes through embed_documents_batched(), so one request is
            # at most 64 documents and does not grow with the schema. That lets
            # this stay tight while generation keeps its own generous ceiling.
            client_kwargs={"timeout": settings.embed_timeout_seconds},
        )
        model_name = cfg.ollama_embed_model
        provider_name = "ollama"

    return EmbeddingUsageTap(
        real,
        tenant_id=tenant_id,
        provider_name=provider_name,
        model_name=model_name,
    )


# Ollama's /api/embed embeds EVERY document handed to it inside a single HTTP
# request, and the client get_embeddings() builds carries one flat read timeout
# (settings.embed_timeout_seconds) that has to cover that whole request. So the
# real constraint is not "how many documents fit in memory" but
# "how long one request takes": hand it a few hundred lookup-table documents and
# a 1024-dim model on a busy host sails straight past the timeout, so indexing a
# large schema failed OUTRIGHT (httpcore.ReadTimeout -> httpx.ReadTimeout -> 502)
# rather than merely running slowly. Chunking keeps each request comfortably
# inside the timeout and bounds the cost of any one slow batch.
#
# 64 is deliberately the same number as nl_query/column_retrieval.py's
# _BATCH_SIZE, which has run this pattern since M3 — one batch size for the
# codebase, not a second one invented here.
_EMBED_BATCH_SIZE = 64


async def embed_documents_batched(
    embedder: Embeddings,
    docs: list[str],
    *,
    batch_size: int = _EMBED_BATCH_SIZE,
) -> list[list[float]]:
    """
    Embed `docs` in bounded chunks, returning the vectors in the SAME order.

    A drop-in replacement for `await embedder.aembed_documents(docs)` for any
    INDEXING path, i.e. anywhere the document count scales with the size of the
    user's schema or data rather than being a fixed handful. Query-time calls
    that embed one or two strings have no reason to use it.

    Pass the embedder returned by `get_embeddings()` — batching happens outside
    the EmbeddingUsageTap wrapper, so token usage is still recorded per batch
    and the per-tenant totals come out identical to one big call.
    """
    if not docs:
        return []

    vectors: list[list[float]] = []
    for start in range(0, len(docs), batch_size):
        chunk = docs[start:start + batch_size]
        got = await embedder.aembed_documents(chunk)
        # The same guard column_retrieval.py applies. A provider that quietly
        # returns the wrong count would otherwise be papered over by zip()
        # truncation at the call site (vectors silently dropped, no error), and
        # a wrong width only surfaces much later as a vector-dimension failure
        # at INSERT — by which point the batch that caused it is long gone.
        if len(got) != len(chunk) or any(len(v) != 1024 for v in got):
            raise ValueError(
                "embedding provider returned invalid dimensions/count "
                f"(batch at offset {start}: expected {len(chunk)} x 1024, "
                f"got {len(got)} x {[len(v) for v in got[:1]] or 'n/a'})"
            )
        vectors.extend(got)
    return vectors


async def get_embed_fingerprint(*, tenant_id: str, db: AsyncSession) -> str:
    """
    Identify WHICH embedder `get_embeddings()` would return, as "provider:model".

    Stored alongside every vector in `m3_table_embeddings.embed_model` so
    `context_builder.needs_reembed()` can tell that a vector is stale because
    the MODEL changed, not the document. Without it, switching the embed model
    in the M9 Settings modal leaves every stored vector in place — no document
    changed — and the index silently ends up holding vectors from two models
    whose distances are not comparable.

    Resolved from the same `get_effective_config` call `get_embeddings` uses,
    rather than read off the returned object, because index_schema needs the
    fingerprint BEFORE it knows whether anything must be embedded at all (the
    embedder is only constructed when there is pending work).

    The provider is part of the string on purpose: the same model name served
    by Ollama and by OpenRouter is not guaranteed to produce identical vectors.
    """
    from app.modules.model_config import service as model_cfg_service

    cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)

    if cfg.provider_embed == "openrouter" and cfg.use_cloud:
        return f"openrouter:{cfg.openrouter_embed_model}"
    return f"ollama:{cfg.ollama_embed_model}"


# ─────────────────────────────────────────────────────────────────────────
# Builders — split out so the two branches read linearly rather than as
# one deeply nested conditional in get_chat().
# ─────────────────────────────────────────────────────────────────────────

# Per-purpose KV-cache cap for LOCAL models, read through a lambda so tests
# (and a live settings change) see the current value rather than one bound at
# import time. A purpose absent from this map is uncapped.
_PURPOSE_NUM_CTX = {
    "narrative":  lambda: settings.ollama_narrative_num_ctx,
    "sql":        lambda: settings.ollama_sql_num_ctx,
    "annotation": lambda: settings.ollama_sql_num_ctx,
}


def _build_ollama_chat(
    *,
    model_override: Optional[str] = None,
    cfg,
    purpose: Purpose,
    temperature: float,
    num_predict: Optional[int],
    stop: Optional[list[str]],
    format: Optional[Union[str, dict[str, Any]]],
    extra_kwargs: dict[str, Any],
) -> ChatOllama:
    model_name = model_override or getattr(cfg, f"ollama_{purpose}_model")
    # Only pass optional kwargs when set — ChatOllama defaults them to
    # None or its own internal fallback, but forwarding an explicit
    # `stop=None` triggers "None is not iterable" in some LangChain versions.
    kwargs: dict[str, Any] = {
        "model":       model_name,
        "base_url":    cfg.ollama_base_url,
        "temperature": temperature,
        # The `ollama` package builds its httpx client with timeout=None — i.e.
        # NO timeout, ever — so a busy or wedged Ollama host hangs the call
        # indefinitely with no client-side escape. That surfaced as a pipeline
        # that stalled silently after intent_classifier with no further log
        # line, until the frontend's own 3-minute giveup fired on a backend
        # task that was still running. settings.ollama_timeout_seconds already
        # existed for exactly this but was never wired to any client.
        "client_kwargs": {"timeout": settings.ollama_timeout_seconds},
    }
    if num_predict is not None:
        kwargs["num_predict"] = num_predict
    if stop:
        kwargs["stop"] = stop
    if format:
        kwargs["format"] = format
    # Cap the KV cache per purpose — see settings.ollama_narrative_num_ctx /
    # ollama_sql_num_ctx. Ollama otherwise allocates the model's full default
    # window (up to 256k on the coder models), which does not fit on a shared
    # host. A caller that passes its own num_ctx (the intent classifier does)
    # keeps it, via the update() below.
    num_ctx = _PURPOSE_NUM_CTX.get(purpose, lambda: 0)()
    if num_ctx > 0:
        kwargs["num_ctx"] = num_ctx
    kwargs.update(extra_kwargs)
    return ChatOllama(**kwargs)


def pin_applies_to(model_name: str) -> bool:
    """Does the OpenRouter provider pin apply to this model?

    The pin is `order` + allow_fallbacks=false — a DIRECT provider choice. A
    model the pinned provider does not serve therefore has zero candidate
    endpoints and OpenRouter returns 404 rather than falling back.

    settings.openrouter_pinned_models names the models the pin was validated
    against. Empty keeps the original behaviour (pin everything), which is what
    produced the incident: Parasail was pinned for the generator and critic,
    the gates and intent classifier run google/gemini-2.5-flash, and every one
    of those calls 404'd.
    """
    if not settings.openrouter_pinned_provider:
        return False
    allowed = {
        m.strip().lower()
        for m in (settings.openrouter_pinned_models or "").split(",")
        if m.strip()
    }
    return not allowed or (model_name or "").strip().lower() in allowed


def _build_openrouter_chat(  # noqa: PLR0913
    *,
    # See get_chat(): "low" suits generation, higher suits review/judgement.
    reasoning_effort: str = "low",
    cfg,
    purpose: Purpose,
    temperature: float,
    num_predict: Optional[int],
    stop: Optional[list[str]],
    format: Optional[Union[str, dict[str, Any]]],
    model_override: Optional[str] = None,
    extra_kwargs: dict[str, Any],
    timeout: Optional[float] = None,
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

    # The caller's pin wins over the tenant's configured pick, exactly as it does
    # on the Ollama path — see model_override in get_chat().
    model_name = model_override or getattr(cfg, f"openrouter_{purpose}_model")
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
        # ── stream_usage: LOAD-BEARING for cost tracking ─────────────────
        # langchain-openai only turns this on BY ITSELF when no custom
        # base_url/client is set (see its ChatOpenAI.validate_environment:
        # the auto-enable is guarded on base_url, openai_api_base, client,
        # http_client et al all being None). We always pass base_url for
        # OpenRouter, so it stayed off — meaning `stream_options:
        # {"include_usage": true}` was never sent and every STREAMED call
        # came back with no token counts at all.
        #
        # Most of the pipeline streams (sql_generator, result_analyzer,
        # chat_node, intent_classifier, export_detector,
        # visualization_builder all use .astream()), so the majority of
        # cloud calls were being logged with NULL tokens and $0 cost. That
        # is the single largest source of drift between this app's
        # "estimated cost" and OpenRouter's actual billed spend.
        "stream_usage": True,
        # OpenRouter returns its OWN authoritative `usage.cost` (in credits,
        # i.e. USD) only when the request asks for it. Without this we can
        # merely ESTIMATE from the catalog's per-token prices, which cannot
        # see per-request fees, BYOK fees, provider-routing price variance
        # within one model slug, or cache discounts. token_usage_tap prefers
        # this reported figure and falls back to the estimate.
        "extra_body": {"usage": {"include": True}},
        # OpenRouter honors these two X-headers for attribution / rate-limit
        # tier assignment. Non-load-bearing but nice-to-have.
        "default_headers": {
            "HTTP-Referer": settings.frontend_url or "http://localhost:3000",
            "X-Title":      "InsightX",
        },
    }

    # EVAL DETERMINISM - pin the upstream provider when asked.
    #
    # MERGE into extra_body, never replace it: the dict above already carries
    # {'usage': {'include': True}}, which is what makes OpenRouter report its
    # own authoritative cost. Dropping that silently reverts cost figures to
    # estimates - a bug this file has already had once.
    #
    # `order` + allow_fallbacks=false is a DIRECT provider choice, not the
    # provider.require_parameters capability filter warned about below, which
    # matched no provider and 404'd every request.
    if pin_applies_to(model_name):
        kwargs["extra_body"] = {
            **kwargs.get("extra_body", {}),
            "provider": {
                "order": [settings.openrouter_pinned_provider],
                "allow_fallbacks": False,
            },
        }

    # A fixed decoding seed, for measurement runs only. Sent through extra_body
    # rather than as a top-level kwarg because langchain-openai does not expose
    # `seed` on ChatOpenAI; OpenRouter forwards it to providers that accept one
    # and ignores it on providers that do not, so this is safe on any slug.
    # See settings.openrouter_seed for why this is paired with the provider pin.
    if settings.openrouter_seed is not None:
        kwargs["extra_body"] = {
            **kwargs.get("extra_body", {}),
            "seed": settings.openrouter_seed,
        }
    if num_predict is not None:
        # ── Reasoning-model token accounting ────────────────────────────────
        # `num_predict` values across this codebase (50, 64, 256, 512, 1024)
        # were tuned against Ollama NON-reasoning models, where the budget is
        # spent entirely on the visible answer.
        #
        # Reasoning models (gpt-oss-120b, o-series, DeepSeek-R1, Qwen-thinking…)
        # bill their hidden chain-of-thought to the SAME max_tokens budget and
        # emit it in a separate `reasoning` field. If reasoning exhausts the
        # budget, generation stops with finish_reason="length" and `content`
        # comes back COMPLETELY EMPTY — which this pipeline surfaces as
        # "No SQL was generated." / "Could not parse response content as the
        # length limit was reached".
        #
        # Measured against openai/gpt-oss-120b:
        #     max_tokens=100 -> reasoning 499 chars, content 0 chars  (EMPTY)
        #     max_tokens=400 -> reasoning 850 chars, content 545 chars (ok)
        # and the observed `completion_tokens=64` narrative failure matches
        # result_analyzer.py's num_predict=64 exactly.
        #
        # Two independent mitigations, because either alone can still fail:
        #   1. effort="low" — collapses reasoning spend (measured 233 -> 7
        #      tokens on an identical prompt). None of this pipeline's calls
        #      need deep deliberation: SQL generation is grounded by an
        #      explicit DDL context, and the narrative/summary calls are
        #      short-form writing.
        #   2. headroom — max_tokens is raised so that even when the model
        #      does reason, the CONTENT budget the call site asked for still
        #      survives. num_predict keeps its original meaning ("tokens of
        #      answer I need") instead of silently becoming "tokens of
        #      reasoning + answer".
        #
        # Providers/models that do not reason ignore both fields, so this is
        # safe for every OpenRouter model, not just reasoning ones.
        kwargs["max_tokens"] = num_predict + _REASONING_HEADROOM_TOKENS
        # `extra_body` is a first-class ChatOpenAI constructor parameter, NOT a
        # model_kwargs entry: routing it through model_kwargs still works but
        # emits "Parameters {'extra_body'} should be specified explicitly"
        # on every single call (the same warning the pre-existing `stop`
        # handling below produces).
        kwargs["extra_body"] = {
            # MERGE, not overwrite — extra_body was already set above with
            # {"usage": {"include": True}}, which is what makes OpenRouter
            # return its own authoritative usage.cost. This branch used to
            # replace the whole dict, silently dropping that flag on every
            # call that passes num_predict — i.e. nearly every real call
            # site in the pipeline — which meant token_usage_tap almost
            # never actually saw a real cost to prefer and fell back to the
            # local per-token estimate on nearly every row. That's what was
            # producing a persistent gap against OpenRouter's own billing
            # even after the "prefer real cost" mechanism was built.
            **kwargs.get("extra_body", {}),
            "reasoning": {"effort": reasoning_effort},
            # NOTE: `provider: {require_parameters: true}` was tried here to
            # stop OpenRouter routing to an upstream that silently ignores
            # `reasoning` (a suspected cause of empty completions). It must NOT
            # be re-added: combined with the full parameter set LangChain sends,
            # NO provider qualifies and every request 404s with
            # "No endpoints found that can handle the requested parameters",
            # taking the whole pipeline down. Availability beats a speculative
            # routing preference — the empty-completion case is handled
            # defensively in sql_generator instead (non-streamed retry).
        }
    # ── stop sequences: deliberately NOT forwarded to OpenRouter ────────
    # The pipeline's stop words (["###", "---", "\n\n\n"]) were tuned for the
    # Ollama SQL models, which ramble past the statement. They are actively
    # harmful on a cloud reasoning model:
    #   * a blank-line stop can fire before any SQL is written;
    #   * "---" is ordinary markdown a reasoning model emits while framing its
    #     answer, and "###" is a markdown heading — either truncates the
    #     completion to empty or mid-identifier.
    # Both were observed in production as "SQL generator returned empty output"
    # followed by SQL cut off mid-token (`FROM EKYC."`).
    #
    # Nothing depends on them: extract_sql_from_llm_output() already strips
    # markdown fences and preamble, and max_tokens bounds the response. The
    # Ollama path (_build_ollama_chat) still passes stop through unchanged.
    _ = stop  # intentionally unused on the cloud path
    if format == "json":
        # Translate Ollama's `format="json"` to OpenAI's response_format.
        # Underlying-model support varies; JSON mode is best-effort — the
        # intent-classifier node (the main JSON consumer) already has a
        # heuristic fallback that recovers from a non-JSON response.
        kwargs.setdefault("model_kwargs", {})["response_format"] = {"type": "json_object"}
    elif isinstance(format, dict):
        # A JSON Schema. Previously only the string "json" was translated, so a
        # schema passed on this path was SILENTLY DROPPED and the model
        # answered unconstrained. strict=False because OpenAI strict mode
        # demands every property be required with no free-form defaults, and
        # many OpenRouter upstreams implement only a subset of it; the caller
        # validates the reply with Pydantic regardless.
        kwargs.setdefault("model_kwargs", {})["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "structured_output", "schema": format, "strict": False},
        }
    # See get_chat(timeout=...). Only set when asked for, so every other
    # caller's ChatOpenAI is constructed exactly as before.
    if timeout is not None:
        kwargs["timeout"] = timeout
    kwargs.update(extra_kwargs)
    # The reasoning-preserving subclass (see _ReasoningAwareChatOpenAI): same
    # constructor, same wire behaviour, plus the model's reasoning text kept on
    # the returned message.
    return _reasoning_chat_class()(**kwargs)


class _OpenRouterEmbeddings(Embeddings):
    """
    Direct httpx client for OpenRouter's `POST /embeddings` — deliberately
    NOT `langchain_openai.OpenAIEmbeddings`. That class silently discards
    the response's `usage` field internally (it only ever returns the raw
    embedding vectors to the caller), which would leave `EmbeddingUsageTap`
    with no real token counts to log — a real gap for OpenRouter embedding
    calls specifically, since unlike Ollama they're genuinely billed. This
    class exposes `last_prompt_tokens`/`last_total_tokens` as plain
    attributes after each call so `EmbeddingUsageTap` can read them.

    Implements all four `Embeddings` methods (not just the async pair every
    real call site in this codebase actually uses) — `embed_documents`/
    `embed_query` are `@abstractmethod` on the ABC regardless of whether
    anything calls them today, and leaving them half-implemented would be
    a landmine for a future sync caller.
    """

    def __init__(self, *, model: str, api_key: str, base_url: str,
                 dimensions: Optional[int] = None) -> None:
        self._model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        # Requested output width. Every pgvector column in this schema is
        # vector(1024); openai/text-embedding-3-small is natively 1536 and
        # returns exactly 1024 when the request asks for it (measured
        # 2026-10-22). Without sending this, switching to an OpenRouter
        # embedder fails on the first insert with a dimension mismatch.
        self._dimensions = dimensions

    def _payload(self, texts: list[str]) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self._model, "input": texts}
        if self._dimensions:
            body["dimensions"] = self._dimensions
        return body

    def _drop_dimensions(self, exc: "httpx.HTTPStatusError") -> bool:
        """Should this failure be retried without the `dimensions` parameter?

        Not every embedding model accepts it. A Matryoshka model (OpenAI's
        text-embedding-3-*) needs it to reach 1024; a natively-1024 model such
        as baai/bge-large-en-v1.5 rejects the request outright with a 4xx.
        Sending it unconditionally would therefore break exactly the fixed-width
        models that used to work, so a client-side 4xx retries once without it
        and the instance stops sending it thereafter.

        Only 4xx qualifies: a 5xx or a timeout is a transport problem, and
        silently changing the request shape in response would hide it.
        """
        if self._dimensions is None:
            return False
        status = exc.response.status_code if exc.response is not None else 0
        return 400 <= status < 500
        self.last_prompt_tokens: Optional[int] = None
        self.last_total_tokens: Optional[int] = None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            # Same attribution headers _build_openrouter_chat sends.
            "HTTP-Referer": settings.frontend_url or "http://localhost:3000",
            "X-Title":      "InsightX",
        }

    def _record_usage(self, body: dict[str, Any]) -> None:
        usage = body.get("usage") or {}
        self.last_prompt_tokens = usage.get("prompt_tokens")
        self.last_total_tokens = usage.get("total_tokens")

    def _parse_vectors(self, body: dict[str, Any]) -> list[list[float]]:
        return [item["embedding"] for item in body["data"]]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        # Was a hardcoded 30s. Now the same knob as the Ollama embed client:
        # a 64-document batch to a cloud provider can exceed 30s on a slow
        # link, and an embed timeout should be configurable in one place
        # regardless of which provider serves it.
        async with httpx.AsyncClient(timeout=settings.embed_timeout_seconds) as client:
            try:
                resp = await client.post(
                    f"{self._base_url}/embeddings",
                    headers=self._headers(),
                    json=self._payload(texts),
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if not self._drop_dimensions(exc):
                    raise
                logger.info(
                    "Embedding model %s rejected dimensions=%s (HTTP %s); retrying "
                    "without it and omitting it for the rest of this client's life.",
                    self._model, self._dimensions, exc.response.status_code)
                self._dimensions = None
                resp = await client.post(
                    f"{self._base_url}/embeddings",
                    headers=self._headers(),
                    json=self._payload(texts),
                )
                resp.raise_for_status()
            body = resp.json()
        self._record_usage(body)
        return self._parse_vectors(body)

    async def aembed_query(self, text: str) -> list[float]:
        return (await self.aembed_documents([text]))[0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        with httpx.Client(timeout=30.0) as client:
            try:
                resp = client.post(
                    f"{self._base_url}/embeddings",
                    headers=self._headers(),
                    json=self._payload(texts),
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if not self._drop_dimensions(exc):
                    raise
                self._dimensions = None
                resp = client.post(
                    f"{self._base_url}/embeddings",
                    headers=self._headers(),
                    json=self._payload(texts),
                )
                resp.raise_for_status()
            body = resp.json()
        self._record_usage(body)
        return self._parse_vectors(body)

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


def _build_openrouter_embeddings(cfg) -> "_OpenRouterEmbeddings":
    """
    Mirrors `_build_openrouter_chat`'s decrypt-the-key-and-build pattern
    exactly, for the embedding side.
    """
    encrypted_key = cfg.openrouter_encrypted_api_key
    if not encrypted_key:
        raise RuntimeError(
            "Tenant is configured with provider_embed='openrouter' but has no "
            "saved API key. Save an OpenRouter API key in Settings before "
            "enabling cloud."
        )

    from app.modules.datasources.credential_encryptor import decrypt as decrypt_creds

    plaintext_key: str
    decrypted = decrypt_creds(encrypted_key)
    if isinstance(decrypted, dict):
        plaintext_key = str(decrypted.get("api_key") or "")
    else:  # pragma: no cover — belt-and-braces path
        plaintext_key = str(decrypted)

    if not plaintext_key:
        raise RuntimeError("Decrypted OpenRouter API key is empty — refusing to send request.")

    if not cfg.openrouter_embed_model:
        raise RuntimeError(
            "Tenant is configured with provider_embed='openrouter' but has no "
            "cloud embedding model chosen. Pick a model in Settings before "
            "enabling cloud."
        )

    base_url = cfg.openrouter_endpoint or settings.openrouter_default_endpoint
    return _OpenRouterEmbeddings(
        model=cfg.openrouter_embed_model,
        api_key=plaintext_key,
        base_url=base_url,
        # Ask for the width the pgvector columns actually are. See
        # settings.openrouter_embed_dimensions for the measurement.
        dimensions=settings.openrouter_embed_dimensions,
    )
