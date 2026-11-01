"""
tests/test_chat_message_order.py
─────────────────────────────────
A reloaded conversation must show every question ABOVE its answer.

A chat turn writes its user and assistant rows in one transaction, and they
used to share Postgres now() (the transaction start), so created_at alone was
a tie for every turn and the database decided the order. Measured on the
metadata DB: 164 answers rendered above their question, in 66 of 212
conversations. Two fixes, both asserted here without a database:

  * new rows take clock_timestamp() (the INSERT's own time), so they no
    longer tie;
  * every reader orders through message_order(), which breaks a tie as
    "question first" — that is what keeps the already-tied rows correct.
"""
from __future__ import annotations

import inspect

from sqlalchemy import insert, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import selectinload

from app.db.models.chat import ChatMessage, Conversation, message_order


def _sql(stmt) -> str:
    return " ".join(str(stmt.compile(dialect=postgresql.dialect())).split())


def test_new_rows_take_the_insert_time_not_the_transaction_time():
    default = ChatMessage.__table__.c.created_at.default
    assert default is not None and "clock_timestamp" in str(default.arg)


def test_oldest_first_puts_the_question_before_its_answer():
    sql = _sql(select(ChatMessage).order_by(*message_order()))
    order_by = sql.split("ORDER BY", 1)[1]
    assert "chat_messages.created_at ASC" in order_by
    assert "CASE WHEN (chat_messages.role =" in order_by and "THEN" in order_by and "ASC" in order_by.split("CASE", 1)[1]


def test_newest_first_reverses_both_keys_so_reversing_back_stays_correct():
    order_by = _sql(select(ChatMessage).order_by(*message_order(newest_first=True))).split("ORDER BY", 1)[1]
    assert "chat_messages.created_at DESC" in order_by
    assert order_by.rstrip().endswith("DESC")      # the role tie-break is reversed too


def test_the_conversation_relationship_uses_the_tie_break():
    # GET /chat/conversations/{id} loads messages through this relationship.
    order = Conversation.messages.property.order_by
    rendered = " ".join(str(c) for c in order)
    assert "created_at" in rendered and "CASE" in rendered


def test_every_reader_of_conversation_order_goes_through_message_order():
    # The tail query (?limit=), the history fed to the model, and the PDF
    # report's turn pairing all order whole conversations.
    from app.modules.chat import service as chat_service
    from app.modules.insights import service as insights_service

    for fn in (chat_service.get_conversation_tail, chat_service._load_recent_history):
        src = inspect.getsource(fn)
        assert "message_order(newest_first=True)" in src, fn.__name__
        assert "desc(ChatMessage.created_at)" not in src, fn.__name__
    assert "order_by(*message_order())" in inspect.getsource(insights_service)
    assert "ChatMessage.created_at.asc()" not in inspect.getsource(insights_service)


def test_insert_statement_carries_clock_timestamp():
    stmt = insert(ChatMessage).values(conversation_id=None, role="user", content="q")
    compiled = stmt.compile(dialect=postgresql.dialect())
    # The column default is rendered into the INSERT, not left to the server's now().
    assert "clock_timestamp()" in str(compiled)
