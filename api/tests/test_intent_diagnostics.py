"""Diagnostic records preserve decision evidence without affecting routing."""
import asyncio
import json
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage
import pytest

from app.core.config import settings
from app.modules.nl_query.intent import diagnostics as diag
from app.modules.nl_query.intent.classifier import classify_turn, normalize
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.history import PreviousResultMeta


@pytest.fixture
def records(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "intent_diagnostics_enabled", True)
    monkeypatch.setattr(settings, "intent_diagnostics_dir", str(tmp_path))
    monkeypatch.setattr(settings, "intent_diagnostics_capture_text", True)
    monkeypatch.setattr(settings, "intent_diagnostics_max_bytes", 10485760)
    monkeypatch.setattr(settings, "intent_diagnostics_max_text_chars", 65536)

    def read():
        return [json.loads(line) for line in diag.diagnostic_path().read_text(encoding="utf-8").splitlines()]

    return read


class FakeLLM:
    model_name = "test-model"

    def __init__(self, *replies):
        self.replies = list(replies)

    async def ainvoke(self, messages):
        await asyncio.sleep(0)
        result = self.replies.pop(0)
        if isinstance(result, BaseException):
            raise result
        return SimpleNamespace(content=result)


def test_retry_records_original_output_rejected_output_and_actual_context(records):
    model = FakeLLM("invalid-json", IntentContract(route="sql_query", relation="new_topic").model_dump_json())

    async def factory(**kwargs):
        return model

    question = "show employee counts " + "x" * 400 + " for resigned employees"
    decision = asyncio.run(classify_turn(question=question, messages=[],
                                        previous_result=PreviousResultMeta(), tenant_id="t", db=None, get_chat=factory))
    events = records()
    assert {r["diagnostic_id"] for r in events} == {decision.diagnostic_id}
    assert decision.to_state()["intent_diagnostic_id"] == decision.diagnostic_id
    start = next(r["data"] for r in events if r["event"] == "classification_start")
    assembled = next(r["data"] for r in events if r["event"] == "classifier_context")
    assert start["question"] == question
    assert assembled["current_turn_clipped"] is True
    assert "for resigned employees" not in assembled["assembled_input"]
    responses = [r["data"] for r in events if r["event"] == "model_response"]
    assert responses[0]["content"] == "invalid-json"
    requests = [r["data"] for r in events if r["event"] == "model_request"]
    assert [r["attempt"] for r in requests] == [1, 2]
    assert "rejected" in requests[1]["messages"][-1]["content"]
    assert events[-1]["data"]["source"] == "lightweight"


def test_rewrite_logs_rejected_and_accepted_questions_with_original_and_correlation(monkeypatch, records, caplog):
    from app.modules.nl_query.agent.nodes import question_resolver as node
    from app.core.config import settings as app_settings
    # Needs a REJECTED rewrite, which requires enforcement (opt-in since 2026-11-02).
    monkeypatch.setattr(app_settings, "question_rewrite_validation_enforced", True)

    def response(question):
        return json.dumps({"status": "resolved", "question": question,
                           "clarification_question": "", "carried_context": []})

    rejected = "What department is employee 999999 under?"
    accepted = "What department is Rafi under?"
    model = FakeLLM(response(rejected), response(accepted))

    async def factory(**kwargs):
        return model

    monkeypatch.setattr(node, "get_chat", factory)
    state = {"question": "He is under which department?", "tenant_id": "t", "relation": "follow_up",
             "messages": [HumanMessage(content="Who is Rafi?"), AIMessage(content="Rafi is employee 000468.")]}
    with caplog.at_level("INFO", logger=diag.logger.name), diag.diagnostic_scope(diagnostic_id="rewrite-case"):
        out = asyncio.run(node.question_resolver_node(state, {"configurable": {"db": None}}))
    events = records()
    candidates = [event for event in events if event["event"] == "question_rewrite_candidate"]
    assert [event["data"]["generated_question"] for event in candidates] == [rejected, accepted]
    assert all(event["data"]["question"] == state["question"] for event in candidates)
    assert all(event["diagnostic_id"] == "rewrite-case" for event in events)
    assert out["effective_question"] == accepted
    logs = [r.getMessage() for r in caplog.records if r.name == diag.logger.name]
    assert any(rejected in log and state["question"] in log and "rewrite-case" in log for log in logs)
    assert any(accepted in log and '"validation": "resolved"' in log for log in logs)


@pytest.mark.parametrize("event", ["question_rewrite_candidate", "question_rewrite_decision"])
def test_rewrite_console_and_file_logs_respect_disabled_text_capture(monkeypatch, records, caplog, event):
    monkeypatch.setattr(settings, "intent_diagnostics_capture_text", False)
    with caplog.at_level("INFO", logger=diag.logger.name), diag.diagnostic_scope(diagnostic_id="private-rewrite"):
        diag.emit(event, question="private original question", generated_question="private generated question",
                  effective_question="private accepted question", validation="failed")
    captured = records()[-1]
    logs = [r.getMessage() for r in caplog.records if r.name == diag.logger.name]
    for text in (json.dumps(captured), *logs):
        assert "private original question" not in text
        assert "private generated question" not in text
        assert "private accepted question" not in text
    assert logs and "private-rewrite" in logs[-1]
    assert captured["data"]["generated_question"]["text_omitted"]


