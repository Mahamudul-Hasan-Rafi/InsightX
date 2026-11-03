"""
app/modules/nl_query/intent/classifier.py
──────────────────────────────────────────
Lightweight model -> validation -> escalation -> verifier -> clarification.

THE FLOW (plan §6)
──────────────────
  1. LIGHTWEIGHT: a small LOCAL model (settings.intent_model) produces the
     contract under schema-constrained decoding. One controlled retry if the
     output still fails validation.
  2. NORMALISE: fields that are redundant or deterministically derivable are
     fixed in code rather than spending a verifier call on them (below).
  3. ESCALATE when an OBSERVABLE risk signal exists (escalation_reasons):
     invalid output, contradictory fields, a route that contradicts
     application state, a deterministic detector disagreeing, the model itself
     asking for clarification, or a relation in the cautious-rollout set.
  4. VERIFIER: the tenant's larger narrative model re-decides, restricted to a
     small candidate set of routes (candidate_routes). One bounded repair retry
     follows an empty/invalid response or transient invocation error.
  5. FALLBACK: if the verifier is unavailable or invalid, the turn becomes
     clarification_required. Never a guessed database query (plan §2.6).

WHAT THE BENCHMARK SHOWED (why step 3 escalates what it escalates)
─────────────────────────────────────────────────────────────────
Measured against this deployment's Ollama host on synthetic multi-turn cases:
both 3B candidates (llama3.2:3b, granite4.1:3b) produced schema-valid JSON every
time, yet both mis-routed corrections and topic switches — to clarification or
schema_exploration — while getting standalone questions right. Those are exactly
the relations and the "model requested clarification" signal escalated here.
Ten cases is not an evaluation; eval/intent_runner.py is where these thresholds
should be re-derived once reviewed cases exist.

Silent errors — valid, consistent and wrong — cannot be caught at runtime by
construction (plan §7.4). Shadow mode exists to surface them.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable, Optional, Sequence
from xml.sax.saxutils import escape

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import ValidationError

from app.core.config import settings
from app.modules.nl_query.intent.conversational_gate import ollama_only_options
from app.modules.nl_query.intent.contract import (
    EXPORT_FORMAT_BY_ACTION,
    DEPENDENT_RELATIONS,
    INDEPENDENT_RELATIONS,
    PROMPT_VERSION,
    IntentContract,
    clarification_contract,
    consistency_issues,
    legacy_intent_to_route,
    model_output_schema,
    to_legacy_intent,
)
from app.modules.nl_query.intent.deterministic import (
    correction_marker,
    correction_names_new_data,
    result_cannot_answer,
    topic_switch_marker,
)
from app.modules.nl_query.intent.history import (
    PreviousResultMeta,
    awaiting_clarification,
    build_classifier_input,
    has_context_reference,
    looks_like_an_answer,
)
from app.modules.nl_query.intent.prompts import (
    LIGHTWEIGHT_SYSTEM_PROMPT,
    RETRY_INSTRUCTION,
    VERIFIER_SYSTEM_PROMPT,
)
from app.modules.nl_query.intent.diagnostics import emit, invoke_model, resolve_model, trace_classification
from app.modules.nl_query.intent.result_scope import explicitly_scopes_saved_result

logger = logging.getLogger(__name__)

GetChat = Callable[..., Awaitable[Any]]

# normalize() writes this note when the model's concrete answer
# (previous_filters="drop") overrides its own dependent relation label.
# escalation_reasons() turns it into an EXPLICIT review — see FILTER_DISAGREEMENT.
FILTERS_DROPPED_NOTE = "relation_forced_new_topic_filters_dropped"

# The escalation code for that disagreement. Deliberately under the
# "cautious_relation:" prefix: the ROUTE is not in doubt, only which history the
# turn gets, so the verifier is told to decide the relation only, and an
# unreachable verifier is salvaged rather than turned into a clarification
# (salvage_without_verifier treats this prefix as relation-only).
#
# Before intent-v6 this review happened BY ACCIDENT: the override wrote
# `topic_switch`, and topic_switch happened to be in intent_escalate_relations.
# With topic_switch gone that path would have vanished silently.
FILTER_DISAGREEMENT = "cautious_relation:filters_dropped"

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)

# Deterministic wording used only to tell schema-exploration users when their
# request also asks for live values. Intent escalation now uses the model's
# broader ``asks_for_value`` judgement, but this metadata-only route still
# needs a bounded local check so it can add the no-live-data caveat without a
# second model call.
_DATA_REQUEST_RE = re.compile(
    r"\b(how\s+many|how\s+much|count\s+of|number\s+of|total|sum\s+of|average|avg|"
    r"highest|lowest|top\s+\d+|bottom\s+\d+)\b",
    re.IGNORECASE,
)

_FETCH_DATA_RE = re.compile(
    r"^(?:please\s+|now\s+|ok(?:ay)?,?\s+)*"
    r"(?:show|list|give|display|fetch|pull|bring|get)\b"
    r"(?!\s+(?:me\s+)?(?:what|how|your|the\s+(?:list\s+of\s+)?(?:things|capabilities)))",
    re.IGNORECASE,
)



def requests_data_values(question: str) -> bool:
    """
    True when the wording asks for data VALUES — a quantity ("how many",
    "top 10") or an instruction to produce rows ("show me", "list the").

    The two regexes above are this module's escalation signals; this is the
    same test exposed for the `@schema-exploration` mode, which answers the
    schema part of such a question and must say plainly that no data was
    fetched (schema_exploration/service.py). One definition, so the two
    features cannot drift on what counts as "asking for data".
    """
    q = question or ""
    return bool(_DATA_REQUEST_RE.search(q) or _FETCH_DATA_RE.search(q))


# ─────────────────────────────────────────────────────────────────────────────
# Results
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ModelAttempt:
    """One model's attempt. `error` is a short diagnostic, never raw output."""

    contract: Optional[IntentContract]
    validation: str          # valid | retried_valid | invalid | timeout | unavailable
    latency_ms: int
    model: str
    error: str = ""


@dataclass
class IntentDecision:
    contract: IntentContract
    source: str                                   # lightweight | verifier | fallback
    escalation_reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    lightweight: Optional[ModelAttempt] = None
    verifier: Optional[ModelAttempt] = None
    clarification_reason: str = ""
    prompt_version: str = PROMPT_VERSION
    diagnostic_id: str = ""

    def to_state(self) -> dict[str, Any]:
        """The graph-state update this decision produces."""
        c = self.contract
        update: dict[str, Any] = {
            # Legacy label for every existing consumer (frontend stage label,
            # narrative focus, reasoning trace, chat_messages.intent).
            "intent":                 to_legacy_intent(c),
            "intent_reason":          "; ".join(c.evidence) or f"{self.source} classification",
            "route":                  c.route,
            "relation":               c.relation,
            "intent_contract":        c.model_dump(),
            "intent_source":          self.source,
            # Provenance for chat_messages (see NLQueryState). These were
            # computed on every turn and only ever reached log_fields(), so
            # they were gone the moment the log line rotated.
            "intent_escalations":     list(self.escalation_reasons),
            "intent_notes":           list(self.notes),
            "intent_prompt_version":  self.prompt_version,
            "intent_diagnostic_id":   self.diagnostic_id,
            "clarification_question": c.clarification_question or "",
            "clarification_reason":   self.clarification_reason if c.route == "clarification_required" else "",
            "result_operation":       c.result_operation or "",
        }
        if c.route == "previous_result_action" and c.result_operation == "export":
            update["export_format"] = EXPORT_FORMAT_BY_ACTION.get(c.presentation_action, "pdf")
        return update

    def log_fields(self) -> dict[str, Any]:
        """Operational attributes only — no question text, history, or evidence."""
        lw, vf = self.lightweight, self.verifier
        return {
            "route": self.contract.route,
            "relation": self.contract.relation,
            "source": self.source,
            "escalations": ",".join(self.escalation_reasons) or "-",
            "notes": ",".join(self.notes) or "-",
            "light": f"{lw.model}:{lw.validation}:{lw.latency_ms}ms" if lw else "-",
            "verifier": f"{vf.model}:{vf.validation}:{vf.latency_ms}ms" if vf else "-",
            "prompt": self.prompt_version,
        }


