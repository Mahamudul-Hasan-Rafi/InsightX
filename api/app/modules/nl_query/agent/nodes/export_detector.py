"""
agent/nodes/export_detector.py
────────────────────────────────
Runs after deterministic_gate (the first node). Detects whether the CURRENT
message also asks for a PDF/Excel export of a result — either the one about to be computed in THIS turn ("show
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
   — genuinely open-ended ("gender wise account opening ratio and then
   generate a report" shares no keyword with "now export that as excel"). An
   earlier keyword whitelist misfired on exactly that phrasing and re-exported
   the PREVIOUS turn's unrelated result while claiming to answer the new
   question — silently reusing stale data, the worse of the two failure modes.

   So only the CERTAIN case is decided here: _heuristic_export_only() — nothing
   but export filler words remains once they are stripped ("export that as
   excel", "send me a pdf of it"). Everything else goes to the classifier,
   which sees the conversation history and the previous result's shape and
   chooses between previous_result_action/export and a fresh sql_query that is
   exported afterwards. (This node used to run its own LLM for this, so two
   models answered one question; see export_detector_node.)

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

import logging
import re
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clearance import Clearance
from app.core.config import settings
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.intent.deterministic import strip_schema_exploration_token
from app.modules.nl_query.previous_result import ReuseOutcome, load_reusable_result

logger = logging.getLogger(__name__)

_PDF_RE     = re.compile(r"\bpdf\b", re.IGNORECASE)
_EXCEL_RE   = re.compile(r"\b(excel|xlsx?|spreadsheet)\b", re.IGNORECASE)
# \b on both sides so "csv" matches "a csv", "as CSV," and "csv." but never
# fires inside an unrelated word.
_CSV_RE     = re.compile(r"\bcsv\b", re.IGNORECASE)
_TRIGGER_RE = re.compile(r"\b(export|generate|download|save)\b", re.IGNORECASE)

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

# The deterministic "export of the previous result only?" test — deliberately
# biased toward False (fresh query / let the classifier decide) on anything it
# doesn't recognize as a clear bare reference, since a false "True" here means
# silently reusing a possibly-unrelated prior result, while a false "False"
# only sends the turn to the classifier.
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
        # Provenance (chat_messages.intent_notes): which detector decided.
        "intent_notes":         [f"deterministic:clarify:{reason}"],
        "intent_escalations":   [],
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
    LangGraph node — runs after deterministic_gate for turns the gate did not
    decide. It handles three deterministic concerns before classification:

      1. route the explicit `@schema-exploration` mode to metadata-only retrieval;
      2. detect the requested export FORMAT (pdf / excel / csv) by regex;
      3. when the message is clearly an export of the previous result and
         nothing else ("export that as excel"), load that result and route
         straight to export_tool without a model call.

    Anything less certain falls through to the classifier with `export_format`
    recorded. The classifier then distinguishes exporting a previous result from
    a fresh query that should be exported after execution.
    """
    question = state.get("question", "")
    db: AsyncSession = config["configurable"]["db"]
    active = settings.intent_classifier_mode == "active"

    # ── @schema-exploration mode — checked FIRST, in every classifier mode ──
    # The token is an explicit mode switch the user typed (or picked from the
    # glossary "@" picker), so it beats every other decision below: a message
    # that also mentions "pdf" or starts with "show me" is still a question
    # about the schema once it carries the token. The turn is answered by
    # schema_exploration_node from InsightX metadata alone — never by SQL —
    # and the token itself is stripped so retrieval embeds the real question.
    # Not gated on `active`: unlike the greeting shortcut, this is not a
    # classifier replacement but a different product mode, and flipping the
    # classifier to legacy must not silently turn the mode into a SQL turn.
    tagged, cleaned = strip_schema_exploration_token(question)
    if tagged:
        return {
            "question":                cleaned,
            "intent":                  "schema_exploration",
            "intent_reason":           "deterministic: @schema-exploration token",
            "route":                   "schema_exploration",
            "intent_source":           "deterministic",
            "schema_exploration_mode": True,
            "export_format":           "",
            "export_only":             False,
        }

    export_format = detect_export_format(question)
    if not export_format:
        return {"export_format": "", "export_only": False}

    if not _heuristic_export_only(question):
        # Not certain. The classifier decides; export_format rides along so
        # whichever path it chooses knows which file(s) to produce.
        return {"export_format": export_format, "export_only": False}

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
        "relation":          "follow_up",
        "result_operation":  "export",
        "intent_source":     "deterministic",
        "intent_notes":      ["deterministic:export_previous_result"],
        "intent_escalations": [],
        "export_format":     export_format,
        "export_only":       True,
        # NOT "question": that must stay what the USER typed, because the
        # export agent decides the FORMAT from it. See state.py.
        "export_source_question": prior["question"],
        "columns":           prior["columns"],
        "rows":              prior["rows"],
        "row_count":         prior["row_count"],
        "visualization":     prior["visualization"],
        "report_narrative":  prior["narrative"],
        "narrative":         f"Sure — generating a {label} export of “{prior['question']}” for you.",
        "narrative_summary": f"Exported prior result as {label}.",
    }
