"""
tests/test_intent_severity.py
──────────────────────────────
The consequence-based scorer in eval/intent_severity.py. Pure.

The point of every case below is the SAME question asked two ways: does a
mistake land in the tier its real-world consequence deserves?
"""
from __future__ import annotations

import pytest

from eval.intent_severity import (
    classify, gate, is_inert_relation_difference, relation_group, severity_report,
)


def _r(exp: dict, pred: dict, rid: str = "X") -> dict:
    return {"id": rid, "expected": exp, "predicted": pred}


# ── Behaviour groups accept both vocabularies ────────────────────────────────
@pytest.mark.parametrize("label, group", [
    ("new_topic", "independent"), ("topic_switch", "independent"),
    ("continuation", "dependent"), ("refinement", "dependent"), ("follow_up", "dependent"),
    ("correction", "correction"), ("", None), (None, None), ("bogus", None),
])
def test_relation_group(label, group):
    assert relation_group(label) == group


# ── Critical: wrong numbers presented as fact ────────────────────────────────
def test_filter_leak_is_critical():
    # "details of employee 000041" -> "distribution of active and resigned employees"
    rec = _r({"route": "sql_query", "relation": "topic_switch"},
             {"route": "sql_query", "relation": "continuation"})
    assert classify(rec, has_history=True) == ("critical", "filter_leak_risk")


def test_answering_from_wrong_rows_is_critical():
    rec = _r({"route": "sql_query"},
             {"route": "previous_result_action", "result_operation": "answer"})
    assert classify(rec, has_history=True) == ("critical", "answered_from_wrong_rows")


# ── High: the right answer never attempted ───────────────────────────────────
@pytest.mark.parametrize("exp, pred, code", [
    ({"route": "sql_query"}, {"route": "conversational"}, "data_question_sent_to_chat"),
    ({"route": "clarification_required"}, {"route": "sql_query"}, "guessed_instead_of_asking"),
    ({"route": "sql_query", "relation": "refinement"},
     {"route": "sql_query", "relation": "new_topic"}, "follow_up_context_lost"),
    ({"route": "sql_query", "relation": "correction"},
     {"route": "sql_query", "relation": "refinement"}, "rejected_sql_presented_as_valid"),
])
def test_high(exp, pred, code):
    assert classify(_r(exp, pred), has_history=True) == ("high", code)


def test_no_decision_is_high():
    assert classify(_r({"route": "sql_query"}, {}), has_history=False) == ("high", "no_decision")


# ── Low: annoying but safe ───────────────────────────────────────────────────
@pytest.mark.parametrize("exp, pred, code", [
    ({"route": "sql_query"}, {"route": "clarification_required"}, "unnecessary_clarification"),
    ({"route": "previous_result_action", "result_operation": "answer"},
     {"route": "sql_query"}, "redundant_fresh_query"),
    ({"route": "sql_query", "relation": "refinement"},
     {"route": "sql_query", "relation": "correction"}, "valid_sql_flagged_as_wrong"),
])
def test_low(exp, pred, code):
    assert classify(_r(exp, pred), has_history=True) == ("low", code)


# ── None: differences nothing acts on ────────────────────────────────────────
@pytest.mark.parametrize("exp_rel, pred_rel", [
    ("continuation", "refinement"), ("new_topic", "topic_switch"), ("refinement", "follow_up"),
])
def test_same_group_relation_differences_are_inert(exp_rel, pred_rel):
    rec = _r({"route": "sql_query", "relation": exp_rel}, {"route": "sql_query", "relation": pred_rel})
    assert classify(rec, has_history=True) == ("none", "correct")
    assert is_inert_relation_difference(rec)


def test_relation_without_history_is_inert():
    # No history means context_policy has nothing to pass either way.
    rec = _r({"route": "sql_query", "relation": "new_topic"},
             {"route": "sql_query", "relation": "continuation"})
    assert classify(rec, has_history=False) == ("none", "correct")


def test_relation_on_a_non_sql_route_is_inert():
    rec = _r({"route": "conversational", "relation": "new_topic"},
             {"route": "conversational", "relation": "continuation"})
    assert classify(rec, has_history=True) == ("none", "correct")


def test_unlisted_misroute_defaults_to_high():
    rec = _r({"route": "previous_result_action"}, {"route": "made_up_route"})
    assert classify(rec, has_history=True)[0] == "high"


# ── Report and gate ──────────────────────────────────────────────────────────
def test_report_counts_and_lists_cases():
    cases = {"A": {"history": [{"user": "q"}]}, "B": {"history": []}, "C": {"history": [{"user": "q"}]}}
    records = [
        _r({"route": "sql_query", "relation": "new_topic"},
           {"route": "sql_query", "relation": "refinement"}, "A"),      # critical
        _r({"route": "sql_query"}, {"route": "clarification_required"}, "B"),  # low
        _r({"route": "sql_query", "relation": "continuation"},
           {"route": "sql_query", "relation": "refinement"}, "C"),      # inert
    ]
    rep = severity_report(records, cases)
    assert rep["counts"] == {"critical": 1, "high": 0, "low": 1}
    assert rep["cases"]["critical"] == [{"id": "A", "code": "filter_leak_risk"}]
    assert rep["inert_relation_differences"] == 1


def test_gate_blocks_any_rise_in_critical_or_high():
    base = {"counts": {"critical": 1, "high": 2, "low": 5}}
    assert gate({"counts": {"critical": 1, "high": 2, "low": 9}}, base) == (True, [])
    ok, why = gate({"counts": {"critical": 2, "high": 1, "low": 0}}, base)
    assert not ok and "critical" in why[0]
    ok, why = gate({"counts": {"critical": 0, "high": 3, "low": 0}}, base)
    assert not ok and "high" in why[0]
