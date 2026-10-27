"""Langfuse tracing (app/core/langfuse_tracing.py) — offline contract tests.

The end-to-end test drives a REAL LangGraph graph through the REAL
InsightXCallbackHandler and a REAL Langfuse client whose exporter is an
in-memory OpenTelemetry exporter, so the shape of what would reach the server
is asserted without a server: one trace per turn, stage spans, generations
carrying the exact system/user messages, session/user/tags on every
observation, sampled rows, dropped secrets, diagnostics events under their
stage, and no leakage into the process-global OTel provider.
"""
import asyncio
import json
import uuid
from typing import Any, TypedDict

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END, StateGraph
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core import langfuse_tracing as lt
from app.core.config import settings


# ─────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def exporter(monkeypatch):
    """Tracing ON, exporting into memory. A fresh public key per test because
    the Langfuse SDK keeps one client per key and ignores new arguments for an
    existing one."""
    memory = InMemorySpanExporter()
    monkeypatch.setattr(settings, "langfuse_enabled", True)
    monkeypatch.setattr(settings, "langfuse_host", "http://127.0.0.1:9")   # never contacted
    monkeypatch.setattr(settings, "langfuse_public_key", f"pk-lf-test-{uuid.uuid4()}")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-lf-test")
    monkeypatch.setattr(settings, "langfuse_sample_rate", 1.0)
    monkeypatch.setattr(settings, "langfuse_rows_sample_size", 5)
    monkeypatch.setattr(lt, "_SPAN_EXPORTER_OVERRIDE", memory)
    lt._reset_for_tests()
    token = lt._SCOPE.set(None)        # each test starts outside any trace
    yield memory
    lt._SCOPE.reset(token)
    lt._reset_for_tests()


def _spans(memory):
    lt.flush()
    return list(memory.get_finished_spans())


def _attr_json(span, key):
    raw = span.attributes.get(key)
    return json.loads(raw) if isinstance(raw, str) else raw


# ─────────────────────────────────────────────────────────────────────────
# End to end: a graph turn
# ─────────────────────────────────────────────────────────────────────────

class _State(TypedDict, total=False):
    question: str
    datasource_id: str
    retry_count: int
    generated_sql: str
    rows: list
    columns: list
    db_config: dict


async def _sql_generator(state: _State) -> dict[str, Any]:
    llm = FakeListChatModel(responses=["SELECT COUNT(*) FROM emp"])
    lt.label_next_call("sql_generation", prompt_composition={"schema": 120, "rules": 40})
    lt.record_event("sql_context", {"selected_tables": ["EMP"], "prompt": "dup"}, node="sql_generator")
    reply = await llm.ainvoke([SystemMessage(content="SYSTEM CONTRACT: read-only SQL"),
                               HumanMessage(content="### Question\nhow many employees?")])
    return {"generated_sql": reply.content,
            "rows": [[i] for i in range(20)], "columns": ["N"],
            "db_config": {"password": "hunter2", "host": "db"}}


def _graph():
    builder = StateGraph(_State)
    builder.add_node("sql_generator", _sql_generator)
    builder.set_entry_point("sql_generator")
    builder.add_edge("sql_generator", END)
    return builder.compile()


