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

import logging
import re
import uuid
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_chat
from app.modules.nl_query.agent.state import NLQueryState

logger = logging.getLogger(__name__)

_PLATFORM_SYSTEM_PROMPT = (
    "You are InsightX Assistant, an AI helper for a business intelligence platform. "
    "You help users query their enterprise databases using natural language. "
    "You can answer questions about your capabilities but cannot answer general "
    "knowledge questions unrelated to the platform. "
    "Keep answers concise (3-5 sentences max). "
    "You may use markdown formatting for emphasis (**bold**)."
)

_AMBIGUOUS_RESPONSE = (
    "Your question is a bit unclear for me to generate a database query. "
    "Could you rephrase it as a specific data question? For example:\n"
    "  • \"Show total loan disbursements by branch for this quarter\"\n"
    "  • \"List all accounts opened in the last 30 days\"\n"
    "  • \"Compare this month's deposits vs last month\"\n"
    "The more specific your question, the better I can query your data."
)

# Matches a bare greeting only ("hello", "hi", "good morning") — deliberately
# narrower than intent_classifier's own "conversational" heuristic (which also
# matches "thanks" and "what can you do"), since those deserve a different
# reply than a first-contact welcome message.
_GREETING_RE = re.compile(
    r'^\s*(hello|hi|hey|good\s*(morning|afternoon|evening))[!.]?\s*$',
    re.IGNORECASE,
)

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

    if intent == "ambiguous":
        return {"narrative": _AMBIGUOUS_RESPONSE}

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
    """
    datasource_id = state["datasource_id"]
    schema_name   = state["schema_name"]
    tenant_id     = state["tenant_id"]
    ds_uuid       = str(uuid.UUID(datasource_id))

    # Fetch annotated tables
    result = await db.execute(
        text("""
            SELECT table_name, description
            FROM table_annotations
            WHERE datasource_id = :ds_id
              AND tenant_id     = :tid
              AND schema_name   = :schema
            ORDER BY table_name
        """),
        {"ds_id": ds_uuid, "tid": tenant_id, "schema": schema_name},
    )
    tables = result.mappings().all()

    if not tables:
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

        parts: list[str] = []
        async for chunk in llm.astream(messages):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                parts.append(text)
                writer({"chunk": text})
        return "".join(parts).strip()
    except Exception as exc:
        logger.warning("Conversational LLM failed: %s", exc)
        return (
            "I'm InsightX Assistant. I can help you query your enterprise databases "
            "using natural language. Try asking a data question like: "
            "\"Show me the top 10 customers by balance\"."
        )
