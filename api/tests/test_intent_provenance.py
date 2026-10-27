"""
tests/test_intent_provenance.py
────────────────────────────────
Decision provenance: WHY a turn got its route/relation, not just WHAT.

Pins three things:
  * every path that decides a route also records who decided it (no blank rows);
  * the recorded reasons are stable CODES, never user text — the property that
    makes storing them in chat_messages safe;
  * empty provenance is persisted as NULL ("unknown"), not as an empty value
    that would read as "decided, with no reasons".
Pure — no model, no database.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from app.core.config import settings
from app.modules.chat.service import _intent_provenance
from app.modules.nl_query.agent.nodes import deterministic_gate, export_detector
from app.modules.nl_query.intent.classifier import (
    IntentDecision, escalation_reasons, normalize,
)
from app.modules.nl_query.intent.contract import PROMPT_VERSION, IntentContract
from app.modules.nl_query.intent.history import PreviousResultMeta
from app.modules.nl_query.previous_result import ReuseOutcome

# A code is lower-case words joined by _ : - . — never spaces, never quotes,
# so no fragment of a user's message can hide inside one.
_CODE = re.compile(r"^[a-z0-9_:.\-]+$")

NO_RESULT = PreviousResultMeta(False, 0, ())


def _c(**kw) -> IntentContract:
    base = {"route": "sql_query", "relation": "new_topic"}
    base.update(kw)
    return IntentContract(**base)


# ── IntentDecision -> graph state ────────────────────────────────────────────
def test_decision_publishes_its_provenance_to_state():
    d = IntentDecision(
        _c(), "verifier",
        escalation_reasons=["cautious_relation:correction"],
        notes=["relation_forced_correction_marker"],
    )
    out = d.to_state()
    assert out["intent_source"] == "verifier"
    assert out["intent_escalations"] == ["cautious_relation:correction"]
    assert out["intent_notes"] == ["relation_forced_correction_marker"]
    assert out["intent_prompt_version"] == PROMPT_VERSION


def test_state_lists_are_copies_not_aliases():
    reasons = ["model_requested_clarification"]
    out = IntentDecision(_c(), "verifier", escalation_reasons=reasons).to_state()
    out["intent_escalations"].append("mutated")
    assert reasons == ["model_requested_clarification"]


def test_prompt_version_fits_its_column():
    # chat_messages.intent_prompt_version is VARCHAR(20).
    assert len(PROMPT_VERSION) <= 20


# ── Codes, never text ────────────────────────────────────────────────────────
# A spread of contracts and facts that exercises every normalize() rule and
# every escalation reason, each fed a question containing characters a code
# must never contain.
_QUESTIONS = [
    "sorry, I meant early departures — not \"late\" ones",
    "forget that, how many employees joined in 2023?",
    "which district is highest?",
    "list them all, please",
    "how many employees are there in total?",
    "show me attendance",
]
_CONTRACTS = [
    _c(),
    _c(relation="continuation", previous_filters="drop"),
    _c(route="clarification_required", relation="refinement", requires_clarification=True),
    _c(route="previous_result_action", relation="continuation", result_operation="answer"),
    _c(route="conversational", relation="new_topic"),
    _c(relation="correction"),
    _c(chart_type="pie_chart"),
]


@pytest.mark.parametrize("question", _QUESTIONS)
@pytest.mark.parametrize("contract", _CONTRACTS)
def test_notes_and_escalations_are_codes(question, contract):
    for has_history in (False, True):
        for prev in (NO_RESULT, PreviousResultMeta(True, 1, ("HOLIDAYS",)),
                     PreviousResultMeta(True, 500, ("DISTRICT", "N"))):
            fixed, notes = normalize(contract, has_history=has_history, previous_result=prev,
                                     question=question, previous_question="late arrivals in May 2023")
            reasons = escalation_reasons(fixed, previous_result=prev,
                                         export_format_hint="", question=question)
            for code in notes + reasons:
                assert _CODE.match(code), f"not a code: {code!r}"


# ── Deterministic decisions are attributed, not blank ────────────────────────
BASE_STATE = {
    "question": "", "tenant_id": "t", "datasource_id": "00000000-0000-0000-0000-000000000001",
    "schema_name": "ORBHRM", "conversation_id": "00000000-0000-0000-0000-000000000002",
    "allowed_tables": None, "clearance": {}, "messages": [],
}
CONFIG = {"configurable": {"db": object()}}


def _detect(monkeypatch, question, reuse=ReuseOutcome(None, "none")):
    monkeypatch.setattr(settings, "intent_classifier_mode", "active")

    async def fake_reuse(**_kwargs):
        return reuse

    monkeypatch.setattr(export_detector, "load_reusable_result", fake_reuse)
    state = {**BASE_STATE, "question": question}
    out = asyncio.run(deterministic_gate.deterministic_gate_node(state, CONFIG))
    return out or asyncio.run(export_detector.export_detector_node(state, CONFIG))


@pytest.mark.parametrize("question, note", [
    ("hello", "deterministic:conversational:greeting"),
    ("do the same", "deterministic:clarify:unresolved_reference"),
    ("in pie chart", "deterministic:clarify:no_previous_result"),
])
def test_deterministic_paths_record_which_detector_fired(monkeypatch, question, note):
    out = _detect(monkeypatch, question)
    assert out["intent_source"] == "deterministic"
    assert out["intent_notes"] == [note]
    assert out["intent_escalations"] == []


def test_chart_rerender_records_its_detector(monkeypatch):
    prior = {"question": "q", "narrative": "n", "columns": ["DIVISION", "N"],
             "rows": [["A", 1], ["B", 2]], "row_count": 2, "visualization": None, "sql": "SELECT 1"}

    async def fake_viz(**_kwargs):
        return {"vizType": "pie_chart", "title": "", "data": {}}

    monkeypatch.setattr(deterministic_gate, "build_visualization", fake_viz)
    out = _detect(monkeypatch, "show that as a pie chart", reuse=ReuseOutcome(prior))
    assert out["intent_notes"] == ["deterministic:viz_rerender"]


def test_fall_through_turns_leave_provenance_to_the_classifier(monkeypatch):
    # An ordinary data question is not decided here: it must not stamp a
    # deterministic source that the classifier would then have to overwrite.
    out = _detect(monkeypatch, "how many employees joined in 2023?")
    assert "intent_source" not in out and "intent_notes" not in out


# ── Persistence mapping ──────────────────────────────────────────────────────
def test_persistence_maps_empty_values_to_null():
    assert _intent_provenance({}) == {
        "intent_source": None, "intent_escalations": None,
        "intent_notes": None, "intent_prompt_version": None,
    }
    assert _intent_provenance({"intent_source": "", "intent_escalations": [],
                               "intent_notes": [], "intent_prompt_version": ""}) == \
        _intent_provenance({})


def test_persistence_keeps_real_values():
    out = _intent_provenance({
        "intent_source": "verifier",
        "intent_escalations": ["cautious_relation:correction"],
        "intent_notes": ["relation_forced_correction_marker"],
        "intent_prompt_version": PROMPT_VERSION,
    })
    assert out == {
        "intent_source": "verifier",
        "intent_escalations": ["cautious_relation:correction"],
        "intent_notes": ["relation_forced_correction_marker"],
        "intent_prompt_version": PROMPT_VERSION,
    }
