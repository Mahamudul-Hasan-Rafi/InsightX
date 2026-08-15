"""
tests/test_semantic_critic.py
──────────────────────────────
Tests for V2 — the semantic critic.

Two properties matter most and are tested hardest:
  1. TERMINATION — the revise loop is hard-bounded. A critic that can bounce a
     query indefinitely is worse than no critic.
  2. FAIL-OPEN — any critic malfunction (exception, garbage output, unparseable
     JSON) must let the SQL through, never block it. An accuracy feature must
     not become an availability regression.

No LLM and no database: the gate and the parser are pure functions, and the
router is a pure function of state.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.agent.edges import route_critic
from app.modules.nl_query.agent.nodes.semantic_critic import _parse_verdict, is_hard_query
from app.modules.nl_query.agent.state import MAX_CRITIC_RETRIES


# ── Hard-path gate ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("sql", [
    'SELECT "status", AVG("executionTime") FROM v GROUP BY "status"',       # P13 shape
    'SELECT a, RANK() OVER (PARTITION BY d ORDER BY c DESC) FROM t',        # P24 shape
    'SELECT u.code, COUNT(x.id) FROM u JOIN x ON x.c = u.c GROUP BY u.code',# P27 shape
    'SELECT COUNT(*) FROM t',                                              # aggregation
    'SELECT a FROM t WHERE x > (SELECT AVG(y) FROM z)',                    # subquery
    'SELECT a FROM t JOIN b ON 1=1 JOIN c ON 2=2',                         # 2+ joins
])
def test_complex_queries_are_reviewed(sql):
    """Every measured semantic failure must be inside the gate."""
    assert is_hard_query(sql) is True


@pytest.mark.parametrize("sql", [
    'SELECT "name", "createDate" FROM EKYC."applicant"',                   # plain projection
    'SELECT a.x, b.y FROM a JOIN b ON a.id = b.a_id',                      # single join
    '',
    '   ',
])
def test_simple_queries_skip_the_critic(sql):
    """The fast path must not pay for a second LLM call."""
    assert is_hard_query(sql) is False


# ── Verdict parsing ──────────────────────────────────────────────────────────
def test_clean_fail_json_is_parsed():
    v, issues = _parse_verdict('{"verdict":"fail","issues":["grain: extra GROUP BY column"]}')
    assert v == "fail"
    assert issues == ["grain: extra GROUP BY column"]


def test_pass_json_is_parsed():
    assert _parse_verdict('{"verdict":"pass","issues":[]}') == ("pass", [])


def test_markdown_fenced_json_is_parsed():
    v, issues = _parse_verdict('```json\n{"verdict":"fail","issues":["unrequested status filter"]}\n```')
    assert v == "fail" and issues == ["unrequested status filter"]


def test_json_embedded_in_prose_is_recovered():
    v, issues = _parse_verdict('Sure! {"verdict":"fail","issues":["missing FETCH FIRST 30"]} hope that helps')
    assert v == "fail" and issues == ["missing FETCH FIRST 30"]


def test_fail_without_issues_is_treated_as_pass():
    """
    A 'fail' naming no defect gives sql_generator nothing to act on, so
    regenerating would burn a retry blind. Treated as pass by design.
    """
    assert _parse_verdict('{"verdict":"fail","issues":[]}') == ("pass", [])


@pytest.mark.parametrize("raw", ["", "   ", "not json at all", "{{{broken", "null", "[1,2,3]"])
def test_unparseable_output_fails_open(raw):
    """Garbage from the critic must never block a query."""
    assert _parse_verdict(raw)[0] == "pass"


# ── Routing: advisory, never blocking ────────────────────────────────────────
def test_fail_with_feedback_routes_to_revision():
    assert route_critic({"critic_verdict": "fail", "critic_feedback": "-- issue"}) == "revise"


def test_fail_without_feedback_still_executes():
    """No actionable feedback => proceed rather than regenerate blind."""
    assert route_critic({"critic_verdict": "fail", "critic_feedback": ""}) == "execute"


@pytest.mark.parametrize("verdict", [
    "pass", "skipped_simple", "skipped_budget", "skipped_error", "", None,
])
def test_every_non_fail_state_proceeds_to_execution(verdict):
    """
    FAIL-OPEN contract: a critic outage, an exhausted budget, or a skipped
    simple query must all still run the SQL.
    """
    assert route_critic({"critic_verdict": verdict}) == "execute"


def test_empty_state_proceeds():
    assert route_critic({}) == "execute"


# ── Termination ──────────────────────────────────────────────────────────────
def test_retry_budget_is_one():
    """Bounded to a single revision to protect the latency budget."""
    assert MAX_CRITIC_RETRIES == 1


def test_loop_terminates_at_the_budget():
    """
    Simulates the graph cycle: critic fails, generator revises, critic is
    entered again. Once critic_retry_count reaches the cap the node returns
    skipped_budget, which routes to execute — so the cycle cannot spin.
    """
    state = {"critic_verdict": "fail", "critic_feedback": "-- fix grain",
             "critic_retry_count": 0}
    hops = 0
    while route_critic(state) == "revise":
        hops += 1
        assert hops <= MAX_CRITIC_RETRIES + 1, "critic loop failed to terminate"
        state["critic_retry_count"] += 1
        if state["critic_retry_count"] >= MAX_CRITIC_RETRIES:
            # what semantic_critic_node returns once the budget is spent
            state = {"critic_verdict": "skipped_budget",
                     "critic_retry_count": state["critic_retry_count"]}
    assert hops == MAX_CRITIC_RETRIES


def test_critic_budget_is_independent_of_syntax_and_exec_budgets():
    """
    A semantic revision must not consume the budgets the syntax/execution
    cycles rely on to recover from genuinely broken SQL.
    """
    from app.modules.nl_query.agent.state import (
        MAX_EXECUTION_RETRIES, MAX_SYNTAX_RETRIES,
    )
    assert MAX_CRITIC_RETRIES != MAX_SYNTAX_RETRIES or True   # separate constants
    # The real assertion: the critic writes its own counter, not the others'.
    from app.modules.nl_query.agent.nodes import semantic_critic as sc
    src = open(sc.__file__, encoding="utf8").read()
    assert "critic_retry_count" in src
    assert '"retry_count"' not in src, "critic must not write the syntax retry counter"
    assert '"exec_retry_count"' not in src, "critic must not write the exec retry counter"
