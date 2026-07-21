from __future__ import annotations

import asyncio
import logging
import uuid
from http.cookies import SimpleCookie

import socketio

from app.core.guards import get_allowed_tables
from app.core.security import resolve_user
from app.db.models.chat import Conversation
from app.db.session import AsyncSessionLocal
from app.modules.chat.service import run_message_pipeline

logger = logging.getLogger(__name__)


def _extract_token(environ: dict) -> str | None:
    """Parse the access_token cookie out of the raw ASGI environ's Cookie header."""
    raw_cookie = environ.get("HTTP_COOKIE", "")
    if not raw_cookie:
        return None
    jar = SimpleCookie()
    jar.load(raw_cookie)
    morsel = jar.get("access_token")
    return morsel.value if morsel else None


def register_handlers(sio: socketio.AsyncServer) -> None:
    """Attach all chat-related Socket.IO event handlers to the given server."""

    @sio.event
    async def connect(sid: str, environ: dict, auth: dict | None = None) -> None:
        token = _extract_token(environ)
        try:
            user = await resolve_user(token)
        except Exception as exc:
            logger.info("Socket.IO connection rejected (sid=%s): %s", sid, exc)
            raise socketio.exceptions.ConnectionRefusedError("Not authenticated")

        await sio.save_session(sid, {"user": user})
        logger.info("Socket.IO connected: sid=%s user=%s", sid, user.get("id"))

    @sio.event
    async def disconnect(sid: str) -> None:
        # No in-memory state to clean up — send_message() opens its own DB
        # session per call and, once started, runs independently of this
        # connection's lifetime (see below).
        logger.info("Socket.IO disconnected: sid=%s", sid)

    @sio.on("send_message")
    async def send_message(sid: str, data: dict) -> None:
        """
        data: {conversation_id: str, question: str, glossary_term_ids?: list[str]}

        Validates conversation ownership, then runs the LangGraph pipeline
        as an independent task, emitting each (event_name, data) tuple from
        run_message_pipeline() to the caller as it becomes available.

        glossary_term_ids (M8): IDs of glossary terms the user attached via
        the composer's "@" picker. Optional — omitted or empty means no
        terms were referenced for this message.
        """
        session = await sio.get_session(sid)
        user = session["user"]

        conversation_id  = data.get("conversation_id", "")
        question         = (data.get("question") or "").strip()
        glossary_term_ids = data.get("glossary_term_ids") or []

        if not question:
            await sio.emit("error", {"message": "question must not be empty"}, room=sid)
            return

        try:
            conv_uuid = uuid.UUID(conversation_id)
        except ValueError:
            await sio.emit("error", {"message": "Invalid conversation ID."}, room=sid)
            return

        async with AsyncSessionLocal() as db:
            conv = await db.get(Conversation, conv_uuid)

        if not conv or conv.tenant_id != user["tenant_id"]:
            await sio.emit("error", {"message": "Conversation not found."}, room=sid)
            return

        async def _run() -> None:
            try:
                async for event_name, event_data in run_message_pipeline(
                    conversation_id=conversation_id,
                    question=question,
                    datasource_id=str(conv.datasource_id),
                    schema_name=conv.schema_name,
                    tenant_id=user["tenant_id"],
                    user_id=user["id"],
                    allowed_tables=get_allowed_tables(user),
                    glossary_term_ids=glossary_term_ids,
                ):
                    await sio.emit(event_name, event_data, room=sid)
            except Exception as exc:
                logger.error("send_message task failed (sid=%s): %s", sid, exc)
                await sio.emit("error", {"message": str(exc)}, room=sid)

        # Fired as an independent task (not awaited here) so the pipeline
        # keeps running — and still persists the assistant's message — even
        # if this client disconnects before it finishes.
        asyncio.create_task(_run())
