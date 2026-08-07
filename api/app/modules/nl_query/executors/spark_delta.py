"""
executors/spark_delta.py
─────────────────────────
Delta Lakehouse (Spark Connect) executor — Strategy implementation.

Delegates to the existing _execute_spark_delta() in executor.py to avoid
duplicating the session-cache handling, IAP-tunnel wiring, bounded daemon-
thread execution (see spark_delta_driver._run_bounded), and row
serialisation that has already been verified against the live Dataproc
cluster.
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.modules.nl_query.executor import _execute_spark_delta
from app.modules.nl_query.executors.base import ExecutionResult, SQLExecutor


class SparkDeltaExecutor(SQLExecutor):
    """Concrete executor for Delta Lakehouse (Spark Connect) datasources."""

    async def execute(
        self,
        config:   dict[str, Any],
        sql:      str,
        max_rows: int = 10_000,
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
