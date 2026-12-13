"""
nl_query/execution_errors.py
────────────────────────────
One place that answers two questions:

  1. WHY did this target-database execution fail?  (classify_execution_error)
  2. What kind of failure ENDED this turn?          (turn_error_kind)

Why this module exists
──────────────────────
Before it, every execution failure looked the same to the rest of the
pipeline — `execution_error = f"Execution error: {exc}"` — and three things
went wrong on real ORBHRM attendance questions because of it:

  * a statement that simply ran out of time got the "you invented a column /
    referenced it on the wrong table" retry advice (sql_generator.py), so the
    model rewrote correct logic instead of making a slow query faster;
  * ORA-00942 ("table or view does not exist") was reported as a missing
    SELECT grant, when the real cause was the model qualifying Oracle's DUAL
    with the application schema;
  * nl_query_history could not tell a timeout or a cancellation apart from a
    genuine logic mistake, so known_mistakes.py taught future prompts to
    "avoid" queries that were merely slow.

Placement — deliberately NOT inside the `executors/` package. Its __init__
imports every engine adapter, and each adapter imports back from executor.py;
executor.py importing from that package at module level would therefore
create an import cycle that only shows up depending on which module a process
happens to import first.

Pure functions only — no database, no driver connection — so every branch is
unit-testable with plain exception objects (tests/test_execution_errors.py).
"""

from __future__ import annotations

from typing import Any, Iterator, Mapping

from app.db.models.nl_query import (
    ERROR_KIND_DB_ERROR,
    ERROR_KIND_OBJECT_NOT_FOUND,
    ERROR_KIND_OTHER,
    ERROR_KIND_PERMISSION,
    ERROR_KIND_TIMEOUT,
    ERROR_KINDS,
)


# ── User/model-facing wording, defined once ──────────────────────────────────

def timeout_message(seconds: int | float) -> str:
    """
    The one timeout sentence. PostgreSQL and MSSQL already produced exactly
    this wording; Oracle's driver raised a bare "DPY-4024: call timeout of N ms
    exceeded" instead, which nothing downstream recognised as a timeout.
    """
    return f"Query timed out after {seconds}s."


def object_not_found_guidance(engine: str | None) -> str:
    """
    What the SQL generator is told after a "table or view does not exist".

    Used twice — as the executor's error text (so it reaches the model as the
    `Database error:` line) and as the body of the object-not-found retry
    block in sql_generator.py — so the two can never drift apart.

    The DUAL clause is Oracle-only because the failure it explains is
    Oracle-only: the DDL shows every table as `schema."TABLE"`, a model
    reasonably copies that style onto `DUAL`, and `"SCHEMA"."DUAL"` does not
    exist (DUAL is a SYS object reached through a public synonym).
    """
    text = ("A table or view referenced in FROM does not exist under that name. "
            "Use only the tables listed in the schema above")
    if (engine or "").lower() == "oracle":
        return text + ", and write Oracle's DUAL unqualified (FROM DUAL)."
    return text + "."


