"""Correlated, bounded JSONL diagnostics for intent routing and its context.

Files live under api/logs by default and rotate per process. Only explicitly
selected state fields are recorded; database configuration and result rows are
never copied. Logging failures must not change the outcome of a user's turn.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from functools import wraps
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
from threading import RLock
import traceback
from typing import Any
import uuid

from app.core.config import settings

logger = logging.getLogger(__name__)
_CONTEXT: ContextVar[dict | None] = ContextVar("intent_diagnostic_context", default=None)
_LOCK = RLock()
_FILE_LOGGER = logging.getLogger("insightx.intent_diagnostics")
_FILE_LOGGER.propagate = False
_FILE_LOGGER.setLevel(logging.INFO)
_HANDLER_KEY = None
_WRITE_FAILURE_REPORTED = False
_API_DIR = Path(__file__).resolve().parents[4]
_SECRET_FIELDS = {"api_key", "password", "secret", "credentials", "authorization", "db_config", "rows"}
_TEXT_FIELDS = {"question", "previous_question", "previous_answer", "blurb", "content", "prompt",
                "assembled_input", "assembled_history", "topic_question", "embedding_text", "enrichment",
                "subjects", "generated_sql", "sql", "narrative_summary", "intent_reason", "evidence",
                "clarification_question", "clarification_asked", "conversational_message", "conversation_context", "effective_question", "schema_context",
                "error_message", "syntax_error", "execution_error", "source_sql", "carried_context", "generated_question",
                "quote", "actionable", "advisory"}
_STATE_FIELDS = (
    "question", "effective_question", "followup_resolved", "intent", "intent_reason", "route", "relation", "intent_contract",
    "intent_source", "intent_notes", "intent_escalations", "intent_prompt_version",
    "clarification_reason", "conversational_message", "result_operation", "export_format", "export_only", "viz_only",
    "selected_tables", "retry_count", "exec_retry_count", "error_message",
    "generated_sql", "sql_model", "syntax_error", "execution_error", "critic_verdict",
    "critic_review_gate", "result_judge_review_gate",
)


def diagnostic_path() -> Path:
    directory = Path(settings.intent_diagnostics_dir)
    if not directory.is_absolute():
        directory = _API_DIR / directory
    return directory / f"intent-diagnostics-{os.getpid()}.jsonl"


@contextmanager
def diagnostic_scope(**ids):
    context = dict(_CONTEXT.get() or {})
    context.update({k: str(v) for k, v in ids.items() if v is not None and v != ""})
    context.setdefault("diagnostic_id", str(uuid.uuid4()))
    token = _CONTEXT.set(context)
    try:
        yield context
    finally:
        _CONTEXT.reset(token)


def _bounded(value: Any, depth: int = 0, sensitive: bool = False) -> Any:
    if depth > 10:
        return {"omitted": "maximum_depth"}
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        limit = max(1, settings.intent_diagnostics_max_text_chars)
        capture = settings.intent_diagnostics_capture_text or not sensitive
        if not capture or len(value) > limit:
            record = {"original_chars": len(value), "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest()}
            if capture:
                record.update(text=value[:limit], truncated=True)
            else:
                record["text_omitted"] = True
            return record
        return value
    if hasattr(value, "model_dump"):
        return _bounded(value.model_dump(), depth + 1, sensitive)
    if is_dataclass(value) and not isinstance(value, type):
        return _bounded(asdict(value), depth + 1, sensitive)
    if isinstance(value, dict):
        return {str(k): "[omitted]" if str(k).lower() in _SECRET_FIELDS else _bounded(v, depth + 1, sensitive or str(k) in _TEXT_FIELDS)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        items = [_bounded(v, depth + 1, sensitive) for v in value[:100]]
        return items if len(value) <= 100 else {"items": items, "original_count": len(value), "truncated": True}
    return {"type": type(value).__name__}


def _file_logger():
    global _HANDLER_KEY
    path = diagnostic_path()
    key = (str(path), settings.intent_diagnostics_max_bytes, settings.intent_diagnostics_backups)
    with _LOCK:
        if key != _HANDLER_KEY:
            path.parent.mkdir(parents=True, exist_ok=True)
            for handler in list(_FILE_LOGGER.handlers):
                _FILE_LOGGER.removeHandler(handler)
                handler.close()
            handler = RotatingFileHandler(path, maxBytes=max(1, key[1]), backupCount=max(1, key[2]), encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(message)s"))
            _FILE_LOGGER.addHandler(handler)
            _HANDLER_KEY = key
    return _FILE_LOGGER


def emit(event: str, **data) -> None:
    global _WRITE_FAILURE_REPORTED
    # Langfuse (app/core/langfuse_tracing.py): the same context-building
    # decisions this JSONL records — ranked retrieval candidates, re-ranker
    # picks, rules applied/dropped, prompt composition, critic verdicts — are
    # attached to the active trace under the stage that emitted them. Done
    # before the JSONL switch so turning file diagnostics off does not also
    # blank the trace view. A no-op unless a sampled trace is active; never
    # raises.
    _forward_to_langfuse(event, data)
    if not settings.intent_diagnostics_enabled:
        return
    try:
        context = _CONTEXT.get() or {}
        record = {"timestamp": datetime.now(timezone.utc).isoformat(), "event": event,
                  **context, "data": _bounded(data)}
        with _LOCK:
            _file_logger().info(json.dumps(record, ensure_ascii=False, allow_nan=False))
        if event in {"classification_decision", "routing", "gate_result", "node_error", "node_cancelled",
                     "question_rewrite_candidate", "question_rewrite_decision"}:
            keys = ("route", "relation", "next_edge", "validation", "label", "source")
            if event in {"question_rewrite_candidate", "question_rewrite_decision"}:
                keys += ("attempt", "question", "generated_question", "effective_question",
                         "clarification_question", "error_type", "error_message")
            # Console logs must use the same text limits/capture policy as JSONL.
            summary = {k: record["data"][k] for k in keys if k in record["data"]}
            logger.info("Intent diagnostic | id=%s event=%s node=%s %s",
                        context.get("diagnostic_id", "-"), event, context.get("node", "-"), json.dumps(summary, ensure_ascii=False))
    except Exception as exc:
        if not _WRITE_FAILURE_REPORTED:
            logger.warning("Intent diagnostics unavailable (%s); pipeline continues.", type(exc).__name__)
            _WRITE_FAILURE_REPORTED = True


def _langfuse_call_label(stage, **details):
    from app.core import langfuse_tracing
    return langfuse_tracing.call_label(stage, **details)


def _forward_to_langfuse(event: str, data: dict) -> None:
    try:
        from app.core import langfuse_tracing
        langfuse_tracing.record_event(event, data, node=(_CONTEXT.get() or {}).get("node"))
    except Exception:
        pass


def state_view(state: dict) -> dict:
    result = {k: state[k] for k in _STATE_FIELDS if k in state}
    snapshot = state.get("generation_evidence") or {}
    if snapshot:
        result["generation_evidence"] = {"version":snapshot.get("version"),"digest":snapshot.get("digest"),
            "sql_identity":snapshot.get("sql_identity"),
            "source_hashes":{key:source.get("sha256") for key,source in snapshot.get("sources",{}).items()}}
    return result


def message_view(messages) -> list[dict]:
    allowed = {"route", "relation", "intent", "has_result", "failed", "sql", "narrative_summary", "corrected_by_user"}
    return [{"role": getattr(m, "type", type(m).__name__), "content": m.content,
             "metadata": {k: v for k, v in (getattr(m, "additional_kwargs", None) or {}).items() if k in allowed}}
            for m in messages]


def error_details(exc: BaseException) -> dict:
    message = str(exc)
    message = re.sub(r"(?i)(bearer\s+)\S+", r"\1[redacted]", message)
    message = re.sub(r"(://[^\s/:@]+:)[^\s@]+@", r"\1[redacted]@", message)
    message = re.sub(r"(?i)(\b(?:api[_-]?key|password|secret|token|authorization)\b[\"']?\s*[:=]\s*[\"']?)[^\"'\s,;]+",
                     r"\1[redacted]", message)
    return {"error_type": type(exc).__name__, "error_message": message[:2048],
            "errno": getattr(exc, "errno", None), "winerror": getattr(exc, "winerror", None),
            "http_status": getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None),
            "stack": [{"file": f.filename, "line": f.lineno, "function": f.name}
                      for f in traceback.extract_tb(exc.__traceback__)[-12:]]}


def trace_classification(fn):
    @wraps(fn)
    async def wrapped(**kwargs):
        with diagnostic_scope(tenant_id=kwargs.get("tenant_id")) as context:
            emit("classification_start", question=kwargs.get("question"),
                 history=message_view(kwargs.get("messages", ())), previous_result=kwargs.get("previous_result"),
                 glossary_terms=kwargs.get("glossary_terms", ()), export_format_hint=kwargs.get("export_format_hint", ""))
            try:
                decision = await fn(**kwargs)
            except asyncio.CancelledError:
                emit("classification_cancelled")
                raise
            except Exception as exc:
                emit("classification_error", **error_details(exc))
                raise
            decision.diagnostic_id = context["diagnostic_id"]
            emit("classification_decision", route=decision.contract.route, relation=decision.contract.relation,
                 source=decision.source, contract=decision.contract, escalations=decision.escalation_reasons,
                 notes=decision.notes, lightweight=decision.lightweight, verifier=decision.verifier,
                 clarification_reason=decision.clarification_reason, prompt_version=decision.prompt_version)
            return decision
    return wrapped


def trace_gate(fn):
    @wraps(fn)
    async def wrapped(**kwargs):
        with diagnostic_scope(tenant_id=kwargs.get("tenant_id")):
            emit("gate_context", gate=fn.__name__,
                 inputs={k: kwargs[k] for k in ("question", "previous_answer", "blurb", "conversation_context") if k in kwargs},
                 model=settings.conversational_gate_model,
                 prefer_local=settings.conversational_gate_prefer_local,
                 timeout_seconds=settings.conversational_gate_timeout_seconds)
            try:
                result = await fn(**kwargs)
            except asyncio.CancelledError:
                emit("gate_cancelled", gate=fn.__name__)
                raise
            label = result[0] if isinstance(result, tuple) else result
            emit("gate_result", gate=fn.__name__, label=label,
                 latency_ms=result[1] if isinstance(result, tuple) else None)
            return result
    return wrapped


def trace_node(name):
    def decorate(fn):
        @wraps(fn)
        async def wrapped(state, config):
            with diagnostic_scope(diagnostic_id=state.get("intent_diagnostic_id"), node=name,
                                  tenant_id=state.get("tenant_id"), conversation_id=state.get("conversation_id"),
                                  datasource_id=state.get("datasource_id"), schema_name=state.get("schema_name"),
                                  user_id=state.get("user_id")) as context:
                emit("node_start", state=state_view(state))
                if name == "deterministic_gate":
                    emit("turn_context", history=message_view(state.get("messages") or []),
                         classifier_mode=settings.intent_classifier_mode)
                try:
                    result = await fn(state, config)
                except asyncio.CancelledError:
                    emit("node_cancelled")
                    raise
                except Exception as exc:
                    emit("node_error", **error_details(exc))
                    raise
                emit("node_end", state=state_view({**state, **(result or {})}))
                if isinstance(result, dict):
                    result = {**result, "intent_diagnostic_id": context["diagnostic_id"]}
                return result
        return wrapped
    return decorate


def trace_router(fn):
    @wraps(fn)
    def wrapped(state):
        edge = fn(state)
        with diagnostic_scope(diagnostic_id=state.get("intent_diagnostic_id"),
                              tenant_id=state.get("tenant_id"), conversation_id=state.get("conversation_id")):
            emit("routing", router=fn.__name__, next_edge=edge, state=state_view(state),
                 route=state.get("route"), relation=state.get("relation"))
        return edge
    return wrapped


def _retry_after_seconds(exc: Exception) -> float | None:
    """Honour a provider's own Retry-After when it sends one."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    try:
        value = headers.get("retry-after") or headers.get("Retry-After")
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _is_transient(exc: Exception) -> bool:
    """True for provider-side failures that a retry can plausibly clear.

    Deliberately duck-typed rather than importing `openai`: this module is the
    seam for every intent-layer model call and must not bind to one SDK.

    TIMEOUTS ARE EXCLUDED ON PURPOSE. The caller owns the turn's latency budget
    via `wait_for(timeout=...)`; retrying a timeout spends a budget that was
    already exhausted and makes a slow turn slower instead of recovering it.
    """
    status = (getattr(exc, "status_code", None)
              or getattr(getattr(exc, "response", None), "status_code", None))
    if status in (408, 409, 425, 429, 500, 502, 503, 504):
        return True
    name = type(exc).__name__.lower()
    if "ratelimit" in name or "serviceunavailable" in name or "apiconnection" in name:
        return True
    return "rate-limited" in str(exc).lower() or "rate limit" in str(exc).lower()


