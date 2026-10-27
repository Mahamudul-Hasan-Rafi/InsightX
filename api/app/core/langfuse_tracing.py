"""
app/core/langfuse_tracing.py
────────────────────────────
Langfuse tracing for every LLM call InsightX makes — the prompt-quality
debugging view.

WHAT ENDS UP IN LANGFUSE
────────────────────────
One TRACE per user question (socket chat, REST /query, REST /generate, the
external API, MCP), grouped by conversation (Langfuse "session") and tagged
with datasource, schema, entry point and whether the turn is a first attempt
or a user retry. Inside it:

    chat-turn                       ← root span: question in, answer summary out
      LangGraph                     ← the compiled graph run (initial/final state)
        deterministic_gate          ← one span per pipeline stage (node)
          domain_gate               ← every model call is a GENERATION carrying
          conversational_gate         the exact system/user messages, the reply,
        intent_classifier             reasoning text (chain of thought, when the
          …                           provider returns it), model, parameters,
        table_selector                token usage, OpenRouter's billed cost,
          table_reranker              latency and time-to-first-token
          ● retrieval_context       ← diagnostics EVENTS: the context-building
        sql_generator · attempt 1     decisions (ranked candidates, re-ranker
          ● sql_context               picks, rules applied/dropped, prompt
        semantic_critic               section sizes, critic verdict …) attached
        sql_generator · attempt 2     to the stage that made them
          (critic revision)
        …

Each stage span's INPUT is a compact view of the decision-relevant state the
stage started from (question, route, retry counters, feedback it is acting
on); its OUTPUT is exactly what the stage added to the state — which is the
"context build-up" view: you can watch schema context, rules, grounding and
history being assembled before the generation that consumed them.

Model calls OUTSIDE the question pipeline (annotation generation, insight
report synthesis, datasource profile summaries, code-domain labels, …) are
traced too, through the llm_factory seam: grouped under an operation trace when
the caller opened one (`start_operation`), otherwise one trace per call.

DESIGN RULES — each one exists because the alternative breaks something
───────────────────────────────────────────────────────────────────────
1. OFF BY DEFAULT and FAIL-OPEN. `LANGFUSE_ENABLED=false` (the default) makes
   every function here a cheap no-op. When enabled, any error inside this
   module is logged once and swallowed: a tracing fault must never fail or
   slow a user's turn. Export happens on the SDK's background thread; nothing
   on the request path performs network I/O.

2. A PRIVATE OpenTelemetry TracerProvider. The Langfuse SDK is built on OTel.
   Without an explicit provider it would either (a) install itself as the
   GLOBAL provider — silently turning app/core/observability.py's deliberate
   no-op tracer into a real one — or (b) attach to our global provider, which
   would ship full prompt text to Tempo. Observability's rule is that app spans
   carry STRUCTURE only (see otel_capture_sql); prompt content belongs here and
   only here.

3. Trace attributes (session/user/tags) are propagated INSIDE each callback's
   private context with the current span cleared. Langfuse's
   propagate_attributes() also stamps the currently-active span, which in a
   request is OUR OTel span; clearing it first keeps langfuse.* attributes off
   app telemetry. LangChain runs these (sync) handler callbacks in an executor
   thread on a COPY of the caller's context, so nothing done there leaks back
   into the pipeline's own context.

4. No double recording. Inside a traced graph run the run-level handler sees
   every model call (LangGraph propagates run callbacks into nodes), so the
   factory adds NO handler there; it only adds one for calls made outside a
   graph run.

SENSITIVE DATA
──────────────
Langfuse holds prompts (schema annotations, curated business rules, sample
SQL) and — by product decision — a SAMPLE of query result rows (first
`langfuse_rows_sample_size` rows, plus row count and column names). Rows arrive
here after column governance, so confidential/PII columns stay masked exactly
as the user saw them. Connection configuration, embedding vectors and anything
named like a credential are dropped before export. Treat the Langfuse server
as holding governed HR data: restricted access, 30-day retention (enforced on
the server — see CLAUDE.md "Langfuse tracing").
"""
from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import datetime as _dt
import decimal
import logging
import random
import threading
import uuid
from collections import Counter
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────
# SDK import — optional. A missing/broken install degrades to "tracing off",
# never to an import error in the app.
# ─────────────────────────────────────────────────────────────────────────
try:
    from langfuse.langchain import CallbackHandler as _LangfuseCallbackHandler
    _IMPORT_ERROR: Optional[Exception] = None
except Exception as exc:  # pragma: no cover — only when the package is absent
    _LangfuseCallbackHandler = object  # type: ignore[assignment,misc]
    _IMPORT_ERROR = exc


# ─────────────────────────────────────────────────────────────────────────
# Client lifecycle
# ─────────────────────────────────────────────────────────────────────────

_CLIENT: Any = None
_CLIENT_LOCK = threading.Lock()
_INIT_FAILED = False          # sticky: one failed init disables tracing for the process
_WARNED: set[str] = set()     # warn-once keys, so a broken server cannot flood logs
# TEST SEAM ONLY: when set, the client exports into this OTel exporter instead
# of the Langfuse server (tests/test_langfuse_tracing.py uses an in-memory
# exporter). Never set in application code.
_SPAN_EXPORTER_OVERRIDE: Any = None


