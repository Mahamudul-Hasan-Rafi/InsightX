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
import re
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.core.observability import get_tracer, record_exception, safe_set_attributes
from app.modules.nl_query.agent.state import (
    MAX_EMPTY_JOIN_RETRIES,
    MAX_EXECUTION_RETRIES,
    NLQueryState,
)
from app.modules.nl_query.executors import get_executor
from app.modules.nl_query.result_shape import check_result_shape
from app.modules.nl_query.review_evidence import bind_oracle_qualified_sql
from app.modules.nl_query.sql_validator import qualify_oracle_tables
from app.modules.nl_query.column_governance import (
    load_governance,
    mask_rows,
)
from app.core.clearance import Clearance
from app.modules.nl_query.execution_errors import classify_execution_error
from app.modules.nl_query.sql_validator import (
    find_restricted_columns,
    map_output_columns,
    map_output_origins,
    qualify_oracle_tables,
)

logger = logging.getLogger(__name__)


# ── An empty JOIN result is a symptom, not an answer ──────────────────────────
#
# Measured: "which division had the most late arrivals in May 2023?" produced
# the correct composite-code join AND an invented extra condition —
# `cm."PYCOMCDE" = a."PYCOMCDE"` — between two columns that merely share a
# name. PYCODMAS carries company codes '999'/'0' while PYATNYER carries '200',
# so the join matched nothing and the user was told "No division with the most
# late arrivals in May 2023 was found": indistinguishable from an empty
# database, for a month with 563 late arrivals in it.
#
# Zero rows from a joined query is therefore worth ONE retry with the cause
# named. Bounded at one: a genuinely empty result must still be reachable, and
# a second identical answer is the signal that the data really is empty.
_JOIN_RE = re.compile(r"\bJOIN\b", re.IGNORECASE)

_EMPTY_JOIN_HINT = (
    "The previous query executed successfully but matched ZERO rows, and it "
    "contains a JOIN — the join is the most likely cause. Re-check every ON "
    "condition: keep only the columns that genuinely relate the two tables "
    "(the documented relationship, or the code/key pair described in the "
    "schema). REMOVE any extra equality between columns that merely share a "
    "name — a company, branch or tenant code that exists in both tables is "
    "often populated differently in each and silently matches nothing. If the "
    "join is not needed to answer the question, drop it."
)


def empty_join_hint(sql: str, row_count: int, retries_used: int) -> str:
    """The retry hint for an empty joined result, or "" to accept the result."""
    if row_count or retries_used >= MAX_EMPTY_JOIN_RETRIES:
        return ""
    return _EMPTY_JOIN_HINT if _JOIN_RE.search(sql or "") else ""

