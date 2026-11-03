"""Refinement review, resolver history window, request interpretation and the
critic's previous-question note (2026-10-29). Fake models only.

The captured failure: after "Show the active employees with excellent English",
the follow-up "Show me only the details of active employees[name, blood group,
mobile no]" was treated as a new topic, so the English restriction vanished and
neither the prompt nor the UI showed it.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.core.config import settings
from app.modules.nl_query.agent.nodes import question_resolver as qr
from app.modules.nl_query.agent.nodes import semantic_critic as sc
from app.modules.nl_query.intent.history import refines_earlier_request
from app.modules.nl_query.intent.interpretation import history_withheld_reason, request_interpretation

ENGLISH = "Show the active employees with excellent English"
FOLLOW_UP = "Show me only the details of active employees[name, blood group, mobile no]"
RESOLVED = "Show the name, blood group and mobile number of active employees with excellent English"


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(settings, "intent_diagnostics_enabled", False)
    monkeypatch.setattr(settings, "question_resolver_review_refinements", True)


def _answered(question, sql="SELECT 1 FROM DUAL", summary="2 employees found", relation="new_topic"):
    return [HumanMessage(content=question),
            AIMessage(content=summary, additional_kwargs={
                "sql": sql, "route": "sql_query", "relation": relation, "has_result": True})]


def _state(question=FOLLOW_UP, relation="new_topic", messages=None, **extra):
    return {"question": question, "messages": _answered(ENGLISH) if messages is None else messages,
            "relation": relation, "route": "sql_query", "tenant_id": "t", "datasource_id": "d",
            "schema_name": "hr", "intent_contract": {"route": "sql_query", "relation": relation}, **extra}


def _model(monkeypatch, *replies):
    """A fake resolver model returning `replies` in order (last one repeats)."""
    seen = []

    async def invoke(messages):
        seen.append(messages)
        return SimpleNamespace(content=replies[min(len(seen), len(replies)) - 1])
    llm = SimpleNamespace(ainvoke=AsyncMock(side_effect=invoke))
    factory = AsyncMock(return_value=llm)
    monkeypatch.setattr(qr, "get_chat", factory)
    return seen, factory


def _reply(status, question, clarification=""):
    return json.dumps({"status": status, "question": question,
                       "clarification_question": clarification, "changes": []})


def _resolve(state):
    return asyncio.run(qr.question_resolver_node(state, {"configurable": {"db": None}}))


# ── the refinement signal ────────────────────────────────────────────────────
@pytest.mark.parametrize("question", [
    FOLLOW_UP,
    "just the names please",
    "show their codes instead",
    "how many of them joined in 2023?",
    "list employees (name, mobile, joining date)",
])
def test_refinement_wording_is_recognised(question):
    assert refines_earlier_request(question)


@pytest.mark.parametrize("question", [
    "How many employees joined in 2023?",
    "Show active employees by division",
    "What is Rafi's blood group?",
])
def test_ordinary_requests_are_not_refinements(question):
    assert not refines_earlier_request(question)


# ── an independent turn with refinement wording is reviewed ─────────────────
def test_reviewed_refinement_is_resolved_into_a_follow_up(monkeypatch):
    seen, _ = _model(monkeypatch, _reply("resolved", RESOLVED))
    out = _resolve(_state())
    assert len(seen) == 1, "the classifier's new_topic no longer bypasses the resolver"
    assert out["effective_question"] == RESOLVED and out["followup_resolved"] is True
    assert out["relation"] == "follow_up"
    assert out["intent_contract"]["relation"] == "follow_up"
    assert out["intent_contract"]["previous_filters"] == "keep"
    assert "rewrite:refinement_review_resolved" in out["intent_notes"]
    assert ENGLISH in seen[0][-1].content, "the earlier request is in the reviewed history"


def test_a_standalone_verdict_is_challenged_once_then_accepted(monkeypatch):
    seen, _ = _model(monkeypatch, _reply("standalone", FOLLOW_UP))
    out = _resolve(_state())
    assert len(seen) == 2, "exactly one challenge, inside the existing two-call budget"
    assert "refinement wording" in seen[1][-1].content
    assert out["effective_question"] == FOLLOW_UP and out["followup_resolved"] is False
    assert out.get("route") != "clarification_required"
    assert out.get("relation", "new_topic") == "new_topic"
    assert "rewrite:refinement_review_standalone" in out["intent_notes"]


def test_the_challenge_can_turn_standalone_into_a_resolution(monkeypatch):
    seen, _ = _model(monkeypatch, _reply("standalone", FOLLOW_UP), _reply("resolved", RESOLVED))
    out = _resolve(_state())
    assert len(seen) == 2 and out["effective_question"] == RESOLVED
    assert out["followup_resolved"] is True and out["relation"] == "follow_up"


def test_an_unresolvable_review_never_becomes_a_clarification(monkeypatch):
    _model(monkeypatch, _reply("clarification_required", "", "Which employees do you mean?"))
    out = _resolve(_state())
    assert out.get("route") != "clarification_required"
    assert out["effective_question"] == FOLLOW_UP and out["followup_resolved"] is False
    assert "rewrite:refinement_review_unresolved" in out["intent_notes"]


def test_a_failed_review_falls_back_to_the_original_request(monkeypatch):
    _model(monkeypatch, "not json at all")
    out = _resolve(_state())
    assert out.get("route") != "clarification_required"
    assert out["effective_question"] == FOLLOW_UP and out["followup_resolved"] is False


def test_independent_turns_without_refinement_wording_still_bypass(monkeypatch):
    seen, _ = _model(monkeypatch, _reply("resolved", RESOLVED))
    out = _resolve(_state(question="How many employees joined in 2023?"))
    assert seen == [] and out["followup_resolved"] is False


def test_no_answered_data_request_means_nothing_to_refine(monkeypatch):
    seen, _ = _model(monkeypatch, _reply("resolved", RESOLVED))
    greeting = [HumanMessage(content="hi"), AIMessage(content="Hello!", additional_kwargs={"route": "conversational"})]
    out = _resolve(_state(messages=greeting))
    assert seen == [] and out["effective_question"] == FOLLOW_UP


def test_the_review_switch_restores_the_old_bypass(monkeypatch):
    monkeypatch.setattr(settings, "question_resolver_review_refinements", False)
    seen, _ = _model(monkeypatch, _reply("resolved", RESOLVED))
    _resolve(_state())
    assert seen == []


def test_a_rephrasing_that_carries_nothing_from_history_is_challenged(monkeypatch):
    # Measured live: "resolved" to a two-words-shorter copy of the request,
    # silently dropping the earlier excellent-English restriction.
    rephrased = "Show the details of active employees [name, blood group, mobile no]"
    seen, _ = _model(monkeypatch, _reply("resolved", rephrased), _reply("resolved", RESOLVED))
    out = _resolve(_state(relation="follow_up"))
    assert len(seen) == 2 and "refinement wording" in seen[1][-1].content
    assert out["effective_question"] == RESOLVED


def test_a_rewrite_that_carries_history_is_not_challenged(monkeypatch):
    seen, _ = _model(monkeypatch, _reply("resolved", RESOLVED))
    _resolve(_state(relation="follow_up"))
    assert len(seen) == 1


def test_dependent_refinements_get_the_same_one_time_challenge(monkeypatch):
    seen, _ = _model(monkeypatch, _reply("resolved", FOLLOW_UP), _reply("resolved", RESOLVED))
    out = _resolve(_state(relation="follow_up"))
    assert len(seen) == 2 and out["effective_question"] == RESOLVED


# ── the resolver's own longer history window and model ──────────────────────
def test_resolver_reads_its_own_five_turn_window(monkeypatch):
    monkeypatch.setattr(settings, "question_resolver_history_turns", 5)
    # One topic over four answered turns: an opener and three follow-ups.
    long_history = (_answered("Show employees in the PMO division")
                    + _answered("Only the women", relation="follow_up")
                    + _answered("And joined after 2020", relation="follow_up")
                    + _answered(ENGLISH, relation="follow_up"))
    seen, _ = _model(monkeypatch, _reply("resolved", RESOLVED))
    # `messages` is the shared three-turn window; resolver_messages is longer.
    _resolve(_state(relation="follow_up", messages=long_history[-6:], resolver_messages=long_history))
    assert "PMO division" in seen[0][-1].content
    # The shared three-turn window alone would not reach the topic opener.
    seen.clear()
    _resolve(_state(relation="follow_up", messages=long_history[-6:]))
    assert "PMO division" not in seen[0][-1].content


def test_resolver_uses_the_configured_strong_model(monkeypatch):
    monkeypatch.setattr(settings, "question_resolver_purpose", "sql")
    monkeypatch.setattr(settings, "question_resolver_model", "")
    monkeypatch.setattr(settings, "question_resolver_reasoning_effort", "medium")
    _seen, factory = _model(monkeypatch, _reply("resolved", RESOLVED))
    _resolve(_state(relation="follow_up"))
    kwargs = factory.await_args.kwargs
    assert kwargs["purpose"] == "sql" and kwargs["model_override"] is None
    assert kwargs["reasoning_effort"] == "medium" and kwargs["prefer_local"] is False


def test_resolver_model_override_is_the_rollback_path(monkeypatch):
    monkeypatch.setattr(settings, "question_resolver_purpose", "narrative")
    monkeypatch.setattr(settings, "question_resolver_model", "google/gemini-2.5-flash")
    _seen, factory = _model(monkeypatch, _reply("resolved", RESOLVED))
    _resolve(_state(relation="follow_up"))
    assert factory.await_args.kwargs["model_override"] == "google/gemini-2.5-flash"


# ── the interpretation record ────────────────────────────────────────────────
def test_interpretation_reports_a_rewrite_and_why_history_is_absent():
    record = request_interpretation({"question": FOLLOW_UP, "effective_question": RESOLVED,
                                     "relation": "follow_up", "followup_resolved": True,
                                     "intent_notes": ["rewrite:refinement_review_resolved"]})
    assert record["rewritten"] and record["refinement_reviewed"] and record["followup_resolved"]
    assert history_withheld_reason({"messages": [1], "followup_resolved": True}, 0) == "resolved_question"
    assert history_withheld_reason({"messages": [1], "relation": "new_topic"}, 0) == "independent_relation"
    assert history_withheld_reason({}, 0) == "no_conversation"
    assert history_withheld_reason({"messages": [1]}, 120) == ""


def test_interpretation_of_an_unchanged_request_is_not_a_rewrite():
    record = request_interpretation({"question": "How many employees?", "effective_question": "how many employees"})
    assert record["rewritten"] is False and record["refinement_reviewed"] is False


def test_chat_stores_no_interpretation_for_turns_without_a_resolver_decision():
    from app.modules.chat.service import _interpretation_record
    assert _interpretation_record("hi", {"route": "conversational"}) is None
    assert _interpretation_record(FOLLOW_UP, {"effective_question": RESOLVED})["rewritten"] is True


# ── the critic's advisory previous-question note ─────────────────────────────
def test_previous_user_request_is_text_only_and_skips_the_current_question():
    state = {"question": FOLLOW_UP, "messages": _answered(ENGLISH, sql="SELECT SECRET_SQL FROM T")}
    assert sc.previous_user_request(state) == ENGLISH
    assert sc.previous_user_request({"question": ENGLISH, "messages": _answered(ENGLISH)}) == ""
    assert sc.previous_user_request({"question": "x", "messages": []}) == ""


def test_context_note_is_parsed_separately_from_the_verdict():
    raw = '{"verdict":"pass","issues":[],"findings":[],"context_note":"The excellent English restriction was dropped."}'
    assert sc._parse_context_note(raw) == "The excellent English restriction was dropped."
    assert sc._parse_verdict(raw) == ("pass", [])
    assert sc._parse_context_note('{"verdict":"pass","issues":[]}') == ""
    assert sc._parse_context_note("garbage") == ""


class _ReviewLLM:
    def __init__(self, reply):
        self.reply, self.prompt = reply, ""

    async def ainvoke(self, messages):
        self.prompt = messages[-1].content
        return SimpleNamespace(content=self.reply)


def _review(monkeypatch, reply, messages):
    llm = _ReviewLLM(reply)
    monkeypatch.setattr(sc, "get_chat", AsyncMock(return_value=llm))
    monkeypatch.setattr(settings, "semantic_critic_enabled", True)
    state = {"question": FOLLOW_UP, "tenant_id": "t", "messages": messages,
             "schema_context": '-- Table: S."E"\nCREATE TABLE S."E" ("ID" NUMBER);',
             "selected_tables": ["E", "C", "A"], "db_config": {"engine": "oracle"}}
    sql = 'SELECT e.ID FROM S."E" e JOIN S."C" c ON c.ID = e.ID JOIN S."A" a ON a.ID = e.ID'
    return asyncio.run(sc._review(state, None, sql)), llm


def test_critic_sees_the_previous_question_but_never_its_sql(monkeypatch):
    reply = '{"verdict":"pass","issues":[],"findings":[],"context_note":"Excellent English was dropped."}'
    outcome, llm = _review(monkeypatch, reply, _answered(ENGLISH, sql="SELECT SECRET_SQL FROM T"))
    assert "PREVIOUS REQUEST IN THIS CONVERSATION" in llm.prompt and ENGLISH in llm.prompt
    assert "SECRET_SQL" not in llm.prompt
    assert outcome[0] == "pass" and outcome.context_note == "Excellent English was dropped."


def test_critic_prompt_is_unchanged_without_a_previous_question(monkeypatch):
    _outcome, llm = _review(monkeypatch, '{"verdict":"pass","issues":[]}', [])
    assert "PREVIOUS REQUEST" not in llm.prompt


def test_a_note_is_a_caveat_and_never_triggers_a_revision(monkeypatch):
    async def fake_review(_state, _db, _sql):
        return sc.ReviewOutcome("pass", [], "", {}, "Excellent English was dropped.")
    monkeypatch.setattr(sc, "_review", fake_review)
    out = asyncio.run(sc.semantic_critic_node(
        {"generated_sql": "SQL1", "critic_retry_count": 0, "question": FOLLOW_UP,
         "messages": _answered(ENGLISH)}, {"configurable": {"db": None}}))
    assert out["critic_verdict"] == "pass" and "critic_feedback" not in out
    assert out["critic_context_note"] == "Excellent English was dropped."
    assert out["review_caveats"][0]["issue"].startswith("Possible earlier restriction not applied")


def test_no_note_leaves_the_result_unchanged(monkeypatch):
    async def fake_review(_state, _db, _sql):
        return sc.ReviewOutcome("pass", [], "", {})
    monkeypatch.setattr(sc, "_review", fake_review)
    out = asyncio.run(sc.semantic_critic_node({"generated_sql": "SQL1", "critic_retry_count": 0},
                                              {"configurable": {"db": None}}))
    assert out == {"critic_verdict": "pass"}
