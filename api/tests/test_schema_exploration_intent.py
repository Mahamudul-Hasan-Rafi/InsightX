"""
tests/test_schema_exploration_intent.py
────────────────────────────────────────
The `@schema-exploration` token is recognised deterministically (no model),
beats every other intent decision, is stripped from the question, and the
graph routes the turn to the metadata-only node — while untagged turns are
untouched.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.config import settings
from app.modules.nl_query.agent import edges
from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.agent.nodes import deterministic_gate, export_detector
from app.modules.nl_query.intent.deterministic import strip_schema_exploration_token

CONFIG = {"configurable": {"db": object()}}


# ── Token detection ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("message, cleaned", [
    ("@schema-exploration where is branch information stored?", "where is branch information stored?"),
    ("@Schema-Exploration where is branch information stored?", "where is branch information stored?"),
    ("@SCHEMA_EXPLORATION  where is branch information stored?", "where is branch information stored?"),
    ("@schemaexploration where is branch info?", "where is branch info?"),
    ("where is branch information stored? @schema-exploration", "where is branch information stored?"),
    ("how do accounts @schema-exploration relate to customers", "how do accounts relate to customers"),
    ("  @schema-exploration,  how do branches relate to accounts?  ", "how do branches relate to accounts?"),
    ("@schema-exploration", ""),
])
def test_token_is_detected_and_stripped(message, cleaned):
    found, out = strip_schema_exploration_token(message)
    assert found
    assert out == cleaned


@pytest.mark.parametrize("message", [
    "where is branch information stored?",
    "schema exploration of branches",          # no @
    "mail me at ops@schema-exploration.example",   # an address, not a token
    "@schema-explorations please",             # not the token
    "",
])
def test_non_token_messages_are_untouched(message):
    found, out = strip_schema_exploration_token(message)
    assert not found
    assert out == message


# ── export_detector: the token wins, in every classifier mode ────────────────

@pytest.mark.parametrize("mode", ["active", "shadow", "legacy"])
def test_token_routes_to_schema_exploration_in_every_mode(monkeypatch, mode):
    monkeypatch.setattr(settings, "intent_classifier_mode", mode)
    state = {"question": "@schema-exploration where is branch information stored?", "messages": []}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, CONFIG))
    assert out["route"] == "schema_exploration"
    assert out["intent"] == "schema_exploration"
    assert out["intent_source"] == "deterministic"
    assert out["schema_exploration_mode"] is True
    assert out["question"] == "where is branch information stored?"
    assert out["export_format"] == "" and out["export_only"] is False


def test_token_beats_greeting_export_and_vague_detectors(monkeypatch):
    monkeypatch.setattr(settings, "intent_classifier_mode", "active")
    # Each of these would be caught by another deterministic detector or the
    # export regex without the token; with it, schema exploration must win.
    for q in (
        "hi @schema-exploration",
        "@schema-exploration show me the top 10 branches as a pdf report",
        "@schema-exploration show me the data",
        "@schema-exploration in pie chart",
    ):
        out = asyncio.run(deterministic_gate.deterministic_gate_node(
            {"question": q, "messages": []}, CONFIG,
        ))
        assert out["route"] == "schema_exploration", q
        assert not out.get("export_only") and out.get("export_format") == ""


def test_untagged_turns_keep_their_existing_decision(monkeypatch):
    monkeypatch.setattr(settings, "intent_classifier_mode", "active")
    greeting = asyncio.run(deterministic_gate.deterministic_gate_node(
        {"question": "hello", "messages": []}, CONFIG,
    ))
    assert greeting["route"] == "conversational"
    assert "schema_exploration_mode" not in greeting
    plain = asyncio.run(export_detector.export_detector_node(
        {"question": "how many accounts were opened in May?", "messages": []}, CONFIG))
    assert "route" not in plain and "schema_exploration_mode" not in plain


# ── Routing + topology ───────────────────────────────────────────────────────

def test_route_after_turn_detection_prefers_schema_exploration():
    assert edges.route_after_turn_detection({"schema_exploration_mode": True}) == "schema_exploration"
    # Even if some other flag were set on the same state, the token wins.
    assert edges.route_after_turn_detection(
        {"schema_exploration_mode": True, "viz_only": True, "export_only": True}) == "schema_exploration"
    assert edges.route_after_turn_detection({"viz_only": True}) == "viz_only"
    assert edges.route_after_turn_detection({"route": "conversational"}) == "conversation"
    assert edges.route_after_turn_detection({}) == "classify"


def _edges():
    return {(e.source, e.target) for e in get_graph().get_graph().edges}


def test_schema_exploration_node_is_wired_and_terminal():
    e = _edges()
    assert ("deterministic_gate", "schema_exploration") in e
    assert ("export_detector", "schema_exploration") in e
    assert ("schema_exploration", "__end__") in e
    # Nothing downstream of the node can reach the SQL pipeline or the exporter.
    outgoing = {t for s, t in e if s == "schema_exploration"}
    assert outgoing == {"__end__"}
    # And the classifier never sees a tagged turn.
    assert ("schema_exploration", "intent_classifier") not in e


def test_existing_routes_are_unchanged():
    e = _edges()
    assert ("__start__", "deterministic_gate") in e
    assert ("deterministic_gate", "export_detector") in e
    assert ("export_detector", "intent_classifier") in e
    for target in ("question_resolver", "chat_node", "previous_result"):
        assert ("intent_classifier", target) in e


def test_a_classifier_routed_schema_question_reaches_the_same_node_as_the_token():
    from app.modules.nl_query.agent.nodes import chat_node as chat_node_mod

    assert edges.route_intent({"route": "schema_exploration"}) == "schema_exploration"
    assert ("intent_classifier", "schema_exploration") in _edges()
    assert not hasattr(chat_node_mod, "_handle_schema_exploration")
