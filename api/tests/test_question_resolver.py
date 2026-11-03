"""Question reconstruction, fresh-query policy and real graph routing (fake models)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.core.config import settings
from app.modules.nl_query.agent import graph
from app.modules.nl_query.agent.nodes import question_resolver as qr
from app.modules.nl_query.agent.nodes import semantic_critic
from app.modules.nl_query.agent.nodes.table_selector import _topic_aware_question
from app.modules.nl_query.intent.result_scope import explicitly_scopes_saved_result
from app.modules.nl_query.intent.history import PreviousResultMeta
from app.modules.nl_query.intent.analytical import analytical_label
from test_intent_classifier_policy import fakes, reply, run
from test_record_clarification_chain import history


@pytest.fixture(autouse=True)
def disable_diagnostics(monkeypatch):
    monkeypatch.setattr(settings, "intent_diagnostics_enabled", False)


@pytest.fixture(autouse=True)
def enforce_rewrite_validation(monkeypatch):
    # These tests pin the REJECTING behaviour of rewrite_validation.py, which
    # is now opt-in (QUESTION_REWRITE_VALIDATION_ENFORCED, default off since
    # 2026-11-02). The default record-only mode is covered in
    # tests/test_followup_rewrite_robustness.py.
    monkeypatch.setattr(settings, "question_rewrite_validation_enforced", True)


def resolved(question, details=()):
    return json.dumps({"status": "resolved", "question": question,
                       "clarification_question": "", "carried_context": list(details)})


def state(question="Is he active or resigned?", messages=None, relation="follow_up"):
    return {"question": question, "messages": history()[:2] if messages is None else messages,
            "relation": relation, "route": "sql_query", "tenant_id": "test",
            "datasource_id": "test", "schema_name": "hr"}


def model(monkeypatch, response):
    async def invoke(messages):
        if isinstance(response, BaseException):
            raise response
        return SimpleNamespace(content=response)
    llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=invoke))
    factory = AsyncMock(return_value=llm)
    monkeypatch.setattr(qr, "get_chat", factory)
    return llm, factory


def resolve(s):
    return asyncio.run(qr.question_resolver_node(s, {"configurable": {"db": None}}))


def test_resolver_can_repair_false_dependency_without_rephrasing_or_inheriting_grouping(monkeypatch):
    current = "Distribution of active and resigned employees"
    model(monkeypatch, json.dumps({"status": "standalone", "question": current,
          "clarification_question": "", "carried_context": []}))
    out = resolve(state(question=current))
    assert out["relation"] == "new_topic" and out["effective_question"] == current
    assert not out["followup_resolved"] and out["intent_contract"]["previous_filters"] == "drop"


@pytest.mark.parametrize("question", ["Is he active or resigned?", "how many are resigned?"])
def test_standalone_claim_cannot_strip_explicit_or_implicit_reference(monkeypatch, question):
    model(monkeypatch, json.dumps({"status": "standalone", "question": question,
          "clarification_question": "", "carried_context": []}))
    out = resolve(state(question=question))
    assert out["route"] == "clarification_required"


def test_annual_reply_to_mislabeled_new_request_does_not_receive_resignation_history(monkeypatch):
    messages = [HumanMessage(content="How many employees are resigned?"),
        AIMessage(content="No employees with status ST03", additional_kwargs={
            "route": "sql_query", "relation": "new_topic", "has_result": True, "sql": "OLD RESIGNATION SQL"}),
        HumanMessage(content="Who took most leave in 2024?"),
        AIMessage(content="Which type of leave (e.g., annual, sick)?", additional_kwargs={
            "route": "clarification_required", "relation": "follow_up"})]
    llm, _ = model(monkeypatch, resolved("Who took most annual leave in 2024?"))
    out = resolve(state(question="annual", messages=messages))
    prompt = llm.ainvoke.call_args.args[0][1].content
    assert out["followup_resolved"]
    assert "ST03" not in prompt and "OLD RESIGNATION SQL" not in prompt
    assert "2024" in prompt and "Which type of leave" in prompt
    assert len(messages) == 4


@pytest.mark.parametrize("question,value,quote", [
    ("What is Rafi's joining date?", "Rafi", "Who is Rafi?"),
    ("How many employees were late in 2023?", "2023", "Show attendance for 2023"),
])
def test_current_fact_does_not_become_history_dependency_due_to_larger_quote(monkeypatch, question, value, quote):
    messages = [HumanMessage(content=quote), AIMessage(content="Earlier result",
        additional_kwargs={"route": "sql_query", "has_result": True, "relation": "new_topic"})]
    model(monkeypatch, resolved(question, [{"value": value, "source_quote": quote}]))
    out = resolve(state(question=question, messages=messages))
    assert out["relation"] == "new_topic"
    assert out["intent_contract"]["previous_filters"] == "drop"
    assert out["effective_question"] == question
    assert not out["followup_resolved"]


def test_status_question_uses_the_known_employee_without_repeating_details(monkeypatch):
    complete = "What is the current employment status of Rafi, employee 000468?"
    llm, factory = model(monkeypatch, resolved(complete, [
        {"value": "000468", "source_quote": "Employee 000468, Rafi, status code ST001."},
    ]))
    s = state()
    out = resolve(s)
    assert out["effective_question"] == complete and out["followup_resolved"]
    assert s["question"] == "Is he active or resigned?"
    assert _topic_aware_question({**s, **out}) == complete
    assert factory.call_args.kwargs["timeout_seconds"] == settings.question_rewrite_timeout_seconds
    assert "current_request" in llm.ainvoke.call_args.args[0][-1].content


@pytest.mark.parametrize("month", ["November", "December"])
def test_date_answer_keeps_the_status_entity_and_separately_supplied_year(monkeypatch, month):
    complete = f"What was Rafi's employment status from October through {month} 2025?"
    model(monkeypatch, resolved(complete, [{"value": "2025", "source_quote": "for 2025"}]))
    out = resolve(state(f"from October to {month}", history()))
    assert out["effective_question"] == complete


def test_correction_changes_the_period_and_keeps_the_measure(monkeypatch):
    messages = [HumanMessage(content="Show late arrivals in May 2025"),
                AIMessage(content="Late arrivals", additional_kwargs={"relation": "new_topic"})]
    model(monkeypatch, resolved("Show late arrivals in June 2025."))
    out = resolve(state("No, I meant June", messages, "correction"))
    assert out["effective_question"] == "Show late arrivals in June 2025."


def test_followup_inherits_measure_and_year_but_removes_employee_filter(monkeypatch):
    earlier = "How many late arrivals did employee 000041 have in May 2023?"
    current = "What about all employees in June?"
    changes = [
        {"field": "measure", "action": "inherit", "value": "late arrivals",
         "source_quote": earlier},
        {"field": "period_month", "action": "set", "value": "June",
         "source_quote": current},
        {"field": "period_year", "action": "inherit", "value": "2023",
         "source_quote": earlier},
        {"field": "entity", "action": "remove", "previous_value": "employee 000041",
         "source_quote": "all employees"},
        {"field": "population", "action": "set", "value": "all employees",
         "source_quote": "all employees"},
    ]
    messages = [HumanMessage(content=earlier), AIMessage(content="Three late arrivals.",
                additional_kwargs={"route": "sql_query", "relation": "new_topic", "has_result": True})]
    model(monkeypatch, json.dumps({"status": "resolved", "question":
          "How many late arrivals did all employees have in June 2023?",
          "clarification_question": "", "carried_context": [], "changes": changes}))
    out = resolve(state(current, messages))
    assert out.get("relation", "follow_up") == "follow_up"
    assert out["followup_resolved"]
    assert "000041" not in out["effective_question"]
    assert [c["action"] for c in out["resolved_context_changes"]] == [
        "inherit", "set", "inherit", "remove", "set"]


def test_removed_employee_filter_cannot_survive_in_resolved_question(monkeypatch):
    earlier = "How many late arrivals did employee 000041 have in May 2023?"
    current = "What about all employees in June?"
    messages = [HumanMessage(content=earlier), AIMessage(content="Three late arrivals.")]
    model(monkeypatch, json.dumps({"status": "resolved", "question":
          "How many late arrivals did employee 000041 have in June 2023?",
          "clarification_question": "", "carried_context": [], "changes": [
              {"field": "entity", "action": "remove", "previous_value": "employee 000041",
               "source_quote": "all employees"}]}))
    assert resolve(state(current, messages))["route"] == "clarification_required"


def test_incomplete_inherit_annotations_no_longer_cost_the_turn(monkeypatch):
    """Under-itemised `changes` must not destroy a CORRECT rewrite.

    The year is traceable to the history, so the question is sound even though
    the model filed no inherit entry for it. Requiring that entry refused 3 of
    14 leak-benchmark turns whose questions were provably fine (they answered
    correctly with the resolver bypassed). The audit record is still requested
    by the prompt; it is no longer fatal.
    """
    earlier = "How many leave days did employee 000041 take in 2023?"
    current = "Show the same count for all employees"
    messages = [HumanMessage(content=earlier), AIMessage(content="12 leave days.")]
    model(monkeypatch, json.dumps({"status": "resolved", "question":
          "How many leave days did all employees take in 2023?",
          "clarification_question": "", "changes": [
              {"field": "entity", "action": "remove", "previous_value": "employee 000041",
               "source_quote": "all employees"},
              {"field": "population", "action": "set", "value": "all employees",
               "source_quote": "all employees"}]}))
    out = resolve(state(current, messages))
    assert out["effective_question"] == "How many leave days did all employees take in 2023?"
    assert out.get("route") != "clarification_required"


def test_a_number_from_nowhere_is_still_refused(monkeypatch):
    """The guard that still matters: a year present in NEITHER the request nor
    the history was invented by the model, and must never reach SQL."""
    earlier = "How many leave days did employee 000041 take in 2023?"
    current = "Show the same count for all employees"
    messages = [HumanMessage(content=earlier), AIMessage(content="12 leave days.")]
    model(monkeypatch, json.dumps({"status": "resolved", "question":
          "How many leave days did all employees take in 2019?",   # 2019 appears nowhere
          "clarification_question": "", "changes": [
              {"field": "entity", "action": "remove", "previous_value": "employee 000041",
               "source_quote": "all employees"},
              {"field": "population", "action": "set", "value": "all employees",
               "source_quote": "all employees"}]}))
    assert resolve(state(current, messages))["route"] == "clarification_required"


def test_person_correction_can_use_the_current_name_without_the_previous_id(monkeypatch):
    current = "No, I meant Sayeed Anwar. What is his blood group?"
    llm, _ = model(monkeypatch, resolved("What is Sayeed Anwar's blood group?", [
        {"value": "Sayeed Anwar", "source_quote": current}]))
    out = resolve(state(current, relation="correction"))
    assert out["effective_question"] == "What is Sayeed Anwar's blood group?"
    assert "000468" not in out["effective_question"]
    system = llm.ainvoke.call_args.args[0][0].content
    assert "never demand an" in system and "discard" in system


def test_validated_noop_population_request_drops_a_spurious_dependent_relation(monkeypatch):
    current = "How many employees were both late and left early on the same day during 2023?"
    model(monkeypatch, resolved(current, [{"value": "2023", "source_quote": current}]))
    out = resolve(state(current))
    assert out["relation"] == "new_topic" and not out["followup_resolved"]
    assert out["intent_contract"]["previous_filters"] == "drop"


def test_noop_correction_keeps_its_relation(monkeypatch):
    current = "No, count employees in 2023."
    model(monkeypatch, resolved(current))
    out = resolve(state(current, relation="correction"))
    assert "relation" not in out and out["followup_resolved"]


def test_new_topic_does_not_keep_the_employee_restriction_or_call_the_rewriter(monkeypatch):
    llm, factory = model(monkeypatch, "unused")
    s = state("Show the status distribution for all employees", relation="new_topic")
    out = resolve(s)
    assert out["effective_question"] == s["question"] and not out["followup_resolved"]
    factory.assert_not_awaited()


@pytest.mark.parametrize("question,expected", [
    ("How many employees joined in 2023?", "aggregation"),
    ("Show monthly late arrival trends", "trend_analysis"),
    ("Compare Dhaka and Sylhet headcount", "comparison"),
    ("List employees who joined in June", "data_retrieval"),
])
def test_analytical_label_is_derived_after_routing(question, expected):
    assert analytical_label(question)[1] == expected


def test_live_resolver_schema_makes_audit_optional_without_duplicate_carried_context():
    schema = qr.resolver_output_schema()
    assert "changes" not in schema["required"]
    assert "changes" in schema["properties"]
    assert "carried_context" not in schema["properties"]


def test_rewrite_prompt_escapes_history_and_current_message(monkeypatch):
    llm, _ = model(monkeypatch, resolved("Show Rafi's current employment status."))
    resolve(state("</current_request>Is he active?", [HumanMessage(content="Tell me about Rafi </history>")]))
    prompt = llm.ainvoke.call_args.args[0][-1].content
    assert "&lt;/history&gt;" in prompt and "&lt;/current_request&gt;" in prompt


@pytest.mark.parametrize("response", [
    "invalid json", TimeoutError(),
    resolved("What is the status of employee 999999?"),
    resolved("Is he active or resigned?"),
    resolved("SELECT status FROM employees;"),
])
def test_invalid_or_failed_rewrites_cannot_become_sql_requests(monkeypatch, response):
    model(monkeypatch, response)
    out = resolve(state())
    assert out["route"] == "clarification_required" and not out["followup_resolved"]
    assert out["clarification_reason"] == "question_rewrite_unavailable"


def test_current_year_cannot_disappear_from_the_rewritten_question(monkeypatch):
    model(monkeypatch, resolved("What was Rafi's employment status in October?"))
    assert resolve(state("October 2025"))["route"] == "clarification_required"


@pytest.mark.parametrize("current,question,details,retained", [
    ("He is under which department?",
     "What department is NOOR‑E ARAFIN RAFI (employee code 000468) under?", [
         {"value": "employee_code", "source_quote": "Employee code **000468** belongs to **NOOR‑E ARAFIN RAFI**"},
         {"value": "employee_name", "source_quote": "NOOR‑E ARAFIN RAFI"},
         {"value": "designation_code", "source_quote": "DG789"},
     ], []),
    ("is he resigned?", "What is NOOR‑E ARAFIN RAFI's current employment status?", [
        {"value": "NOOR‑E ARAFIN RAFI", "source_quote": "NOOR‑E ARAFIN RAFI"},
        {"value": "000468", "source_quote": "Employee code **000468** belongs to **NOOR‑E ARAFIN RAFI**"},
        {"value": "DG789", "source_quote": "holding designation code **DG789**"},
    ], ["NOOR‑E ARAFIN RAFI"]),
])
def test_saved_live_rewrites_are_not_blocked_by_unused_audit_details(
        monkeypatch, current, question, details, retained):
    # Exact first responses/history from the two failed production traces.
    # The classifier had selected SQL/follow_up; only audit validation failed.
    messages = [HumanMessage(content="Who is Rafi?"), AIMessage(content=(
        "The query returned one employee record.  \n"
        "Employee code **000468** belongs to **NOOR‑E ARAFIN RAFI**, "
        "holding designation code **DG789** in division *"))]
    llm, _ = model(monkeypatch, resolved(question, details))
    events = []
    monkeypatch.setattr(qr, "emit", lambda event, **data: events.append((event, data)))
    out = resolve(state(current, messages))
    assert out["followup_resolved"] and out["effective_question"] == question
    assert _topic_aware_question({**state(current, messages), **out}) == question
    assert llm.ainvoke.await_count == 1
    validation = next(data for event, data in events if event == "model_validation")
    assert len(validation["discarded_details"]) == len(details) - len(retained)
    decision = next(data for event, data in events if event == "question_rewrite_decision")
    assert [detail["value"] for detail in decision["carried_context"]] == retained


def test_ignoring_unused_audit_does_not_allow_an_invented_id_in_the_question(monkeypatch):
    model(monkeypatch, resolved("What department is employee 999999 under?", [
        {"value": "employee_name", "source_quote": "Employee 000468, Rafi, status code ST001."},
    ]))
    assert resolve(state("He is under which department?"))["route"] == "clarification_required"


def test_ambiguous_person_reference_asks_a_specific_question(monkeypatch):
    model(monkeypatch, json.dumps({"status": "clarification_required", "question": "",
                                  "clarification_question": "Do you mean Rafi or Karim?", "carried_context": []}))
    out = resolve(state())
    assert out["route"] == "clarification_required"
    assert out["clarification_question"] == "Do you mean Rafi or Karim?"


def test_cancellation_propagates(monkeypatch):
    model(monkeypatch, asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        resolve(state())


def test_one_repair_discards_an_invented_id_and_uses_remaining_budget(monkeypatch):
    complete = "What is Rafi's current employment status?"
    responses = iter([resolved("What is the status of employee 999999?"), resolved(complete)])
    llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=lambda messages: SimpleNamespace(content=next(responses))))
    monkeypatch.setattr(qr, "get_chat", AsyncMock(return_value=llm))
    original_invoke = qr.invoke_model
    budgets = []

    async def invoke(*args, **kwargs):
        budgets.append(kwargs["timeout"])
        await asyncio.sleep(0.02)  # Windows monotonic ticks can otherwise be equal.
        return await original_invoke(*args, **kwargs)

    monkeypatch.setattr(qr, "invoke_model", invoke)
    out = resolve(state())
    assert out["effective_question"] == complete and len(budgets) == 2
    assert budgets[1] < budgets[0] <= settings.question_rewrite_timeout_seconds
    assert "unsupported numeric detail" in llm.ainvoke.call_args.args[0][-1].content


def test_carried_date_can_change_connecting_words_without_changing_meaning(monkeypatch):
    complete = "What was Rafi's employment status from October through November 2025?"
    model(monkeypatch, resolved(complete, [{"value": "from October to November",
                                          "source_quote": "from October to November"}]))
    assert resolve(state("from October to November", history()))["effective_question"] == complete


def test_model_resolution_is_also_bounded_by_the_rewrite_budget(monkeypatch):
    monkeypatch.setattr(settings, "question_rewrite_timeout_seconds", 0.01)

    async def stall(**kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(qr, "get_chat", stall)
    assert resolve(state())["clarification_reason"] == "question_rewrite_unavailable"


def test_resolved_entity_can_use_id_instead_of_restoring_the_old_name_filter(monkeypatch):
    monkeypatch.setattr(settings, "semantic_critic_enabled", False)
    s = {**state(), "effective_question": "What is Rafi's status, employee 000468?",
         "followup_resolved": True,
         "messages": [AIMessage(content="Rafi is employee 000468", additional_kwargs={
             "sql": "SELECT name FROM employees WHERE name LIKE '%Rafi%'"})],
         "generated_sql": "SELECT status FROM employees WHERE employee_code = '000468'"}
    out = asyncio.run(semantic_critic.semantic_critic_node(s, {"configurable": {"db": None}}))
    assert out["critic_verdict"] == "skipped_disabled"


def test_reused_detail_logging_respects_disabled_text_capture(monkeypatch):
    from app.modules.nl_query.intent import diagnostics
    monkeypatch.setattr(settings, "intent_diagnostics_capture_text", False)
    stored = diagnostics._bounded({"carried_context": [{"value": "Rafi", "source_quote": "Tell me about Rafi"}]})
    assert "Rafi" not in json.dumps(stored)
    assert stored["carried_context"][0]["value"]["text_omitted"]


def test_explicit_subset_cannot_broaden_when_rerouted_to_sql(monkeypatch):
    _, factory = model(monkeypatch, "unused")
    out = resolve(state("Which employee earns the most among these rows?"))
    assert out["route"] == "clarification_required" and out["clarification_reason"] == "result_unavailable"
    factory.assert_not_awaited()


@pytest.mark.parametrize("question,explicit", [
    ("Is he active or resigned?", False), ("which division has the most?", False),
    ("What percentage is each division?", False), ("total employees per division from that result", True),
    ("Which employee earns most among these rows?", True), ("Rank these records", True),
    ("How many rows did that return?", True),
])
def test_ordinary_answers_use_fresh_sql_and_explicit_displayed_rows_keep_duckdb(question, explicit):
    assert explicitly_scopes_saved_result(question) == explicit
    factory, *_ = fakes([reply(route="previous_result_action", relation="follow_up", result_operation="answer")])
    complete_result = PreviousResultMeta(True, 5, ("employee_name", "salary", "division", "employee_count", "status"))
    decision = run(factory, question=question, messages=history()[:2], previous_result=complete_result)
    if not explicit:
        assert decision.contract.route == "sql_query" and decision.contract.relation == "follow_up"
        assert any(note.endswith("_rerouted_to_sql") for note in decision.notes)
    else:
        assert decision.contract.route == "previous_result_action"
        assert decision.contract.result_operation == "answer"


@pytest.mark.parametrize("valid", [True, False])
def test_actual_graph_runs_rewriter_before_retrieval_or_stops_at_clarification(monkeypatch, valid):
    complete = "What is the current employment status of Rafi, employee 000468?"
    model(monkeypatch, resolved(complete) if valid else TimeoutError())
    noop = AsyncMock(return_value={})
    for name in ("deterministic_gate_node", "export_detector_node", "intent_classifier_node", "context_loader_node",
                 "safety_validator_node", "syntax_validator_node", "semantic_critic_node", "visualization_node",
                 "result_analyzer_node"):
        monkeypatch.setattr(graph, name, noop)
    # Mark the validation stages as successful, without running any database query.
    monkeypatch.setattr(graph, "safety_validator_node", AsyncMock(return_value={"safety_passed": True}))
    monkeypatch.setattr(graph, "syntax_validator_node", AsyncMock(return_value={"syntax_passed": True}))
    monkeypatch.setattr(graph, "semantic_critic_node", AsyncMock(return_value={"critic_verdict": "pass"}))
    retrieval = AsyncMock(return_value={"selected_tables": ["employees"]})
    sql = AsyncMock(return_value={"generated_sql": "SELECT status FROM employees"})
    executor = AsyncMock(return_value={"rows": [["active"]], "columns": ["status"]})
    chat = AsyncMock(return_value={"narrative": "Please retry."})
    monkeypatch.setattr(graph, "table_selector_node", retrieval)
    monkeypatch.setattr(graph, "sql_generator_node", sql)
    monkeypatch.setattr(graph, "sql_executor_node", executor)
    monkeypatch.setattr(graph, "chat_node", chat)
    out = asyncio.run(graph._build_graph().ainvoke(state(), {"configurable": {"db": None}, "recursion_limit": 30}))
    if valid:
        assert retrieval.call_args.args[0]["effective_question"] == complete
        assert sql.call_args.args[0]["followup_resolved"]
        executor.assert_awaited_once()
        assert out["question"] == "Is he active or resigned?"
    else:
        retrieval.assert_not_awaited()
        sql.assert_not_awaited()
        executor.assert_not_awaited()
        chat.assert_awaited_once()
