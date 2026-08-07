from __future__ import annotations
from typing import Any
from app.core.config import settings
from app.modules.nl_query.executor import _execute_mssql
from app.modules.nl_query.executors.base import ExecutionResult, SQLExecutor


class MSSQLExecutor(SQLExecutor):
    """
    Thin adapter over app.modules.nl_query.executor._execute_mssql(),
    mirroring OracleExecutor/PostgreSQLExecutor exactly (same file shape,
    same delegation pattern) so app/modules/nl_query/agent/nodes/
    sql_executor.py's get_executor(engine).execute(...) call site works
    identically for all three engines.
    """

    async def execute(
        self,
        config:   dict[str, Any],
        sql:      str,
        max_rows: int = 10_000,
    ) -> ExecutionResult:
        if max_rows is None:
            max_rows = settings.nl_query_max_result_rows

        result = await _execute_mssql(config, sql, max_rows)
        return ExecutionResult(
            columns=result["columns"],
            rows=result["rows"],
            row_count=result["row_count"],
            exec_ms=result["exec_ms"],
        )
