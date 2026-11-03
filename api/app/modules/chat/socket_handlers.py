from __future__ import annotations

import asyncio
import logging
import uuid
from http.cookies import SimpleCookie

import socketio

from app.core.error_messages import user_facing_error
from app.core.guards import get_allowed_datasources, get_data_clearance, get_allowed_tables
from app.modules.datasources.service import get_datasource_name
from app.core.security import resolve_user, session_access_token
from app.db.models.chat import Conversation
from app.db.session import AsyncSessionLocal
from app.core.observability import get_tracer, record_exception, safe_set_attributes
from app.modules.chat.service import (
    TURN_IN_FLIGHT_MESSAGE, _owns as _service_owns, run_message_pipeline,
)
from app.modules.notifications.activity_service import actor_name, client_ip_from_environ

logger = logging.getLogger(__name__)

_TRACER = get_tracer("insightx.chat")


def _owns(conv: Conversation | None, user: dict) -> bool:
    """
    Socket-side adapter over chat/service.py::_owns — the socket layer holds a
    `user` dict where the REST layer passes tenant_id/user_id separately.
    Kept as a thin wrapper (not a second implementation) so the ownership rule
    lives in exactly one place.
    """
    return _service_owns(conv, user["tenant_id"], user["id"])

# conversation_id -> the asyncio.Task running that conversation's in-flight
# run_message_pipeline(). Module-level (not per-connection) since a
# cancel_message request could in principle arrive on a different sid than
# the one that started the run (e.g. a reconnect mid-generation) — keying by
# conversation_id, not sid, means cancellation isn't tied to a specific
# socket connection surviving. One entry per conversation at a time.
#
# SINGLE-FLIGHT (2026-10-18). This used to assume "a new send_message for
# the same conversation can't fire while the frontend has it disabled during
# pendingTurn" and simply OVERWROTE the entry. That assumption is false: the
# frontend re-enables the composer after its 180 s stall timer, and after a
# socket reconnect (events go to the OLD sid, so the stall timer is never
# reset) — while the server-side task is still generating / executing /
# retrying a slow attendance query. The overwrite then left TWO pipeline runs
# alive for one conversation; their log lines interleaved (a critic "pass"
# and the PREVIOUS turn's SQL executing before this turn's regenerated SQL
# existed), the second run read history before the first had persisted its
# answer, and the first run became unreachable by cancel_message.
# `_claim_run` now refuses a second run while one is still in flight.
_running_tasks: dict[str, asyncio.Task] = {}


def _claim_run(conversation_id: str, start) -> asyncio.Task | None:
    """
    Atomically check-and-register the pipeline task for a conversation.

    Returns the new task, or None when a previous run for the same
    conversation is still in flight (the caller then tells the client and
    starts nothing). `start` is a zero-argument callable returning the
    coroutine to run.

    Deliberately SYNCHRONOUS: there is no `await` between reading
    `_running_tasks` and writing it, so on the single-threaded event loop two
    send_message handlers interleaving at their awaits can never both pass the
    check. This registry is per API process: a second worker, or another
    machine on the same metadata database, has its own. A run on one of those
    is refused by service._try_claim_conversation_turn instead.
    """
    existing = _running_tasks.get(conversation_id)
    if existing is not None and not existing.done():
        return None
    task = asyncio.create_task(start())
    _running_tasks[conversation_id] = task
    return task


def _parse_cookies(environ: dict) -> dict[str, str]:
    """
    Parse the raw ASGI environ's Cookie header into a plain name → value map.

    The handshake has no Starlette Request, so this stands in for
    `request.cookies` and feeds the same session_access_token() lookup that
    get_current_user() uses — the browser's `insightx_session` id is resolved
    to the server-side access token there (tokens are no longer cookies).
    """
    raw_cookie = environ.get("HTTP_COOKIE", "")
    if not raw_cookie:
        return {}
    jar = SimpleCookie()
    jar.load(raw_cookie)
    return {name: morsel.value for name, morsel in jar.items()}


