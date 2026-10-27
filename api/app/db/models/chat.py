"""
api/app/db/models/chat.py
──────────────────────────
ORM models for the SSE-streaming chat layer (M3 Chat Sessions).

Two tables:
  Conversation  — one session per datasource + schema pairing.
  ChatMessage   — individual turns; stores the full pipeline result
                  (SQL, columns, rows JSON, narrative) so history can
                  be replayed without re-running the LLM.

Design notes
────────────
• rows is stored as TEXT (JSON-encoded list-of-lists) rather than JSONB
  because the rows can be very large and we never need to query inside them.
  Columns uses ARRAY(Text) because we DO filter/inspect column names.

• query_id is a soft FK to nl_query_history.id — no FK constraint because
  the nl_query_history row is written inside the graph and the chat message
  is written by the service layer; a hard FK would force ordering guarantees.
"""

import json
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TIMESTAMP,
    case,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Conversation(Base):
    """
    One conversation per user session on a datasource + schema.

    The `title` is set to the first 80 characters of the first question
    so that the sidebar history list is human-readable without an extra
    LLM call.
    """

    __tablename__ = "chat_conversations"

    __table_args__ = (
        Index("idx_conv_tenant_user", "tenant_id", "user_id", "created_at"),
        Index("idx_conv_datasource", "datasource_id", "tenant_id"),
    )

    id:            Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    datasource_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    schema_name:   Mapped[str]       = mapped_column(String(255), nullable=False)
    tenant_id:     Mapped[str]       = mapped_column(String(100), nullable=False)
    user_id:       Mapped[str]       = mapped_column(String(100), nullable=False)
    title:         Mapped[str]       = mapped_column(String(255), nullable=False, default="New conversation")
    created_at:    Mapped[datetime]  = mapped_column(TIMESTAMP, nullable=False, server_default=func.now())
    updated_at:    Mapped[datetime]  = mapped_column(TIMESTAMP, nullable=False, server_default=func.now(), onupdate=func.now())

    messages:   Mapped[list["ChatMessage"]] = relationship(
        "ChatMessage",
        back_populates="conversation",
        # Deterministic — see message_order() at the bottom of this module.
        # This relationship renders the UI transcript, where a tied pair
        # returned answer-first shows the reply ABOVE the question.
        order_by=lambda: message_order(),
        cascade="all, delete-orphan",
    )


class ChatMessage(Base):
    """
    Single message turn in a conversation.

    User turns: role="user",      content = raw question text.
    Assistant turns: role="assistant", content = generated narrative;
        plus sql, columns, rows, exec_ms, etc. from the pipeline.
    """

    __tablename__ = "chat_messages"

    __table_args__ = (
        Index("idx_msg_conversation", "conversation_id", "created_at"),
    )

    id:              Mapped[uuid.UUID]     = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID]     = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    role:            Mapped[str]           = mapped_column(String(20),  nullable=False)   # "user" | "assistant"
    content:         Mapped[str]           = mapped_column(Text,        nullable=False, default="")

    # ── Assistant-only fields (null for user messages) ────────────────────────
    intent:       Mapped[Optional[str]] = mapped_column(String(50),  nullable=True)
    # Structured routing decision (nl_query/intent/contract.py). `route` is
    # where the turn went; `relation` is how it related to earlier turns and is
    # what marks a topic boundary for later history cuts. NULL for rows written
    # before migration 0014 and, for `relation`, whenever no classifier decided
    # one (legacy/shadow mode, deterministic greetings).
    route:        Mapped[Optional[str]] = mapped_column(String(40),  nullable=True)
    relation:     Mapped[Optional[str]] = mapped_column(String(20),  nullable=True)
    # ── Decision provenance (alembic 0023) — WHY the route/relation above ─────
    # Before these existed the reasons were logged and discarded, so explaining
    # one misrouted turn meant reconstructing it from the stored SQL.
    #   intent_source          deterministic | lightweight | verifier |
    #                          lightweight_unverified | fallback | legacy
    #   intent_escalations     alarm codes that summoned the verifier
    #   intent_notes           rules that overrode the model / which detector fired
    #   intent_prompt_version  contract.PROMPT_VERSION in force for this decision
    # The two JSONB lists contain stable codes only, never user text. All four
    # are NULL for rows written before 0023 and for turns no router decided.
    intent_source:         Mapped[Optional[str]]  = mapped_column(String(30), nullable=True)
    intent_escalations:    Mapped[Optional[list]] = mapped_column(JSONB,      nullable=True)
    intent_notes:          Mapped[Optional[list]] = mapped_column(JSONB,      nullable=True)
    intent_prompt_version: Mapped[Optional[str]]  = mapped_column(String(20), nullable=True)
    sql:        Mapped[Optional[str]] = mapped_column(Text,        nullable=True)
    columns:      Mapped[Optional[list]] = mapped_column(ARRAY(Text), nullable=True)
    rows:         Mapped[Optional[str]] = mapped_column(Text,         nullable=True)   # JSON-encoded list[list]
    row_count:    Mapped[Optional[int]] = mapped_column(Integer,      nullable=True)
    exec_ms:      Mapped[Optional[int]] = mapped_column(Integer,      nullable=True)
    tables_used:  Mapped[Optional[list]] = mapped_column(ARRAY(Text), nullable=True)
    query_id:     Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text,        nullable=True)

    # One-sentence version of `content`, generated in the same LLM call as
    # the full narrative (see result_analyzer_node). Recalled in place of
    # `content` when a later turn rehydrates conversation history, so a long
    # session doesn't balloon future prompts with full paragraphs from every
    # prior turn — the SQL column above is still kept verbatim regardless,
    # only the prose gets compacted. NULL for user messages, conversational
    # replies, and any row written before this column existed — callers fall
    # back to `content` in that case. Never shown in the UI.
    narrative_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Visualization envelope matching VISUALIZATION_SPEC.md (vizType/title/data),
    # or NULL when the turn had nothing to visualize (empty result, or a
    # conversational reply). JSONB (not TEXT, unlike `rows` above) because
    # this is small, structured, and there's no reason to ever need to query
    # inside it — the choice here is just "small object" vs "large opaque
    # blob," not a functional requirement either way.
    visualization: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False, server_default=func.now())

    conversation: Mapped["Conversation"] = relationship("Conversation", back_populates="messages")

