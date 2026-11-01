"""
tests/test_intent_routing.py
─────────────────────────────
Graph wiring after moving deterministic turn detection ahead of classification,
the router functions, and the turn detector's mode-gated decisions.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.config import settings
from app.modules.chat.reasoning_steps import ReasoningTrace
from app.modules.nl_query.agent import edges
from app.modules.nl_query.agent.graph import get_graph

from app.modules.nl_query.agent.nodes import deterministic_gate, export_detector
from app.modules.nl_query.agent.nodes import export_detector
from app.modules.nl_query.previous_result import ReuseOutcome


# ── Topology ─────────────────────────────────────────────────────────────────
def _edges():
    return {(e.source, e.target) for e in get_graph().get_graph().edges}


def test_turn_detection_runs_before_classification():
    e = _edges()
    assert ("__start__", "deterministic_gate") in e
    assert ("__start__", "intent_classifier") not in e
    assert ("deterministic_gate", "export_detector") in e
    assert ("export_detector", "intent_classifier") in e
    assert ("deterministic_gate", "intent_classifier") not in e   # export detection always runs first


def test_every_route_out_of_classification_is_wired():
    e = _edges()
    for target in ("question_resolver", "chat_node", "previous_result"):
        assert ("intent_classifier", target) in e
    for target in ("export_tool", "question_resolver", "__end__"):
        assert ("previous_result", target) in e
    assert ("question_resolver", "context_loader") in e
    assert ("question_resolver", "chat_node") in e


# ── Routers ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("state, expected", [
    ({"viz_only": True}, "viz_only"),
    ({"export_only": True}, "export_only"),
    ({"route": "conversational"}, "conversation"),
    ({"route": "clarification_required"}, "conversation"),
    ({"route": "", "export_format": "pdf"}, "classify"),   # combined request still classified
    ({}, "classify"),
])
def test_route_after_turn_detection(state, expected):
    assert edges.route_after_turn_detection(state) == expected


@pytest.mark.parametrize("state, expected", [
    ({"route": "sql_query"}, "sql_pipeline"),
    ({"route": "previous_result_action"}, "previous_result"),
    ({"route": "schema_exploration"}, "schema_exploration"),
    ({"route": "clarification_required"}, "conversation"),
    ({"route": "", "intent": "aggregation"}, "sql_pipeline"),      # legacy unchanged
    ({"route": "", "intent": "conversational"}, "conversation"),   # legacy unchanged
    ({"route": "", "intent": "schema_exploration"}, "schema_exploration"),
])
def test_route_intent_prefers_the_contract_and_keeps_legacy(state, expected):
    assert edges.route_intent(state) == expected


@pytest.mark.parametrize("state, expected", [
    ({"export_only": True}, "export"),
    ({"route": "sql_query"}, "sql_pipeline"),
    ({"route": "previous_result_action"}, "done"),
    ({"route": "clarification_required"}, "done"),
])
def test_route_previous_result(state, expected):
    assert edges.route_previous_result(state) == expected


# ── Turn detector (export_detector_node) ─────────────────────────────────────
BASE_STATE = {
    "question": "", "tenant_id": "t", "datasource_id": "00000000-0000-0000-0000-000000000001",
    "schema_name": "EKYC", "conversation_id": "00000000-0000-0000-0000-000000000002",
    "allowed_tables": None, "clearance": {}, "messages": [],
}
CONFIG = {"configurable": {"db": object()}}


def _run_detector(monkeypatch, question, *, mode, reuse=ReuseOutcome(None, "none"), messages=()):
    monkeypatch.setattr(settings, "intent_classifier_mode", mode)

    async def fake_reuse(**_kwargs):
        return reuse

    monkeypatch.setattr(export_detector, "load_reusable_result", fake_reuse)
    state = {**BASE_STATE, "question": question, "messages": list(messages)}
    # The two front-desk nodes in graph order: the gate, then (only if the gate
    # decided nothing) export detection.
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, CONFIG))
    if out:
        return out
    return asyncio.run(export_detector.export_detector_node(state, CONFIG))


def test_greeting_is_deterministic_in_active_mode(monkeypatch):
    out = _run_detector(monkeypatch, "hello", mode="active")
    assert out["route"] == "conversational" and out["intent_source"] == "deterministic"


def test_greeting_still_goes_to_the_classifier_in_legacy_mode(monkeypatch):
    out = _run_detector(monkeypatch, "hello", mode="legacy")
    assert "route" not in out   # legacy must restore the old behaviour


def test_bare_reference_with_no_history_is_a_clarification(monkeypatch):
    out = _run_detector(monkeypatch, "do the same", mode="active")
    assert out["route"] == "clarification_required" and out["clarification_reason"] == "unresolved_reference"


def test_chart_follow_up_with_nothing_to_reuse_clarifies_in_active_mode(monkeypatch):
    out = _run_detector(monkeypatch, "in pie chart", mode="active")
    assert out["route"] == "clarification_required" and out["clarification_reason"] == "no_previous_result"


def test_chart_follow_up_with_nothing_to_reuse_falls_through_in_legacy_mode(monkeypatch):
    out = _run_detector(monkeypatch, "in pie chart", mode="legacy")
    assert out.get("route", "") == "" and not out.get("viz_only")


def test_unauthorized_previous_result_uses_a_non_revealing_reason(monkeypatch):
    out = _run_detector(monkeypatch, "in pie chart", mode="active", reuse=ReuseOutcome(None, "unauthorized"))
    assert out["clarification_reason"] == "result_unavailable"


def test_pure_export_is_stored_as_previous_result_action(monkeypatch):
    prior = {"question": "applicants per district", "narrative": "n", "columns": ["d", "c"],
             "rows": [["Dhaka", 5]], "row_count": 1, "visualization": None, "sql": "SELECT 1"}

    # Decided by the deterministic heuristic alone — there is no LLM call to stub.
    out = _run_detector(monkeypatch, "export that as excel", mode="legacy", reuse=ReuseOutcome(prior))
    assert out["export_only"] is True
    assert out["intent"] == "previous_result_action" and out["route"] == "previous_result_action"
    assert out["result_operation"] == "export"


# ── Reasoning trace ──────────────────────────────────────────────────────────
def test_structured_decision_is_described_in_the_trace():
    step = ReasoningTrace().observe("intent_classifier", {
        "intent": "data_retrieval", "route": "sql_query", "relation": "refinement", "intent_contract": {"route": "sql_query"},
    })
    assert step["detail"] == "a data question that refines your last question"


def test_legacy_decision_trace_is_unchanged():
    step = ReasoningTrace().observe("intent_classifier", {"intent": "aggregation"})
    assert step["detail"] == "looks like a aggregation question"


def test_previous_result_fallback_to_sql_is_visible_as_a_retry():
    step = ReasoningTrace().observe("previous_result", {"route": "sql_query"})
    assert step["status"] == "retry"
