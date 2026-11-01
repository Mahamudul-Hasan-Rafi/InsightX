"""
agent/edges.py
───────────────
Conditional edge routing functions for the LangGraph StateGraph.

Each function inspects state and returns a string literal that LangGraph
maps to the next node name.  Using Literal return types makes the graph
structure explicit and avoids magic string bugs at compile time.

Graph routing summary
─────────────────────
  export_detector (first node — the deterministic turn detector)
    → "schema_exploration" — the message carries `@schema-exploration` → schema_exploration
                           (answered from InsightX metadata only; never reaches SQL)
    → "viz_only"        — pure chart re-render of the previous result → END
    → "export_only"     — pure export of the previous result → export_tool
    → "conversation"    — decided deterministically: greeting / clarification → chat_node
    → "classify"        — everything else → intent_classifier

  intent_classifier
    → "sql_pipeline"    — route sql_query, or (legacy) a data intent
    → "previous_result" — route previous_result_action → previous_result
    → "schema_exploration" — route schema_exploration → schema_exploration
    → "conversation"    — conversational / clarification

  previous_result
    → "export"          — export of the previous result → export_tool
    → "sql_pipeline"    — the follow-up needs a fresh query after all → context_loader
    → "done"            — re-rendered, answered, or clarified → END

  safety_validator
    → "safe"            — no DML detected
    → "retry"           — empty/unparseable output, retry_count < MAX → sql_generator
    → "unsafe"          — write operation found, OR retry limit exhausted
                           on empty/unparseable output → END

  syntax_validator
    → "valid"           — SQL parsed AND columns/tables resolve AND caller is authorized → sql_executor
    → "retry"           — parse failed OR hallucinated column, retry_count < MAX → sql_generator
    → "failed"          — retry limit exhausted, OR an unauthorized table reference
                           (terminal immediately — not retry-eligible) → END

  semantic_critic
    → "revise"          — a named defect, budget remains → sql_generator
    → "blocked"         — critic_fail_final_action="block" and concerns remain → END
    → "execute"         — everything else (pass / skips / fail_final under execute|warn) → sql_executor

  sql_executor
    → "success"         — query ran cleanly against the real database → result_analyzer
    → "retry"           — real DB rejected it, exec_retry_count < MAX → sql_generator
    → "failed"          — retry limit exhausted → END

  table_selector → retrieval_sufficiency
    → "ready"           — permitted selection → sql_generator
    → "retry"           — one concrete schema retry → table_selector
    → "clarify"         — genuine ambiguity → existing chat_node
    → "failed"          — operational/remaining insufficiency → END

  result_analyzer / chat_node
    → "export"          — an export was requested for THIS turn's result → export_tool
    → "none"            — no export requested, or the turn errored → END
"""

from __future__ import annotations

from typing import Literal
from app.modules.nl_query.intent.diagnostics import trace_router

from app.db.models.nl_query import ERROR_KIND_CRITIC_BLOCKED
from app.modules.nl_query.agent.state import (
    MAX_EXECUTION_RETRIES,
    MAX_SYNTAX_RETRIES,
    NLQueryState,
    SQL_INTENTS,
)


@trace_router
def route_intent(
    state: NLQueryState,
) -> Literal["sql_pipeline", "previous_result", "schema_exploration", "conversation"]:
    """
    Route after intent_classifier.

    `route` (the structured contract) wins when set — active mode. Otherwise the
    legacy single `intent` label decides, exactly as it always has.

    A schema question goes to the same node as the `@schema-exploration` token,
    so its answer does not depend on whether the user knew about the token.
    """
    route = state.get("route", "")
    if route:
        if route == "sql_query":
            return "sql_pipeline"
        if route == "previous_result_action":
            return "previous_result"
        if route == "schema_exploration":
            return "schema_exploration"
        return "conversation"   # conversational / clarification_required
    intent = state.get("intent", "data_retrieval")
    if intent in SQL_INTENTS:
        return "sql_pipeline"
    if intent == "schema_exploration":
        return "schema_exploration"
    return "conversation"