async def invoke_model(llm, messages, *, timeout, stage, attempt=1):
    """Invoke a chat model, retrying briefly when the PROVIDER (not the model)
    fails.

    WHY THIS EXISTS. `granite-4.2-8b` returns upstream 429s under load. Without
    a retry the exception propagates and the turn silently degrades — the
    classifier falls through to the verifier, or the resolver refuses — so a
    quota problem belonging to someone else becomes a worse answer for this
    user, with nothing in the reply to indicate it. Measured on the 65-case
    benchmark: 429s alone moved `valid output` from 100% to 53.8%.

    Bounded on purpose: a user is waiting. `llm_retry_attempts` total tries
    with a short backoff, never the minutes an offline benchmark can afford.
    """
    attempts = max(1, int(getattr(settings, "llm_retry_attempts", 3)))
    backoff = float(getattr(settings, "llm_retry_backoff_seconds", 0.75))
    max_delay = float(getattr(settings, "llm_retry_max_delay_seconds", 8.0))
    for try_index in range(1, attempts + 1):
        started = asyncio.get_running_loop().time()
        emit("model_request", stage=stage, attempt=attempt, retry=try_index,
             timeout_seconds=timeout,
             model=getattr(llm, "model_name", None) or getattr(llm, "model", None),
             client=type(llm).__name__, messages=message_view(messages))
        try:
            # The label only names the call for tracing (Langfuse shows
            # "deterministic_gate › domain_gate" rather than a client class).
            # Carried by a context variable, not by a config= argument, so the
            # call and the request sent to the provider are exactly as before.
            with _langfuse_call_label(stage, attempt=attempt, retry=try_index):
                response = await asyncio.wait_for(llm.ainvoke(messages), timeout=timeout)
        except asyncio.CancelledError:
            emit("model_cancelled", stage=stage, attempt=attempt)
            raise
        except Exception as exc:
            elapsed = int((asyncio.get_running_loop().time() - started) * 1000)
            transient = _is_transient(exc)
            emit("model_error", stage=stage, attempt=attempt, retry=try_index,
                 transient=transient, **error_details(exc), latency_ms=elapsed)
            if not transient or try_index == attempts:
                raise
            delay = min(_retry_after_seconds(exc) or backoff * try_index, max_delay)
            emit("model_retry", stage=stage, attempt=attempt, retry=try_index,
                 delay_seconds=delay, reason=type(exc).__name__)
            await asyncio.sleep(delay)
            continue
        emit("model_response", stage=stage, attempt=attempt, retry=try_index,
             content=getattr(response, "content", ""),
             latency_ms=int((asyncio.get_running_loop().time() - started) * 1000))
        return response


async def resolve_model(get_chat, *, stage, **kwargs):
    started = asyncio.get_running_loop().time()
    emit("model_resolution_start", stage=stage, purpose=kwargs.get("purpose"),
         model_override=kwargs.get("model_override"), prefer_local=kwargs.get("prefer_local", False),
         reasoning_effort=kwargs.get("reasoning_effort", "low"), max_tokens=kwargs.get("num_predict"))
    try:
        llm = await get_chat(**kwargs)
    except asyncio.CancelledError:
        emit("model_resolution_cancelled", stage=stage)
        raise
    except Exception as exc:
        emit("model_resolution_error", stage=stage, **error_details(exc))
        raise
    emit("model_resolution_end", stage=stage, client=type(llm).__name__,
         model=getattr(llm, "model_name", None) or getattr(llm, "model", None),
         latency_ms=int((asyncio.get_running_loop().time() - started) * 1000))
    return llm
