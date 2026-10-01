"""
agent/nodes/chat_node.py
─────────────────────────
Handles non-SQL intents: schema_exploration, conversational, ambiguous.

Intent-specific behaviour
──────────────────────────
  schema_exploration — queries table_annotations and column_annotations to
                       give the user a real answer about what data is available.
                       No LLM hallucination about schema — facts come from the DB.

  conversational     — LangChain ChatOllama answers general questions about the
                       platform's capabilities without touching the database.

  ambiguous          — Asks the user to rephrase with a helpful example of the
                       kinds of questions the system can answer.

The narrative field is used to carry the response back to the caller (same
field that SQL results use), keeping the API response shape uniform.
"""

from __future__ import annotations

import re
import logging
import uuid
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_chat
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.intent.clarification import clarification_text
# Matches a bare greeting only ("hello", "hi", "good morning") — deliberately
# narrower than "conversational" in general (which also covers "thanks" and
# "what can you do"), since those deserve a different reply than a
# first-contact welcome message. Shared with the deterministic turn detector.
from app.modules.nl_query.intent.deterministic import GREETING_RE as _GREETING_RE

logger = logging.getLogger(__name__)

_PLATFORM_SYSTEM_PROMPT = (
    "You are InsightX Assistant, an AI helper for a business intelligence platform. "
    "You help users query their enterprise databases using natural language. "
    "You can answer questions about your capabilities but cannot answer general "
    "knowledge questions unrelated to the platform. "
    "Keep answers concise (3-5 sentences max). "
    "You may use markdown formatting for emphasis (**bold**).\n"
    # Measured: asked "show me attendance", this path replied "I'm querying the
    # database for attendance data. Here are the results:" followed by a
    # markdown table of invented employees — 101 John Smith, 102 Jane Doe,
    # dates and statuses. No query had run. Fabricated data presented as a
    # result is the worst thing this product can do, so it is forbidden here
    # in the prompt AND stripped deterministically afterwards (see
    # looks_fabricated).
    "YOU HAVE RUN NO QUERY AND HAVE NO DATA IN FRONT OF YOU. Never write a "
    "table of results, never invent employees, customers, IDs, dates, amounts "
    "or counts, and never say you are querying or have queried anything. If "
    "the user is asking for data, say what you need in order to run it — which "
    "period, which person, which grouping — and nothing else."
)

# A conversational reply that contains a result TABLE, or announces results it
# cannot have, is fabricated by construction: this path never runs a query.
_MARKDOWN_TABLE_RE = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?[\s:-]*-{3,}[\s:|-]*\|", re.MULTILINE)
_CLAIMS_RESULTS_RE = re.compile(
    r"\b(here (?:are|is) the results?|querying the database|i (?:have |just )?(?:ran|run|executed) "
    r"(?:the |a )?quer(?:y|ies|ied)|the (?:query )?results? (?:are|show)|"
    r"based on the data (?:above|below))\b",
    re.IGNORECASE,
)

_NO_DATA_REPLY = (
    "I can't show you data in this reply — I haven't run a query yet. Tell me "
    "what to fetch and I'll run it: which measure, for which period, and how "
    "you want it broken down."
)


def looks_fabricated(reply: str) -> bool:
    """
    True when a conversational reply presents data it cannot have.

    Two signals, either alone sufficient: a markdown TABLE (a result grid is
    never appropriate from a path that queried nothing), or a claim to have
    queried/returned results.
    """
    text = reply or ""
    if len(_MARKDOWN_TABLE_RE.findall(text)) >= 2 or _TABLE_SEPARATOR_RE.search(text):
        return True
    return bool(_CLAIMS_RESULTS_RE.search(text))

# Hardcoded rather than LLM-generated — a first impression should look the
# same every time, not vary with whatever the local model feels like
# formatting today.
_GREETING_RESPONSE = (
    "Hello! I'm InsightX Assistant — here to help you explore and query your "
    "enterprise data in plain English, no SQL required.\n\n"
    "Here's what I can help with:\n"
    "  • Data queries — \"How many accounts were opened today?\"\n"
    "  • Trends & comparisons — \"Compare this month's deposits vs last month\"\n"
    "  • Verification & risk — \"How many face verifications were done this month?\"\n"
    "  • Schema exploration — \"What tables do we have?\"\n\n"
    "Just ask a question about your data to get started."
)