@trace_router
def route_after_turn_detection(
    state: NLQueryState,
) -> Literal["schema_exploration", "viz_only", "export_only", "conversation", "classify"]:
    """
    Route after export_detector_node, which now runs BEFORE classification so
    that turns with a certain outcome never pay for a classifier call.

    `export_format` may still be set for a COMBINED request ("show X and export
    it") — that turn is classified normally and route_export() exports its fresh
    result once the pipeline finishes.
    """
    # `@schema-exploration` in the message: a question ABOUT the schema, answered
    # from metadata by schema_exploration_node. Checked first because the token
    # is an explicit instruction from the user and must beat every heuristic
    # below — including viz/export detection, which may match words inside a
    # schema question ("which table holds the pdf export log?").
    if state.get("schema_exploration_mode"):
        return "schema_exploration"
    # A pure "re-draw the last result as a pie chart" follow-up. Checked BEFORE
    # export_only because a viz-only message names no export format, so the two
    # can never both be set.
    if state.get("viz_only"):
        return "viz_only"
    if state.get("export_only"):
        return "export_only"
    # Greeting or clarification decided without a model (active mode only).
    if state.get("route") in ("conversational", "clarification_required"):
        return "conversation"
    return "classify"


@trace_router
def route_question_resolution(state: NLQueryState) -> Literal["ready", "clarify"]:
    return "clarify" if state.get("route") == "clarification_required" else "ready"


@trace_router
def route_previous_result(
    state: NLQueryState,
) -> Literal["export", "sql_pipeline", "done"]:
    """Route after previous_result_node."""
    if state.get("export_only"):
        return "export"
    # The follow-up could not be answered from the stored rows (too large, or
    # the model reported it needs other data) — run a real query instead.
    if state.get("route") == "sql_query":
        return "sql_pipeline"
    return "done"


@trace_router
def route_export(
    state: NLQueryState,
) -> Literal["export", "none"]:
    """
    Route after result_analyzer/chat_node. Sends the turn's result to
    export_tool_node when an export was requested AND the turn actually
    produced something worth exporting.

    "Worth exporting" needed THREE conditions, not one. MEASURED IN PRODUCTION
    (2026-10-08): "Show me the distibution of active and resigned employees and
    build an excel report" arrived while the Ollama host was cold. The
    lightweight classifier timed out at 12,386 ms and the verifier at 30,014 ms,
    so the turn fell back to `clarification_required` and told the user "I
    couldn't reliably work out what you're asking." No SQL ever ran.

    This function then exported anyway, and the UI showed a Download Excel button
    under that apology — a 0-row file. The old guard only asked "did anything
    ERROR?", and a clarification is not an error: `export_format` was still
    "excel" from export_detector, `error_message` was empty, so it exported a
    turn that had produced nothing at all.

    A file offered beside "I don't understand you" is worse than no file: it
    reads as though the question WAS answered, and the user has to open it to
    discover otherwise.
    """
    if not state.get("export_format"):
        return "none"
    if state.get("error_message") or state.get("execution_error"):
        return "none"
    # Routes that answer with PROSE, never data. chat_node serves all three, and
    # it is chat_node's edge into this function that made the bug reachable.
    if state.get("route") in ("clarification_required", "conversational", "schema_exploration"):
        return "none"
    # The mechanical backstop, and the one that still holds in legacy/shadow mode
    # where `route` is never set. `columns` rather than `rows`: a query that ran
    # and legitimately matched nothing still has a result SHAPE and is worth
    # exporting as an empty sheet; a turn that never queried has neither.
    if not state.get("columns") and not state.get("rows"):
        return "none"
    return "export"


@trace_router
def route_table_selection(
    state: NLQueryState,
) -> Literal["has_tables", "no_tables"]:
    """Route after table_selector."""
    tables = state.get("selected_tables") or []
    if tables:
        return "has_tables"
    return "no_tables"


@trace_router
def route_after_retrieval_sufficiency(
    state: NLQueryState,
) -> Literal["ready", "retry", "clarify", "failed"]:
    """One schema retry uses the selector; clarification uses existing chat."""
    status=(state.get("retrieval_sufficiency") or {}).get("status")
    if status=="retry" and state.get("retrieval_retry_count")==1:
        return "retry"
    if status=="clarify" and state.get("route")=="clarification_required":
        return "clarify"
    if status=="failed" or state.get("error_message") or not state.get("selected_tables"):
        return "failed"
    return "ready"


