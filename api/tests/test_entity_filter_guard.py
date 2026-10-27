"""
tests/test_entity_filter_guard.py
──────────────────────────────────
The single-record filter guards (sql_validator.inherited_entity_filters, the
entity excuse in dropped_filters, and the critic's V2b check). Pure — no model,
no database.

Every case is one of the two failure directions:
  LEAK  a record filter copied into a population question (the 000041 bug);
  LOSS  a filter the follow-up still needs, dropped (the June-without-2023 bug).
A fix for one must never re-open the other.
"""
from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.modules.nl_query.agent.nodes import semantic_critic
from app.modules.nl_query.sql_validator import (
    asks_about_a_population, dropped_filters, entity_filters, inherited_entity_filters,
)

ONE_EMP = "SELECT * FROM ORBHRM.PYEMPMAS WHERE PYEMPCDE = '000041'"
STATUS_FOR_ONE = ("SELECT PYSTATUS, COUNT(*) FROM ORBHRM.PYEMPMAS "
                  "WHERE PYEMPCDE = '000041' GROUP BY PYSTATUS")
STATUS_FOR_ALL = "SELECT PYSTATUS, COUNT(*) FROM ORBHRM.PYEMPMAS GROUP BY PYSTATUS"
WORKFORCE_Q = "give me distribution of active and resigned employees"


# ── What counts as a single-record filter ────────────────────────────────────
@pytest.mark.parametrize("sql, expected", [
    (ONE_EMP, {"PYEMPCDE": {"000041"}}),
    ("SELECT 1 FROM T WHERE PYEMPCDE IN ('000041', '000323')", {"PYEMPCDE": {"000041", "000323"}}),
    ("SELECT 1 FROM T WHERE UPPER(PYEMPNAM) LIKE '%KARIM%'", {"PYEMPNAM": {"%KARIM%"}}),
    # NOT record filters: dates, flags, short status codes, categories.
    ("SELECT 1 FROM T WHERE PYATNDTE >= DATE '2023-05-01'", {}),
    ("SELECT 1 FROM T WHERE PYLATEFL = 1", {}),
    ("SELECT 1 FROM T WHERE PYSTATUS = 'A'", {}),
    ("SELECT 1 FROM T WHERE PYHDRCDE = 'DV'", {}),
])
def test_entity_filters(sql, expected):
    assert entity_filters(sql) == expected


def test_unparseable_sql_fails_open():
    assert entity_filters("SELECT FROM WHERE ((") is None
    assert inherited_entity_filters(ONE_EMP, "SELECT FROM WHERE ((", WORKFORCE_Q) == []


@pytest.mark.parametrize("question, population", [
    (WORKFORCE_Q, True),
    ("How many employees are there in each designation?", True),
    ("Which division has the most employees?", True),
    ("what about his division?", False),           # back-reference wins
    ("how many employees report to him?", False),  # still about him
    ("what is the salary?", False),                # elliptical, about the same record
    ("show his attendance by month", False),
    ("and in June?", False),
])
def test_population_detection(question, population):
    assert asks_about_a_population(question) is population


# ── LEAK direction ───────────────────────────────────────────────────────────
def test_the_production_leak_is_flagged():
    assert inherited_entity_filters(ONE_EMP, STATUS_FOR_ONE, WORKFORCE_Q) == ["PYEMPCDE = 000041"]


def test_a_follow_up_about_the_same_person_is_not_flagged():
    assert inherited_entity_filters(ONE_EMP, STATUS_FOR_ONE, "what about his division?") == []


def test_a_record_the_user_names_again_is_not_flagged():
    q = "how many employees share a division with 000041?"
    assert inherited_entity_filters(ONE_EMP, STATUS_FOR_ONE, q) == []


def test_a_correctly_widened_query_is_not_flagged():
    assert inherited_entity_filters(ONE_EMP, STATUS_FOR_ALL, WORKFORCE_Q) == []


