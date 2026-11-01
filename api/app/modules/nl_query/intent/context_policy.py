"""
app/modules/nl_query/intent/context_policy.py
──────────────────────────────────────────────
Which conversation history SQL GENERATION may see, decided by the turn's
relation (plan §5).

THE PROBLEM THIS SOLVES
───────────────────────
Before this, every turn's SQL prompt contained the last three turns — SQL
included — regardless of whether the new question had anything to do with them.
After "total deposits by branch", a new question about applicants arrived with
deposits SQL sitting in its prompt, inviting the model to reuse the wrong tables.

THE POLICY
──────────
  new_topic / topic_switch   no history at all — the question stands alone
  continuation / refinement  the current topic's turns, SQL included
  correction                 the same, with the corrected answer flagged so the
                             model treats that SQL as possibly wrong

"The current topic's turns" means history is cut at the most recent turn that
itself started a new topic. Otherwise, the turn AFTER a topic switch ("now break
that down by district") would still inherit SQL from the abandoned topic.

NOTHING IS DELETED
──────────────────
"Clearing context" is a per-turn projection, never a data change. The full
conversation stays in the database and is still shown to the classifier, which
needs it to recognise a switch, or a return to an earlier topic.

Legacy turns (relation "") fall through unchanged, so legacy and shadow modes
keep their exact previous behaviour.
"""

from __future__ import annotations

from typing import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.modules.nl_query.intent.contract import INDEPENDENT_RELATIONS


def segment_current_topic(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """Messages from the most recent topic boundary onward (all, if none)."""
    msgs = list(messages)
    boundary = None
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if isinstance(m, AIMessage) and (m.additional_kwargs or {}).get("relation") in INDEPENDENT_RELATIONS:
            boundary = i
            break
    if boundary is None:
        return msgs
    # Keep the question that opened the new topic together with its answer.
    start = boundary - 1 if boundary > 0 and isinstance(msgs[boundary - 1], HumanMessage) else boundary
    return msgs[start:]


def without_schema_turns(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """
    The messages minus each schema-exploration turn, question and answer.

    Such a turn ran no SQL and describes the data dictionary, so it is no
    evidence for writing or ranking a query: its question would pull tables into
    retrieval for words like "where is ... stored", and its answer reads like a
    finding. The classifier and question_resolver still see these turns, because
    "how many are there?" may well refer to what the turn was about.
    """
    out: list[BaseMessage] = []
    for m in messages:
        if isinstance(m, AIMessage) and (m.additional_kwargs or {}).get("route") == "schema_exploration":
            if out and isinstance(out[-1], HumanMessage):
                out.pop()
            continue
        out.append(m)
    return out


def sql_history_for(messages: Sequence[BaseMessage], relation: str, *, schema_turns: bool = False) -> list[BaseMessage]:
    """
    The history SQL generation receives for a turn with this relation.

    `schema_turns=True` keeps schema-exploration turns, for question_resolver.
    """
    if not relation:
        return list(messages)                      # legacy / shadow: unchanged
    if relation in INDEPENDENT_RELATIONS:
        return []
    scoped = segment_current_topic(messages)
    if not schema_turns:
        scoped = without_schema_turns(scoped)
    if relation != "correction":
        return scoped

    # Flag the most recent assistant answer as the one being corrected. Copies,
    # never mutation: `messages` is graph state shared with other nodes.
    out = list(scoped)
    for i in range(len(out) - 1, -1, -1):
        if isinstance(out[i], AIMessage):
            kwargs = dict(out[i].additional_kwargs or {})
            kwargs["corrected_by_user"] = True
            out[i] = AIMessage(content=out[i].content, additional_kwargs=kwargs)
            break
    return out