@trace_router
def route_safety(
    state: NLQueryState,
) -> Literal["safe", "unsafe", "retry"]:
    """
    Route after safety_validator.

    error_message checked before the retry path — same pattern as
    route_syntax()/route_execution(): a genuine DML block sets error_message
    immediately (terminal, not retry-eligible), while an empty/unparseable
    completion leaves it unset until safety_validator_node's own
    MAX_SYNTAX_RETRIES budget (shared with syntax_validator's retry cycle)
    is exhausted.
    """
    if state.get("safety_passed"):
        return "safe"
    if state.get("error_message"):
        return "unsafe"
    return "retry"


@trace_router
def route_syntax(
    state: NLQueryState,
) -> Literal["valid", "retry", "failed"]:
    """
    Route after syntax_validator.

    error_message is checked BEFORE the retry-count check — mirrors
    route_execution()'s pattern. syntax_validator sets error_message
    directly (without incrementing retry_count) for a table-permission
    violation, since that's not retry-eligible: generating different SQL for
    the same question can't fix a permissions problem. Every other failure
    (syntax error, hallucinated column) leaves error_message unset while
    budget remains, so it still falls through to the normal retry check.
    """
    if state.get("syntax_passed"):
        return "valid"
    if state.get("error_message"):
        return "failed"
    retry_count = state.get("retry_count", 0)
    if retry_count < MAX_SYNTAX_RETRIES:
        return "retry"
    return "failed"


@trace_router
def route_execution(
    state: NLQueryState,
) -> Literal["success", "retry", "failed"]:
    """
    Route after sql_executor.

    execution_error is the per-attempt signal (cleared to "" on success by
    sql_executor_node). Unlike syntax_validator, sql_executor has a failure
    class that's NOT retry-eligible at all (NotImplementedError — an
    unsupported engine; retrying can't fix that) alongside the normal
    retry-eligible one (a real query rejection). Both set error_message when
    terminal, but only the retry-eligible one leaves it unset while budget
    remains — so checking error_message FIRST (not just the retry counter)
    is what correctly sends the non-retryable case straight to "failed"
    instead of wasting a retry attempt it was never going to use anyway.
    """
    if not state.get("execution_error"):
        # The query ran, but a JOIN matched nothing — one regeneration with the
        # join hint (sql_executor.empty_join_hint), then the empty result
        # stands. The hint is rewritten on every execution, so this cannot
        # loop.
        return "retry" if state.get("empty_result_hint") else "success"
    if state.get("error_message"):
        return "failed"
    retry_count = state.get("exec_retry_count", 0)
    if retry_count < MAX_EXECUTION_RETRIES:
        return "retry"
    return "failed"


@trace_router
def route_critic(
    state: NLQueryState,
) -> Literal["execute", "revise", "blocked"]:
    """
    Route after semantic_critic_node (V2).

    → "revise"  — the critic found a concrete, named defect and budget remains
                  → back to sql_generator with its feedback injected.
    → "blocked" — ONLY when an operator chose critic_fail_final_action="block"
                  and the concerns survived the one revision: the critic set
                  verdict "fail_final" + error_kind "critic_blocked" + an
                  error_message listing the concerns → END, nothing executed.
    → "execute" — everything else → sql_executor.

    "Everything else" deliberately includes all three skip states
    (skipped_simple / skipped_budget / skipped_error) as well as an explicit
    pass. The critic is an ADVISORY gate: it may improve a query, but it must
    never be able to prevent one from running by accident. "blocked" requires
    both an explicit opt-in setting and a completed review — a critic outage
    yields skipped_error, which still executes.
    """
    if state.get("critic_verdict") == "fail" and state.get("critic_feedback"):
        return "revise"
    if (state.get("critic_verdict") == "fail_final"
            and state.get("error_kind") == ERROR_KIND_CRITIC_BLOCKED):
        return "blocked"
    return "execute"


@trace_router
def route_requirements(state: NLQueryState) -> Literal["ready", "revise", "blocked"]:
    if state.get('requirements_verdict')=='blocked':return 'blocked'
    if state.get('requirements_verdict')=='revise':return 'revise'
    return 'ready'


@trace_router
def route_result_judge(state: NLQueryState) -> Literal["ready", "revise"]:
    return 'revise' if state.get('result_judge_verdict')=='revise' else 'ready'
