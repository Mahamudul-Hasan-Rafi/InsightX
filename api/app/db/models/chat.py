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
        # Chronological WITH the question-before-answer tie-break — see
        # message_order() below for why created_at alone is not an order.
        order_by=lambda: list(message_order()),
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
    # ── Request interpretation (alembic 0029) — WHAT request was answered ────
    # intent/interpretation.request_interpretation(): the user's question, the
    # standalone question SQL generation received, relation and whether a
    # follow-up rewrite replaced history. Shown as "Interpreted as …" in chat.
    # NULL for older rows and turns that never reached the question resolver.
    interpretation:        Mapped[Optional[dict]] = mapped_column(JSONB,      nullable=True)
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

    # Validated structured answer of a `@schema-exploration` turn — tables,
    # columns, relationships and join paths drawn from InsightX's own metadata
    # (see nl_query/schema_exploration/schemas.py::SchemaExplorationResponse).
    # The frontend renders it as table cards instead of the narrative. NULL for
    # every other kind of turn and for rows older than migration 0021 — a NULL
    # means "render `content` as before", never an error. Migration
    # Alembic 0029_chat_schema_exploration.
    schema_exploration: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    # WHEN THE ROW WAS WRITTEN — clock_timestamp(), not now().
    #
    # Postgres now() is the START time of the current TRANSACTION, and a chat
    # turn writes its user message and its assistant message in ONE transaction
    # (the user row is flushed at the start, the assistant row added at the end,
    # one commit — chat/service.py::run_message_pipeline). So both rows got the
    # identical timestamp: measured, all 1,001 turns in the metadata DB, every
    # question tied with its own answer. Sorting by created_at then left their
    # order to the database, and a reload sometimes showed an answer ABOVE the
    # question it answered.
    #
    # clock_timestamp() is the actual wall-clock time of the INSERT statement,
    # so the answer, written seconds later, is always later. `default=` (applied
    # by SQLAlchemy in every INSERT) rather than changing the column's
    # server_default, so no migration is needed; the server_default stays for
    # rows written outside the ORM. Rows written before this change are still
    # tied — message_order() below orders those correctly.
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, nullable=False, default=func.clock_timestamp(), server_default=func.now(),
    )

    conversation: Mapped["Conversation"] = relationship("Conversation", back_populates="messages")

def _role_rank():
    """0 for the user's question, 1 for its answer (and any future roles)."""
    return case((ChatMessage.role == "user", 0), else_=1)


def message_order(*, newest_first: bool = False) -> tuple:
    """
    ORDER BY clauses for chat messages in conversation order. Use this, never
    created_at alone.

    The second key breaks created_at ties as "the question comes before its
    answer". Ties exist for every turn written before ChatMessage.created_at
    switched to clock_timestamp() (see the comment there), and a turn has
    exactly one user row and one assistant row, so role is a correct tie-break
    for all of them. It costs nothing for newer rows, which no longer tie.

    newest_first=True reverses BOTH keys, so a "last N messages" query that is
    reversed back into chronological order still yields question, then answer.
    """
    if newest_first:
        return (ChatMessage.created_at.desc(), _role_rank().desc())
    return (ChatMessage.created_at.asc(), _role_rank().asc())
