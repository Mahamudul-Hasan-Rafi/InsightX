"""
api/app/modules/nl_query/service.py
────────────────────────────────────
M3 service layer — pipeline orchestration.

CHANGES IN THIS VERSION (v3):

  1.  Lazy auto-indexing.
      run_query() now checks whether the schema has any embeddings before
      proceeding.  If it doesn't (first query, or after migration), it
      triggers index_schema() automatically, then continues.  The first
      query to an unindexed schema will be slower (embedding time) but
      subsequent queries are fast.  Users no longer need to manually call
      /index before their first question — it just works.

  2.  Question pre-check (intent detection).
      Questions that are clearly NOT data queries ("tell me about this
      database", "what is this schema") are detected before reaching the LLM.
      Instead of returning confusing hallucinated SQL, the user gets a clear
      guidance message.

  3.  Clean retry logic.
      The retry prompt no longer appends "SELECT" to the prompt.  The prompt
      templates themselves no longer end with SELECT (Bug 1 fix).  The retry
      just re-sends with an error hint injected.

  4.  ANSI code stripping.
      Error messages from sqlglot contain ANSI terminal codes.  These are
      stripped before being surfaced to the user (done in sql_validator).

ADDITION in this version:
  _qualify_oracle_tables() — AST-based safety net for Oracle schema qualification.

  The PRIMARY fix is in context_builder.py: DDL now shows "CREATE TABLE EKYC.account"
  so the model generates "FROM EKYC.account" directly.  This helper function is a
  secondary defence that catches any table reference the model still produces without
  a schema prefix.

  It uses sqlglot's AST walker to reliably identify Table nodes — it does not operate
  on string literals, column names, or aliases, so it cannot produce false positives.

ADDITION in this version:
  _qualify_oracle_tables() — AST-based safety net for Oracle schema qualification.

  The PRIMARY fix is in context_builder.py: DDL now shows "CREATE TABLE EKYC.account"
  so the model generates "FROM EKYC.account" directly.  This helper function is a
  secondary defence that catches any table reference the model still produces without
  a schema prefix.

  It uses sqlglot's AST walker to reliably identify Table nodes — it does not operate
  on string literals, column names, or aliases, so it cannot produce false positives.
"""

import logging
import re
import uuid
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.nl_query import NLQueryHistory
from app.modules.datasources.service import get_datasource_runtime_config
from app.modules.nl_query import context_builder, llm_client
from app.modules.nl_query.executor import execute_sql
from app.modules.nl_query.sql_validator import validate_sql

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Question intent pre-check
# ─────────────────────────────────────────────────────────────────────────────

_NON_QUERY_PATTERNS = [
    r'\btell me about\b.*\b(database|schema|table|this)\b',
    r'\bwhat (is|are|does)\b.*\b(database|schema|this)\b',
    r'\bdescribe\b.*\b(database|schema|this)\b',
    r'\bexplain\b.*\b(database|schema|this)\b',
    r'\bgive me (an? )?(overview|summary|description)\b',
    r'\bwhat (tables|columns|data)\b.*\b(exist|available|do you have)\b',
]
_NON_QUERY_RE = [re.compile(p, re.IGNORECASE) for p in _NON_QUERY_PATTERNS]

_NON_QUERY_RESPONSE = (
    "That looks like a general question about the schema rather than a data query.  "
    "I can run SQL queries and return data from your database.  Try asking something "
    "like: 'How many accounts were opened this month?' or 'Show me the top 10 "
    "customers by balance' or 'What is the average loan amount by branch?'"
)


def _is_data_query(question: str) -> bool:
    for pattern in _NON_QUERY_RE:
        if pattern.search(question):
            return False
    return True


# ─────────────────────────────────────────────────────────────────────────────
# Oracle table qualification safety net
# ─────────────────────────────────────────────────────────────────────────────

