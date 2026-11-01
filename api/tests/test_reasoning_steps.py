"""
tests/test_reasoning_steps.py
──────────────────────────────
Tests for U1 — the reasoning trace.

The property that matters most: the trace is PURE PRESENTATION. It must never
be able to alter pipeline behaviour, and it must make a retry cycle visible.
"""
from __future__ import annotations

from app.modules.chat.reasoning_steps import ReasoningTrace


def test_disabled_schema_sufficiency_does_not_change_user_trace():
    assert ReasoningTrace().observe("retrieval_sufficiency", {
        "retrieval_sufficiency": {"status": "disabled"}}) is None


def test_schema_retrieval_retry_is_visible_without_internal_evidence():
    step = ReasoningTrace().observe("retrieval_sufficiency", {
        "retrieval_sufficiency": {"status": "retry", "reasons": [{"table": "PRIVATE_DEBUG_NAME"}]}})
    assert step["status"] == "retry" and step["label"] == "Checking schema coverage"
    assert "PRIVATE_DEBUG_NAME" not in step["detail"]


def test_unknown_nodes_emit_no_step():
    """Internal plumbing is noise in a reasoning trace."""
    t = ReasoningTrace()
    assert t.observe("visualization", {"visualization": {}}) is None
    assert t.observe("export_detector", {"export_format": "pdf"}) is None


def test_retry_cycle_is_visible_as_attempt_numbers():
    """The whole point: a silent self-correction becomes legible."""
    t = ReasoningTrace()
    first = t.observe("sql_generator", {"generated_sql": "SELECT 1"})
    t.observe("syntax_validator", {"syntax_error": "no such column x"})
    second = t.observe("sql_generator", {"generated_sql": "SELECT 2"})
    assert first["attempt"] == 1 and first["status"] == "ok"
    assert second["attempt"] == 2 and second["status"] == "retry"
    assert "take 2" in second["detail"]


def test_syntax_error_marks_retry_with_reason():
    t = ReasoningTrace()
    s = t.observe("syntax_validator", {"syntax_error": 'column "u.branchCode" does not exist'})
    assert s["status"] == "retry"
    assert "branchCode" in s["detail"]


def test_critic_verdicts_are_distinguishable():
    """
    'reviewed and approved' vs 'never reviewed' are different claims about how
    much to trust a result, so they must not render identically.
    """
    t = ReasoningTrace()
    assert "answers what you asked" in t.observe("semantic_critic", {"critic_verdict": "pass"})["detail"]
    assert "not needed" in t.observe("semantic_critic", {"critic_verdict": "skipped_simple"})["detail"]
    assert "unavailable" in t.observe("semantic_critic", {"critic_verdict": "skipped_error"})["detail"]
    fail = t.observe("semantic_critic",
                     {"critic_verdict": "fail", "critic_issues": ["grain: extra GROUP BY column"]})
    assert fail["status"] == "retry" and "grain" in fail["detail"]
    advisory = t.observe("semantic_critic", {"critic_verdict":"advisory"})
    assert advisory['status']=='ok' and 'not revised' in advisory['detail']


def test_table_selection_summarises_without_flooding():
    t = ReasoningTrace()
    s = t.observe("table_selector", {"selected_tables": [f"t{i}" for i in range(12)]})
    assert "most relevant" in s["detail"]
    assert "and 9 more" in s["detail"]


def test_no_tables_is_an_error_step():
    t = ReasoningTrace()
    assert t.observe("table_selector", {"selected_tables": []})["status"] == "error"


def test_execution_reports_rows_and_time():
    t = ReasoningTrace()
    s = t.observe("sql_executor", {"row_count": 95, "exec_ms": 812})
    assert s["status"] == "ok" and s["detail"] == "got 95 rows back in 812 ms"


def test_singular_row_wording():
    t = ReasoningTrace()
    assert "1 row back" in t.observe("sql_executor", {"row_count": 1, "exec_ms": 5})["detail"]


def test_error_message_wins_over_normal_description():
    t = ReasoningTrace()
    s = t.observe("sql_executor", {"error_message": "ORA-00942: table or view does not exist"})
    assert s["status"] == "error" and "ORA-00942" in s["detail"]


def test_sequence_numbers_are_monotonic():
    t = ReasoningTrace()
    seqs = [t.observe(n, {})["seq"] for n in
            ("intent_classifier", "table_selector", "sql_generator", "sql_executor")]
    assert seqs == sorted(seqs) and len(set(seqs)) == 4


def test_observe_never_mutates_the_node_output():
    """Pure presentation: the trace must not touch graph state."""
    t = ReasoningTrace()
    out = {"selected_tables": ["a", "b"], "row_count": 2}
    snapshot = dict(out)
    t.observe("table_selector", out)
    assert out == snapshot


# ─────────────────────────────────────────────────────────────────────────────
# `next` — what the UI should show as in-flight until the real step arrives
# ─────────────────────────────────────────────────────────────────────────────
#
# PRODUCTION, 2026-10-07: the frontend predicted the next step from a static map
# that assumed the SQL path, so after the classifier it always showed "Opening
# the datasource". On a CONVERSATIONAL turn the graph goes
# intent_classifier -> chat_node and context_loader never runs at all, so the UI
# spun on a node the route had already excluded until chat_node finished.
#
# The prediction now comes from here, because only the backend knows the route at
# the moment the step is emitted.

import pytest

