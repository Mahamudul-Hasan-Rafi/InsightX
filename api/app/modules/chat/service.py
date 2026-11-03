from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, AsyncGenerator

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models.chat import ChatMessage, Conversation, message_order
from app.db.models.nl_query import (
    CANCELLED_BY_USER_MESSAGE, ERROR_KIND_CANCELLED, NLQueryHistory,
)
from app.db.session import AsyncSessionLocal
from app.modules.artifacts.service import save_report_artifact
from app.modules.glossary.service import fetch_terms_for_prompt, format_glossary_context, mark_applied
from app.modules.chat.reasoning_steps import ReasoningTrace
from app.modules.nl_query.result_cache import (
    get_cache as get_result_cache, get_context_version,
    make_key as make_cache_key, should_cache,
)
from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.intent.contract import legacy_intent_to_route
from app.modules.nl_query.intent.interpretation import request_interpretation
from app.modules.nl_query.intent.deterministic import strip_schema_exploration_token
from app.modules.nl_query.service import _initial_state
from app.modules.nl_query.execution_errors import turn_error_kind
from app.core import langfuse_tracing
from app.core.clearance import Clearance
from app.core.config import settings
# Turns a raw provider exception ("Error code: 403 - {...}") into one
# readable sentence before it reaches the transcript or the database.
from app.core.error_messages import user_facing_error

logger = logging.getLogger(__name__)


# Shown when a conversation already has a run in flight. Used by both single-
# flight checks: socket_handlers._claim_run (this process) and
# _try_claim_conversation_turn below (every process on this metadata database).
TURN_IN_FLIGHT_MESSAGE = (
    "A previous question in this conversation is still running. "
    "Wait for it to finish, or stop it, before asking another."
)


async def _try_claim_conversation_turn(db: AsyncSession, conv_uuid: uuid.UUID) -> bool:
    """
    Claim this conversation's one in-flight turn across EVERY backend process.

    socket_handlers._claim_run only sees runs in its own process, but several
    backends can share one metadata database. MEASURED (2026-11-01): two
    developers' machines on one Keycloak account each ran a turn in the same
    conversation at once. Neither process could see the other's run, the two
    turns interleaved in history, and a reload showed a question its reader
    never asked, with the answers out of order.

    The lock belongs to this turn's own transaction, which stays open until the
    answer is persisted, so commit, rollback, cancellation or a dead connection
    all release it and it cannot be left behind. "Try" because a second question
    must be refused at once, not queue behind a run that can take minutes.

    PostgreSQL only: SQLite (explicit local/test fallback) has no advisory locks
    and serves one process, so _claim_run already covers it.
    """
    if db.get_bind().dialect.name != "postgresql":
        return True
    result = await db.execute(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"chat_turn:{conv_uuid}"},
    )
    return bool(result.scalar())


def _published_result(node_name: str, node_out: dict) -> dict | None:
    """Expose only governed, reviewed final rows when the judge is enabled."""
    if not (node_out.get('columns') or node_out.get('rows')):
        return None
    if node_name=='sql_executor' and settings.result_judge_enabled:
        return None
    return {key:node_out.get(key) or default for key,default in (
        ('columns',[]),('rows',[]),('row_count',0),('exec_ms',0))}


# ─────────────────────────────────────────────────────────────────────────
# Failed turns are still recorded
# ─────────────────────────────────────────────────────────────────────────

def _json_safe(value: Any) -> Any:
    """A JSON round trip with `default=str`: every non-JSON value becomes text."""
    if value is None:
        return None
    return json.loads(json.dumps(value, default=str))


def _intent_provenance(final: dict[str, Any]) -> dict[str, Any]:
    """
    The four chat_messages provenance columns (alembic 0023) for one turn.

    WHY the turn got its route/relation — which stage decided it, which alarms
    summoned the verifier, which rules overrode the model. Shared by every
    assistant-row write below so a successful and a cancelled turn can never
    record it differently.

    Empty values become NULL rather than "" / []: a turn that no router decided
    (e.g. one that failed before classification) should read as "unknown", not
    as "decided, with no reasons".
    """
    return {
        "intent_source":         final.get("intent_source") or None,
        "intent_escalations":    list(final.get("intent_escalations") or []) or None,
        "intent_notes":          list(final.get("intent_notes") or []) or None,
        "intent_prompt_version": final.get("intent_prompt_version") or None,
    }


def _interpretation_record(question: str, final: dict[str, Any]) -> dict[str, Any] | None:
    """
    chat_messages.interpretation (alembic 0029) for one turn, or None.

    `final` holds node outputs only, so the user's question is merged back in.
    None when the turn never reached question_resolver (no effective_question):
    a conversational reply or export has no SQL request to interpret.
    """
    if "effective_question" not in final:
        return None
    return request_interpretation({"question": question, **final})


# chat_messages.error_message is TEXT, but a raw driver/ORM exception can
# carry a whole SQL statement and parameter dump; the UI shows one line.
_MAX_PERSISTED_ERROR_CHARS = 1000


async def _persist_failed_turn(
    db: AsyncSession,
    *,
    conv_uuid: uuid.UUID | None,
    question: str,
    error: str,
) -> str | None:
    """
    Record a failed turn — the user's question plus an assistant error reply —
    in a FRESH transaction, after run_message_pipeline's generic handler has
    rolled back everything the turn wrote.

    Deliberately minimal: only the two chat_messages rows. No NLQueryHistory
    row (the failure may BE that row's foreign key — a deleted datasource),
    no rows/visualization (the failure may be those values), no activity log.

    Best effort, and it must never raise: the caller is already reporting an
    error, and a second failure here (the metadata DB itself being down, or
    the conversation having been deleted mid-turn) must not replace that
    report with a less useful one. Returns the assistant row's id, or None.
    """
    if conv_uuid is None:
        return None
    try:
        db.add(ChatMessage(conversation_id=conv_uuid, role="user", content=question))
        failed = ChatMessage(
            conversation_id=conv_uuid,
            role="assistant",
            content="",
            error_message=(error or "The request failed.")[:_MAX_PERSISTED_ERROR_CHARS],
        )
        db.add(failed)

        # Same auto-title rule as a successful turn, so a conversation whose
        # FIRST question failed is not left named "New conversation".
        conv = await db.get(Conversation, conv_uuid)
        if conv and conv.title == "New conversation":
            conv.title = question[:80]

        await db.flush()
        await db.commit()
        return str(failed.id)
    except Exception:
        logger.exception("Could not record the failed turn for conversation %s", conv_uuid)
        try:
            await db.rollback()
        except Exception:
            pass
        return None


