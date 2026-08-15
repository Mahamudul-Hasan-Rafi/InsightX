# api/app/core/llm_span_tap.py
#
# Story 116917 — LLM call latency as an OpenTelemetry span + histogram.
#
# WHY A CALLBACK, NOT A WRAPPER
# -----------------------------
# Same reason token_usage_tap.py gives for TokenUsageTap: wrapping the model
# in a Runnable changes get_chat()'s return type from BaseChatModel to
# Runnable, which breaks `.bind_tools()` — and export_tool_node.py's ReAct
# sub-agent needs that. A LangChain AsyncCallbackHandler attaches to the
# model's callback list instead, changing nothing about its type or API.
#
# Attached once, in app/core/llm_factory.py::get_chat, right next to
# TokenUsageTap. Because that factory is the single seam every LLM call in
# the backend goes through (17 previously-inline call sites were refactored
# onto it), one attachment there covers every chat call in the app.
#
# STREAMING: with .astream(), on_llm_end fires once at end-of-stream, so the
# span's duration is full generation wall time. That is the number you want
# for a latency panel.
#
# Records STRUCTURE only — provider, model, purpose, token counts. Never the
# prompt or the completion text.

from __future__ import annotations

import logging
from typing import Any, Optional
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import LLMResult

from app.core.observability import get_meter, get_tracer, record_exception, safe_set_attributes

logger = logging.getLogger(__name__)

_TRACER = get_tracer("insightx.llm")

# Created once at import. When observability is disabled this is a no-op
# instrument off the no-op meter, so record() costs nothing.
_LATENCY_MS = get_meter("insightx.llm").create_histogram(
    name="insightx.llm.duration",
    unit="ms",
    description="LLM call wall-clock duration by provider, model and purpose",
)


class LlmSpanTap(AsyncCallbackHandler):
    """
    One span (and one histogram sample) per LLM call.

    Bound at construction to a specific (provider, use_case, model) tuple —
    one instance per get_chat() call, mirroring TokenUsageTap, so concurrent
    turns can't cross-attribute their timings.

    Spans are kept open across the call by stashing them per run_id: LangChain
    can have several runs in flight against the same handler instance (the
    ReAct sub-agent does exactly this), so a single self._span attribute would
    have them overwrite each other.
    """

    def __init__(self, *, provider_name: str, use_case: str, model_name: str) -> None:
        super().__init__()
        self._provider_name = provider_name
        self._use_case      = use_case
        self._model_name    = model_name
        self._spans: dict[str, Any] = {}

    def _attrs(self) -> dict[str, Any]:
        return {
            "insightx.llm.provider": self._provider_name,
            "insightx.llm.model":    self._model_name,
            "insightx.llm.purpose":  self._use_case,
        }

    async def on_llm_start(
        self,
        serialized: dict[str, Any],
        prompts: list[str],
        *,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        try:
            span = _TRACER.start_span(f"llm.{self._use_case}")
            safe_set_attributes(span, self._attrs())
            # Prompt COUNT, never prompt text.
            safe_set_attributes(span, {"insightx.llm.prompt_count": len(prompts or [])})
            self._spans[str(run_id)] = span
        except Exception:  # pragma: no cover - telemetry must never break a call
            logger.debug("LlmSpanTap: failed to start span", exc_info=True)

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        span = self._spans.pop(str(run_id), None)
        try:
            tokens = _total_tokens(response)
            if span is not None:
                safe_set_attributes(span, {"insightx.llm.total_tokens": tokens})
                _end(span, _LATENCY_MS, self._attrs())
        except Exception:  # pragma: no cover
            logger.debug("LlmSpanTap: failed to end span", exc_info=True)

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        span = self._spans.pop(str(run_id), None)
        if span is None:
            return
        try:
            record_exception(span, error)
            _end(span, _LATENCY_MS, {**self._attrs(), "insightx.llm.failed": True})
        except Exception:  # pragma: no cover
            logger.debug("LlmSpanTap: failed to end errored span", exc_info=True)


def _end(span: Any, histogram: Any, attributes: dict[str, Any]) -> None:
    """
    Close the span and record its duration. OTel spans don't expose their own
    elapsed time, so the duration is computed from the SDK's start/end
    timestamps when available and simply skipped otherwise — a missing metric
    sample is preferable to a wrong one.
    """
    start_ns = getattr(span, "start_time", None)
    span.end()
    end_ns = getattr(span, "end_time", None)
    if start_ns and end_ns and end_ns >= start_ns:
        histogram.record((end_ns - start_ns) / 1_000_000.0, attributes)


def _total_tokens(response: LLMResult) -> Optional[int]:
    """
    Best-effort total token count off the LLMResult. Deliberately tolerant:
    token accounting is token_usage_tap.py's job, this is only a span
    attribute and must never raise.
    """
    try:
        for generations in (response.generations or []):
            for generation in generations:
                message = getattr(generation, "message", None)
                usage = getattr(message, "usage_metadata", None)
                if usage and usage.get("total_tokens"):
                    return int(usage["total_tokens"])
        usage = (response.llm_output or {}).get("token_usage") or {}
        if usage.get("total_tokens"):
            return int(usage["total_tokens"])
    except Exception:  # pragma: no cover
        pass
    return None