def test_normalization_records_raw_relation_rule_precedence_and_final_relation(records):
    contract = IntentContract(route="sql_query", relation="follow_up", previous_filters="drop")
    with diag.diagnostic_scope(diagnostic_id="normalization-case"):
        normalized, notes = normalize(contract, has_history=True, previous_result=PreviousResultMeta(),
                                      question="all employees", previous_question="employee 41")
    event = records()[-1]["data"]
    assert event["before"]["relation"] == "follow_up"
    assert event["after"]["relation"] == normalized.relation == "new_topic"
    assert event["winners"]["relation"]["rank"] == "CONCRETE"
    assert event["notes"] == notes


def test_concurrent_classifications_keep_separate_correlation_ids(records):
    async def run(question):
        async def factory(**kwargs):
            return FakeLLM(IntentContract(route="sql_query", relation="new_topic").model_dump_json())
        return await classify_turn(question=question, messages=[], previous_result=PreviousResultMeta(),
                                   tenant_id=question, db=None, get_chat=factory)

    async def both():
        return await asyncio.gather(run("tenant-one"), run("tenant-two"))

    first, second = asyncio.run(both())
    assert first.diagnostic_id != second.diagnostic_id
    for r in records():
        assert r["diagnostic_id"] == {"tenant-one": first.diagnostic_id, "tenant-two": second.diagnostic_id}[r["tenant_id"]]
    assert diag._CONTEXT.get() is None


def test_gate_and_graph_edge_share_query_id_without_recording_db_config_or_rows(records):
    from app.modules.nl_query.intent.conversational_gate import classify_conversational
    from app.modules.nl_query.agent.edges import route_after_turn_detection

    async def factory(**kwargs):
        return FakeLLM("ACK")

    @diag.trace_node("deterministic_gate")
    async def node(state, config):
        label, _ = await classify_conversational(question=state["question"], previous_answer="done",
                                                 tenant_id="t", db=None, get_chat=factory)
        assert label == "ACK"
        return {"route": "conversational", "intent_source": "gate"}

    state = {"intent_diagnostic_id": "query-123", "question": "very good", "tenant_id": "t",
             "db_config": {"password": "never-log-this-password"}, "rows": [["never-log-this-row"]]}
    result = asyncio.run(node(state, {}))
    assert route_after_turn_detection({**state, **result}) == "conversation"
    events = records()
    assert {r["diagnostic_id"] for r in events} == {"query-123"}
    assert {r["event"] for r in events} >= {"node_start", "gate_context", "model_request", "model_response", "gate_result", "node_end", "routing"}
    assert events[-1]["data"]["next_edge"] == "conversation"
    assert "never-log-this" not in json.dumps(events)


def test_domain_context_obeys_text_capture_switch(records, monkeypatch):
    from app.modules.nl_query.intent.conversational_gate import is_in_domain

    monkeypatch.setattr(settings, "intent_diagnostics_capture_text", False)

    async def factory(**kwargs):
        return FakeLLM("DOMAIN")

    asyncio.run(is_in_domain(question="Which department?", previous_answer="",
        conversation_context="private-person-context", blurb="employee records",
        tenant_id="t", db=None, get_chat=factory))
    events = records()
    gate = next(r for r in events if r["event"] == "gate_context")
    assert "conversation_context" in gate["data"]["inputs"]
    assert "private-person-context" not in json.dumps(events)


def test_failed_verifier_records_candidates_rejection_and_final_fallback(records):
    async def factory(**kwargs):
        return FakeLLM(TimeoutError()) if kwargs.get("model_override") else FakeLLM(
            IntentContract(route="previous_result_action", relation="follow_up", result_operation="answer").model_dump_json())
    history = [HumanMessage(content="employees by division"), AIMessage(content="Accounts 5", additional_kwargs={"route": "sql_query"})]
    decision = asyncio.run(classify_turn(question="which is highest?", messages=history,
                                        previous_result=PreviousResultMeta(True, 2, ("division", "count")),
                                        tenant_id="t", db=None, get_chat=factory))
    assert decision.source == "fallback"
    events = records()
    escalation = next(r["data"] for r in events if r["event"] == "escalation")
    assert "lightweight_timeout" in escalation["reasons"]
    rejected = next(r["data"] for r in events if r["event"] == "verifier_rejected")
    assert rejected["reason"] == "route outside candidates"
    assert events[-1]["data"]["route"] == "clarification_required"


def test_cancellation_is_recorded_and_propagated(records):
    @diag.trace_node("intent_classifier")
    async def node(state, config):
        raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(node({"intent_diagnostic_id": "cancel-case"}, {}))
    assert records()[-1]["event"] == "node_cancelled"
    assert diag._CONTEXT.get() is None


