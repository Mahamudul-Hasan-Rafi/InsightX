"""
app/core/prompt_archive.py
──────────────────────────
Full-text archive of every prompt InsightX sends to an LLM, in Elasticsearch.

WHAT IS STORED
──────────────
One document per model call, holding exactly what the model was FED — every
message with its role (system / user / assistant / tool), the concatenated
system prompt and user prompt, and the full prompt as one text — plus what it
RETURNED: the reply text, the reasoning text (when the provider returns it),
finish reason, token usage, latency or the error. Searchable in Kibana (data
view "InsightX LLM prompts"). The document is written once, when the call
ends, so the data stream stays append-only.

Each document also carries how to find the call again: the pipeline stage
(`node`), the call label (`stage`, e.g. "sql_generation", "critic_review"),
model/provider/purpose, temperature and max tokens, the label details (prompt
composition, retry counters) and — when a Langfuse trace is active — its
trace id, session (conversation) id, user and tags, so a prompt found in
Kibana opens straight to its Langfuse trace and vice versa.

DESIGN RULES
────────────
1. OFF BY DEFAULT (`ELASTIC_PROMPTS_ENABLED=false`) and FAIL-OPEN.
2. NEVER ON THE REQUEST PATH. The callback runs inline (no executor hop) and
   only builds a dict of references and puts it on a bounded in-memory queue
   — no network, no serialisation. A daemon thread drains the queue and
   bulk-writes. A full queue or an unreachable cluster DROPS documents (with
   one warning) rather than slowing or failing a user's turn.
3. ONE CAPTURE POINT. Attached by llm_factory.get_chat to every model it
   builds; every LLM call passes through that seam exactly once, inside or
   outside a graph run, so nothing is archived twice.
4. LEAST PRIVILEGE. The app writes as `insightx_llm_prompts`, whose role can
   only append to the `insightx-llm-prompts` data stream. Index template,
   30-day ILM policy, role and user are created once by
   scripts/setup_elastic_prompt_archive.py with superuser credentials the app
   never holds. TLS is verified against the cluster's own CA
   (api/certs/elasticsearch-http-ca.crt).

SENSITIVE DATA
──────────────
Prompts contain schema annotations (including names of restricted/PII-tagged
columns), curated business rules, conversation history and — in the
narrative/judge prompts — query result rows after governance masking. Treat
the data stream as governed HR data: restricted Kibana access, 30-day ILM
deletion. See CLAUDE.md "Elasticsearch prompt archive".
"""
from __future__ import annotations

import logging
import queue
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from langchain_core.callbacks import BaseCallbackHandler

from app.core.config import settings

logger = logging.getLogger(__name__)

_API_DIR = Path(__file__).resolve().parents[2]
_HOST = socket.gethostname()

_QUEUE: Optional[queue.Queue] = None
_WRITER: Optional["_Writer"] = None
_LOCK = threading.Lock()
_INIT_FAILED = False
_WARNED: set[str] = set()
_DROPPED = 0


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key in _WARNED:
        return
    _WARNED.add(key)
    logger.warning(message, *args)


# ─────────────────────────────────────────────────────────────────────────
# Writer thread
# ─────────────────────────────────────────────────────────────────────────

def _client():
    """Elasticsearch client for the writer thread (never the request path)."""
    from elasticsearch import Elasticsearch

    ca = settings.elastic_prompts_ca_certs
    if ca and not Path(ca).is_absolute():
        ca = str(_API_DIR / ca)
    return Elasticsearch(
        settings.elastic_prompts_url,
        basic_auth=(settings.elastic_prompts_username, settings.elastic_prompts_password),
        ca_certs=ca or None,
        request_timeout=settings.elastic_prompts_timeout_seconds,
        retry_on_timeout=False,
        max_retries=1,
    )


