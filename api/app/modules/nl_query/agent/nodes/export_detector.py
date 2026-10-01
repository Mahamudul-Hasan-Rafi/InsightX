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
from typing import Any, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.core.config import settings
from app.core.llm_factory import get_chat
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.intent.deterministic import (
    deterministic_conversational,
    is_negative_feedback,
    is_vague_request,
    is_pure_reference,
)
from app.modules.nl_query.previous_result import ReuseOutcome, load_reusable_result
from app.modules.nl_query.viz_request import detect_viz_only_request
from app.modules.nl_query.visualization_builder import build_visualization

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
    # MEASURED (intent gold C045): "download that as csv" fell through to
    # export_only=False because "csv" was absent while pdf / excel / xlsx / xls /
    # spreadsheet / workbook were all present - a plain omission rather than a
    # judgement. "send" was missing on the same footing, with give / get / make /
    # create / generate / export / download / save already listed, so "send me a
    # pdf of that" failed too. "formats" is here because the LLM prompt above
    # names "give me both formats" as a true case and the fallback disagreed.
    #
    # Eight phrasings fixed, with no change to any of the negatives the bias
    # exists to protect: "show total loans by branch as a pdf" and "district wise
    # account count, make it an excel file" still read as fresh queries, because
    # every one of them leaves a real metric or dimension word behind.
    "csv", "send", "email", "document", "attach", "format", "formats",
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


async def _reuse(state: NLQueryState, db: AsyncSession) -> ReuseOutcome:
    """
    The previous result, re-authorised and re-masked for the CURRENT caller —
    see previous_result.py for why reuse cannot trust the stored rows as-is.
    """
    conversation_id = state.get("conversation_id", "")
    if not conversation_id:
        return ReuseOutcome(None, "none")   # stateless REST endpoint: nothing to reuse
    allowed = state.get("allowed_tables")
    return await load_reusable_result(
        conversation_id=conversation_id,
        tenant_id=state["tenant_id"],
        datasource_id=state["datasource_id"],
        schema_name=state["schema_name"],
        allowed_tables=set(allowed) if allowed is not None else None,
        clearance=Clearance.from_state(state),
        db=db,
    )


def _clarify(reason: str, question: str = "") -> dict[str, Any]:
    """
    A deterministic clarification: routed to chat_node, no LLM involved.

    `question` is an optional ready-made question for THIS turn; chat_node
    prefers it over the fixed template for `reason` (clarification.py), and
    falls back to the template when it is empty or fails that module's
    safety/shape check.
    """
    return {
        "intent":               "ambiguous",
        "intent_reason":        f"deterministic: {reason}",
        "route":                "clarification_required",
        "clarification_question": question,
        "clarification_reason": reason,
        "intent_source":        "deterministic",
        "export_format":        "",
        "export_only":          False,
    }


# Long questions are quoted back trimmed — the reply must stay one readable
# line, and the user recognises their own question from its opening words.
_QUOTED_QUESTION_CHARS = 90


def _what_went_wrong(state: NLQueryState) -> str:
    """
    "Sorry — that wasn't right. What should I change about "<their question>":
    the person or record, the time period, or how it's counted?"

    Quoting the question they are complaining about makes the reply concrete
    and confirms what the assistant thought it was answering — which is often
    the misunderstanding itself. Empty when there is no earlier question, and
    then the fixed template is used instead.
    """
    previous = ""
    for message in reversed(state.get("messages") or []):
        if isinstance(message, HumanMessage):
            previous = str(message.content or "").strip()
            break
    if not previous:
        return ""
    if len(previous) > _QUOTED_QUESTION_CHARS:
        previous = previous[:_QUOTED_QUESTION_CHARS].rstrip() + "…"
    return (
        f"Sorry — that wasn't right. What should I change about “{previous}”: "
        f"the person or record, the time period, or how it's counted?"
    )


def _unavailable_reason(outcome: ReuseOutcome) -> str:
    return "result_unavailable" if outcome.refusal == "unauthorized" else "no_previous_result"