def _reset_for_tests() -> None:
    """Forget the client and warn-once state so a test can re-initialise."""
    global _CLIENT, _INIT_FAILED
    _CLIENT = None
    _INIT_FAILED = False
    _WARNED.clear()


def _warn_once(key: str, message: str, *args: Any) -> None:
    """Log a tracing problem once per process. Tracing faults are not
    actionable per request, and repeating them would bury real errors."""
    if key in _WARNED:
        return
    _WARNED.add(key)
    logger.warning(message, *args)


def is_enabled() -> bool:
    """True when tracing is switched on AND configured AND the client is up."""
    return _client() is not None


def _client() -> Any:
    """Lazily build the process-wide Langfuse client, or return None.

    Lazy (not at import) so the setting can be read after .env is loaded and
    so a process that never makes an LLM call never starts the SDK's export
    thread. Thread-safe because the first call can come from a LangChain
    executor thread.
    """
    global _CLIENT, _INIT_FAILED
    if not settings.langfuse_enabled or _INIT_FAILED:
        return None
    if _CLIENT is not None:
        return _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is not None or _INIT_FAILED:
            return _CLIENT
        try:
            if _IMPORT_ERROR is not None:
                raise RuntimeError(f"langfuse SDK not importable: {_IMPORT_ERROR!r}")
            if not (settings.langfuse_host and settings.langfuse_public_key
                    and settings.langfuse_secret_key):
                raise RuntimeError(
                    "LANGFUSE_ENABLED=true but LANGFUSE_HOST / LANGFUSE_PUBLIC_KEY / "
                    "LANGFUSE_SECRET_KEY are not all set")
            from langfuse import Langfuse
            from opentelemetry.sdk.trace import TracerProvider

            _CLIENT = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                base_url=settings.langfuse_host.rstrip("/"),
                environment=settings.langfuse_environment or None,
                release=settings.langfuse_release or None,
                timeout=settings.langfuse_timeout_seconds,
                flush_interval=settings.langfuse_flush_interval_seconds,
                # Sampling is decided per TRACE by this module (see _sampled)
                # so an unsampled turn costs nothing at all — not even the
                # callback hops. The SDK itself therefore exports everything
                # it is handed.
                sample_rate=1.0,
                # Rule 2 in the module docstring: a provider of our own, never
                # the global one.
                tracer_provider=TracerProvider(),
                # Safety net applied by the SDK to every input/output/metadata
                # it records, including generation messages. The structural
                # sanitising (row sampling, stage views) happens before data
                # reaches the SDK; this only guarantees credentials never leave.
                mask=_mask_secrets,
                **({"span_exporter": _SPAN_EXPORTER_OVERRIDE}
                   if _SPAN_EXPORTER_OVERRIDE is not None else {}),
            )
            logger.info("Langfuse tracing enabled → %s (environment=%s, sample_rate=%.2f)",
                        settings.langfuse_host, settings.langfuse_environment,
                        settings.langfuse_sample_rate)
        except Exception as exc:
            _INIT_FAILED = True
            _CLIENT = None
            _warn_once("init", "Langfuse tracing disabled for this process: %s", exc)
        return _CLIENT


def flush() -> None:
    """Push buffered observations now (scripts / tests). Never raises."""
    client = _client()
    if client is None:
        return
    try:
        client.flush()
    except Exception as exc:
        _warn_once("flush", "Langfuse flush failed: %s", exc)


async def shutdown(timeout_seconds: float = 5.0) -> None:
    """Flush and stop the export thread on app shutdown — BOUNDED.

    The SDK's shutdown flushes synchronously; against an unreachable server
    that could hold the process up for the exporter's whole retry budget.
    Running it in a thread under wait_for caps the delay; anything still
    unsent after that is dropped, which is the right trade for telemetry.
    """
    global _CLIENT
    client = _CLIENT
    if client is None:
        return
    try:
        await asyncio.wait_for(asyncio.to_thread(client.shutdown), timeout=timeout_seconds)
    except Exception as exc:
        logger.warning("Langfuse shutdown incomplete (%s); unsent traces dropped.",
                       type(exc).__name__)
    finally:
        _CLIENT = None


def _sampled() -> bool:
    rate = settings.langfuse_sample_rate
    return rate >= 1.0 or (rate > 0 and random.random() < rate)


# ─────────────────────────────────────────────────────────────────────────
# Sanitising — what is allowed to leave the process
# ─────────────────────────────────────────────────────────────────────────

# Dropped wherever they appear (any nesting depth). db_config carries target
# connection details; the vector fields are 1024 floats of noise; the rest
# are named like credentials. The key is kept with a marker so a reader can
# see a value existed and was withheld on purpose.
_DROP_KEYS = frozenset({
    "db_config", "retrieval_vectors", "q_vec_str", "embedding", "embeddings",
    "db", "password", "secret", "secret_key", "api_key", "apikey", "credentials",
    "authorization", "access_token", "refresh_token", "id_token",
    "encrypted_api_key", "openrouter_encrypted_api_key",
})
_OMITTED = "[omitted by InsightX tracing policy]"


def _mask_secrets(*, data: Any, **_: Any) -> Any:
    """SDK `mask` hook: drop credential-like keys, leave everything else.

    Deliberately shallow in what it changes — it runs on every recorded value
    including 170 KB prompts, so it must be cheap and must never rewrite
    message text.
    """
    try:
        return _strip_secret_keys(data, 0)
    except Exception:
        return data


