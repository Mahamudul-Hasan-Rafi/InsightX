"""Regression coverage for the chat pipeline's retrieval configuration."""

from __future__ import annotations

import uuid

import pytest

from app.core import langfuse_tracing
from app.modules.chat import service as chat_service
from app.modules.nl_query import hierarchical_retrieval


class _FakeSession:
    def __init__(self) -> None:
        self.pending = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def add(self, value) -> None:
        self.pending.append(value)

    async def flush(self) -> None:
        # SQLAlchemy assigns these defaults during a real flush.  The pipeline
        # needs them before it starts the graph, so the fake mirrors that part.
        for value in self.pending:
            if getattr(value, "id", None) is None:
                value.id = uuid.uuid4()


class _CacheMiss:
    def get(self, _key):
        return None


class _Graph:
    def __init__(self) -> None:
        self.state = None

    async def astream(self, state, **_kwargs):
        self.state = state
        # Give the test a yield point immediately after graph startup. Closing
        # the generator there avoids exercising unrelated persistence code.
        yield "custom", {"chunk": "started"}


@pytest.mark.asyncio
async def test_uncached_chat_turn_starts_graph_with_retrieval_snapshot(monkeypatch):
    """An uncached turn must not reference an uninitialised retrieval_options."""
    session = _FakeSession()
    graph = _Graph()

    monkeypatch.setattr(chat_service, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(chat_service, "_try_claim_conversation_turn", _async_return(True))
    monkeypatch.setattr(chat_service, "_load_recent_history", _async_return([]))
    monkeypatch.setattr(chat_service, "fetch_terms_for_prompt", _async_return([]))
    monkeypatch.setattr(chat_service, "get_context_version", _async_return(1))
    monkeypatch.setattr(chat_service, "get_result_cache", lambda: _CacheMiss())
    monkeypatch.setattr(chat_service, "get_graph", lambda: graph)
    monkeypatch.setattr(
        chat_service.langfuse_tracing,
        "start_turn",
        lambda **_kwargs: langfuse_tracing.NOOP,
    )

    from app.modules.datasources import service as datasource_service

    monkeypatch.setattr(datasource_service, "get_datasource_name", _async_return("Test source"))
    monkeypatch.setattr(
        hierarchical_retrieval,
        "effective_configuration_fingerprint",
        _async_return("retrieval-fingerprint"),
    )

    stream = chat_service.run_message_pipeline(
        conversation_id=str(uuid.uuid4()),
        question="@schema-exploration where is branch information stored?",
        datasource_id=str(uuid.uuid4()),
        schema_name="PUBLIC",
        tenant_id="tenant-1",
        user_id="user-1",
    )

    first = await anext(stream)
    second = await anext(stream)
    await stream.aclose()

    assert first[0] == "start"
    assert second == ("narrative_chunk", {"chunk": "started"})
    assert graph.state["retrieval_options"] == (
        hierarchical_retrieval.RetrievalOptions.current().state()
    )


def _async_return(value):
    async def _result(*_args, **_kwargs):
        return value

    return _result
