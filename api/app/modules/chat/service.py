from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, AsyncGenerator

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models.chat import ChatMessage, Conversation
from app.db.models.nl_query import NLQueryHistory
from app.db.session import AsyncSessionLocal
from app.modules.artifacts.service import save_report_artifact
from app.modules.glossary.service import fetch_terms_for_prompt, format_glossary_context, mark_applied
from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.service import _initial_state

logger = logging.getLogger(__name__)

# How many prior exchanges (user + assistant pairs) to load for conversation-
# aware SQL generation/intent classification — see agent/state.py's `messages`
# field and context_builder.format_conversation_history(). Bounded to keep the
# LLM prompt from growing unbounded as a conversation gets long.
_MAX_HISTORY_TURNS = 3


async def _load_recent_history(conv_uuid: uuid.UUID, db: AsyncSession) -> list[BaseMessage]:
    """
    Fetch the last _MAX_HISTORY_TURNS already-completed turns of this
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
        .order_by(desc(ChatMessage.created_at))
        .limit(_MAX_HISTORY_TURNS * 2)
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
            history.append(HumanMessage(content=row.content))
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
            history.append(AIMessage(
                content=row.narrative_summary or row.content,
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
        .limit(min(limit, 100))
    )
    return list(result.scalars().all())


async def get_conversation_with_messages(
    conversation_id: str,
    tenant_id:       str,
    db:              AsyncSession,
) -> Conversation | None:
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(
            Conversation.id        == uuid.UUID(conversation_id),
            Conversation.tenant_id == tenant_id,
        )
    )
    return result.scalar_one_or_none()


async def get_conversation_tail(
    conversation_id: str,
    tenant_id:       str,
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
    conv = await db.get(Conversation, uuid.UUID(conversation_id))
    if not conv or conv.tenant_id != tenant_id:
        return None

    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conv.id)
        .order_by(desc(ChatMessage.created_at))
        .limit(limit)
    )
    recent = list(reversed(result.scalars().all()))  # chronological order
    return conv, recent


async def delete_conversation(
    conversation_id: str,
    tenant_id:       str,
    db:              AsyncSession,
) -> bool:
    conv = await db.get(Conversation, uuid.UUID(conversation_id))
    if not conv or conv.tenant_id != tenant_id:
        return False
    await db.delete(conv)
    return True


# ── Message pipeline ──────────────────────────────────────────────────────────

async def run_message_pipeline(
    conversation_id: str,
    question:        str,
    datasource_id:   str,
    schema_name:     str,
    tenant_id:       str,
    user_id:         str,
    allowed_tables:  set[str] | None = None,
    glossary_term_ids: list[str] | None = None,
) -> AsyncGenerator[tuple[str, dict], None]:
    """
    Async generator — drives the LangGraph pipeline and yields
    (event_name, data) tuples for the caller to emit over Socket.IO.

    Uses its own database session (not a request-scoped one) so it keeps
    running to completion — and still persists the assistant's message —
    even if the caller's socket connection drops mid-stream.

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

        try:
            conv_uuid = uuid.UUID(conversation_id)

            # ── 0. Load prior turns BEFORE inserting this turn's rows ──────────
            # Must happen first — once the new user message is inserted below,
            # it would otherwise show up in its own "history."
            history_messages = await _load_recent_history(conv_uuid, db)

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

            # ── 2. Run the LangGraph pipeline with per-node streaming ──────────
            graph       = get_graph()
            state       = _initial_state(
                datasource_id, schema_name, question, tenant_id, user_id,
                history=history_messages,
                allowed_tables=allowed_tables,
                glossary_context=glossary_context,
                conversation_id=str(conv_uuid),
            )
            run_config  = RunnableConfig(configurable={"db": db})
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
                    final.update(node_out)

                    # Emit a typed event for each meaningful node output
                    if node_name == "intent_classifier":
                        yield ("intent", {
                            "intent": node_out.get("intent", ""),
                            "reason": node_out.get("intent_reason", ""),
                        })

                    elif node_name == "table_selector":
                        tables = node_out.get("selected_tables") or []
                        yield ("tables", {"tables": tables})

                    elif node_name == "sql_generator":
                        sql = node_out.get("generated_sql", "")
                        if sql:
                            # join_paths is the KG subgraph actually resolved
                            # for this turn (Apache AGE, or the flat-SQL
                            # fallback if AGE had no path) -- forwarded live
                            # so the frontend's "View knowledge graph"
                            # affordance can highlight it immediately,
                            # without waiting for the turn to finish.
                            yield ("sql", {"sql": sql, "join_paths": node_out.get("join_paths") or []})

                    elif node_name == "sql_executor":
                        yield ("result", {
                            "columns":   node_out.get("columns")   or [],
                            "rows":      node_out.get("rows")      or [],
                            "row_count": node_out.get("row_count", 0),
                            "exec_ms":   node_out.get("exec_ms",   0),
                        })

                    elif node_name == "visualization":
                        viz = node_out.get("visualization")
                        if viz:
                            yield ("visualization", viz)

                    elif node_name in ("result_analyzer", "chat_node", "export_detector"):
                        narrative = node_out.get("narrative", "")
                        if narrative:
                            # Chunks (if any) already streamed live via the
                            # "custom" mode above — this is the final,
                            # authoritative full text (also the only event for
                            # paths that don't stream, e.g. schema_exploration,
                            # or a standalone export-only follow-up's short
                            # "generating your export…" confirmation from
                            # export_detector_node).
                            yield ("narrative", {"narrative": narrative})

                    # Surface any per-node error immediately
                    err = node_out.get("error_message", "")
                    if err:
                        yield ("error", {"message": err})

            # ── 3. Persist the assistant's response ───────────────────────────
            rows_json = json.dumps(final.get("rows") or [], default=str)

            # Update audit history with execution results
            history.generated_sql    = final.get("generated_sql")
            history.executed_sql     = final.get("generated_sql")
            history.tables_selected  = final.get("selected_tables") or []
            history.join_paths       = final.get("join_paths") or []
            history.row_count        = final.get("row_count")
            history.exec_ms          = final.get("exec_ms")
            history.error_message    = final.get("error_message")

            assistant_msg = ChatMessage(
                conversation_id=conv_uuid,
                role="assistant",
                content=final.get("narrative", ""),
                narrative_summary=final.get("narrative_summary") or None,
                visualization=final.get("visualization"),
                intent=final.get("intent"),
                sql=final.get("generated_sql"),
                columns=final.get("columns") or [],
                rows=rows_json,
                row_count=final.get("row_count"),
                exec_ms=final.get("exec_ms"),
                tables_used=final.get("selected_tables") or [],
                join_paths=final.get("join_paths") or [],
                query_id=uuid.UUID(query_id),
                error_message=final.get("error_message"),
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

            # query_id is the NLQueryHistory ID — frontend uses it for feedback
            yield ("done", {"message_id": str(assistant_msg.id), "query_id": query_id})

        except asyncio.CancelledError:
            logger.info("Chat pipeline cancelled by user for conversation %s", conversation_id)
            message_id = ""
            try:
                # user_msg is None only if cancellation landed before the
                # user's own message was even flushed — nothing to persist.
                if user_msg is not None:
                    if history is not None:
                        history.error_message = "Cancelled by user"
                    cancelled_msg = ChatMessage(
                        conversation_id=conv_uuid,
                        role="assistant",
                        content=final.get("narrative") or "".join(streamed_narrative_parts),
                        intent=final.get("intent"),
                        sql=final.get("generated_sql"),
                        columns=final.get("columns") or [],
                        rows=json.dumps(final.get("rows") or [], default=str),
                        row_count=final.get("row_count"),
                        exec_ms=final.get("exec_ms"),
                        tables_used=final.get("selected_tables") or [],
                        query_id=uuid.UUID(query_id) if query_id else None,
                        error_message="Cancelled by user",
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
            try:
                await db.rollback()
            except Exception:
                pass
            yield ("error", {"message": str(exc)})