def _strip_secret_keys(value: Any, depth: int) -> Any:
    if depth > 12:
        return value
    if isinstance(value, dict):
        return {k: (_OMITTED if str(k).lower() in _DROP_KEYS else _strip_secret_keys(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_secret_keys(v, depth + 1) for v in value]
    return value


def _rows_view(rows: list, columns: Any) -> dict[str, Any]:
    """Product decision: real result data, but a SAMPLE — not every row.

    Rows reach this point after column_governance.mask_rows, so masked cells
    are already '•••' exactly as the user saw them.
    """
    n = max(0, int(settings.langfuse_rows_sample_size))
    return {
        "row_count": len(rows),
        "columns": columns if isinstance(columns, list) else None,
        "sample_rows": [sanitize(r) for r in rows[:n]],
        "sample_note": f"first {min(n, len(rows))} of {len(rows)} rows (governance masking already applied)",
    }


def sanitize(value: Any, _depth: int = 0) -> Any:
    """Make `value` JSON-safe, bounded and policy-compliant for export.

    * strings longer than `langfuse_max_text_chars` are cut with a marker
      stating the original length (a half-shown prompt must never read as
      a complete one);
    * lists longer than `langfuse_max_list_items` keep their head plus a count;
    * a `rows` list becomes a row-count/columns/sample view (see _rows_view);
    * LangChain messages become {role, content};
    * credentials, connection config and vectors are dropped.
    """
    if _depth > 14:
        return "[max depth]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else str(value)
    if isinstance(value, str):
        limit = max(1000, int(settings.langfuse_max_text_chars))
        if len(value) <= limit:
            return value
        return value[:limit] + f"\n…[truncated by tracing: {len(value):,} chars total]"
    if isinstance(value, (bytes, bytearray)):
        return f"[{len(value):,} bytes]"
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time, decimal.Decimal, uuid.UUID)):
        return str(value)
    # LangChain message objects (history, chat inputs).
    if hasattr(value, "type") and hasattr(value, "content") and hasattr(value, "additional_kwargs"):
        out = {"role": getattr(value, "type", "message"), "content": sanitize(value.content, _depth + 1)}
        extra = {k: v for k, v in (value.additional_kwargs or {}).items()
                 if k in ("route", "relation", "intent", "sql", "failed", "has_result",
                          "narrative_summary", "corrected_by_user", "reasoning")}
        if extra:
            out["metadata"] = sanitize(extra, _depth + 1)
        return out
    if hasattr(value, "model_dump"):
        try:
            return sanitize(value.model_dump(), _depth + 1)
        except Exception:
            return f"[{type(value).__name__}]"
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return sanitize(dataclasses.asdict(value), _depth + 1)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if key.lower() in _DROP_KEYS:
                out[key] = _OMITTED
            elif key == "rows" and isinstance(v, list):
                out[key] = _rows_view(v, value.get("columns"))
            else:
                out[key] = sanitize(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        cap = max(10, int(settings.langfuse_max_list_items))
        head = [sanitize(v, _depth + 1) for v in items[:cap]]
        if len(items) > cap:
            head.append(f"…[{len(items) - cap:,} more items truncated by tracing]")
        return head
    text = repr(value)
    return text if len(text) <= 300 else text[:300] + "…"


# The decision-relevant slice of pipeline state shown as a stage's INPUT.
# A stage span does not repeat the whole state (it would duplicate ~200 KB of
# schema text into every one of ~20 spans); it shows what the stage acted on.
# What the stage CONTRIBUTED is its output, recorded in full.
_STAGE_INPUT_KEYS = (
    "question", "effective_question", "followup_resolved", "route", "relation",
    "intent", "result_operation", "selected_tables", "generated_sql", "row_count",
    "retry_count", "exec_retry_count", "critic_retry_count", "critic_verify_count",
    "result_judge_retry_count", "requirements_retry_count", "retrieval_retry_count",
    "empty_join_retry_count", "sparse_retry_count",
    "syntax_error", "execution_error", "execution_error_kind", "critic_feedback",
    "critic_issues", "result_judge_feedback", "requirements_feedback",
    "empty_result_hint", "sql_prompt_layout", "export_format",
)


def stage_input_view(state: Any) -> Any:
    if not isinstance(state, dict):
        return sanitize(state)
    view = {k: state[k] for k in _STAGE_INPUT_KEYS if k in state and state[k] not in ("", None, [], {})}
    view["_state_keys_present"] = len(state)
    return sanitize(view)


def _looks_like_pipeline_state(value: Any) -> bool:
    return isinstance(value, dict) and "datasource_id" in value and "question" in value


# ─────────────────────────────────────────────────────────────────────────
# Scope — which trace the current code is contributing to
# ─────────────────────────────────────────────────────────────────────────

@dataclasses.dataclass
class _Scope:
    kind: str                       # "turn" | "operation"
    root: Any                       # Langfuse span — the trace root
    attributes: dict[str, Any]      # propagated to every observation
    handler: Any = None             # run-level handler (turn scopes)
    stage_stack: list = dataclasses.field(default_factory=list)
    node_obs: dict = dataclasses.field(default_factory=dict)
    node_visits: Counter = dataclasses.field(default_factory=Counter)

    def current_parent(self) -> Any:
        return self.stage_stack[-1] if self.stage_stack else self.root

    def node_parent(self, node: Optional[str]) -> Any:
        if node and node in self.node_obs:
            return self.node_obs[node]
        return self.current_parent()


_SCOPE: contextvars.ContextVar[Optional[_Scope]] = contextvars.ContextVar(
    "insightx_langfuse_scope", default=None)

# A label for the NEXT model call made in this context — e.g. the gate stage
# ("domain_gate") inside deterministic_gate, or the prompt composition of an
# SQL attempt. LangChain runs the handler on a copy of the caller's context, so
# a value set just before `llm.ainvoke(...)` / `llm.astream(...)` is visible to
# the handler without changing the call's signature (tests fake `ainvoke` with
# a one-argument signature, and the provider request must not change).
#
# ONE-SHOT, PER CALL: the first consumer to see a label CLAIMS it for that
# call's LangChain run_id (`consumed_by`); every consumer of the SAME run (the
# Langfuse handler and the Elasticsearch prompt archive both read it) accepts
# it, any later run ignores it. A label left set in a context can therefore
# never mislabel a later, unrelated call — and two handlers running
# concurrently for one call both see it.
_CALL_LABEL: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "insightx_langfuse_call_label", default=None)


