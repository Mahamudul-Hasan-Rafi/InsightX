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
from langchain_core.messages import HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.state import (
    MAX_SPARSE_RETRIES,
    MAX_SYNTAX_RETRIES,
    NLQueryState,
)
from app.modules.nl_query.column_quality import (
    find_sparse_filters,
    load_sparse_columns,
    retry_message as sparse_retry_message,
)
from app.modules.nl_query.sql_validator import find_hallucinated_columns, find_unauthorized_tables, validate_sql
from app.modules.nl_query.code_filter_guard import lookup_filter_issues, missing_lookup_tables
from app.modules.nl_query.intent.context_policy import sql_history_for

logger = logging.getLogger(__name__)


async def _sparse_filters(
    state: NLQueryState, sql: str, engine: str, db,
) -> list[tuple[str, str]]:
    """Flagged columns this query filters or groups on. Never raises."""
    if db is None:
        return []
    flagged = await load_sparse_columns(
        datasource_id=state.get("datasource_id", ""),
        schema_name=state.get("schema_name", ""),
        tenant_id=state.get("tenant_id", ""),
        table_names=state.get("selected_tables") or [],
        db=db,
    )
    return find_sparse_filters(sql, flagged, engine=engine)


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

        # ── Restricted columns: checked FIRST, and terminal (2026-11-02) ──
        # A restricted column is left out of the DDL the model sees, so the
        # column-existence check below would call it a column the model
        # INVENTED and send the question back for regeneration. The model then
        # wrote around it — measured: `... WHERE 1 = 0`, "0 employees" for a
        # blood-group question. Product decision: when generated SQL names a
        # restricted column the caller is not cleared for, stop and say so,
        # naming the data in plain words ("blood group"). No regeneration.
        # error_message makes route_syntax end the turn without a retry.
        from app.modules.nl_query.column_governance import check_restricted_reference
        refusal = await check_restricted_reference(
            result.sql, engine=engine,
            datasource_id=state["datasource_id"], schema_name=state["schema_name"],
            tenant_id=state["tenant_id"], db=db, clearance=Clearance.from_state(state),
        )
        if refusal:
            return {
                "syntax_passed": False,
                "syntax_error": refusal,
                "error_message": refusal,
                "error_kind": "permission",
                "columns": [], "rows": [], "row_count": 0,
            }

        from app.modules.nl_query.hierarchical_retrieval import any_generation_retry, generation_context_mode
        context_options = {}
        mode = generation_context_mode(state)
        if mode:
            context_options["context_mode"] = mode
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
            # MUST match the decision sql_generator made: the same question
            # (effective_question, else the raw message) and the same retry
            # predicate, any_generation_retry(state) — which also counts
            # execution / critic / empty-result retries, not only syntax
            # retries (retry_count). If one prunes and the other does not, a
            # column the model was legitimately shown gets reported as a
            # hallucination.
            question=((state.get("effective_question") or state["question"])
                      if not any_generation_retry(state) else None),
            **context_options,
        )
        bad_columns = find_hallucinated_columns(result.sql, known_columns, engine=engine)

        if not bad_columns:
            raw_allowed = state.get("allowed_tables")
            allowed = set(raw_allowed) if raw_allowed is not None else None
            # schema_name lets the check recognise <schema>.DUAL as Oracle's dummy
            # table (2026-10-18; see find_unauthorized_tables).
            unauthorized = find_unauthorized_tables(result.sql, allowed, engine=engine,
                                                    schema_name=state.get("schema_name"))

            if not unauthorized:
                # A guessed status/leave code can parse and execute perfectly
                # while producing a false zero. Enforce documented lookup
                # resolution before execution, within the existing retry cap.
                code_issues = await lookup_filter_issues(
                    # A model-added code in effective_question/assistant SQL
                    # is not a user-supplied literal. Only the original request
                    # and scoped HUMAN turns can authorize direct code filters.
                    sql=result.sql, question="\n".join([state["question"], *[
                        str(m.content) for m in sql_history_for(state.get("messages") or [], state.get("relation", "new_topic"))
                        if isinstance(m, HumanMessage)]]),
                    datasource_id=state["datasource_id"], tenant_id=state["tenant_id"],
                    schema_name=state["schema_name"], known_columns=known_columns, engine=engine, db=db,
                )
                if code_issues:
                    from app.modules.nl_query.intent.diagnostics import emit
                    emit("lookup_filter_rejected", issues=code_issues, retry_count=retries,
                         question=state.get("effective_question") or state["question"])
                    lookup_tables = []
                    repaired_selection = list(state.get("selected_tables") or [])
                    if retries + 1 < MAX_SYNTAX_RETRIES:
                        lookup_tables = await missing_lookup_tables(
                            code_issues, datasource_id=state["datasource_id"], tenant_id=state["tenant_id"],
                            schema_name=state["schema_name"], selected_tables=state.get("selected_tables") or [],
                            allowed_tables=state.get("allowed_tables"), db=db)
                        if lookup_tables:
                            # A necessary documented lookup takes priority over
                            # speculative hub DDL that this SQL does not use.
                            for hub in reversed(state.get("join_context_tables") or []):
                                if hub in repaired_selection and not find_unauthorized_tables(
                                        result.sql, set(repaired_selection) - {hub}, engine=engine):
                                    repaired_selection.remove(hub)
                        lookup_tables = lookup_tables[:max(0, context_builder.MAX_TABLES_IN_CONTEXT + 2
                                                           - len(repaired_selection))]
                    if lookup_tables:
                        emit("lookup_context_repaired", added_tables=lookup_tables, retry_count=retries)
                    return {"syntax_passed": False, "syntax_error": "\n".join(code_issues),
                            "retry_count": retries + 1,
                            **({"selected_tables": [*repaired_selection, *lookup_tables],
                                "join_context_tables": [t for t in state.get("join_context_tables") or []
                                                        if t in repaired_selection]}
                               if lookup_tables else {}),
                            **({"error_message": "Could not reliably resolve the requested code values.",
                                "generated_sql": ""} if retries + 1 >= MAX_SYNTAX_RETRIES else {})}
                # Last check before execution: is this query FILTERING on a
                # column that is almost always NULL? See column_quality — the
                # measured case answered "0 employees" for a question whose
                # true answer was 18, because it filtered a joining date that
                # is populated on 8.6% of attendance rows. The DDL says so in
                # the column's own description and the model did it anyway,
                # three runs out of three, so this cannot be left to the
                # prompt.
                sparse_issues = await _sparse_filters(state, result.sql, engine, db)
                sparse_retries = state.get("sparse_retry_count", 0)
                if sparse_issues and sparse_retries < MAX_SPARSE_RETRIES:
                    logger.warning(
                        "Query filters on sparsely-populated column(s) %s — "
                        "regenerating once.", [c for c, _ in sparse_issues],
                    )
                    return {
                        "syntax_passed":      False,
                        "syntax_error":       sparse_retry_message(sparse_issues),
                        # Shares the syntax retry budget (the generator only
                        # injects syntax_error when retry_count > 0) but has
                        # its own counter, so this can fire at most once and
                        # a genuinely unavoidable column still gets through.
                        "retry_count":        retries + 1,
                        "sparse_retry_count": sparse_retries + 1,
                    }
                if sparse_issues:
                    logger.warning(
                        "Query still filters on sparsely-populated column(s) %s "
                        "after a regeneration — letting it run.",
                        [c for c, _ in sparse_issues],
                    )

                logger.info("Syntax validation passed.")
                # Generation froze the raw model answer. Bind that same evidence
                # to the SQL this validator will actually send to reviewers and
                # execution; stale/tampered snapshots cannot be rebound.
                from app.modules.nl_query.review_evidence import bind_validated_sql
                validated_evidence = bind_validated_sql(state, result.sql)
                return {
                    "syntax_passed":  True,
                    "syntax_error":   "",
                    "generated_sql":  result.sql,   # normalised by sqlglot
                    **({"generation_evidence": validated_evidence} if validated_evidence else {}),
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