class _Writer(threading.Thread):
    """Drains the queue in batches and appends them to the data stream.

    Flushes every `elastic_prompts_flush_seconds` or as soon as a batch
    fills. A failed batch is dropped (counted, warned once) and the writer
    backs off, so an outage costs only the prompts sent during it.
    """

    def __init__(self, q: queue.Queue) -> None:
        super().__init__(name="insightx-prompt-archive", daemon=True)
        self._q = q
        self._stop = threading.Event()
        self._es = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        batch: list[dict] = []
        deadline = time.monotonic() + settings.elastic_prompts_flush_seconds
        while not (self._stop.is_set() and self._q.empty() and not batch):
            timeout = max(0.05, deadline - time.monotonic())
            try:
                batch.append(self._q.get(timeout=timeout))
            except queue.Empty:
                pass
            full = len(batch) >= settings.elastic_prompts_batch_size
            due = time.monotonic() >= deadline
            if batch and (full or due or self._stop.is_set()):
                self._send(batch)
                batch = []
            if due:
                # Record cancelled calls whose handler outlived them (backstop
                # for PromptArchiveHandler.__del__). Cheap: a dict scan.
                _sweep_stale_pending()
            if due or full:
                deadline = time.monotonic() + settings.elastic_prompts_flush_seconds

    def _send(self, batch: list[dict]) -> None:
        global _DROPPED
        try:
            from elasticsearch import helpers

            if self._es is None:
                self._es = _client()
            actions = [{"_op_type": "create", "_index": settings.elastic_prompts_data_stream,
                        "_id": doc.get("run_id"), "_source": doc} for doc in batch]
            ok, errors = helpers.bulk(self._es, actions, raise_on_error=False,
                                      raise_on_exception=False, stats_only=False)
            # A duplicate _id (same run archived twice) is a 409 — harmless.
            real = [e for e in (errors or [])
                    if (e.get("create") or {}).get("status") != 409]
            if real:
                _DROPPED += len(real)
                _warn_once("bulk_errors", "Prompt archive: %d document(s) rejected, e.g. %s",
                           len(real), str(real[0])[:300])
        except Exception as exc:
            _DROPPED += len(batch)
            _warn_once("bulk", "Prompt archive unavailable (%s: %s); prompts are being dropped "
                       "until it recovers.", type(exc).__name__, str(exc)[:200])
            self._es = None
            self._stop.wait(5.0)          # back off; never spin against a dead cluster


def _queue() -> Optional[queue.Queue]:
    """Start the queue + writer on first use; None when disabled/misconfigured."""
    global _QUEUE, _WRITER, _INIT_FAILED
    if not settings.elastic_prompts_enabled or _INIT_FAILED:
        return None
    if _QUEUE is not None:
        return _QUEUE
    with _LOCK:
        if _QUEUE is not None or _INIT_FAILED:
            return _QUEUE
        try:
            if not (settings.elastic_prompts_url and settings.elastic_prompts_username
                    and settings.elastic_prompts_password):
                raise RuntimeError("ELASTIC_PROMPTS_ENABLED=true but ELASTIC_PROMPTS_URL / "
                                   "_USERNAME / _PASSWORD are not all set")
            import elasticsearch  # noqa: F401 — fail now, not in the thread
            q: queue.Queue = queue.Queue(maxsize=max(10, settings.elastic_prompts_queue_max))
            writer = _Writer(q)
            writer.start()
            _QUEUE, _WRITER = q, writer
            logger.info("LLM prompt archive enabled → %s/%s", settings.elastic_prompts_url,
                        settings.elastic_prompts_data_stream)
        except Exception as exc:
            _INIT_FAILED = True
            _warn_once("init", "LLM prompt archive disabled for this process: %s", exc)
        return _QUEUE


def flush(timeout_seconds: float = 10.0) -> None:
    """Wait until the queue is drained (scripts/tests). Bounded; never raises."""
    q = _QUEUE
    end = time.monotonic() + timeout_seconds
    while q is not None and not q.empty() and time.monotonic() < end:
        time.sleep(0.1)
    # One more flush interval so the writer can send its last partial batch.
    time.sleep(min(settings.elastic_prompts_flush_seconds + 0.5, max(0.0, end - time.monotonic())))


