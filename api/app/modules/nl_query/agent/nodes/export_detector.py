"""
agent/nodes/export_detector.py
────────────────────────────────
Detects whether the CURRENT message also asks for a PDF/Excel export of a
result — either the one about to be computed in THIS turn ("show
district-wise accounts and then a pdf report of it"), or a PRIOR turn's
result referenced in a standalone follow-up ("now export that as excel").

Two separate judgment calls, two different strategies
───────────────────────────────────────────────────────
1. WHICH FORMAT (pdf/excel/both) — a narrow, closed vocabulary
   (pdf/excel/xlsx/spreadsheet/report/export/...), decided by plain regex.
   Mechanical enough that a model adds nothing here (see
   known_mistakes.py / visualization_builder.py's column-shape detection for
   the same "don't ask an LLM to do arithmetic a regex already does exactly"
   principle).

2. IS THIS A FRESH DATA QUESTION OR JUST A REFERENCE TO THE PREVIOUS RESULT
   — this is genuinely open-ended natural language ("gender wise account
   opening ratio and then generate a report" has NO keyword in common with
   "now export that as excel", yet both are valid phrasings of their
   respective cases) and a hand-enumerated keyword list can never cover it
   reliably. An earlier version of this module tried exactly that
   (a `_NEW_DATA_RE` keyword whitelist) and silently misfired on the "gender
   wise account opening ratio" phrasing above — it found no matching
   keyword, defaulted to "export_only", and re-exported the PREVIOUS turn's
   unrelated result while claiming to answer the new question. That failure
   mode (silently reusing stale data) is much worse than the reverse one
   (running a redundant fresh query), so this is now decided by the LLM
   primarily — same "LLM primary, deterministic fallback" pattern as
   intent_classifier.py — and the heuristic fallback below is deliberately
   biased toward "fresh query" (export_only=False) whenever it's unsure,
   rather than defaulting to reusing a possibly-unrelated prior result.

When export_only resolves to True, this node also loads the most recent
prior turn's stored result (columns, rows, narrative, visualization)
directly from ChatMessage/NLQueryHistory so export_tool_node has something
to work with without re-running SQL. If there's nothing to export yet
(first message in the conversation, or no prior turn ever succeeded),
export_only is downgraded back to False and export_format cleared so the
graph falls through to the normal conversational path instead of routing
somewhere with no data to act on.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_chat
from app.db.models.chat import ChatMessage
from app.modules.nl_query.viz_request import detect_viz_only_request
from app.modules.nl_query.visualization_builder import build_visualization
from app.db.models.nl_query import NLQueryHistory
from app.modules.nl_query.agent.state import NLQueryState

logger = logging.getLogger(__name__)

_PDF_RE     = re.compile(r"\bpdf\b", re.IGNORECASE)
_EXCEL_RE   = re.compile(r"\b(excel|xlsx?|spreadsheet)\b", re.IGNORECASE)
# \b on both sides so "csv" matches "a csv", "as CSV," and "csv." but never
# fires inside an unrelated word.
_CSV_RE     = re.compile(r"\bcsv\b", re.IGNORECASE)
_TRIGGER_RE = re.compile(r"\b(export|report|generate|download|save)\b", re.IGNORECASE)

# Canonical ordering for the comma-joined `export_format` value. Fixed (not
# sorted alphabetically) so the label reads naturally — "PDF and Excel", not
# "Excel and PDF" — and so the value is stable for a given set of formats.
_FORMAT_ORDER = ("pdf", "excel", "csv")

_FORMAT_LABELS = {"pdf": "PDF", "excel": "Excel", "csv": "CSV"}


def parse_export_formats(export_format: str) -> list[str]:
    """
    Normalise the `export_format` state value into a canonically-ordered list.

    `export_format` was a closed enum ("" | "pdf" | "excel" | "both") before CSV
    existed. Three formats make combinations open-ended ("pdf and csv",
    "all three"), so the value is now a comma-joined list. "both" is still
    accepted and means pdf+excel — old conversations replayed from persisted
    state, and any caller not yet updated, keep working unchanged.
    """
    if not export_format:
        return []
    if export_format == "both":          # legacy alias
        return ["pdf", "excel"]
    wanted = {f.strip() for f in export_format.split(",") if f.strip()}
    return [f for f in _FORMAT_ORDER if f in wanted]


def format_label(export_format: str) -> str:
    """Human-readable label, e.g. 'PDF and Excel' or 'PDF, Excel and CSV'."""
    names = [_FORMAT_LABELS[f] for f in parse_export_formats(export_format)]
    if not names:
        return "report"
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"

_EXPORT_ONLY_SYSTEM_PROMPT = (
    "You decide whether a chat message needs a NEW data query, or is just "
    "asking to export/re-format a result the assistant ALREADY produced in "
    "a previous turn.\n\n"
    'Respond with ONLY valid JSON: {"export_only": true|false}\n\n'
    "true  — the message has NO new metric/dimension/filter of its own; it "
    "only references an existing result (e.g. \"now export that as excel\", "
    "\"generate a pdf of this\", \"give me both formats\", \"download it\").\n"
    "false — the message describes a NEW data question, even if it ALSO "
    "asks for an export in the same sentence (e.g. \"gender wise account "
    "opening ratio and then generate a report\", \"show total loans by "
    "branch as a pdf\", \"district wise account count, make it an excel "
    "file\")."
)

# Fallback ONLY (used if the LLM call above fails/errors) — deliberately
# biased toward False (fresh query) on anything it doesn't recognize as a
# clear bare reference, since a false "True" here means silently reusing a
# possibly-unrelated prior result (see module docstring), while a false
# "False" only costs a redundant-but-correct SQL re-run.
_REFERENCE_FILLER_WORDS = frozenset({
    "and", "then", "now", "also", "please", "just", "again", "a", "an",
    "the", "of", "for", "to", "as", "in", "on", "me", "us", "you", "can",
    "could", "would", "give", "want", "get", "make", "create", "generate",
    "export", "download", "save", "this", "that", "it", "its", "both",
    "either", "same", "one", "copy", "version", "file", "report", "pdf",
    "excel", "xlsx", "xls", "spreadsheet", "workbook", "above", "previous",
    "result", "data",
})


def _heuristic_export_only(question: str) -> bool:
    """
    True only if, after stripping export-related filler words, essentially
    nothing describing an actual metric/dimension is left — e.g. "now
    export that as excel" strips down to nothing, while "gender wise
    account opening ratio and then generate a report" still leaves
    "gender", "wise", "account", "opening", "ratio" behind.
    """
    words = re.findall(r"[a-zA-Z]+", question.lower())
    meaningful = [w for w in words if w not in _REFERENCE_FILLER_WORDS and len(w) > 2]
    return not meaningful


async def _classify_export_only(
    question: str,
    *,
    tenant_id: str,
    db,
) -> Optional[bool]:
    """Returns None on any LLM failure so the caller can fall back to the heuristic."""
    try:
        llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0,
            format="json",
        )
        parts: list[str] = []
        async for chunk in llm.astream([
            SystemMessage(content=_EXPORT_ONLY_SYSTEM_PROMPT),
            HumanMessage(content=question),
        ]):
            text = chunk.content if hasattr(chunk, "content") else ""
            if text:
                parts.append(text)
        raw = re.sub(r"```(?:json)?\s*|\s*```", "", "".join(parts).strip())
        parsed = json.loads(raw)
        return bool(parsed.get("export_only"))
    except Exception as exc:
        logger.warning("export_only LLM classification failed (%s) — using heuristic fallback.", exc)
        return None


def detect_export_format(question: str) -> str:
    """
    The closed-vocabulary FORMAT judgment (regex is fine here — see the module
    docstring on why this is not an LLM call).

    Returns "" when no export is requested, otherwise a canonically-ordered
    comma-joined list drawn from {pdf, excel, csv} — e.g. "pdf", "pdf,excel",
    "pdf,excel,csv". Every combination is expressible, so "give me a pdf and a
    csv" produces both files in one turn.

    Note this never returns the legacy "both"; `parse_export_formats` still
    accepts it when reading previously-persisted state.
    """
    wanted = []
    if _PDF_RE.search(question):
        wanted.append("pdf")
    if _EXCEL_RE.search(question):
        wanted.append("excel")
    if _CSV_RE.search(question):
        wanted.append("csv")

    if wanted:
        return ",".join(f for f in _FORMAT_ORDER if f in wanted)
    if _TRIGGER_RE.search(question):
        return "pdf"   # generic "generate a report" — PDF is the narrative-first default
    return ""


async def _load_previous_result(
    conversation_id: str, tenant_id: str, db: AsyncSession,
) -> Optional[dict[str, Any]]:
    """
    Fetches the most recent successfully-answered turn in this conversation
    (an assistant ChatMessage with actual result rows) plus its original
    question text (via the soft FK to NLQueryHistory — the only place that
    question is stored verbatim for an assistant row; see chat/service.py's
    _load_recent_history for the same query_id link used for feedback).
    """
    try:
        conv_uuid = uuid.UUID(conversation_id)
    except (ValueError, TypeError):
        # By this point conversation_id has already passed socket_handlers'
        # own UUID validation for this turn, so seeing a bad one HERE means
        # something upstream changed shape — not a normal "nothing to export"
        # case, which is why this gets a log while the sibling json.loads
        # failure below (a data-integrity concern, not a code-path one) does.
        logger.warning(
            "Unexpected non-UUID conversation_id in _load_previous_result: %r",
            conversation_id,
        )
        return None

    msg = (
        await db.execute(
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conv_uuid,
                ChatMessage.role == "assistant",
                ChatMessage.rows.is_not(None),
                ChatMessage.error_message.is_(None),
            )
            .order_by(ChatMessage.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if msg is None:
        return None

    question = ""
    if msg.query_id is not None:
        hist = await db.get(NLQueryHistory, msg.query_id)
        if hist is not None and hist.tenant_id == tenant_id:
            question = hist.question or ""

    try:
        rows = json.loads(msg.rows) if msg.rows else []
    except (TypeError, ValueError):
        # msg.rows is a stored JSON blob (see chat/service.py's persistence
        # step) — a parse failure here means the stored value is corrupted,
        # not merely absent. Without this, a corrupted row silently looks
        # identical to "this turn had no results", which is a real data
        # problem hidden behind a bland "nothing meaningful to export".
        logger.warning(
            "Corrupt ChatMessage.rows for message %s (conversation %s) — "
            "could not parse as JSON.", msg.id, conversation_id,
        )
        rows = []

    if not rows:
        return None   # nothing meaningful to export

    return {
        "question":      question or (msg.content or "")[:120],
        "narrative":     msg.content or "",
        "columns":       msg.columns or [],
        "rows":          rows,
        "row_count":     msg.row_count or len(rows),
        "visualization": msg.visualization,
    }


async def export_detector_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """LangGraph node — runs right after intent_classifier, before routing."""
    question = state.get("question", "")
    db: AsyncSession = config["configurable"]["db"]

    # ── Visualization-only follow-up ────────────────────────────────────────
    # "in pie chart" after a result means RE-DRAW what is already on screen,
    # not ask a new question. intent_classifier maps chart phrasing to a data
    # intent, so without this the message ran the full SQL pipeline and — having
    # no actual question to answer — the model invented one: a user asking for
    # their district counts as a pie chart got back an unrelated upazila
    # breakdown, 20-40s later.
    #
    # Handled here rather than in a node of its own because this file already
    # owns the "standalone follow-up that reuses the previous turn" pattern for
    # exports, including _load_previous_result below.
    viz_requested = detect_viz_only_request(question)
    if viz_requested:
        conversation_id = state.get("conversation_id", "")
        prev = (
            await _load_previous_result(conversation_id, state["tenant_id"], db)
            if conversation_id else None
        )
        cols = (prev or {}).get("columns") or []
        rows = (prev or {}).get("rows") or []
        if prev and cols and rows:
            # Re-render the SAME rows. build_visualization() validates the
            # requested type against the actual column shape and falls back to
            # its own candidate ranking when the data cannot support it — so
            # "pie chart" over 42 districts degrades to a sensible alternative
            # instead of drawing an unreadable 42-slice pie.
            viz = await build_visualization(
                question=question, columns=cols, rows=rows,
                row_count=len(rows),
                tenant_id=state["tenant_id"], db=db,
            )
            actual = (viz or {}).get("vizType", "")
            logger.info(
                "Visualization-only follow-up: re-rendering %d rows as %s (requested %s).",
                len(rows), actual or "?", viz_requested,
            )
            return {
                "viz_only":      True,
                "columns":       cols,
                "rows":          rows,
                "row_count":     len(rows),
                "visualization": viz,
                # Say plainly when the requested type could not be honoured —
                # silently drawing something else would look like the request
                # was ignored.
                "narrative": (
                    f"Here is the same result shown as a {actual.replace('_', ' ')}."
                    if actual == viz_requested else
                    f"A {viz_requested.replace('_', ' ')} does not suit this data, "
                    f"so it is shown as a {actual.replace('_', ' ')} instead."
                ),
                "export_format": "", "export_only": False,
            }
        # No previous result to re-draw (first message in the conversation).
        # Fall through and treat it as a normal question rather than answering
        # with an empty chart.
        logger.info("Visualization-only phrasing but no prior result — treating as a new question.")

    export_format = detect_export_format(question)

    if not export_format:
        return {"export_format": "", "export_only": False}
    export_only = await _classify_export_only(
        question, tenant_id=state["tenant_id"], db=db,
    )
    if export_only is None:
        export_only = _heuristic_export_only(question)

    if not export_only:
        # Combined request ("show X and make a pdf") — the normal SQL/
        # conversational pipeline still runs this turn; export_tool_node
        # picks up ITS output once that finishes (see route_export()).
        return {"export_format": export_format, "export_only": False}

    # Pure follow-up ("now export that as excel") — needs a prior result.
    # `db` already bound above for the export_only LLM call.
    conversation_id = state.get("conversation_id", "")
    prior = (
        await _load_previous_result(conversation_id, state["tenant_id"], db)
        if conversation_id else None
    )

    if prior is None:
        logger.info(
            "Export-only request with no prior result available — "
            "falling back to the normal conversational path."
        )
        return {"export_format": "", "export_only": False}

    label = format_label(export_format)
    return {
        "export_format":     export_format,
        "export_only":       True,
        "question":          prior["question"],
        "columns":           prior["columns"],
        "rows":              prior["rows"],
        "row_count":         prior["row_count"],
        "visualization":     prior["visualization"],
        "report_narrative":  prior["narrative"],
        "narrative":         f"Sure — generating a {label} export of “{prior['question']}” for you.",
        "narrative_summary": f"Exported prior result as {label}.",
    }
