"""
executors/postgresql.py
────────────────────────
PostgreSQL executor — Strategy implementation.

Delegates to the existing _execute_postgres() in executor.py to avoid
duplicating the asyncpg connection code, TLS handling, and row serialisation
that has already been battle-tested.
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.modules.nl_query.executor import _execute_postgres
from app.modules.nl_query.executors.base import ExecutionResult, SQLExecutor


class PostgreSQLExecutor(SQLExecutor):
    """Concrete executor for PostgreSQL datasources."""

    async def execute(
        self,
        config:   dict[str, Any],
        sql:      str,
        # Default None, NOT 10_000. The literal default meant the guard below
        # could never fire, so settings.nl_query_max_result_rows (2000) was
        # silently ignored on every chat query — sql_executor_node calls
        # execute() without max_rows, so every result was capped at 10k, 5x the
        # configured value. Callers that genuinely want a specific cap still
        # pass one explicitly.
        max_rows: int | None = None,
    ) -> ExecutionResult:
        if max_rows is None:
            max_rows = settings.nl_query_max_result_rows

        result = await _execute_postgres(config, sql, max_rows)
        return ExecutionResult(
            columns=result["columns"],
            rows=result["rows"],
            row_count=result["row_count"],
            exec_ms=result["exec_ms"],
        )
