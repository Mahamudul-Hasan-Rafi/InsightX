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


@pytest.mark.parametrize("question", ["Distribution of active and resigned employees", "Who took most leave in 2024?"])
def test_unproven_dependency_is_reviewed_and_can_become_new_topic(question):
    factory, light, verifier, requests = fakes(
        [reply(relation="follow_up", previous_filters="keep")],
        [reply(relation="new_topic", previous_filters="drop")])
    decision = run(factory, question=question, messages=HISTORY, previous_result=RESULT)
    assert decision.contract.relation == "new_topic"
    assert decision.contract.previous_filters == "drop"
    assert "cautious_relation:unproven_dependency" in decision.escalation_reasons
    assert len(verifier.calls) == 1


def test_implicit_employee_count_can_still_be_follow_up_after_review():
    factory, light, verifier, requests = fakes(
        [reply(relation="follow_up", previous_filters="keep")],
        [reply(relation="follow_up", previous_filters="keep")])
    decision = run(factory, question="how many are resigned?", messages=HISTORY, previous_result=RESULT)
    assert decision.contract.relation == "follow_up"


def test_empty_dependency_review_retains_valid_route_for_mandatory_resolution():
    factory, light, verifier, requests = fakes(
        [reply(relation="follow_up", previous_filters="keep")], [""])
    decision = run(factory, question="What is Sayeed Anwar's blood group?", messages=HISTORY, previous_result=RESULT)
    assert decision.contract.route == "sql_query" and decision.contract.relation == "follow_up"
    assert decision.source == "lightweight_unverified"
    assert "dependency_review_failed_used_lightweight" in decision.notes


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


def fakes(light_replies, verifier_replies=(), value_replies=None):
    """
    Three fake models, because classify_turn now makes three KINDS of local call.

    The three are told apart by `model_override`, NOT by `prefer_local`.
    prefer_local used to double as "which model is this" — the two small calls
    forced local, the verifier did not — and that stopped being true when the
    intent layer gained a provider switch (settings.intent_prefer_local). Both
    small calls still PIN a model name; the verifier never does, because it
    deliberately uses whatever the tenant configured for `narrative`.

    The value check is then separated from the classifier by `format`: the
    classifier passes a JSON schema, the value check passes none.

    value_replies defaults to VALUE so the escalation under test actually fires;
    pass ["STRUCTURE"] or [""] to simulate the other answers.
    """
    light = FakeLLM(light_replies)
    verifier = FakeLLM(verifier_replies)
    value = FakeLLM(list(value_replies) if value_replies is not None else ["VALUE"] * 8)
    requests = []

    async def get_chat(**kwargs):
        requests.append(kwargs)
        if not kwargs.get("model_override"):
            return verifier
        return light if kwargs.get("format") else value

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


def test_lightweight_call_pins_its_model_and_is_schema_constrained():
    get_chat, *_rest, requests = fakes([reply()])
    run(get_chat)
    kw = requests[0]
    # The classifier pins its own model rather than taking the tenant's
    # `narrative` pick — that is what keeps it a genuinely different model from
    # the verifier, so escalation is a second opinion and not the same model
    # asked twice.
    assert kw["model_override"]
    assert kw["model_override"] == settings.intent_model
    assert isinstance(kw["format"], dict) and kw["format"]["required"]
    # keep_alive and num_ctx are OLLAMA options, so they travel ONLY on the local
    # path. On the cloud path LangChain does not reject them — it moves them into
    # model_kwargs and ships them in the request body as fields OpenRouter never
    # asked for, with a UserWarning per call. Asserting the RULE rather than the
    # constant is what lets the provider switch without this test lying.
    from app.modules.nl_query.intent.conversational_gate import ollama_only_options

    assert kw["extra_kwargs"] == ollama_only_options(settings.intent_prefer_local)
    if settings.intent_prefer_local:
        assert kw["extra_kwargs"]["keep_alive"] == settings.intent_keep_alive
        assert kw["extra_kwargs"]["num_ctx"] == settings.intent_num_ctx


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


def test_verifier_retries_an_empty_completion_within_the_same_budget():
    get_chat, light, verifier, _ = fakes([TimeoutError()], ["", reply(route="conversational")])
    d = run(get_chat, question="I am an employee and I am here to explore insights")
    assert d.source == "verifier" and d.contract.route == "conversational"
    assert d.verifier.validation == "retried_valid"
    assert len(verifier.calls) == 2
    assert "empty output" in verifier.calls[1][-1].content


def test_verifier_retries_a_route_outside_candidates_but_never_accepts_it():
    get_chat, _light, verifier, _ = fakes(
        [reply(route="clarification_required")],
        [reply(route="schema_exploration"), reply(route="sql_query")],
    )
    d = run(get_chat)
    assert d.source == "verifier" and d.contract.route == "sql_query"
    assert d.verifier.validation == "retried_valid"
    assert "route outside candidates" in verifier.calls[1][-1].content