from app.modules.chat.reasoning_steps import _STEP_LABELS


def _step(node: str, out: dict) -> dict:
    return ReasoningTrace().observe(node, out)


@pytest.mark.parametrize("route, expected_node", [
    ("sql_query",              "question_resolver"),
    ("previous_result_action", "previous_result"),
    ("conversational",         "chat_node"),
    ("schema_exploration",     "schema_exploration"),
    ("clarification_required", "chat_node"),
])
def test_the_step_after_the_classifier_follows_the_route(route, expected_node):
    step = _step("intent_classifier", {"intent_contract": {}, "route": route})
    assert step["next"] == _STEP_LABELS[expected_node][1]


def test_a_conversational_turn_never_predicts_opening_the_datasource():
    """The exact production symptom, pinned as its own case."""
    step = _step("intent_classifier", {"intent_contract": {}, "route": "conversational"})
    assert step["next"] == "Thinking about how to answer"
    assert "datasource" not in step["next"].lower()


def test_an_unknown_route_predicts_nothing_rather_than_guessing():
    """
    A route this map has not been taught about must draw NO pending row. Guessing
    is what produced the bug; an absent row is merely a UI that does not
    anticipate, which is the state the trace was in before predictions existed.
    """
    assert _step("intent_classifier", {"intent_contract": {}, "route": "something_new"})["next"] == ""


# ── The straight-line SQL path ───────────────────────────────────────────────

@pytest.mark.parametrize("node, expected_node", [
    ("context_loader",   "table_selector"),
    ("table_selector",   "query_requirements"),
    ("query_requirements", "sql_generator"),
    ("sql_generator",    "safety_validator"),
    ("safety_validator", "syntax_validator"),
    ("syntax_validator", "requirements_check"),
    ("requirements_check", "semantic_critic"),
    ("semantic_critic",  "sql_executor"),
    ("sql_executor",     "result_judge"),
    ("result_judge",     "result_analyzer"),
])
def test_the_sql_path_predicts_its_successor(node, expected_node):
    assert _step(node, {})["next"] == _STEP_LABELS[expected_node][1]


def test_a_terminal_node_predicts_nothing():
    """
    result_analyzer and chat_node END the turn. A pending row after them is a
    step drawn past the end of the turn, which never resolves.
    """
    for node in ("result_analyzer", "chat_node"):
        assert _step(node, {})["next"] == ""


def test_an_errored_node_predicts_nothing():
    """An error is terminal for the turn — nothing runs after it to spin on."""
    step = _step("sql_executor", {"error_message": "ORA-00942: table or view does not exist"})
    assert step["status"] == "error"
    assert step["next"] == ""


# ── previous_result REROUTES rather than continues ───────────────────────────

def test_previous_result_predicts_the_pipeline_only_when_it_reroutes_to_it():
    """
    route_previous_result() sends the turn to the SQL pipeline when the stored
    rows cannot answer the question, and otherwise to "done" — the clarification
    case included, since that node writes its own narrative. So exactly one
    successor is worth predicting, and reusing the classifier's map here would
    wrongly predict `previous_result` after itself.
    """
    rerouted = _step("previous_result", {"route": "sql_query"})
    assert rerouted["next"] == _STEP_LABELS["question_resolver"][1]

    for terminal_route in ("previous_result_action", "clarification_required"):
        assert _step("previous_result", {"route": terminal_route})["next"] == ""


@pytest.mark.parametrize("route,next_node", [("sql_query", "context_loader"), ("clarification_required", "chat_node")])
def test_rewrite_step_predicts_the_actual_next_path(route, next_node):
    step = _step("question_resolver", {"route": route, "followup_resolved": route == "sql_query"})
    assert step["next"] == _STEP_LABELS[next_node][1]


# ── Contract ─────────────────────────────────────────────────────────────────

def test_every_predicted_label_is_a_real_step_label():
    """
    The UI replaces the predicted row with the real step when it lands. If a
    prediction's wording did not match the label that eventually arrives, the row
    would appear to be replaced by a DIFFERENT step rather than completed.
    """
    from app.modules.chat.reasoning_steps import (
        _NEXT_AFTER_CLASSIFIER, _NEXT_AFTER_PREVIOUS_RESULT, _NEXT_NODE,
    )

    known = set(_STEP_LABELS)
    for mapping in (_NEXT_NODE, _NEXT_AFTER_CLASSIFIER, _NEXT_AFTER_PREVIOUS_RESULT):
        assert set(mapping.values()) <= known, (
            "a prediction names a node that emits no step, so the predicted row "
            "would never be replaced"
        )


def test_every_step_carries_next_even_when_empty():
    """
    The field is always present, and "" is a real answer meaning "draw nothing".
    The frontend reads it with `??` so that "" is honoured; a missing key would
    send it to its legacy fallback map instead and resurrect the phantom row.
    """
    for node in _STEP_LABELS:
        assert "next" in _step(node, {})


def test_reverification_verdicts_are_described():
    """ORBHRM plan B3 — a confirmed fix and a still-failing revision read differently."""
    t = ReasoningTrace()
    assert "fixed" in t.observe("semantic_critic", {"critic_verdict": "verified_fix"})["detail"]
    s = t.observe("semantic_critic", {"critic_verdict": "fail_final", "critic_issues": ["grain"]})
    assert "concerns remain" in s["detail"] and "grain" in s["detail"]