def peek_call_label(run_id: str) -> Optional[dict]:
    """The label for this model call (run), claiming it on first sight."""
    label = _CALL_LABEL.get()
    if label is None:
        return None
    owner = label.setdefault("consumed_by", run_id)   # atomic under the GIL
    return label if owner == run_id else None


def current_scope_summary() -> dict[str, Any]:
    """Trace identity of the active scope, for correlating other sinks
    (app/core/prompt_archive.py) with the Langfuse trace. {} when none."""
    scope = _SCOPE.get()
    if scope is None:
        return {}
    attrs = scope.attributes or {}
    return {"trace_id": getattr(scope.root, "trace_id", None),
            "session_id": attrs.get("session_id"), "user_id": attrs.get("user_id"),
            "trace_name": attrs.get("trace_name"), "tags": attrs.get("tags") or None,
            "stage_visits": dict(scope.node_visits)}


def label_next_call(stage: str, **details: Any) -> None:
    """Name the next model call made in this context. Cheap when tracing is
    off (one context-variable write); never raises."""
    try:
        _CALL_LABEL.set({"stage": stage, "details": details})
    except Exception:
        pass


@contextmanager
def call_label(stage: str, **details: Any) -> Iterator[None]:
    """Block form of label_next_call, restoring the previous label after."""
    token = _CALL_LABEL.set({"stage": stage, "details": details})
    try:
        yield
    finally:
        try:
            _CALL_LABEL.reset(token)
        except Exception:
            _CALL_LABEL.set(None)


@contextmanager
def _isolated_attributes(attributes: dict[str, Any]) -> Iterator[None]:
    """Rule 3: clear the current span, then propagate trace attributes.

    Everything created inside carries session/user/tags/trace name, and no
    attribute is written onto an app (non-Langfuse) span.
    """
    from langfuse import propagate_attributes
    from opentelemetry import context as otel_context, trace as otel_trace

    token = otel_context.attach(otel_trace.set_span_in_context(otel_trace.INVALID_SPAN))
    try:
        with propagate_attributes(**{k: v for k, v in attributes.items() if v}):
            yield
    finally:
        try:
            otel_context.detach(token)
        except Exception:
            pass


def _trace_attributes(*, name: str, user_id: Any, session_id: Any,
                      tags: list[str]) -> dict[str, Any]:
    """Trace-level attributes. Langfuse limits ids to US-ASCII ≤ 200 chars."""
    def _id(v: Any) -> Optional[str]:
        if v in (None, ""):
            return None
        s = str(v).encode("ascii", "replace").decode("ascii")
        return s[:200]
    clean_tags = sorted({t[:200] for t in tags if t})
    return {"trace_name": name, "user_id": _id(user_id), "session_id": _id(session_id),
            "tags": clean_tags}


# ─────────────────────────────────────────────────────────────────────────
# The LangChain callback handler
# ─────────────────────────────────────────────────────────────────────────

# sql_generator is re-entered by several retry loops; the feedback present in
# state when it starts says WHY. Checked in priority order.
_SQL_ATTEMPT_REASONS = (
    ("critic_feedback", "critic revision"),
    ("result_judge_feedback", "result-judge revision"),
    ("requirements_feedback", "requirements revision"),
    ("execution_error", "execution-error repair"),
    ("syntax_error", "syntax repair"),
    ("empty_result_hint", "empty-result retry"),
)


def _attempt_reason(node: str, visit: int, state: Any) -> Optional[str]:
    if visit <= 1:
        return "first attempt" if node == "sql_generator" else None
    if node == "sql_generator" and isinstance(state, dict):
        for key, label in _SQL_ATTEMPT_REASONS:
            if state.get(key):
                return label
    return "repeat visit"