async def shutdown(timeout_seconds: float = 5.0) -> None:
    """Stop the writer, letting it send what is queued — bounded."""
    import asyncio

    global _QUEUE, _WRITER
    writer = _WRITER
    if writer is None:
        return
    writer.stop()
    try:
        await asyncio.wait_for(asyncio.to_thread(writer.join, timeout_seconds),
                               timeout=timeout_seconds + 1)
    except Exception:
        pass
    if _DROPPED:
        logger.warning("Prompt archive dropped %d prompt document(s) this process.", _DROPPED)
    _QUEUE, _WRITER = None, None


def _reset_for_tests() -> None:
    global _QUEUE, _WRITER, _INIT_FAILED, _DROPPED
    if _WRITER is not None:
        _WRITER.stop()
    _QUEUE, _WRITER, _INIT_FAILED, _DROPPED = None, None, False, 0
    with _PENDING_LOCK:
        _PENDING.clear()
    _WARNED.clear()


# ─────────────────────────────────────────────────────────────────────────
# Callback
# ─────────────────────────────────────────────────────────────────────────

def _content_text(content: Any) -> str:
    """Message content as text. Multi-part content keeps its text parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return str(content)


_ROLE = {"system": "system", "human": "user", "ai": "assistant", "tool": "tool",
         "function": "function", "chat": "user"}


class PromptArchiveHandler(BaseCallbackHandler):
    """Captures the INPUT of every chat-model / LLM call and enqueues it.

    run_inline: called directly on the caller's event loop instead of hopping
    to an executor thread — the work is a few dict lookups and one
    non-blocking put, cheaper than the hop, and it reads context variables
    (the Langfuse scope, the call label) from the caller's own context.
    """

    run_inline = True
    raise_error = False

    def __init__(self, *, purpose: str) -> None:
        self._purpose = purpose
        # Run ids this handler started and has not seen end. The documents
        # themselves live in the module-level _PENDING registry so the writer
        # thread's sweep can still reach them after this handler is gone.
        self._run_ids: set = set()

    def __del__(self) -> None:
        # CANCELLED / TIMED-OUT CALLS. When a caller wraps a model call in
        # asyncio.timeout()/wait_for() and the deadline fires, LangChain's
        # ainvoke path (asyncio.gather) propagates CancelledError without
        # calling on_llm_end or on_llm_error — measured 2026-10-27: a result
        # judge timeout left no trace anywhere. The handler is discarded with
        # the model right after, so its unfinished calls are written here as
        # outcome="cancelled" with their full prompt. Never raises.
        try:
            for run_id in list(self._run_ids):
                _finish_pending(run_id, outcome="cancelled",
                                error="No end event: the call was cancelled or timed out "
                                      "before the model returned.")
        except Exception:
            pass

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None,
                            tags=None, metadata=None, **kwargs) -> None:
        try:
            flat = [m for batch in messages for m in batch]
            rows = [(_ROLE.get(getattr(m, "type", ""), getattr(m, "type", "message")),
                     _content_text(getattr(m, "content", ""))) for m in flat]
            self._enqueue(rows, run_id, parent_run_id, tags, metadata, kwargs)
        except Exception as exc:
            _warn_once("capture", "Prompt archive: capture failed (%s)", exc)

    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None,
                     tags=None, metadata=None, **kwargs) -> None:
        try:
            self._enqueue([("user", p) for p in prompts], run_id, parent_run_id, tags,
                          metadata, kwargs)
        except Exception as exc:
            _warn_once("capture", "Prompt archive: capture failed (%s)", exc)

    def _enqueue(self, rows, run_id, parent_run_id, tags, metadata, kwargs) -> None:
        """Capture the prompt now; the document is queued when the call ends."""
        if _queue() is None:
            return
        doc = _document(rows, run_id=run_id, parent_run_id=parent_run_id,
                        metadata=metadata or {}, kwargs=kwargs, purpose=self._purpose)
        with _PENDING_LOCK:
            if len(_PENDING) >= _MAX_PENDING:
                # Bounded: the oldest unfinished call is written without a reply
                # rather than held forever.
                stale_id = next(iter(_PENDING))
                stale, _ = _PENDING.pop(stale_id)
                stale["outcome"] = "no_end_event"
                _put(stale)
            _PENDING[run_id] = (doc, time.monotonic())
        self._run_ids.add(run_id)

    def on_llm_end(self, response, *, run_id, **kwargs) -> None:
        try:
            self._run_ids.discard(run_id)
            _finish_pending(run_id, outcome="ok", response=response)
        except Exception as exc:
            _warn_once("capture_end", "Prompt archive: reply capture failed (%s)", exc)

    def on_llm_error(self, error, *, run_id, **kwargs) -> None:
        try:
            self._run_ids.discard(run_id)
            _finish_pending(run_id, outcome="error",
                            error=f"{type(error).__name__}: {str(error)[:2000]}")
        except Exception as exc:
            _warn_once("capture_end", "Prompt archive: error capture failed (%s)", exc)


# Prompts captured but not yet ended, across every handler: run_id -> (doc,
# monotonic start). Module-level (not per handler) so a cancelled call can be
# recorded even after its handler is gone: by the handler's __del__ at once,
# or by the writer thread's sweep after _PENDING_MAX_AGE_SECONDS.
_PENDING: dict[Any, tuple[dict, float]] = {}
_PENDING_LOCK = threading.Lock()
_MAX_PENDING = 256
# Longer than every configured model-call deadline (critic 180 s, judge ≤180 s,
# SQL provider timeouts), so a slow call that WILL end is never swept early.
_PENDING_MAX_AGE_SECONDS = 600


def _finish_pending(run_id: Any, *, outcome: str, response: Any = None,
                    error: Optional[str] = None) -> None:
    """Complete one pending call's document and queue it. No-op if unknown."""
    with _PENDING_LOCK:
        entry = _PENDING.pop(run_id, None)
    if entry is None:
        return
    doc, started = entry
    doc["latency_ms"] = int((time.monotonic() - started) * 1000)
    if response is not None:
        doc.update(_response_fields(response))
    doc["outcome"] = outcome
    if error:
        doc["error"] = error
    _put(doc)


