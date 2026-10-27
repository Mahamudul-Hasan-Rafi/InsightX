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
    "question_rewrite_unavailable": (
        "I couldn't reliably connect that follow-up to your earlier question. "
        "Please try again, or include the person, subject or period you mean."
    ),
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
    # Used when the datasource has no annotations to describe, so the reply
    # cannot name what it DOES hold. Deliberately vaguer than the composed
    # message in deterministic_gate._out_of_domain_message().
    "out_of_domain": (
        "Sorry — I answer questions about the data in your registered sources, so I "
        "can't help with that one. What would you like to know about this data?"
    ),
    "verifier_unavailable": (
        "I couldn't process that request reliably just now — part of the "
        "assistant is temporarily busy. Please try again in a moment."
    ),
    "classifier_unavailable": (
        "Sorry, I'm having trouble processing this request right now. "
        "Please try again in a moment."
    ),
}

# A generated question must not smuggle in code, SQL, or markup.
_UNSAFE_RE = re.compile(r"(```|<[a-z/]|\bselect\b.+\bfrom\b|;\s*$)", re.IGNORECASE)


def is_usable_question(text: Optional[str]) -> bool:
    if not text:
        return False
    t = text.strip()
    return 10 <= len(t) <= 300 and "?" in t and not _UNSAFE_RE.search(t)


# ── Templates that name THIS datasource's subjects ───────────────────────────
#
# The two templates above that offer EXAMPLES had those examples hardcoded, each
# written for whatever datasource its author had open — so they contradicted each
# other and were wrong on most sources. MEASURED on the live deployment:
#
#   AMBIGUOUS_RESPONSE  "loan disbursements by branch", "accounts opened",
#                       "deposits"                      -> shown on the HR source
#   vague_request       "headcount, attendance or leave" -> shown on EKYC
#
# These replace them whenever the caller can supply the datasource's own subjects
# (intent/conversational_gate.domain_blurb). STILL FIXED TEXT — the only thing
# interpolated is a list of subjects read out of table_annotations, so the
# "templates fire exactly when a model failed, so do not depend on a model for
# wording" rule in this module's docstring is intact.
#
# With no subjects the originals are used unchanged, which is what keeps legacy
# mode byte-identical: chat_node's legacy `intent == "ambiguous"` branch passes
# none.
SUBJECT_TEMPLATES: dict[str, str] = {
    "ambiguous": (
        "Your question is a bit unclear for me to generate a database query. "
        "Could you rephrase it as a specific data question — which measure, "
        "broken down by what, and over which period?\n"
        "This data source covers: {subjects}."
    ),
    "vague_request": (
        "I need a bit more to go on. Which measure would you like, broken down "
        "by what, and over which period?\n"
        "This data source covers: {subjects}."
    ),
}


def clarification_text(
    question: Optional[str],
    reason: Optional[str],
    subjects: str = "",
) -> str:
    """
    What the user reads on a clarification turn.

    `subjects` is this datasource's own subject list; omit it and every template
    behaves exactly as before. Only the two templates that offer examples use it
    — the rest ask for the missing detail without naming any data, so there is
    nothing in them for a domain to be wrong about.
    """
    if is_usable_question(question):
        return question.strip()
    if subjects and reason in SUBJECT_TEMPLATES:
        return SUBJECT_TEMPLATES[reason].format(subjects=subjects)
    return TEMPLATES.get(reason or "", AMBIGUOUS_RESPONSE)
