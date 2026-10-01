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
from app.core.clearance import Clearance
from app.modules.nl_query import context_builder
from app.modules.nl_query import code_grounding
from app.modules.nl_query.agent.state import (
    MAX_EXECUTION_RETRIES,
    MAX_SYNTAX_RETRIES,
    NLQueryState,
)
from app.modules.nl_query.intent.context_policy import sql_history_for
from app.modules.nl_query.intent.history import clarification_asked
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
    empty_result_hint = state.get("empty_result_hint", "")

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
    # Phase 3 ESCALATION: prune only the FIRST attempt. Any retry sees the
    # full DDL, so a column pruning removed can never cause the same
    # failure twice. syntax_validator makes the IDENTICAL decision from the
    # same retry_count, which is what keeps the two sets in parity.
    _prune_question = state["question"] if not state.get("retry_count") else None

    schema_ctx, join_paths = await context_builder.build_schema_context(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        table_names=selected_tables,
        db=db,
        engine=engine,
        # MUST match what syntax_validator passes to get_known_columns for this
        # same turn. If the two disagree, a cleared caller's legitimate
        # reference to a restricted column is reported as a hallucination.
        clearance=Clearance.from_state(state),
        question=_prune_question,
    )
    # Relation-aware history (intent/context_policy.py): a new topic or topic
    # switch gets NO prior SQL, a refinement gets only the current topic's
    # turns, and a correction flags the answer being corrected. With no
    # relation (legacy/shadow mode) the history is passed through unchanged.
    messages = state.get("messages") or []
    conversation_history = context_builder.format_conversation_history(
        sql_history_for(messages, state.get("relation", ""))
    )

    # The previous turn asked the user something and THIS message answers it.
    # The history block alone leaves that to inference — three lines where the
    # last one is a bare fragment ("May 2023") — so the relationship is stated
    # outright. Without it, the model either asks again (the pair loops) or
    # tries to build a query out of the fragment alone.
    asked = clarification_asked(messages)
    if asked and question:
        conversation_history = (
            f"{conversation_history}\n" if conversation_history else ""
        ) + (
            f"[The assistant asked the user: {asked}]\n"
            f"[The user answered: {question}]\n"
            f"Answer the user's EARLIER question, using this answer to fill in "
            f"what was missing. The answer on its own is not the question."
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
    # M3 code-domain grounding - what the code columns' VALUES are.
    #
    # Prepended BEFORE few_shot/known_mistakes/glossary so it ends up
    # CLOSEST to the DDL and the question. Deliberate: this block is about
    # the very columns rendered below it, while the three blocks above it
    # are general guidance.
    #
    # Unlike DDL column pruning this ADDS information rather than removing
    # it, so it applies on retries too - there is no "a retry sees the full
    # context" escalation to honour, because nothing was withheld.
    #
    # Returns "" when the feature is off or nothing grounded, which is the
    # common case today, leaving the prompt byte-identical to before.
    grounding = await code_grounding.grounding_for_question(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        question=question,
        selected_tables=selected_tables,
        db=db,
    )
    if grounding:
        prompt = grounding + "\n\n" + prompt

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
    # A join that matched nothing (sql_executor.empty_join_hint). Distinct
    # from the two blocks above: nothing FAILED here — the SQL was valid and
    # the database accepted it — so the model is told what is suspicious, not
    # what is broken.
    if empty_result_hint:
        prompt = (
            prompt.rstrip()
            + "\n\n-- PREVIOUS ATTEMPT RETURNED NO ROWS:\n"
            + f"-- {empty_result_hint}\n"
            + "-- Generate a corrected query. If you conclude the join was "
              "right and the data really is empty, return the same query "
              "unchanged.\n"
        )
        logger.info("Regenerating after an empty joined result for: %.80s", question)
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
    # V2 — semantic critic feedback. Appended LAST so it is the final thing the
    # model reads before generating: these are concrete, named defects a
    # reviewer found in the immediately-preceding attempt, which deserves more
    # weight than the retrieved few-shot/known-mistakes blocks above.
    #
    # Note this is deliberately additive to the prompt and does NOT bypass or
    # replace any part of generation — sql_generator remains the sole author of
    # every statement this system executes.
    critic_feedback = state.get("critic_feedback", "")
    if critic_feedback:
        prompt = prompt.rstrip() + "\n\n" + critic_feedback
        logger.info("Regenerating SQL with semantic-critic feedback.")

    # M9 — LLM factory picks Ollama or OpenRouter (ChatOllama or ChatOpenAI)
    # based on this tenant's `provider_sql`. Streaming/tool-binding/cancel
    # semantics are identical to the pre-M9 inline ChatOllama construction.
    # Anchored to a leading newline (not bare "###"/"---") — the prompt
    # itself is built out of "### Task" / "### Database Schema" / etc.
    # section headers ending in "### Answer\n", so a bare "###" stop token
    # can fire on the VERY FIRST tokens the model emits if it continues that
    # heading pattern instead of writing SQL, producing an empty completion
    # before any real content is generated (observed as "No SQL was
    # generated." downstream in safety_validator.py). Requiring a preceding
    # newline still cuts off a runaway response that trails into a
    # hallucinated new section, just not before it's written anything.
    llm = await get_chat(
        purpose="sql",
        tenant_id=tenant_id,
        db=db,
        temperature=0,
        num_predict=1024,
        stop=["\n###", "\n---", "\n\n\n"],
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
    chunk_count = 0
    reasoning_chars = 0
    finish_reason = ""
    usage: dict[str, Any] = {}

    async for chunk in llm.astream([HumanMessage(content=prompt)]):
        chunk_count += 1
        text = chunk.content if hasattr(chunk, "content") else ""
        if text:
            parts.append(text)

        # ── Empty-output diagnostics ────────────────────────────────────────
        # Reasoning models split their output across two channels: the visible
        # answer (`content`) and hidden chain-of-thought. LangChain surfaces the
        # latter in additional_kwargs/response_metadata rather than `.content`,
        # so a run that reasons but never commits to an answer looks identical
        # to a dead stream from `.content` alone. Capturing both is what makes
        # an empty completion diagnosable instead of a mystery — this class of
        # bug cost several speculative fixes before it was instrumented.
        meta = getattr(chunk, "response_metadata", None) or {}
        if meta.get("finish_reason"):
            finish_reason = meta["finish_reason"]
        if meta.get("token_usage"):
            usage = meta["token_usage"]
        extra = getattr(chunk, "additional_kwargs", None) or {}
        r = extra.get("reasoning") or extra.get("reasoning_content") or ""
        if isinstance(r, str):
            reasoning_chars += len(r)

    raw_output: str = "".join(parts).strip()

    # ── Self-heal an empty stream, in place ─────────────────────────────────
    # An empty completion used to cost a FULL graph retry: safety_validator
    # fails, control returns to this node, and the entire prompt (~25k chars)
    # is rebuilt and re-sent — tens of seconds of user-visible latency, twice,
    # before the third attempt happens to succeed.
    #
    # Streaming is what this node uses so a cancelled client is noticed early
    # (see the comment above), but it is also the fragile path: an upstream
    # provider that ends the stream without ever emitting a content delta
    # yields nothing, while the same request non-streamed returns fine.
    #
    # So before surrendering the turn to the retry machinery, re-issue ONCE
    # non-streamed. It costs one extra call only on the failure path, is
    # dramatically cheaper than a full node re-entry, and converts the most
    # common user-visible failure into an invisible hiccup. If it also comes
    # back empty, we fall through to the existing retry cycle unchanged — this
    # adds a recovery path, it never removes one.
    if not raw_output:
        logger.warning(
            "Empty streamed completion (prompt %d chars, %d chunks, finish=%r) "
            "— retrying once non-streamed before falling back to a graph retry.",
            len(prompt), chunk_count, finish_reason,
        )
        try:
            resp = await llm.ainvoke([HumanMessage(content=prompt)])
            raw_output = (getattr(resp, "content", "") or "").strip()
            if raw_output:
                logger.info(
                    "Non-streamed retry recovered %d chars — turn saved without "
                    "a graph retry.", len(raw_output),
                )
        except Exception as exc:
            logger.warning("Non-streamed retry failed (%s).", exc)

    if not raw_output:
        # WARNING, not DEBUG: this is the failure the user actually experiences
        # (a retry cycle, tens of seconds of extra latency, sometimes a dead
        # turn). It must be visible in default production logs with enough
        # context to attribute the cause without a reproduction.
        logger.warning(
            "EMPTY SQL COMPLETION — model=%s attempt=%d prompt_chars=%d "
            "chunks=%d reasoning_chars=%d finish_reason=%r usage=%s tables=%d",
            effective_sql_model, retry_count + 1, len(prompt), chunk_count,
            reasoning_chars, finish_reason, usage, len(selected_tables),
        )
    else:
        logger.info(
            "SQL generated — %d chars in %d chunks (prompt %d chars, finish=%r).",
            len(raw_output), chunk_count, len(prompt), finish_reason,
        )

    logger.debug("Raw SQL output (first 300): %s", raw_output[:300])
    return {
        "schema_context":    schema_ctx,
        "join_paths":        join_paths,
        "few_shot_examples": few_shot,
        "generated_sql":     raw_output,
        # Publish the resolved model so the caller can persist it as
        # nl_query_history.model_used. Already computed above for prompt
        # formatting; it just wasn't reaching the graph's output state, which
        # is why chat-originated history rows had a NULL model regardless of
        # whether the tenant was on Ollama or OpenRouter.
        "sql_model":         effective_sql_model,
    }