# ─────────────────────────────────────────────────────────────────────────
# M7 — Notifications & Alerts hooks (Feature 107131)
#
# Both are called from run_message_pipeline() after the turn's own commit and
# both are best-effort by construction: the helpers they delegate to open
# their own sessions and swallow their own failures, so neither can turn a
# successfully-answered question into a user-visible error.
# ─────────────────────────────────────────────────────────────────────────

async def _record_turn_activity(
    *,
    tenant_id:     str,
    user_id:       str,
    user_name:     str | None,
    ip_address:    str | None,
    datasource_id: str,
    schema_name:   str,
    final:         dict[str, Any],
    elapsed:       float,
) -> None:
    """
    Log one chat turn to the M7 activity trail (Story 116900).

    user_name / ip_address are resolved by the Socket.IO layer (there is no
    Starlette Request on this path — see activity_service.
    client_ip_from_environ) and threaded down from run_message_pipeline.
    Both were None here for a long time, which is why chat-originated rows
    on the Activity Log page showed a raw user_id instead of a name and a
    blank IP column — log_activity() has always accepted both, nothing on
    this path ever supplied them.
    """
    from app.modules.notifications.activity_service import log_activity

    await log_activity(
        tenant_id=tenant_id,
        user_id=user_id,
        user_name=user_name,
        ip_address=ip_address,
        action="query_executed",
        resource_type="datasource",
        resource_id=datasource_id,
        details={
            "schema_name":     schema_name,
            "row_count":       final.get("row_count"),
            "exec_ms":         final.get("exec_ms"),
            "elapsed_seconds": round(elapsed, 1),
            "source":          "chat",
        },
    )


async def _notify_if_long_running(
    *,
    tenant_id:       str,
    user_id:         str,
    conversation_id: str,
    message_id:      str | None,
    question:        str,
    elapsed:         float,
    error:           str | None,
) -> None:
    """
    Raise an insight_ready / insight_failed notification when a turn took
    longer than settings.notification_long_running_query_seconds (Story 116899).

    Short turns raise nothing at all: the user watched those complete in the
    chat window, so a notification would be pure noise. The threshold is a
    single config value, deliberately not a per-user preference — that's what
    the story specifies.
    """
    from app.core.config import settings
    from app.modules.notifications import service as notification_service

    threshold = settings.notification_long_running_query_seconds
    if threshold <= 0 or elapsed < threshold:
        return

    if error:
        await notification_service.notify_insight_failed(
            tenant_id=tenant_id,
            user_id=user_id,
            conversation_id=conversation_id,
            question=question,
            error=error,
            elapsed_seconds=elapsed,
        )
    else:
        await notification_service.notify_insight_ready(
            tenant_id=tenant_id,
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id or "",
            question=question,
            elapsed_seconds=elapsed,
        )

# How many prior exchanges (user + assistant pairs) to load for conversation-
# aware SQL generation/intent classification — see agent/state.py's `messages`
# field and context_builder.format_conversation_history(). Bounded to keep the
# LLM prompt from growing unbounded as a conversation gets long.
_MAX_HISTORY_TURNS = 3


def _is_user_retry(history_messages: list[BaseMessage], question: str) -> bool:
    """True when this turn repeats the previous user question verbatim.

    That is what the frontend's Retry button sends (insight/page.tsx re-sends
    the same question as a NEW turn), so the Langfuse trace can be tagged
    "attempt:user-retry" and compared with the turn it retries. Whitespace and
    case are ignored; any other difference makes it a new question.
    """
    def _norm(text: Any) -> str:
        return " ".join(str(text or "").split()).casefold()
    for message in reversed(history_messages or []):
        if isinstance(message, HumanMessage):
            return _norm(message.content) == _norm(question)
    return False


