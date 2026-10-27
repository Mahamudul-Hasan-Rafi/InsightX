"""Routing regressions: introductions, unsupported requests and ambiguity differ.

The real graph is exercised through its terminal chat path. Models and metadata
reads are mocked; these tests do not establish live gate-model accuracy.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.core.config import settings
from app.modules.nl_query.agent import graph
from app.modules.nl_query.agent.edges import route_after_turn_detection
from app.modules.nl_query.agent.nodes import chat_node, deterministic_gate
from app.modules.nl_query import datasource_profile
from app.modules.nl_query.intent.history import awaiting_clarification


@pytest.fixture
def routing(monkeypatch):
    monkeypatch.setattr(settings, "intent_classifier_mode", "active")
    monkeypatch.setattr(settings, "conversational_gate_enabled", True)
    monkeypatch.setattr(settings, "conversational_gate_domain_check", True)
    reaction = AsyncMock(return_value=("DATA", 1))
    domain = AsyncMock(return_value="DOMAIN")
    narrative = AsyncMock(return_value="I help you explore your enterprise data.")
    monkeypatch.setattr(deterministic_gate, "classify_conversational", reaction)
    monkeypatch.setattr(deterministic_gate, "domain_blurb", AsyncMock(return_value="employee, payroll"))
    monkeypatch.setattr(deterministic_gate, "is_in_domain", domain)
    monkeypatch.setattr(deterministic_gate, "domain_rejection_supported",
                        AsyncMock(return_value=(True, "current_profile")))
    monkeypatch.setattr(datasource_profile, "ensure_profile", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_node, "_subjects", AsyncMock(return_value="employee, payroll"))
    monkeypatch.setattr(chat_node, "_handle_conversational", narrative)
    return reaction, domain, narrative


def _state(question):
    return {"question": question, "tenant_id": "test", "datasource_id": "test",
            "schema_name": "hr", "messages": [], "intent": "data_retrieval"}


def test_offered_leave_type_reply_defers_outside_without_using_old_person(routing):
    reaction, domain, narrative = routing
    domain.return_value = "OUTSIDE"
    state = _state("annual")
    state["messages"] = [HumanMessage(content="Who took most leave in 2024?"),
        AIMessage(content="Which type of leave (e.g., annual, sick, maternity)?", additional_kwargs={
            "route": "clarification_required", "relation": "new_topic"})]
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": object()}}))
    assert not out
    assert "Who took most leave in 2024?" in domain.call_args.kwargs["conversation_context"]
    assert "not a fact" in domain.call_args.kwargs["conversation_context"]


def _turn(question):
    async def run():
        updates = []
        async for update in graph._build_graph().astream(
            _state(question), {"configurable": {"db": object()}}, stream_mode="updates",
        ):
            updates.append(update)
        return updates
    updates = asyncio.run(run())
    # No classifier, SQL generation, execution or export may run on these turns.
    assert [next(iter(update)) for update in updates] == ["deterministic_gate", "chat_node"]
    return updates[0]["deterministic_gate"], updates[1]["chat_node"]


@pytest.mark.parametrize("question", ["Hello, who are you?", "Who are you?", "What can you do?"])
def test_introductions_bypass_models_and_domain_gate(routing, question):
    reaction, domain, narrative = routing
    decision, reply = _turn(question)
    assert decision["route"] == decision["intent"] == "conversational"
    assert decision["intent_notes"] == ["deterministic:conversational:platform_introduction"]
    assert "I'm InsightX Assistant" in reply["narrative"]
    assert "can't answer" not in reply["narrative"]
    reaction.assert_not_awaited()
    domain.assert_not_awaited()
    narrative.assert_not_awaited()


def test_platform_paraphrases_bypass_datasource_refusal(routing):
    reaction, domain, narrative = routing
    reaction.return_value = ("PLATFORM", 1)
    decision, reply = _turn("Tell me about the InsightX assistant's capabilities.")
    assert decision["route"] == "conversational"
    assert decision["intent_notes"] == ["gate:platform"]
    assert reply["narrative"] == narrative.return_value
    domain.assert_not_awaited()
    narrative.assert_awaited_once()


def test_clear_unsupported_question_is_a_refusal_not_clarification(routing):
    reaction, domain, narrative = routing
    domain.return_value = "OUTSIDE"
    decision, reply = _turn("What is the weather in Dhaka?")
    assert decision["route"] == decision["intent"] == "conversational"
    assert decision["intent_notes"] == ["gate:out_of_domain"]
    assert "clarification_reason" not in decision
    assert reply["narrative"] == narrative.return_value
    assert "can't answer that from this data source" in decision["conversational_message"]
    assert "Asked the user to clarify" not in reply["narrative_summary"]
    assert not awaiting_clarification([
        AIMessage(content=reply["narrative"], additional_kwargs=decision),
    ])
    narrative.assert_awaited_once()
    assert narrative.call_args.args[0] == "What is the weather in Dhaka?"
    assert narrative.call_args.kwargs["out_of_domain_message"] == decision["conversational_message"]


@pytest.mark.parametrize("reason", ["missing_profile", "partial_or_cached_blurb", "profile_inventory_mismatch"])
def test_partial_domain_context_cannot_block_employee_followups(routing, monkeypatch, reason):
    reaction, domain, narrative = routing
    domain.return_value = "OUTSIDE"
    monkeypatch.setattr(deterministic_gate, "domain_rejection_supported", AsyncMock(return_value=(False, reason)))
    state = {**_state("What is his joining date, birth date, age and blood group."),
             "messages": [AIMessage(content="Employee 000429 is MD. SAYEED ANWAR.", additional_kwargs={"has_result": True})]}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert out == {} and route_after_turn_detection({**state, **out}) == "classify"
    narrative.assert_not_awaited()


@pytest.mark.parametrize("question", [
    "No, I meant Sayeed Anwar. What is his blood group?",
    "What is his blood group?",
])
def test_current_profile_cannot_refuse_an_unresolved_record_reference(routing, question):
    reaction, domain, narrative = routing
    domain.return_value = "OUTSIDE"
    state = {**_state(question), "messages": [
        HumanMessage(content="Who is Rafi?"),
        AIMessage(content="Rafi is an employee.", additional_kwargs={
            "relation": "new_topic", "route": "sql_query", "has_result": True})]}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert out == {} and route_after_turn_detection({**state, **out}) == "classify"
    narrative.assert_not_awaited()


def test_domain_reference_deferral_does_not_cross_topic_boundaries(routing):
    _, domain, _ = routing
    domain.return_value = "OUTSIDE"
    state = {**_state("What is its weather?"), "messages": [
        AIMessage(content="Employee record", additional_kwargs={"has_result": True}),
        HumanMessage(content="Tell me about Dhaka"),
        AIMessage(content="Outside this datasource.", additional_kwargs={
            "relation": "new_topic", "route": "conversational"})]}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert out["intent_notes"] == ["gate:out_of_domain"]


def test_unrelated_question_after_a_result_still_uses_the_domain_gate(routing):
    _, domain, _ = routing
    domain.return_value = "OUTSIDE"
    state = {**_state("What is the weather in Dhaka?"), "messages": [
        AIMessage(content="Employee record", additional_kwargs={"has_result": True})]}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert out["intent_notes"] == ["gate:out_of_domain"]


def test_domain_context_differs_from_reaction_context(routing):
    reaction, domain, _ = routing
    state = {**_state("What is his blood group?"), "messages": [
        HumanMessage(content="Who is Rafi?"),
        AIMessage(content="Rafi is an employee.", additional_kwargs={
            "relation": "new_topic", "route": "sql_query", "has_result": True}),
        HumanMessage(content="Thanks!"), AIMessage(content="You're welcome!", additional_kwargs={
            "route": "conversational", "relation": "follow_up"})]}
    asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert reaction.await_args.kwargs["previous_answer"] == "You're welcome!"
    assert domain.await_args.kwargs["previous_answer"] == ""
    assert "Rafi" in domain.await_args.kwargs["conversation_context"]
    assert "welcome" not in domain.await_args.kwargs["conversation_context"]


def test_period_reply_domain_rejection_is_provisional(routing):
    _, domain, _ = routing
    domain.return_value = "OUTSIDE"
    from tests.test_domain_context import period_chain
    state = {**_state("from October to November"), "messages": period_chain()}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert out == {}
    context = domain.await_args.kwargs["conversation_context"]
    assert "Rafi" in context and "2025" in context and "active or resigned" in context


def test_numeric_clarification_reply_is_not_swallowed_as_acknowledgement(routing):
    reaction, domain, _ = routing
    domain.return_value = "OUTSIDE"
    from tests.test_domain_context import period_chain
    state = {**_state("for 2025"), "messages": period_chain()[:4]}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert out == {}
    reaction.assert_awaited_once()
    assert "active or resigned" in domain.await_args.kwargs["conversation_context"]


def test_ambiguous_person_context_cannot_enable_domain_deferral(routing):
    _, domain, _ = routing
    domain.return_value = "OUTSIDE"
    state = {**_state("What is his blood group?"), "messages": [
        HumanMessage(content="Who is Rafi?"), AIMessage(content="Rafi", additional_kwargs={
            "relation": "new_topic", "route": "sql_query", "has_result": True}),
        HumanMessage(content="Is Sayeed active?"), AIMessage(content="Which person do you mean?",
            additional_kwargs={"route": "clarification_required", "relation": "follow_up"})]}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, {"configurable": {"db": None}}))
    assert out["intent_notes"] == ["gate:out_of_domain"]
    assert not domain.await_args.kwargs["conversation_context"]


@pytest.mark.parametrize("question", ["show me the data", "do the same again"])
def test_ambiguous_requests_remain_clarification(routing, question):
    reaction, domain, narrative = routing
    decision, reply = _turn(question)
    assert decision["route"] == "clarification_required"
    assert decision["intent"] == "ambiguous"
    assert "?" in reply["narrative"]
    assert reply["narrative_summary"] == "Asked the user to clarify the request."
    reaction.assert_not_awaited()
    domain.assert_not_awaited()
    narrative.assert_not_awaited()


@pytest.mark.parametrize("question", [
    "Hello, show payroll totals.",
    "Hello, who are you? Also show payroll totals.",
    "Who is employee 41?",
    "Tell me about the InsightX assistant's capabilities.",
])
@pytest.mark.parametrize("verdict", ["DOMAIN", None])
def test_data_and_mixed_requests_reach_classifier_even_without_domain_judgement(routing, question, verdict):
    reaction, domain, narrative = routing
    domain.return_value = verdict
    state = _state(question)
    update = asyncio.run(deterministic_gate.deterministic_gate_node(
        state, {"configurable": {"db": object()}},
    ))
    assert update == {}
    assert route_after_turn_detection({**state, **update}) == "classify"
    reaction.assert_awaited_once()
    domain.assert_awaited_once()
    narrative.assert_not_awaited()