def _sweep_stale_pending() -> None:
    """Backstop for calls whose end never arrives and whose handler is still
    alive (held by a long-lived object): record them as no_end_event."""
    cutoff = time.monotonic() - _PENDING_MAX_AGE_SECONDS
    with _PENDING_LOCK:
        stale = [rid for rid, (_, started) in _PENDING.items() if started < cutoff]
    for run_id in stale:
        _finish_pending(run_id, outcome="no_end_event",
                        error=f"No end event within {_PENDING_MAX_AGE_SECONDS} s.")


def _put(doc: dict) -> None:
    """Non-blocking enqueue; a full queue drops the document (counted)."""
    global _DROPPED
    q = _queue()
    if q is None:
        return
    try:
        q.put_nowait(doc)
    except queue.Full:
        _DROPPED += 1
        _warn_once("full", "Prompt archive queue full (%d); dropping prompts.",
                   settings.elastic_prompts_queue_max)


def _response_fields(response: Any) -> dict:
    """Reply text, reasoning, finish reason and token usage of a finished call."""
    from app.core.token_usage_tap import _extract_usage

    cap = max(10_000, int(settings.elastic_prompts_max_text_chars))
    texts, reasoning, finish = [], [], None
    for gens in response.generations or []:
        for gen in gens:
            message = getattr(gen, "message", None)
            texts.append(_content_text(getattr(message, "content", None)
                                       if message is not None else getattr(gen, "text", "")))
            extra = getattr(message, "additional_kwargs", None) or {}
            if isinstance(extra.get("reasoning"), str):
                reasoning.append(extra["reasoning"])
            meta = getattr(message, "response_metadata", None) or {}
            finish = finish or meta.get("finish_reason") or (gen.generation_info or {}).get("finish_reason")
    text = "\n".join(texts)
    usage = _extract_usage(response)
    out = {"response": text[:cap], "response_chars": len(text),
           "reasoning": "\n".join(reasoning)[:cap] or None,
           "reasoning_chars": sum(len(r) for r in reasoning),
           "finish_reason": finish,
           "input_tokens": usage.prompt_tokens, "output_tokens": usage.completion_tokens,
           "total_tokens": usage.total_tokens, "cached_tokens": usage.cached_tokens,
           "cost_usd": usage.reported_cost_usd}
    if out["cost_usd"] is None:
        last = response.generations[-1][-1] if response.generations else None
        raw = (getattr(getattr(last, "message", None), "response_metadata", None) or {}).get("openrouter_usage")
        if isinstance(raw, dict) and raw.get("cost") is not None:
            out["cost_usd"] = float(raw["cost"])
    if len(text) > cap or len(out["reasoning"] or "") >= cap:
        out["response_truncated"] = True
    return out