# ─────────────────────────────────────────────────────────────────────────────
# Message ordering — why `created_at` alone is not enough
# ─────────────────────────────────────────────────────────────────────────────
#
# A user message and the assistant reply to it are inserted in ONE transaction
# and get the IDENTICAL `created_at`, to the microsecond. MEASURED on a live
# conversation (2026-10-07):
#
#   16:58:40.826798  assistant   'The query shows that **31 employees joined...'
#   16:58:40.826798  user        'How many employees joined the company in 2020?'
#   17:00:00.223547  assistant   "Sorry - I can't answer that from this data..."
#   17:00:00.223547  user        'what is the capital of Bangladesh?'
#
# Three of that conversation's four pairs came back ANSWER-FIRST. `ORDER BY
# created_at` leaves tied rows in an order the planner may choose differently on
# each execution, so this is intermittent rather than consistently wrong — which
# is what makes it so hard to see.
#
# WHAT IT BROKE. context_policy.segment_current_topic() keeps the question that
# opened a topic together with its answer via `msgs[boundary - 1]`, which assumes
# a question sits immediately before its own reply. With a pair inverted,
# `boundary - 1` is the PREVIOUS turn's question — so retrieval for "of them how
# many are permanent?" embedded "what is the capital of Bangladesh?" (a question
# the gate had already REFUSED) instead of "How many total employees are there
# currently?", and PYADDMAS took a slot in the top 12.
#
# The same history list also feeds intent/history.py, awaiting_clarification(),
# the conversational gate's {previous} block, and the PDF report's Q&A pairing;
# the relationship below renders the transcript, where an inverted pair shows the
# answer ABOVE the question.
#
# A CASE rather than `role.desc()`: that happens to work today only because
# 'assistant' < 'user' alphabetically, and would break silently the moment a
# third role ('system', 'tool') is added.
#
# NOT a complete ordering: two messages of the SAME role in one turn would still
# tie. A monotonic per-conversation sequence column is the robust fix and needs a
# migration; this covers every pair that exists today.


def _role_rank():
    """0 for the question, 1 for its answer."""
    return case((ChatMessage.role == "user", 0), else_=1)


def message_order(newest_first: bool = False):
    """
    Deterministic message ordering, for `.order_by(*message_order())`.

    `newest_first=True` is for the "take the last N, then reverse" queries —
    reversing an ambiguous sort does not make it unambiguous, so the tiebreak has
    to be inverted too or the pair comes back the wrong way round.
    """
    if newest_first:
        return (ChatMessage.created_at.desc(), _role_rank().desc())
    return (ChatMessage.created_at.asc(), _role_rank().asc())
