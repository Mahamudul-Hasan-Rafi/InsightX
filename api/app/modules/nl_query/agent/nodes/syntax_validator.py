"""
agent/nodes/syntax_validator.py
────────────────────────────────
Second validation gate — full sqlglot AST parse + syntax check, a
pre-execution column-existence check, and a table-permission check.

Behaviour
──────────
- On valid SQL with no hallucinated columns and no unauthorized table
  references: sets syntax_passed=True, updates generated_sql with the
  normalised/pretty-printed version from sqlglot.

- On invalid SQL (syntax error, unrecognised statement, OR a column
  reference that doesn't exist in the schema the model was actually shown):
  - Increments retry_count.
  - Sets syntax_passed=False and syntax_error with a clean error message.
  - The conditional edge routes BACK to sql_generator if retry_count < MAX_RETRIES,
    or to END (error) if the limit is exhausted — same retry budget covers
    both failure classes, they're just different reasons for the same "try
    again" cycle.

- On a table the caller lacks table:{name}:read for (via find_unauthorized_tables):
  sets syntax_passed=False AND error_message directly, WITHOUT incrementing
  retry_count — this is a hard, terminal stop. route_syntax checks
  error_message before the retry-count check (same pattern route_execution
  already established), so this routes straight to "failed" instead of
  wasting a retry attempt that could never succeed — a permissions problem
  isn't fixed by generating different SQL for the same question.

Why the column check lives here, not in sql_executor:
  sqlglot's syntax parser has no concept of a REAL schema — `rg."grading"` is
  grammatically valid whether or not risk_grading actually has that column.
  Catching it here (against the same column list the model was shown in the
  DDL) is a local, instant check — no live database round trip needed, unlike
  discovering the same mistake by actually running the query and waiting for
  the target datasource to reject it (see sql_executor_node's own separate
  retry loop, which exists for mistakes ONLY the real database can catch —
  e.g. permission errors — not ones catchable from the prompt context alone).

The max-retry gate lives in edges.py (route_syntax), not here, keeping this
node single-responsibility: validate and annotate, never decide routing.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.state import MAX_SYNTAX_RETRIES, NLQueryState
from app.modules.nl_query.sql_validator import find_hallucinated_columns, find_unauthorized_tables, validate_sql

logger = logging.getLogger(__name__)


async def syntax_validator_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — sqlglot syntax validation + column-existence check.

    Returns updated generated_sql (normalised) on success, or
    incremented retry_count + syntax_error on failure.
    """
    raw_sql   = state.get("generated_sql", "")
    db_config = state.get("db_config") or {}
    engine    = db_config.get("engine", "postgresql")
    retries   = state.get("retry_count", 0)

    result = validate_sql(raw_sql, engine=engine)

    if result.is_valid:
        db: AsyncSession = config["configurable"]["db"]
        known_columns = await context_builder.get_known_columns(
            datasource_id=state["datasource_id"],
            schema_name=state["schema_name"],
            tenant_id=state["tenant_id"],
            table_names=state.get("selected_tables") or [],
            db=db,
            # Same clearance sql_generator used to build the DDL. These two are
            # a matched pair: this function decides what the model was ALLOWED
            # to see, and find_hallucinated_columns flags anything outside it.
            clearance=Clearance.from_state(state),
        )
        bad_columns = find_hallucinated_columns(result.sql, known_columns, engine=engine)

        if not bad_columns:
            raw_allowed = state.get("allowed_tables")
            allowed = set(raw_allowed) if raw_allowed is not None else None
            unauthorized = find_unauthorized_tables(result.sql, allowed, engine=engine)

            if not unauthorized:
                logger.info("Syntax validation passed.")
                return {
                    "syntax_passed":  True,
                    "syntax_error":   "",
                    "generated_sql":  result.sql,   # normalised by sqlglot
                }

            # Hard, terminal stop — NOT retryable. Candidate-table filtering
            # upstream (table_selector_node) should already prevent this in
            # the normal chat/query flow; reaching here means either that
            # filter had a gap, or the model hallucinated a table name that
            # happens to be real-but-forbidden. Either way, asking the model
            # to try again for the SAME question can't fix a permissions
            # problem, so retry_count is deliberately left untouched and
            # error_message is set directly to force route_syntax to "failed".
            access_error = (
                f"Access denied: you don't have permission to query: "
                f"{', '.join(unauthorized)}. Contact your administrator to request access."
            )
            logger.warning(
                "Blocked unauthorized table reference: %s | sql=%.120s",
                access_error, result.sql[:120],
            )
            return {
                "syntax_passed": False,
                "syntax_error":  access_error,
                "error_message": access_error,
                # Cleared rather than left as the rejected SQL: (a) don't echo
                # a forbidden-table query back to the caller, and (b) run_query()
                # (nl_query/service.py) only raises its RuntimeError when
                # error_message is set AND generated_sql is empty — leaving the
                # rejected SQL here would silently swallow this error for the
                # REST /query caller (chat surfaces it fine either way, since it
                # reads error_message off every node directly).
                "generated_sql": "",
            }

        error_msg = (
            f"These columns don't exist in the schema: {', '.join(bad_columns)}. "
            f"Double-check the DDL above — do not invent column names."
        )
        logger.warning(
            "Hallucinated column(s) detected (attempt %d): %s | sql=%.120s",
            retries + 1, error_msg, result.sql[:120],
        )
    else:
        error_msg = result.error or "Unknown syntax error."
        logger.warning(
            "Syntax validation failed (attempt %d): %s | sql=%.120s",
            retries + 1, error_msg, raw_sql[:120],
        )

    new_retries = retries + 1
    update: dict[str, Any] = {
        "syntax_passed": False,
        "syntax_error":  error_msg,
        "retry_count":   new_retries,
    }

    # This is the attempt that will exhaust the retry budget (route_syntax
    # will send us to END, not back to sql_generator) — set error_message
    # here so it's the terminal state, since no downstream node will run to
    # set it otherwise. Without this, a retry-exhausted failure silently
    # falls through as if the pipeline had succeeded (empty narrative, no
    # error surfaced to the caller).
    #
    # Deliberately a clean, non-technical message — error_msg (sqlglot parse
    # errors, "these columns don't exist" text) is useful for the retry
    # prompt/logs (see syntax_error above and the logger.warning calls), but
    # showing raw parser output as the user-facing chat bubble isn't
    # actionable for someone who isn't reading SQL/sqlglot internals.
    if new_retries >= MAX_SYNTAX_RETRIES:
        update["error_message"] = (
            "I wasn't able to build a valid query for that after a few "
            "tries — the fields involved may not all live on the same "
            "table, or may be named differently than expected. Try "
            "rephrasing your question, or ask about one part of it at a time."
        )

    return update
