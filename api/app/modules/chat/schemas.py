"""
api/app/modules/chat/schemas.py
────────────────────────────────
Pydantic request/response models for the chat SSE API.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# ── Requests ──────────────────────────────────────────────────────────────────

class CreateConversationRequest(BaseModel):
    """Body for POST /conversations — create a new chat session."""
    datasource_id: str
    schema_name:   str = Field(..., min_length=1, max_length=255)


class SendMessageRequest(BaseModel):
    """Body for POST /conversations/{id}/messages — send a user turn."""
    question: str = Field(..., min_length=1, max_length=4000)


class ConversationRenameRequest(BaseModel):
    """
    Body for PATCH /conversations/{id} — currently only supports renaming.
    Mirrors insights/schemas.py::InsightRenameRequest; max_length matches the
    Conversation.title String(255) column.
    """
    title: str = Field(..., min_length=1, max_length=255)


# ── Responses ─────────────────────────────────────────────────────────────────

class MessageResponse(BaseModel):
    """One chat turn — user or assistant."""
    id:            str
    role:          str
    content:       str
    intent:        Optional[str]          = None
    sql:           Optional[str]          = None
    columns:       Optional[list[str]]    = None
    rows:          Optional[list[list[Any]]] = None   # decoded from JSON
    row_count:     Optional[int]          = None
    exec_ms:       Optional[int]          = None
    tables_used:   Optional[list[str]]    = None
    error_message: Optional[str]          = None
    visualization: Optional[dict[str, Any]] = None   # envelope per VISUALIZATION_SPEC.md
    # Soft FK to nl_query_history.id — the id the /feedback endpoint expects.
    # The column has always existed and always been written (see
    # chat/service.py's assistant_msg), but was never serialized, so on any
    # RELOADED conversation the frontend fell back to the chat message's own id
    # and every thumbs-up/down 404'd against nl_query_history. Live turns were
    # unaffected because they take query_id from the `done` socket event.
    query_id:      Optional[str]          = None
    # How the request was interpreted (alembic 0029, assistant rows of SQL
    # turns): {question, effective_question, rewritten, relation,
    # followup_resolved, refinement_reviewed, route}. Drives the chat UI's
    # "Interpreted as …" note on a reloaded conversation.
    interpretation: Optional[dict[str, Any]] = None
    # Structured answer of a `@schema-exploration` turn (see
    # nl_query/schema_exploration/schemas.py). None for every other turn; the
    # frontend then renders `content` exactly as it always has.
    schema_exploration: Optional[dict[str, Any]] = None
    created_at:    str

    @classmethod
    def from_orm(cls, msg: Any) -> "MessageResponse":
        rows: Optional[list[list[Any]]] = None
        if msg.rows:
            try:
                rows = json.loads(msg.rows)
            except (ValueError, TypeError):
                # msg.rows is the stored JSON blob chat/service.py wrote at
                # persistence time — a parse failure here means the stored
                # data is corrupted, not merely absent. Without this log, a
                # corrupted row silently renders in the UI as "no rows"
                # (see rows=None below), indistinguishable from a query that
                # legitimately returned nothing.
                logger.warning(
                    "Corrupt stored rows for ChatMessage %s — could not parse as JSON.",
                    getattr(msg, "id", "?"),
                )
                rows = None
        return cls(
            id=str(msg.id),
            role=msg.role,
            content=msg.content,
            intent=msg.intent,
            sql=msg.sql,
            columns=msg.columns,
            rows=rows,
            row_count=msg.row_count,
            exec_ms=msg.exec_ms,
            tables_used=msg.tables_used,
            error_message=msg.error_message,
            visualization=msg.visualization,
            query_id=str(msg.query_id) if msg.query_id else None,
            # getattr: tolerant of a model object built before alembic 0029.
            interpretation=getattr(msg, "interpretation", None),
            # getattr, not attribute access: a test double or a row loaded
            # through an older mapping may not carry the column at all.
            schema_exploration=getattr(msg, "schema_exploration", None),
            created_at=msg.created_at.isoformat(),
        )


class ConversationSummary(BaseModel):
    """Lightweight list item — no messages."""
    id:           str
    datasource_id: str
    schema_name:  str
    title:        str
    created_at:   str
    updated_at:   str

    @classmethod
    def from_orm(cls, conv: Any) -> "ConversationSummary":
        return cls(
            id=str(conv.id),
            datasource_id=str(conv.datasource_id),
            schema_name=conv.schema_name,
            title=conv.title,
            created_at=conv.created_at.isoformat(),
            updated_at=conv.updated_at.isoformat(),
        )


class ConversationDetail(ConversationSummary):
    """Full conversation including all messages."""
    messages: list[MessageResponse] = []

    @classmethod
    def from_orm(cls, conv: Any) -> "ConversationDetail":  # type: ignore[override]
        base = ConversationSummary.from_orm(conv)
        return cls(
            **base.model_dump(),
            messages=[MessageResponse.from_orm(m) for m in (conv.messages or [])],
        )