@pytest.mark.parametrize("column", ["PYCOMCDE", "TENANT_ID", "COMPANY_CODE", "ORG_ID"])
def test_shared_scope_is_not_a_single_record_filter_and_its_loss_is_protected(column):
    previous = f"SELECT * FROM T WHERE {column} = '200'"
    assert entity_filters(previous) == {}
    assert inherited_entity_filters(previous, previous, "Show all employees with their division") == []
    assert dropped_filters(previous, "SELECT * FROM T", "Show employees with their division") == [f"{column} = 200"]


def test_shared_company_scope_does_not_hide_an_actual_employee_leak():
    query = "SELECT * FROM T WHERE PYCOMCDE = '200' AND PYEMPCDE = '000041'"
    assert inherited_entity_filters(query, query, WORKFORCE_Q) == ["PYEMPCDE = 000041"]


# ── LOSS direction: the guard that used to re-create the leak ────────────────
def test_dropping_a_record_filter_for_a_population_question_is_not_a_loss():
    # Before: dropped_filters demanded PYEMPCDE back, re-creating the leak.
    assert dropped_filters(ONE_EMP, STATUS_FOR_ALL, WORKFORCE_Q) == []


def test_dropping_a_record_filter_for_the_same_person_is_still_a_loss():
    assert dropped_filters(ONE_EMP, STATUS_FOR_ALL, "what about his division?") == ["PYEMPCDE = 000041"]


def test_the_june_year_is_still_protected():
    may = ("SELECT COUNT(*) FROM ORBHRM.PYATNYER WHERE PYLATEFL = 1 "
           "AND EXTRACT(YEAR FROM PYATNDTE) = 2023 AND EXTRACT(MONTH FROM PYATNDTE) = 5")
    june_without_year = ("SELECT COUNT(*) FROM ORBHRM.PYATNYER WHERE PYLATEFL = 1 "
                         "AND EXTRACT(MONTH FROM PYATNDTE) = 6")
    assert dropped_filters(may, june_without_year, "and in June?") == ["PYATNDTE:YEAR = 2023"]


def test_a_population_question_does_not_excuse_dropping_a_period():
    # Only RECORD filters are excused by population wording — never a period.
    may = "SELECT COUNT(*) FROM ORBHRM.PYATNYER WHERE EXTRACT(YEAR FROM PYATNDTE) = 2023"
    no_year = "SELECT COUNT(*) FROM ORBHRM.PYATNYER"
    assert dropped_filters(may, no_year, "how many employees were late?") == ["PYATNDTE:YEAR = 2023"]


# ── The critic node, end to end on the production case ───────────────────────
def _critic(sql: str, question: str, relation: str = "follow_up") -> dict:
    state = {
        "generated_sql": sql, "question": question, "critic_retry_count": 0,
        "relation": relation, "db_config": {"engine": "oracle"},
        "messages": [HumanMessage(content="give me details of employee 000041"),
                     AIMessage(content="...", additional_kwargs={"sql": ONE_EMP})],
    }
    return asyncio.run(semantic_critic.semantic_critic_node(state, {"configurable": {"db": object()}}))


def test_critic_rejects_the_inherited_record_filter():
    out = _critic(STATUS_FOR_ONE, WORKFORCE_Q)
    assert out["critic_verdict"] == "fail"
    assert "WITHOUT that filter" in out["critic_feedback"]
    assert out["critic_issues"] == ["Inherited record filter: PYEMPCDE = 000041"]


def test_critic_no_longer_demands_the_record_filter_back(monkeypatch):
    # The widened query must not be bounced by the carry-over check. Stop at
    # the LLM critic so the test stays offline.
    monkeypatch.setattr(semantic_critic.settings, "semantic_critic_enabled", False)
    out = _critic(STATUS_FOR_ALL, WORKFORCE_Q)
    assert out.get("critic_verdict") != "fail"


def test_critic_skips_both_checks_on_an_independent_turn(monkeypatch):
    # new_topic hands SQL generation no history, so there is nothing to compare.
    monkeypatch.setattr(semantic_critic.settings, "semantic_critic_enabled", False)
    out = _critic(STATUS_FOR_ONE, WORKFORCE_Q, relation="new_topic")
    assert out.get("critic_verdict") != "fail"