class InsightXCallbackHandler(_LangfuseCallbackHandler):  # type: ignore[misc,valid-type]
    """Langfuse's LangChain handler, specialised for this pipeline.

    Adds, over the stock handler:
      * stage-aware generation names: "sql_generator · attempt 2 (critic
        revision)", "deterministic_gate › domain_gate", …;
      * compact stage INPUT views + sanitised OUTPUTS (rows sampled, secrets
        and vectors dropped);
      * OpenRouter's billed cost and the cache/reasoning token details;
      * a registry of stage spans so diagnostics events attach to the stage
        that emitted them;
      * explicit parenting of runs that have no LangChain parent under the
        InsightX scope (turn root / current stage) instead of the ambient
        OTel context.

    Every override delegates to the stock implementation; any failure in the
    added logic falls through to stock behaviour, and LangChain itself
    catches anything a callback raises (raise_error is False).
    """

    def __init__(self, *, scope: Optional[_Scope], attributes: dict[str, Any]) -> None:
        super().__init__(public_key=settings.langfuse_public_key)
        self._ix_scope = scope
        self._ix_attributes = attributes
        self._ix_parents: dict[Any, Any] = {}       # run_id -> parent_run_id
        self._ix_node_runs: dict[Any, tuple[str, int, Any]] = {}  # run_id -> (node, visit, state)

    # ── calls that never end ─────────────────────────────────────────────
    def close_open_runs(self, reason: str) -> int:
        """End every observation this handler opened but never closed.

        A model call cancelled by a caller's deadline (asyncio.timeout /
        wait_for around ainvoke) gets no on_llm_end/on_llm_error from
        LangChain, so its generation stays open — and an open OTel span is
        never exported. Measured 2026-10-27: a result-judge timeout was
        invisible in Langfuse. Closing it here, marked WARNING with the
        reason, makes the timeout and its exact prompt visible. Never raises.
        """
        closed = 0
        for run_id, observation in list(getattr(self, "_runs", {}).items()):
            try:
                with _isolated_attributes(self._ix_attributes):
                    observation.update(level="WARNING", status_message=reason)
                    observation.end()
                closed += 1
            except Exception:
                pass
            self._runs.pop(run_id, None)
        return closed

    def __del__(self) -> None:
        # Factory-created handlers (operations, standalone calls) are dropped
        # with their model right after a cancelled call. Run-level turn
        # handlers are closed explicitly by TraceHandle.finish first.
        try:
            self.close_open_runs("No end event: the call was cancelled or timed out "
                                 "before the model returned.")
        except Exception:
            pass

    # ── parenting ────────────────────────────────────────────────────────
    def _get_parent_observation(self, parent_run_id):  # type: ignore[override]
        if parent_run_id and parent_run_id in self._runs:
            return self._runs[parent_run_id]
        scope = self._ix_scope
        if scope is not None:
            try:
                return scope.current_parent()
            except Exception:
                pass
        return self._langfuse_client

    def _enclosing_node(self, run_id: Any) -> Optional[tuple[str, int, Any]]:
        seen = 0
        while run_id is not None and seen < 50:
            if run_id in self._ix_node_runs:
                return self._ix_node_runs[run_id]
            run_id = self._ix_parents.get(run_id)
            seen += 1
        return None

    # ── chains (graph, stages, edge functions) ───────────────────────────
    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None,
                       tags=None, metadata=None, **kwargs):
        self._ix_parents[run_id] = parent_run_id
        node = (metadata or {}).get("langgraph_node")
        name = kwargs.get("name")
        is_stage = bool(node) and name == node
        shown_inputs = inputs
        try:
            if is_stage:
                scope = self._ix_scope
                visit = 1
                if scope is not None:
                    scope.node_visits[node] += 1
                    visit = scope.node_visits[node]
                self._ix_node_runs[run_id] = (node, visit, inputs)
                reason = _attempt_reason(node, visit, inputs)
                if node == "sql_generator":
                    kwargs["name"] = f"{node} · attempt {visit} ({reason})"
                elif visit > 1:
                    kwargs["name"] = f"{node} · visit {visit}"
                shown_inputs = stage_input_view(inputs)
            elif parent_run_id is not None and _looks_like_pipeline_state(inputs):
                # Edge/routing functions also receive the whole state.
                shown_inputs = stage_input_view(inputs)
            else:
                shown_inputs = sanitize(inputs)
        except Exception:
            shown_inputs = inputs
        with _isolated_attributes(self._ix_attributes):
            super().on_chain_start(serialized, shown_inputs, run_id=run_id,
                                   parent_run_id=parent_run_id, tags=tags,
                                   metadata=metadata, **kwargs)
        if is_stage and self._ix_scope is not None and run_id in self._runs:
            self._ix_scope.node_obs[node] = self._runs[run_id]

    def on_chain_end(self, outputs, *, run_id, parent_run_id=None, **kwargs):
        try:
            outputs = sanitize(outputs)
            if "inputs" in kwargs:
                kwargs["inputs"] = None  # never re-send the full state on end
        except Exception:
            pass
        with _isolated_attributes(self._ix_attributes):
            super().on_chain_end(outputs, run_id=run_id, parent_run_id=parent_run_id, **kwargs)

    def on_chain_error(self, error, *, run_id, parent_run_id=None, **kwargs):
        with _isolated_attributes(self._ix_attributes):
            super().on_chain_error(error, run_id=run_id, parent_run_id=parent_run_id, **kwargs)

    # ── model calls ──────────────────────────────────────────────────────
    def _name_and_metadata(self, run_id, parent_run_id, metadata, kwargs) -> dict:
        self._ix_parents[run_id] = parent_run_id
        meta = dict(metadata or {})
        try:
            enclosing = self._enclosing_node(parent_run_id)
            node = enclosing[0] if enclosing else meta.get("langgraph_node")
            stage = kwargs.get("name")            # LangChain run_name, if the caller set one
            label = peek_call_label(str(run_id))
            if label is not None:
                stage = stage or label["stage"]
                for key, value in (label.get("details") or {}).items():
                    meta[f"insightx_{key}"] = sanitize(value)
            purpose = meta.get("insightx_purpose")
            parts = [node or (f"llm:{purpose}" if purpose else "llm")]
            if stage and stage != node:
                parts.append(f"› {stage}")
            if enclosing and enclosing[0] == "sql_generator":
                parts.append(f"· attempt {enclosing[1]}")
            kwargs["name"] = " ".join(parts)
            if enclosing:
                meta["insightx_stage_visit"] = enclosing[1]
                reason = _attempt_reason(enclosing[0], enclosing[1], enclosing[2])
                if reason:
                    meta["insightx_attempt_reason"] = reason
        except Exception:
            pass
        return meta

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None,
                            tags=None, metadata=None, **kwargs):
        metadata = self._name_and_metadata(run_id, parent_run_id, metadata, kwargs)
        with _isolated_attributes(self._ix_attributes):
            super().on_chat_model_start(serialized, messages, run_id=run_id,
                                        parent_run_id=parent_run_id, tags=tags,
                                        metadata=metadata, **kwargs)

    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None,
                     tags=None, metadata=None, **kwargs):
        metadata = self._name_and_metadata(run_id, parent_run_id, metadata, kwargs)
        with _isolated_attributes(self._ix_attributes):
            super().on_llm_start(serialized, prompts, run_id=run_id,
                                 parent_run_id=parent_run_id, tags=tags,
                                 metadata=metadata, **kwargs)

    def on_llm_end(self, response, *, run_id, parent_run_id=None, **kwargs):
        # Add what the stock handler does not know about BEFORE it ends the
        # generation: OpenRouter's own billed cost (preferred over any price
        # table, exactly as token_usage_tap does), cached prompt tokens,
        # reasoning tokens and the finish reason.
        try:
            generation = self._runs.get(run_id)
            if generation is not None:
                from app.core.token_usage_tap import _extract_usage
                usage = _extract_usage(response)
                extra: dict[str, Any] = {}
                last = response.generations[-1][-1] if response.generations else None
                message = getattr(last, "message", None)
                umd = getattr(message, "usage_metadata", None) or {}
                details = umd.get("output_token_details") if isinstance(umd, dict) else None
                if isinstance(details, dict) and details.get("reasoning") is not None:
                    extra["reasoning_tokens"] = details.get("reasoning")
                if usage.cached_tokens is not None:
                    extra["cached_prompt_tokens"] = usage.cached_tokens
                rmeta = getattr(message, "response_metadata", None) or {}
                gen_info = getattr(last, "generation_info", None) or {}
                finish = rmeta.get("finish_reason") or gen_info.get("finish_reason")
                if finish:
                    extra["finish_reason"] = finish
                reasoning = (getattr(message, "additional_kwargs", None) or {}).get("reasoning")
                if isinstance(reasoning, str):
                    extra["reasoning_chars"] = len(reasoning)
                update: dict[str, Any] = {}
                cost = usage.reported_cost_usd
                if cost is None:
                    # Streamed call: llm_factory keeps the final chunk's
                    # OpenRouter usage (with its billed cost) here.
                    raw = rmeta.get("openrouter_usage") if isinstance(rmeta, dict) else None
                    if isinstance(raw, dict) and raw.get("cost") is not None:
                        cost = raw.get("cost")
                if cost is not None:
                    update["cost_details"] = {"total": float(cost)}
                # Token counts from the app's own extractor (the same one the
                # cost dashboard uses). The stock handler overwrites these
                # with its richer breakdown when ITS parser finds usage; when
                # it finds none (seen on structured-output streams) these stay.
                counts = {k: v for k, v in (("input", usage.prompt_tokens),
                                            ("output", usage.completion_tokens),
                                            ("total", usage.total_tokens)) if v is not None}
                if counts:
                    update["usage_details"] = counts
                if extra:
                    update["metadata"] = extra
                if update:
                    generation.update(**update)
        except Exception:
            pass
        with _isolated_attributes(self._ix_attributes):
            super().on_llm_end(response, run_id=run_id, parent_run_id=parent_run_id, **kwargs)

    def on_llm_error(self, error, *, run_id, parent_run_id=None, **kwargs):
        with _isolated_attributes(self._ix_attributes):
            super().on_llm_error(error, run_id=run_id, parent_run_id=parent_run_id, **kwargs)

    # ── tools (export ReAct agent) ───────────────────────────────────────
    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None,
                      tags=None, metadata=None, **kwargs):
        self._ix_parents[run_id] = parent_run_id
        with _isolated_attributes(self._ix_attributes):
            super().on_tool_start(serialized, input_str, run_id=run_id,
                                  parent_run_id=parent_run_id, tags=tags,
                                  metadata=metadata, **kwargs)

    def on_tool_end(self, output, *, run_id, parent_run_id=None, **kwargs):
        try:
            output = sanitize(output)
        except Exception:
            pass
        with _isolated_attributes(self._ix_attributes):
            super().on_tool_end(output, run_id=run_id, parent_run_id=parent_run_id, **kwargs)