def _document(rows: list[tuple[str, str]], *, run_id: Any, parent_run_id: Any,
              metadata: dict, kwargs: dict, purpose: str) -> dict:
    """One archive document. Text is kept whole up to the configured cap."""
    from app.core import langfuse_tracing

    cap = max(10_000, int(settings.elastic_prompts_max_text_chars))
    truncated = False

    def _cut(text: str) -> str:
        nonlocal truncated
        if len(text) <= cap:
            return text
        truncated = True
        return text[:cap] + f"\n…[truncated by prompt archive: {len(text):,} chars total]"

    messages = [{"role": role, "content": _cut(text), "chars": len(text)} for role, text in rows]
    system_text = "\n\n".join(t for r, t in rows if r == "system")
    user_text = "\n\n".join(t for r, t in rows if r == "user")
    full_text = "\n\n".join(f"[{r.upper()}]\n{t}" for r, t in rows)

    params = kwargs.get("invocation_params") or {}
    node = metadata.get("langgraph_node")
    label = langfuse_tracing.peek_call_label(str(run_id))
    scope = langfuse_tracing.current_scope_summary()
    doc = {
        "@timestamp": datetime.now(timezone.utc).isoformat(),
        "environment": settings.elastic_prompts_environment,
        "host": _HOST,
        "service": "insightx-api",
        "run_id": str(run_id),
        "parent_run_id": str(parent_run_id) if parent_run_id else None,
        "node": node,
        "stage": kwargs.get("name") or (label or {}).get("stage"),
        "langgraph_step": metadata.get("langgraph_step"),
        "purpose": metadata.get("insightx_purpose") or purpose,
        "provider": metadata.get("insightx_provider"),
        "model": params.get("model") or params.get("model_name") or metadata.get("insightx_model"),
        "temperature": params.get("temperature"),
        "max_tokens": params.get("max_tokens") or params.get("num_predict"),
        "tools": [t.get("function", {}).get("name") or t.get("name")
                  for t in (params.get("tools") or []) if isinstance(t, dict)] or None,
        "message_count": len(rows),
        "prompt_chars": sum(len(t) for _, t in rows),
        "system_chars": len(system_text),
        "user_chars": len(user_text),
        "system_prompt": _cut(system_text) if system_text else None,
        "user_prompt": _cut(user_text) if user_text else None,
        "prompt": _cut(full_text),
        "messages": messages,
        "details": (label or {}).get("details") or None,
        "truncated": truncated,
        **scope,
    }
    if scope.get("stage_visits") and node:
        doc["stage_visit"] = scope["stage_visits"].get(node)
    doc.pop("stage_visits", None)
    parts = [node or f"llm:{doc['purpose']}"]
    if doc["stage"] and doc["stage"] != node:
        parts.append(f"› {doc['stage']}")
    if doc.get("stage_visit") and node == "sql_generator":
        parts.append(f"· attempt {doc['stage_visit']}")
    doc["call_name"] = " ".join(parts)
    return doc


def model_callbacks(*, purpose: str) -> list:
    """Callbacks llm_factory attaches to every model it builds; [] when off."""
    try:
        if _queue() is None:
            return []
        return [PromptArchiveHandler(purpose=purpose)]
    except Exception as exc:
        _warn_once("callbacks", "Prompt archive: handler not attached (%s)", exc)
        return []
