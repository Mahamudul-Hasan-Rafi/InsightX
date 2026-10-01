"""
tests/test_intent_context_policy.py
────────────────────────────────────
What history SQL generation receives, per conversation relation — including the
topic-boundary cut that keeps an abandoned topic's SQL out of a later prompt.
"""
from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from app.modules.nl_query.context_builder import format_conversation_history
from app.modules.nl_query.intent.context_policy import segment_current_topic, sql_history_for


def _turn(q, sql, relation=None):
    kw = {"sql": sql}
    if relation:
        kw["relation"] = relation
    return [HumanMessage(content=q), AIMessage(content=f"answer to {q}", additional_kwargs=kw)]


DEPOSITS = _turn("deposits by branch", "SELECT deposits", relation="new_topic")
APPLICANTS = _turn("how many applicants?", "SELECT applicants", relation="topic_switch")
REFINE = _turn("only for Dhaka", "SELECT applicants dhaka", relation="refinement")


def test_legacy_turns_pass_through_unchanged():
    msgs = DEPOSITS + APPLICANTS
    assert sql_history_for(msgs, "") == msgs


def test_new_topic_and_topic_switch_get_no_history():
    msgs = DEPOSITS + APPLICANTS
    assert sql_history_for(msgs, "new_topic") == []
    assert sql_history_for(msgs, "topic_switch") == []


def test_refinement_after_a_switch_does_not_see_the_abandoned_topic():
    history = sql_history_for(DEPOSITS + APPLICANTS + REFINE, "continuation")
    rendered = format_conversation_history(history)
    assert "SELECT deposits" not in rendered
    assert "SELECT applicants" in rendered and "SELECT applicants dhaka" in rendered


def test_segment_keeps_the_question_that_opened_the_topic():
    seg = segment_current_topic(DEPOSITS + APPLICANTS)
    assert isinstance(seg[0], HumanMessage) and seg[0].content == "how many applicants?"


def test_no_boundary_keeps_everything():
    msgs = _turn("a", "SELECT a") + _turn("b", "SELECT b")
    assert segment_current_topic(msgs) == msgs


def test_correction_flags_the_answer_being_corrected():
    msgs = DEPOSITS + _turn("accounts opened", "SELECT opened", relation="topic_switch")
    rendered = format_conversation_history(sql_history_for(msgs, "correction"))
    assert "SELECT opened" in rendered and "MARKED INCORRECT" in rendered
    assert "SELECT deposits" not in rendered   # still scoped to the current topic


def test_correction_never_mutates_shared_state():
    msgs = DEPOSITS + APPLICANTS
    sql_history_for(msgs, "correction")
    assert all("corrected_by_user" not in (m.additional_kwargs or {}) for m in msgs)
