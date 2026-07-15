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
    → "unsafe"          — write operation found → END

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
) -> Literal["safe", "unsafe"]:
    """Route after safety_validator."""
    if state.get("safety_passed"):
        return "safe"
    return "unsafe"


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
