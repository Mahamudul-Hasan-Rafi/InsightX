"""
app/modules/nl_query/intent/clarification.py
─────────────────────────────────────────────
What the user sees when a turn resolves to `clarification_required`.

Two sources, in order of preference:
  1. A question the classifier generated for THIS message, when it passes a
     sanity check — specific questions ("Do you mean accounts opened, or
     accounts closed?") are far more useful than a generic "please rephrase".
  2. A fixed template for the known reason, when no usable question exists.

Templates are fixed text on purpose: they appear exactly when the models failed
or disagreed, which is the worst moment to depend on a model for wording.
"""

from __future__ import annotations

import re
from typing import Optional

# The original ambiguous-intent reply, kept verbatim so legacy mode is unchanged.
AMBIGUOUS_RESPONSE = (
    "Your question is a bit unclear for me to generate a database query. "
    "Could you rephrase it as a specific data question? For example:\n"
    "  • \"Show total loan disbursements by branch for this quarter\"\n"
    "  • \"List all accounts opened in the last 30 days\"\n"
    "  • \"Compare this month's deposits vs last month\"\n"
    "The more specific your question, the better I can query your data."
)

TEMPLATES: dict[str, str] = {
    "ambiguous": AMBIGUOUS_RESPONSE,
    "no_previous_result": (
        "I don't see an earlier result in this conversation that I can reuse. "
        "What data would you like me to look up? For example, name the measure "
        "and how to break it down."
    ),
    "unresolved_reference": (
        "I'm not sure what you're referring to. Could you say which data you "
        "mean — the measure, how to break it down, and the time period?"
    ),
    "result_unavailable": (
        "I can't reuse that earlier result right now. Could you ask the "
        "question again so I can run it fresh?"
    ),
    # Used when the user criticises an answer without saying what was wrong and
    # there is no earlier question to quote back (see
    # deterministic.is_negative_feedback / export_detector).
    "negative_feedback": (
        "Sorry — that wasn't what you needed. Could you tell me what to fix: "
        "the person or record, the time period, or how it's counted?"
    ),
    # A whole message of generic verb + generic object - "show me the data",
    # "report". Nothing names any data and nothing refers back, so there is
    # neither a query to run nor a referent to resolve.
    "vague_request": (
        "I need a bit more to go on. Which measure would you like — for example "
        "headcount, attendance or leave — broken down by what, and over which "
        "period?"
    ),
    "verifier_unavailable": (
        "I couldn't process that request reliably just now — part of the "
        "assistant is temporarily busy. Please try again in a moment."
    ),
    "classifier_unavailable": (
        "I couldn't reliably work out what you're asking. Could you rephrase it "
        "as a specific question — which measure, broken down by what, over which "
        "period?"
    ),
}

# A generated question must not smuggle in code, SQL, or markup.
_UNSAFE_RE = re.compile(r"(```|<[a-z/]|\bselect\b.+\bfrom\b|;\s*$)", re.IGNORECASE)


def is_usable_question(text: Optional[str]) -> bool:
    if not text:
        return False
    t = text.strip()
    return 10 <= len(t) <= 300 and "?" in t and not _UNSAFE_RE.search(t)


def clarification_text(question: Optional[str], reason: Optional[str]) -> str:
    if is_usable_question(question):
        return question.strip()
    return TEMPLATES.get(reason or "", AMBIGUOUS_RESPONSE)
