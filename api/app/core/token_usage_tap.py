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
from typing import Any, NamedTuple, Optional

# Rough bytes-per-token ratio used ONLY for the embedding estimate below,
# where the provider's real count is unreachable (see EmbeddingUsageTap).
# ~4 characters per token is the standard English approximation; it is not
# tuned per tokenizer because nothing downstream bills on it.
_ESTIMATED_CHARS_PER_TOKEN = 4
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
            usage = _extract_usage(response)
        except Exception:  # pragma: no cover
            logger.warning("TokenUsageTap: failed to extract usage from LLMResult", exc_info=True)
            return

        # A cloud call that reports no tokens at all is worth surfacing: it
        # means this row will contribute nothing to the cost total, so the
        # dashboard will silently under-report. (The usual cause was
        # stream_usage being off for a custom base_url — fixed in
        # llm_factory — but a new provider could reintroduce it.)
        if (
            self._provider_name == "openrouter"
            and usage.prompt_tokens is None
            and usage.completion_tokens is None
            and usage.reported_cost_usd is None
        ):
            logger.warning(
                "TokenUsageTap: cloud call to %s (%s) returned NO usage data — "
                "this call will be recorded at $0 and the cost total will "
                "under-report.",
                self._model_name, self._use_case,
            )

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
            prompt_tokens     = usage.prompt_tokens,
            completion_tokens = usage.completion_tokens,
            total_tokens      = usage.total_tokens,
            cached_tokens     = usage.cached_tokens,
            reported_cost_usd = usage.reported_cost_usd,
        ))

    async def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: Optional[UUID] = None,
        **kwargs: Any,
    ) -> None:
        """
        A call that raises never reaches on_llm_end, so it was previously
        never logged at all — meaning a request OpenRouter had already
        started billing (e.g. one that fails after streaming partway through)
        silently under-counted the tap's own tally versus OpenRouter's real
        spend. There is no usage/cost data on a raised exception to recover,
        but recording a zero-usage row at least keeps call_count (and the
        fact that a call to this model/purpose failed) visible, matching the
        "still record the row" philosophy on_llm_end already applies when a
        provider omits usage entirely.
        """
        from app.modules.model_config.token_usage_service import record_usage_safe

        _fire_and_forget(record_usage_safe(
            tenant_id     = self._tenant_id,
            provider_name = self._provider_name,
            use_case      = self._use_case,
            model_name    = self._model_name,
            prompt_tokens     = None,
            completion_tokens = None,
            total_tokens      = None,
            cached_tokens     = None,
            reported_cost_usd = None,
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

    Token counts come from one of two places depending on the provider, and
    the difference is visible in the row's `is_estimated` flag:

      - OpenRouter — `inner` is `llm_factory._OpenRouterEmbeddings`, which
        exists precisely so the response's `usage` block survives; it exposes
        `last_prompt_tokens`/`last_total_tokens` after each call. Those are
        REAL counts, so the row is recorded with `is_estimated=False` and,
        combined with `_get_pricing_map` now also loading OpenRouter's
        embedding catalog, gets a real non-zero cost. This matters because
        unlike Ollama, OpenRouter embeddings are genuinely billed.
      - Ollama — no usage is reachable (see `_record` below), so the count is
        approximated from input size and flagged `is_estimated=True`. Cost is
        unaffected either way: local embeddings are free.

    The attributes are read with `getattr(..., None)`, which keeps this class
    generic over any inner implementation — `OllamaEmbeddings` simply doesn't
    have them and the lookup returns None, falling through to the estimate.

    One row per embed_documents()/embed_query() CALL, not per document — a
    batch embed of many columns (see column_embedder.py) logs as one row
    carrying that call's total usage. Accepted as the "lightweight" scope for
    this fix; no per-item batching convention exists elsewhere in this
    codebase to model a finer-grained approach on.

    Implements all four Embeddings methods (embed_documents/embed_query are
    @abstractmethod on the ABC even though every real call site in this
    codebase only ever calls the async pair).
    """

    def __init__(
        self,
        inner: Embeddings,
        *,
        tenant_id: str,
        provider_name: str,
        model_name: str,
    ) -> None:
        self._inner         = inner
        self._tenant_id      = tenant_id
        self._provider_name  = provider_name
        self._model_name     = model_name

    def _record(self, texts: list[str]) -> None:
        """
        Log one embed call, preferring the provider's REAL token counts and
        falling back to an estimate only when they're unreachable.

        Why an estimate is ever needed: Ollama's /api/embed response does
        carry `prompt_eval_count`, but langchain-ollama throws it away —
        OllamaEmbeddings.aembed_documents returns `response["embeddings"]`
        and nothing else, so the real number is genuinely unreachable
        without bypassing the client we deliberately route everything
        through (the M9 llm_factory seam). Rather than log embeddings as
        zero tokens forever — which made the dashboard's TOKENS tile blind
        to a real and sometimes large workload, e.g. a full-schema reindex —
        approximate from input size and mark the row `is_estimated`.

        OpenRouter needs no such fallback: `_OpenRouterEmbeddings` was
        written specifically to keep the response's `usage` block, so its
        counts are exact and the row is marked as such. Getting this
        distinction right is what lets a future cost discrepancy be
        attributed rather than guessed at — the same reason `is_estimated`
        exists on the chat side.
        """
        from app.modules.model_config.token_usage_service import record_usage_safe

        real_prompt = getattr(self._inner, "last_prompt_tokens", None)
        real_total  = getattr(self._inner, "last_total_tokens", None)

        if real_prompt is not None or real_total is not None:
            prompt_tokens = real_prompt
            total_tokens  = real_total
            is_estimated  = False
        else:
            estimated = sum(len(t) for t in texts) // _ESTIMATED_CHARS_PER_TOKEN or None
            prompt_tokens = estimated
            total_tokens  = estimated
            is_estimated  = True

        _fire_and_forget(record_usage_safe(
            tenant_id     = self._tenant_id,
            provider_name = self._provider_name,
            use_case      = "embed",
            model_name    = self._model_name,
            prompt_tokens     = prompt_tokens,
            completion_tokens = None,   # embeddings generate no output tokens
            total_tokens      = total_tokens,
            is_estimated      = is_estimated,
        ))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        result = self._inner.embed_documents(texts)
        self._record(texts)
        return result

    def embed_query(self, text: str) -> list[float]:
        result = self._inner.embed_query(text)
        self._record([text])
        return result

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        result = await self._inner.aembed_documents(texts)
        self._record(texts)
        return result

    async def aembed_query(self, text: str) -> list[float]:
        result = await self._inner.aembed_query(text)
        self._record([text])
        return result


class ExtractedUsage(NamedTuple):
    """
    What one LLM response told us about what it consumed.

    `cached_tokens` and `reported_cost_usd` are the two additions that make
    the dashboard agree with OpenRouter's own billing:

      - cached_tokens: a prompt-cache HIT is billed far below the normal
        prompt rate (and OpenRouter reports a cache hit rate in the tens of
        percent for this workload). Pricing every input token at the full
        rate systematically OVER-estimates.
      - reported_cost_usd: OpenRouter's own figure for this exact call.
        Always preferred over our estimate when present, because estimation
        cannot see per-request fees, BYOK fees, or the price of whichever
        upstream provider actually served the request.
    """
    prompt_tokens:     Optional[int]
    completion_tokens: Optional[int]
    total_tokens:      Optional[int]
    cached_tokens:     Optional[int]
    reported_cost_usd: Optional[float]


_EMPTY_USAGE = ExtractedUsage(None, None, None, None, None)


def _extract_usage(response: LLMResult) -> ExtractedUsage:
    """
    Pull token counts, cached-token count and any provider-reported cost out
    of an LLMResult.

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
    cached = 0
    cost = 0.0
    found = False
    found_cost = False

    for gen_list in response.generations:
        for gen in gen_list:
            message = getattr(gen, "message", None)
            usage_md: Optional[dict[str, Any]] = None
            resp_md: dict[str, Any] = {}

            if message is not None:
                candidate = getattr(message, "usage_metadata", None)
                if isinstance(candidate, dict):
                    usage_md = candidate
                raw_resp_md = getattr(message, "response_metadata", None)
                if isinstance(raw_resp_md, dict):
                    resp_md = raw_resp_md

            # Cost and cache details ride along in the provider's raw usage
            # block, NOT in LangChain's normalised usage_metadata — so read
            # them from response_metadata regardless of which token shape
            # below ends up matching.
            raw_usage = resp_md.get("token_usage")
            if isinstance(raw_usage, dict):
                c = _coerce_float(raw_usage.get("cost"))
                if c is not None:
                    found_cost = True
                    cost += c

            # Cached-token count, which the SAME generation may report
            # through BOTH channels: the provider's raw
            # `prompt_tokens_details.cached_tokens` and LangChain's
            # normalised `input_token_details.cache_read`. They are the same
            # underlying number, so take the MAX of the two — summing them
            # double-counts, which would bill twice as many tokens at the
            # cheap cache rate and UNDER-estimate the cost.
            gen_cached = 0
            if isinstance(raw_usage, dict):
                details = raw_usage.get("prompt_tokens_details")
                if isinstance(details, dict):
                    gen_cached = max(gen_cached, _coerce_int(details.get("cached_tokens")))
            if usage_md:
                input_details = usage_md.get("input_token_details")
                if isinstance(input_details, dict):
                    gen_cached = max(gen_cached, _coerce_int(input_details.get("cache_read")))
            # Summed ACROSS generations (each is a separate completion), but
            # max WITHIN one — hence the per-generation accumulator above.
            cached += gen_cached

            # 1. Standardised usage_metadata
            if usage_md:
                found = True
                prompt     += _coerce_int(usage_md.get("input_tokens"))
                completion += _coerce_int(usage_md.get("output_tokens"))
                total      += _coerce_int(usage_md.get("total_tokens"))
                continue

            # 2. Legacy per-provider response_metadata
            if message is not None:
                token_usage = raw_usage if isinstance(raw_usage, dict) else None
                if isinstance(token_usage, dict):
                    found = True
                    prompt     += _coerce_int(token_usage.get("prompt_tokens"))
                    completion += _coerce_int(token_usage.get("completion_tokens"))
                    total      += _coerce_int(token_usage.get("total_tokens"))
                    continue

                # Ollama alternate keys (in some LC versions)
                p = resp_md.get("prompt_eval_count")
                c_ = resp_md.get("eval_count")
                if p is not None or c_ is not None:
                    found = True
                    prompt     += _coerce_int(p)
                    completion += _coerce_int(c_)
                    total      += _coerce_int(p) + _coerce_int(c_)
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
            c = _coerce_float(token_usage.get("cost"))
            if c is not None:
                found_cost = True
                cost += c

    if not found and not found_cost:
        return _EMPTY_USAGE

    # If a provider gave us prompt+completion but no total, derive it.
    if total == 0 and (prompt or completion):
        total = prompt + completion

    return ExtractedUsage(
        prompt_tokens     = prompt or None,
        completion_tokens = completion or None,
        total_tokens      = total or None,
        cached_tokens     = cached or None,
        # 0.0 is a MEANINGFUL reported cost (a free model), so it must not be
        # collapsed to None the way the token counts are — that would fall
        # back to estimating a model we were explicitly told was free.
        reported_cost_usd = cost if found_cost else None,
    )


def _coerce_float(value: Any) -> Optional[float]:
    """None / unparseable → None. Distinguishes 'absent' from a real 0.0."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_int(value: Any) -> int:
    """None / non-int → 0. Used inside the summing loops above."""
    if isinstance(value, bool):  # bool is an int subclass — refuse it
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return 0