async def _load_recent_history(conv_uuid: uuid.UUID, db: AsyncSession,
                               turns: int = _MAX_HISTORY_TURNS) -> list[BaseMessage]:
    """
    Fetch the last `turns` (default _MAX_HISTORY_TURNS) already-completed turns of this
    conversation (NOT the current in-flight question, which hasn't been
    inserted yet when this is called) as LangChain messages.

    Assistant turns carry both the SQL that was generated and the narrative —
    a correction like "why only status A, give me the count of all" needs to
    reference the previous SQL, not just its prose summary.

    content uses narrative_summary (one sentence) instead of the full
    narrative when available — the SQL itself stays completely verbatim
    (structurally important for corrections), but the prose doesn't need to
    be. Without this, a long session re-sends N full paragraphs into every
    future prompt just to recall context a one-line summary already covers,
    which is pure token growth with no benefit past the first re-read.
    narrative_summary is NULL for conversational replies and any row written
    before this column existed, so this falls back to the full content —
    those are typically already short, so nothing is lost by not compacting
    them further.

    Also attaches is_correct=False (thumbs-down feedback, via the soft FK
    ChatMessage.query_id → NLQueryHistory.id) to any assistant turn the user
    has since marked wrong — without this, a hallucinated answer sits in the
    next _MAX_HISTORY_TURNS turns' context looking exactly as trustworthy as
    a correct one, and a similar follow-up question can end up imitating the
    same wrong SQL/answer instead of learning from it. See
    context_builder.format_conversation_history()'s "MARKED INCORRECT"
    rendering, which is what this flag drives.
    """
    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conv_uuid)
        .order_by(*message_order(newest_first=True))
        .limit(turns * 2)
    )
    rows = list(reversed(result.scalars().all()))  # chronological order

    query_ids = [row.query_id for row in rows if row.query_id is not None]
    feedback_by_query_id: dict[uuid.UUID, bool] = {}
    if query_ids:
        fb_result = await db.execute(
            select(NLQueryHistory.id, NLQueryHistory.is_correct)
            .where(NLQueryHistory.id.in_(query_ids), NLQueryHistory.is_correct.is_not(None))
        )
        feedback_by_query_id = {qid: is_correct for qid, is_correct in fb_result.all()}

    history: list[BaseMessage] = []
    for row in rows:
        if row.role == "user":
            # The mode token is an instruction, not part of the question, and
            # the classifier and retrieval should not read it as words.
            tagged, cleaned = strip_schema_exploration_token(row.content or "")
            history.append(HumanMessage(content=cleaned if tagged else row.content))
        else:
            # content is the COMPACT form (summary, falling back to the full
            # narrative) — this list is fed directly to ChatOllama by
            # chat_node's conversational handler, so anything baked into
            # content gets echoed back verbatim by the model (it imitates the
            # shape of prior assistant turns). The SQL goes in
            # additional_kwargs instead — invisible to that direct chat call,
            # but readable by context_builder.format_conversation_history()
            # for the SQL-generation prompt, which needs it for follow-up
            # corrections like "now filter by X".
            kwargs: dict[str, Any] = {"sql": row.sql} if row.sql else {}
            if feedback_by_query_id.get(row.query_id) is False:
                kwargs["is_correct"] = False
            # Routing metadata for the intent classifier's compact history
            # (intent/history.py) and the topic-boundary cut in
            # intent/context_policy.py. `route` falls back to the legacy label
            # so turns written before routes were persisted still show one.
            route = row.route or legacy_intent_to_route(row.intent)
            if route:
                kwargs["route"] = route
            if row.relation:
                kwargs["relation"] = row.relation
            kwargs["failed"] = bool(row.error_message)
            kwargs["has_result"] = bool(
                row.sql and not row.error_message and row.rows not in (None, "", "[]")
            )
            # How that turn's request was UNDERSTOOD, when the resolver rewrote
            # it (chat_messages.interpretation, alembic 0029). Read by the
            # intent classifier's compact history (intent/history.py) so an
            # earlier "Can you rank HIS late days…" shows who "his" was. Only
            # rewritten turns carry it; an unrewritten one adds nothing.
            interpretation = getattr(row, "interpretation", None)
            if (isinstance(interpretation, dict) and interpretation.get("rewritten")
                    and interpretation.get("effective_question")):
                kwargs["effective_question"] = str(interpretation["effective_question"])
            history.append(AIMessage(
                # Preserve the actual question for clarification answers; a
                # summary like "Asked the user to clarify" loses the detail.
                content=row.content if row.route == "clarification_required" else row.narrative_summary or row.content,
                additional_kwargs=kwargs,
            ))
    return history


# ── Conversation CRUD ─────────────────────────────────────────────────────────

async def create_conversation(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    user_id:       str,
    db:            AsyncSession,
) -> Conversation:
    """Insert a new conversation row and return it (caller must commit)."""
    conv = Conversation(
        datasource_id=uuid.UUID(datasource_id),
        schema_name=schema_name,
        tenant_id=tenant_id,
        user_id=user_id,
        title="New conversation",
    )
    db.add(conv)
    await db.flush()
    return conv


async def list_conversations(
    tenant_id: str,
    user_id:   str,
    limit:     int,
    db:        AsyncSession,
) -> list[Conversation]:
    result = await db.execute(
        select(Conversation)
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.user_id   == user_id,
        )
        .order_by(desc(Conversation.updated_at))
        # The cap is a guard against a pathological request, not a product
        # limit. It was 100, which the sidebar's "Show more" would hit as a
        # hard ceiling: past that the list simply stopped growing and older
        # conversations became permanently unreachable in the UI. A summary
        # row here is a handful of scalar columns (no messages are loaded),
        # so 500 is still a trivially small response.
        .limit(min(limit, 500))
    )
    return list(result.scalars().all())


async def get_conversation_with_messages(
    conversation_id: str,
    tenant_id:       str,
    user_id:         str,
    db:              AsyncSession,
) -> Conversation | None:
    conv_uuid = _as_uuid(conversation_id)
    if conv_uuid is None:
        return None
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(
            Conversation.id        == conv_uuid,
            Conversation.tenant_id == tenant_id,
            Conversation.user_id   == user_id,
        )
    )
    return result.scalar_one_or_none()


async def get_conversation_tail(
    conversation_id: str,
    tenant_id:       str,
    user_id:         str,
    limit:           int,
    db:              AsyncSession,
) -> tuple[Conversation, list[ChatMessage]] | None:
    """
    Fetch a conversation plus only its most recent `limit` messages —
    for the frontend's reconnect-reconciliation fetch, which only needs to
    check whether one stranded turn resolved, not replay the whole thread.

    Deliberately does NOT touch conv.messages (the ORM-managed relationship,
    declared cascade="all, delete-orphan" in the model). Reassigning it to a
    trimmed list would mark every excluded message as orphaned and DELETE it
    on the next flush — this returns the trimmed list separately instead.
    """
    conv_uuid = _as_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid) if conv_uuid else None
    if not _owns(conv, tenant_id, user_id):
        return None

    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conv.id)
        .order_by(*message_order(newest_first=True))
        .limit(limit)
    )
    recent = list(reversed(result.scalars().all()))  # chronological order
    return conv, recent


def _as_uuid(conversation_id: str) -> uuid.UUID | None:
    """
    Parse a conversation id, returning None instead of raising on garbage.

    `conversation_id` arrives straight off the URL, and /insight reads its
    `?chat=` search param without validating it — so a stale or malformed value
    (`undefined` is the classic one) reached `uuid.UUID(...)` and raised
    ValueError, which surfaced as an HTTP 500 rather than a 404.

    Returning None lets each caller below express the miss in whatever way its
    own contract already uses for "no such conversation", which keeps a
    malformed id indistinguishable from a nonexistent one — the same
    anti-probe posture _owns documents.
    """
    try:
        return uuid.UUID(conversation_id)
    except (ValueError, AttributeError, TypeError):
        return None


def _owns(conv: Conversation | None, tenant_id: str, user_id: str) -> bool:
    """
    The single ownership predicate for a conversation.

    SECURITY — a conversation is a PERSONAL resource, so both tenant AND user
    must match. Read/delete/send used to check tenant only, while
    list_conversations has always filtered on both. That gap meant a user
    could never SEE another user's conversation in the sidebar but, given its
    UUID, could still read, delete, or post messages into it as long as they
    shared a tenant. Callers must report a miss as the same generic
    "not found" they'd report for a nonexistent id — never a distinct
    "forbidden", which would confirm the row exists.

    Mirrors the tenant+user scoping insights/service.py::_get_owned_insight
    and artifacts/service.py have always used.
    """
    return conv is not None and conv.tenant_id == tenant_id and conv.user_id == user_id


