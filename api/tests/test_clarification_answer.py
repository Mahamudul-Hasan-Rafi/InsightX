"""
tests/test_clarification_answer.py
───────────────────────────────────
The assistant can ASK the user for missing detail. What was never handled is
the next message: the user's ANSWER.

Traced before this change, with no model involved: a clarification turn is
persisted with route=clarification_required and relation NULL, so nothing
forced the answer to depend on it. If the classifier labelled "May 2023 for
employee 000323" a new_topic — which is exactly what it reads like —
context_policy returned ZERO messages, the original question ("show me
attendance") and the clarifying question were both dropped, and SQL generation
received a bare fragment. The assistant then asks again, and the pair can loop.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.modules.nl_query.agent.nodes import sql_generator as gen
from app.modules.nl_query.intent import classifier as clf
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.context_policy import sql_history_for
from app.modules.nl_query.intent.history import (
    PreviousResultMeta,
    awaiting_clarification,
    build_classifier_input,
    clarification_asked,
    looks_like_an_answer,
)
from app.modules.nl_query.intent.prompts import LIGHTWEIGHT_SYSTEM_PROMPT, VERIFIER_SYSTEM_PROMPT

ASKED = "Which month, and which employee?"
PENDING = [
    HumanMessage(content="show me attendance"),
    AIMessage(content=ASKED, additional_kwargs={"route": "clarification_required",
                                                "failed": False, "has_result": False}),
]
ANSWERED = PENDING + [
    HumanMessage(content="May 2023 for employee 000323"),
    AIMessage(content="16 present days.", additional_kwargs={"route": "sql_query",
                                                             "relation": "refinement", "has_result": True}),
]


# ── Recognising the state ────────────────────────────────────────────────────
def test_a_pending_question_is_recognised():
    assert awaiting_clarification(PENDING)
    assert clarification_asked(PENDING) == ASKED


def test_an_answered_conversation_is_not_pending():
    assert not awaiting_clarification(ANSWERED)
    assert clarification_asked(ANSWERED) == ""


def test_an_empty_conversation_is_not_pending():
    assert not awaiting_clarification([]) and clarification_asked([]) == ""


@pytest.mark.parametrize("message", [
    "May 2023 for employee 000323", "the second one", "by district", "000323",
    "May", "employee 000323, May 2023", "both", "the first",
])
def test_these_read_as_answers(message):
    assert looks_like_an_answer(message)


@pytest.mark.parametrize("message", [
    # A user who ignores the question and asks something new must still be
    # free to start a new topic.
    "how many employees are there?", "show me the top 5 divisions",
    "which division is highest?", "count them by month", "list all branches",
    "and what about April?", "",
])
def test_these_read_as_their_own_question(message):
    assert not looks_like_an_answer(message)


# ── The classifier may not call an answer a new topic ────────────────────────
def _reply(**over):
    base = dict(route="sql_query", relation="new_topic", analytical_operations=[],
                presentation_action="none", chart_type="none", result_operation="none",
                requires_clarification=False, clarification_question="", evidence=[])
    base.update(over)
    return json.dumps(base)


class _LLM:
    def __init__(self, replies):
        self.replies = list(replies)

    async def ainvoke(self, _messages):
        return SimpleNamespace(content=self.replies.pop(0))


def _classify(question, messages, light_replies, verifier_replies=("{}",)):
    light, verifier = _LLM(light_replies), _LLM(verifier_replies)

    async def get_chat(**kw):
        # model_override, not prefer_local: the small model pins its own name,
        # the verifier takes the tenant's narrative pick. prefer_local stopped
        # telling them apart when the intent layer gained a provider switch.
        return light if kw.get("model_override") else verifier

    return asyncio.run(clf.classify_turn(
        question=question, messages=messages, previous_result=PreviousResultMeta(),
        tenant_id="t", db=None, get_chat=get_chat))


def test_an_answer_labelled_new_topic_is_corrected():
    """The measured failure: history dropped, question unanswerable."""
    d = _classify("May 2023 for employee 000323", PENDING, [_reply(relation="new_topic")])
    assert d.contract.relation == "follow_up"
    assert "relation_forced_follow_up_answering_clarification" in d.notes


def test_topic_switch_is_corrected_the_same_way():
    # A pre-v6 label from the model is translated to new_topic, then corrected.
    d = _classify("the second one", PENDING, [_reply(relation="topic_switch")])
    assert d.contract.relation == "follow_up"


def test_a_genuinely_new_question_may_still_start_a_topic():
    """The user ignores the question and asks something else entirely."""
    d = _classify("how many employees are there?", PENDING, [_reply(relation="new_topic")])
    assert d.contract.relation == "new_topic"
    assert "relation_forced_follow_up_answering_clarification" not in d.notes


def test_nothing_changes_when_no_question_was_asked():
    ordinary = [HumanMessage(content="how many late arrivals in May 2023?"),
                AIMessage(content="563.", additional_kwargs={"route": "sql_query", "has_result": True})]
    d = _classify("2024", ordinary, [_reply(relation="new_topic")])
    assert d.contract.relation == "new_topic"


# ── The history survives, and the prompt says what it is ─────────────────────
def test_the_forced_relation_keeps_the_original_question():
    assert sql_history_for(PENDING, "new_topic") == []          # what used to happen
    kept = sql_history_for(PENDING, "refinement")               # what happens now
    assert [m.content for m in kept] == ["show me attendance", ASKED]


def test_the_classifier_history_says_the_turn_asked_a_question():
    """It previously read as <outcome>answered</outcome> — the opposite of true."""
    rendered = build_classifier_input(
        question="May 2023", messages=PENDING, previous_result=PreviousResultMeta())
    assert "<outcome>asked_the_user_a_question</outcome>" in rendered
    assert "<previous_route>clarification_required</previous_route>" in rendered


def test_the_sql_prompt_states_the_pairing():
    src = __import__("inspect").getsource(gen.sql_generator_node)
    assert "The assistant asked the user:" in src
    assert "Answer the user's EARLIER question" in src


def test_both_prompts_carry_the_rule():
    assert "ANSWERING THE ASSISTANT'S OWN QUESTION" in LIGHTWEIGHT_SYSTEM_PROMPT
    assert "asked_the_user_a_question" in LIGHTWEIGHT_SYSTEM_PROMPT
    assert "previous turn asked the user a question" in VERIFIER_SYSTEM_PROMPT
