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
from datetime import datetime, timezone
from typing import Any

from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.nl_query import ERROR_KIND_CRITIC_BLOCKED, NLQueryHistory
from app.modules.nl_query.execution_errors import turn_error_kind
from app.modules.datasources.service import (
    get_datasource_runtime_config,
    get_datasource_name,
)
from app.core import langfuse_tracing
from app.core.clearance import Clearance
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.executor import execute_sql
from app.modules.nl_query.column_governance import check_restricted_reference, load_governance, mask_rows
from app.modules.nl_query.sql_validator import (
    map_output_columns,
    map_output_origins,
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
    allowed_datasources: set[str] | None = None,
    glossary_term_ids: list[str] | None = None,
) -> dict[str, Any]:
    """
    Return a fully-initialised NLQueryState dict for a fresh graph invocation.

    allowed_datasources: from guards.get_allowed_datasources(current_user) —
    feat:{datasource_name}:read client roles; None means unrestricted. Read
    only by schema_exploration_node today (see agent/state.py for why the SQL
    pipeline gets by without it). Defaults to None so every existing caller
    keeps its behaviour; the chat and REST entry points pass it explicitly.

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

    glossary_term_ids: the ids behind glossary_context, so value grounding
    (table_selector_node) can apply any attached term's structured
    `resolves_to` code binding. glossary_context itself is unchanged.
    """
    from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions
    return {
        # Prompt instrumentation, seeded empty and filled by sql_generator.
        # Observability only - nothing branches on either (state.py).
        "prompt_composition": {},
        "prompt_layout":      "",
        # "" = use settings.sql_prompt_layout (eval harness overrides it).
        "sql_prompt_layout":  "",
        "question":         question,
        "query_as_of": datetime.now(timezone.utc).isoformat(),
        "datasource_id":    datasource_id,
        "schema_name":      schema_name,
        "tenant_id":        tenant_id,
        "user_id":          user_id,
        "allowed_tables":   list(allowed_tables) if allowed_tables is not None else None,
        # Strictest by default, so a call site that forgets to pass clearance
        # masks values rather than silently exposing them.
        "clearance":        (clearance or Clearance.none()).as_dict(),
        "allowed_datasources": (
            list(allowed_datasources) if allowed_datasources is not None else None
        ),
        "db_config":        {},
        "intent":           "",
        "intent_reason":    "",
        "route":                  "",
        "relation":               "",
        "intent_contract":        None,
        "intent_source":          "",
        "intent_escalations":     [],
        "intent_notes":           [],
        "intent_prompt_version":  "",
        "intent_diagnostic_id":   str(uuid.uuid4()),
        "clarification_question": "",
        "clarification_reason":   "",
        "result_operation":       "",
        "selected_tables":  [],
        "join_context_tables": [],
        "schema_context":   "",
        "join_paths":       [],
        "few_shot_examples": "",
        "glossary_context": glossary_context,
        "glossary_term_ids": list(glossary_term_ids or []),
        # ── Value grounding + retrieval tracing (ORBHRM plan, Phases A/B) ──
        # Seeded empty; filled by table_selector_node / sql_generator_node.
        # Empty contexts render nothing into the prompt.
        "code_domain_context":    "",
        "code_domain_hits":       [],
        "resolved_terms_context": "",
        "resolved_terms":         [],
        "code_row_context":       "",
        "code_row_hits":          [],
        # Datasource query rules — filled by table_selector_node; "" renders
        # nothing, so a datasource without rules gets the same prompt.
        "query_rules_context":    "",
        "query_rules_applied":    [],
        "query_rules_dropped":    [],
        # Question-triggered rules a valid model selection left out (trace only).
        "query_rules_omitted":    [],
        # Tables an applied rule's required_tables appended (table_selector).
        "rule_required_tables":   [],
        "rule_trigger_tables":    [],
        # Per-block character counts of the SQL prompt (sql_generator, Part 0).
        "prompt_composition":     {},
        "retrieval_trace":        [],
        "retrieval_rrf_candidates": [],
        "join_trace":             [],
        "prompt_chars":           0,
        "retrieval_options": RetrievalOptions.current().state(),
        "retrieval_vectors": {},
        "retrieval_embed_model": None,
        "retrieval_views": [],
        "column_evidence": {},
        "protected_tables": [],
        "exact_tables": [],
        "exact_columns": [],
        "trusted_join_paths": [],
        "graph_diagnostics": {},
        "retrieval_plan": None,
        "retrieval_plan_diagnostics": {},
        "retrieval_shadow": {},
        "grounded_semantic_contract": {},
        "definition_catalog": {}, "definitions_context": "", "answer_requirements": {},
        "requirements_diagnostics": {}, "requirements_verdict": "", "requirements_issues": [],
        "requirements_feedback": "", "requirements_retry_count": 0,
        "result_judge_verdict": "", "result_judge_score": None, "result_judge_retry_count": 0,
        "result_judge_prior_sql": "", "result_judge_history": [], "result_judge_feedback": "",
        "result_judge_warning": "",
        "retrieval_diagnostics": [],
        "reranker_diagnostics": {},
        "retrieval_status": "",
        "retrieval_retry_count": 0,
        "retrieval_sufficiency": {},
        "context_metrics": {},
        "q_vec_str": None,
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
        # Error classification (execution_errors.py) — see agent/state.py.
        "execution_error_kind": "",
        "error_kind":           "",
        # These five are declared in NLQueryState but were never seeded, so
        # they worked only because every reader happens to use .get(). Seeded
        # now so the "every key present from the start" contract is true.
        "viz_only":           False,
        "critic_verdict":     "",
        "critic_feedback":    "",
        "critic_issues":      [],
        "critic_retry_count": 0,
        # Semantic critic bookkeeping (B3 re-verification). critic_verdict/
        # feedback/issues/retry_count above are the first-pass fields; these
        # three back the single bounded re-check after a revision.
        "critic_verify_count": 0,
        "critic_prior_issues": [],
        "critic_prior_sql":    "",
        # Unresolved reviewer concerns (critic_fail_final_action="warn").
        "review_caveats":      [],
        # Previous-question comparison by the critic (advisory only).
        "critic_context_note": "",
        "visualization":    None,
        "narrative":         "",
        "narrative_summary": "",
        "error_message":     "",
        # @schema-exploration mode — set by export_detector_node when the
        # token is present; the structured answer is filled by
        # schema_exploration_node.
        "schema_exploration_mode": False,
        "schema_exploration":      None,
        "data_quality_caveats": [],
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
    name = await get_datasource_name(datasource_id, tenant_id, db)
    if name is None:
        raise ValueError(f"Data source '{datasource_id}' not found.")
    # Returned so callers can label traces with it without a second lookup.
    return name


async def run_query(
    datasource_id:  str,
    schema_name:    str,
    question:       str,
    tenant_id:      str,
    user_id:        str,
    db:             AsyncSession,
    allowed_tables: set[str] | None = None,
    clearance: Clearance | None = None,
    allowed_datasources: set[str] | None = None,
    trace_entry: str = "rest",
    # Whether a schema-exploration turn writes its own activity row. A caller
    # that records the call itself passes False, so one call means one row.
    audit_schema_exploration: bool = True,
) -> dict[str, Any]:
    """
    Full NL-to-SQL pipeline via LangGraph.

    Graph handles: intent classification → context loading → table selection →
    SQL generation → safety check → syntax check (with retry) → execution →
    narrative generation.

    This function adds history persistence around the graph invocation.

    allowed_tables: from guards.get_allowed_tables(current_user). None means
    unrestricted (admin bypass).

    allowed_datasources: from guards.get_allowed_datasources(current_user).
    None means unrestricted; an empty set means no permitted datasource.

    trace_entry: which surface called this ("rest", "external_api", "mcp") —
    only labels the Langfuse trace (app/core/langfuse_tracing.py).
    """
    datasource_name = await _assert_datasource_exists(datasource_id, tenant_id, db)
    lf_turn = langfuse_tracing.NOOP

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
            allowed_datasources=allowed_datasources,
        )
        config = RunnableConfig(configurable={"db": db, "audit_schema_exploration": audit_schema_exploration})
        state["intent_diagnostic_id"] = query_id
        # One Langfuse trace per question. A no-op handle when tracing is off.
        lf_turn = langfuse_tracing.start_turn(
            name=f"nl-query:{trace_entry}", entry=trace_entry, question=question,
            tenant_id=tenant_id, user_id=user_id, datasource_id=datasource_id,
            datasource_name=datasource_name, schema_name=schema_name,
            diagnostic_id=query_id,
        )
        config = lf_turn.apply(config)
        result = await graph.ainvoke(state, config=config)
        lf_turn.finish(output=langfuse_tracing.turn_summary(result),
                       level="WARNING" if result.get("error_message") else None)

        # Propagate error from graph nodes.
        #
        # A turn the semantic critic BLOCKED (critic_fail_final_action="block")
        # has SQL but must never be presented as a result: raise like the
        # no-SQL branch so the caller gets the listed concerns as an HTTP 422
        # (the external API too). No error_kind is written here: get_db rolls
        # this request's transaction back on the raise, so this row never
        # survives, and by decision no new failure-path rows are added.
        error = result.get("error_message", "")
        if error and (not result.get("generated_sql")
                      or result.get("error_kind") == ERROR_KIND_CRITIC_BLOCKED):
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
        # This row SURVIVES (the request commits), so it is tagged: None for a
        # clean turn, else why it failed (e.g. "timeout" when execution ran out
        # of retries). error_message is still left unwritten on this path, as
        # before — changing which REST rows look failed was out of scope.
        history.error_kind      = turn_error_kind(result)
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
            # @schema-exploration turn: the structured answer; None otherwise.
            "schema_exploration": result.get("schema_exploration"),
        }

    except RuntimeError as exc:
        # finish() is idempotent: a no-op when the trace already closed above.
        lf_turn.finish(error=exc)
        raise
    except Exception as exc:
        lf_turn.finish(error=exc)
        # Rolled back by get_db when this re-raise reaches the router, so no
        # error_kind (e.g. "provider_error") is written: it would never persist.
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

    Reuses the graph's retrieval, bounded sufficiency and SQL-generation nodes
    directly. It never invokes the executor or the full graph: the caller
    reviews the returned statement before choosing whether to execute it.

    allowed_tables: from guards.get_allowed_tables(current_user). None means
    unrestricted (admin bypass).
    """
    datasource_name = await _assert_datasource_exists(datasource_id, tenant_id, db)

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

    # Langfuse: the preview calls pipeline stages directly (no graph run), so
    # it is traced as an OPERATION — model calls attach through the
    # llm_factory seam to whichever stage span below is open. A no-op handle
    # when tracing is off.
    lf_op = langfuse_tracing.start_operation(
        "nl-query:generate-preview", user_id=user_id,
        tags=("entry:rest-generate", f"datasource:{datasource_name}", f"schema:{schema_name}"),
        input={"question": question},
        metadata={"tenant_id": tenant_id, "datasource_id": datasource_id,
                  "schema_name": schema_name, "diagnostic_id": query_id},
    )

    async def _stage(name: str, node_fn) -> dict[str, Any]:
        """Run one pipeline stage inside a Langfuse stage span (input: the
        decision-relevant state; output: what the stage added)."""
        with langfuse_tracing.trace_stage(name, input=state) as set_output:
            delta = await node_fn(state, runtime)
            set_output(delta)
            return delta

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

        from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions
        from app.modules.nl_query.agent.nodes.table_selector import table_selector_node
        from app.modules.nl_query.agent.nodes.sql_generator import sql_generator_node

        # The shared generator builds schema and dialect AFTER selection.
        # Legacy scaffolding here read `selected` before assignment and made
        # every preview fail before it reached the actual generation path.
        # One immutable server-side snapshot supplies preview, selector and
        # generator. Authorization/clearance are derived from authenticated
        # arguments; the preview request cannot provide retrieval overrides.
        state = _initial_state(datasource_id, schema_name, question, tenant_id,
                               user_id, allowed_tables=allowed_tables, clearance=clearance)
        state["db_config"] = config
        options = RetrievalOptions.resolve(state["retrieval_options"])
        runtime = {"configurable":{"db":db, "retrieval_options":options}}
        state.update(await _stage("table_selector", table_selector_node))

        if options.sufficiency and not state.get("error_message"):
            from app.modules.nl_query.agent.nodes.retrieval_sufficiency import retrieval_sufficiency_node
            state.update(await _stage("retrieval_sufficiency", retrieval_sufficiency_node))
            status = (state.get("retrieval_sufficiency") or {}).get("status")
            if status == "retry":
                # At most one wider retrieval pass, reusing the selector's
                # request-local vectors. No generation or target execution
                # has happened while this evidence is being checked.
                state.update(await _stage("table_selector", table_selector_node))
                state.update(await _stage("retrieval_sufficiency", retrieval_sufficiency_node))
                status = (state.get("retrieval_sufficiency") or {}).get("status")
            if status in {"clarify", "failed", "error", "retry"}:
                raise RuntimeError(state.get("clarification_question") or state.get("error_message")
                                   or "Schema retrieval is insufficient to generate a reliable SQL preview.")
        selected = state.get("selected_tables") or []
        if state.get("error_message") or not selected:
            raise RuntimeError(state.get("error_message") or "No annotated tables found.")

        # The shared generator owns selective/full context, trusted join
        # validation, every A/B/C grounding block and context-size metrics.
        # Reusing it avoids a second preview prompt that can drift from chat.
        from app.modules.nl_query.query_requirements import query_requirements_node, checked_requirements_node
        state.update(await _stage("query_requirements", query_requirements_node))
        # Preview shares definitions and the same one-revision requirement
        # budget, but never executes target SQL or invokes a result judge.
        for _ in range(2):
            state.update(await _stage("sql_generator", sql_generator_node))
            preview_validation=validate_sql((state.get('generated_sql') or '').strip(),engine=engine)
            if not preview_validation.is_valid:break
            state['generated_sql']=preview_validation.sql
            state.update(await _stage("requirements_check", checked_requirements_node))
            if state.get('requirements_verdict')!='revise':break
        if state.get("error_message"):
            raise RuntimeError(state["error_message"])
        effective_sql_model = state.get("sql_model") or ""
        raw = (state.get("generated_sql") or "").strip()
        validation = validate_sql(raw, engine=engine)

        warning     = None
        sql_to_show = validation.sql or raw

        if not validation.is_valid:
            warning = f"SQL validation warning: {validation.error}"
        else:
            unauthorized = find_unauthorized_tables(validation.sql, allowed_tables, engine=engine,
                                                    schema_name=schema_name)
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

        lf_op.finish(output={"sql": sql_to_show, "tables_used": selected,
                             "model_used": effective_sql_model, "warning": warning})
        return {
            "query_id":    query_id,
            "sql":         sql_to_show,
            "tables_used": selected,
            "model_used":  effective_sql_model,
            "warning":     warning,
        }

    except Exception as exc:
        lf_op.finish(error=exc)
        # Rolled back by get_db when this re-raise reaches the router, so no
        # error_kind is written: it would never persist.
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
        schema_name=schema_name,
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
    # Same deterministic gate and wording as the chat pipeline (2026-11-02).
    refusal = await check_restricted_reference(
        validation.sql, engine=config.get("engine", "postgresql"),
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, db=db, clearance=clearance,
    )
    if refusal:
        raise PermissionError(refusal)
    governance = await load_governance(
        datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, db=db, clearance=clearance,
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
        # A renamed value is masked by its source column (2026-10-18).
        column_origins=map_output_origins(exec_sql, engine=config.get("engine", "postgresql")),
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
    *,
    user_id:    str,
    reasons:    list[str] | None = None,
    comment:    str | None = None,
) -> None:
    """
    Record a thumbs-up/down and, for a thumbs-down, why.

    Ownership is tenant AND user, like a conversation (chat/service.py::_owns):
    a query result is a personal resource, and once the reasons feed shared
    curation a peer must not be able to rate someone else's answer. A miss —
    including a malformed id — reports the same "not found" as a nonexistent
    row, so a probe cannot confirm that an id exists.

    is_correct is written first and on its own. The reasons/comment columns
    (migration 0030) are written in a SAVEPOINT: on a database not yet upgraded
    the rating is still recorded and only the detail is dropped, with a
    warning, instead of failing the whole request. A later rating overwrites
    an earlier one, and a thumbs-up clears any reasons left from a thumbs-down.
    """
    from sqlalchemy import func, update
    from sqlalchemy.exc import SQLAlchemyError

    from app.db.models.nl_query import NL_QUERY_FEEDBACK

    try:
        qid = uuid.UUID(query_id)
    except (TypeError, ValueError):
        raise ValueError(f"Query {query_id} not found.") from None
    hist = await db.get(NLQueryHistory, qid)
    if not hist or hist.tenant_id != tenant_id or hist.user_id != user_id:
        raise ValueError(f"Query {query_id} not found.")
    hist.is_correct = is_correct
    await db.flush()

    reasons = [] if is_correct else list(reasons or [])
    comment = None if is_correct else ((comment or "").strip() or None)
    try:
        async with db.begin_nested():
            await db.execute(
                # Unmapped Core construct — see NL_QUERY_FEEDBACK for why.
                update(NL_QUERY_FEEDBACK)
                .where(NL_QUERY_FEEDBACK.c.id == qid)
                .values(
                    # NULL rather than an empty array: "no reason given".
                    feedback_reasons=reasons or None,
                    feedback_comment=comment,
                    feedback_at=func.now(),
                )
            )
    except SQLAlchemyError as exc:
        # Most likely the 0030 columns do not exist yet. The rating itself is
        # already flushed outside the savepoint and is kept.
        logger.warning(
            "Feedback reasons not stored for query %s (%s) — is migration 0030 applied?",
            query_id, type(exc).__name__,
        )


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
        # Names this model call in Langfuse traces (no effect on the request).
        langfuse_tracing.label_next_call("execute_narrative_fallback")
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
