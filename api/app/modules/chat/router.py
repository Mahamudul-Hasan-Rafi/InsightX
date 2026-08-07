"""
api/app/modules/chat/router.py
───────────────────────────────
FastAPI router for chat conversation CRUD (plain REST).

Endpoints
─────────
  POST   /conversations             Create a new chat session
  GET    /conversations             List the caller's conversations
  GET    /conversations/{id}        Fetch conversation + all messages
  DELETE /conversations/{id}        Delete a conversation

Sending a message is NOT here — it moved to Socket.IO
(api/app/modules/chat/socket_handlers.py, "send_message" event) for realtime
delivery with automatic long-polling → WebSocket upgrade. These simple,
one-shot CRUD operations gain nothing from a persistent socket connection,
so they stay plain REST.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user
from app.db.session import get_db
from app.modules.chat import service
from app.modules.chat.schemas import (
    ConversationDetail,
    ConversationSummary,
    CreateConversationRequest,
    MessageResponse,
)

router = APIRouter()

# ── Conversation management ───────────────────────────────────────────────────

@router.post("/conversations", status_code=201)
@router.post("/conversations/", status_code=201)
async def create_conversation(
    req:          CreateConversationRequest,
    current_user: dict             = Depends(get_current_user),
    db:           AsyncSession     = Depends(get_db),
):
    conv = await service.create_conversation(
        datasource_id=req.datasource_id,
        schema_name=req.schema_name,
        tenant_id=current_user["tenant_id"],
        user_id=current_user["id"],
        db=db,
    )
    await db.commit()
    return ConversationSummary.from_orm(conv)


@router.get("/conversations")
@router.get("/conversations/")
async def list_conversations(
    limit:        int          = 20,
    current_user: dict         = Depends(get_current_user),
    db:           AsyncSession = Depends(get_db),
):
    convs = await service.list_conversations(
        tenant_id=current_user["tenant_id"],
        user_id=current_user["id"],
        limit=limit,
        db=db,
    )
    return [ConversationSummary.from_orm(c) for c in convs]


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    limit:           int | None = Query(
        None, ge=1, le=50,
        description=(
            "If set, only return the most recent N messages instead of the "
            "full thread. Used by the frontend's reconnect-reconciliation "
            "fetch, which only needs to check whether one stranded turn "
            "resolved, not replay the whole conversation."
        ),
    ),
    current_user:    dict         = Depends(get_current_user),
    db:              AsyncSession = Depends(get_db),
):
    if limit is not None:
        result = await service.get_conversation_tail(
            conversation_id=conversation_id,
            tenant_id=current_user["tenant_id"],
            limit=limit,
            db=db,
        )
        if not result:
            raise HTTPException(status_code=404, detail="Conversation not found.")
        conv, recent_messages = result
        base = ConversationSummary.from_orm(conv)
        return ConversationDetail(
            **base.model_dump(),
            messages=[MessageResponse.from_orm(m) for m in recent_messages],
        )

    conv = await service.get_conversation_with_messages(
        conversation_id=conversation_id,
        tenant_id=current_user["tenant_id"],
        db=db,
    )
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return ConversationDetail.from_orm(conv)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: str,
    current_user:    dict         = Depends(get_current_user),
    db:              AsyncSession = Depends(get_db),
):
    deleted = await service.delete_conversation(
        conversation_id=conversation_id,
        tenant_id=current_user["tenant_id"],
        db=db,
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    await db.commit()