async def rename_conversation(
    conversation_id: str,
    new_title:       str,
    tenant_id:       str,
    user_id:         str,
    db:              AsyncSession,
) -> Conversation:
    """
    Renames a conversation. Follows insights/service.py::rename_insight:
    strip, reject empty, no-op when unchanged, flush, refresh.

    Raises ValueError when not found or the title is empty — the router maps
    both to 404/422 respectively.
    """
    conv_uuid = _as_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid) if conv_uuid else None
    if not _owns(conv, tenant_id, user_id):
        raise ValueError(f"Conversation {conversation_id!r} not found")

    new_title = new_title.strip()
    if not new_title:
        raise ValueError("Conversation title must not be empty.")

    if new_title == conv.title:
        # Nothing to write — return current state rather than bumping
        # updated_at (which would re-sort the sidebar for a no-op edit).
        return conv

    conv.title = new_title
    await db.flush()
    # Explicit refresh: updated_at is server-side (onupdate=func.now()), so the
    # in-session object still holds the stale value until re-read. Same reason
    # insights/service.py::rename_insight refreshes.
    await db.refresh(conv)
    return conv


async def delete_conversation(
    conversation_id: str,
    tenant_id:       str,
    user_id:         str,
    db:              AsyncSession,
) -> bool:
    conv_uuid = _as_uuid(conversation_id)
    conv = await db.get(Conversation, conv_uuid) if conv_uuid else None
    if not _owns(conv, tenant_id, user_id):
        return False
    await db.delete(conv)
    return True


# ── Message pipeline ──────────────────────────────────────────────────────────

def _replay_cached_events(payload: dict) -> list[tuple[str, dict]]:
    """
    Turn a cached turn back into the socket event sequence a live turn emits.

    Kept as a plain function (not inline) so the contract is testable and so the
    ordering stays identical to the live path in run_message_pipeline — a client
    must not be able to tell the difference except by reading the `cached` flag.
    Events with no cached content are skipped rather than emitted empty.
    """
    events: list[tuple[str, dict]] = []
    if payload.get("sql"):
        events.append(("sql", {"sql": payload["sql"]}))
    events.append(("result", {
        "columns":   payload.get("columns") or [],
        "rows":      payload.get("rows") or [],
        "row_count": payload.get("row_count", 0),
        "exec_ms":   payload.get("exec_ms", 0),
        "cached":    True,
        "cache_age_seconds": payload.get("cache_age_seconds", 0),
    }))
    if payload.get("visualization"):
        events.append(("visualization", payload["visualization"]))
    if payload.get("narrative"):
        events.append(("narrative", {"narrative": payload["narrative"]}))
    events.append(("done", {
        "message_id": payload.get("message_id", ""),
        "query_id":   payload.get("query_id", ""),
        "cached":     True,
    }))
    return events


