"""
tests/test_intent_contract.py
──────────────────────────────
The structured intent contract: schema shape handed to the model, validation,
consistency rules, and the legacy-label projection every existing consumer
still depends on. Pure — no model, no database.
"""
from __future__ import annotations

import json

import pytest

from app.modules.nl_query.intent.contract import (
    canonical_relation,
    MAX_CLARIFICATION_CHARS,
    MAX_EVIDENCE_CHARS,
    MAX_EVIDENCE_ITEMS,
    ROUTES,
    IntentContract,
    clarification_contract,
    consistency_issues,
    legacy_intent_to_route,
    model_output_schema,
    to_legacy_intent,
)

from app.modules.nl_query.intent.contract import (
    MAX_CLARIFICATION_CHARS,
    MAX_EVIDENCE_CHARS,
    MAX_EVIDENCE_ITEMS,
    ROUTES,
    IntentContract,
    clarification_contract,
    consistency_issues,
    legacy_intent_to_route,
    model_output_schema,
    to_legacy_intent,
)


def _c(**over) -> IntentContract:
    base = dict(route="sql_query", relation="new_topic")
    base.update(over)
    return IntentContract(**base)


# ── Model-facing schema ──────────────────────────────────────────────────────
def test_every_field_is_required_in_the_model_schema():
    """Small models emit uniform output when no key is optional."""
    schema = model_output_schema()
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False


def test_no_value_is_an_explicit_none_choice_not_json_null():
    """Measured: nullable enums let a 3B model fill result_operation for greetings."""
    props = model_output_schema()["properties"]
    assert "none" in props["result_operation"]["enum"]
    assert "previous_filters" not in props  # resolved field by field downstream
    assert "analytical_operations" not in props  # assigned near SQL planning
    assert "presentation_action" not in props  # derived from the request in code
    assert "anyOf" not in json.dumps(props["result_operation"])


def test_restricted_schema_narrows_routes_for_the_verifier():
    schema = model_output_schema(["sql_query", "clarification_required"])
    assert schema["properties"]["route"]["enum"] == ["sql_query", "clarification_required"]


def test_schema_carries_no_cosmetic_titles_or_docstring():
    dumped = json.dumps(model_output_schema())
    assert '"title"' not in dumped and '"description"' not in dumped


# ── Validation ───────────────────────────────────────────────────────────────
def test_none_strings_normalise_to_null():
    c = IntentContract.model_validate_json(json.dumps({
        "route": "sql_query", "relation": "new_topic", "analytical_operations": [],
        "presentation_action": "none", "result_operation": "none",
        "previous_filters": "none", "clarification_question": "", "evidence": [],
    }))
    assert c.result_operation is None and c.previous_filters is None and c.clarification_question is None


# ── intent-v6: three relations, two fields removed ───────────────────────────
def test_the_model_is_offered_exactly_three_relations():
    assert model_output_schema()["properties"]["relation"]["enum"] == ["new_topic", "follow_up", "correction"]


def test_removed_fields_are_not_requested_from_the_model():
    props = model_output_schema()["properties"]
    assert "requires_clarification" not in props and "chart_type" not in props


@pytest.mark.parametrize("old, new", [
    ("topic_switch", "new_topic"), ("continuation", "follow_up"), ("refinement", "follow_up"),
    ("new_topic", "new_topic"), ("follow_up", "follow_up"), ("correction", "correction"),
    ("", ""), (None, ""),
])
def test_canonical_relation(old, new):
    assert canonical_relation(old) == new


def test_pre_v6_output_is_translated_not_rejected():
    # A verifier that has not caught up must not turn a vocabulary lag into an
    # escalation or a clarification.
    c = IntentContract.model_validate({
        "route": "sql_query", "relation": "refinement",
        "requires_clarification": False, "chart_type": "pie_chart",
    })
    assert c.relation == "follow_up"


def test_other_unknown_fields_are_still_rejected():
    with pytest.raises(Exception):
        IntentContract.model_validate({"route": "sql_query", "relation": "new_topic", "chart_kind": "x"})