# ─────────────────────────────────────────────────────────────────────────
# Public handles
# ─────────────────────────────────────────────────────────────────────────

class TraceHandle:
    """What callers hold for one trace. The no-op instance makes every
    method safe to call unconditionally, so call sites need no `if enabled`."""

    trace_id: Optional[str] = None

    def __init__(self, scope: Optional[_Scope] = None,
                 token: Optional[contextvars.Token] = None) -> None:
        self._scope = scope
        self._token = token
        self._finished = False
        self._pending_output: Any = None
        if scope is not None:
            self.trace_id = getattr(scope.root, "trace_id", None)

    def set_output(self, output: Any) -> None:
        """Record the trace's output now; written when the trace finishes."""
        self._pending_output = output

    @property
    def active(self) -> bool:
        return self._scope is not None

    def apply(self, config: Any) -> Any:
        """Return `config` with the run-level handler appended (turn scopes)."""
        scope = self._scope
        if scope is None or scope.handler is None:
            return config
        try:
            merged = dict(config or {})
            callbacks = list(merged.get("callbacks") or [])
            callbacks.append(scope.handler)
            merged["callbacks"] = callbacks
            meta = dict(merged.get("metadata") or {})
            meta["langfuse_trace_id"] = self.trace_id
            merged["metadata"] = meta
            return merged
        except Exception as exc:
            _warn_once("apply", "Langfuse: could not attach handler (%s)", exc)
            return config

    def finish(self, *, output: Any = None, error: Optional[BaseException] = None,
               level: Optional[str] = None) -> None:
        """End the trace root. Idempotent; never raises."""
        if self._finished or self._scope is None:
            return
        self._finished = True
        scope = self._scope
        if output is None:
            output = self._pending_output
        # Calls still open when the turn ends were cancelled (a stage
        # deadline such as the result judge's) — close them first so they are
        # exported, visibly marked, under this trace.
        if scope.handler is not None:
            try:
                scope.handler.close_open_runs(
                    "No end event: the call was cancelled or timed out before the "
                    "model returned (the turn continued without it).")
            except Exception:
                pass
        try:
            with _isolated_attributes(scope.attributes):
                update: dict[str, Any] = {}
                if output is not None:
                    update["output"] = sanitize(output)
                if error is not None:
                    update["level"] = level or "ERROR"
                    update["status_message"] = f"{type(error).__name__}: {str(error)[:500]}"
                elif level:
                    update["level"] = level
                if update:
                    scope.root.update(**update)
                scope.root.end()
        except Exception as exc:
            _warn_once("finish", "Langfuse: could not close trace (%s)", exc)
        finally:
            if self._token is not None:
                try:
                    _SCOPE.reset(self._token)
                except Exception:
                    # Reset from a different context (e.g. an async generator
                    # closed by the GC). Clearing is the safe fallback.
                    _SCOPE.set(None)