def _qualify_oracle_tables(
    sql:          str,
    schema_name:  str,
    table_names:  list[str],
) -> str:
    """
    Safety net: add Oracle schema prefix to any known table reference that
    appears without a schema qualifier in the generated SQL.

    PRIMARY fix is in context_builder.build_schema_context:
      DDL now shows "CREATE TABLE EKYC.account" → model writes "FROM EKYC.account".
    This function catches the cases where the model still drops the prefix.

    HOW IT WORKS:
      sqlglot parses the SQL into an AST.  We walk the tree looking for Table
      nodes whose name matches one of our known selected tables and that do NOT
      already have a schema (db) qualifier.  We add the qualifier and re-render.

      AST-based approach is SAFE because:
        - It only touches actual table references (exp.Table nodes)
        - It does NOT modify string literals, column names, or aliases
        - It handles subqueries, CTEs, and JOINs correctly
        - Identifiers that already have a schema prefix are left unchanged

    Example:
      Input:  SELECT COUNT(*) FROM account
      Output: SELECT COUNT(*) FROM EKYC.account

      Input:  SELECT COUNT(*) FROM EKYC.account   (already qualified)
      Output: SELECT COUNT(*) FROM EKYC.account   (unchanged)

    Falls back silently to the original SQL if sqlglot cannot parse it.

    Args:
        sql:          The validated SQL string from the LLM.
        schema_name:  The target schema (e.g. "EKYC").
        table_names:  The list of tables selected by the context builder —
                      ONLY these are qualified.  We don't blindly qualify every
                      identifier named like a table.

    Returns:
        Schema-qualified SQL string.
    """
    if not table_names or not schema_name:
        return sql

    try:
        import sqlglot
        import sqlglot.expressions as exp

        # Build a lowercase set for case-insensitive matching.
        # Oracle table names from ALL_OBJECTS are returned in UPPERCASE;
        # the model may use any casing.
        known_tables = {t.lower() for t in table_names}

        parsed = sqlglot.parse_one(sql, dialect="oracle")
        if parsed is None:
            return sql

        added_prefix = False

        for table_node in parsed.find_all(exp.Table):
            tname = table_node.name
            if not tname:
                continue

            # Check: is this one of our known tables?
            if tname.lower() not in known_tables:
                continue

            # Check: does it already have a schema qualifier?
            # sqlglot stores the schema in the "db" argument of Table.
            if table_node.args.get("db"):
                continue

            # Add the schema qualifier.
            table_node.set("db", exp.to_identifier(schema_name, quoted=False))
            added_prefix = True

        if not added_prefix:
            return sql   # Nothing changed — fast path

        qualified = parsed.sql(dialect="oracle", pretty=True)

        if qualified and qualified.strip():
            logger.warning(
                "Oracle safety net: added '%s.' prefix to unqualified table reference(s).\n"
                "  Before: %s\n  After:  %s",
                schema_name,
                sql[:120],
                qualified[:120],
            )
            return qualified

    except Exception as e:
        logger.debug(
            "Oracle table qualification skipped (%s) — using original SQL.", e
        )

    return sql


# ─────────────────────────────────────────────────────────────────────────────
# Embedding count helper
# ─────────────────────────────────────────────────────────────────────────────

