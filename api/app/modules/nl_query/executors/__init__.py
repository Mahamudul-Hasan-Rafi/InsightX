from app.modules.nl_query.executors.base import ExecutionResult, SQLExecutor
from app.modules.nl_query.executors.mssql import MSSQLExecutor
from app.modules.nl_query.executors.oracle import OracleExecutor
from app.modules.nl_query.executors.postgresql import PostgreSQLExecutor
from app.modules.nl_query.executors.spark_delta import SparkDeltaExecutor

# The engine keys must match `datasources.engine` values exactly — that column
# is what get_executor() is called with.
#
# MSSQL was written (executors/mssql.py, executor._execute_mssql, the
# _MssqlThreadPool in datasource_pool.py) but never registered here, so
# get_executor("mssql") raised NotImplementedError and sql_executor turned it
# into a terminal, non-retryable error. M1 accepts MSSQL datasources and both
# connection-test and schema-browse work for them, so the failure only appeared
# once someone actually asked a question — every MSSQL chat query, always.
_REGISTRY: dict[str, type[SQLExecutor]] = {
    "postgresql": PostgreSQLExecutor,
    "oracle":     OracleExecutor,
    "mssql":      MSSQLExecutor,
    "delta_lakehouse": SparkDeltaExecutor,
}


def get_executor(engine: str) -> SQLExecutor:
    """Factory — return the right SQLExecutor for the given engine name."""
    klass = _REGISTRY.get(engine)
    if klass is None:
        raise NotImplementedError(
            f"No executor registered for engine '{engine}'. "
            f"Supported: {list(_REGISTRY)}"
        )
    return klass()


__all__ = ["get_executor", "SQLExecutor", "ExecutionResult"]