async def export_detector_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — the deterministic TURN DETECTOR, and the FIRST node of every
    turn. It runs BEFORE intent classification, so that a turn whose outcome is
    already certain never pays for a classifier call:

      * a pure chart re-render of the previous result      -> previous_result_action
      * a pure export of the previous result               -> previous_result_action
      * (active mode) a bare greeting / acknowledgement    -> conversational
      * (active mode) a bare reference with no history, or
        a re-render/export with nothing reusable            -> clarification_required

    Everything else falls through to intent_classifier with `export_format`
    recorded, so a combined request ("show X and export it as PDF") still runs
    its query and exports the fresh result afterwards.

    The node keeps its historical name: chat/service.py dispatches socket events
    and the reasoning trace keys on graph node names.
    """
    question = state.get("question", "")
    db: AsyncSession = config["configurable"]["db"]
    active = settings.intent_classifier_mode == "active"

    if active:
        # Whole-message greetings/thanks. Legacy mode keeps sending these through
        # its classifier so that flipping to legacy truly restores old behaviour.
        kind = deterministic_conversational(question)
        if kind:
            return {
                "intent":        "conversational",
                "intent_reason": f"deterministic: {kind}",
                "route":         "conversational",
                "intent_source": "deterministic",
                "export_format": "",
                "export_only":   False,
            }
        # "do the same", "show that again" as the FIRST message: there is
        # nothing it could refer to, and no model can invent a referent.
        if not state.get("messages") and is_pure_reference(question):
            return _clarify("unresolved_reference")
        # "show me the data" / "report": a generic verb and a generic object,
        # naming no measure and referring to nothing. MEASURED (intent gold
        # C017/C049/C052): all three were routed sql_query, which hands a bare
        # "report" to SQL generation as though it were a question.
        if is_vague_request(question):
            return _clarify("vague_request")
        # "Stupid" / "that's wrong": criticism with nothing to act on. No query
        # can answer it, so ask what to fix — quoting the question it refers to.
        if is_negative_feedback(question):
            return _clarify("negative_feedback", question=_what_went_wrong(state))

    # ── Visualization-only follow-up ────────────────────────────────────────
    # "in pie chart" after a result means RE-DRAW what is already on screen,
    # not ask a new question. intent_classifier maps chart phrasing to a data
    # intent, so without this the message ran the full SQL pipeline and — having
    # no actual question to answer — the model invented one: a user asking for
    # their district counts as a pie chart got back an unrelated upazila
    # breakdown, 20-40s later.
    viz_requested = detect_viz_only_request(question)
    if viz_requested:
        outcome = await _reuse(state, db)
        prev = outcome.result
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
                "intent":           "previous_result_action",
                "intent_reason":    "deterministic: chart re-render of the previous result",
                "route":            "previous_result_action",
                "relation":         "continuation",
                "result_operation": "rerender",
                "intent_source":    "deterministic",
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
                "narrative_summary": f"Re-rendered the previous result as a {actual.replace('_', ' ')}.",
                "export_format": "", "export_only": False,
            }
        if active:
            # Nothing reusable. Asking is better than inventing a question to
            # answer, which is what running the SQL pipeline here would do.
            return _clarify(_unavailable_reason(outcome))
        # Legacy: fall through and treat it as a normal question, as before.
        logger.info("Visualization-only phrasing but no reusable prior result — treating as a new question.")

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
    outcome = await _reuse(state, db)
    prior = outcome.result

    if prior is None:
        if active:
            return _clarify(_unavailable_reason(outcome))
        logger.info(
            "Export-only request with no reusable prior result — "
            "falling back to the normal conversational path."
        )
        return {"export_format": "", "export_only": False}

    label = format_label(export_format)
    return {
        "intent":            "previous_result_action",
        "intent_reason":     "deterministic: export of the previous result",
        "route":             "previous_result_action",
        "relation":          "continuation",
        "result_operation":  "export",
        "intent_source":     "deterministic",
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
