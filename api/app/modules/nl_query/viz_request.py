"""
app/modules/nl_query/viz_request.py
────────────────────────────────────
Detects a VISUALIZATION-ONLY follow-up: a message that asks to re-render the
PREVIOUS turn's result differently, rather than asking a new data question.

THE BUG THIS FIXES
──────────────────
Typing "in pie chart" after a result used to run the entire SQL pipeline again.
intent_classifier explicitly maps chart phrasing to a data intent (see its
docstring: "pie chart of loans by product" -> aggregation), so the message was
treated as a fresh question. With no actual data question in it, the model
invented one — a user who asked for district-wise account counts as a pie chart
got back a completely unrelated 65-row upazila-per-district breakdown.

That is wrong three ways: the answer changes when the user only asked for a
different picture, it costs a full 20-40s generation, and it silently discards
the result they were looking at.

THE SHAPE OF THE FIX
────────────────────
Exactly the one export_detector already uses for "now export that as excel":
recognise the follow-up deterministically, load the previous turn's stored
result, and skip SQL generation entirely. Re-rendering is pure formatting over
rows we already have — there is nothing for an LLM to decide and nothing to
query.

WHY DETERMINISTIC
─────────────────
"in pie chart" is a closed vocabulary over a handful of chart names. Asking a
model to classify it would add a round-trip to the cheapest possible decision,
and would make the behaviour non-reproducible — the same phrase could re-query
on one turn and re-render on the next. Same reasoning as export_detector's
format regex and known_mistakes' column matching.
"""

from __future__ import annotations

import re

from app.modules.nl_query.visualization_builder import _extract_requested_chart_type

# Words that mean "use the thing we already have" rather than "fetch something".
# Their presence strengthens the read, but they are NOT required: "in pie chart"
# alone is a perfectly normal way to ask.
_REFERENCE_RE = re.compile(
    r"\b(this|that|it|these|those|them|above|previous|same|result|results|data)\b",
    re.IGNORECASE,
)

# Verbs that request a rendering, not a computation.
_RENDER_VERB_RE = re.compile(
    r"\b(show|display|render|plot|draw|visuali[sz]e|make|turn|convert|change|switch|view|see)\b",
    re.IGNORECASE,
)

# Any of these means the user is asking for DATA, not just a different picture —
# a new entity, a filter, an aggregate, a time window. If one appears we must
# NOT short-circuit: "show me a pie chart of loans by product" is a real
# question that happens to name a chart type.
#
# Deliberately broad. A false negative here costs one unnecessary re-query (the
# status quo); a false positive re-renders stale data while the user believes
# they asked something new, which is the silent-wrong-answer failure this
# codebase keeps fighting.
_NEW_DATA_RE = re.compile(
    r"\b(count|sum|total|average|avg|max|min|median|top|bottom|rank|"
    r"how many|how much|number of|list|find|search|compare|trend|"
    r"per|each|group|grouped|by|between|where|filter|only|"
    r"last|first|today|yesterday|month|year|week|day|quarter|"
    r"district|division|branch|account|applicant|customer|product|loan|nominee|"
    r"upazila|union|profession|risk|income|status)\b",
    re.IGNORECASE,
)

# A viz-only ask is short. "in pie chart" is 3 words; a real question is not.
# This is the cheapest guard against misreading a long question that merely
# mentions a chart type.
_MAX_WORDS = 8


def detect_viz_only_request(question: str) -> str | None:
    """
    Return the requested vizType when `question` is a pure "re-draw the last
    result like this" follow-up, else None.

    None means "treat this as a normal question" — the existing behaviour, so a
    miss here degrades to exactly what the pipeline did before.
    """
    q = (question or "").strip()
    if not q:
        return None

    # Must actually name a chart type. Reuses the SAME extractor the renderer
    # uses, so the phrase that gets detected here is guaranteed to be a type the
    # builder can honour — no risk of recognising "waffle chart" and then
    # failing to draw one.
    requested = _extract_requested_chart_type(q)
    if not requested:
        return None

    words = q.split()
    if len(words) > _MAX_WORDS:
        return None

    # Strip the chart phrase itself before looking for data terms, otherwise
    # "pie chart" trips nothing but "bar chart by district" must still be
    # treated as a new question.
    residue = re.sub(
        r"\b(pie|bar|line|scatter|area|donut|doughnut|column|stacked|pivot|"
        r"table|map|gauge|waterfall|sankey|kpi|chart|graph|plot|diagram|card)\b",
        " ", q, flags=re.IGNORECASE,
    )
    # Filler that carries no data meaning.
    residue = re.sub(r"\b(in|as|a|an|the|to|into|please|now|can|you|me|my|i|want|would|like|s)\b",
                     " ", residue, flags=re.IGNORECASE)
    residue = re.sub(r"[^\w\s]", " ", residue)

    # Reference words are fine ("show THIS as a pie chart") — drop them before
    # the new-data test so they don't count as content.
    residue = _REFERENCE_RE.sub(" ", residue)
    residue = _RENDER_VERB_RE.sub(" ", residue)

    if _NEW_DATA_RE.search(residue):
        return None          # names a chart AND asks for data -> a real question

    # Anything substantial left over is an entity we don't recognise; treat it
    # as a data question rather than guess.
    leftover = [w for w in residue.split() if len(w) > 2]
    if leftover:
        return None

    return requested
