"""
tests/test_intent_runner.py
────────────────────────────
The intent benchmark's dataset handling and scoring. Synthetic fixtures only —
these exercise the arithmetic, they are not evaluation cases.
"""
from __future__ import annotations

import json

import pytest

from eval.intent_runner import (
    DatasetError,
    build_messages,
    front_end_decision,
    load_cases,
    percentile,
    score,
    validate_case,
)


def _rec(expected_route, predicted_route, **extra):
    return {"id": "x", "expected": {"route": expected_route, **extra.get("exp", {})},
            "predicted": {"route": predicted_route, **extra.get("pred", {})},
            "latency_ms": extra.get("ms", 100), "valid": extra.get("valid", True), "escalated": extra.get("esc", False)}


def test_percentile_nearest_rank():
    assert percentile([], 95) == 0.0
    assert percentile([10, 20, 30, 40], 50) == 20
    assert percentile([10, 20, 30, 40], 95) == 40


def test_perfect_predictions_score_one():
    sc = score([_rec("sql_query", "sql_query"), _rec("conversational", "conversational")])
    assert sc["route_accuracy"] == 1.0 and sc["route_macro_f1"] == 1.0


def test_confusion_and_per_route_metrics():
    sc = score([
        _rec("sql_query", "sql_query"),
        _rec("sql_query", "clarification_required"),
        _rec("previous_result_action", "sql_query"),
    ])
    assert sc["confusion"]["sql_query"] == {"sql_query": 1, "clarification_required": 1}
    assert sc["per_route"]["sql_query"]["recall"] == 0.5
    assert sc["per_route"]["sql_query"]["precision"] == 0.5
    assert sc["route_accuracy"] == pytest.approx(1 / 3)


def test_macro_f1_averages_only_expected_routes():
    """A route the model predicted but no case expected must not dilute macro-F1 with a 0."""
    sc = score([_rec("sql_query", "sql_query"), _rec("sql_query", "conversational")])
    assert set(sc["per_route"]) == {"sql_query", "conversational"}
    assert sc["route_macro_f1"] == pytest.approx(sc["per_route"]["sql_query"]["f1"])


def test_optional_fields_are_scored_only_when_expected():
    sc = score([
        _rec("previous_result_action", "previous_result_action",
             exp={"result_operation": "answer"}, pred={"result_operation": "export"}),
        _rec("sql_query", "sql_query"),
    ])
    assert sc["result_operation_accuracy"] == 0.0
    assert sc["relation_accuracy"] is None


def test_validity_and_escalation_rates():
    sc = score([_rec("sql_query", "sql_query", valid=False, esc=True), _rec("sql_query", "sql_query")])
    assert sc["valid_output_rate"] == 0.5 and sc["escalation_rate"] == 0.5


# ── Dataset ──────────────────────────────────────────────────────────────────
def test_missing_dataset_explains_itself(tmp_path):
    with pytest.raises(DatasetError, match="accumulated"):
        load_cases(tmp_path / "intent_gold.jsonl")


def test_cases_load_and_duplicates_are_rejected(tmp_path):
    path = tmp_path / "intent_gold.jsonl"
    case = {"id": "C1", "question": "q", "expected": {"route": "sql_query"}}
    path.write_text(json.dumps(case) + "\n\n" + json.dumps({**case, "id": "C2"}) + "\n", encoding="utf-8")
    assert [c["id"] for c in load_cases(path)] == ["C1", "C2"]
    path.write_text(json.dumps(case) + "\n" + json.dumps(case) + "\n", encoding="utf-8")
    with pytest.raises(DatasetError, match="duplicate"):
        load_cases(path)


@pytest.mark.parametrize("bad", [
    {"question": "q", "expected": {"route": "sql_query"}},
    {"id": "C", "question": "q", "expected": {"route": "invented_route"}},
    "not an object",
])
def test_invalid_cases_are_rejected(bad):
    with pytest.raises(DatasetError):
        validate_case(bad)


# ── Replay helpers ───────────────────────────────────────────────────────────
def test_history_turns_become_messages_with_routing_metadata():
    msgs = build_messages([{"user": "a", "assistant_summary": "b", "route": "sql_query", "outcome": "returned_result"}])
    assert msgs[0].content == "a"
    assert msgs[1].additional_kwargs["route"] == "sql_query" and msgs[1].additional_kwargs["has_result"] is True


@pytest.mark.parametrize("question, available, expected", [
    ("in pie chart", True, "rerender"),
    ("export that as excel", True, "export"),
    ("in pie chart", False, None),
    ("show deposits by branch and export to excel", True, None),
    ("how many applicants?", True, None),
])
def test_front_end_matches_production_detection(question, available, expected):
    decision = front_end_decision({"question": question, "previous_result": {"available": available}})
    assert (decision or {}).get("result_operation") == expected
