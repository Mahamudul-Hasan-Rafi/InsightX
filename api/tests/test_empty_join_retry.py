"""
tests/test_empty_join_retry.py
───────────────────────────────
"Which division had the most late arrivals in May 2023?" generated the right
composite-code join plus an invented extra condition — cm."PYCOMCDE" =
a."PYCOMCDE" — between two columns that only share a name. PYCODMAS carries
company codes '999'/'0', PYATNYER carries '200', so the join matched nothing
and the user was told no division was found, for a month containing 563 late
arrivals.

Zero rows out of a JOINED query now buys exactly one regeneration with the
cause named.
"""
from __future__ import annotations

import inspect

import pytest

from app.modules.nl_query.agent.edges import route_execution
from app.modules.nl_query.agent.nodes import sql_executor as ex
from app.modules.nl_query.agent.nodes import sql_generator as gen
from app.modules.nl_query.agent.state import MAX_EMPTY_JOIN_RETRIES

JOINED = ('SELECT cm."PYCODDES", COUNT(*) FROM ORBHRM."PYATNYER" a '
          'JOIN ORBHRM."PYCODMAS" cm ON cm."PYCOMCDE" = a."PYCOMCDE" '
          'WHERE a."PYLATEFL" = 1 GROUP BY cm."PYCODDES"')
PLAIN = 'SELECT COUNT(*) FROM ORBHRM."PYATNYER" WHERE "PYLATEFL" = 1'


def test_an_empty_joined_result_earns_one_retry():
    hint = ex.empty_join_hint(JOINED, row_count=0, retries_used=0)
    assert "matched ZERO rows" in hint
    assert "merely share a name" in hint          # names the measured cause


def test_the_budget_is_one():
    assert MAX_EMPTY_JOIN_RETRIES == 1
    assert ex.empty_join_hint(JOINED, 0, MAX_EMPTY_JOIN_RETRIES) == ""


def test_a_genuinely_empty_result_is_still_reachable():
    """Second attempt, still nothing: the data really is empty — accept it."""
    assert ex.empty_join_hint(JOINED, 0, 1) == ""


@pytest.mark.parametrize("sql, rows", [
    (JOINED, 12),        # rows came back — nothing to explain
    (PLAIN, 0),          # no join, so the join cannot be the cause
    ("", 0),
    (None, 0),
])
def test_no_retry_when_the_join_cannot_be_the_cause(sql, rows):
    assert ex.empty_join_hint(sql, rows, 0) == ""


@pytest.mark.parametrize("sql", [
    'SELECT * FROM a LEFT JOIN b ON a.id = b.id',
    'SELECT * FROM a INNER JOIN b ON a.id = b.id',
    'select * from a join b on a.id = b.id',
])
def test_every_join_spelling_counts(sql):
    assert ex.empty_join_hint(sql, 0, 0) != ""


def test_a_column_named_like_join_is_not_a_join():
    assert ex.empty_join_hint('SELECT "JOINDATE" FROM emp WHERE x = 1', 0, 0) == ""


# ── Routing ──────────────────────────────────────────────────────────────────
def test_the_hint_routes_back_to_the_generator():
    assert route_execution({"empty_result_hint": ex._EMPTY_JOIN_HINT}) == "retry"


def test_no_hint_is_still_a_success():
    assert route_execution({"empty_result_hint": "", "row_count": 0}) == "success"


def test_a_real_execution_error_still_wins():
    """The existing error cycle is untouched — and its terminal case too."""
    assert route_execution({"execution_error": "ORA-00904"}) == "retry"
    assert route_execution({"execution_error": "ORA-00904", "error_message": "gave up"}) == "failed"


# ── The pieces are wired together ────────────────────────────────────────────
def test_the_executor_always_rewrites_the_hint():
    """Written on every execution, so a stale hint cannot loop the retry."""
    src = inspect.getsource(ex.sql_executor_node)
    assert '"empty_result_hint":      hint' in src
    assert '"empty_join_retry_count": empty_join_retries + (1 if hint else 0)' in src


def test_the_generator_feeds_the_hint_back():
    src = inspect.getsource(gen.sql_generator_node)
    assert "empty_result_hint" in src
    assert "PREVIOUS ATTEMPT RETURNED NO ROWS" in src
    # The model must be free to conclude the data really is empty.
    assert "return the same query" in src