NOOP = TraceHandle()


def _start_scope(*, kind: str, name: str, user_id: Any, session_id: Any,
                 tags: list[str], input: Any, metadata: dict[str, Any],
                 with_handler: bool) -> TraceHandle:
    client = _client()
    if client is None or not _sampled():
        return NOOP
    attributes = _trace_attributes(name=name, user_id=user_id, session_id=session_id, tags=tags)
    with _isolated_attributes(attributes):
        root = client.start_observation(
            name=name, as_type="span",
            trace_context={"trace_id": client.create_trace_id()},
            input=sanitize(input), metadata=sanitize(metadata))
    scope = _Scope(kind=kind, root=root, attributes=attributes)
    if with_handler:
        scope.handler = InsightXCallbackHandler(scope=scope, attributes=attributes)
    token = _SCOPE.set(scope)
    return TraceHandle(scope, token)


def start_turn(*, name: str, entry: str, question: str, tenant_id: Any = None,
               user_id: Any = None, session_id: Any = None, datasource_id: Any = None,
               datasource_name: Any = None, schema_name: Any = None,
               user_retry: bool = False, diagnostic_id: Any = None,
               extra: Optional[dict[str, Any]] = None) -> TraceHandle:
    """Open the trace for ONE question run through the LangGraph pipeline.

    Call `handle.apply(run_config)` before invoking the graph and
    `handle.finish(output=…/error=…)` on every exit path.
    """
    try:
        tags = ["insightx", f"entry:{entry}",
                f"datasource:{datasource_name or datasource_id or 'unknown'}",
                f"schema:{schema_name or 'unknown'}",
                "attempt:user-retry" if user_retry else "attempt:first"]
        metadata = {"entry": entry, "tenant_id": tenant_id, "datasource_id": datasource_id,
                    "datasource_name": datasource_name, "schema_name": schema_name,
                    "diagnostic_id": diagnostic_id, **(extra or {})}
        return _start_scope(kind="turn", name=name, user_id=user_id, session_id=session_id,
                            tags=tags, input={"question": question}, metadata=metadata,
                            with_handler=True)
    except Exception as exc:
        _warn_once("start_turn", "Langfuse: turn trace not started (%s)", exc)
        return NOOP


def start_operation(name: str, *, user_id: Any = None, session_id: Any = None,
                    tags: tuple[str, ...] = (), input: Any = None,
                    metadata: Optional[dict[str, Any]] = None) -> TraceHandle:
    """Open a trace for work that is NOT a graph run (annotation generation,
    report synthesis, /generate preview…). Model calls made while it is the
    active scope are recorded as its children via the llm_factory seam."""
    try:
        return _start_scope(kind="operation", name=name, user_id=user_id,
                            session_id=session_id,
                            tags=["insightx", f"operation:{name}", *tags],
                            input=input, metadata=metadata or {}, with_handler=False)
    except Exception as exc:
        _warn_once("start_operation", "Langfuse: operation trace not started (%s)", exc)
        return NOOP