async def run_message_pipeline(
    conversation_id: str,
    question:        str,
    datasource_id:   str,
    schema_name:     str,
    tenant_id:       str,
    user_id:         str,
    user_name:       str | None = None,
    ip_address:      str | None = None,
    allowed_tables:  set[str] | None = None,
    clearance:       Clearance | None = None,
    glossary_term_ids: list[str] | None = None,
    allowed_datasources: set[str] | None = None,
) -> AsyncGenerator[tuple[str, dict], None]:
    """
    Async generator — drives the LangGraph pipeline and yields
    (event_name, data) tuples for the caller to emit over Socket.IO.

    allowed_datasources: from guards.get_allowed_datasources(session["user"])
    — feat:{datasource_name}:read client roles; None means unrestricted. Read
    by the `@schema-exploration` node only (see agent/state.py).

    Uses its own database session (not a request-scoped one) so it keeps
    running to completion — and still persists the assistant's message —
    even if the caller's socket connection drops mid-stream.

    user_name / ip_address: display name and best-effort client IP for the
    M7 activity trail (_record_turn_activity below) — resolved by the socket
    layer from `session["user"]` / the connect-time ASGI environ, since
    neither is otherwise available on a Socket.IO event. Both optional;
    log_activity() already tolerates either being None.

    allowed_tables: from guards.get_allowed_tables(session["user"]) — table:{name}:read
    client roles. None means unrestricted (admin bypass).

    glossary_term_ids: IDs of glossary terms the user attached via the
    composer's "@" picker (M8 — Tools Glossary). Their definitions are
    injected into the SQL-generation prompt (see
    app/modules/nl_query/agent/nodes/sql_generator.py) and, on a successful
    run, their last_applied_at is updated — see the "Applied in chat" badge
    on /glossary.

    Cancellation: socket_handlers.py's cancel_message handler cancels the
    asyncio.Task this generator runs inside of. That raises
    asyncio.CancelledError at whatever point this generator is currently
    awaiting — including mid-Ollama-call inside the LangGraph pipeline,
    since cancelling the task aborts the underlying HTTP connection langchain
    holds open, which is what actually stops Ollama generating server-side.
    Caught below (separately from the generic Exception handler, since
    CancelledError is a BaseException in Python 3.8+ and would NOT be caught
    by "except Exception") so a partial turn is persisted with a clear
    "Cancelled by user" marker instead of silently vanishing, then re-raised
    — required so asyncio actually sees the task as cancelled.
    """
    async with AsyncSessionLocal() as db:
        # Populated as the pipeline progresses. Declared here (not just
        # inside the try block) so the CancelledError handler below has safe
        # defaults even if cancellation lands before they're ever assigned.
        conv_uuid: uuid.UUID | None = None
        user_msg: ChatMessage | None = None
        history: NLQueryHistory | None = None
        query_id = ""
        final: dict[str, Any] = {}
        streamed_narrative_parts: list[str] = []
        # Langfuse trace for this turn (app/core/langfuse_tracing.py). The
        # no-op handle until the graph is about to run, so every exit path
        # below can call finish() unconditionally.
        lf_turn = langfuse_tracing.NOOP
        datasource_name: str | None = None

        # M7 Story 116899 — end-to-end wall clock for this turn. Deliberately
        # NOT exec_ms: that measures only the SQL round trip, which on a
        # typical turn is a small fraction of the total (the LLM nodes
        # dominate), so it would almost never cross a "long-running" threshold
        # that the user actually experienced. monotonic() because this is a
        # duration, not a timestamp — immune to wall-clock adjustments.
        started_at = time.monotonic()

        try:
            conv_uuid = uuid.UUID(conversation_id)

            # ── 0. One run per conversation, across every backend ──────────────
            # First, so a refused question writes nothing: no user row, no
            # history row, nothing to interleave with the run already in flight.
            if not await _try_claim_conversation_turn(db, conv_uuid):
                logger.warning(
                    "Chat turn refused: conversation %s has a run in flight on "
                    "another backend process", conversation_id,
                )
                yield ("error", {"message": TURN_IN_FLIGHT_MESSAGE})
                return

            # ── 0a. The datasource must still exist ────────────────────────────
            # A conversation outlives its datasource (chat_conversations has no
            # FK on datasource_id), but migration 0010 put a real FK on
            # nl_query_history.datasource_id. Without this check the dangling id
            # reaches the history flush below and raises a raw
            # ForeignKeyViolationError, whose handler rolls the transaction back
            # — discarding the user's own message row along with it. Checked
            # here, the same generic pipeline error path reports it cleanly and
            # the turn is persisted like any other failure.
            from app.modules.datasources.service import get_datasource_name
            datasource_name = await get_datasource_name(datasource_id, tenant_id, db)
            if datasource_name is None:
                raise ValueError(f"Data source '{datasource_id}' not found.")

            # ── 0. Load prior turns BEFORE inserting this turn's rows ──────────
            # Must happen first — once the new user message is inserted below,
            # it would otherwise show up in its own "history."
            # ONE read covers both windows (2026-10-29): the question_resolver
            # reads up to question_resolver_history_turns exchanges, while
            # every other stage keeps the last _MAX_HISTORY_TURNS — sliced from
            # the same chronological rows, so it is byte-identical to before.
            resolver_history = await _load_recent_history(
                conv_uuid, db, turns=max(_MAX_HISTORY_TURNS, settings.question_resolver_history_turns))
            history_messages = resolver_history[-(_MAX_HISTORY_TURNS * 2):]

            # ── 1. Persist the user's message ─────────────────────────────────
            user_msg = ChatMessage(
                conversation_id=conv_uuid,
                role="user",
                content=question,
            )
            db.add(user_msg)
            await db.flush()

            yield ("start", {"message_id": str(user_msg.id), "question": question})

            # ── 1b. Create NLQueryHistory row so feedback endpoint still works ─
            history = NLQueryHistory(
                datasource_id=uuid.UUID(datasource_id),
                tenant_id=tenant_id,
                user_id=user_id,
                schema_name=schema_name,
                question=question,
            )
            db.add(history)
            await db.flush()
            query_id = str(history.id)

            # ── 1c. Resolve any glossary terms attached via the "@" picker ──────
            # Fetched with the main `db` session (a plain SELECT — no risk to
            # the transaction the way the artifact writes below are), then
            # formatted into the same kind of prepended text block
            # few_shot_examples/known_mistakes already use in sql_generator.py.
            glossary_terms = await fetch_terms_for_prompt(
                glossary_term_ids or [], tenant_id, db,
            )
            glossary_context = format_glossary_context(glossary_terms)

            # ── 1d. C1 — result cache lookup ───────────────────────────────
            # Checked BEFORE the graph so a repeat question skips the entire
            # pipeline: measured, generation is 20-40s while the cacheable
            # sub-steps (embedding ~375ms, schema context ~150ms) are under 2%
            # of that. Only skipping the whole thing is worth a cache.
            #
            # The key includes the caller's allowed_tables — two users with
            # different RBAC scopes must never share an entry (a security
            # property, not an optimisation). See result_cache.make_key().
            cache     = get_result_cache()
            # Captured ONCE, here, and reused for the eventual write. If a
            # re-index bumps the version while this query runs, the result is
            # stored under the OLD key — which no later reader computes — rather
            # than resurrecting stale context past the invalidation.
            ctx_version = await get_context_version(str(datasource_id), db)
            from app.modules.nl_query.hierarchical_retrieval import (
                RetrievalOptions, effective_configuration_fingerprint,
            )
            # Capture one immutable retrieval configuration for the cache key
            # and graph state.  The tracing merge once removed this assignment
            # while leaving its later use in place, which made every uncached
            # chat turn fail with ``name 'retrieval_options' is not defined``.
            retrieval_options = RetrievalOptions.current()
            try:
                retrieval_fingerprint = await effective_configuration_fingerprint(
                    tenant_id, db, retrieval_options,
                )
            except Exception:
                # Unknown model/retrieval provenance must not reuse an answer
                # generated under an unverified configuration.
                retrieval_fingerprint = None
            cache_key = make_cache_key(
                # Clearance is part of the key for the same reason
                # allowed_tables is: without it, an uncleared user could be
                # served a cleared colleague's UNMASKED rows straight from the
                # cache, never reaching the executor that would have masked
                # them. See result_cache.make_key().
                question=question,
                datasource_id=str(datasource_id),
                schema_name=schema_name,
                allowed_tables=allowed_tables,
                clearance=clearance,
                context_version=ctx_version,
                retrieval_fingerprint=retrieval_fingerprint,
            )
            cached = cache.get(cache_key) if retrieval_fingerprint else None
            if cached is not None:
                # Replay the same event sequence a live turn emits, so the
                # frontend needs no special case — plus `cached`/`cache_age_s`
                # so the UI can SAY it is cached and offer a refresh. A user who
                # cannot tell a cached number from a live one cannot audit it.
                age = round(cached.age_seconds(), 1)
                logger.info("Result cache HIT (age %.1fs) for: %.60s", age, question)
                payload = dict(cached.payload)
                payload["cached"] = True
                payload["cache_age_seconds"] = age
                for name, data in _replay_cached_events(payload):
                    yield (name, data)
                return

            # ── 2. Run the LangGraph pipeline with per-node streaming ──────────
            graph       = get_graph()
            reasoning   = ReasoningTrace()   # U1 — per-turn step accumulator
            state       = _initial_state(
                datasource_id, schema_name, question, tenant_id, user_id,
                history=history_messages,
                allowed_tables=allowed_tables,
                clearance=clearance,
                glossary_context=glossary_context,
                conversation_id=str(conv_uuid),
                allowed_datasources=allowed_datasources,
                # Value grounding: lets table_selector_node apply the
                # structured `resolves_to` binding of any attached term.
                glossary_term_ids=list(glossary_term_ids or []),
            )
            run_config  = RunnableConfig(configurable={"db": db})
            state["resolver_messages"] = resolver_history
            # user_name / ip_address ride along for nodes that write their own
            # activity row (schema_exploration_node); every other node ignores them.
            state["retrieval_options"] = retrieval_options.state()
            run_config  = RunnableConfig(configurable={
                "db": db, "user_name": user_name, "ip_address": ip_address,
            })
            state["intent_diagnostic_id"] = query_id
            # One Langfuse trace per turn, grouped into the conversation's
            # session. "user-retry" marks the frontend's Retry button (it
            # resends the previous question verbatim as a new turn). A no-op
            # handle when tracing is off or this turn is not sampled.
            lf_turn = langfuse_tracing.start_turn(
                name="chat-turn", entry="chat", question=question,
                tenant_id=tenant_id, user_id=user_name or user_id,
                session_id=str(conv_uuid), datasource_id=datasource_id,
                datasource_name=datasource_name, schema_name=schema_name,
                user_retry=_is_user_retry(history_messages, question),
                diagnostic_id=query_id,
                extra={"user_sub": user_id, "conversation_id": str(conv_uuid),
                       "glossary_term_ids": list(glossary_term_ids or [])},
            )
            run_config = lf_turn.apply(run_config)
            # streamed_narrative_parts (declared above, outside the try
            # block) mirrors what the frontend accumulates from
            # narrative_chunk events — kept here too so a cancellation
            # mid-stream can persist the same partial text the user already
            # saw, instead of an empty content field (final["narrative"]
            # only gets populated when the generating node RETURNS, which a
            # cancellation preempts).

            async for stream_mode, chunk in graph.astream(
                state, config=run_config, stream_mode=["updates", "custom"]
            ):
                if stream_mode == "custom":
                    # Real-time LLM token emitted via get_stream_writer() inside
                    # result_analyzer_node / chat_node's conversational handler —
                    # forwarded immediately, not buffered until the node returns.
                    text = chunk.get("chunk", "")
                    if text:
                        streamed_narrative_parts.append(text)
                        yield ("narrative_chunk", {"chunk": text})
                    continue

                for node_name, node_out in chunk.items():
                    # LangGraph's "updates" stream yields None — not {} — for a
                    # node that returned an empty dict, i.e. one that ran and had
                    # nothing to add to state.
                    #
                    # MEASURED: deterministic_gate ends with `return {}` on its
                    # "nothing certain, let the classifier decide" path, which is
                    # every ordinary data question. `final.update(None)` raised
                    # "'NoneType' object is not iterable" and the turn died right
                    # after `start`, before a single stage ran. The REST path was
                    # unaffected because it uses ainvoke (final state) rather than
                    # streaming per-node updates, so nothing in the test suite or
                    # the /nl-query endpoints saw it — only the socket path users
                    # actually chat through.
                    #
                    # Normalised ONCE here rather than guarded at each use: the
                    # nine node_out.get(...) calls below would fail the same way,
                    # and any future node that legitimately has nothing to report
                    # would reintroduce this.
                    node_out = node_out or {}
                    final.update(node_out)

                    # U1 — reasoning trace. Emitted BEFORE the typed events
                    # below so the UI can show a step the moment a node
                    # finishes. Purely presentational: astream already yields
                    # every node visit (including repeat visits from a retry
                    # cycle), so this only formats what was already flowing and
                    # cannot influence the pipeline.
                    step = reasoning.observe(node_name, node_out)
                    if step:
                        yield ("step", step)

                    # Emit a typed event for each meaningful node output.
                    # The intent can now also be decided by the deterministic
                    # turn detector (export_detector) or revised by
                    # previous_result (e.g. to sql_query) — emit whenever a node
                    # actually sets one, so the client's stage label stays true.
                    # How the request was interpreted (2026-10-29): sent once
                    # the resolver has decided, so the client can show
                    # "Interpreted as …" under the question before the answer.
                    if node_name == "question_resolver" and "effective_question" in node_out:
                        yield ("interpretation", _interpretation_record(question, final))

                    if (
                        node_name in ("intent_classifier", "deterministic_gate",
                                      "export_detector", "previous_result")
                        and node_out.get("intent")
                    ):
                        yield ("intent", {
                            "intent": node_out.get("intent", ""),
                            "reason": node_out.get("intent_reason", ""),
                        })

                    # KEYED ON WHAT A NODE PRODUCED, NOT ON ITS NAME, and these
                    # are independent `if`s rather than one elif chain.
                    #
                    # MEASURED IN PRODUCTION (2026-10-09): "show me the
                    # distribution of active and resigned employees in pie chart"
                    # rendered the narrative and NOTHING else — no chart, no
                    # table — until the user reloaded the page, at which point
                    # both appeared.
                    #
                    # A chart re-render is answered entirely inside
                    # deterministic_gate: it returns rows, row_count,
                    # visualization AND narrative in ONE update, and goes
                    # straight to END, so neither sql_executor nor the
                    # visualization node ever runs. The old chain asked "which
                    # node is this?" and let one node match exactly ONE branch —
                    # so the gate matched the narrative arm and its rows and
                    # chart were silently dropped from the socket stream. They
                    # were persisted correctly, which is why a reload showed
                    # them: the REST path reads the stored message instead.
                    #
                    # previous_result had the same defect for the same reason,
                    # and so did a standalone export (the rows being exported
                    # never reached the client).
                    #
                    # Content keys cannot double-emit: LangGraph's updates stream
                    # yields only what a node RETURNED, not the whole state, so
                    # each of these fires exactly once per node that produced it.
                    if node_out.get("selected_tables") is not None:
                        yield ("tables", {"tables": node_out.get("selected_tables") or []})

                    if node_out.get("generated_sql"):
                        yield ("sql", {"sql": node_out["generated_sql"]})

                    # Candidate rows must not flash into the UI before the
                    # post-execution judge rejects them. Its accepted/final
                    # publication returns these same governed rows once.
                    published_result = _published_result(node_name, node_out)
                    if published_result is not None:
                        yield ("result", published_result)

                    if node_out.get("visualization"):
                        yield ("visualization", node_out["visualization"])

                    # Metadata-only schema answers have a structured payload
                    # in addition to the narrative shown by generic clients.
                    if node_out.get("schema_exploration"):
                        yield ("schema_exploration", node_out["schema_exploration"])

                    if node_out.get("narrative"):
                        # Chunks (if any) already streamed live via the "custom"
                        # mode above — this is the final, authoritative full text
                        # (also the only event for paths that don't stream, e.g.
                        # schema_exploration, or a standalone export-only
                        # follow-up's short "generating your export…"
                        # confirmation from export_detector_node).
                        yield ("narrative", {"narrative": node_out["narrative"]})

                    # Surface any per-node error immediately
                    err = node_out.get("error_message", "")
                    if err:
                        yield ("error", {"message": user_facing_error(err)})

            # ── 3. Persist the assistant's response ───────────────────────────
            rows_json = json.dumps(final.get("rows") or [], default=str)

            # Update audit history with execution results
            history.generated_sql    = final.get("generated_sql")
            history.executed_sql     = final.get("generated_sql")
            history.tables_selected  = final.get("selected_tables") or []
            history.row_count        = final.get("row_count")
            history.exec_ms          = final.get("exec_ms")
            history.error_message    = final.get("error_message")
            # Keep cancellations, timeouts and reviewer blocks out of the
            # learnable known-mistake set; None on a successful turn.
            history.error_kind       = turn_error_kind(final)
            # The SQL-generation model, for BOTH providers. This row was
            # created without it back at the start of the turn, and nothing
            # filled it in afterwards — so every chat-originated history row
            # had a NULL model_used while the REST path recorded one. Stays
            # None for a purely conversational turn, which never runs
            # sql_generator and therefore genuinely used no SQL model.
            # `or None` because _initial_state seeds this as "", and a
            # conversational turn never reaches sql_generator — an empty
            # string in the column would read as "we recorded a model" when
            # in truth no SQL model was used.
            history.model_used       = final.get("sql_model") or None

            assistant_msg = ChatMessage(
                conversation_id=conv_uuid,
                role="assistant",
                content=final.get("narrative", ""),
                narrative_summary=final.get("narrative_summary") or None,
                # JSONB goes through a plain json.dumps with no `default=`, so
                # ONE non-JSON value anywhere in the chart data fails this
                # flush and rolls back the whole turn (it is where the Oracle
                # BLOB crash surfaced). The executor now hands out only JSON
                # values; this round-trip is the backstop that turns anything
                # unexpected into text instead of a lost turn — the same
                # `default=str` the `rows` column above has always had.
                visualization=_json_safe(final.get("visualization")),
                # @schema-exploration turns only; NULL for everything else.
                schema_exploration=_json_safe(final.get("schema_exploration")),
                intent=final.get("intent"),
                # Persisted so later turns know each turn's route and where a
                # topic started (intent/context_policy.segment_current_topic).
                route=final.get("route") or legacy_intent_to_route(final.get("intent")),
                relation=final.get("relation") or None,
                # WHY this route/relation — see _intent_provenance().
                **_intent_provenance(final),
                # WHAT request was answered (alembic 0029) — "Interpreted as …".
                interpretation=_interpretation_record(question, final),
                sql=final.get("generated_sql"),
                columns=final.get("columns") or [],
                rows=rows_json,
                row_count=final.get("row_count"),
                exec_ms=final.get("exec_ms"),
                tables_used=final.get("selected_tables") or [],
                query_id=uuid.UUID(query_id),
                # Same readable form the live `error` event carried, so a
                # reload shows what the user saw (raw text stays in history).
                error_message=(
                    user_facing_error(final["error_message"])
                    if final.get("error_message") else None
                ),
            )
            db.add(assistant_msg)

            # Auto-title the conversation from the first question
            conv = await db.get(Conversation, conv_uuid)
            if conv and conv.title == "New conversation":
                conv.title = question[:80]

            await db.flush()
            await db.commit()

            # ── Archive any PDF/Excel exports the agent's tool loop produced ──
            #
            # M6 (Feature 107130). export_tool_node returns generated document
            # bytes under `export_artifacts_pending` (see
            # app/modules/nl_query/agent/nodes/export_tool_node.py). Until this
            # block existed, NOTHING read that key: the ReAct sub-agent ran, the
            # tool built a real PDF or .xlsx, and the bytes were discarded when
            # the graph state went out of scope. `save_report_artifact()` had
            # zero callers and the `export_ready` socket event the frontend has
            # always listened for (web/app/insight/page.tsx) was never emitted,
            # so the in-chat download buttons could never appear.
            #
            # Runs AFTER the turn's own commit, in an isolated session, for the
            # same reason the glossary write below does: an artifact failure
            # (MinIO down, a missing GRANT on chat_artifacts) must degrade to
            # "no download button" rather than failing a chat answer that has
            # already been computed and persisted successfully.
            export_pending = final.get("export_artifacts_pending") or []
            if export_pending and not final.get("error_message"):
                saved_exports: list[dict] = []
                try:
                    async with AsyncSessionLocal() as artifact_db:
                        for item in export_pending:
                            saved_exports.append(
                                await save_report_artifact(
                                    tenant_id=tenant_id,
                                    user_id=user_id,
                                    conversation_id=conversation_id,
                                    message_id=str(assistant_msg.id),
                                    artifact_type=item["artifact_type"],
                                    title=item["title"],
                                    filename=item["filename"],
                                    data=item["data"],
                                    mime_type=item["mime_type"],
                                    ext=item["ext"],
                                    db=artifact_db,
                                )
                            )
                        await artifact_db.commit()
                except Exception:
                    logger.exception(
                        "Failed to archive %d export artifact(s) for message %s "
                        "(non-fatal). If you see 'permission denied for table "
                        "chat_artifacts', run: GRANT ALL PRIVILEGES ON TABLE "
                        "chat_artifacts TO <your_db_user>; as a PostgreSQL superuser.",
                        len(export_pending), assistant_msg.id,
                    )
                    saved_exports = []

                if saved_exports:
                    # Fires BEFORE `done`, which is the order the frontend
                    # expects — it folds the artifact list into the in-flight
                    # turn, then `done` resolves that turn into a message.
                    yield ("export_ready", {"artifacts": saved_exports})

            # Best-effort: mark any attached glossary terms as "applied in
            # chat" (M8). Same isolated-session rationale as the artifact
            # archiving block above — a glossary write failure (e.g. a
            # missing GRANT on glossary_terms, the same class of issue that
            # bit chat_artifacts) must never surface as a chat pipeline error.
            if not final.get("error_message") and glossary_term_ids:
                try:
                    async with AsyncSessionLocal() as glossary_db:
                        await mark_applied(glossary_term_ids, tenant_id, glossary_db)
                        await glossary_db.commit()
                except Exception:
                    logger.exception(
                        "Failed to mark glossary terms as applied for message %s "
                        "(non-fatal). If you see 'permission denied for table "
                        "glossary_terms', run: GRANT ALL PRIVILEGES ON TABLE "
                        "glossary_terms TO <your_db_user>; as a PostgreSQL superuser.",
                        assistant_msg.id,
                    )

            # ── M7 — activity trail + long-running notification ────────────────
            # Both best-effort, both after the turn's own commit, same isolated
            # -session rationale as the two blocks above.
            #
            # The activity row is written HERE rather than only in
            # nl_query/router.py because the chat path never calls
            # run_query() — it builds its own NLQueryHistory above — so a hook
            # on the REST endpoint alone would miss every chat question, which
            # is the overwhelming majority of real traffic.
            elapsed = time.monotonic() - started_at
            # A schema-exploration turn writes its own, richer activity row
            # (source=schema_exploration, the tables returned) from inside the
            # service, so the generic query row would be a duplicate. Keyed on
            # the answer, not the token flag: a classifier-routed turn has no
            # token, and this flag would write that row twice.
            if not final.get("schema_exploration"):
                await _record_turn_activity(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    user_name=user_name,
                    ip_address=ip_address,
                    datasource_id=datasource_id,
                    schema_name=schema_name,
                    final=final,
                    elapsed=elapsed,
                )
            await _notify_if_long_running(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
                message_id=str(assistant_msg.id),
                question=question,
                elapsed=elapsed,
                error=final.get("error_message") or None,
            )

            lf_turn.finish(output=langfuse_tracing.turn_summary(final),
                           level="WARNING" if final.get("error_message") else None)

            # query_id is the NLQueryHistory ID — frontend uses it for feedback
            yield ("done", {"message_id": str(assistant_msg.id), "query_id": query_id})

        except asyncio.CancelledError as cancel:
            logger.info("Chat pipeline cancelled by user for conversation %s", conversation_id)
            lf_turn.finish(output=langfuse_tracing.turn_summary(final), error=cancel,
                           level="WARNING")
            message_id = ""
            try:
                # user_msg is None only if cancellation landed before the
                # user's own message was even flushed — nothing to persist.
                if user_msg is not None:
                    if history is not None:
                        history.error_message = CANCELLED_BY_USER_MESSAGE
                        history.error_kind = ERROR_KIND_CANCELLED
                    cancelled_msg = ChatMessage(
                        conversation_id=conv_uuid,
                        role="assistant",
                        content=final.get("narrative") or "".join(streamed_narrative_parts),
                        intent=final.get("intent"),
                        route=final.get("route") or legacy_intent_to_route(final.get("intent")),
                        relation=final.get("relation") or None,
                        **_intent_provenance(final),
                        interpretation=_interpretation_record(question, final),
                        sql=final.get("generated_sql"),
                        columns=final.get("columns") or [],
                        rows=json.dumps(final.get("rows") or [], default=str),
                        row_count=final.get("row_count"),
                        exec_ms=final.get("exec_ms"),
                        tables_used=final.get("selected_tables") or [],
                        query_id=uuid.UUID(query_id) if query_id else None,
                        error_message=CANCELLED_BY_USER_MESSAGE,
                    )
                    db.add(cancelled_msg)
                    await db.flush()
                    await db.commit()
                    message_id = str(cancelled_msg.id)
            except Exception:
                logger.exception(
                    "Failed to persist cancelled turn for conversation %s", conversation_id,
                )
                try:
                    await db.rollback()
                except Exception:
                    pass
            yield ("cancelled", {"message_id": message_id, "query_id": query_id})
            # Re-raise — swallowing this would stop the task from actually
            # being reported as cancelled to asyncio (task.cancelled() would
            # be wrong, and the caller's await would never see the
            # cancellation complete).
            raise

        except Exception as exc:
            logger.error("Chat pipeline error for conversation %s: %s", conversation_id, exc)
            # What the USER sees — the live event, the persisted error reply and
            # the long-running notification all carry this one readable
            # sentence. The raw exception text stays in the log line above.
            user_error = user_facing_error(exc)
            # No error_kind ("provider_error") is written on this path: the
            # rollback below discards this turn's nl_query_history row, and by
            # decision no new failure-path rows are added to record it.
            lf_turn.finish(output=langfuse_tracing.turn_summary(final), error=exc)
            try:
                await db.rollback()
            except Exception:
                pass

            # The rollback above discards EVERYTHING this turn wrote —
            # including the user's own question, which was flushed at step 1
            # in the same transaction. So a turn that failed late (measured: an
            # Oracle BLOB reaching the JSONB `visualization` column at the
            # final flush) simply vanished on reload: no question, no error,
            # while the live UI had shown both. Re-record the question and an
            # error reply in a fresh transaction, so the conversation reads the
            # same after a reload as it did live. Best effort — see the helper.
            failed_message_id = await _persist_failed_turn(
                db,
                conv_uuid=conv_uuid,
                question=question,
                error=user_error,
            )

            # M7 Story 116899 — a turn that ran long and then FAILED is exactly
            # the case the notification exists for: the user very likely
            # navigated away. Safe to call here even though `db` was just
            # rolled back — these helpers open their own sessions.
            await _notify_if_long_running(
                tenant_id=tenant_id,
                user_id=user_id,
                conversation_id=conversation_id,
                message_id=failed_message_id,
                question=question,
                elapsed=time.monotonic() - started_at,
                error=user_error,
            )

            # message_id is additive: existing clients read only `message`.
            yield ("error", {"message": user_error, "message_id": failed_message_id or ""})