def register_handlers(sio: socketio.AsyncServer) -> None:
    """Attach all chat-related Socket.IO event handlers to the given server."""

    @sio.event
    async def connect(sid: str, environ: dict, auth: dict | None = None) -> None:
        try:
            # Inside the try: the session lookup can raise too (503 when the
            # session store is down), and any failure here must refuse the
            # connection rather than crash the handshake.
            token = await session_access_token(_parse_cookies(environ))
            user = await resolve_user(token)
        except Exception as exc:
            logger.info("Socket.IO connection rejected (sid=%s): %s", sid, exc)
            raise socketio.exceptions.ConnectionRefusedError("Not authenticated")

        # Captured HERE, not per-message: `environ` is only ever handed to
        # `connect`, and it's the raw ASGI environ, not a Starlette Request —
        # see activity_service.client_ip_from_environ for why this needs its
        # own helper. Without this the activity trail's "IP" column has
        # always read "—" for every chat-originated row.
        ip_address = client_ip_from_environ(environ)

        await sio.save_session(sid, {"user": user, "ip_address": ip_address})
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
        ip_address = session.get("ip_address")

        conversation_id  = data.get("conversation_id", "")
        question         = (data.get("question") or "").strip()
        glossary_term_ids = data.get("glossary_term_ids") or []

        if not question:
            await sio.emit("error", {"message": "question must not be empty"}, room=sid)
            return

        try:
            conv_uuid = uuid.UUID(conversation_id)
        except ValueError:
            # The client sees this via the emitted error event, but nothing
            # about it was previously visible server-side — an operator
            # watching for repeated bad IDs (a stale link, a client bug)
            # would see nothing at all before this line existed.
            logger.warning(
                "send_message: invalid conversation_id %r (sid=%s)", conversation_id, sid,
            )
            await sio.emit("error", {"message": "Invalid conversation ID."}, room=sid)
            return

        async with AsyncSessionLocal() as db:
            conv = await db.get(Conversation, conv_uuid)
            # Resolve the datasource name in the same session (before it closes)
            # so table access can be scoped to it: {ds_name}:table:{table}:read.
            ds_name = (
                await get_datasource_name(str(conv.datasource_id), user["tenant_id"], db)
                if conv is not None
                else None
            )

        # tenant AND user — a conversation is personal. See
        # chat/service.py::_owns for why tenant alone was a cross-user hole.
        # Same generic "not found" as a bad id, so a probe learns nothing.
        if not _owns(conv, user):
            await sio.emit("error", {"message": "Conversation not found."}, room=sid)
            return

        async def _run() -> None:
            # Story 116917 — the ROOT span for a chat turn.
            #
            # FastAPIInstrumentor cannot see this: Socket.IO traffic is served
            # by the ASGIApp wrapper and never reaches FastAPI. Since the
            # NL-to-SQL pipeline's primary entry point is this socket event
            # rather than an HTTP route, without a root span here every
            # per-node span from agent/graph.py would be a parentless root and
            # the AC's "trace one query from entry to result" would be
            # impossible. Opening it inside _run() (not around create_task)
            # keeps the span's lifetime equal to the pipeline's.
            #
            # Question text is deliberately NOT an attribute — it's user data.
            with _TRACER.start_as_current_span("chat.send_message") as span:
                safe_set_attributes(span, {
                    "insightx.conversation_id": conversation_id,
                    "insightx.tenant_id":       user["tenant_id"],
                    "insightx.datasource_id":   str(conv.datasource_id),
                    "insightx.schema_name":     conv.schema_name,
                    "insightx.question_length": len(question),
                    "insightx.glossary_terms":  len(glossary_term_ids or []),
                })
                await _run_pipeline(span)

        async def _run_pipeline(span) -> None:
            try:
                async for event_name, event_data in run_message_pipeline(
                    conversation_id=conversation_id,
                    question=question,
                    datasource_id=str(conv.datasource_id),
                    schema_name=conv.schema_name,
                    tenant_id=user["tenant_id"],
                    user_id=user["id"],
                    allowed_tables=get_allowed_tables(user, ds_name),
                    clearance=get_data_clearance(user, ds_name),
                    # feat:{ds}:read — consumed by the @schema-exploration node.
                    allowed_datasources=get_allowed_datasources(user),
                    user_name=actor_name(user),
                    ip_address=ip_address,
                    glossary_term_ids=glossary_term_ids,
                ):
                    # Every event names its conversation. The run outlives a
                    # chat switch in the same tab, and without this the page
                    # cannot tell a late event from the chat now on screen.
                    if isinstance(event_data, dict):
                        event_data = {**event_data, "conversation_id": conversation_id}
                    await sio.emit(event_name, event_data, room=sid)
            except asyncio.CancelledError:
                # run_message_pipeline() already emitted "cancelled" and
                # persisted the partial turn before re-raising — nothing
                # left to do here except let the task finish unwinding.
                safe_set_attributes(span, {"insightx.cancelled": True})
                raise
            except Exception as exc:
                record_exception(span, exc)
                logger.error("send_message task failed (sid=%s): %s", sid, exc)
                await sio.emit("error", {"message": user_facing_error(exc),
                                         "conversation_id": conversation_id}, room=sid)
            finally:
                # Only clear the registry entry if it's still THIS run — a
                # brand-new message on the same conversation may have already
                # replaced it by the time this finally block runs.
                if _running_tasks.get(conversation_id) is asyncio.current_task():
                    _running_tasks.pop(conversation_id, None)

        # Fired as an independent task (not awaited here) so the pipeline
        # keeps running — and still persists the assistant's message — even
        # if this client disconnects before it finishes. Tracked by
        # conversation_id so cancel_message can find and cancel it.
        #
        # Single-flight: refuse rather than start a second concurrent run for
        # the same conversation (see _running_tasks / _claim_run). The old run
        # keeps going, persists its answer, and stays cancellable.
        if _claim_run(conversation_id, _run) is None:
            logger.warning(
                "send_message refused: conversation %s already has a run in flight (sid=%s)",
                conversation_id, sid,
            )
            await sio.emit("error", {"message": TURN_IN_FLIGHT_MESSAGE}, room=sid)
            return

    @sio.on("cancel_message")
    async def cancel_message(sid: str, data: dict) -> None:
        """
        data: {conversation_id: str}

        Cancels the in-flight run_message_pipeline() task for this
        conversation, if one exists. Cancelling the asyncio.Task interrupts
        whatever it's currently awaiting — including an in-progress Ollama
        call inside the LangGraph pipeline — which aborts that HTTP
        connection. Ollama notices the disconnect and stops generating
        server-side (not 100% guaranteed on every Ollama version, but this
        is the actual mechanism — there's no separate Ollama "stop" API).
        See run_message_pipeline()'s CancelledError handling for how the
        partial turn gets persisted and reported back to the client.

        Same ownership check as send_message: silently ignores a request for
        a conversation this caller doesn't own (tenant AND user), rather than
        letting one user cancel another's generation.
        """
        session = await sio.get_session(sid)
        user = session["user"]

        conversation_id = data.get("conversation_id", "")
        try:
            conv_uuid = uuid.UUID(conversation_id)
        except ValueError:
            # Unlike the ownership check a few lines below (deliberately
            # silent — see this method's docstring), there's no anti-probe
            # reason to hide a plain malformed-id input error: the client
            # gets no feedback here at all today, and neither did the server.
            logger.warning(
                "cancel_message: invalid conversation_id %r (sid=%s)", conversation_id, sid,
            )
            return

        async with AsyncSessionLocal() as db:
            conv = await db.get(Conversation, conv_uuid)
        if not _owns(conv, user):
            return

        task = _running_tasks.get(conversation_id)
        if task and not task.done():
            task.cancel()
            logger.info(
                "Cancellation requested for conversation %s (sid=%s)",
                conversation_id, sid,
            )