@contextmanager
def trace_operation(name: str, **kwargs: Any) -> Iterator[TraceHandle]:
    """Context-manager form of start_operation for plain (non-generator) code."""
    handle = start_operation(name, **kwargs)
    try:
        yield handle
    except BaseException as exc:
        handle.finish(error=exc)
        raise
    else:
        handle.finish()


@contextmanager
def trace_stage(name: str, *, input: Any = None) -> Iterator[Callable[[Any], None]]:
    """A child span of the current operation (e.g. one /generate stage).

    Yields a setter for the stage's output. Model calls and diagnostics events
    inside the block attach to this stage. A no-op outside an operation.
    """
    scope = _SCOPE.get()
    span = None
    if scope is not None:
        try:
            with _isolated_attributes(scope.attributes):
                span = scope.current_parent().start_observation(
                    name=name, as_type="span", input=stage_input_view(input) if input is not None else None)
            scope.stage_stack.append(span)
        except Exception as exc:
            _warn_once("stage", "Langfuse: stage span failed (%s)", exc)
            span = None
    outputs: list[Any] = []
    try:
        yield outputs.append
    finally:
        if span is not None:
            try:
                scope.stage_stack.remove(span)
                with _isolated_attributes(scope.attributes):
                    if outputs:
                        span.update(output=sanitize(outputs[-1]))
                    span.end()
            except Exception:
                pass


def model_callbacks(*, purpose: str) -> list:
    """Callbacks the llm_factory attaches to a model it builds.

    * inside a turn (graph run): none — the run-level handler records the
      call with its full stage context (rule 4, no double recording);
    * inside an operation: a handler parented under the operation's current
      stage;
    * otherwise: a handler that records the call as its own trace.
    """
    try:
        client = _client()
        if client is None:
            return []
        scope = _SCOPE.get()
        if scope is not None and scope.kind == "turn":
            return []
        if scope is not None:
            return [InsightXCallbackHandler(scope=scope, attributes=scope.attributes)]
        if not _sampled():
            return []
        attributes = _trace_attributes(name=f"llm:{purpose}", user_id=None, session_id=None,
                                       tags=["insightx", "standalone", f"purpose:{purpose}"])
        return [InsightXCallbackHandler(scope=None, attributes=attributes)]
    except Exception as exc:
        _warn_once("model_callbacks", "Langfuse: model handler not attached (%s)", exc)
        return []


# Diagnostics events that duplicate what the trace already shows natively
# (stage spans, generation input/output) are not forwarded.
_EVENT_SKIP = frozenset({
    "node_start", "node_end", "model_request", "model_response",
    "model_resolution_start", "model_resolution_end",
})
_EVENT_LEVEL = {"node_error": "ERROR", "model_error": "ERROR", "classification_error": "ERROR",
                "model_retry": "WARNING", "node_cancelled": "WARNING",
                "classification_cancelled": "WARNING", "gate_cancelled": "WARNING"}


def record_event(event: str, data: dict[str, Any], node: Optional[str] = None) -> None:
    """Attach a diagnostics event (intent/diagnostics.emit) to the active
    trace, under the stage that emitted it. No-op without an active scope."""
    if event in _EVENT_SKIP:
        return
    scope = _SCOPE.get()
    if scope is None:
        return
    try:
        payload = dict(data)
        if event == "sql_context":
            # The assembled prompt is the generation's own input already.
            payload.pop("prompt", None)
        parent = scope.node_parent(node)
        with _isolated_attributes(scope.attributes):
            kwargs: dict[str, Any] = {"name": event, "input": sanitize(payload),
                                      "metadata": {"node": node} if node else None}
            if event in _EVENT_LEVEL:
                kwargs["level"] = _EVENT_LEVEL[event]
            parent.create_event(**kwargs)
    except Exception as exc:
        _warn_once("event", "Langfuse: diagnostics event not recorded (%s)", exc)


_TURN_SUMMARY_KEYS = (
    "route", "relation", "intent", "effective_question", "selected_tables",
    "generated_sql", "row_count", "columns", "rows", "narrative", "error_message",
    "error_kind", "critic_verdict", "critic_issues", "result_judge_verdict",
    "requirements_verdict", "review_caveats", "data_quality_caveats",
    "retry_count", "exec_retry_count", "critic_retry_count", "result_judge_retry_count",
    "export_format", "clarification_question", "conversational_message",
)


def turn_summary(final: Any) -> Any:
    """The trace root's OUTPUT: what the user got, plus the verdicts and retry
    counters that explain how — not the whole final state (each stage span
    already holds its own contribution)."""
    if not isinstance(final, dict):
        return sanitize(final)
    out = {k: final[k] for k in _TURN_SUMMARY_KEYS if k in final and final[k] not in ("", None, [], {})}
    viz = final.get("visualization")
    if isinstance(viz, dict):
        out["visualization_type"] = viz.get("vizType")
    return sanitize(out)


def current_trace_id() -> Optional[str]:
    scope = _SCOPE.get()
    return getattr(scope.root, "trace_id", None) if scope is not None else None
