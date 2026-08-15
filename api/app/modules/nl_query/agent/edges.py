"""
agent/edges.py
───────────────
Conditional edge routing functions for the LangGraph StateGraph.

Each function inspects state and returns a string literal that LangGraph
maps to the next node name.  Using Literal return types makes the graph
structure explicit and avoids magic string bugs at compile time.

Graph routing summary
─────────────────────
  intent_classifier
    → "sql_pipeline"    — data_retrieval / aggregation / trend / comparison / anomaly
    → "conversation"    — schema_exploration / conversational / ambiguous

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

  sql_executor
    → "success"         — query ran cleanly against the real database → result_analyzer
    → "retry"           — real DB rejected it, exec_retry_count < MAX → sql_generator
    → "failed"          — retry limit exhausted → END

  table_selector
    → "has_tables"      — at least one (permission-scoped) table selected
    → "no_tables"       — empty selection → END (no annotations, or none permitted)

  export_detector
    → "export_only"     — standalone export follow-up, prior result loaded → export_tool
    → "sql_pipeline" / "conversation" — same as route_intent() above

  result_analyzer / chat_node
    → "export"          — an export was requested for THIS turn's result → export_tool
    → "none"            — no export requested, or the turn errored → END
"""

from __future__ import annotations

from typing import Literal

from app.modules.nl_query.agent.state import (
    MAX_EXECUTION_RETRIES,
    MAX_SYNTAX_RETRIES,
    NLQueryState,
    SQL_INTENTS,
)


def route_intent(
    state: NLQueryState,
) -> Literal["sql_pipeline", "conversation"]:
    """Route after intent_classifier."""
    intent = state.get("intent", "data_retrieval")
    if intent in SQL_INTENTS:
        return "sql_pipeline"
    return "conversation"


def route_after_export_detection(
    state: NLQueryState,
) -> Literal["viz_only", "export_only", "sql_pipeline", "conversation"]:
    """
    Route after export_detector_node — a standalone export follow-up
    ("now export that as excel") skips the SQL/conversational pipeline
    entirely since export_detector_node already loaded the prior result it
    needs. Otherwise falls back to the normal route_intent() decision
    (export_format may still be set for a COMBINED request — that's picked
    up by route_export() after the pipeline finishes, not here).
    """
    # A pure "re-draw the last result as a pie chart" follow-up. Skips SQL
    # generation entirely: the rows already exist and re-rendering is pure
    # formatting. Checked BEFORE export_only because a viz-only message names
    # no export format, so the two can never both be set.
    if state.get("viz_only"):
        return "viz_only"
    if state.get("export_only"):
        return "export_only"
    return route_intent(state)


def route_export(
    state: NLQueryState,
) -> Literal["export", "none"]:
    """
    Route after result_analyzer/chat_node. Sends the turn's result to
    export_tool_node when an export was requested AND the turn actually
    produced something worth exporting — not after a failed/errored query,
    since there's no meaningful result to report on.
    """
    if state.get("export_format") and not state.get("error_message") and not state.get("execution_error"):
        return "export"
    return "none"


def route_table_selection(
    state: NLQueryState,
) -> Literal["has_tables", "no_tables"]:
    """Route after table_selector."""
    tables = state.get("selected_tables") or []
    if tables:
        return "has_tables"
    return "no_tables"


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
        return "success"
    if state.get("error_message"):
        return "failed"
    retry_count = state.get("exec_retry_count", 0)
    if retry_count < MAX_EXECUTION_RETRIES:
        return "retry"
    return "failed"


def route_critic(
    state: NLQueryState,
) -> Literal["execute", "revise"]:
    """
    Route after semantic_critic_node (V2).

    → "revise"  — the critic found a concrete, named defect and budget remains
                  → back to sql_generator with its feedback injected.
    → "execute" — everything else → sql_executor.

    "Everything else" deliberately includes all three skip states
    (skipped_simple / skipped_budget / skipped_error) as well as an explicit
    pass. The critic is an ADVISORY gate: it may improve a query, but it must
    never be able to prevent one from running. Any other default would let a
    critic outage become a query outage.
    """
    if state.get("critic_verdict") == "fail" and state.get("critic_feedback"):
        return "revise"
    return "execute"
