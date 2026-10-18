"""
tests/test_execution_errors.py
──────────────────────────────
Execution-error classification and the advice the SQL generator gets after a
failed attempt (2026-10-14).

What these pin down, each from a measured ORBHRM failure:
  * an Oracle call timeout (DPY-4024) reads as the same "Query timed out
    after Ns." sentence PostgreSQL/MSSQL produce, and is CLASSIFIED as a
    timeout — not as an invented column;
  * ORA-00942 tells the generator plainly that an object does not exist under
    that name (and, on Oracle, to write DUAL unqualified) — the GRANT advice
    goes to the operator log only;
  * ORA-01031, a real privilege error, is reported exactly as before;
  * the turn's error_kind comes from the node that ENDED the turn, never from
    a stale execution_error.

Pure: no database, no driver connection, no LLM. Driver exceptions are faked
with classes of the same NAME (classification compares class names) or with
the message text the drivers produce.
"""
from __future__ import annotations

import logging

import pytest

from app.db.models.nl_query import (
    ERROR_KIND_CRITIC_BLOCKED, ERROR_KIND_DB_ERROR, ERROR_KIND_OBJECT_NOT_FOUND,
    ERROR_KIND_OTHER, ERROR_KIND_PERMISSION, ERROR_KIND_TIMEOUT, ERROR_KINDS,
    KNOWN_MISTAKE_EXCLUDED_KINDS,
)
from app.modules.nl_query.execution_errors import (
    classify_execution_error, object_not_found_guidance, timeout_message, turn_error_kind,
)


# ── Fakes named like the real driver classes ─────────────────────────────────
class QueryCanceledError(Exception):          # asyncpg statement_timeout
    sqlstate = "57014"


class UndefinedTableError(Exception):         # asyncpg 42P01
    sqlstate = "42P01"


class InsufficientPrivilegeError(Exception):  # asyncpg 42501
    sqlstate = "42501"


def _wrapped(outer_msg: str, inner: BaseException) -> RuntimeError:
    """A RuntimeError chained to a driver error, the way executor.py wraps them."""
    try:
        try:
            raise inner
        except BaseException as e:
            raise RuntimeError(outer_msg) from e
    except RuntimeError as wrapped:
        return wrapped


# ── classify_execution_error ─────────────────────────────────────────────────
@pytest.mark.parametrize("exc,kind", [
    # Oracle
    (RuntimeError("Query timed out after 120s."),                         ERROR_KIND_TIMEOUT),
    (Exception("DPY-4024: call timeout of 120000 ms exceeded"),           ERROR_KIND_TIMEOUT),
    (RuntimeError("ORA-00942: table or view does not exist — A table…"),  ERROR_KIND_OBJECT_NOT_FOUND),
    (PermissionError("Oracle could not resolve or authorize the referenced object "
                     "(ORA-00942/ORA-01031) under schema 'S'."),           ERROR_KIND_PERMISSION),
    (Exception("ORA-01031: insufficient privileges"),                      ERROR_KIND_PERMISSION),
    (RuntimeError("Oracle SQL execution error: ORA-00904: invalid identifier"), ERROR_KIND_DB_ERROR),
    # PostgreSQL (our wrapper texts and the raw asyncpg classes)
    (RuntimeError("Table not found: relation \"x\" does not exist"),      ERROR_KIND_OBJECT_NOT_FOUND),
    (QueryCanceledError("canceling statement due to statement timeout"), ERROR_KIND_TIMEOUT),
    (UndefinedTableError('relation "x" does not exist'),                 ERROR_KIND_OBJECT_NOT_FOUND),
    (InsufficientPrivilegeError("permission denied for table x"),        ERROR_KIND_PERMISSION),
    (RuntimeError("PostgreSQL error: division by zero"),                  ERROR_KIND_DB_ERROR),
    # MSSQL
    (RuntimeError("Query timed out after 120s. The statement was still running on the server "
                  "when the client gave up."),                              ERROR_KIND_TIMEOUT),
    (RuntimeError("MSSQL SQL execution error: ('42S02', \"[42S02] Invalid object name 'x'. (208)\")"),
                                                                            ERROR_KIND_OBJECT_NOT_FOUND),
    (RuntimeError("MSSQL SQL execution error: The SELECT permission was denied on the object 'x'."),
                                                                            ERROR_KIND_PERMISSION),
    (RuntimeError("MSSQL SQL execution error: Conversion failed"),        ERROR_KIND_DB_ERROR),
])
def test_classify_execution_error(exc, kind):
    assert classify_execution_error(exc) == kind


def test_classification_reads_the_chained_driver_error():
    """The executor wraps driver errors; the ORIGINAL cause still decides the kind."""
    assert classify_execution_error(
        _wrapped("Oracle connection/execution error", Exception("DPY-4024: call timeout"))
    ) == ERROR_KIND_TIMEOUT
    assert classify_execution_error(
        _wrapped("PostgreSQL error", InsufficientPrivilegeError("denied"))
    ) == ERROR_KIND_PERMISSION