# Target-datasource execution had NO span of its own — the single most
# important segment of an NL-to-SQL trace was an unexplained gap in the
# waterfall, with only an `insightx.exec_ms` attribute to show for it.
# datasource_pool.py runs raw asyncpg/oracledb/pyodbc connections that
# SQLAlchemyInstrumentor cannot see, so this has to be manual.
_TRACER = get_tracer("insightx.nl_query.executor")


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
    qualified_evidence = None
    if engine == "oracle" and schema_name:
        qualified_sql = qualify_oracle_tables(sql, schema_name, selected_tables)
        if qualified_sql != sql:
            # The syntax validator bound the snapshot to its accepted SQL.
            # Preserve that evidence only for this deterministic Oracle prefix.
            qualified_evidence = bind_oracle_qualified_sql(state, qualified_sql)
        sql = qualified_sql
        # Keep generated_sql up to date with the qualified version
        state = {**state, "generated_sql": sql}  # type: ignore[assignment]

    # ── Column governance (US 111857) ────────────────────────────────────
    # Restricted columns are already withheld from the DDL the model sees
    # (context_builder), so a well-behaved generation cannot name one. This is
    # the check for everything else: a stale embedding written before the
    # column was classified, a retry that reused earlier context, or simply a
    # model that produced a column name it was never shown. Cheap — one
    # indexed read per turn — and it fails the turn loudly rather than
    # returning data that should never have left the database.
    governance = None
    db = (config or {}).get("configurable", {}).get("db")
    if db is not None:
        governance = await load_governance(
            datasource_id=state.get("datasource_id", ""),
            schema_name=schema_name,
            tenant_id=state.get("tenant_id", ""),
            db=db,
            clearance=Clearance.from_state(state),
        )
        if governance.restricted:
            try:
                refs = find_restricted_columns(
                    sql, governance.is_restricted_column, engine=engine,
                )
            except ValueError:
                # find_restricted_columns FAILS CLOSED by contract: it raises
                # ValueError when it cannot parse the SQL, precisely so an
                # unreadable statement is not waved through. Swallowing that
                # into `refs = []` inverted it — "we could not read this SQL"
                # became "this SQL references nothing restricted", which is the
                # exact failure its own docstring warns against.
                #
                # Treat an unparseable statement as a refusal instead. Terminal,
                # for the same reason the refusal below is: retrying cannot help
                # when the parser could not read the query at all.
                logger.warning(
                    "Could not parse SQL for restricted-column check — refusing "
                    "rather than assuming it is clean.",
                )
                return {
                    "error_message": (
                        "The generated query could not be verified against this "
                        "schema's column governance rules and was not run. "
                        "Please rephrase your question."
                    ),
                }
            if refs:
                msg = (
                    f"The generated query references restricted column(s): "
                    f"{', '.join(refs)}. Columns classified 'restricted' "
                    f"cannot be queried."
                )
                logger.warning("Blocked restricted-column query: %s", refs)
                # NOT an execution_error: that would send this back around the
                # sql_generator retry loop, and the model would keep producing
                # the same column because nothing in its context explains the
                # refusal. A governance refusal is terminal.
                return {
                    "error_message": msg,
                    "columns": [], "rows": [], "row_count": 0, "exec_ms": 0,
                }

    try:
        executor = get_executor(engine)
        # Span name follows the OTel db.* convention: "<operation> <target>".
        with _TRACER.start_as_current_span(f"db.query {engine}") as span:
            safe_set_attributes(span, {
                "db.system":              engine,
                "db.name":                db_config.get("database"),
                "db.sql.table_count":     len(selected_tables) or None,
                "insightx.datasource_id": state.get("datasource_id"),
                "insightx.schema_name":   schema_name,
                # Structure only — never the SQL text or any parameter value.
                # Generated SQL stays behind the otel_capture_sql flag, and
                # the collector deletes db.statement as a second defence.
            })
            try:
                result = await executor.execute(config=db_config, sql=sql)
            except Exception as exc:
                record_exception(span, exc)
                raise
            safe_set_attributes(span, {
                "insightx.row_count": result.row_count,
                "insightx.exec_ms":   result.exec_ms,
            })

        # ── Result-shape sanity check ────────────────────────────────────────
        # The query ran and the database is happy, but the SHAPE can still
        # contradict the question: two baseline failures asked for a per-group
        # breakdown and got a single global aggregate back (P06 39 rows -> 1,
        # P16 23 -> 1). Valid SQL, clean execution, confidently wrong answer.
        #
        # Routed through execution_error so it reuses the EXISTING retry cycle
        # (bounded by MAX_EXECUTION_RETRIES) rather than adding a node and an
        # edge — and so the model gets feedback grounded in a real row count
        # from a real run, not a second opinion about its own SQL.
        shape_issue = check_result_shape(
            question=state.get("question", ""),
            sql=sql,
            row_count=result.row_count,
        )
        if shape_issue:
            retries = state.get("exec_retry_count", 0)
            if retries < MAX_EXECUTION_RETRIES:
                logger.info(
                    "Result-shape check failed (attempt %d/%d): 1 row returned "
                    "for a per-group question with no GROUP BY.",
                    retries + 1, MAX_EXECUTION_RETRIES,
                )
                return {
                    "generated_sql":    sql,
                    "execution_error":  shape_issue,
                    # Not a database rejection: the query ran. "" keeps the
                    # generator's default retry block, as before.
                    "execution_error_kind": "",
                    "exec_retry_count": retries + 1,
                    "columns": [], "rows": [], "row_count": 0, "exec_ms": 0,
                }
            # Budget spent — return the result rather than failing the turn. A
            # possibly-wrong answer the user can see beats no answer at all, and
            # the shape check is a heuristic, not a proof of incorrectness.
            logger.warning(
                "Result-shape check still failing after %d retries — returning "
                "the result as-is.", MAX_EXECUTION_RETRIES,
            )

        # Redact PII values, and catch anything a `SELECT *` expanded that the
        # AST check above could not see. Done HERE so masked values flow into
        # the narrative, the visualization and any PDF export automatically.
        rows = result.rows
        if governance is not None and not governance.is_empty:
            # Bind output columns to their source tables from the AST of the
            # SQL THAT ACTUALLY RAN (post-Oracle-qualification), so the table
            # names in the bindings match the ones governance is keyed on.
            # Without this, masking falls back to bare column names across the
            # whole schema — which is what made `country.name` redact because
            # `applicant.name` was tagged.
            col_sources, query_tables, _has_star = map_output_columns(
                sql, engine=engine,
            )
            rows, _masked = mask_rows(
                result.columns, rows, governance,
                column_sources=col_sources, query_tables=query_tables,
                # Source-column origins (2026-10-18): a renamed value
                # (`SELECT ssn AS x`, a column renamed inside a CTE) is
                # masked by where it came from, not by its output name.
                column_origins=map_output_origins(sql, engine=engine),
            )

        # A JOINED query that matched nothing is usually a broken join, not an
        # empty database — see empty_join_hint().
        empty_join_retries = state.get("empty_join_retry_count", 0)
        hint = empty_join_hint(sql, result.row_count, empty_join_retries)
        if hint:
            logger.info(
                "Joined query returned 0 rows — retrying once with a join hint "
                "(attempt %d/%d).", empty_join_retries + 1, MAX_EMPTY_JOIN_RETRIES,
            )

        # A JOINED query that matched nothing is usually a broken join, not an
        # empty database — see empty_join_hint().
        empty_join_retries = state.get("empty_join_retry_count", 0)
        hint = empty_join_hint(sql, result.row_count, empty_join_retries)
        if hint:
            logger.info(
                "Joined query returned 0 rows — retrying once with a join hint "
                "(attempt %d/%d).", empty_join_retries + 1, MAX_EMPTY_JOIN_RETRIES,
            )

        return {
            "generated_sql":    sql,
            **({"generation_evidence": qualified_evidence} if qualified_evidence else {}),
            "columns":          result.columns,
            "rows":             rows,
            "row_count":        result.row_count,
            "exec_ms":          result.exec_ms,
            "execution_error":  "",   # clear any stale error from a prior retry
            "execution_error_kind": "",
            # Always written, so the hint from a previous attempt cannot
            # survive into this one and loop the retry forever.
            "empty_result_hint":      hint,
            "empty_join_retry_count": empty_join_retries + (1 if hint else 0),
        }
    except NotImplementedError as exc:
        # Not a model mistake (e.g. unsupported engine) — retrying can't fix
        # this, so fail immediately rather than burning a retry attempt.
        # Logged at warning (not error, like the sibling branch below) since
        # this is a known, expected condition rather than a surprise — but it
        # still needs a line here, or a terminal "unsupported engine" failure
        # leaves zero trace in the logs, unlike every other execution outcome.
        logger.warning("SQL execution hit an unsupported engine path: %s | sql=%.200s", exc, sql)
        kind = classify_execution_error(exc)
        return {
            "execution_error": str(exc),
            "execution_error_kind": kind,
            "error_message":   str(exc),
            # Terminal right here, so the turn's kind is set by this node too.
            "error_kind":      kind,
            "columns": [], "rows": [], "row_count": 0, "exec_ms": 0,
        }
    except Exception as exc:
        logger.error("SQL execution failed: %s | sql=%.200s", exc, sql)
        retries     = state.get("exec_retry_count", 0)
        new_retries = retries + 1
        msg         = f"Execution error: {exc}"
        # timeout / object_not_found / permission / db_error. sql_generator
        # picks its retry advice from this, so a slow query is told to get
        # faster instead of being told it invented a column.
        kind        = classify_execution_error(exc)

        update: dict[str, Any] = {
            # Kept RAW (not user-facing) — this is what sql_generator.py
            # injects into the retry prompt as prev_exec_error so the model
            # can self-correct against the real DB error. error_message below
            # is the separate, user-facing field; only that one gets cleaned up.
            "execution_error":  msg,
            "execution_error_kind": kind,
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
            # The kind of THIS (last) attempt is the turn's kind. Set here,
            # alongside error_message, rather than re-derived later from
            # execution_error — that field is only rewritten when this node
            # runs, so it can be stale when a later node ends the turn.
            update["error_kind"] = kind
        return update