def test_turn_trace_shape(exporter):
    async def run():
        handle = lt.start_turn(name="chat-turn", entry="chat", question="how many employees?",
                               user_id="era", session_id="conv-1", datasource_id="ds-1",
                               datasource_name="HR", schema_name="ORBHRM")
        assert handle.active
        config = handle.apply({"configurable": {}})
        result = await _graph().ainvoke({"question": "how many employees?", "datasource_id": "ds-1"},
                                        config=config)
        handle.finish(output=lt.turn_summary(result))
        return handle.trace_id

    trace_id = asyncio.run(run())
    spans = _spans(exporter)
    by_name = {s.name: s for s in spans}

    # One trace for the whole turn.
    assert {format(s.context.trace_id, "032x") for s in spans} == {trace_id}
    root = by_name["chat-turn"]
    assert root.attributes.get("langfuse.internal.as_root") is True

    # The stage span is named with its attempt, and its INPUT is the compact
    # stage view rather than the full state.
    stage = by_name["sql_generator · attempt 1 (first attempt)"]
    stage_input = _attr_json(stage, "langfuse.observation.input")
    assert stage_input["question"] == "how many employees?"
    assert "_state_keys_present" in stage_input

    # The stage OUTPUT samples rows and drops connection config.
    stage_output = _attr_json(stage, "langfuse.observation.output")
    assert stage_output["rows"]["row_count"] == 20
    assert len(stage_output["rows"]["sample_rows"]) == 5
    assert stage_output["db_config"] == lt._OMITTED
    assert "hunter2" not in json.dumps(stage_output)

    # The model call: a generation, named stage › label · attempt, carrying the
    # SYSTEM message exactly as sent, plus the prompt composition metadata.
    gens = [s for s in spans if s.attributes.get("langfuse.observation.type") == "generation"]
    assert len(gens) == 1
    gen = gens[0]
    assert gen.name == "sql_generator › sql_generation · attempt 1"
    sent = _attr_json(gen, "langfuse.observation.input")
    assert sent[0] == {"role": "system", "content": "SYSTEM CONTRACT: read-only SQL"}
    assert sent[1]["role"] == "user"
    gen_meta = _attr_json(gen, "langfuse.observation.metadata") or {}
    flat = json.dumps(gen_meta) + json.dumps({k: v for k, v in gen.attributes.items()
                                              if k.startswith("langfuse.observation.metadata")})
    assert "insightx_prompt_composition" in flat
    assert gen.parent.span_id == stage.context.span_id

    # The diagnostics event hangs under the stage that emitted it, without the
    # duplicated prompt.
    event = by_name["sql_context"]
    assert event.parent.span_id == stage.context.span_id
    assert "dup" not in json.dumps(_attr_json(event, "langfuse.observation.input"))

    # Session / user / tags on EVERY observation (Langfuse v4 aggregates per
    # observation), and the attempt tag.
    for span in spans:
        assert span.attributes.get("session.id") == "conv-1", span.name
        assert span.attributes.get("user.id") == "era", span.name
        tags = span.attributes.get("langfuse.trace.tags") or ()
        assert "entry:chat" in tags and "attempt:first" in tags, span.name

    # Root output is the answer summary.
    assert _attr_json(root, "langfuse.observation.output")["generated_sql"] == "SELECT COUNT(*) FROM emp"


def test_langfuse_never_becomes_the_global_provider(exporter):
    handle = lt.start_turn(name="t", entry="x", question="q")
    try:
        asyncio.run(_graph().ainvoke({"question": "q", "datasource_id": "d"},
                                     config=handle.apply({})))
    finally:
        handle.finish()
    provider = otel_trace.get_tracer_provider()
    # Langfuse's own provider is private; the global one is whatever the app
    # installed (here: none — the API proxy), never Langfuse's.
    assert provider is not lt._client()._resources.tracer_provider


def test_scope_is_cleared_after_finish(exporter):
    handle = lt.start_turn(name="t", entry="x", question="q")
    assert lt.current_trace_id() == handle.trace_id
    handle.finish()
    assert lt.current_trace_id() is None
    handle.finish()  # idempotent


# ─────────────────────────────────────────────────────────────────────────
# Factory seam: no double recording, operations, standalone calls
# ─────────────────────────────────────────────────────────────────────────

def test_factory_adds_no_handler_inside_a_turn(exporter):
    handle = lt.start_turn(name="t", entry="x", question="q")
    try:
        assert lt.model_callbacks(purpose="sql") == []
    finally:
        handle.finish()


def test_operation_records_model_calls_under_its_root(exporter):
    async def run():
        with lt.trace_operation("annotation-generation", input={"table": "EMP"}) as op:
            llm = FakeListChatModel(responses=['{"columns": {}}'],
                                    callbacks=lt.model_callbacks(purpose="annotation"),
                                    metadata={"insightx_purpose": "annotation"})
            reply = await llm.ainvoke([HumanMessage(content="describe EMP")])
            op.set_output({"reply": reply.content})
        return op.trace_id

    trace_id = asyncio.run(run())
    spans = _spans(exporter)
    root = next(s for s in spans if s.name == "annotation-generation")
    gen = next(s for s in spans if s.attributes.get("langfuse.observation.type") == "generation")
    assert format(gen.context.trace_id, "032x") == trace_id
    assert gen.parent.span_id == root.context.span_id
    assert gen.name == "llm:annotation"


