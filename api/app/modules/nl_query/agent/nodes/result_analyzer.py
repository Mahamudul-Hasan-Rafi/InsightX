"""
agent/nodes/result_analyzer.py
───────────────────────────────
Generates a plain-English narrative summarising the query result.

Uses LangChain ChatOllama (llama3.1:8b by default — good instruction
following, runs on consumer hardware).

The narrative is non-critical: if LLM generation fails, a safe fallback
message is returned so the user still gets the raw result data.

Prompt strategy
───────────────
- Role: domain-aware financial data analyst
- Shows first 5 rows as a sample (avoids huge context for large result sets)
- Intent-aware: adjusts focus based on the classified intent
  (aggregation → highlight totals; trend → highlight change over time; etc.)
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_chat
from app.modules.nl_query.agent.state import NLQueryState

logger = logging.getLogger(__name__)

_INTENT_FOCUS: dict[str, str] = {
    "aggregation":       "Highlight the key totals, counts, or averages. Note the top/bottom values.",
    "trend_analysis":    "Describe the trend direction and magnitude. Note any significant change points.",
    "comparison":        "Compare the groups directly. State which is higher/lower and by how much.",
    "anomaly_detection": "Flag any values that stand out as unusual. Quantify how far they deviate.",
    "data_retrieval":    "Summarise what was returned. Note the record count and any notable patterns.",
}

# Plain prose, no JSON envelope — this is streamed to the user token-by-token
# (see get_stream_writer() below), so the raw model output must already be
# exactly what the user should see. Mixing in a JSON wrapper would mean
# streaming literal `{"narrative": "` syntax into the chat bubble.
_NARRATIVE_SYSTEM_PROMPT = (
    "You are a concise financial data analyst. Write 2-4 sentences "
    "summarising the SQL query results. Be factual, specific, and mention "
    "key numbers. Do not reproduce the full table. Respond with ONLY the "
    "narrative prose — no preamble, no JSON, no markdown fences. You may "
    "use markdown formatting for emphasis (**bold**)."
)

# A separate, non-streamed, small call — this one-line recap is never shown
# to the user, only stored so a later turn can recall what happened here
# without re-reading the full narrative (see chat/service.py's
# _load_recent_history). Kept as its own call so the narrative above can
# stream as plain text instead of being trapped inside a JSON envelope.
_SUMMARY_SYSTEM_PROMPT = (
    "Respond with ONLY valid JSON, no markdown fences, no prose outside the "
    "JSON, in exactly this shape:\n"
    '{"summary": "..."}\n\n'
    "summary: ONE short sentence (under 15 words) capturing just the key "
    "finding from the narrative below. Don't write \"the query\" or \"the "
    "results\"; state the actual finding, so it stands alone out of context."
)


async def result_analyzer_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — generates the narrative summary.

    Returns narrative: str (never raises; uses fallback on LLM error).
    """
    question  = state.get("question", "")
    sql       = state.get("generated_sql", "")
    columns   = state.get("columns") or []
    rows      = state.get("rows") or []
    row_count = state.get("row_count", 0)
    intent    = state.get("intent", "data_retrieval")
    tenant_id = state["tenant_id"]
    db: AsyncSession = config["configurable"]["db"]

    if row_count == 0:
        empty = "The query returned no results."
        return {"narrative": empty, "narrative_summary": empty}

    # Build a compact result preview (max 5 rows)
    preview_rows = rows[:5]
    preview = "\n".join(
        " | ".join(str(v) for v in row) for row in preview_rows
    )
    focus = _INTENT_FOCUS.get(intent, _INTENT_FOCUS["data_retrieval"])

    user_prompt = (
        f"Question: {question or '(direct SQL execution)'}\n"
        f"SQL: {sql}\n"
        f"Result: {row_count} rows total. Showing first {len(preview_rows)}:\n"
        f"Columns: {', '.join(columns)}\n"
        f"{preview}\n\n"
        f"Analysis focus: {focus}\n"
        f"Summary:"
    )

    writer = get_stream_writer()

    try:
        narrative_llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.3,
            num_predict=512,
        )

        # Stream the narrative token-by-token onto the "custom" channel —
        # chat/service.py forwards each chunk to the client immediately as a
        # "narrative_chunk" socket event, instead of waiting for this whole
        # node to finish.
        narrative_parts: list[str] = []
        async for chunk in narrative_llm.astream([
            SystemMessage(content=_NARRATIVE_SYSTEM_PROMPT),
            HumanMessage(content=user_prompt),
        ]):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                narrative_parts.append(text)
                writer({"chunk": text})

        narrative = "".join(narrative_parts).strip()
        if not narrative:
            raise ValueError("Model returned an empty narrative")

        summary = await _generate_summary(narrative, tenant_id=tenant_id, db=db)
        return {"narrative": narrative, "narrative_summary": summary}

    except Exception as exc:
        logger.warning("Narrative generation failed: %s", exc)
        fallback = f"Query returned {row_count} rows."
        writer({"chunk": fallback})
        return {"narrative": fallback, "narrative_summary": fallback}


async def _generate_summary(narrative: str, *, tenant_id: str, db: AsyncSession) -> str:
    """
    Small call for the durable one-line recap (see module docstring above).
    Not streamed to the UI (nothing shown for this one — see module
    docstring), but still consumed via .astream() internally rather than
    .ainvoke(), purely so a cancellation lands somewhere Ollama can actually
    notice — see sql_generator.py's node for the fuller explanation.
    """
    try:
        summary_llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.2,
            num_predict=64,
            format="json",
        )
        parts: list[str] = []
        async for chunk in summary_llm.astream([
            SystemMessage(content=_SUMMARY_SYSTEM_PROMPT),
            HumanMessage(content=narrative),
        ]):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                parts.append(text)
        parsed = json.loads("".join(parts).strip())
        summary = str(parsed.get("summary", "")).strip()
        return summary or narrative[:150]
    except Exception as exc:
        logger.warning("Summary generation failed: %s", exc)
        return narrative[:150]