def test_logging_failure_does_not_change_classification(monkeypatch, records):
    def broken_logger():
        raise OSError("read-only filesystem")
    monkeypatch.setattr(diag, "_file_logger", broken_logger)

    async def factory(**kwargs):
        return FakeLLM(IntentContract(route="sql_query", relation="new_topic").model_dump_json())
    decision = asyncio.run(classify_turn(question="count employees", messages=[],
                                        previous_result=PreviousResultMeta(), tenant_id="t", db=None, get_chat=factory))
    assert decision.contract.route == "sql_query"


def test_exception_details_keep_cause_and_location_without_common_credentials():
    try:
        raise OSError(121, "connection failed postgresql://user:private-value@host/db api_key=private-key Bearer private-bearer")
    except OSError as exc:
        details = diag.error_details(exc)
    assert details["errno"] == 121
    assert details["stack"][-1]["function"] == "test_exception_details_keep_cause_and_location_without_common_credentials"
    assert "connection failed" in details["error_message"]
    assert not any(secret in details["error_message"] for secret in ("private-value", "private-key", "private-bearer"))


def test_large_text_has_explicit_truncation_and_rotation_is_bounded(monkeypatch, records):
    monkeypatch.setattr(settings, "intent_diagnostics_max_bytes", 1200)
    monkeypatch.setattr(settings, "intent_diagnostics_backups", 2)
    monkeypatch.setattr(settings, "intent_diagnostics_max_text_chars", 500)
    with diag.diagnostic_scope(diagnostic_id="rotation-case"):
        for i in range(8):
            diag.emit("context", question="x" * 1000, index=i)
    files = list(diag.diagnostic_path().parent.glob("intent-diagnostics-*.jsonl*"))
    assert len(files) == 3
    text = records()[-1]["data"]["question"]
    assert text["truncated"] is True and text["original_chars"] == 1000
    assert len(text["text"]) == 500 and len(text["sha256"]) == 64


def test_text_capture_can_be_disabled(monkeypatch, records):
    monkeypatch.setattr(settings, "intent_diagnostics_capture_text", False)
    with diag.diagnostic_scope(diagnostic_id="metadata-only"):
        diag.emit("context", question="sensitive question", route="sql_query")
    data = records()[-1]["data"]["question"]
    assert data["text_omitted"] and data["original_chars"] == len("sensitive question")
    assert "sensitive question" not in json.dumps(records())
    assert records()[-1]["data"]["route"] == "sql_query"


@pytest.mark.parametrize("relation, history_count", [("new_topic", 0), ("follow_up", 2), ("correction", 2)])
def test_sql_context_records_the_exact_prompt_sent_after_history_policy(monkeypatch, records, relation, history_count):
    from app.modules.nl_query.agent.nodes import sql_generator as node

    async def empty(**kwargs):
        return ""

    async def schema(**kwargs):
        return "CREATE TABLE employees (id INT)", []

    async def model_name(**kwargs):
        return "test-sql-model"

    sent = []

    class SQLModel:
        async def astream(self, messages):
            sent.extend(messages)
            yield SimpleNamespace(content="SELECT 1", response_metadata={}, additional_kwargs={})

    async def factory(**kwargs):
        return SQLModel()

    monkeypatch.setattr(node, "fetch_few_shot_examples", empty)
    monkeypatch.setattr(node, "fetch_known_mistakes", empty)
    monkeypatch.setattr(node.code_grounding, "grounding_for_question", empty)
    monkeypatch.setattr(node.context_builder, "build_schema_context", schema)
    monkeypatch.setattr(node, "resolve_model_name", model_name)
    monkeypatch.setattr(node, "get_chat", factory)
    monkeypatch.setattr(node.context_builder, "build_sql_prompt", lambda **kw: f"{kw['conversation_history']}\n{kw['schema_context']}\n{kw['question']}")
    state = {"datasource_id": "ds", "schema_name": "public", "tenant_id": "t", "question": "and in June?",
             "selected_tables": ["employees"], "route": "sql_query", "relation": relation,
             "messages": [HumanMessage(content="counts in May 2023"), AIMessage(content="5", additional_kwargs={
                 "route": "sql_query", "relation": "new_topic", "sql": "SELECT COUNT(*) FROM employees"})]}
    with diag.diagnostic_scope(diagnostic_id="sql-context-case"):
        asyncio.run(node.sql_generator_node(state, {"configurable": {"db": None}}))
    event = next(r["data"] for r in records() if r["event"] == "sql_context")
    assert event["included_history_count"] == history_count
    assert [m.type for m in sent] == ["system", "human"]
    assert event["prompt"] == sent[-1].content
    if relation == "new_topic":
        assert "May 2023" not in event["prompt"]
    elif relation == "correction":
        assert event["included_history"][-1]["metadata"]["corrected_by_user"] is True
