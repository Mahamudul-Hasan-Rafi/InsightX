"""
agent/nodes/sql_generator.py
─────────────────────────────
Generates a SQL SELECT statement from the assembled schema context.

Pipeline within this node
──────────────────────────
1. Fetch few-shot examples (past correct queries for this datasource/schema).
2. Build CREATE TABLE DDL context from selected tables + annotations.
3. Discover join paths (direct FK relations + Apache AGE multi-hop).
4. Assemble the final LLM prompt (model-specific format: sqlcoder / codellama
   / llama3.1 / generic fallback).
5. Call ChatOllama (sqlcoder:7b by default) — temperature 0 for determinism.
6. Return raw LLM output; syntax/safety validation happen in downstream nodes.

Retry behaviour
───────────────
Two independent retry cycles can send control back here, and both get their
previous error injected into the prompt so the model can self-correct:
  - syntax_validator (retry_count / syntax_error) — grammar mistakes, or a
    hallucinated column/table caught by the pre-execution existence check.
  - sql_executor (exec_retry_count / execution_error) — SQL that parsed fine
    but the REAL database rejected (e.g. a column that doesn't actually
    exist despite being syntactically valid to reference).
Both can theoretically be non-zero across a single request's lifetime, but
in practice only one is ever "active" at a time — syntax_error is cleared
back to "" the moment syntax_validator succeeds, so a later execution retry
never re-injects a stale syntax complaint alongside the fresh DB one.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_chat, resolve_model_name
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.state import (
    MAX_EXECUTION_RETRIES,
    MAX_SYNTAX_RETRIES,
    NLQueryState,
)
from app.modules.nl_query.knowledge_base.few_shot import fetch_few_shot_examples
from app.modules.nl_query.knowledge_base.known_mistakes import fetch_known_mistakes

logger = logging.getLogger(__name__)


async def sql_generator_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    db: AsyncSession = config["configurable"]["db"]

    datasource_id  = state["datasource_id"]
    schema_name    = state["schema_name"]
    tenant_id      = state["tenant_id"]
    question       = state["question"]
    selected_tables = state.get("selected_tables") or []
    db_config       = state.get("db_config") or {}
    engine          = db_config.get("engine", "postgresql")
    retry_count      = state.get("retry_count", 0)
    prev_error       = state.get("syntax_error", "")
    exec_retry_count = state.get("exec_retry_count", 0)
    prev_exec_error  = state.get("execution_error", "")

    if not selected_tables:
        return {
            "generated_sql": "",
            "error_message": "No tables selected — cannot generate SQL.",
        }
    few_shot = await fetch_few_shot_examples(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        question=question,
        db=db,
    )
    known_mistakes = await fetch_known_mistakes(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        selected_tables=selected_tables,
        db=db,
    )
    schema_ctx, join_paths = await context_builder.build_schema_context(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        table_names=selected_tables,
        db=db,
        engine=engine,
    )
    conversation_history = context_builder.format_conversation_history(
        state.get("messages") or []
    )

    # Resolve the effective SQL model name for THIS tenant right now — used
    # for model-specific prompt formatting (sqlcoder/qwen/llama3.x heuristics
    # in build_sql_prompt). Cloud models fall through to the generic path.
    effective_sql_model = await resolve_model_name(
        purpose="sql", tenant_id=tenant_id, db=db,
    )
    prompt = context_builder.build_sql_prompt(
        question=question,
        schema_name=schema_name,
        schema_context=schema_ctx,
        join_paths=join_paths,
        sql_model=effective_sql_model,
        engine=engine,
        conversation_history=conversation_history,
    )
    if few_shot:
        prompt = few_shot + "\n\n" + prompt
    if known_mistakes:
        prompt = known_mistakes + "\n\n" + prompt
    # M8 — glossary terms the user explicitly attached via the "@" picker.
    # Placed closest to the actual question (last thing prepended) so it's
    # the most prominent context immediately before the SQL prompt itself —
    # these are terms the user went out of their way to disambiguate, which
    # deserves more weight than the automatically-retrieved few-shot/
    # known-mistakes blocks above.
    glossary_ctx = state.get("glossary_context", "")
    if glossary_ctx:
        prompt = glossary_ctx + "\n\n" + prompt

    # Inject previous error on retry so the model can self-correct
    if retry_count > 0 and prev_error:
        prompt = (
            prompt.rstrip()
            + f"\n\n-- PREVIOUS ATTEMPT FAILED (attempt {retry_count}/{MAX_SYNTAX_RETRIES}):\n"
            f"-- Error: {prev_error}\n"
            "-- Generate a corrected SQL query that avoids this error:\n"
        )
        logger.info(
            "SQL retry %d/%d for: %.80s | error: %s",
            retry_count, MAX_SYNTAX_RETRIES, question, prev_error[:120],
        )
    if exec_retry_count > 0 and prev_exec_error:
        prompt = (
            prompt.rstrip()
            + f"\n\n-- PREVIOUS ATTEMPT FAILED WHEN RUN AGAINST THE REAL DATABASE "
            f"(attempt {exec_retry_count}/{MAX_EXECUTION_RETRIES}):\n"
            f"-- Database error: {prev_exec_error}\n"
            "-- This SQL was grammatically valid but the database rejected it. "
            "Two distinct possibilities — check BOTH before regenerating:\n"
            "--   1. The column/table was invented and doesn't exist anywhere "
            "in the schema above — do NOT reuse it.\n"
            "--   2. The column IS real but you referenced it on the WRONG "
            "table (a very common mistake, e.g. 'gender' living on the "
            "applicant/customer table, not on a transaction/verification "
            "table). If so, find which table in the schema above actually "
            "has it and ADD A JOIN to that table instead of dropping the "
            "requirement or guessing a different wrong column.\n"
            "-- Generate a corrected query:\n"
        )
        logger.info(
            "SQL exec-retry %d/%d for: %.80s | db error: %s",
            exec_retry_count, MAX_EXECUTION_RETRIES, question, prev_exec_error[:120],
        )
    # M9 — LLM factory picks Ollama or OpenRouter (ChatOllama or ChatOpenAI)
    # based on this tenant's `provider_sql`. Streaming/tool-binding/cancel
    # semantics are identical to the pre-M9 inline ChatOllama construction.
    llm = await get_chat(
        purpose="sql",
        tenant_id=tenant_id,
        db=db,
        temperature=0,
        num_predict=1024,
        stop=["###", "---", "\n\n\n"],
    )

    logger.info(
        "Generating SQL via %s (retry=%d): %.80s",
        effective_sql_model, retry_count, question,
    )

    # Streamed (not .ainvoke()) even though no token is surfaced to the UI —
    # a non-streaming Ollama call only writes its response back at the very
    # end, so if the caller's asyncio.Task is cancelled mid-generation (the
    # chat "Stop" button), Ollama has no chance to notice the client
    # disconnected until it's already finished the whole response. Streaming
    # writes each chunk as it's generated, so a broken connection is caught
    # much sooner — not a 100% guarantee (depends on the Ollama version),
    # but the best available mechanism. See socket_handlers.py's
    # cancel_message / chat/service.py's CancelledError handling.
    parts: list[str] = []
    async for chunk in llm.astream([HumanMessage(content=prompt)]):
        text = chunk.content if hasattr(chunk, "content") else ""
        if text:
            parts.append(text)
    raw_output: str = "".join(parts).strip()

    # join_paths as computed by _get_join_paths() is the union of shortest
    # paths AGE resolved between EVERY PAIR of candidate tables the table
    # selector chose — a broader set than what the LLM actually ends up
    # joining in `raw_output`. On a 6+ table candidate set touching a hub
    # like `applicant`, this union can include several edges the final SQL
    # never references at all (e.g. table_selector offers `account`,
    # `risk_grading`, `applicant_file` as plausible candidates; the model
    # only needs `loans`). Filtering here makes join_paths mean what a
    # consumer (the "View knowledge graph" UI, or a future Spark-hint
    # translator) would reasonably assume it means: the edges THIS query's
    # SQL actually traversed — not every path the KG could have offered.
    used_join_paths = _filter_join_paths_to_sql(join_paths, raw_output)

    logger.debug("Raw SQL output (first 300): %s", raw_output[:300])
    return {
        "schema_context":    schema_ctx,
        "join_paths":        used_join_paths,
        "few_shot_examples": few_shot,
        "generated_sql":     raw_output,
    }


def _filter_join_paths_to_sql(join_paths: list[dict[str, Any]], sql: str) -> list[dict[str, Any]]:
    """
    Keep only the join_paths edges whose join condition literally appears
    in the generated SQL — a simple case-insensitive substring check on
    "{from_table}.{from_column}" / "{to_table}.{to_column}" (and their
    single-word forms, since the model may reference a bare aliased column
    without the table prefix). Not a SQL parser — a deliberately cheap
    heuristic that is right far more often than the alternative of showing
    the caller a set of "candidate" edges the query never used.
    """
    if not join_paths or not sql:
        return join_paths
    sql_lower = sql.lower()

    def _edge_used(edge: dict[str, Any]) -> bool:
        for table, col in (
            (edge.get("from_table", ""), edge.get("from_column", "")),
            (edge.get("to_table", ""),   edge.get("to_column", "")),
        ):
            if not table or not col:
                continue
            table_l, col_l = table.lower(), col.lower()
            # Table must appear somewhere (as a FROM/JOIN target) AND the
            # column must appear somewhere (as a SELECT/ON/WHERE reference)
            # — checked independently, not as one joined substring, since
            # SQL almost always aliases tables ("applicant AS a") so
            # "applicant.riskGradingId" as a literal substring would never
            # match real generated SQL.
            if table_l not in sql_lower or col_l not in sql_lower:
                return False
        return True

    return [e for e in join_paths if _edge_used(e)]