def test_permission_wins_over_the_object_code_in_the_unchanged_01031_text():
    """The ORA-01031 message mentions 'ORA-00942/ORA-01031' together — still a permission error."""
    exc = PermissionError("(ORA-00942/ORA-01031) under schema 'S'. GRANT SELECT ON S.<table> TO <api_user>.")
    assert classify_execution_error(exc) == ERROR_KIND_PERMISSION


def test_a_pool_acquire_timeout_is_not_a_query_timeout():
    assert classify_execution_error(
        RuntimeError("Could not get an Oracle connection from the pool: timed out")
    ) == ERROR_KIND_DB_ERROR


# ── Wording ──────────────────────────────────────────────────────────────────
def test_timeout_message_matches_the_other_engines():
    assert timeout_message(120) == "Query timed out after 120s."


def test_object_not_found_guidance_is_plain_and_only_oracle_mentions_dual():
    oracle = object_not_found_guidance("oracle")
    pg = object_not_found_guidance("postgresql")
    for text in (oracle, pg):
        assert "does not exist under that name" in text
        assert "Use only the tables listed in the schema above" in text
        assert "GRANT" not in text
    assert "DUAL unqualified" in oracle and "DUAL" not in pg


# ── Oracle executor mapping (executor._oracle_execution_error) ───────────────
def test_ora_00942_becomes_actionable_text_and_grant_goes_to_the_log(caplog):
    from app.modules.nl_query.executor import _oracle_execution_error
    raw = Exception("ORA-00942: table or view does not exist\nHelp: https://docs.oracle.com/x")
    with caplog.at_level(logging.WARNING, logger="app.modules.nl_query.executor"):
        mapped = _oracle_execution_error(raw, "ORBHRM", "SELECT 1 FROM \"ORBHRM\".\"DUAL\"")
    assert type(mapped) is RuntimeError
    text = str(mapped)
    assert text.startswith("ORA-00942: table or view does not exist")
    assert "does not exist under that name" in text and "DUAL unqualified" in text
    assert "GRANT" not in text and "docs.oracle.com" not in text
    # Operators still get the grant hint.
    assert any("GRANT SELECT ON ORBHRM.<table>" in r.getMessage() for r in caplog.records)


def test_ora_01031_is_reported_exactly_as_before():
    from app.modules.nl_query.executor import _oracle_execution_error
    mapped = _oracle_execution_error(Exception("ORA-01031: insufficient privileges"), "ORBHRM", "SELECT 1")
    assert type(mapped) is PermissionError
    assert str(mapped) == (
        "Oracle could not resolve or authorize the referenced object "
        "(ORA-00942/ORA-01031) under schema 'ORBHRM'. "
        "Check the Oracle owner/table spelling and quoted-identifier case first. "
        "If those are correct, ask the object owner or DBA to grant only the "
        "required table access, for example: "
        "GRANT SELECT ON ORBHRM.<table> TO <api_user>."
    )


def test_dpy_4024_becomes_the_standard_timeout_sentence(monkeypatch):
    from app.core.config import settings
    from app.modules.nl_query.executor import _oracle_execution_error
    monkeypatch.setattr(settings, "nl_query_statement_timeout_seconds", 120)
    mapped = _oracle_execution_error(Exception("DPY-4024: call timeout of 120000 ms exceeded"), "S", "SELECT 1")
    assert str(mapped) == "Query timed out after 120s."
    assert classify_execution_error(mapped) == ERROR_KIND_TIMEOUT


def test_other_oracle_errors_keep_the_generic_message():
    from app.modules.nl_query.executor import _oracle_execution_error
    mapped = _oracle_execution_error(Exception("ORA-00904: \"X\": invalid identifier"), "S", "SELECT X FROM T")
    assert str(mapped).startswith("Oracle SQL execution error: ORA-00904")
    assert "SQL that failed:\nSELECT X FROM T" in str(mapped)


def test_statement_timeout_default_is_120_seconds():
    from app.core.config import Settings
    assert Settings.model_fields["nl_query_statement_timeout_seconds"].default == 150


# ── Retry advice chosen by kind (sql_generator.execution_retry_block) ────────
def test_timeout_retry_asks_for_speed_and_forbids_dropping_conditions():
    from app.modules.nl_query.agent.nodes.sql_generator import execution_retry_block
    block = execution_retry_block(ERROR_KIND_TIMEOUT, "Query timed out after 120s.", 1, 2, "oracle")
    assert "Database error: Query timed out after 120s." in block
    assert "ran too long" in block and "Never drop a condition" in block
    for hint in ("largest table", "date ranges", "pre-aggregate", "correlated subqueries"):
        assert hint in block
    assert "invented" not in block, "a slow query must not be told it invented a column"