def test_standalone_call_is_its_own_trace(exporter):
    async def run():
        llm = FakeListChatModel(responses=["ok"], callbacks=lt.model_callbacks(purpose="narrative"),
                                metadata={"insightx_purpose": "narrative"})
        await llm.ainvoke([HumanMessage(content="hi")])
    asyncio.run(run())
    gens = [s for s in _spans(exporter) if s.attributes.get("langfuse.observation.type") == "generation"]
    assert len(gens) == 1 and "standalone" in (gens[0].attributes.get("langfuse.trace.tags") or ())


# ─────────────────────────────────────────────────────────────────────────
# Fail-open and off-by-default
# ─────────────────────────────────────────────────────────────────────────

def test_disabled_is_a_noop(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_enabled", False)
    lt._reset_for_tests()
    handle = lt.start_turn(name="t", entry="x", question="q")
    assert handle is lt.NOOP and not handle.active
    assert handle.apply({"configurable": {"db": 1}}) == {"configurable": {"db": 1}}
    handle.finish(output={"x": 1})
    assert lt.model_callbacks(purpose="sql") == []
    lt.record_event("retrieval_context", {"a": 1})          # no scope → no-op


def test_misconfigured_enabled_tracing_fails_open(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_enabled", True)
    monkeypatch.setattr(settings, "langfuse_public_key", "")
    lt._reset_for_tests()
    try:
        assert lt.is_enabled() is False
        assert lt.start_turn(name="t", entry="x", question="q") is lt.NOOP
        assert lt.model_callbacks(purpose="sql") == []
    finally:
        lt._reset_for_tests()


def test_zero_sample_rate_traces_nothing(exporter, monkeypatch):
    monkeypatch.setattr(settings, "langfuse_sample_rate", 0.0)
    assert lt.start_turn(name="t", entry="x", question="q") is lt.NOOP
    assert lt.model_callbacks(purpose="sql") == []


# ─────────────────────────────────────────────────────────────────────────
# Sanitising policy
# ─────────────────────────────────────────────────────────────────────────

def test_sanitize_cuts_long_text_with_a_visible_marker(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_max_text_chars", 1000)
    out = lt.sanitize("x" * 5000)
    assert out.startswith("x" * 1000) and "5,000 chars total" in out


def test_sanitize_caps_lists_and_drops_secrets(monkeypatch):
    monkeypatch.setattr(settings, "langfuse_max_list_items", 10)
    out = lt.sanitize({"items": list(range(25)), "api_key": "k", "nested": {"password": "p"},
                       "retrieval_vectors": {"q": "0.1,0.2"}})
    assert out["items"][:10] == list(range(10)) and "15 more items" in out["items"][-1]
    assert out["api_key"] == out["nested"]["password"] == out["retrieval_vectors"] == lt._OMITTED


def test_sanitize_renders_messages_with_reasoning():
    out = lt.sanitize([AIMessage(content="SELECT 1", additional_kwargs={"reasoning": "think"})])
    assert out == [{"role": "ai", "content": "SELECT 1", "metadata": {"reasoning": "think"}}]


def test_attempt_reason_follows_the_feedback_in_state():
    assert lt._attempt_reason("sql_generator", 1, {}) == "first attempt"
    assert lt._attempt_reason("sql_generator", 2, {"critic_feedback": "x"}) == "critic revision"
    assert lt._attempt_reason("sql_generator", 2, {"syntax_error": "x"}) == "syntax repair"
    assert lt._attempt_reason("table_selector", 1, {}) is None


def test_label_is_claimed_by_one_call_and_shared_by_its_consumers():
    lt.label_next_call("first", composition={"schema": 1})
    # Two consumers of the SAME call (Langfuse + prompt archive) both see it…
    assert lt.peek_call_label("run-1")["stage"] == "first"
    assert lt.peek_call_label("run-1")["stage"] == "first"
    # …and a later call in the same context never inherits it.
    assert lt.peek_call_label("run-2") is None


# ─────────────────────────────────────────────────────────────────────────
# Reasoning text is kept on OpenRouter replies (llm_factory)
# ─────────────────────────────────────────────────────────────────────────

def test_reasoning_text_shapes():
    from app.core.llm_factory import _reasoning_text
    assert _reasoning_text({"reasoning": "a"}) == "a"
    assert _reasoning_text({"reasoning_content": "b"}) == "b"
    assert _reasoning_text({"reasoning_details": [{"text": "c"}, {"summary": "d"}]}) == "cd"
    assert _reasoning_text({"content": "x"}) == ""


def test_reasoning_survives_streaming_and_non_streaming():
    from langchain_core.messages import AIMessageChunk
    from app.core.llm_factory import _ReasoningAwareChatOpenAI

    llm = _ReasoningAwareChatOpenAI(model="m", api_key="k", base_url="http://127.0.0.1:9")
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "", "reasoning": "step 1. "}}]},
        {"choices": [{"index": 0, "delta": {"content": "SELECT 1", "reasoning": "step 2."}}]},
        # The final usage-only chunk OpenRouter sends with stream_usage: its
        # billed cost must survive (stock langchain-openai keeps tokens only).
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3,
                                  "total_tokens": 13, "cost": 0.0042}},
    ]
    merged = None
    for c in chunks:
        g = llm._convert_chunk_to_generation_chunk(c, AIMessageChunk, {})
        merged = g if merged is None else merged + g
    assert merged.message.content == "SELECT 1"
    assert merged.message.additional_kwargs["reasoning"] == "step 1. step 2."
    assert merged.message.response_metadata["openrouter_usage"]["cost"] == 0.0042
    assert "token_usage" not in merged.message.response_metadata   # existing readers unchanged

    result = llm._create_chat_result({"choices": [{"index": 0, "finish_reason": "stop",
                                                   "message": {"role": "assistant", "content": "SELECT 2",
                                                               "reasoning": "because"}}],
                                      "model": "m"})
    assert result.generations[0].message.additional_kwargs["reasoning"] == "because"


