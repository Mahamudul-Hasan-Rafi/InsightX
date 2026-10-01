"""
tests/test_intent_classifier_policy.py
───────────────────────────────────────
The classification policy: lightweight -> escalation -> verifier -> fallback.

The property tested hardest: NO FAILURE PATH SILENTLY BECOMES A DATABASE QUERY
(plan §2.6). Invalid output, timeouts, outages and verifier misbehaviour must
all end in either a verified decision or a clarification.

Models are faked; no network, no database.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.modules.nl_query.intent import classifier as clf
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.history import PreviousResultMeta
from langchain_core.messages import AIMessage, HumanMessage

NO_RESULT = PreviousResultMeta()
RESULT = PreviousResultMeta(True, 46, ("district", "applicantCount"))
HISTORY = [HumanMessage(content="applicants per district"),
           AIMessage(content="Dhaka has the most", additional_kwargs={"route": "sql_query", "has_result": True})]


def reply(**over) -> str:
    base = dict(route="sql_query", relation="new_topic", analytical_operations=[], presentation_action="none",
                chart_type="none", result_operation="none", requires_clarification=False,
                clarification_question="", evidence=[])
    base.update(over)
    return json.dumps(base)


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        if item == "SLOW":
            await asyncio.sleep(5)
        return SimpleNamespace(content=item)


def fakes(light_replies, verifier_replies=()):
    light, verifier, requests = FakeLLM(light_replies), FakeLLM(verifier_replies), []

    async def get_chat(**kwargs):
        requests.append(kwargs)
        return light if kwargs.get("prefer_local") else verifier

    return get_chat, light, verifier, requests


def run(get_chat, *, question="how many applicants?", messages=(), previous_result=NO_RESULT, export_hint=""):
    return asyncio.run(clf.classify_turn(
        question=question, messages=list(messages), previous_result=previous_result, tenant_id="t", db=None,
        export_format_hint=export_hint, get_chat=get_chat,
    ))


# ── Happy path ───────────────────────────────────────────────────────────────
def test_clear_decision_is_accepted_without_the_verifier():
    get_chat, light, verifier, requests = fakes([reply(analytical_operations=["aggregation"])])
    d = run(get_chat)
    assert d.source == "lightweight" and d.contract.route == "sql_query"
    assert verifier.calls == []
    assert d.to_state()["intent"] == "aggregation"


def test_lightweight_call_is_local_schema_constrained_and_kept_warm():
    get_chat, *_rest, requests = fakes([reply()])
    run(get_chat)
    kw = requests[0]
    assert kw["prefer_local"] is True
    assert kw["model_override"] == settings.intent_model
    assert isinstance(kw["format"], dict) and kw["format"]["required"]
    assert kw["extra_kwargs"]["keep_alive"] == settings.intent_keep_alive


# ── Controlled retry ─────────────────────────────────────────────────────────
def test_one_retry_recovers_malformed_output():
    get_chat, light, verifier, _ = fakes(["not json at all", reply()])
    d = run(get_chat)
    assert d.lightweight.validation == "retried_valid" and d.source == "lightweight"
    retry_prompt = light.calls[1][-1].content
    assert "rejected" in retry_prompt
    assert verifier.calls == []


def test_two_invalid_outputs_escalate_to_the_verifier():
    get_chat, light, verifier, requests = fakes(["{bad", "{still bad"], [reply()])
    d = run(get_chat)
    assert d.source == "verifier" and d.escalation_reasons == ["lightweight_invalid"]
    verifier_schema = requests[-1]["format"]["properties"]["route"]["enum"]
    assert "clarification_required" in verifier_schema


# ── Failure paths never become a query ───────────────────────────────────────
def test_timeout_escalates(monkeypatch):
    monkeypatch.setattr(settings, "intent_timeout_seconds", 0.05)
    get_chat, _l, verifier, _ = fakes(["SLOW"], [reply(route="schema_exploration")])
    d = run(get_chat, question="what tables exist?")
    assert d.lightweight.validation == "timeout" and d.source == "verifier"


def test_both_models_failing_asks_for_clarification():
    get_chat, *_ = fakes([RuntimeError("ollama down")], [RuntimeError("openrouter down")])
    d = run(get_chat)
    assert d.source == "fallback"
    assert d.contract.route == "clarification_required"
    assert d.clarification_reason == "classifier_unavailable"


def test_verifier_choosing_a_route_outside_its_candidates_is_rejected():
    # Light model asks for clarification; candidates are {clarification, sql_query}.
    get_chat, *_ = fakes([reply(route="clarification_required", requires_clarification=True)],
                         [reply(route="schema_exploration")])
    d = run(get_chat)
    assert d.source == "fallback" and d.contract.route == "clarification_required"


def test_verifier_invalid_output_falls_back_to_clarification():
    get_chat, *_ = fakes([reply(relation="correction")], ["garbage"])
    d = run(get_chat, messages=HISTORY)
    assert d.source == "fallback" and d.contract.route == "clarification_required"


def test_cancellation_is_never_swallowed():
    get_chat, *_ = fakes([asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        run(get_chat)


# ── Escalation signals ───────────────────────────────────────────────────────
def test_previous_result_action_without_a_result_escalates_and_excludes_that_route():
    get_chat, _l, _v, requests = fakes(
        [reply(route="previous_result_action", result_operation="answer")], [reply()],
    )
    d = run(get_chat, previous_result=NO_RESULT)
    assert "no_previous_result" in d.escalation_reasons
    assert "previous_result_action" not in requests[-1]["format"]["properties"]["route"]["enum"]


@pytest.mark.parametrize("relation", ["correction", "topic_switch"])
def test_cautious_relations_are_verified(relation):
    get_chat, _l, verifier, _ = fakes([reply(relation=relation)], [reply(relation=relation)])
    d = run(get_chat, messages=HISTORY)
    assert f"cautious_relation:{relation}" in d.escalation_reasons
    assert len(verifier.calls) == 1


@pytest.mark.parametrize("route, question", [
    ("schema_exploration", "switching gears, how many nominees are registered?"),   # measured live misroute
    ("conversational", "what is the total deposit amount this month?"),
])
def test_value_request_on_a_non_data_route_is_verified(route, question):
    get_chat, _l, verifier, requests = fakes([reply(route=route)], [reply()])
    d = run(get_chat, question=question)
    assert f"suspect:data_request_on_{route}" in d.escalation_reasons
    assert d.contract.route == "sql_query" and d.source == "verifier"
    assert "sql_query" in requests[-1]["format"]["properties"]["route"]["enum"]


def test_genuine_schema_question_is_not_escalated():
    get_chat, _l, verifier, _ = fakes([reply(route="schema_exploration")])
    d = run(get_chat, question="which columns does the applicant table have?")
    assert d.source == "lightweight" and verifier.calls == []


def test_contradictory_fields_escalate():
    get_chat, _l, verifier, _ = fakes([reply(result_operation="export", presentation_action="export_pdf")], [reply()])
    d = run(get_chat)
    assert any(r.startswith("inconsistent:") for r in d.escalation_reasons)


def test_export_word_with_a_reuse_decision_disagrees_with_the_detector():
    get_chat, *_ = fakes(
        [reply(route="previous_result_action", relation="continuation", result_operation="export", presentation_action="export_pdf")],
        [reply(relation="continuation")],
    )
    d = run(get_chat, messages=HISTORY, previous_result=RESULT, export_hint="pdf")
    assert "disagreement:export_needs_fresh_data" in d.escalation_reasons


def test_export_invented_by_the_model_disagrees_with_the_detector():
    get_chat, *_ = fakes([reply(presentation_action="export_excel")], [reply()])
    d = run(get_chat, export_hint="")
    assert "disagreement:export_not_requested" in d.escalation_reasons


# ── Normalisation (fixed in code, no verifier call) ──────────────────────────
def test_relation_without_history_is_forced_to_new_topic():
    get_chat, _l, verifier, _ = fakes([reply(relation="continuation")])
    d = run(get_chat, messages=[])
    assert d.contract.relation == "new_topic" and verifier.calls == []
    assert "relation_forced_new_topic" in d.notes


def test_answer_over_a_large_result_becomes_a_query(monkeypatch):
    monkeypatch.setattr(settings, "result_answer_max_rows", 10)
    get_chat, *_ = fakes([reply(route="previous_result_action", relation="continuation", result_operation="answer")])
    d = run(get_chat, messages=HISTORY, previous_result=RESULT)
    assert d.contract.route == "sql_query"
    assert "answer_result_too_large_rerouted_to_sql" in d.notes


def test_answer_over_a_small_result_is_accepted():
    get_chat, *_ = fakes([reply(route="previous_result_action", relation="continuation", result_operation="answer")])
    d = run(get_chat, messages=HISTORY, previous_result=RESULT)
    state = d.to_state()
    assert state["route"] == "previous_result_action" and state["result_operation"] == "answer"
    assert state["intent"] == "previous_result_action"


def test_classifier_decided_export_is_always_verified_then_sets_the_format():
    """
    The deterministic detector owns export vocabulary, so a model-decided export
    always disagrees with it (either the detector saw export words and judged
    that fresh data is needed, or it saw none). It is therefore never accepted
    on the small model's word alone — only once the verifier confirms it.
    """
    export = reply(route="previous_result_action", relation="continuation",
                   result_operation="export", presentation_action="export_csv")
    get_chat, _l, verifier, _ = fakes([export], [export])
    d = run(get_chat, messages=HISTORY, previous_result=RESULT, export_hint="")
    assert d.source == "verifier" and len(verifier.calls) == 1
    state = d.to_state()
    assert state["route"] == "previous_result_action" and state["export_format"] == "csv"


# ── Parsing ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw", [
    reply(), f"```json\n{reply()}\n```", f"Sure! {reply()} Hope that helps.",
])
def test_parser_tolerates_fences_and_prose(raw):
    contract, error = clf.parse_contract(raw)
    assert isinstance(contract, IntentContract) and error == ""


@pytest.mark.parametrize("raw", ["", "   ", "no json here", '{"route": "nope", "relation": "new_topic"}'])
def test_parser_reports_errors_without_echoing_output(raw):
    contract, error = clf.parse_contract(raw)
    assert contract is None and error


def test_log_fields_never_contain_evidence_text():
    get_chat, *_ = fakes([reply(evidence=["the secret question text"])])
    fields = run(get_chat).log_fields()
    assert "secret" not in json.dumps(fields)
