from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.modules.nl_query.executor import _execute_spark_delta
from app.modules.nl_query.executors.base import ExecutionResult, SQLExecutor


class SparkDeltaExecutor(SQLExecutor):
    """
    Delta Lakehouse (Spark Connect) executor. Thin adapter over
    executor._execute_spark_delta(), the same shape as the other engines, so
    sql_executor's get_executor(engine).execute(...) call site is identical.
    """

    async def execute(
        self,
        config:   dict[str, Any],
        sql:      str,
        # None, not a literal cap: see the note in executors/mssql.py — a
        # literal default silently disables settings.nl_query_max_result_rows.
        max_rows: int | None = None,
    ) -> ExecutionResult:
        if max_rows is None:
            max_rows = settings.nl_query_max_result_rows

        result = await _execute_spark_delta(config, sql, max_rows)
        return ExecutionResult(
            columns=result["columns"],
            rows=result["rows"],
            row_count=result["row_count"],
            exec_ms=result["exec_ms"],
        )
