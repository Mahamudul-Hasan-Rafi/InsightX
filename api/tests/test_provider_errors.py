"""
tests/test_provider_errors.py
─────────────────────────────
Transient LLM-provider errors during SQL generation (2026-10-14).

Measured on ORBHRM: a retry generation died with OpenRouter's "Upstream idle
timeout exceeded", raised from the unguarded `llm.astream` loop in
sql_generator.py, and it ended the whole turn. Now a TRANSIENT error gets
exactly one non-streamed retry (the recovery path that already existed for
empty streams); anything else is re-raised at once; nothing ever loops; and
only the exception class + a data-free category are logged.

Pure: the provider is a fake model object, the schema/prompt builders are
stubbed (same pattern as tests/test_sql_generator_context_retry.py).
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.provider_errors import is_transient_provider_error, provider_error_category
from app.modules.nl_query.agent.nodes import sql_generator as node


# ── Classification ───────────────────────────────────────────────────────────
class _StatusError(Exception):
    def __init__(self, status_code, msg="provider said no"):
        super().__init__(msg)
        self.status_code = status_code


class _ResponseError(Exception):
    """httpx-style: the status lives on .response."""
    def __init__(self, status_code):
        super().__init__("bad gateway")
        self.response = SimpleNamespace(status_code=status_code)


@pytest.mark.parametrize("exc,category", [
    (Exception("Upstream idle timeout exceeded"), "idle_timeout"),
    (_StatusError(429), "http_429"),
    (_StatusError(502), "http_502"),
    (_StatusError(503), "http_503"),
    (_ResponseError(504), "http_504"),
    (ConnectionResetError("boom"), "connection_reset"),
    (Exception("Connection reset by peer"), "connection_reset"),
])
def test_transient_errors_are_recognised(exc, category):
    assert provider_error_category(exc) == category
    assert is_transient_provider_error(exc)


@pytest.mark.parametrize("exc", [
    _StatusError(400, "context length exceeded"),
    _StatusError(401, "invalid api key"),
    ValueError("our own bug"),
    Exception("model not found"),
])
def test_other_errors_are_not_transient(exc):
    assert provider_error_category(exc) == "other"
    assert not is_transient_provider_error(exc)


def test_a_wrapped_transient_error_is_found_in_the_chain():
    try:
        try:
            raise Exception("Upstream idle timeout exceeded")
        except Exception as inner:
            raise RuntimeError("langchain wrapper") from inner
    except RuntimeError as outer:
        assert is_transient_provider_error(outer)


def test_the_category_never_contains_message_text():
    secret = "prompt fragment SELECT * FROM PAYROLL api-key=sk-123"
    assert secret not in provider_error_category(Exception(secret))


# ── sql_generator: one retry, then re-raise ──────────────────────────────────
class _Model:
    """Fake chat model. `stream_error` is raised mid-stream; `retry_error` by ainvoke."""
    temperature = 0

    def __init__(self, *, stream_error=None, retry_error=None):
        self.stream_error = stream_error
        self.retry_error = retry_error
        self.stream_calls = 0
        self.retry_calls = 0

    async def astream(self, messages):
        self.stream_calls += 1
        yield SimpleNamespace(content="SELECT ID FROM S.T WHERE")   # partial output first
        if self.stream_error is not None:
            raise self.stream_error

    async def ainvoke(self, messages):
        self.retry_calls += 1
        if self.retry_error is not None:
            raise self.retry_error
        return SimpleNamespace(content="SELECT ID FROM S.T")


def _patch(monkeypatch, model):
    monkeypatch.setattr(node, "get_chat", AsyncMock(return_value=model))
    monkeypatch.setattr(node, "resolve_model_name", AsyncMock(return_value="synthetic-sql-model"))
    monkeypatch.setattr(node, "fetch_few_shot_examples", AsyncMock(return_value=""))
    monkeypatch.setattr(node, "fetch_known_mistakes", AsyncMock(return_value=""))
    monkeypatch.setattr(node.code_grounding, "grounding_for_question", AsyncMock(return_value=""))
    monkeypatch.setattr(node.context_builder, "format_conversation_history", lambda messages: "")

    async def render(**kwargs):
        return "SCHEMA", []

    monkeypatch.setattr(node.context_builder, "build_schema_context", render)
    monkeypatch.setattr(node.context_builder, "build_sql_prompt", lambda **kw: "BASE PROMPT")


def _state():
    return {"datasource_id": "11111111-1111-1111-1111-111111111111", "schema_name": "S",
            "tenant_id": "t", "question": "Show ids", "selected_tables": ["T"],
            "db_config": {"engine": "postgresql"},
            # selective context off: the recovery path does not rebuild context.
            "retrieval_options": {"selective_context": False}}


@pytest.mark.asyncio
async def test_transient_stream_error_retries_once_non_streamed(monkeypatch, caplog):
    model = _Model(stream_error=Exception("Upstream idle timeout exceeded"))
    _patch(monkeypatch, model)
    with caplog.at_level(logging.WARNING, logger=node.logger.name):
        out = await node.sql_generator_node(_state(), {"configurable": {"db": None}})
    assert out["generated_sql"] == "SELECT ID FROM S.T"     # the partial stream was discarded
    assert (model.stream_calls, model.retry_calls) == (1, 1)
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "idle_timeout" in logged and "Upstream idle timeout exceeded" not in logged


@pytest.mark.asyncio
async def test_a_failing_retry_is_re_raised_never_looped(monkeypatch):
    model = _Model(stream_error=_StatusError(503), retry_error=_StatusError(503))
    _patch(monkeypatch, model)
    with pytest.raises(_StatusError):
        await node.sql_generator_node(_state(), {"configurable": {"db": None}})
    assert (model.stream_calls, model.retry_calls) == (1, 1)


@pytest.mark.asyncio
async def test_a_non_transient_stream_error_is_re_raised_immediately(monkeypatch):
    model = _Model(stream_error=_StatusError(400, "bad request"))
    _patch(monkeypatch, model)
    with pytest.raises(_StatusError):
        await node.sql_generator_node(_state(), {"configurable": {"db": None}})
    assert model.retry_calls == 0


@pytest.mark.asyncio
async def test_generation_resets_review_caveats(monkeypatch):
    """Reviewer concerns describe one statement; a regenerated one was never reviewed."""
    model = _Model()
    _patch(monkeypatch, model)
    state = {**_state(), "review_caveats": [{"issue": "about the OLD sql"}]}
    out = await node.sql_generator_node(state, {"configurable": {"db": None}})
    assert out["review_caveats"] == []
