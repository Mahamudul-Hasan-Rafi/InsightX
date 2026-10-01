"""
api/app/modules/nl_query/service.py
────────────────────────────────────
Thin orchestration layer — delegates to the LangGraph agent pipeline.

This file is the only public surface the router touches.  All business logic
now lives inside the LangGraph graph (agent/graph.py) and its nodes.

Public functions
────────────────
  run_query()              — Full pipeline (intent → SQL → execute → narrative)
  generate_sql_preview()   — Generate SQL only, no execution
  execute_confirmed_sql()  — Execute pre-generated (possibly edited) SQL
  index_schema()           — Trigger embedding indexing
  record_feedback()        — Mark a past query correct/incorrect
  get_query_history()      — Fetch recent query history

History persistence
───────────────────
NLQueryHistory records are written HERE (in service.py), not inside the graph.
Keeping persistence outside the graph nodes makes them pure functions that
return state diffs — easier to test and to reason about.

Oracle qualification helper (qualify_oracle_tables) lives in sql_validator.py
to avoid a circular import through graph.py → sql_executor.py → service.py.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.nl_query import NLQueryHistory
from app.modules.datasources.service import (
    get_datasource_runtime_config,
    get_datasource_name,
)
from app.core.clearance import Clearance
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.executor import execute_sql
from app.modules.nl_query.column_governance import load_governance, mask_rows
from app.modules.nl_query.sql_validator import (
    map_output_columns,
    find_restricted_columns,
    find_unauthorized_tables,
    qualify_oracle_tables,
    validate_sql,
)
from app.modules.nl_query.visualization_builder import build_visualization

logger = logging.getLogger(__name__)


# _count_embeddings was here, and both this module and context_loader kept
# their own copy of the same "any rows at all?" gate. That duplication is how
# the two paths drifted, and the gate itself is what let a stale index survive
# forever. Both now call context_builder.ensure_index_fresh instead.


# ─────────────────────────────────────────────────────────────────────────────
# Initial state builder
# ─────────────────────────────────────────────────────────────────────────────

def _initial_state(
    datasource_id:  str,
    schema_name:    str,
    question:       str,
    tenant_id:      str,
    user_id:        str,
    history:        list[BaseMessage] | None = None,
    allowed_tables: set[str] | None = None,
    clearance: Clearance | None = None,
    glossary_context: str = "",
    conversation_id: str = "",
) -> dict[str, Any]:
    """
    Return a fully-initialised NLQueryState dict for a fresh graph invocation.

    history: prior turns of the SAME conversation (HumanMessage/AIMessage pairs),
    used by intent_classifier_node and sql_generator_node so follow-up questions
    ("give me the count of all", "now break that down by branch") are understood
    as refinements of the previous turn instead of being classified/generated in
    isolation. Defaults to [] — the stateless one-shot /nl-query/{id}/query
    endpoint has no conversation to draw from and is unaffected by this parameter.

    allowed_tables: from guards.get_allowed_tables(current_user) — table:{name}:read
    client roles. None means unrestricted (admin bypass).

    glossary_context: pre-formatted business-term definitions the user
    explicitly attached via the chat composer's "@" picker (M8 — Tools
    Glossary) — see app/modules/glossary/service.py's
    format_glossary_context(). Defaults to "" for callers that don't use
    this (the stateless one-shot endpoint, and any pre-M8 caller).

    conversation_id: needed by agent/nodes/export_detector.py to look up a
    PRIOR turn's result for a standalone "now export that as excel"
    follow-up. Defaults to "" for the stateless one-shot endpoint, which has
    no conversation to draw from (an export-only request there simply finds
    no prior result and falls back to a normal conversational reply).
    """
    return {
        "question":         question,
        "datasource_id":    datasource_id,
        "schema_name":      schema_name,
        "tenant_id":        tenant_id,
        "user_id":          user_id,
        "allowed_tables":   list(allowed_tables) if allowed_tables is not None else None,
        # Strictest by default, so a call site that forgets to pass clearance
        # masks values rather than silently exposing them.
        "clearance":        (clearance or Clearance.none()).as_dict(),
        "db_config":        {},
        "intent":           "",
        "intent_reason":    "",
        "route":                  "",
        "relation":               "",
        "intent_contract":        None,
        "intent_source":          "",
        "clarification_question": "",
        "clarification_reason":   "",
        "result_operation":       "",
        "selected_tables":  [],
        "schema_context":   "",
        "join_paths":       [],
        "few_shot_examples": "",
        "glossary_context": glossary_context,
        "generated_sql":    "",
        "sql_explanation":  "",
        # Filled in by sql_generator_node; stays "" for a conversational turn
        # that never generates SQL. Seeded here so every key in the TypedDict
        # is present from the start, matching the rest of this dict.
        "sql_model":        "",
        "retry_count":      0,
        "safety_passed":    False,
        "safety_reason":    "",
        "syntax_passed":    False,
        "syntax_error":     "",
        "columns":          [],
        "rows":             [],
        "row_count":        0,
        "exec_ms":          0,
        "execution_error":  "",
        "exec_retry_count": 0,
        # These five are declared in NLQueryState but were never seeded, so
        # they worked only because every reader happens to use .get(). Seeded
        # now so the "every key present from the start" contract is true.
        "viz_only":           False,
        "critic_verdict":     "",
        "critic_feedback":    "",
        "critic_issues":      [],
        "critic_retry_count": 0,
        "visualization":    None,
        "narrative":         "",
        "narrative_summary": "",
        "error_message":     "",
        "messages":          history or [],
        "conversation_id":         conversation_id,
        "export_format":           "",
        "export_only":             False,
        "report_narrative":        "",
        "export_artifacts_pending": [],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Public pipeline entry points
# ─────────────────────────────────────────────────────────────────────────────

async def _assert_datasource_exists(
    datasource_id: str, tenant_id: str, db: AsyncSession,
) -> None:
    """
    Fail fast if the datasource is gone, BEFORE the NLQueryHistory insert.

    `chat_conversations.datasource_id` carries no foreign key, so a
    conversation (and therefore a question asked in it) can outlive the
    datasource it was created against. Migration 0010 put a real FK on
    `nl_query_history.datasource_id`, so inserting that dangling id — which
    both entry points below used to do as their very FIRST statement, before
    anything resolved the datasource — now raises ForeignKeyViolationError.
    That surfaces to the user as a raw Postgres constraint message and, on
    the chat path, rolls back the transaction that holds their own message.

    Checking first turns that into the module's ordinary "not found" error,
    which callers already map to a clean 404/in-band chat error.
    """
    if await get_datasource_name(datasource_id, tenant_id, db) is None:
        raise ValueError(f"Data source '{datasource_id}' not found.")


async def run_query(
    datasource_id:  str,
    schema_name:    str,
    question:       str,
    tenant_id:      str,
    user_id:        str,
    db:             AsyncSession,
    allowed_tables: set[str] | None = None,
    clearance: Clearance | None = None,
) -> dict[str, Any]:
    """
    Full NL-to-SQL pipeline via LangGraph.

    Graph handles: intent classification → context loading → table selection →
    SQL generation → safety check → syntax check (with retry) → execution →
    narrative generation.

    This function adds history persistence around the graph invocation.

    allowed_tables: from guards.get_allowed_tables(current_user). None means
    unrestricted (admin bypass).
    """
    await _assert_datasource_exists(datasource_id, tenant_id, db)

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

    try:
        graph  = get_graph()
        state  = _initial_state(
            datasource_id, schema_name, question, tenant_id, user_id,
            allowed_tables=allowed_tables,
            clearance=clearance,
        )
        config = RunnableConfig(configurable={"db": db})
        result = await graph.ainvoke(state, config=config)

        # Propagate error from graph nodes
        error = result.get("error_message", "")
        if error and not result.get("generated_sql"):
            history.error_message = error
            await db.flush()
            raise RuntimeError(error)

        # M9 — resolve which model actually served this request (Ollama or
        # OpenRouter) for the history row and response payload.
        from app.core.llm_factory import resolve_model_name
        effective_sql_model = await resolve_model_name(
            purpose="sql", tenant_id=tenant_id, db=db,
        )

        # Persist history fields
        history.generated_sql   = result.get("generated_sql", "")
        history.executed_sql    = result.get("generated_sql", "")
        history.tables_selected = result.get("selected_tables") or []
        history.model_used      = effective_sql_model
        history.row_count       = result.get("row_count", 0)
        history.exec_ms         = result.get("exec_ms", 0)
        await db.flush()

        return {
            "query_id":    query_id,
            "question":    question,
            "intent":      result.get("intent", ""),
            "sql":         result.get("generated_sql", ""),
            "columns":     result.get("columns") or [],
            "rows":        result.get("rows") or [],
            "row_count":   result.get("row_count", 0),
            "exec_ms":     result.get("exec_ms", 0),
            "narrative":   result.get("narrative", ""),
            "tables_used": result.get("selected_tables") or [],
            "model_used":  effective_sql_model,
            "visualization": result.get("visualization"),
        }

    except RuntimeError:
        raise
    except Exception as exc:
        history.error_message = str(exc)
        await db.flush()
        raise


async def generate_sql_preview(
    datasource_id:  str,
    schema_name:    str,
    question:       str,
    tenant_id:      str,
    user_id:        str,
    db:             AsyncSession,
    allowed_tables: set[str] | None = None,
    clearance: Clearance | None = None,
) -> dict[str, Any]:
    """
    Generate SQL without executing it — for the two-step preview/edit/execute flow.

    Runs the same graph but the caller decides whether to execute the result.
    Wraps run_query() with a flag that skips the executor node.
    Since the graph always executes, we run it fully but only return the SQL half.

    allowed_tables: from guards.get_allowed_tables(current_user). None means
    unrestricted (admin bypass).
    """
    await _assert_datasource_exists(datasource_id, tenant_id, db)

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

    try:
        # Same index-freshness guarantee the graph's context_loader applies.
        # Routed through the one shared helper rather than a second copy of
        # the gate, because the copy is how the two paths drifted: preview
        # kept the old "any rows at all?" check, so a schema whose index had
        # gone stale would generate SQL against tables that no longer exist
        # while chat, going through the graph, would not.
        await context_builder.ensure_index_fresh(
            datasource_id, schema_name, tenant_id, db
        )

        config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
        config["schema_name"] = schema_name
        engine = config.get("engine", "postgresql")

        selected = await context_builder.select_relevant_tables(
            datasource_id, schema_name, tenant_id, question, db,
            allowed_tables=allowed_tables,
            clearance=clearance,
        )
        if not selected:
            # Deliberately not distinguishing "no annotations at all" from
            # "annotated tables exist but none are permitted" here — this
            # preview path isn't the live chat pipeline (table_selector_node
            # is, and does make that distinction). Keeping this one message
            # simple; the hard permission gate is enforced downstream either
            # way (see find_unauthorized_tables in sql_validator.py).
            raise RuntimeError("No annotated tables found.")

        schema_ctx, join_paths = await context_builder.build_schema_context(
            datasource_id, schema_name, tenant_id, selected, db, engine=engine,
        )
        # M9 — resolve effective SQL model for prompt formatting + LLM build.
        from app.core.llm_factory import get_chat, resolve_model_name
        effective_sql_model = await resolve_model_name(
            purpose="sql", tenant_id=tenant_id, db=db,
        )
        prompt = context_builder.build_sql_prompt(
            question, schema_name, schema_ctx, join_paths,
            effective_sql_model, engine=engine,
        )

        from langchain_core.messages import HumanMessage

        llm = await get_chat(
            purpose="sql",
            tenant_id=tenant_id,
            db=db,
            temperature=0,
            num_predict=1024,
            stop=["###", "---", "\n\n\n"],
        )
        response  = await llm.ainvoke([HumanMessage(content=prompt)])
        raw       = response.content.strip()
        validation = validate_sql(raw, engine=engine)

        warning     = None
        sql_to_show = validation.sql or raw

        if not validation.is_valid:
            warning = f"SQL validation warning: {validation.error}"
        else:
            unauthorized = find_unauthorized_tables(validation.sql, allowed_tables, engine=engine)
            if unauthorized:
                warning = (
                    f"You don't have permission to query: {', '.join(unauthorized)}. "
                    f"This will be blocked at execution time."
                )

        if engine == "oracle" and schema_name and validation.is_valid:
            sql_to_show = qualify_oracle_tables(sql_to_show, schema_name, selected)

        history.generated_sql   = sql_to_show
        history.tables_selected = selected
        history.model_used      = effective_sql_model
        await db.flush()

        return {
            "query_id":    query_id,
            "sql":         sql_to_show,
            "tables_used": selected,
            "model_used":  effective_sql_model,
            "warning":     warning,
        }

    except Exception as exc:
        history.error_message = str(exc)
        await db.flush()
        raise


async def execute_confirmed_sql(
    query_id:       str,
    sql:            str,
    datasource_id:  str,
    schema_name:    str,
    tenant_id:      str,
    user_id:        str,
    db:             AsyncSession,
    allowed_tables: set[str] | None = None,
    clearance: Clearance | None = None,
) -> dict[str, Any]:
    """
    Execute pre-generated (and possibly user-edited) SQL.

    allowed_tables: from guards.get_allowed_tables(current_user). This is the
    ONE path that can bypass table_selector's candidate-filtering entirely —
    a user can hand-edit the SQL before calling this — so the
    find_unauthorized_tables() check right below is the actual security
    boundary for user-edited queries, not just a defense-in-depth extra.
    """
    config = await get_datasource_runtime_config(datasource_id, tenant_id, db)
    config["schema_name"] = schema_name

    validation = validate_sql(sql, engine=config.get("engine", "postgresql"))
    if not validation.is_valid:
        raise ValueError(f"SQL validation failed: {validation.error}")

    unauthorized = find_unauthorized_tables(
        validation.sql, allowed_tables, engine=config.get("engine", "postgresql"),
    )
    if unauthorized:
        raise PermissionError(
            f"You don't have permission to query: {', '.join(unauthorized)}. "
            f"Contact your administrator to request access."
        )

    # ── Governance (US 111857) — layers 2 and 3 ──────────────────────────
    # This endpoint takes SQL the user typed or EDITED BY HAND, so it never
    # passed through a prompt and the context filtering that keeps restricted
    # columns away from the model does not apply to it. Without the check
    # below, /execute was a complete bypass of the classification.
    governance = await load_governance(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, db=db, clearance=clearance,
    )
    if governance.restricted:
        restricted_refs = find_restricted_columns(
            validation.sql,
            governance.is_restricted_column,
            engine=config.get("engine", "postgresql"),
        )
        if restricted_refs:
            raise PermissionError(
                f"This query references restricted column(s): "
                f"{', '.join(restricted_refs)}. Columns classified "
                f"'restricted' cannot be queried."
            )

    exec_sql = validation.sql
    if config.get("engine") == "oracle" and schema_name:
        exec_sql = qualify_oracle_tables(exec_sql, schema_name, [])

    exec_result = await execute_sql(config=config, sql=exec_sql)

    # Layer 3 — redact PII values, and catch anything `SELECT *` expanded that
    # the AST check could not see. Applied HERE, before the narrative and the
    # visualization are built from exec_result, so masked values propagate
    # into charts and exported PDFs without each of those remembering to.
    # Bind each output column to the table its value came from, so masking is
    # table-qualified instead of matching on a bare name across the whole
    # schema. Never raises: an unparseable statement yields no bindings and
    # has_star=True, which makes mask_rows take its widest fallback.
    _col_sources, _query_tables, _ = map_output_columns(
        exec_sql, engine=config.get("engine", "postgresql"),
    )
    exec_result["rows"], _masked = mask_rows(
        exec_result.get("columns") or [], exec_result.get("rows") or [], governance,
        column_sources=_col_sources, query_tables=_query_tables,
    )

    # Loaded once up front (rather than only in the history-update block
    # below) so its `question` can inform both the narrative and the
    # visualization tie-break — this path runs outside the LangGraph, so
    # unlike run_query() it has no `question` in scope otherwise.
    hist = None
    if query_id:
        try:
            hist = await db.get(NLQueryHistory, uuid.UUID(query_id))
            if hist and hist.tenant_id != tenant_id:
                hist = None
        except Exception as exc:
            logger.warning("Could not load history %s: %s", query_id, exc)
    question = hist.question if hist else ""

    narrative = await _generate_narrative(
        question=question,
        sql=exec_sql,
        columns=exec_result["columns"],
        rows=exec_result["rows"],
        row_count=exec_result["row_count"],
        tenant_id=tenant_id,
        db=db,
    )
    visualization = await build_visualization(
        question=question,
        columns=exec_result["columns"],
        rows=exec_result["rows"],
        row_count=exec_result["row_count"],
        tenant_id=tenant_id,
        db=db,
    )

    if hist:
        hist.executed_sql = exec_sql
        hist.row_count    = exec_result["row_count"]
        hist.exec_ms      = exec_result["exec_ms"]
        await db.flush()

    return {
        "query_id":      query_id,
        "sql":           exec_sql,
        "columns":       exec_result["columns"],
        "rows":          exec_result["rows"],
        "row_count":     exec_result["row_count"],
        "exec_ms":       exec_result["exec_ms"],
        "narrative":     narrative,
        "visualization": visualization,
    }


async def index_schema(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    db:            AsyncSession,
    force:         bool = False,
) -> dict[str, Any]:
    return await context_builder.index_schema(
        datasource_id, schema_name, tenant_id, db, force=force,
    )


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
) -> list[dict[str, Any]]:
    from sqlalchemy import desc
    from sqlalchemy import select as sa_select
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


async def get_suggested_questions(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    limit:         int,
    db:            AsyncSession,
) -> list[dict[str, Any]]:
    """
    Distinct, previously-successful questions for the chat empty-state
    "suggested prompt" cards — replaces a set of hardcoded example strings
    with real questions someone actually asked and explicitly thumbs-up'd
    (NLQueryHistory.is_correct is NULL until a user rates a result; it is
    NEVER set true automatically, so this is a genuine "confirmed useful"
    signal, not just "ran without error").

    Tenant-wide (not user-scoped), matching get_query_history()'s existing
    scoping — the point of surfacing past-successful queries is to help
    ANY user starting a fresh chat on this datasource, including one who's
    never queried it before, benefit from what colleagues already validated.

    Deduplicated case-insensitively via ROW_NUMBER()... PARTITION BY, kept
    query-side rather than in Python: NLQueryHistory has no UNIQUE
    constraint on (datasource_id, tenant_id, question), so the same
    question can appear dozens of times — without dedup this would just
    return N copies of whatever was asked most repeatedly, not N distinct
    useful prompts.
    """
    from sqlalchemy import desc, func
    from sqlalchemy import select as sa_select

    row_number = func.row_number().over(
        partition_by=func.lower(NLQueryHistory.question),
        order_by=desc(NLQueryHistory.created_at),
    ).label("rn")

    ranked = (
        sa_select(
            NLQueryHistory.id,
            NLQueryHistory.question,
            NLQueryHistory.created_at,
            row_number,
        )
        .where(
            NLQueryHistory.datasource_id == uuid.UUID(datasource_id),
            NLQueryHistory.tenant_id     == tenant_id,
            NLQueryHistory.schema_name   == schema_name,
            NLQueryHistory.is_correct.is_(True),
            NLQueryHistory.generated_sql.is_not(None),
            NLQueryHistory.error_message.is_(None),
        )
        .subquery()
    )
    result = await db.execute(
        sa_select(ranked.c.id, ranked.c.question, ranked.c.created_at)
        .where(ranked.c.rn == 1)
        .order_by(desc(ranked.c.created_at))
        .limit(limit)
    )
    return [
        {"id": str(r.id), "question": r.question}
        for r in result.all()
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

async def _generate_narrative(
    question:  str,
    sql:       str,
    columns:   list[str],
    rows:      list[Any],
    row_count: int,
    *,
    tenant_id: str,
    db:        AsyncSession,
) -> str:
    """Narrative fallback used by execute_confirmed_sql (no graph available)."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from app.core.llm_factory import get_chat

    preview = "\n".join(
        ", ".join(str(v) for v in row) for row in rows[:5]
    ) if rows else "(no rows)"

    user_msg = (
        f"Question: {question or '(direct SQL execution)'}\n"
        f"SQL: {sql}\n"
        f"Result ({row_count} rows, showing up to 5):\n"
        f"Columns: {', '.join(columns)}\n"
        f"{preview}\n\nSummary:"
    )

    try:
        llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.3,
            num_predict=512,
        )
        response = await llm.ainvoke([
            SystemMessage(content="You are a concise data analyst. Summarise the result in 2-3 sentences."),
            HumanMessage(content=user_msg),
        ])
        return response.content.strip()
    except Exception as exc:
        logger.warning("Narrative fallback failed: %s", exc)
        return f"Query returned {row_count} rows."


def _history_to_dict(h: NLQueryHistory) -> dict[str, Any]:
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

