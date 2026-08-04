"""
app/core/token_usage_tap.py

M9 — Model Configuration, User Story 115263.

A LangChain AsyncCallbackHandler that captures per-call token usage from a
chat-model completion and dispatches it to
`token_usage_service.record_usage_safe` as a background task.

WHY A CALLBACK, NOT A RUNNABLE WRAPPER
──────────────────────────────────────
The obvious alternative — `model | RunnableLambda(record)` — would work for
`.ainvoke()` but would change the return type from `BaseChatModel` to
`Runnable`, breaking `.bind_tools()` (used by `export_tool_node.py`'s ReAct
sub-agent). A callback attached at construction time via the `callbacks=`
constructor kwarg preserves the full `BaseChatModel` interface: `.bind_tools`,
`.astream`, `.ainvoke`, and the streaming/cancel semantics all still work.

TOKEN-COUNT SHAPES
──────────────────
LangChain normalises usage into `AIMessage.usage_metadata` (as of LC ≥ 0.2)
with the shape:

    {
      "input_tokens":  int,
      "output_tokens": int,
      "total_tokens":  int,
    }

Both `langchain-openai.ChatOpenAI` (for OpenRouter, since it's
OpenAI-compatible) and `langchain-ollama.ChatOllama` fill this field on the
final response. `on_llm_end` receives an `LLMResult` whose `generations[0][0]`
carries an `AIMessage` (`.message`) — we read `usage_metadata` off that.

Older `llm_output.token_usage` (the legacy per-provider shape) is used as a
fallback so older LangChain versions or providers that skipped
`usage_metadata` still get counted.

STREAMING
─────────
`on_llm_end` fires ONCE, at the end of the stream, with the aggregated
usage. This is exactly what we want — logging per-chunk would produce N
rows per call.

BEST-EFFORT
───────────
The handler is wrapped so that ANY failure inside it — malformed response,
unreachable DB, whatever — is caught and logged as a warning. A failing tap
must never surface as a user-visible chat error.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.embeddings import Embeddings
from langchain_core.outputs import LLMResult

logger = logging.getLogger(__name__)

# Fire-and-forget background tasks (usage-logging DB writes triggered from a
# callback that isn't awaited by its caller) need a strong reference kept
# somewhere until they finish — asyncio.create_task() only pins the coroutine
# to the loop; the Task object itself has nothing else keeping it alive, so
# without this it can be garbage-collected mid-execution (a well-known
# asyncio gotcha). Every fire-and-forget call site in this module goes
# through _fire_and_forget() below so this is fixed in exactly one place.
_background_tasks: set[asyncio.Task] = set()


def _on_background_task_done(task: asyncio.Task) -> None:
    _background_tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("Background usage-tracking task failed: %s", task.exception())


def _fire_and_forget(coro: Any) -> None:
    """
    Schedule `coro` on the running loop without awaiting it, keeping a
    strong reference until it completes (see _background_tasks above).
    """
    try:
        task = asyncio.create_task(coro)
    except RuntimeError:  # pragma: no cover
        # No running loop (shouldn't happen from within an async callback
        # or an async embeddings call), or loop is closed. Log and drop.
        logger.warning("TokenUsageTap: no running loop for background usage-tracking task", exc_info=True)
        return
    _background_tasks.add(task)
    task.add_done_callback(_on_background_task_done)


class TokenUsageTap(AsyncCallbackHandler):
    """
    Records one `token_usage_log` row per completed LLM call for one tenant
    + provider + purpose combination.

    Bound at construction time to a specific (tenant_id, provider_name,
    use_case, model_name) tuple — one tap instance per `get_chat` call, so
    an unrelated concurrent chat turn for the same tenant doesn't cross-log
    into this call's counters.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        provider_name: str,
        use_case: str,
        model_name: str,
    ) -> None:
        super().__init__()
        self._tenant_id     = tenant_id
        self._provider_name = provider_name
        self._use_case      = use_case
        self._model_name    = model_name

    # ── AsyncCallbackHandler interface ──────────────────────────────────
    #
    # `raise_error = False` (the default) means a raised exception in
    # this callback is swallowed by the LangChain runtime instead of
    # bubbling into the caller's chat turn. Belt-and-braces around the
    # try/except below.

    async def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: Optional[UUID] = None,
        **kwargs: Any,
    ) -> None:
        try:
            prompt_t, completion_t, total_t = _extract_usage(response)
        except Exception:  # pragma: no cover
            logger.warning("TokenUsageTap: failed to extract usage from LLMResult", exc_info=True)
            return

        # If we didn't manage to pull ANY token count out of the response,
        # still record the row: the call did happen, and the daily bar
        # chart's "call_count" is a useful signal even when providers omit
        # counts. Cost stays at $0 since prompt/completion are both None.
        # Local import to avoid a circular dep at module load.
        from app.modules.model_config.token_usage_service import record_usage_safe

        # Fire-and-forget: the LangChain callback contract doesn't await
        # our follow-up work, but we still want the DB write to happen.
        _fire_and_forget(record_usage_safe(
            tenant_id     = self._tenant_id,
            provider_name = self._provider_name,
            use_case      = self._use_case,
            model_name    = self._model_name,
            prompt_tokens     = prompt_t,
            completion_tokens = completion_t,
            total_tokens      = total_t,
        ))