# ── Classification ───────────────────────────────────────────────────────────
#
# Matched case-insensitively against the text of every exception in the
# chain. The executor wraps driver errors in RuntimeError/PermissionError, so
# the WRAPPER's text (our own wording, e.g. "Query timed out after 120s.") and
# the ORIGINAL driver exception (kept as __cause__/__context__) are both
# inspected — whichever carries the evidence.
_TIMEOUT_MARKERS = (
    "query timed out after",     # our own wording (PostgreSQL, MSSQL, Oracle after normalisation)
    "dpy-4024",                  # python-oracledb thin: call timeout exceeded
    "query timeout expired",     # pyodbc / SQL Server HYT00
)
_PERMISSION_MARKERS = (
    "ora-01031",                 # Oracle: insufficient privileges
    "permission denied for",     # PostgreSQL
    "permission was denied",     # SQL Server error 229
)
_NOT_FOUND_MARKERS = (
    "ora-00942",                 # Oracle: table or view does not exist
    "table not found:",          # our PostgreSQL wrapper for UndefinedTableError
    "invalid object name",       # SQL Server error 208
    "42s02",                     # ODBC SQLSTATE: base table or view not found
    "table_or_view_not_found",   # Spark SQL error class
)
# Driver exception CLASS names, compared by name so this module never has to
# import asyncpg/oracledb/pyodbc (and a test can fake them with a subclass).
_TIMEOUT_TYPES    = frozenset({"QueryCanceledError"})
_PERMISSION_TYPES = frozenset({"InsufficientPrivilegeError"})
_NOT_FOUND_TYPES  = frozenset({"UndefinedTableError"})
# PostgreSQL SQLSTATEs (asyncpg exposes `.sqlstate`).
_TIMEOUT_SQLSTATES    = frozenset({"57014"})   # query_canceled (statement_timeout)
_PERMISSION_SQLSTATES = frozenset({"42501"})   # insufficient_privilege
_NOT_FOUND_SQLSTATES  = frozenset({"42P01"})   # undefined_table

# How far down __cause__/__context__ to look. The executor adds at most one or
# two wrappers; the bound only protects against a pathological cycle.
_CHAIN_LIMIT = 6


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    """`exc` followed by its causes, de-duplicated and bounded."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(seen) < _CHAIN_LIMIT:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def classify_execution_error(exc: BaseException) -> str:
    """
    One of "timeout" | "permission" | "object_not_found" | "db_error".

    Order matters, and is per exception in the chain:
      1. timeout first — a cancelled statement can carry other codes in its
         text, but "it ran too long" is the actionable fact;
      2. permission before object-not-found — the unchanged ORA-01031 message
         mentions "ORA-00942/ORA-01031" together, and a real privilege error
         must not be mistaken for a missing table;
      3. object-not-found.
    Anything else is a generic database rejection ("db_error").
    """
    for e in _exception_chain(exc):
        name = type(e).__name__
        text = str(e).lower()
        state = str(getattr(e, "sqlstate", "") or "").upper()
        if (name in _TIMEOUT_TYPES or state in _TIMEOUT_SQLSTATES
                or any(m in text for m in _TIMEOUT_MARKERS)):
            return ERROR_KIND_TIMEOUT
        if (isinstance(e, PermissionError) or name in _PERMISSION_TYPES
                or state in _PERMISSION_SQLSTATES
                or any(m in text for m in _PERMISSION_MARKERS)):
            return ERROR_KIND_PERMISSION
        if (name in _NOT_FOUND_TYPES or state in _NOT_FOUND_SQLSTATES
                or any(m in text for m in _NOT_FOUND_MARKERS)):
            return ERROR_KIND_OBJECT_NOT_FOUND
    return ERROR_KIND_DB_ERROR


def turn_error_kind(state: Mapping[str, Any]) -> str | None:
    """
    The value to persist in nl_query_history.error_kind for a finished turn.

      * None when the turn did not fail (no error_message) — success rows keep
        a NULL kind, exactly like every row written before migration 0023.
      * the node-set `error_kind` when it is a known kind: sql_executor sets
        it on the attempt that ends the turn, and the semantic critic sets
        "critic_blocked". Reading the node's own verdict — rather than
        re-deriving it from `execution_error` — matters: execution_error is
        only rewritten when sql_executor runs, so a timeout on attempt 1
        followed by a syntax failure on attempt 2 would otherwise be
        mislabelled "timeout" and wrongly hidden from known mistakes.
      * "other" for every remaining failure (syntax, safety, governance, no
        tables, ...) — those still teach the model something.
    """
    if not str(state.get("error_message") or "").strip():
        return None
    kind = state.get("error_kind") or ""
    return kind if kind in ERROR_KINDS else ERROR_KIND_OTHER
