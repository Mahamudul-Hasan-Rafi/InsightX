"""
agent/nodes/safety_validator.py
────────────────────────────────
First validation gate — guards against write operations (DML).

What this node actually does
────────────────────────────
A single fast regex pre-check for DML keywords (INSERT / UPDATE / DELETE /
DROP …), reusing `_DML_RE` from sql_validator so there is one definition of
"what counts as a write".

This docstring previously claimed a second step — "sqlglot AST walk for
write-operation expression nodes (defence-in-depth)". That was never true of
THIS node: it has no parser and no AST walk. The AST walk is real, but it
lives downstream in `syntax_validator_node` → `sql_validator.validate_sql`.
Corrected because a security docstring that overstates its coverage is worse
than none — it invites the next reader to assume a layer that isn't there.

So the real defence stack is: this regex → validate_sql's regex + sqlglot AST
walk → the database-enforced read-only transaction in executor.py (all three
engines) → and, the only guarantee independent of all of the above, a
read-only database user on the datasource itself.

If the SQL contains any write operation, safety_passed is set to False and
error_message is populated immediately (terminal, not retry-eligible — a
DML block is a policy violation, not something different SQL for the same
question can fix). The conditional edge in edges.py routes straight to END.

An EMPTY or unparseable completion, by contrast, is treated as the same
class of "model produced unusable output, try again" problem that
syntax_validator's retry cycle already handles for grammar errors — it
shares that same retry_count/syntax_error budget (MAX_SYNTAX_RETRIES) via
_retry_or_fail() below, rather than failing the whole request on the first
empty response. See sql_generator.py's stop-sequence comment for why the
SQL LLM can return genuinely empty output on the very first attempt.

This node intentionally does NOT do syntax validation — that is syntax_validator's job.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.modules.nl_query.agent.state import MAX_SYNTAX_RETRIES, NLQueryState
from app.modules.nl_query.sql_validator import (
    ValidationResult,
    _DML_RE,
    extract_sql_from_llm_output,
    strip_string_literals,
)

logger = logging.getLogger(__name__)


def _retry_or_fail(
    retries: int, *, safety_reason: str, syntax_error: str, terminal_message: str,
) -> dict[str, Any]:
    """
    Shared by the empty-output and unextractable-output branches below.

    Mirrors syntax_validator_node's own retry-budget pattern exactly: bump
    retry_count and stash a self-correction hint in syntax_error (which
    sql_generator_node already injects into the retry prompt — no changes
    needed there), and only set error_message — the terminal signal
    route_safety() checks for — once the shared MAX_SYNTAX_RETRIES budget is
    exhausted.
    """
    new_retries = retries + 1
    update: dict[str, Any] = {
        "safety_passed": False,
        "safety_reason":  safety_reason,
        "retry_count":    new_retries,
        "syntax_error":   syntax_error,
    }
    if new_retries >= MAX_SYNTAX_RETRIES:
        update["error_message"] = terminal_message
    return update


async def safety_validator_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — DML safety check, plus a retry-eligible empty/
    unparseable-output guard.

    Sets safety_passed=True/False and safety_reason.
    Downstream syntax_validator handles syntax parsing.
    """
    raw_sql = state.get("generated_sql", "")
    retries = state.get("retry_count", 0)

    if not raw_sql:
        logger.warning("SQL generator returned empty output (attempt %d).", retries + 1)
        return _retry_or_fail(
            retries,
            safety_reason="SQL generator returned empty output.",
            syntax_error=(
                "Your previous response was completely empty. You MUST output "
                "a complete SQL SELECT statement — do not stop before writing it."
            ),
            terminal_message="No SQL was generated.",
        )

    # Extract the SQL from raw LLM output (handles markdown fences, preamble)
    sql = extract_sql_from_llm_output(raw_sql)

    if not sql:
        logger.warning(
            "Could not extract SQL from model output (attempt %d): %.120s",
            retries + 1, raw_sql,
        )
        return _retry_or_fail(
            retries,
            safety_reason="Could not extract a SQL statement from model output.",
            syntax_error=(
                "Your previous response didn't contain a recognisable SQL "
                "statement. Output ONLY the SQL query, with no other text."
            ),
            terminal_message="LLM returned no recognisable SQL statement.",
        )

    # Fast DML keyword check. Runs on a literal-stripped copy so a value
    # like WHERE action = 'DELETE' is not mistaken for a write — this block
    # is TERMINAL (route_safety sends a match straight to END with no
    # retry), so a false positive made the question permanently
    # unanswerable. See strip_string_literals() for why this does not
    # weaken the guard.
    match = _DML_RE.search(strip_string_literals(sql))
    if match:
        keyword = match.group().upper()
        reason = (
            f"Write operation '{keyword}' detected. "
            "Only view operations are permitted in this application."
        )
        logger.warning("Safety block: %s in SQL: %.120s", keyword, sql)
        return {
            "safety_passed": False,
            "safety_reason": reason,
            "error_message": reason,
        }

    logger.debug("Safety check passed for: %.80s", sql)
    return {"safety_passed": True, "safety_reason": ""}