async def _count_embeddings(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> int:
    result = await db.execute(
        text("""
            SELECT COUNT(*) FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        {"ds_id": str(uuid.UUID(datasource_id)), "tid": tenant_id, "schema": schema_name},
    )
    return result.scalar() or 0


# ─────────────────────────────────────────────────────────────────────────────
# Public pipeline entry points
# ─────────────────────────────────────────────────────────────────────────────

async def run_query(
    datasource_id: str,
    schema_name:   str,
    question:      str,
    tenant_id:     str,
    user_id:       str,
    db:            AsyncSession,
) -> dict:
    """
    Full NL-to-SQL pipeline: question → SQL → execute → narrative.

    Steps:
      0.  Question pre-check (detect non-SQL questions)
      1.  Lazy auto-indexing (index schema if never indexed)
      2.  Resolve datasource credentials
      3.  Select relevant tables via pgvector
      4.  Build DDL context + join paths
      5.  Assemble LLM prompt
      6.  Generate SQL via Ollama
      7.  Validate SQL (sqlglot: DML guard + syntax)
      8.  Retry once on validation failure
      9.  Oracle safety net: qualify unqualified table references
      10. Execute SQL on target datasource
      11. Generate plain-English narrative
      12. Persist to nl_query_history
    """
    ds_uuid  = uuid.UUID(datasource_id)
    history  = NLQueryHistory(
        datasource_id=ds_uuid,
        tenant_id=tenant_id,
        user_id=user_id,
        schema_name=schema_name,
        question=question,
    )
    db.add(history)
    await db.flush()
    query_id = str(history.id)

    generated_sql: str = ""

    try:
        # Step 0: question pre-check
        if not _is_data_query(question):
            history.error_message = "non_data_query"
            await db.flush()
            return {
                "query_id":    query_id,
                "question":    question,
                "sql":         "",
                "columns":     [],
                "rows":        [],
                "row_count":   0,
                "exec_ms":     0,
                "narrative":   _NON_QUERY_RESPONSE,
                "tables_used": [],
                "model_used":  None,
            }

        # Step 1: lazy auto-indexing
        emb_count = await _count_embeddings(datasource_id, schema_name, tenant_id, db)
        if emb_count == 0:
            logger.info("Schema %s/%s unindexed — auto-indexing now.", datasource_id, schema_name)
            try:
                idx = await context_builder.index_schema(datasource_id, schema_name, tenant_id, db)
                logger.info("Auto-index: %d tables indexed.", idx.get("indexed_tables", 0))
            except Exception as idx_err:
                logger.warning("Auto-index failed (%s) — proceeding without embeddings.", idx_err)

        # Step 2: resolve datasource credentials
        config = await get_datasource_runtime_config(
            datasource_id=datasource_id,
            tenant_id=tenant_id,
            db=db,
        )
        # Inject schema_name so the Oracle executor can run:
        # ALTER SESSION SET CURRENT_SCHEMA (belt-and-suspenders alongside
        # the schema-qualified SQL that the model now generates directly).
        config["schema_name"] = schema_name

        # Step 3: select relevant tables
        selected_tables = await context_builder.select_relevant_tables(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=tenant_id,
            question=question,
            db=db,
        )
        if not selected_tables:
            raise RuntimeError(
                "No annotated tables found for this schema.  "
                "Use M2 (Data Dictionary) to add column descriptions, then retry."
            )

        # Step 4: build DDL context + join paths
        # context_builder now produces "CREATE TABLE EKYC.account" DDL,
        # so the model generates "FROM EKYC.account" in step 6.
        schema_ctx, join_paths = await context_builder.build_schema_context(
            datasource_id=datasource_id,
            schema_name=schema_name,
            tenant_id=tenant_id,
            table_names=selected_tables,
            db=db,
            engine=config.get("engine", "postgresql"),  # controls Oracle identifier quoting
        )

        # Step 5: assemble prompt
        prompt = context_builder.build_sql_prompt(
            question=question,
            schema_name=schema_name,
            schema_context=schema_ctx,
            join_paths=join_paths,
            sql_model=settings.ollama_sql_model,
            engine=config.get("engine", "postgresql"),
        )

        # Step 6: generate SQL
        logger.info("Generating SQL via model: %s", settings.ollama_sql_model)
        raw_output = await llm_client.generate_sql(prompt)
        logger.debug("Raw model output (first 300 chars): %s", raw_output[:300])

        # Step 7: validate
        validation = validate_sql(raw_output, engine=config.get("engine", "postgresql"))

        # Step 8: retry once on failure
        if not validation.is_valid:
            logger.warning("First SQL attempt failed: %s — retrying.", validation.error)
            retry_prompt = (
                prompt.rstrip()
                + f"\n\n-- PREVIOUS ATTEMPT FAILED: {validation.error}\n"
                "-- Generate a corrected SQL query:\n"
            )
            raw_output = await llm_client.generate_sql(retry_prompt)
            validation  = validate_sql(raw_output, engine=config.get("engine", "postgresql"))
            if not validation.is_valid:
                raise RuntimeError(
                    f"Generated SQL failed validation after retry: {validation.error}"
                )

        generated_sql = validation.sql
        history.generated_sql   = generated_sql
        history.tables_selected  = selected_tables
        history.model_used       = settings.ollama_sql_model

        # ── Step 9: Oracle safety net — qualify unqualified table references ──
        #
        # The primary fix (context_builder DDL now shows EKYC.account) means
        # the model should already generate "FROM EKYC.account".  This step is
        # a secondary defence that catches any tables the model still produces
        # without the schema prefix, preventing ORA-00942.
        #
        # Also logs at WARNING level so the qualified SQL appears in uvicorn
        # output alongside the Oracle SQL warning from the executor.
        # ─────────────────────────────────────────────────────────────────────
        if config.get("engine") == "oracle" and schema_name:
            generated_sql = _qualify_oracle_tables(
                generated_sql, schema_name, selected_tables
            )

        # Step 10: execute
        exec_result = await execute_sql(config=config, sql=generated_sql)
        history.executed_sql = generated_sql
        history.row_count    = exec_result["row_count"]
        history.exec_ms      = exec_result["exec_ms"]

        # Step 11: narrative
        narrative = await _generate_narrative(
            question=question,
            sql=generated_sql,
            columns=exec_result["columns"],
            rows=exec_result["rows"],
            row_count=exec_result["row_count"],
        )

        await db.flush()
        return {
            "query_id":    query_id,
            "question":    question,
            "sql":         generated_sql,
            "columns":     exec_result["columns"],
            "rows":        exec_result["rows"],
            "row_count":   exec_result["row_count"],
            "exec_ms":     exec_result["exec_ms"],
            "narrative":   narrative,
            "tables_used": selected_tables,
            "model_used":  settings.ollama_sql_model,
        }

    except Exception as exc:
        history.error_message = str(exc)
        if generated_sql:
            history.generated_sql = generated_sql
        await db.flush()
        raise


async def generate_sql_preview(
    datasource_id: str,
    schema_name:   str,
    question:      str,
    tenant_id:     str,
    user_id:       str,
    db:            AsyncSession,
) -> dict:
    """Generate SQL without executing it — for the two-step preview flow."""
    ds_uuid = uuid.UUID(datasource_id)
    history = NLQueryHistory(
        datasource_id=ds_uuid,
        tenant_id=tenant_id,
        user_id=user_id,
        schema_name=schema_name,
        question=question,
    )
    db.add(history)
    await db.flush()
    query_id = str(history.id)

    try:
        if not _is_data_query(question):
            history.error_message = "non_data_query"
            await db.flush()
            return {
                "query_id":    query_id,
                "sql":         "",
                "tables_used": [],
                "model_used":  None,
                "warning":     _NON_QUERY_RESPONSE,
            }

        if await _count_embeddings(datasource_id, schema_name, tenant_id, db) == 0:
            try:
                await context_builder.index_schema(datasource_id, schema_name, tenant_id, db)
            except Exception as e:
                logger.warning("Auto-index failed in preview: %s", e)

        config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
        config["schema_name"] = schema_name

        selected_tables = await context_builder.select_relevant_tables(
            datasource_id, schema_name, tenant_id, question, db
        )
        if not selected_tables:
            raise RuntimeError("No annotated tables found.")

        schema_ctx, join_paths = await context_builder.build_schema_context(
            datasource_id, schema_name, tenant_id, selected_tables, db,
            engine=config.get("engine", "postgresql"),
        )
        prompt = context_builder.build_sql_prompt(
            question, schema_name, schema_ctx, join_paths,
            settings.ollama_sql_model,
            engine=config.get("engine", "postgresql"),
        )

        raw_output = await llm_client.generate_sql(prompt)
        validation  = validate_sql(raw_output, engine=config.get("engine", "postgresql"))

        warning     = None
        sql_to_show = validation.sql or raw_output

        if not validation.is_valid:
            warning = f"SQL validation warning: {validation.error}"

        # Oracle safety net for preview too
        if config.get("engine") == "oracle" and schema_name and validation.is_valid:
            sql_to_show = _qualify_oracle_tables(sql_to_show, schema_name, selected_tables)

        history.generated_sql   = sql_to_show
        history.tables_selected  = selected_tables
        history.model_used       = settings.ollama_sql_model
        await db.flush()

        return {
            "query_id":    query_id,
            "sql":         sql_to_show,
            "tables_used": selected_tables,
            "model_used":  settings.ollama_sql_model,
            "warning":     warning,
        }
    except Exception as exc:
        history.error_message = str(exc)
        await db.flush()
        raise


async def execute_confirmed_sql(
    query_id:      str,
    sql:           str,
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    user_id:       str,
    db:            AsyncSession,
) -> dict:
    """Execute pre-generated (and optionally user-edited) SQL."""
    config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
    config["schema_name"] = schema_name

    validation = validate_sql(sql, engine=config.get("engine", "postgresql"))
    if not validation.is_valid:
        raise ValueError(f"SQL validation failed: {validation.error}")

    exec_sql = validation.sql
    if config.get("engine") == "oracle" and schema_name:
        selected_tables = []  # user-edited SQL: no table list available
        exec_sql = _qualify_oracle_tables(exec_sql, schema_name, selected_tables)

    exec_result = await execute_sql(config=config, sql=exec_sql)

    narrative = await _generate_narrative(
        question="",
        sql=exec_sql,
        columns=exec_result["columns"],
        rows=exec_result["rows"],
        row_count=exec_result["row_count"],
    )

    if query_id:
        try:
            hist = await db.get(NLQueryHistory, uuid.UUID(query_id))
            if hist and hist.tenant_id == tenant_id:
                hist.executed_sql = exec_sql
                hist.row_count    = exec_result["row_count"]
                hist.exec_ms      = exec_result["exec_ms"]
                await db.flush()
        except Exception as e:
            logger.warning("Could not update history record %s: %s", query_id, e)

    return {
        "query_id":  query_id,
        "sql":       exec_sql,
        "columns":   exec_result["columns"],
        "rows":      exec_result["rows"],
        "row_count": exec_result["row_count"],
        "exec_ms":   exec_result["exec_ms"],
        "narrative": narrative,
    }


async def index_schema(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
) -> dict:
    return await context_builder.index_schema(datasource_id, schema_name, tenant_id, db)


async def record_feedback(
    query_id:   str,
    is_correct: bool,
    tenant_id:  str,
    db:         AsyncSession,
) -> None:
    hist = await db.get(NLQueryHistory, uuid.UUID(query_id))
    if not hist or hist.tenant_id != tenant_id:
        raise ValueError(f"Query {query_id} not found.")
    hist.is_correct = is_correct
    await db.flush()


async def get_query_history(
    datasource_id: str,
    tenant_id:     str,
    limit:         int,
    db:            AsyncSession,
) -> list[dict]:
    from sqlalchemy import desc, select as sa_select
    result = await db.execute(
        sa_select(NLQueryHistory)
        .where(
            NLQueryHistory.datasource_id == uuid.UUID(datasource_id),
            NLQueryHistory.tenant_id     == tenant_id,
        )
        .order_by(desc(NLQueryHistory.created_at))
        .limit(limit)
    )
    return [_history_to_dict(r) for r in result.scalars().all()]


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

async def _generate_narrative(
    question:  str,
    sql:       str,
    columns:   list[str],
    rows:      list,
    row_count: int,
) -> str:
    preview = "\n".join(
        ", ".join(str(v) for v in row) for row in rows[:5]
    ) if rows else "(no rows)"

    prompt = (
        f"You are a financial data analyst.\n"
        f"Summarise the SQL query result in 2-3 concise sentences.  "
        f"Be factual and highlight the key finding.\n\n"
        f"Question: {question or '(direct SQL execution)'}\n"
        f"SQL: {sql}\n"
        f"Result ({row_count} rows, showing up to 5):\n"
        f"Columns: {', '.join(columns)}\n"
        f"{preview}\n\n"
        f"Summary:"
    )

    try:
        return await llm_client.generate_narrative(prompt)
    except Exception as e:
        logger.warning("Narrative generation failed: %s", e)
        return f"Query returned {row_count} rows."


def _history_to_dict(h: NLQueryHistory) -> dict:
    return {
        "id":              str(h.id),
        "question":        h.question,
        "generated_sql":   h.generated_sql,
        "executed_sql":    h.executed_sql,
        "tables_selected": h.tables_selected or [],
        "model_used":      h.model_used,
        "row_count":       h.row_count,
        "exec_ms":         h.exec_ms,
        "is_correct":      h.is_correct,
        "error_message":   h.error_message,
        "created_at":      h.created_at.isoformat() if h.created_at else None,
    }