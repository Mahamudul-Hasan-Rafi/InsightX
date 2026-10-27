"""
tests/test_message_ordering.py
───────────────────────────────
A question must come back before its own answer.

MEASURED ON A LIVE CONVERSATION (2026-10-07). A user message and the assistant
reply to it are inserted in one transaction and share an IDENTICAL created_at:

    16:58:40.826798  assistant   'The query shows that **31 employees joined...'
    16:58:40.826798  user        'How many employees joined the company in 2020?'
    17:00:00.223547  assistant   "Sorry - I can't answer that from this data..."
    17:00:00.223547  user        'what is the capital of Bangladesh?'

Three of that conversation's four pairs came back ANSWER-FIRST under
`ORDER BY created_at` with no tiebreak — and because a tied sort is free to come
out differently on each execution, the symptom was intermittent.

WHAT IT BROKE, end to end: context_policy.segment_current_topic() keeps a topic's
opening question with its answer via `msgs[boundary - 1]`, which assumes the
question sits immediately before its reply. With the pair inverted that index is
the PREVIOUS turn's question — so retrieval for "of them how many are permanent?"
embedded "what is the capital of Bangladesh?", a question the gate had already
REFUSED, and PYADDMAS (the address master) took a slot in the top 12.
"""
from __future__ import annotations

import inspect

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select

from app.db.models.chat import ChatMessage, Conversation, message_order
from app.modules.nl_query.intent.context_policy import segment_current_topic


def _sql(newest_first: bool) -> str:
    return str(select(ChatMessage.id).order_by(*message_order(newest_first=newest_first)))


# ── The ordering itself ──────────────────────────────────────────────────────

def test_the_tie_is_broken_by_role_not_left_to_the_planner():
    sql = _sql(newest_first=False)
    assert "ORDER BY chat_messages.created_at ASC" in sql
    assert "CASE WHEN (chat_messages.role =" in sql, (
        "created_at alone leaves a question and its answer tied"
    )


def test_the_descending_form_inverts_the_tiebreak_too():
    """
    The history queries take the newest N and reverse() them. Reversing an
    AMBIGUOUS sort does not make it unambiguous — if the tiebreak were left
    ascending while created_at went descending, every pair would come back the
    wrong way round after the reverse, which is worse than the original bug
    because it would be consistent rather than intermittent.
    """
    sql = _sql(newest_first=True)
    assert "chat_messages.created_at DESC" in sql
    assert sql.rstrip().endswith("DESC"), "the CASE must be DESC alongside created_at"


def test_a_case_not_an_alphabetical_accident():
    """
    `role.desc()` would also put 'user' before 'assistant' — but only because
    'assistant' < 'user' alphabetically. Adding a third role ('system', 'tool')
    would silently reorder turns. The CASE says what it means.
    """
    src = inspect.getsource(message_order) + inspect.getsource(
        __import__("app.db.models.chat", fromlist=["_role_rank"])._role_rank)
    assert "case(" in src
    assert "role.desc()" not in src


# ── Every site that reads a transcript uses it ───────────────────────────────

def test_the_relationship_that_renders_the_transcript_is_ordered():
    """
    Conversation.messages backs get_conversation_with_messages, i.e. the chat
    transcript in the UI. An inverted pair there draws the answer ABOVE the
    question that produced it.
    """
    assert Conversation.messages.property.order_by, "the relationship must order"
    rendered = " ".join(str(e) for e in Conversation.messages.property.order_by)
    assert "CASE WHEN" in rendered


def test_the_history_and_report_queries_share_one_definition():
    """
    Four readers, one rule. Each of these turns rows into ORDERED TURNS —
    history for the classifier and SQL generation, the REST transcript, the
    conversation tail, and the PDF report's question/answer pairing.
    """
    from app.modules.chat import service as chat_service
    from app.modules.insights import service as insight_service

    for module in (chat_service, insight_service):
        src = inspect.getsource(module)
        assert "message_order(" in src, f"{module.__name__} must use the shared order"
        assert "order_by(desc(ChatMessage.created_at))" not in src, (
            f"{module.__name__} still has an untied message sort"
        )


def test_the_previous_result_queries_are_deliberately_untouched():
    """
    nl_query/previous_result.py orders by created_at alone and that is CORRECT:
    both of its queries filter `role == "assistant"`, so a question can never tie
    with its own answer there, and one conversation has at most one assistant row
    per timestamp. Recorded so the next person reading this test file does not
    "finish the job" by changing them.
    """
    from app.modules.nl_query import previous_result

    src = inspect.getsource(previous_result)
    assert 'ChatMessage.role == "assistant"' in src
    assert "message_order" not in src


# ── The behaviour the ordering protects ──────────────────────────────────────

def _history(inverted: bool):
    """The real conversation: a refused question, then a real one."""
    refused_q = HumanMessage(content="what is the capital of Bangladesh?")
    refused_a = AIMessage(content="Sorry - I can't answer that from this data source.",
                          additional_kwargs={"route": "clarification_required"})
    topic_q = HumanMessage(content="How many total employees are there currently?")
    topic_a = AIMessage(content="There are 166 employees.",
                        additional_kwargs={"route": "sql_query", "relation": "new_topic"})
    if inverted:
        return [refused_a, refused_q, topic_a, topic_q]
    return [refused_q, refused_a, topic_q, topic_a]


def _opener(messages):
    return next((str(m.content) for m in segment_current_topic(messages)
                 if isinstance(m, HumanMessage)), "")


def test_a_correctly_ordered_history_opens_the_topic_on_the_right_question():
    assert _opener(_history(inverted=False)) == "How many total employees are there currently?"


def test_an_inverted_pair_is_what_produced_the_refused_question_as_the_opener():
    """
    The failure, pinned. This is NOT asserting desired behaviour — it documents
    that segment_current_topic cannot defend itself against an out-of-order
    history, which is why the fix belongs in the queries rather than here.

    Were segment_current_topic ever hardened to pair turns itself, this test
    would start failing and should then be deleted, not "fixed" by reordering
    the fixture.
    """
    assert _opener(_history(inverted=True)) == "what is the capital of Bangladesh?"
