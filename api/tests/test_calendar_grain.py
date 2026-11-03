from types import SimpleNamespace

import pytest

from app.modules.nl_query.calendar_grain import calendar_join_probe, PREFIX


BAD = """WITH calendar AS (
 SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
), work AS (
 SELECT c.d FROM calendar c JOIN weekend w ON c.d BETWEEN w.starts AND w.ends
 WHERE w.company = '200'
), hours AS (SELECT d, 8 AS hrs FROM work)
SELECT SUM(hrs) AS scheduled_hours FROM hours"""


def test_probe_is_bounded_and_reads_only_the_existing_calendar_dependencies():
    probe = calendar_join_probe(BAD, "oracle")
    assert probe and "LEVEL <= 31" in probe and "HAVING COUNT(*) > 1" in probe
    assert "hours AS" not in probe and "company = '200'" in probe


@pytest.mark.parametrize("sql", [
    BAD.replace("SELECT c.d FROM", "SELECT DISTINCT c.d FROM"),
    BAD.replace("SELECT c.d FROM", "SELECT c.d, w.company FROM"),
    BAD.replace("LEVEL <= 365", "LEVEL <= :days"),
    BAD.replace("DATE '2023-01-01' + LEVEL - 1", "DATE '2023-01-01' + MOD(LEVEL, 7)"),
    BAD.replace("SELECT d, 8 AS hrs FROM work", "SELECT DISTINCT d, 8 AS hrs FROM work"),
    BAD.replace("SELECT SUM(hrs) AS scheduled_hours FROM hours", "SELECT SUM(amount) FROM sales"),
    "SELECT SUM(amount) FROM sales JOIN rates ON sales.day BETWEEN rates.starts AND rates.ends",
])
def test_unknown_or_intentionally_different_grains_do_not_authorize_a_probe(sql):
    assert calendar_join_probe(sql, "oracle") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicates", [0, 1])
async def test_executor_requests_bounded_regeneration_only_on_actual_duplication(monkeypatch, duplicates):
    from app.modules.nl_query.agent.nodes import sql_executor as node
    calls = []

    class Executor:
        async def execute(self, **kwargs):
            calls.append(kwargs["sql"])
            return SimpleNamespace(rows=[[duplicates if len(calls) == 1 else 2028]],
                                   columns=["total"], row_count=1, exec_ms=1)

    monkeypatch.setattr(node, "get_executor", lambda _: Executor())
    result = await node.sql_executor_node(
        {"generated_sql": BAD, "db_config": {"engine": "oracle"}, "question": "scheduled hours"},
        {"configurable": {"db": None}})
    assert len(calls) == (1 if duplicates else 2)
    if duplicates:
        assert result["execution_error"].startswith(PREFIX)
        assert result["exec_retry_count"] == 1 and result["rows"] == []
    else:
        assert result["execution_error"] == ""


def test_grain_feedback_is_not_misreported_as_a_missing_database_column():
    from app.modules.nl_query.agent.nodes.sql_generator import execution_retry_block
    feedback = execution_retry_block("", PREFIX + " repeated dates", 1, 2, "oracle")
    assert "VERIFIED CALENDAR GRAIN" in feedback and "invented" not in feedback


@pytest.mark.asyncio
async def test_proven_duplication_is_not_returned_when_the_retry_budget_is_spent(monkeypatch):
    from app.modules.nl_query.agent.nodes import sql_executor as node
    from app.modules.nl_query.agent.state import MAX_EXECUTION_RETRIES
    class Executor:
        async def execute(self, **kwargs):
            return SimpleNamespace(rows=[[1]], exec_ms=1)
    monkeypatch.setattr(node, "get_executor", lambda _: Executor())
    result = await node.sql_executor_node(
        {"generated_sql": BAD, "db_config": {"engine": "oracle"}, "question": "working hours",
         "exec_retry_count": MAX_EXECUTION_RETRIES - 1}, {"configurable": {"db": None}})
    assert result["error_message"] and result["rows"] == []


@pytest.mark.asyncio
async def test_probe_failure_keeps_the_existing_query_execution_path(monkeypatch):
    from app.modules.nl_query.agent.nodes import sql_executor as node
    calls = []
    class Executor:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError("optional proof unavailable")
            return SimpleNamespace(columns=["hours"], rows=[[2028]], row_count=1, exec_ms=1)
    monkeypatch.setattr(node, "get_executor", lambda _: Executor())
    result = await node.sql_executor_node(
        {"generated_sql": BAD, "db_config": {"engine": "oracle"}, "question": "working hours"},
        {"configurable": {"db": None}})
    assert len(calls) == 2 and result["execution_error"] == ""
