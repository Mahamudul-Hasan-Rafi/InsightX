"""The optional critic has one deadline, including provider resolution/retries."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.modules.nl_query.agent.nodes import semantic_critic as critic
from app.modules.nl_query.agent.edges import route_critic


@pytest.mark.parametrize("blocked_stage", ["factory", "review"])
def test_critic_deadline_falls_open_without_blocking_sql(monkeypatch, blocked_stage):
    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()
    llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=blocked))
    factory = AsyncMock(side_effect=blocked) if blocked_stage == "factory" else AsyncMock(return_value=llm)
    monkeypatch.setattr(critic, "get_chat", factory)
    monkeypatch.setattr(settings, "semantic_critic_enabled", True)
    monkeypatch.setattr(settings, "semantic_critic_timeout_seconds", 0.01)
    state = {"tenant_id": "test", "generated_sql": "SELECT COUNT(*) FROM employees",
             "question": "How many employees?", "relation": "new_topic"}
    async def run():
        return await asyncio.wait_for(critic.semantic_critic_node(state, {"configurable": {"db": None}}), 1)
    out = asyncio.run(run())
    assert out == {"critic_verdict": "skipped_error"}
    assert route_critic({**state, **out}) == "execute"
    # Public factory maps timeout_seconds to the provider client's timeout.
    assert factory.call_args.kwargs["timeout_seconds"] == 0.01


def test_critic_cancellation_is_not_converted_to_pass(monkeypatch):
    monkeypatch.setattr(settings, "semantic_critic_enabled", True)
    monkeypatch.setattr(critic, "get_chat", AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(critic.semantic_critic_node({"tenant_id": "test", "question": "Count employees",
            "generated_sql": "SELECT COUNT(*) FROM employees"}, {"configurable": {"db": None}}))