def test_verifier_retries_a_transient_error_and_keeps_the_safe_fallback():
    get_chat, _light, verifier, _ = fakes(
        [TimeoutError()], [RuntimeError("temporary provider failure"), ""],
    )
    d = run(get_chat)
    assert len(verifier.calls) == 2
    assert d.source == "fallback" and d.contract.route == "clarification_required"


def test_introduction_after_a_processing_fallback_is_an_independent_conversation():
    from app.modules.nl_query.intent.history import awaiting_clarification, build_classifier_input

    introduction = "I am an employee and I am here to explore insights and patterns."
    history = [
        HumanMessage(content=introduction),
        AIMessage(content="I couldn't process your request reliably just now — the intent "
                          "classification step didn't complete successfully. Please try again in a moment.",
                  additional_kwargs={"route": "clarification_required"}),
    ]
    assert not awaiting_clarification(history)
    context = build_classifier_input(question=introduction, messages=history,
                                     previous_result=NO_RESULT)
    assert "<outcome>asked_the_user_a_question</outcome>" not in context

    get_chat, *_ = fakes([reply(route="conversational", relation="new_topic")],
                         value_replies=["NEITHER"])
    d = run(get_chat, question=introduction, messages=history)
    assert d.source == "lightweight"
    assert (d.contract.route, d.contract.relation) == ("conversational", "new_topic")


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


def test_correction_is_verified():
    get_chat, _l, verifier, _ = fakes([reply(relation="correction")], [reply(relation="correction")])
    d = run(get_chat, messages=HISTORY)
    assert "cautious_relation:correction" in d.escalation_reasons
    assert len(verifier.calls) == 1


def test_a_topic_change_no_longer_costs_a_verifier_call():
    # intent-v6: topic_switch is new_topic. Before, the label changed no context
    # yet summoned the verifier on every topic change. A model still emitting
    # the old label is translated, not escalated.
    get_chat, _l, verifier, _ = fakes([reply(relation="topic_switch")])
    d = run(get_chat, messages=HISTORY)
    assert d.contract.relation == "new_topic"
    assert d.escalation_reasons == [] and verifier.calls == []


def test_filters_dropped_on_a_follow_up_is_an_explicit_review(monkeypatch):
    # The model's two answers disagree: "follow_up" yet "drop the earlier
    # restriction". The concrete answer wins (new_topic), and the review is now
    # requested BY DESIGN rather than by the accident of writing topic_switch.
    monkeypatch.setattr(clf.settings, "intent_escalate_on_filter_disagreement", True)
    get_chat, _l, verifier, _ = fakes([reply(relation="follow_up", previous_filters="drop")],
                                      [reply(relation="follow_up", previous_filters="drop")])
    d = run(get_chat, question="give me distribution of active and resigned employees", messages=HISTORY)
    assert clf.FILTER_DISAGREEMENT in d.escalation_reasons
    assert len(verifier.calls) == 1
    assert d.contract.relation == "new_topic"     # re-normalised: the verifier cannot undo it


def test_filter_disagreement_review_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(clf.settings, "intent_escalate_on_filter_disagreement", False)
    get_chat, _l, verifier, _ = fakes([reply(relation="follow_up", previous_filters="drop")])
    d = run(get_chat, question="give me distribution of active and resigned employees", messages=HISTORY)
    assert d.contract.relation == "new_topic" and verifier.calls == []


def test_explicit_followup_can_drop_employee_filter_without_losing_measure():
    get_chat, _l, verifier, _ = fakes([reply(relation="follow_up", previous_filters="drop")])
    d = run(get_chat, question="What about all employees in June?", messages=HISTORY)
    assert d.contract.relation == "follow_up"
    assert d.contract.previous_filters == "drop"
    assert clf.FILTER_DISAGREEMENT not in d.escalation_reasons
    assert verifier.calls == []


def test_presentation_is_derived_when_the_routing_model_omits_it():
    chart = clf.IntentContract(route="previous_result_action", relation="follow_up",
                               result_operation="rerender")
    out, _ = clf.normalize(chart, has_history=True,
                           previous_result=PreviousResultMeta(True, 3, ("DIVISION", "COUNT")),
                           question="show that as a bar chart")
    assert out.presentation_action == "chart"

    export = clf.IntentContract(route="previous_result_action", relation="follow_up",
                                result_operation="export")
    out, _ = clf.normalize(export, has_history=True,
                           previous_result=PreviousResultMeta(True, 3, ("DIVISION", "COUNT")),
                           question="export that to excel")
    assert out.presentation_action == "export_excel"


@pytest.mark.parametrize("question", ["list them", "only the top 10 please",
                                           "sort them by present days descending"])
def test_rerender_requires_actual_chart_request(question):
    wrong = clf.IntentContract(route="previous_result_action", relation="follow_up",
                               result_operation="rerender")
    out, _ = clf.normalize(wrong, has_history=True,
                           previous_result=PreviousResultMeta(True, 18, ("EMPLOYEE", "DAYS")),
                           question=question)
    assert out.route == "sql_query" and out.result_operation is None