# ─────────────────────────────────────────────────────────────────────────────
# Parsing
# ─────────────────────────────────────────────────────────────────────────────

def parse_contract(raw: str) -> tuple[Optional[IntentContract], str]:
    """
    Validate a model reply against the contract. Returns (contract, "") or
    (None, short_error). Tolerates markdown fences and prose around the JSON,
    because not every provider honours constrained decoding.
    """
    text = _FENCE_RE.sub("", (raw or "").strip()).strip()
    if not text:
        return None, "empty output"
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None, "no JSON object in output"
        text = text[start : end + 1]
    try:
        return IntentContract.model_validate_json(text), ""
    except ValidationError as exc:
        parts = [
            f"{'.'.join(str(p) for p in e.get('loc', ())) or 'output'}: {e.get('msg', '')}"
            for e in exc.errors()[:3]
        ]
        return None, "; ".join(parts)[:300]


def _content_text(response: Any) -> str:
    content = getattr(response, "content", "")
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content or "")


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# ─────────────────────────────────────────────────────────────────────────────
# Lightweight model
# ─────────────────────────────────────────────────────────────────────────────

async def run_lightweight(*, user_input: str, tenant_id: str, db: Any, get_chat: GetChat) -> ModelAttempt:
    model = settings.intent_model
    budget = float(settings.intent_timeout_seconds)
    started = time.perf_counter()
    try:
        llm = await resolve_model(get_chat, stage="lightweight",
            # Settings modal "Intent classifier" choice wins when set
            # (app/core/llm_stages.py); otherwise unchanged.
            model_stage="intent_classifier",
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.0,
            num_predict=settings.intent_max_tokens,
            format=model_output_schema(),
            # Which provider runs the small classifier — see
            # settings.intent_prefer_local for why this stopped being a constant.
            prefer_local=settings.intent_prefer_local,
            model_override=model,
            # num_ctx caps the KV cache — see settings.intent_num_ctx for the
            # measured out-of-memory refusal this prevents.
            extra_kwargs=ollama_only_options(settings.intent_prefer_local),
            timeout_seconds=budget,
        )
        messages: list[BaseMessage] = [
            SystemMessage(content=LIGHTWEIGHT_SYSTEM_PROMPT),
            HumanMessage(content=user_input),
        ]
        # ainvoke, not astream: the output is ~100 tokens, and asyncio.wait_for
        # cancelling the call is what enforces the latency budget.
        raw = _content_text(await invoke_model(llm, messages, timeout=budget, stage="lightweight"))
        contract, error = parse_contract(raw)
        emit("model_validation", stage="lightweight", attempt=1, contract=contract, error=error)
        if contract is not None:
            return ModelAttempt(contract, "valid", _elapsed_ms(started), model)

        # ONE controlled retry (plan §11): show the model its rejected output
        # and the exact validation error. Retrying the identical prompt at
        # temperature 0 would reproduce the identical failure.
        remaining = budget - (time.perf_counter() - started)
        if remaining < 1.0:
            return ModelAttempt(None, "invalid", _elapsed_ms(started), model, error)
        retry = messages + [
            AIMessage(content=raw[:600]),
            HumanMessage(content=RETRY_INSTRUCTION.format(error=error)),
        ]
        raw = _content_text(await invoke_model(llm, retry, timeout=remaining, stage="lightweight", attempt=2))
        contract, error = parse_contract(raw)
        emit("model_validation", stage="lightweight", attempt=2, contract=contract, error=error)
        if contract is not None:
            return ModelAttempt(contract, "retried_valid", _elapsed_ms(started), model)
        return ModelAttempt(None, "invalid", _elapsed_ms(started), model, error)
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        return ModelAttempt(None, "timeout", _elapsed_ms(started), model, "timeout")
    except Exception as exc:
        logger.warning("Lightweight intent model %s unavailable (%s: %s)", model, type(exc).__name__, str(exc)[:200])
        return ModelAttempt(None, "unavailable", _elapsed_ms(started), model, type(exc).__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Normalisation and escalation policy
# ─────────────────────────────────────────────────────────────────────────────

# Question wording that CANNOT be satisfied by a single stored row.
#
# Deterministic on purpose. This decides whether a scalar previous result can
# answer a follow-up, and the whole point of the guard below is that it is
# arithmetic rather than judgement - handing the decision back to a model is
# what produced the misroute in the first place.
_MULTI_ROW_TERMS = (
    "list", "all ", "each", "every", "break", "down by", "per ",
    "group", "rank", "top ", "bottom ", "least", "most", "compare",
    "trend", "over time", "them", "those", "which ones", "who are",
    "sort", "order by", "distribution",
    # A time series is many rows by definition. MEASURED (M8T4): "Show the
    # monthly count of present days in 2023." was answered from a one-row
    # HOLIDAY_COUNT result because none of the words above appeared.
    "monthly", "weekly", "daily", "yearly", "quarterly", "per month", "by month",
)


def needs_multiple_rows(question: str) -> bool:
    """
    Does the question ask for something a one-row result cannot hold?

    Used only to REROUTE toward a real query, never to block one, so a false
    positive costs a query that returns the right answer anyway while a false
    negative reads an answer out of rows that do not contain it. The asymmetry
    is why the term list is permissive.
    """
    q = (question or '').lower()
    return any(t in q for t in _MULTI_ROW_TERMS)


# ─────────────────────────────────────────────────────────────────────────────
# normalize(): ranked rules, not last-write-wins
# ─────────────────────────────────────────────────────────────────────────────
#
# WHY THIS SHAPE. normalize() used to be one ~220-line function in which nine
# rules mutated a shared `updates` dict in sequence. A later rule could silently
# overwrite an earlier one's decision while the notes recorded BOTH — the shape
# of a live bug (a forced relation came back as the model's label, and
# context_policy handed SQL generation the abandoned topic's SQL). A
# `relation_settled` flag and a `_rerouted_relation()` helper existed only to
# patch individual collisions after the fact.
#
# Now each rule is a small PURE function of the original contract plus the
# conversation facts, returning explicit Decisions. One driver resolves them:
#
#   * a higher RANK always beats a lower one, and the loser is recorded as an
#     `overridden:<note>` note, so "why did this turn get this relation?" shows
#     every rule that had an opinion;
#   * two rules of the SAME rank wanting DIFFERENT values is a CONFLICT: it is
#     recorded as `normalize_conflict:<field>` and escalated to the verifier,
#     instead of the last writer winning silently.
#
# Rules never read each other's output, which is what makes collisions
# impossible to hide: there is no shared mutable state for one rule to clobber.


class Rank(IntEnum):
    """Precedence of a normalisation rule — LOWER value wins."""
    FACT       = 1   # certain from the conversation: there is no history
    WORDING    = 2   # the message's own words: "forget that", "sorry, I meant"
    ANSWERING  = 3   # the message answers the assistant's own question (heuristic)
    CONCRETE   = 4   # the model's concrete previous_filters answer beats its label
    RESULT_FIT = 5   # the stored result cannot answer this — run a real query


@dataclass(frozen=True)
class NormalizeFacts:
    """Read-only inputs every rule sees. `contract` is the ORIGINAL model output."""
    contract: IntentContract
    has_history: bool
    previous_result: PreviousResultMeta
    answering_clarification: bool
    question: str
    previous_question: str


@dataclass(frozen=True)
class Decision:
    """One rule's opinion about one contract field."""
    field: str
    value: Any
    rank: Rank
    # Recorded when this decision WINS and changed something. None when the rule
    # only CONFIRMS the model's value — it still claims the field at its rank (so
    # a lower-ranked rule cannot override it), it just has nothing to report.
    note: Optional[str] = None


_REROUTE_NOTE_SUFFIX = "_rerouted_to_sql"


def _rule_no_history(f: NormalizeFacts) -> list[Decision]:
    """
    With no history there is nothing to follow up on or correct — and no earlier
    restriction to keep or drop. Both benchmarked 3B models labelled standalone
    first questions as dependent.
    """
    if f.has_history:
        return []
    c = f.contract
    out = [Decision("relation", "new_topic", Rank.FACT,
                    None if c.relation == "new_topic" else "relation_forced_new_topic")]
    if c.previous_filters is not None:
        # A stray keep/drop here is noise, not a decision; clearing it is certain,
        # so it never reaches the consistency check as a contradiction.
        out.append(Decision("previous_filters", None, Rank.FACT, "previous_filters_cleared_no_history"))
    return out


def _rule_stray_result_operation(f: NormalizeFacts) -> list[Decision]:
    """
    `result_operation` means something ONLY on previous_result_action. On any
    other route a value is a leftover, never a decision — so it is cleared here,
    with certainty, instead of being sent to the verifier as a contradiction.

    MEASURED (intent-v6, multi-turn set): 15 of 50 turns escalated on exactly
    this. In all 15 the small model's route was sql_query and correct, the stray
    value was "answer", and the verifier confirmed sql_query every time — 15
    verifier calls carrying no information. Worse, once summoned the verifier
    re-decided the RELATION as well, and overturned a correct follow_up to
    new_topic in five of those turns (C006, M10T2, ...): the alarm was not just
    wasted, it caused the follow-up-context-lost errors. An earlier comment held
    that a stray value signals doubt between re-rendering and re-querying; the
    measurement contradicts it, 15 for 15.
    """
    c = f.contract
    if c.route != "previous_result_action" and c.result_operation is not None:
        return [Decision("result_operation", None, Rank.FACT, "result_operation_cleared_off_route")]
    return []


def _rule_correction_names_new_data(f: NormalizeFacts) -> list[Decision]:
    """
    A correction that NAMES what was wanted is a query, not a clarification.

    MEASURED (C040): "sorry, I wanted early departures not late arrivals" was
    routed clarification_required — the assistant asked a question back at a
    message that had just said exactly what to run. Deliberately narrow: only a
    clarification_required is rescued, and only when the message names
    something ("no I meant" alone names nothing and stays a clarification).

    Registered BEFORE _rule_wording_markers: if a topic-switch marker fires in
    the same message the two disagree at WORDING rank, which is escalated; the
    registration order only decides what is shown until the verifier answers,
    and keeps that interim value identical to the pre-refactor output.
    """
    c = f.contract
    if c.route != "clarification_required" or not correction_names_new_data(f.question):
        return []
    relation = "correction" if f.has_history else "new_topic"
    return [
        Decision("route", "sql_query", Rank.WORDING, "correction_with_new_data_rerouted_to_sql"),
        Decision("relation", relation, Rank.WORDING),
    ]


def _rule_wording_markers(f: NormalizeFacts) -> list[Decision]:
    """
    WORDING states the relation more reliably than a 3B model infers it.

    MEASURED on the 65-case gold set: the lightweight model never predicted a
    correction or a topic change at all, collapsing both into follow-up labels.
    Topic-switch markers are tested first: they are start-anchored and more
    specific ("forget that", "never mind"), while a correction marker can appear
    anywhere in the sentence.
    """
    if not f.has_history:
        return []
    c = f.contract
    if topic_switch_marker(f.question):
        return [Decision("relation", "new_topic", Rank.WORDING,
                         None if c.relation == "new_topic" else "relation_forced_new_topic_marker")]
    if correction_marker(f.question):
        return [Decision("relation", "correction", Rank.WORDING,
                         None if c.relation == "correction" else "relation_forced_correction_marker")]
    return []


# A personal pronoun: someone the question does not name. Deliberately NOT
# history.has_context_reference, which also matches it/this/that/they and
# "how many did" — wording common in genuinely new questions, too broad to
# force anything with. "they/them/their" are left out for the same reason:
# they usually refer to a population inside the question itself.
_PERSONAL_PRONOUN_RE = re.compile(r"\b(?:he|him|his|she|her|hers|himself|herself)\b", re.I)

# Capitalised words that are not names, so they cannot make a question "name
# its own person" (months, weekdays and their abbreviations).
_CALENDAR_WORDS = frozenset(
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec "
    "monday tuesday wednesday thursday friday saturday sunday mon tue tues wed thu thur thurs fri sat sun".split()
)
_EMPLOYEE_CODE_RE = re.compile(
    r"\b(?:employee|emp|person|staff)\s*(?:code|id|no\.?|number|#)?\s*[:#]?\s*[A-Za-z]*\d{3,}", re.I)


def _names_its_own_person(question: str) -> bool:
    """
    Whether the question itself names who its pronoun means.

    "Did Rafi submit his leave?" or "employee 000472's grade and his division"
    are complete on their own; forcing them into the resolver would only make
    it restate them. Lexical, so deliberately one-sided: a capitalised word
    after the first is TREATED as a name (all-caps such as PM/HR and calendar
    words excepted). A false "named" leaves the classifier's own label in place,
    which is exactly the behaviour before this rule existed.
    """
    if _EMPLOYEE_CODE_RE.search(question):
        return True
    tokens = re.findall(r"[A-Za-z][A-Za-z'’\-]*", question)
    return any(
        tok[0].isupper() and not tok.isupper()
        and tok.casefold().rstrip(".") not in _CALENDAR_WORDS
        for tok in tokens[1:]
    )


def _rule_personal_pronoun(f: NormalizeFacts) -> list[Decision]:
    """
    A data question about "he"/"she" cannot stand alone when there is history.

    MEASURED (2026-11-02, ORBHRM): after two turns about Ashiqur Rahman Ashik
    (000472), "How many days did he stay after 7:00 PM from Feb 1, 2024, to Dec
    31, 2024." was labelled new_topic by the lightweight classifier. A new topic
    gets NO history (context_policy) and skips question_resolver, so SQL
    generation saw "he" with nobody to resolve it to — and copied the only
    employee code in its prompt, the example in the PYACSLOG.EMPLCODE annotation
    ('000030000000000'). It answered, confidently, for employee 000030.

    Every existing check guards the OPPOSITE mistake (a dependency claimed
    without evidence, see _rule_filters_dropped and the unproven-dependency
    escalation); nothing questioned an independent label on a pronoun question.

    Forcing follow_up hands the turn to question_resolver, which rewrites "he"
    as the person from history — or ASKS when the history does not say who. That
    is the safe direction: the failure mode is a clarification, never a number
    for the wrong person. Skipped when the user's own words start something new
    or correct an answer (those markers decide at the same rank) and when the
    question names its own person.
    """
    c = f.contract
    if (not f.has_history or c.route != "sql_query"
            or c.relation not in INDEPENDENT_RELATIONS
            or not _PERSONAL_PRONOUN_RE.search(f.question)
            or topic_switch_marker(f.question) or correction_marker(f.question)
            or _names_its_own_person(f.question)):
        return []
    return [Decision("relation", "follow_up", Rank.WORDING, "relation_forced_follow_up_personal_pronoun")]


def _rule_answering_clarification(f: NormalizeFacts) -> list[Decision]:
    """
    The previous turn ASKED this user a question and this message answers it.
    It cannot be a new topic: labelled one, context_policy drops the whole
    exchange and SQL generation is handed a fragment ("May 2023") with no idea
    what to compute, so the assistant asks again and the pair can loop.

    Ranked BELOW wording: looks_like_an_answer() is a heuristic, and a message
    that says "forget that, how many holidays in March?" has ignored the
    question and started something new — its own words decide.
    """
    if not f.answering_clarification:
        return []
    if f.contract.relation in INDEPENDENT_RELATIONS:
        return [Decision("relation", "follow_up", Rank.ANSWERING,
                         "relation_forced_follow_up_answering_clarification")]
    # Already dependent: CONFIRM it at this rank. Without the claim, the
    # lower-ranked filters-dropped rule could still flip it to new_topic.
    # MEASURED (M8T2 "by division, for May 2023" answering "compare
    # attendance?"): the model said follow_up correctly, also said drop, and
    # the drop rule stranded the answer from the question it completes.
    return [Decision("relation", f.contract.relation, Rank.ANSWERING)]


def _rule_filters_dropped(f: NormalizeFacts) -> list[Decision]:
    """
    The model's answer to the CONCRETE question outranks its own abstract label.

    MEASURED on the live failure ("details of employee 000041" -> "give me
    distribution of active and resigned employees"): the same 3B said a
    dependent relation AND previous_filters=drop in ONE reply. The label was
    wrong, the concrete answer right, and the SQL inherited the employee filter.

    ONE DIRECTION ONLY: "drop" -> new_topic is the safe way round (its failure
    mode strands a follow-up, which surfaces as a clarification). "keep" ->
    dependent would re-inject history into a question the model called
    self-contained — a silently wrong number, the very bug this exists to stop.
    """
    c = f.contract
    # An explicit reference can retain the earlier measure while dropping one
    # restriction ("what about all employees in June?"). The resolver handles
    # that field-level change; forcing new_topic here would discard the measure.
    if (f.has_history and c.previous_filters == "drop"
            and c.relation in DEPENDENT_RELATIONS
            and not has_context_reference(f.question)):
        return [Decision("relation", "new_topic", Rank.CONCRETE, FILTERS_DROPPED_NOTE)]
    return []


def _rule_result_fit(f: NormalizeFacts) -> list[Decision]:
    """
    previous_result_action/answer is rerouted to a real query when the stored
    result cannot contain the answer:

      too large   "which district is highest?" over hundreds of rows is a SQL
                  question, not a reading exercise for a model;
      too small   MEASURED: C011/C018/C019/C023 answered from a SINGLE-ROW result
                  ("break that down", "list them", "and the least?"). Gated on
                  multi-row WORDING, since one row legitimately answers a question
                  about that row;
      wrong rows  MEASURED: C041 "how many employees in total?" against a
                  HOLIDAYS result, C037 "same for the whole year" against May
                  only — the right SIZE, about the wrong thing.

    The two size checks are mirror images; wrong-rows is skipped when too-small
    already fired, so one turn never records two notes for the same decision.
    Rerouting needlessly costs one query that still returns the right answer;
    failing to reroute reports a number the rows do not contain.

    `question` defaults to "", which makes too-small and wrong-rows inert —
    run_lightweight's own normalize() call does not have the bare question;
    classify_turn re-normalises WITH it.
    """
    c, pr = f.contract, f.previous_result
    if not (c.route == "previous_result_action" and c.result_operation == "answer" and pr.available):
        return []
    notes: list[str] = []
    # Saved rows are an explicit scope, not the default meaning of follow_up.
    # RESULT_FIT also keeps the dependent relation when rerouting to SQL.
    ordinary_followup = f.question and not explicitly_scopes_saved_result(f.question)
    # With in-memory SQL over the previous result enabled, the numbers are
    # computed by an engine rather than read by a model, so the two limits that
    # existed only for a READING model relax: the size budget becomes the
    # in-memory cap, and arithmetic no longer forces a re-query.
    inmemory = settings.previous_result_inmemory_enabled
    max_rows = settings.previous_result_inmemory_max_rows if inmemory else settings.result_answer_max_rows
    if pr.row_count > max_rows:
        notes.append("answer_result_too_large" + _REROUTE_NOTE_SUFFIX)
    too_small = pr.row_count <= 1 and needs_multiple_rows(f.question)
    if too_small:
        notes.append("answer_result_too_small" + _REROUTE_NOTE_SUFFIX)
    if not too_small:
        why = result_cannot_answer(f.question, columns=pr.columns,
                                   previous_question=f.previous_question,
                                   row_count=pr.row_count, allow_arithmetic=inmemory)
        if why:
            notes.append("answer_" + why + _REROUTE_NOTE_SUFFIX)
    if ordinary_followup and not notes:
        notes.append("answer_fresh_query" + _REROUTE_NOTE_SUFFIX)
    out: list[Decision] = []
    for note in notes:
        out += [Decision("route", "sql_query", Rank.RESULT_FIT, note),
                Decision("result_operation", None, Rank.RESULT_FIT),
                Decision("presentation_action", "none", Rank.RESULT_FIT)]
    return out


# Evaluation order is ALSO the tie-break within one rank (first registered wins
# until the verifier settles the conflict). Precedence itself comes from Rank.
_RULES: tuple[Callable[[NormalizeFacts], list[Decision]], ...] = (
    _rule_no_history,
    _rule_stray_result_operation,
    _rule_correction_names_new_data,
    _rule_wording_markers,
    _rule_personal_pronoun,
    _rule_answering_clarification,
    _rule_filters_dropped,
    _rule_result_fit,
)


def _rerouted_relation(f: NormalizeFacts, claimed: bool, route_won_by: Optional[Decision]) -> list[Decision]:
    """
    The relation a turn carries when a RESULT_FIT rule rerouted it to SQL.

    A relation some higher-ranked rule already decided wins automatically (it
    outranks RESULT_FIT). Otherwise a dependent label is kept as it is, and an
    independent one becomes follow_up: needing the earlier result to make sense
    of the question means the turn was never independent.

    Depends on the RESOLVED route, so it runs as a second pass — the only rule
    that does, and the reason the driver is two-pass rather than one.
    """
    if (route_won_by is None or route_won_by.rank != Rank.RESULT_FIT or claimed
            or not f.has_history or f.contract.relation not in INDEPENDENT_RELATIONS):
        return []
    return [Decision("relation", "follow_up", Rank.RESULT_FIT)]


def _resolve(decisions: list[Decision]) -> tuple[dict[str, Decision], list[str], list[str], list[str]]:
    """
    -> (winner per field, winner notes, overridden notes, conflict notes).

    Per field, the best (lowest) rank wins. Several decisions at that rank that
    agree are fine (and all their notes are kept); disagreeing ones are a
    conflict — the first registered is used and the conflict is reported.
    """
    by_field: dict[str, list[Decision]] = {}
    for d in decisions:
        by_field.setdefault(d.field, []).append(d)
    winners: dict[str, Decision] = {}
    conflicts: list[str] = []
    for fld, ds in by_field.items():
        best = min(d.rank for d in ds)
        top = [d for d in ds if d.rank == best]
        winners[fld] = top[0]
        if len({repr(d.value) for d in top}) > 1:
            conflicts.append(f"normalize_conflict:{fld}")
    won, overridden = [], []
    for d in decisions:
        w = winners[d.field]
        if d.note is None:
            continue
        if d.rank == w.rank and d.value == w.value:
            if d.note not in won:
                won.append(d.note)
        elif f"overridden:{d.note}" not in overridden:
            overridden.append(f"overridden:{d.note}")
    return winners, won, overridden, conflicts


def normalize(
    contract: IntentContract, *, has_history: bool, previous_result: PreviousResultMeta,
    answering_clarification: bool = False,
    question: str = "",
    previous_question: str = "",
) -> tuple[IntentContract, list[str]]:
    """
    Fix what code can decide with certainty, so the verifier is reserved for
    genuine judgement calls. Returns the corrected contract and its notes:

      <note>                       a rule that won and changed the contract
      overridden:<note>            a rule outranked by a higher one
      normalize_conflict:<field>   two equal-rank rules disagreed (escalated)
    """
    f = NormalizeFacts(contract, has_history, previous_result,
                       answering_clarification, question, previous_question)
    decisions = [d for rule in _RULES for d in rule(f)]
    winners, _, _, _ = _resolve(decisions)
    decisions += _rerouted_relation(f, claimed="relation" in winners,
                                    route_won_by=winners.get("route"))
    winners, won, overridden, conflicts = _resolve(decisions)

    updates = {fld: d.value for fld, d in winners.items() if getattr(contract, fld) != d.value}
    notes = won + overridden + conflicts
    normalized = contract.model_copy(update=updates) if updates else contract
    if normalized.route == "previous_result_action" and question:
        from app.modules.nl_query.agent.nodes.export_detector import detect_export_format
        chart_requested = bool(re.search(r"\b(?:chart|plot|graph|visuali[sz]e)\b", question, re.I))
        export_requested = bool(detect_export_format(question))
        if normalized.result_operation == "export" and chart_requested and not export_requested:
            normalized = normalized.model_copy(update={"result_operation": "rerender"})
            notes.append("result_operation_chart_not_export")
        elif normalized.result_operation == "rerender" and not chart_requested:
            if re.search(r"\b(?:how many|number of|count)\s+(?:\w+\s+){0,2}rows?\b", question, re.I):
                normalized = normalized.model_copy(update={"result_operation": "answer"})
                notes.append("result_operation_row_metadata_answer")
            else:
                normalized = normalized.model_copy(update={"route": "sql_query", "result_operation": None})
                notes.append("result_operation_no_chart_fresh_sql")
    if (normalized.presentation_action == "none" and question
            and normalized.route in ("sql_query", "previous_result_action")):
        # The export detector already owns the format vocabulary. The routing
        # model only decides whether saved rows are reused; it need not emit a
        # second, coupled presentation label.
        from app.modules.nl_query.agent.nodes.export_detector import detect_export_format
        action = "none"
        if normalized.route == "previous_result_action" and normalized.result_operation == "rerender":
            action = "chart"
        elif normalized.result_operation != "answer":
            fmt = detect_export_format(question)
            if fmt:
                action = {"pdf": "export_pdf", "excel": "export_excel", "csv": "export_csv"}.get(
                    fmt.split(",", 1)[0], "none")
            elif re.search(r"\b(?:chart|plot|graph|visuali[sz]e)\b", question, re.I):
                action = "chart"
        if action != "none":
            normalized = normalized.model_copy(update={"presentation_action": action})
            notes.append("presentation_action_derived")
    emit("normalization", before=contract, after=normalized, updates=updates, notes=notes,
         question=question, previous_question=previous_question,
         has_history=has_history, answering_clarification=answering_clarification,
         previous_result=previous_result,
         rules=[{"field": d.field, "value": d.value, "rank": d.rank.name, "note": d.note} for d in decisions],
         winners={name: {"value": d.value, "rank": d.rank.name, "note": d.note} for name, d in winners.items()})
    return normalized, notes


def _escalate_relations() -> frozenset[str]:
    return frozenset(r.strip() for r in settings.intent_escalate_relations.split(",") if r.strip())


def escalation_reasons(
    contract: IntentContract,
    *,
    previous_result: PreviousResultMeta,
    export_format_hint: str,
    question: str = "",
    has_history: bool = False,
    notes: Sequence[str] = (),
    asks_for_value: Optional[bool] = None,
) -> list[str]:
    """
    Observable risk signals (plan §7.1), as stable codes.

    `notes` are normalize()'s own notes for this contract: an override that
    resolved a genuine disagreement between two of the model's answers is
    itself a signal worth a second look (see FILTER_DISAGREEMENT).
    """
    reasons = [f"inconsistent:{code}"
               for code in consistency_issues(contract, has_history=has_history)]

    if settings.intent_escalate_on_filter_disagreement and FILTERS_DROPPED_NOTE in notes:
        reasons.append(FILTER_DISAGREEMENT)

    # Two equal-rank normalisation rules wanted different values for one field.
    # The driver picked one so the turn has a decision, but that pick is a
    # tie-break, not a judgement — the verifier makes the judgement.
    reasons += [n for n in notes if n.startswith("normalize_conflict:")]

    # SQL-vs-schema / SQL-vs-conversation confusion is the costliest silent
    # error (plan §12 treats it as critical), so a value request on a non-data
    # route is double-checked rather than trusted.
    #
    # `asks_for_value` is a MODEL judgement, supplied by classify_turn and made
    # only when the model already chose a non-data route. It replaced two word
    # lists that tried to enumerate "ways of asking for a value":
    #
    #     how many | how much | count of | number of | total | sum of | average |
    #     avg | highest | lowest | top N | bottom N          (_DATA_REQUEST_RE)
    #     ^(show|list|give|display|fetch|pull|bring|get)      (_FETCH_DATA_RE)
    #
    # MEASURED IN PRODUCTION (2026-10-07): "What is the population of Uganda"
    # matched neither. No escalation fired, the verifier never ran, the 3B's
    # schema_exploration stood, and the user got a dump of all 62 annotated
    # tables. "how many people are in Bangladesh?" — same question shape — DID
    # match, escalated, and was corrected. The difference was one word.
    #
    # That set is OPEN (population, revenue, GDP, price, balance, headcount) and
    # every miss is silent, which is why enumeration is structurally wrong HERE
    # while it stays correct for the whole-message detectors in deterministic.py.
    #
    # None means "no judgement available" — not False. The signal is simply
    # absent, exactly as when the old regex did not match, so an outage costs
    # what it always cost.
    if asks_for_value and contract.route in ("schema_exploration", "conversational"):
        reasons.append(f"suspect:data_request_on_{contract.route}")

    if contract.route == "previous_result_action" and not previous_result.available:
        reasons.append("no_previous_result")

    if contract.route == "clarification_required":
        # Asking the user costs a round trip; confirm before doing it. Both
        # benchmarked 3B models asked for clarification on clear corrections.
        reasons.append("model_requested_clarification")

    if contract.relation in _escalate_relations():
        reasons.append(f"cautious_relation:{contract.relation}")

    # Deterministic detectors vs the model. Since the front-desk split, an
    # export phrase the heuristic was NOT certain about reaches the classifier
    # on purpose, and "export the previous result" (previous_result_action /
    # export) is a legitimate answer. What still contradicts the detector is
    # reusing the previous result for something OTHER than an export while the
    # message clearly asks for a file.
    if (export_format_hint and contract.route == "previous_result_action"
            and contract.result_operation != "export"):
        reasons.append("disagreement:export_needs_fresh_data")
    if not export_format_hint and contract.presentation_action.startswith("export_"):
        reasons.append("disagreement:export_not_requested")

    return reasons


def candidate_routes(
    light: Optional[IntentContract], reasons: Sequence[str], previous_result: PreviousResultMeta,
) -> list[str]:
    """
    The routes the verifier may choose from (plan §7.2). Always includes the
    lightweight model's own route and clarification_required; adds only the
    alternatives each escalation reason makes plausible.
    """
    candidates: list[str] = []
    if light is not None:
        candidates.append(light.route)
    else:
        # Nothing usable from the small model: open the common routes. Four is
        # one more than the plan's "two or three", accepted only in this case.
        candidates += ["sql_query", "schema_exploration", "conversational"]

    for reason in reasons:
        if reason.startswith("disagreement:"):
            candidates += ["sql_query", "previous_result_action"]
        elif reason.startswith("inconsistent:"):
            if light is not None and light.result_operation is not None:
                candidates.append("previous_result_action")
            candidates.append("sql_query")
        else:   # no_previous_result, model_requested_clarification, cautious_relation:*
            candidates.append("sql_query")

    candidates.append("clarification_required")
    if not previous_result.available:
        candidates = [c for c in candidates if c != "previous_result_action"]
    return list(dict.fromkeys(candidates))


# ─────────────────────────────────────────────────────────────────────────────
# Verifier
# ─────────────────────────────────────────────────────────────────────────────

def build_verifier_input(
    user_input: str, light: Optional[IntentContract], reasons: Sequence[str], candidates: Sequence[str],
) -> str:
    light_json = light.model_dump_json() if light is not None else "unavailable"
    return (
        f"{user_input}\n"
        f"<lightweight_classification>{escape(light_json)}</lightweight_classification>\n"
        f"<review_reason>{escape(', '.join(reasons))}</review_reason>\n"
        f"<allowed_routes>{', '.join(candidates)}</allowed_routes>"
    )


def drop_route_irrelevant_fields(contract: IntentContract) -> IntentContract:
    """
    VERIFIER ONLY. `result_operation` means something only on the
    previous_result_action route; on any other route it is a leftover, not a
    decision. Measured: llama3.1:8b verified "tell me about <name>" correctly as
    sql_query/new_topic but also emitted result_operation="rerender", and the
    consistency check threw that correct decision away on every run — the user
    got "your question is unclear".

    Not applied to the lightweight model: there a stray result_operation can
    mean the model was torn between re-rendering and re-querying, which is
    exactly the kind of doubt that should reach the verifier.
    """
    if contract.route == "previous_result_action" or contract.result_operation is None:
        return contract
    return contract.model_copy(update={"result_operation": None})


async def run_verifier(
    *,
    user_input: str,
    light: Optional[IntentContract],
    reasons: Sequence[str],
    candidates: Sequence[str],
    has_history: bool,
    previous_result: PreviousResultMeta,
    tenant_id: str,
    db: Any,
    get_chat: GetChat,
    answering_clarification: bool = False,
) -> ModelAttempt:
    started = time.perf_counter()
    model = "tenant-narrative"
    budget = float(settings.intent_verifier_timeout_seconds)
    try:
        llm = await resolve_model(get_chat, stage="verifier",
            model_stage="intent_verifier",      # Settings modal choice, if any
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.0,
            num_predict=settings.intent_verifier_max_tokens,
            format=model_output_schema(candidates),
            reasoning_effort="medium",
            timeout_seconds=budget,
        )
        model = getattr(llm, "model_name", None) or getattr(llm, "model", None) or model
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        return ModelAttempt(None, "timeout", _elapsed_ms(started), str(model), "timeout")
    except Exception as exc:
        logger.warning("Intent verifier unavailable (%s: %s)", type(exc).__name__, str(exc)[:200])
        return ModelAttempt(None, "unavailable", _elapsed_ms(started), str(model), type(exc).__name__)

    messages: list[BaseMessage] = [
        SystemMessage(content=VERIFIER_SYSTEM_PROMPT),
        HumanMessage(content=build_verifier_input(user_input, light, reasons, candidates)),
    ]
    first_failure: tuple[str, str] | None = None
    # One repair attempt, sharing the original 60-second budget. An empty cloud
    # completion is not a classification; give the verifier its validation error
    # while there is time, then retain the existing safe fallback if it still fails.
    for attempt in (1, 2):
        remaining = budget - (time.perf_counter() - started)
        if remaining < 1.0:
            status, error = first_failure or ("timeout", "budget exhausted")
            return ModelAttempt(None, status, _elapsed_ms(started), str(model), error)
        try:
            raw = _content_text(await invoke_model(
                llm, messages, timeout=remaining, stage="verifier", attempt=attempt,
            ))
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            status, error = first_failure or ("timeout", "timeout")
            return ModelAttempt(None, status, _elapsed_ms(started), str(model), error)
        except Exception as exc:
            logger.warning("Intent verifier attempt %d unavailable (%s: %s)",
                           attempt, type(exc).__name__, str(exc)[:200])
            if attempt == 2:
                status, error = first_failure or ("unavailable", type(exc).__name__)
                return ModelAttempt(None, status, _elapsed_ms(started), str(model), error)
            failure_status = "unavailable"
            error = "no response"
            raw = ""
        else:
            failure_status = "invalid"
            contract, error = parse_contract(raw)
            emit("model_validation", stage="verifier", attempt=attempt, contract=contract, error=error)
            if contract is not None:
                contract, _ = normalize(
                    contract, has_history=has_history, previous_result=previous_result,
                    answering_clarification=answering_clarification,
                )
                contract = drop_route_irrelevant_fields(contract)

                # The verifier gets no benefit of the doubt: candidate and
                # state checks apply equally to its first answer and its retry.
                if contract.route not in candidates:
                    error = "route outside candidates"
                    emit("verifier_rejected", attempt=attempt, reason=error,
                         contract=contract, candidates=candidates)
                elif issues := consistency_issues(contract, has_history=has_history):
                    error = "inconsistent output"
                    emit("verifier_rejected", attempt=attempt, reason=error,
                         contract=contract, issues=issues)
                elif contract.route == "previous_result_action" and not previous_result.available:
                    error = "no previous result"
                    emit("verifier_rejected", attempt=attempt, reason=error, contract=contract)
                else:
                    return ModelAttempt(contract, "valid" if attempt == 1 else "retried_valid",
                                        _elapsed_ms(started), str(model))
        if attempt == 1:
            first_failure = (failure_status, error)
            emit("model_retry", stage="verifier", reason=error)
            if raw:
                messages.append(AIMessage(content=raw[:600]))
            messages.append(HumanMessage(content=RETRY_INSTRUCTION.format(error=error)))
        else:
            return ModelAttempt(None, "invalid", _elapsed_ms(started), str(model), error)


# ─────────────────────────────────────────────────────────────────────────────
# Orchestration
# ─────────────────────────────────────────────────────────────────────────────

@trace_classification
async def classify_turn(
    *,
    question: str,
    messages: Sequence[BaseMessage],
    previous_result: PreviousResultMeta,
    tenant_id: str,
    db: Any,
    glossary_terms: Sequence[str] = (),
    export_format_hint: str = "",
    get_chat: Optional[GetChat] = None,
) -> IntentDecision:
    if get_chat is None:
        from app.core.llm_factory import get_chat as factory_get_chat
        get_chat = factory_get_chat

    has_history = len(messages) > 0
    # Prefer the persisted clarification route, with narrow compatibility for
    # older conversational data-detail questions. Only answer fragments force
    # dependence; a new question can still start its own topic.
    answering_clarification = awaiting_clarification(messages) and looks_like_an_answer(question)
    user_input = build_classifier_input(
        question=question,
        messages=messages,
        previous_result=previous_result,
        glossary_terms=glossary_terms,
        max_turns=settings.intent_history_turns,
        user_chars=settings.intent_history_user_chars,
        summary_chars=settings.intent_history_summary_chars,
    )
    emit("classifier_context", assembled_input=user_input, question_chars=len(question),
         current_turn_clipped=len(" ".join(question.split())) > settings.intent_history_user_chars,
         has_history=has_history, answering_clarification=answering_clarification,
         history_turn_limit=settings.intent_history_turns,
         user_char_limit=settings.intent_history_user_chars, summary_char_limit=settings.intent_history_summary_chars,
         model=settings.intent_model, prefer_local=settings.intent_prefer_local,
         previous_result_engine="duckdb" if settings.previous_result_inmemory_enabled else "narrative",
         previous_result_max_rows=settings.previous_result_inmemory_max_rows)

    # The most recent question the USER asked, for the stored-result guards in
    # normalize(). Read from messages rather than routed through the classifier
    # prompt: it is a fact about the conversation, not something a model decides.
    previous_question = ""
    for _m in reversed(list(messages)):
        if isinstance(_m, HumanMessage) and str(_m.content).strip():
            previous_question = str(_m.content).strip()
            break

    light = await run_lightweight(user_input=user_input, tenant_id=tenant_id, db=db, get_chat=get_chat)
    notes: list[str] = []
    asks_for_value: Optional[bool] = None
    if light.contract is not None:
        light.contract, notes = normalize(
            light.contract, has_history=has_history, previous_result=previous_result,
            answering_clarification=answering_clarification, question=question,
            previous_question=previous_question,
        )
    # A timed-out lightweight model must not leave the verifier free to call a
    # factual follow-up chit-chat. The same independent value guard used for a
    # non-data lightweight decision also protects this saved-result fallback.
    if ((light.contract is None and has_history and previous_result.available)
            or (light.contract is not None and light.contract.route in ("schema_exploration", "conversational"))):
        from app.modules.nl_query.intent.conversational_gate import asks_for_a_value
        asks_for_value = await asks_for_a_value(
            question=question, tenant_id=tenant_id, db=db, get_chat=get_chat,
            conversation_context=user_input,
        )
    if light.contract is None:
        reasons = [f"lightweight_{light.validation}"]
    else:
        reasons = escalation_reasons(
            light.contract, previous_result=previous_result,
            export_format_hint=export_format_hint, question=question,
            has_history=has_history, notes=notes, asks_for_value=asks_for_value,
        )
        # Consistent JSON can still invent a dependency merely because both
        # questions concern HR. Ask the existing verifier to judge RELATION
        # when there is no reference wording or pending clarification answer.
        # This is review, not a regex override of implicit follow-ups.
        if (has_history and light.contract.route == "sql_query"
                and light.contract.relation == "follow_up"
                and not answering_clarification and not has_context_reference(question)):
            reasons.append("cautious_relation:unproven_dependency")
        if not reasons:
            return _finish(IntentDecision(light.contract, "lightweight", [], notes, light))

    candidates = candidate_routes(light.contract, reasons, previous_result)
    if asks_for_value is True:
        candidates = [route for route in candidates if route not in ("conversational", "schema_exploration")]
        if (previous_result.available and explicitly_scopes_saved_result(question)
                and "previous_result_action" not in candidates):
            candidates.append("previous_result_action")
        notes.append("value_request_constrained_routes")
    emit("escalation", lightweight=light, reasons=reasons, candidates=candidates, notes=notes)
    verifier = await run_verifier(
        user_input=user_input, light=light.contract, reasons=reasons, candidates=candidates,
        has_history=has_history, previous_result=previous_result,
        tenant_id=tenant_id, db=db, get_chat=get_chat,
        answering_clarification=answering_clarification,
    )

    if verifier.contract is not None:
        # THE VERIFIER DECIDES WHAT IT WAS ASKED. When no escalation reason is
        # about the relation, the small model's relation and previous_filters
        # stand and only the verifier's ROUTE is taken.
        #
        # MEASURED (intent-v6): in five follow-up-context-lost errors the small
        # model labelled the turn follow_up CORRECTLY, a route-level alarm
        # summoned the verifier, and the verifier — never asked about the
        # relation — overturned it to new_topic, stripping the follow-up of the
        # history it needed ("do the same for 2022", "what about holidays
        # instead?"). This applies the rule this function already states below
        # ("the verifier's job is the ROUTE") to the relation the model chose,
        # not only to relations a marker forced.
        if light.contract is not None and not any(_is_relation_reason(r) for r in reasons):
            verifier.contract = verifier.contract.model_copy(update={
                "relation": light.contract.relation,
                "previous_filters": light.contract.previous_filters,
            })
        # RE-NORMALIZE. normalize() fixes what code can decide with certainty, so
        # it must be the LAST word, not the first.
        #
        # MEASURED: forcing relation=correction/topic_switch is exactly what
        # TRIGGERS escalation (settings.intent_escalate_relations is literally
        # "correction,topic_switch"), so a deterministic decision summoned the
        # verifier and was then silently overwritten by it - C005 and C039 came
        # back `refinement` and C042 `new_topic` while the marker had fired
        # correctly. The verifier's job is the ROUTE; wording settles the
        # relation.
        verifier.contract, verifier_notes = normalize(
            verifier.contract, has_history=has_history, previous_result=previous_result,
            answering_clarification=answering_clarification, question=question,
            previous_question=previous_question,
        )
        decision = IntentDecision(verifier.contract, "verifier", reasons,
                                  notes + verifier_notes, light, verifier)
        if verifier.contract.route == "clarification_required":
            decision.clarification_reason = "no_previous_result" if "no_previous_result" in reasons else "ambiguous"
        return _finish(decision)

    # This new review doubts only the dependency, not the already-valid SQL
    # route. Empty/invalid reviewer output must not turn a complete question
    # into a processing clarification. Keep the original validated contract;
    # mandatory question resolution still fails closed on missing context.
    if (light.contract is not None and reasons == ["cautious_relation:unproven_dependency"]):
        return _finish(IntentDecision(light.contract, "lightweight_unverified", reasons,
                                      notes + ["dependency_review_failed_used_lightweight"], light, verifier))

    # The verifier could not run (outage, rate limit, timeout) — as opposed to
    # running and returning something invalid. See salvage_without_verifier.
    if verifier.validation in ("unavailable", "timeout") and light.contract is not None:
        salvaged = salvage_without_verifier(light.contract, reasons)
        if salvaged is not None:
            contract, note = salvaged
            decision = IntentDecision(contract, "lightweight_unverified", reasons, notes + [note], light, verifier)
            if contract.route == "clarification_required":
                decision.clarification_reason = "ambiguous"
            return _finish(decision)

    # No trustworthy decision. Ask; never guess — but say WHY honestly: when the
    # verifier was merely unavailable the user's wording was not the problem,
    # and the generic "your question is unclear" text blamed them for an outage.
    if light.contract is None:
        reason = "classifier_unavailable"
    elif verifier.validation in ("unavailable", "timeout"):
        reason = "verifier_unavailable"
    else:
        reason = "ambiguous"
    return _finish(IntentDecision(
        clarification_contract(has_history=has_history), "fallback", reasons, notes, light, verifier,
        clarification_reason=reason,
    ))


# Escalations about the RELATION label only. The route itself was not in doubt.
_RELATION_ONLY_PREFIX = "cautious_relation:"


def _is_relation_reason(reason: str) -> bool:
    """Does this escalation reason question the RELATION (not just the route)?"""
    return (reason.startswith(_RELATION_ONLY_PREFIX)
            or reason == "inconsistent:previous_filters_keep_on_new_topic"
            or reason == "normalize_conflict:relation")


def salvage_without_verifier(
    light: IntentContract, reasons: Sequence[str],
) -> Optional[tuple[IntentContract, str]]:
    """
    What can still be trusted when the verifier could not be reached.

    MEASURED MOTIVATION: with the tenant's narrative model rate-limited (429),
    every escalated turn fell back to a generic clarification — including
    person lookups the small model had routed CORRECTLY to sql_query, which
    were escalated only because it labelled the relation "correction". The
    user saw "your question is unclear" five times for perfectly clear
    questions.

    Salvaged, deliberately narrowly:
      * relation-only escalations — the route was never in question. The
        relation is kept, except "correction", which is neutralised to
        "follow_up": its only downstream effect is to tell SQL generation the
        previous answer was wrong, and asserting that without verification can
        mislead the next query, whereas "follow_up" keeps the same history
        without the accusation.
      * the small model asking for clarification (possibly also with a
        relation-only flag) — it gets its own, specific clarification question
        instead of the generic template.

    Anything else (contradictory output, a reuse with nothing to reuse,
    disagreement with a deterministic detector, a data question on a non-data
    route) still falls back to clarification: those are doubts about the
    ROUTE, which is exactly what the verifier exists to settle.
    """
    relation_only = [r for r in reasons if r.startswith(_RELATION_ONLY_PREFIX)]
    others = [r for r in reasons if not r.startswith(_RELATION_ONLY_PREFIX)]

    if not others and relation_only:
        if light.relation == "correction":
            return light.model_copy(update={"relation": "follow_up"}), "verifier_unavailable_correction_neutralised"
        return light, "verifier_unavailable_relation_unverified"

    if light.route == "clarification_required" and set(others) == {"model_requested_clarification"}:
        return light, "verifier_unavailable_used_lightweight_clarification"

    return None


def _finish(decision: IntentDecision) -> IntentDecision:
    logger.info("Intent decision | %s", " ".join(f"{k}={v}" for k, v in decision.log_fields().items()))
    return decision


# ─────────────────────────────────────────────────────────────────────────────
# Shadow mode (plan §16)
# ─────────────────────────────────────────────────────────────────────────────

# Strong references: asyncio only weakly references tasks, so a fire-and-forget
# task with no other reference can be garbage-collected mid-flight.
_SHADOW_TASKS: set[asyncio.Task] = set()


def schedule_shadow_classification(
    *,
    question: str,
    messages: Sequence[BaseMessage],
    glossary_terms: Sequence[str],
    export_format_hint: str,
    tenant_id: str,
    conversation_id: str,
    legacy_intent: str,
) -> None:
    """
    Run the structured classifier in the background and log its decision next
    to the legacy one. Never affects the turn: it cannot delay it (fire and
    forget), cannot fail it (all errors swallowed and logged), and uses its own
    DB session (an AsyncSession must never be shared across concurrent tasks).
    """
    task = asyncio.create_task(_run_shadow(
        question=question, messages=list(messages), glossary_terms=list(glossary_terms),
        export_format_hint=export_format_hint, tenant_id=tenant_id,
        conversation_id=conversation_id, legacy_intent=legacy_intent,
    ))
    _SHADOW_TASKS.add(task)
    task.add_done_callback(_SHADOW_TASKS.discard)


async def _run_shadow(
    *, question: str, messages: list[BaseMessage], glossary_terms: list[str], export_format_hint: str,
    tenant_id: str, conversation_id: str, legacy_intent: str,
) -> None:
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.previous_result import load_previous_result_meta

    try:
        async with AsyncSessionLocal() as db:
            meta = await load_previous_result_meta(conversation_id, db)
            decision = await classify_turn(
                question=question, messages=messages, previous_result=meta, tenant_id=tenant_id,
                db=db, glossary_terms=glossary_terms, export_format_hint=export_format_hint,
            )
        legacy_route = legacy_intent_to_route(legacy_intent) or "-"
        fields = decision.log_fields()
        logger.info(
            "Intent shadow | legacy_route=%s shadow_route=%s agree=%s %s",
            legacy_route, decision.contract.route, legacy_route == decision.contract.route,
            " ".join(f"{k}={v}" for k, v in fields.items() if k != "route"),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Intent shadow classification failed (%s: %s)", type(exc).__name__, str(exc)[:200])