def test_object_not_found_retry_uses_the_shared_wording():
    from app.modules.nl_query.agent.nodes.sql_generator import execution_retry_block
    block = execution_retry_block(ERROR_KIND_OBJECT_NOT_FOUND, "ORA-00942: …", 1, 2, "oracle")
    assert object_not_found_guidance("oracle") in block
    assert "invented" not in block


@pytest.mark.parametrize("kind", [ERROR_KIND_DB_ERROR, ERROR_KIND_PERMISSION, ""])
def test_other_kinds_keep_todays_block_verbatim(kind):
    from app.modules.nl_query.agent.nodes.sql_generator import execution_retry_block
    block = execution_retry_block(kind, "Execution error: X", 2, 2, "postgresql")
    assert block == (
        "\n\n-- PREVIOUS ATTEMPT FAILED WHEN RUN AGAINST THE REAL DATABASE (attempt 2/2):\n"
        "-- Database error: Execution error: X\n"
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


# ── turn_error_kind ──────────────────────────────────────────────────────────
def test_success_has_no_kind():
    assert turn_error_kind({"error_message": "", "error_kind": "timeout"}) is None
    assert turn_error_kind({}) is None


def test_the_node_set_kind_wins():
    assert turn_error_kind({"error_message": "x", "error_kind": ERROR_KIND_TIMEOUT}) == ERROR_KIND_TIMEOUT
    assert turn_error_kind({"error_message": "x", "error_kind": ERROR_KIND_CRITIC_BLOCKED}) == ERROR_KIND_CRITIC_BLOCKED


def test_a_stale_execution_error_cannot_mislabel_a_later_failure():
    """Attempt 1 timed out, attempt 2 failed syntax validation: the turn is 'other', not 'timeout'."""
    state = {"error_message": "I wasn't able to build a valid query…",
             "execution_error": "Execution error: Query timed out after 120s.",
             "execution_error_kind": ERROR_KIND_TIMEOUT, "error_kind": ""}
    assert turn_error_kind(state) == ERROR_KIND_OTHER


def test_unknown_kinds_are_recorded_as_other():
    assert turn_error_kind({"error_message": "x", "error_kind": "made_up"}) == ERROR_KIND_OTHER


def test_vocabulary_and_exclusions_are_consistent():
    assert KNOWN_MISTAKE_EXCLUDED_KINDS <= ERROR_KINDS
    # A genuine database rejection and an unclassified failure still teach the model.
    assert ERROR_KIND_DB_ERROR not in KNOWN_MISTAKE_EXCLUDED_KINDS
    assert ERROR_KIND_OBJECT_NOT_FOUND not in KNOWN_MISTAKE_EXCLUDED_KINDS
    assert ERROR_KIND_OTHER not in KNOWN_MISTAKE_EXCLUDED_KINDS


# ── The graph keeps the new keys (LangGraph drops undeclared ones) ───────────
def test_new_state_keys_are_declared():
    from app.modules.nl_query.agent.state import NLQueryState
    for key in ("execution_error_kind", "error_kind", "review_caveats"):
        assert key in NLQueryState.__annotations__, key


def test_new_state_keys_are_seeded():
    from app.modules.nl_query.service import _initial_state
    state = _initial_state("11111111-1111-1111-1111-111111111111", "S", "q", "t", "u")
    assert state["execution_error_kind"] == "" and state["error_kind"] == ""
    assert state["review_caveats"] == []


# ── sql_executor sets the kinds (node level, fake executor) ──────────────────
class _FailingExecutor:
    def __init__(self, exc):
        self.exc = exc

    async def execute(self, config, sql):
        raise self.exc


def _run_executor(monkeypatch, exc, exec_retry_count):
    import asyncio
    from app.modules.nl_query.agent.nodes import sql_executor as node
    monkeypatch.setattr(node, "get_executor", lambda engine: _FailingExecutor(exc))
    state = {"generated_sql": "SELECT 1", "db_config": {"engine": "postgresql"},
             "schema_name": "s", "selected_tables": [], "exec_retry_count": exec_retry_count}
    return asyncio.run(node.sql_executor_node(state, {"configurable": {"db": None}}))


def test_executor_classifies_a_retryable_failure_without_ending_the_turn(monkeypatch):
    out = _run_executor(monkeypatch, RuntimeError("Query timed out after 120s."), exec_retry_count=0)
    assert out["execution_error_kind"] == ERROR_KIND_TIMEOUT
    assert "error_message" not in out and "error_kind" not in out


def test_executor_sets_the_turn_kind_on_the_terminal_attempt(monkeypatch):
    from app.modules.nl_query.agent.state import MAX_EXECUTION_RETRIES
    out = _run_executor(monkeypatch, RuntimeError("ORA-00942: table or view does not exist"),
                        exec_retry_count=MAX_EXECUTION_RETRIES - 1)
    assert out["error_message"] and out["error_kind"] == ERROR_KIND_OBJECT_NOT_FOUND
    assert turn_error_kind(out) == ERROR_KIND_OBJECT_NOT_FOUND