def test_row_metadata_and_chart_words_repair_result_operation():
    meta = clf.IntentContract(route="previous_result_action", relation="follow_up",
                              result_operation="rerender")
    out, _ = clf.normalize(meta, has_history=True,
                           previous_result=PreviousResultMeta(True, 78, ("DIVISION", "COUNT")),
                           question="how many rows did that return?")
    assert out.route == "previous_result_action" and out.result_operation == "answer"

    chart = clf.IntentContract(route="previous_result_action", relation="follow_up",
                               result_operation="export")
    out, _ = clf.normalize(chart, has_history=True,
                           previous_result=PreviousResultMeta(True, 78, ("DIVISION", "COUNT")),
                           question="and show it as a bar chart")
    assert out.result_operation == "rerender" and out.presentation_action == "chart"


def test_keep_with_new_topic_is_escalated():
    get_chat, _l, verifier, _ = fakes([reply(relation="new_topic", previous_filters="keep")],
                                      [reply(relation="follow_up", previous_filters="keep")])
    d = run(get_chat, question="and in June?", messages=HISTORY)
    assert "inconsistent:previous_filters_keep_on_new_topic" in d.escalation_reasons
    assert len(verifier.calls) == 1


def test_keep_or_drop_on_a_first_turn_is_cleared_not_escalated():
    get_chat, _l, verifier, _ = fakes([reply(relation="new_topic", previous_filters="keep")])
    d = run(get_chat)
    assert d.contract.previous_filters is None
    assert "previous_filters_cleared_no_history" in d.notes
    assert verifier.calls == []


def test_cautious_correction_is_verified():
    relation = "correction"
    get_chat, _l, verifier, _ = fakes([reply(relation=relation)], [reply(relation=relation)])
    d = run(get_chat, messages=HISTORY)
    assert f"cautious_relation:{relation}" in d.escalation_reasons
    assert len(verifier.calls) == 1


def test_legacy_topic_switch_is_new_topic_without_verifier():
    get_chat, _l, verifier, _ = fakes([reply(relation="topic_switch")])
    d = run(get_chat, messages=HISTORY)
    assert d.contract.relation == "new_topic"
    assert verifier.calls == []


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
    # STRUCTURE, not VALUE: this asks which columns EXIST, so there is no
    # value-request/schema-route contradiction to double-check and the turn
    # finishes on the lightweight model.
    get_chat, _l, verifier, _ = fakes([reply(route="schema_exploration")],
                                      value_replies=["STRUCTURE"])
    d = run(get_chat, question="which columns does the applicant table have?")
    assert d.source == "lightweight" and verifier.calls == []


def test_contradictory_fields_escalate():
    # A previous_result_action that names no operation is still a contradiction.
    get_chat, _l, verifier, _ = fakes([reply(route="previous_result_action", relation="follow_up")], [reply()])
    d = run(get_chat, messages=HISTORY, previous_result=RESULT)
    assert any(r.startswith("inconsistent:") for r in d.escalation_reasons)


def test_a_stray_result_operation_is_cleared_not_escalated():
    # MEASURED: 15/15 such escalations confirmed the small model's sql_query
    # route; the alarm only bought verifier calls (and verifier relation flips).
    # The exact measured shape: sql_query with result_operation="answer".
    get_chat, _l, verifier, _ = fakes([reply(result_operation="answer")])
    d = run(get_chat)
    assert d.contract.result_operation is None
    assert "result_operation_cleared_off_route" in d.notes
    assert verifier.calls == []


def test_an_export_of_the_previous_result_is_a_legitimate_classifier_answer():
    # Since the front-desk split, an export phrase the heuristic was not sure
    # about reaches the classifier on purpose; exporting the previous result is
    # a valid decision, not a disagreement.
    get_chat, *_ = fakes(
        [reply(route="previous_result_action", relation="follow_up", result_operation="export", presentation_action="export_pdf")],
        [reply(relation="follow_up")],
    )
    d = run(get_chat, messages=HISTORY, previous_result=RESULT, export_hint="pdf")
    assert "disagreement:export_needs_fresh_data" not in d.escalation_reasons


def test_export_word_with_a_non_export_reuse_disagrees_with_the_detector():
    get_chat, *_ = fakes(
        [reply(route="previous_result_action", relation="follow_up", result_operation="answer")],
        [reply(relation="follow_up")],
    )
    d = run(get_chat, question="How many applicants are in these rows?", messages=HISTORY,
            previous_result=RESULT, export_hint="pdf")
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
    monkeypatch.setattr(settings, "previous_result_inmemory_enabled", False)
    monkeypatch.setattr(settings, "result_answer_max_rows", 10)
    get_chat, *_ = fakes([reply(route="previous_result_action", relation="continuation", result_operation="answer")])
    d = run(get_chat, messages=HISTORY, previous_result=RESULT)
    assert d.contract.route == "sql_query"
    assert "answer_result_too_large_rerouted_to_sql" in d.notes


def test_explicit_answer_over_a_small_result_is_accepted():
    get_chat, *_ = fakes([reply(route="previous_result_action", relation="continuation", result_operation="answer")])
    d = run(get_chat, question="How many applicants are in these rows?", messages=HISTORY, previous_result=RESULT)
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
