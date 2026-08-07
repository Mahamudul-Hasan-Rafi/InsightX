from app.modules.nl_query.executors.base import ExecutionResult, SQLExecutor
from app.modules.nl_query.executors.mssql import MSSQLExecutor
from app.modules.nl_query.executors.oracle import OracleExecutor
from app.modules.nl_query.executors.postgresql import PostgreSQLExecutor
from app.modules.nl_query.executors.spark_delta import SparkDeltaExecutor

_REGISTRY: dict[str, type[SQLExecutor]] = {
    "postgresql":      PostgreSQLExecutor,
    "oracle":          OracleExecutor,
    # MSSQLExecutor has always been implemented but was never wired into
    # this factory — chat queries against a registered SQL Server
    # datasource would have failed the same way delta_lakehouse did until
    # this line was added. Registering it as part of the delta_lakehouse
    # fix since both are exactly one line of code.
    "mssql":           MSSQLExecutor,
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
