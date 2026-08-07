"""
agent/nodes/sql_executor.py
────────────────────────────
Executes the validated SQL against the target datasource.

Design
──────
Uses the Strategy pattern via executors.get_executor(engine).
Each engine has its own executor class with engine-specific fixes
(Oracle schema qualification, CONCAT fix, row-limit syntax, etc.).

The Oracle safety net (add schema prefix to unqualified table refs) is applied
here BEFORE handing off to the executor — it is an AST-level transformation
that belongs at the pipeline level, not inside the engine-specific adapter.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.modules.nl_query.agent.state import MAX_EXECUTION_RETRIES, NLQueryState
from app.modules.nl_query.executors import get_executor
from app.modules.nl_query.sql_validator import qualify_oracle_tables

logger = logging.getLogger(__name__)


async def sql_executor_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — executes generated_sql and populates columns/rows/exec_ms.

    Retry behaviour
    ────────────────
    syntax_validator only catches grammar mistakes (sqlglot parsing) — a
    hallucinated-but-syntactically-valid column/table sails straight through
    and only fails here, against the REAL database. route_execution (edges.py)
    sends that failure back to sql_generator (up to MAX_EXECUTION_RETRIES)
    with the actual DB error injected into the prompt, so the model gets a
    real chance to self-correct instead of the error just being returned to
    the user as-is.

    execution_error MUST be explicitly cleared to "" on every success path —
    LangGraph merges partial state updates, so a key simply omitted from a
    later node's return leaves the PREVIOUS (stale, failed) value in place.
    Without this, a successful 2nd attempt would still look like a failure
    to route_execution, which only reads state — it doesn't know an omitted
    key means "unchanged" versus "still broken."
    """
    sql             = state.get("generated_sql", "")
    db_config       = state.get("db_config") or {}
    engine          = db_config.get("engine", "postgresql")
    schema_name     = state.get("schema_name", "")
    selected_tables = state.get("selected_tables") or []

    if not sql:
        return {
            "execution_error": "No SQL to execute.",
            "error_message":   "No SQL to execute.",
            "columns": [], "rows": [], "row_count": 0, "exec_ms": 0,
        }

    # Oracle safety net: qualify any unqualified table references
    if engine == "oracle" and schema_name:
        sql = qualify_oracle_tables(sql, schema_name, selected_tables)
        # Keep generated_sql up to date with the qualified version
        state = {**state, "generated_sql": sql}  # type: ignore[assignment]

    try:
        executor   = get_executor(engine)
        result     = await executor.execute(config=db_config, sql=sql)
        return {
            "generated_sql":    sql,
            "columns":          result.columns,
            "rows":             result.rows,
            "row_count":        result.row_count,
            "exec_ms":          result.exec_ms,
            "execution_error":  "",   # clear any stale error from a prior retry
        }
    except NotImplementedError as exc:
        # Not a model mistake (e.g. unsupported engine) — retrying can't fix
        # this, so fail immediately rather than burning a retry attempt.
        return {
            "execution_error": str(exc),
            "error_message":   str(exc),
            "columns": [], "rows": [], "row_count": 0, "exec_ms": 0,
        }
    except Exception as exc:
        logger.error("SQL execution failed: %s | sql=%.200s", exc, sql)
        retries     = state.get("exec_retry_count", 0)
        new_retries = retries + 1
        msg         = f"Execution error: {exc}"

        update: dict[str, Any] = {
            # Kept RAW (not user-facing) — this is what sql_generator.py
            # injects into the retry prompt as prev_exec_error so the model
            # can self-correct against the real DB error. error_message below
            # is the separate, user-facing field; only that one gets cleaned up.
            "execution_error":  msg,
            "exec_retry_count": new_retries,
            "columns": [], "rows": [], "row_count": 0, "exec_ms": 0,
        }
        # This is the attempt that will exhaust the retry budget (route_execution
        # will send us to END, not back to sql_generator) — set error_message
        # here so it's the terminal state, matching the same pattern already
        # used in syntax_validator_node for its own retry-exhaustion case.
        #
        # Deliberately NOT the raw exception text (ORA code, doc URL, failed
        # SQL) — that's exactly what this module's own docstring says to
        # avoid ("the model gets a real chance to self-correct instead of
        # the error just being returned to the user as-is"), but the old
        # message did precisely that. The technical detail is still fully
        # captured by the logger.error() call above for debugging.
        if new_retries >= MAX_EXECUTION_RETRIES:
            update["error_message"] = (
                "I wasn't able to get a working query for that after a few "
                "tries — the fields involved may not all live on the same "
                "table, or may be named differently than expected. Try "
                "rephrasing your question, or ask about one part of it at a time."
            )
        return update
