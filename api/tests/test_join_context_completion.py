"""Bounded schema completion must preserve permissions and primary selection."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.modules.nl_query.agent.nodes.table_selector import _missing_join_hubs


@pytest.mark.parametrize("allowed,expected", [
    (None, ["MASTER", "LOOKUP"]), ({"MASTER"}, ["MASTER"]), (set(), []),
])
def test_hub_context_is_bounded_and_permission_scoped(allowed, expected):
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: ["MASTER", "LOOKUP", "EXCESS"])) ))
    selected = [f"FACT{i}" for i in range(12)]
    out = asyncio.run(_missing_join_hubs(selected, "test", "tenant", "S", allowed, db))
    assert out == expected
    assert selected == [f"FACT{i}" for i in range(12)]
    if allowed == set():
        db.execute.assert_not_awaited()


def test_completion_never_grows_beyond_fourteen_tables():
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: ["MASTER"])) ))
    out = asyncio.run(_missing_join_hubs([f"FACT{i}" for i in range(14)], "test", "tenant", "S", None, db))
    assert not out