def test_keep_with_new_topic_is_a_contradiction_only_with_history():
    c = _c(relation="new_topic", previous_filters="keep")
    assert "previous_filters_keep_on_new_topic" in consistency_issues(c, has_history=True)
    assert consistency_issues(c, has_history=False) == []
    assert consistency_issues(_c(relation="follow_up", previous_filters="keep"), has_history=True) == []


def test_unknown_route_is_rejected():
    with pytest.raises(Exception):
        IntentContract(route="drop_tables", relation="new_topic")


def test_extra_fields_are_rejected():
    with pytest.raises(Exception):
        IntentContract.model_validate({"route": "sql_query", "relation": "new_topic", "confidence": 0.99})


def test_overlong_free_text_is_truncated_not_rejected():
    """A cosmetic overrun must not turn a correct route into an escalation."""
    c = _c(evidence=["x" * 1000] * 10, route="clarification_required",
           requires_clarification=True, clarification_question="q" * 1000)
    assert len(c.evidence) == MAX_EVIDENCE_ITEMS
    assert all(len(e) <= MAX_EVIDENCE_CHARS for e in c.evidence)
    assert len(c.clarification_question) <= MAX_CLARIFICATION_CHARS


def test_duplicate_operations_are_collapsed():
    assert _c(analytical_operations=["trend", "trend", "comparison"]).analytical_operations == ["trend", "comparison"]


# ── Consistency ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("kwargs, issue", [
    (dict(route="previous_result_action", relation="follow_up"), "previous_result_without_operation"),
    (dict(route="previous_result_action", result_operation="rerender"), "rerender_without_chart"),
    (dict(route="previous_result_action", result_operation="export"), "export_without_export_action"),
    (dict(route="previous_result_action", result_operation="answer", presentation_action="chart"), "answer_with_presentation_action"),
    (dict(route="conversational", analytical_operations=["aggregation"]), "operations_on_non_data_route"),
])
def test_contradictions_are_detected(kwargs, issue):
    assert issue in consistency_issues(_c(**kwargs))


@pytest.mark.parametrize("kwargs", [
    dict(route="sql_query", analytical_operations=["aggregation", "trend"]),
    dict(route="previous_result_action", relation="follow_up", result_operation="export", presentation_action="export_excel"),
    dict(route="previous_result_action", relation="follow_up", result_operation="rerender", presentation_action="chart"),
    dict(route="previous_result_action", relation="follow_up", result_operation="answer"),
    dict(route="clarification_required"),
])
def test_coherent_decisions_have_no_issues(kwargs):
    assert consistency_issues(_c(**kwargs)) == []


def test_fallback_is_a_clarification():
    assert clarification_contract(has_history=True).route == "clarification_required"
    assert clarification_contract(has_history=False).relation == "new_topic"
    assert consistency_issues(clarification_contract(has_history=True)) == []


# ── Legacy projection ────────────────────────────────────────────────────────
@pytest.mark.parametrize("kwargs, legacy", [
    (dict(route="sql_query"), "data_retrieval"),
    (dict(route="sql_query", analytical_operations=["aggregation", "trend"]), "trend_analysis"),
    (dict(route="sql_query", analytical_operations=["comparison", "anomaly"]), "anomaly_detection"),
    (dict(route="clarification_required", requires_clarification=True), "ambiguous"),
    (dict(route="schema_exploration"), "schema_exploration"),
    (dict(route="previous_result_action", result_operation="answer"), "previous_result_action"),
])
def test_legacy_label_projection(kwargs, legacy):
    assert to_legacy_intent(_c(**kwargs)) == legacy


def test_every_route_round_trips_through_its_legacy_label():
    for route in ROUTES:
        c = _c(route=route, result_operation="answer" if route == "previous_result_action" else None,
               requires_clarification=route == "clarification_required")
        assert legacy_intent_to_route(to_legacy_intent(c)) == route


def test_unknown_legacy_label_has_no_route():
    assert legacy_intent_to_route("something_else") is None
    assert legacy_intent_to_route(None) is None
