"""How a turn's request was interpreted — one record for every consumer.

WHY THIS EXISTS (2026-10-29). A captured SQL-generation prompt shows only the
question text the generator received. It does not say whether that text is the
user's own message or a rewrite, which relation the turn was given, or whether
history was deliberately withheld — so a capture with "no conversation
history" could not be diagnosed: it was impossible to tell a stateless call
from a turn classified as a new topic from a resolved follow-up.

The same record is attached to the SQL-generation and critic model-call labels
(so Langfuse and the Elasticsearch prompt archive store it beside the prompt),
emitted to the chat client as the `interpretation` socket event, and persisted
on the assistant chat row (chat_messages.interpretation) so a reloaded
conversation still shows it. Pure: it only reads state.
"""
from __future__ import annotations

from typing import Any, Mapping


def _same(left: str, right: str) -> bool:
    """Equal ignoring case, spacing and trailing punctuation."""
    key = lambda text: " ".join((text or "").casefold().split()).rstrip(".?!")
    return key(left) == key(right)


def request_interpretation(state: Mapping[str, Any]) -> dict[str, Any]:
    """
    {question, effective_question, rewritten, relation, followup_resolved,
     refinement_reviewed, route} for this turn.

      rewritten            the resolver changed the request text
      followup_resolved    the rewrite replaced conversation history for SQL
                           generation (history is then withheld on purpose)
      refinement_reviewed  a turn the classifier called independent was
                           reviewed against history because its wording reads
                           as a refinement ("only", a bracketed field list)
    """
    question = str(state.get("question") or "")
    effective = str(state.get("effective_question") or question)
    notes = [str(n) for n in (state.get("intent_notes") or [])]
    return {
        "question": question,
        "effective_question": effective,
        "rewritten": not _same(effective, question),
        "relation": str(state.get("relation") or ""),
        "followup_resolved": bool(state.get("followup_resolved")),
        "refinement_reviewed": any(n.startswith("rewrite:refinement_review") for n in notes),
        "route": str(state.get("route") or ""),
    }


def history_withheld_reason(state: Mapping[str, Any], history_chars: int) -> str:
    """
    Why the SQL prompt carries no conversation history ("" when it does).

    The three causes look identical in a captured prompt and need opposite
    fixes, so they are named rather than inferred later:
      no_conversation       a stateless call (REST /query, preview, eval, API)
                            or the first turn — there was nothing to send;
      resolved_question     a validated rewrite carries the earlier context,
                            so raw history is withheld on purpose;
      independent_relation  the turn was judged a new topic / topic switch.
    """
    if history_chars:
        return ""
    if not state.get("messages"):
        return "no_conversation"
    if state.get("followup_resolved"):
        return "resolved_question"
    return "independent_relation"