# ─────────────────────────────────────────────────────────────────────────
# Chat: the Retry button is tagged
# ─────────────────────────────────────────────────────────────────────────

def test_user_retry_detection():
    from app.modules.chat.service import _is_user_retry
    history = [HumanMessage(content="How many  employees?"), AIMessage(content="42")]
    assert _is_user_retry(history, "how many employees?") is True
    assert _is_user_retry(history, "how many divisions?") is False
    assert _is_user_retry([], "q") is False


def test_cancelled_call_in_a_turn_is_exported_as_warning(exporter):
    """A stage deadline (result judge: asyncio.timeout) cancels the model call;
    the turn continues. The generation must still be exported, marked."""

    class _SlowChat(FakeListChatModel):
        async def _agenerate(self, *args, **kwargs):
            await asyncio.sleep(10)
            return await super()._agenerate(*args, **kwargs)

    async def judge(state):
        llm = _SlowChat(responses=["never"])
        lt.label_next_call("result_judge")
        try:
            async with asyncio.timeout(0.2):
                await llm.ainvoke([SystemMessage(content="JUDGE CONTRACT"),
                                   HumanMessage(content="judge this")])
        except TimeoutError:
            pass
        return {"generated_sql": "SELECT 1"}

    builder = StateGraph(_State)
    builder.add_node("result_judge", judge)
    builder.set_entry_point("result_judge")
    builder.add_edge("result_judge", END)
    graph = builder.compile()

    handle = lt.start_turn(name="chat-turn", entry="chat", question="q", session_id="s")
    asyncio.run(graph.ainvoke({"question": "q", "datasource_id": "d"}, config=handle.apply({})))
    handle.finish(output={"ok": True})

    gens = [s for s in _spans(exporter) if s.attributes.get("langfuse.observation.type") == "generation"]
    assert len(gens) == 1
    gen = gens[0]
    assert gen.attributes.get("langfuse.observation.level") == "WARNING"
    assert "cancelled or timed out" in (gen.attributes.get("langfuse.observation.status_message") or "")
    assert _attr_json(gen, "langfuse.observation.input")[0]["content"] == "JUDGE CONTRACT"