async def chat_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — handles schema_exploration, conversational, and ambiguous intents.
    Returns the response in state["narrative"] for a uniform API shape.
    """
    intent    = state.get("intent", "conversational")
    question  = state.get("question", "")
    history   = state.get("messages") or []
    tenant_id = state["tenant_id"]

    if state.get("route") == "clarification_required":
        # A specific question the classifier wrote when it passes a sanity
        # check, otherwise the fixed template for WHY clarification is needed.
        return {
            "narrative": clarification_text(
                state.get("clarification_question"), state.get("clarification_reason"),
            ),
            "narrative_summary": "Asked the user to clarify the request.",
        }

    if intent == "ambiguous":
        # Legacy classifier path — unchanged text.
        return {"narrative": clarification_text(None, "ambiguous")}

    if intent == "schema_exploration":
        db: AsyncSession = config["configurable"]["db"]
        narrative = await _handle_schema_exploration(state, db)
        return {"narrative": narrative}

    # conversational — a bare greeting gets the polished canned welcome;
    # everything else (thanks, "what can you do" phrased differently, etc.)
    # still goes through the LLM.
    if _GREETING_RE.match(question):
        return {"narrative": _GREETING_RESPONSE}

    db_session: AsyncSession = config["configurable"]["db"]
    glossary_context = state.get("glossary_context", "")
    return {"narrative": await _handle_conversational(
        question, history, glossary_context,
        tenant_id=tenant_id, db=db_session,
    )}


# ── Intent handlers ───────────────────────────────────────────────────────────

async def _handle_schema_exploration(
    state: NLQueryState,
    db:    AsyncSession,
) -> str:
    """
    Query the metadata DB for real schema information.
    Returns a formatted summary — no LLM hallucination.

    SECURITY — this answer is filtered exactly the way the SQL pipeline is.
    It used to list EVERY annotated table with its description, ignoring the
    caller's table:{name}:read grants: a user restricted to five tables could
    type "what tables do we have?" and read the names and descriptions of all of
    them, even though table_selector and syntax_validator would refuse to query
    any. Classification must never widen access (intent plan §15), and this was
    the one route where it did. Stale (soft-deleted) tables are excluded too,
    matching what retrieval indexes.
    """
    datasource_id = state["datasource_id"]
    schema_name   = state["schema_name"]
    tenant_id     = state["tenant_id"]
    ds_uuid       = str(uuid.UUID(datasource_id))
    allowed       = state.get("allowed_tables")    # None = unrestricted (admin)

    base_params: dict[str, Any] = {"ds_id": ds_uuid, "tid": tenant_id, "schema": schema_name}
    query = """
        SELECT table_name, description
        FROM table_annotations
        WHERE datasource_id = :ds_id
          AND tenant_id     = :tid
          AND schema_name   = :schema
          AND (is_stale = false OR is_stale IS NULL)
    """
    params = dict(base_params)
    if allowed is not None:
        # Same exact-name comparison table_selector_node uses.
        query += " AND table_name = ANY(:allowed)"
        params["allowed"] = list(allowed)
    query += " ORDER BY table_name"

    result = await db.execute(text(query), params)
    tables = result.mappings().all()

    if not tables:
        if allowed is not None:
            # Distinguish "nothing annotated" from "nothing you may see" — they
            # have different fixes. Same wording table_selector already uses,
            # and it confirms nothing a restricted user could not already learn.
            any_annotated = await db.execute(
                text("""
                    SELECT 1 FROM table_annotations
                    WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
                      AND (is_stale = false OR is_stale IS NULL)
                    LIMIT 1
                """),
                base_params,
            )
            if any_annotated.first() is not None:
                return (
                    "You don't have permission to view any tables in this schema. "
                    "Contact your administrator to request access."
                )
        return (
            f"No annotated tables found for schema '{schema_name}'. "
            "Please use the Data Dictionary to add table and column descriptions first."
        )

    # Build a clean, readable response with markdown formatting
    lines = [f"Schema **{schema_name}** contains **{len(tables)} annotated tables**:\n"]
    
    for tbl in tables:
        table_name = tbl['table_name']
        # `or ""`, not a .get() default: `description` is nullable and the row
        # normally EXISTS with a NULL value, so the default never fires and
        # .strip() hits None. The deviation detector creates exactly this shape
        # — stub TableAnnotation rows with description=None — for every table a
        # reconcile finds, so any schema that has been reconciled would crash
        # this node and, via the handler in chat/service.py, roll back the
        # transaction holding the user's own question.
        desc = (tbl.get("description") or "").strip()
        
        # Add the table name with bullet point
        lines.append(f"**• {table_name}**")
        
        # If there's a description, add it on the next line indented
        if desc:
            # Truncate very long descriptions (> 200 chars) for list view
            if len(desc) > 200:
                desc = desc[:197] + "..."
            lines.append(f"  {desc}")
        
        # Add a blank line between tables for readability
        lines.append("")

    # Remove the last extra blank line
    if lines and lines[-1] == "":
        lines.pop()

    lines.append(
        f"\n\n**Tip:** You can ask questions like: "
        f"\"Show all {tables[0]['table_name']} records from last month\" "
        "or \"Total count by status\"."
    )
    
    return "\n".join(lines)


async def _handle_conversational(
    question: str,
    history: list[BaseMessage],
    glossary_context: str = "",
    *,
    tenant_id: str,
    db: AsyncSession,
) -> str:
    """Use the tenant's chosen narrative model to answer general platform questions.

    `history` carries prior turns of the SAME conversation so a follow-up
    like "now tell me my name" resolves against what the user said earlier,
    instead of every turn being answered in isolation.

    `glossary_context` (M8) is the same block sql_generator.py injects for
    SQL-intent questions — added here too so a term the user explicitly
    attached via the "@" picker is still honoured even when the question
    gets classified as conversational rather than a data query.
    """
    writer = get_stream_writer()
    try:
        llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.4,
            num_predict=256,
        )
        messages: list[BaseMessage] = [SystemMessage(content=_PLATFORM_SYSTEM_PROMPT)]
        if glossary_context:
            messages.append(SystemMessage(content=glossary_context))
        messages.extend(history)
        messages.append(HumanMessage(content=question))

        # BUFFERED, not streamed token-by-token like the narrative: the reply
        # has to be checked for fabricated data BEFORE the user sees any of
        # it, and a streamed table cannot be taken back. These replies are
        # capped at 256 tokens, so the cost is a short wait, not a long one.
        parts: list[str] = []
        async for chunk in llm.astream(messages):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                parts.append(text)

        reply = "".join(parts).strip()
        if looks_fabricated(reply):
            logger.warning(
                "Conversational reply presented data it cannot have — replaced. "
                "question=%.80s", question,
            )
            reply = _NO_DATA_REPLY
        writer({"chunk": reply})
        return reply
    except Exception as exc:
        logger.warning("Conversational LLM failed: %s", exc)
        return (
            "I'm InsightX Assistant. I can help you query your enterprise databases "
            "using natural language. Try asking a data question like: "
            "\"Show me the top 10 customers by balance\"."
        )
