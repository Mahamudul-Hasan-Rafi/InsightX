"""Regressions from a status question becoming an all-employee attendance query."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.modules.nl_query.agent.nodes import chat_node, sql_generator
from app.modules.nl_query.agent.nodes.table_selector import _topic_aware_question
from app.modules.nl_query.intent.history import (
    PreviousResultMeta, awaiting_clarification, build_classifier_input, clarification_asked,
)
from test_intent_classifier_policy import fakes, reply, run


ASKED = "Could you let me know which time period you're interested in?"
ASKED_YEAR = "Could you confirm the exact period in 2025 you're interested in?"
RESULT = PreviousResultMeta(True, 1, ("employee_code", "employee_name", "status_code"))


def history():
    return [
        HumanMessage(content="ok, then tell me about Rafi"),
        AIMessage(content="Employee 000468, Rafi, status code ST001.", additional_kwargs={
            "route": "sql_query", "relation": "new_topic", "has_result": True,
            "sql": "SELECT employee_code, employee_name, status_code FROM employees WHERE employee_code = '000468'",
        }),
        HumanMessage(content="Is he active or resigned?"),
        AIMessage(content=ASKED, additional_kwargs={"route": "conversational", "relation": "follow_up"}),
        HumanMessage(content="for 2025"),
        AIMessage(content=ASKED_YEAR, additional_kwargs={"route": "conversational"}),
    ]


@pytest.mark.parametrize("fragment", ["from October to December", "from October to November of 2025"])
def test_legacy_clarification_is_recognized_and_keeps_the_entity_measure_and_year(fragment):
    messages = history()
    assert awaiting_clarification(messages)
    assert clarification_asked(messages) == ASKED_YEAR
    context = build_classifier_input(question=fragment, messages=messages, previous_result=RESULT)
    assert "<outcome>asked_the_user_a_question</outcome>" in context
    assert "<previous_route>clarification_required</previous_route>" in context
    effective = _topic_aware_question({"question": fragment, "relation": "follow_up", "messages": messages})
    assert "Rafi" in effective
    assert "Is he active or resigned?" in effective
    assert "for 2025" in effective
    assert effective.endswith(fragment)


def test_legacy_detection_does_not_turn_a_scope_invitation_into_clarification():
    messages = history()[:2] + [
        HumanMessage(content="What is the weather?"),
        AIMessage(content="I can't answer weather questions. What would you like to know about payroll?",
                  additional_kwargs={"route": "conversational"}),
    ]
    assert not awaiting_clarification(messages)


def test_clarification_text_without_a_data_topic_does_not_borrow_an_old_entity():
    messages = history()[:2] + [
        HumanMessage(content="What can you do?"),
        AIMessage(content="I explain the platform.", additional_kwargs={"route": "conversational", "relation": "new_topic"}),
        HumanMessage(content="Help me choose a feature"),
        AIMessage(content=ASKED, additional_kwargs={"route": "conversational"}),
    ]
    assert not awaiting_clarification(messages)


def test_a_new_topic_does_not_inherit_rafi_or_the_pending_status_question():
    fragment = "Show attendance for everyone in October 2025"
    assert _topic_aware_question({"question": fragment, "relation": "new_topic", "messages": history()}) == fragment


def test_timed_out_lightweight_model_cannot_send_a_data_followup_to_conversation():
    factory, light, verifier, requests = fakes([TimeoutError()], [reply(route="sql_query", relation="follow_up")])
    decision = run(factory, question="Is he active or resigned?", messages=history()[:2], previous_result=RESULT)
    assert decision.source == "verifier"
    assert decision.contract.route == "sql_query"
    assert decision.contract.relation == "follow_up"
    assert "value_request_constrained_routes" in decision.notes
    candidates = requests[-1]["format"]["properties"]["route"]["enum"]
    assert "sql_query" in candidates and "clarification_required" in candidates
    assert "conversational" not in candidates and "schema_exploration" not in candidates


def test_verifier_ignoring_data_candidates_fails_safely_instead_of_inventing_a_chat_answer():
    factory, *_ = fakes([TimeoutError()], [reply(route="conversational", relation="follow_up")])
    decision = run(factory, question="Is he active or resigned?", messages=history()[:2], previous_result=RESULT)
    assert decision.source == "fallback"
    assert decision.contract.route == "clarification_required"


def test_a_period_answer_does_not_reuse_a_row_without_period_specific_data():
    factory, *_ = fakes([TimeoutError()], [reply(route="sql_query", relation="new_topic")])
    decision = run(factory, question="from October to November of 2025", messages=history(), previous_result=RESULT)
    assert decision.contract.route == "sql_query"
    assert decision.contract.relation == "follow_up"


def test_conversational_data_clarification_is_published_as_a_pending_question(monkeypatch):
    monkeypatch.setattr(chat_node, "_subjects", AsyncMock(return_value="employees, payroll"))
    monkeypatch.setattr(chat_node, "_handle_conversational", AsyncMock(return_value=ASKED))
    out = asyncio.run(chat_node.chat_node({
        "question": "Is he active or resigned?", "tenant_id": "test",
        "route": "conversational", "intent": "conversational", "relation": "follow_up",
        "messages": history()[:2],
    }, {"configurable": {"db": None}}))
    assert out["narrative"] == ASKED
    assert out["route"] == "clarification_required"
    assert out["intent_notes"] == ["chat:clarification_recorded"]


@pytest.mark.parametrize("relation,resolved", [("follow_up", False), ("new_topic", False), ("follow_up", True)])
def test_sql_generation_scopes_the_status_question_and_year_for_pruning_and_grounding(monkeypatch, relation, resolved):
    question = "from October to December" if relation == "follow_up" else "Show attendance for everyone in October 2025"
    effective = _topic_aware_question({"question": question, "relation": relation, "messages": history()})
    if resolved:
        effective = "What was the employment status of Rafi, employee 000468, from October through December 2025?"
    schema = AsyncMock(return_value=("CREATE TABLE employees (employee_code TEXT, status_code TEXT)", []))
    grounding = AsyncMock(return_value="")
    monkeypatch.setattr(sql_generator, "fetch_few_shot_examples", AsyncMock(return_value=""))
    monkeypatch.setattr(sql_generator, "fetch_known_mistakes", AsyncMock(return_value=""))
    monkeypatch.setattr(sql_generator.context_builder, "build_schema_context", schema)
    monkeypatch.setattr(sql_generator.code_grounding, "grounding_for_question", grounding)
    monkeypatch.setattr(sql_generator, "resolve_model_name", AsyncMock(return_value="test-sql"))
    sent = []

    class Model:
        async def astream(self, messages):
            sent.extend(messages)
            yield SimpleNamespace(content="SELECT status_code FROM employees WHERE employee_code = '000468'",
                                  response_metadata={}, additional_kwargs={})

    monkeypatch.setattr(sql_generator, "get_chat", AsyncMock(return_value=Model()))
    out = asyncio.run(sql_generator.sql_generator_node({
        "question": question, "effective_question": effective,
        "datasource_id": "ds", "schema_name": "public", "tenant_id": "test",
        "route": "sql_query", "relation": relation, "selected_tables": ["employees"],
        "messages": history(),
        "followup_resolved": resolved,
    }, {"configurable": {"db": None}}))
    assert "WHERE employee_code = '000468'" in out["generated_sql"]
    assert schema.call_args.kwargs["question"] == effective
    assert grounding.call_args.kwargs["question"] == effective
    prompt = sent[-1].content
    if resolved:
        assert effective in prompt
        assert "Is he active or resigned?" not in prompt and ASKED_YEAR not in prompt
        assert "[The user answered:" not in prompt and "SELECT employee_code" not in prompt
    elif relation == "follow_up":
        assert "Is he active or resigned?" in prompt and "for 2025" in prompt
        assert "000468" in prompt and ASKED_YEAR in prompt
        assert "[The user answered: from October to December]" in prompt
    else:
        assert "Rafi" not in prompt and "000468" not in prompt
        assert "Is he active or resigned?" not in prompt and ASKED_YEAR not in prompt
        assert "[The user answered:" not in prompt