class EmbeddingUsageTap(Embeddings):
    """
    Wraps a real `Embeddings` implementation so embedding calls show up in
    the M9 token-usage dashboard's use_case breakdown — `018_token_usage_
    tracking.sql`'s own comment reserves `use_case='embed'` "for
    completeness", but nothing ever wrote one until this.

    Unlike TokenUsageTap, this can't hook a LangChain callback: Embeddings
    has no callback-manager-driven lifecycle the way BaseChatModel does, and
    llm_factory.get_embeddings() has no extra_kwargs/callbacks parameter to
    thread one through. Composition instead — delegate every call to the
    real embedder, then fire-and-forget a usage row.

    No token counts: Ollama's embeddings API doesn't return usage the way
    its chat completions do, so prompt/completion/total are always None and
    cost is always $0 (record_usage_safe treats missing counts the same way
    TokenUsageTap does for a provider that omits them) — this only restores
    the call-count signal, not cost tracking.

    One row per embed_documents()/embed_query() CALL, not per document — a
    batch embed of many columns (see column_embedder.py) logs as one row.
    Accepted as the "lightweight" scope for this fix; no per-item batching
    convention exists elsewhere in this codebase to model a finer-grained
    approach on.

    Implements all four Embeddings methods (embed_documents/embed_query are
    @abstractmethod on the ABC even though every real call site in this
    codebase only ever calls the async pair).
    """

    def __init__(self, inner: Embeddings, *, tenant_id: str, model_name: str) -> None:
        self._inner      = inner
        self._tenant_id   = tenant_id
        self._model_name  = model_name

    def _record(self) -> None:
        from app.modules.model_config.token_usage_service import record_usage_safe

        _fire_and_forget(record_usage_safe(
            tenant_id     = self._tenant_id,
            provider_name = "ollama",
            use_case      = "embed",
            model_name    = self._model_name,
            prompt_tokens     = None,
            completion_tokens = None,
            total_tokens      = None,
        ))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        result = self._inner.embed_documents(texts)
        self._record()
        return result

    def embed_query(self, text: str) -> list[float]:
        result = self._inner.embed_query(text)
        self._record()
        return result

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        result = await self._inner.aembed_documents(texts)
        self._record()
        return result

    async def aembed_query(self, text: str) -> list[float]:
        result = await self._inner.aembed_query(text)
        self._record()
        return result


def _extract_usage(
    response: LLMResult,
) -> tuple[Optional[int], Optional[int], Optional[int]]:
    """
    Returns (prompt_tokens, completion_tokens, total_tokens).

    Tries three shapes in order — most standard to most legacy:

      1. AIMessage.usage_metadata   (LangChain-standard, LC ≥ 0.2)
      2. AIMessage.response_metadata.token_usage  (OpenAI-style)
      3. LLMResult.llm_output.token_usage         (very old LC path)

    Each field is None if unavailable. Fields are summed across
    generations for the (rare) multi-generation completion.
    """
    prompt = 0
    completion = 0
    total = 0
    found = False

    for gen_list in response.generations:
        for gen in gen_list:
            message = getattr(gen, "message", None)
            usage_md: Optional[dict[str, Any]] = None

            # 1. Standardised usage_metadata
            if message is not None:
                candidate = getattr(message, "usage_metadata", None)
                if isinstance(candidate, dict):
                    usage_md = candidate

            if usage_md:
                found = True
                prompt     += _coerce_int(usage_md.get("input_tokens"))
                completion += _coerce_int(usage_md.get("output_tokens"))
                total      += _coerce_int(usage_md.get("total_tokens"))
                continue

            # 2. Legacy per-provider response_metadata
            if message is not None:
                resp_md = getattr(message, "response_metadata", None) or {}
                token_usage = resp_md.get("token_usage") if isinstance(resp_md, dict) else None
                if isinstance(token_usage, dict):
                    found = True
                    prompt     += _coerce_int(token_usage.get("prompt_tokens"))
                    completion += _coerce_int(token_usage.get("completion_tokens"))
                    total      += _coerce_int(token_usage.get("total_tokens"))
                    continue

                # Ollama alternate keys (in some LC versions)
                p = resp_md.get("prompt_eval_count") if isinstance(resp_md, dict) else None
                c = resp_md.get("eval_count")        if isinstance(resp_md, dict) else None
                if p is not None or c is not None:
                    found = True
                    prompt     += _coerce_int(p)
                    completion += _coerce_int(c)
                    total      += _coerce_int(p) + _coerce_int(c)
                    continue

    # 3. LLMResult.llm_output.token_usage — the very old fallback path.
    if not found:
        llm_output = getattr(response, "llm_output", None) or {}
        token_usage = llm_output.get("token_usage") if isinstance(llm_output, dict) else None
        if isinstance(token_usage, dict):
            found = True
            prompt     = _coerce_int(token_usage.get("prompt_tokens"))
            completion = _coerce_int(token_usage.get("completion_tokens"))
            total      = _coerce_int(token_usage.get("total_tokens"))

    if not found:
        return (None, None, None)

    # If a provider gave us prompt+completion but no total, derive it.
    if total == 0 and (prompt or completion):
        total = prompt + completion

    return (prompt or None, completion or None, total or None)


def _coerce_int(value: Any) -> int:
    """None / non-int → 0. Used inside the summing loops above."""
    if isinstance(value, bool):  # bool is an int subclass — refuse it
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return 0
