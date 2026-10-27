"""A bounded read projection for domain checking, never an entity resolver.

Only successful data turns supply confirmed context. Unconfirmed questions are not facts:
an ambiguous subject or an unrelated topic invalidates the old anchor. The one
narrow exception is a pending period/type/measure clarification attached to a
data request; its question is labeled unresolved, not treated as an answer.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.modules.nl_query.intent.context_policy import segment_current_topic
from app.modules.nl_query.intent.contract import legacy_intent_to_route
from app.modules.nl_query.intent.history import has_context_reference, looks_like_an_answer
from app.modules.nl_query.intent.deterministic import (
    deterministic_conversational, is_negative_feedback, is_pure_reference, is_vague_request,
)

RECORD_REFERENCE = re.compile(
    r"\b(?:he|him|his|she|her|they|them|their|it|its|this|that|these|those)\b|"
    r"\b(?:i\s+meant|instead|correction)\b", re.I,
)
_PERIOD_QUESTION = re.compile(
    r"\b(?:which|what|specific|specify|provide|confirm)\b.{0,100}"
    r"\b(?:period|date|dates|month|months|year|years|time\s*(?:range|frame))\b", re.I,
)
_SUBJECT_QUESTION = re.compile(
    r"\b(?:which|what)\s+(?:(?:specific|exact)\s+)?(?:person|employee|name|record|one)\b|"
    r"\bwho\s+do\s+you\s+mean\b|\bdo\s+you\s+mean\b.{0,80}\bor\b", re.I,
)
_DETAIL_QUESTION = re.compile(
    r"\b(?:which|what)\s+(?:type|kind|category|measure|grouping)\b|"
    r"\b(?:count\s+of|total\s+\w+)\b.{0,100}\bor\b", re.I,
)
_DATE_WORDS = frozenset(
    "from to through until between and in for of as at the during today yesterday "
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec year month quarter q1 q2 q3 q4".split()
)


def is_period_fragment(question: str) -> bool:
    """Recognize only date-like replies; arbitrary answer fragments do not qualify."""
    words = re.findall(r"[\w]+", question.casefold())
    return bool(words) and all(w in _DATE_WORDS or re.fullmatch(r"\d{1,4}", w) for w in words) and any(
        w in {"today", "yesterday"} or w not in {"from", "to", "through", "until", "between", "and",
        "in", "for", "of", "as", "at", "the", "during", "year", "month", "quarter"} for w in words
    )


def _clip(value: str, size: int) -> str:
    value = " ".join(value.split())
    return value if len(value) <= size else value[:size - 1].rstrip() + "…"


@dataclass(frozen=True)
class DomainContext:
    text: str
    confirmed_turns: int
    pending_turns: int
    excluded: dict[str, int]
    detail_options: tuple[str, ...] = ()


def is_pending_detail_reply(question: str, context: DomainContext) -> bool:
    """Only an offered option/date fragment defers an early domain refusal.

    The pending request remains unresolved, never an entity/result fact. Arbitrary
    fragments cannot select a person or restore an old unrelated result.
    """
    key = " ".join(question.casefold().split()).strip(" .?!")
    return bool(context.pending_turns and (
        is_period_fragment(question) or key in context.detail_options))


def _offered_options(text: str) -> tuple[str, ...]:
    # Explicit examples are a finite set, unlike an inferred vocabulary of
    # possible leave types. Only the assistant's offered choices are retained.
    examples = re.search(r"\(\s*e\.g\.[,\s]*(.*?)\)", text, re.I)
    if not examples:
        return ()
    return tuple(" ".join(s.casefold().split()).strip(" .\"'")
                 for s in re.split(r",|\bor\b", examples.group(1)) if s.strip())


def build_domain_context(messages: Sequence[BaseMessage]) -> DomainContext:
    """Keep at most three turns, including the anchor and recent useful turns.

    No SQL, rows or unpaired user text is copied. Metadata is accepted only from
    assistant messages. This projection cannot establish semantic correctness
    of a prior result; explicit failure/negative-feedback signals exclude it.
    """
    confirmed: list[str] = []
    pending: list[str] = []
    detail_options: tuple[str, ...] = ()
    excluded: Counter[str] = Counter()
    user: str | None = None
    for message in segment_current_topic(messages):
        if isinstance(message, HumanMessage):
            if user is not None:
                excluded["unpaired_user"] += 1
                confirmed.clear()
                pending.clear()
            user = str(message.content or "")
            continue
        if not isinstance(message, AIMessage) or user is None:
            excluded["unpaired_message"] += 1
            continue
        request, user = user, None
        meta = message.additional_kwargs or {}
        route = meta.get("route") or legacy_intent_to_route(meta.get("intent"))
        # A correction supersedes the prior identity. Never retain Rafi as an
        # anchor if the corrected Sayeed lookup subsequently fails.
        if meta.get("relation") == "correction":
            confirmed.clear()
            pending.clear()
        if meta.get("failed") or meta.get("is_correct") is False:
            excluded["failed_or_incorrect"] += 1
            confirmed.clear()
            pending.clear()
            continue
        period_reply = bool(pending and is_period_fragment(request))
        detail_reply = bool(pending and " ".join(request.casefold().split()).strip(" .?!") in detail_options)
        # A confirmed pending-period reply must survive the non-data filter;
        # its numbers are unresolved request details, not an acknowledgment.
        if (not (period_reply or detail_reply) and (not request.strip() or deterministic_conversational(request)
                or is_negative_feedback(request) or is_vague_request(request) or is_pure_reference(request))):
            excluded["non_substantive"] += 1
            continue
        if meta.get("has_result") and route in {None, "sql_query", "previous_result_action"}:
            summary = str(meta.get("narrative_summary") or message.content or "")
            confirmed.append(f"Confirmed data request: {_clip(request, 300)}\n"
                             f"Result summary (reference only): {_clip(summary, 200)}")
            pending.clear()
        elif (route == "clarification_required"
              and "?" in str(message.content)
              and (_PERIOD_QUESTION.search(str(message.content)) or _DETAIL_QUESTION.search(str(message.content)))
              and not _SUBJECT_QUESTION.search(str(message.content))
              and ((confirmed and (RECORD_REFERENCE.search(request) or period_reply)) or detail_reply
                   or (not has_context_reference(request) and not looks_like_an_answer(request)))):
            # A new standalone data request can be pending without any prior
            # result. Do not retain the older employee/status topic beside it.
            if not has_context_reference(request) and not period_reply and not detail_reply:
                confirmed.clear()
                pending.clear()
            detail_options = _offered_options(str(message.content))
            pending.append(f"Unresolved data request / period reply: {_clip(request, 300)}\n"
                           f"Pending clarification (not a fact): {_clip(str(message.content), 200)}")
        else:
            # Without evidence of a record/period continuation, an ambiguous
            # or unrelated turn is a barrier, even if a legacy relation is NULL.
            excluded["ambiguous_or_unrelated"] += 1
            confirmed.clear()
            pending.clear()
    if user is not None:
        excluded["unpaired_user"] += 1
        # An unfinished lookup may introduce another person. Omitting its text
        # must not silently make the previous person the current subject.
        confirmed.clear()
        pending.clear()
    pending = pending[-2:]
    slots = 3 - len(pending)
    selected = confirmed
    if len(confirmed) > slots:
        selected = [confirmed[0], *confirmed[-(slots - 1):]] if slots > 1 else [confirmed[0]]
    return DomainContext("\n\n".join([*selected, *pending]), len(selected), len(pending), dict(excluded),
                         detail_options if pending else ())
