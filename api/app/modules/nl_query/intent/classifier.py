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
     small candidate set of routes (candidate_routes).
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
from typing import Any, Awaitable, Callable, Optional, Sequence
from xml.sax.saxutils import escape

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import ValidationError

from app.core.config import settings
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
    looks_like_an_answer,
)
from app.modules.nl_query.intent.prompts import (
    LIGHTWEIGHT_SYSTEM_PROMPT,
    RETRY_INSTRUCTION,
    VERIFIER_SYSTEM_PROMPT,
)

logger = logging.getLogger(__name__)

GetChat = Callable[..., Awaitable[Any]]

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)

# Wording that asks for data VALUES. On a schema_exploration or conversational
# route it is a strong sign of a silent misroute. Measured live: granite4.1:3b
# routed "switching gears, how many nominees are registered?" to
# schema_exploration — valid, consistent, and wrong, so nothing else escalated
# it, and the user would have received a table listing instead of a count.
# Quantity words only: generic verbs like "show" also open schema questions.
_DATA_REQUEST_RE = re.compile(
    r"\b(how\s+many|how\s+much|count\s+of|number\s+of|total|sum\s+of|average|avg|"
    r"highest|lowest|top\s+\d+|bottom\s+\d+)\b",
    re.IGNORECASE,
)

# "show me attendance", "list the employees", "pull last month's leave" — an
# instruction to PRODUCE data, with no quantity word for _DATA_REQUEST_RE to
# catch. Anchored at the start so "can you show me what you can do" (a genuine
# capability question) does not match.
_FETCH_DATA_RE = re.compile(
    r"^(?:please\s+|now\s+|ok(?:ay)?,?\s+)*"
    r"(?:show|list|give|display|fetch|pull|bring|get)\b"
    r"(?!\s+(?:me\s+)?(?:what|how|your|the\s+(?:list\s+of\s+)?(?:things|capabilities)))",
    re.IGNORECASE,
)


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
        llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.0,
            num_predict=settings.intent_max_tokens,
            format=model_output_schema(),
            # Always the LOCAL Ollama host, whatever the tenant's narrative
            # provider — see settings.intent_model.
            prefer_local=True,
            model_override=model,
            # num_ctx caps the KV cache — see settings.intent_num_ctx for the
            # measured out-of-memory refusal this prevents.
            extra_kwargs={"keep_alive": settings.intent_keep_alive, "num_ctx": settings.intent_num_ctx},
        )
        messages: list[BaseMessage] = [
            SystemMessage(content=LIGHTWEIGHT_SYSTEM_PROMPT),
            HumanMessage(content=user_input),
        ]
        # ainvoke, not astream: the output is ~100 tokens, and asyncio.wait_for
        # cancelling the call is what enforces the latency budget.
        raw = _content_text(await asyncio.wait_for(llm.ainvoke(messages), timeout=budget))
        contract, error = parse_contract(raw)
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
        raw = _content_text(await asyncio.wait_for(llm.ainvoke(retry), timeout=remaining))
        contract, error = parse_contract(raw)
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


def normalize(
    contract: IntentContract, *, has_history: bool, previous_result: PreviousResultMeta,
    answering_clarification: bool = False,
    question: str = "",
    previous_question: str = "",
) -> tuple[IntentContract, list[str]]:
    """
    Fix what code can decide with certainty, so the verifier is reserved for
    genuine judgement calls. Each fix is recorded as a note for the shadow log.
    """
    updates: dict[str, Any] = {}
    notes: list[str] = []

    # True once the relation has been settled DETERMINISTICALLY — by the absence
    # of history, by the message answering the assistant's own question, or by a
    # wording marker. Such a relation must survive the reroute guards further
    # down; see _rerouted_relation().
    relation_settled = False

    # With no history there is nothing to continue, refine or correct. Both
    # benchmarked models labelled standalone first questions "continuation".
    if not has_history and contract.relation != "new_topic":
        updates["relation"] = "new_topic"
        notes.append("relation_forced_new_topic")
        relation_settled = True

    # The previous turn ASKED this user a question and this message answers it
    # (intent/history.awaiting_clarification + looks_like_an_answer). It cannot
    # be a new topic: labelled one, context_policy drops the whole exchange and
    # SQL generation is handed a fragment — "May 2023" with no idea what to
    # compute — so the assistant asks again, and the pair can loop.
    if answering_clarification and contract.relation in INDEPENDENT_RELATIONS:
        updates["relation"] = "refinement"
        notes.append("relation_forced_refinement_answering_clarification")
        relation_settled = True

    # WORDING states the relation more reliably than a 3B model infers it.
    #
    # MEASURED on the 65-case intent gold set: the lightweight model never
    # predicted `correction` or `topic_switch` at all, collapsing both into
    # `refinement`/`continuation` - 5 relation errors of one shape. Worse,
    # settings.intent_escalate_relations is exactly "correction,topic_switch",
    # so the escalation built to double-check those two could never fire,
    # because the label that triggers it was never emitted.
    #
    # topic_switch is tested first: its markers are start-anchored and more
    # specific ("forget that", "never mind"), while a correction marker can
    # appear anywhere in the sentence.
    if has_history and topic_switch_marker(question):
        relation_settled = True
        if contract.relation != "topic_switch":
            updates["relation"] = "topic_switch"
            notes.append("relation_forced_topic_switch_marker")
    elif has_history and correction_marker(question):
        relation_settled = True
        if contract.relation != "correction":
            updates["relation"] = "correction"
            notes.append("relation_forced_correction_marker")

    def _rerouted_relation() -> str:
        """
        The relation to carry when a previous_result_action is rerouted to a real
        query by one of the guards below.

        A relation already settled deterministically WINS: those signals come
        from the message's own wording, which outranks this fallback. Reading
        `contract.relation` here instead is what silently undid the forcing above
        — measured: a forced `topic_switch` came back `refinement`, so
        context_policy handed SQL generation the abandoned topic's SQL, the exact
        leak it exists to prevent, and `escalation_reasons` (which reads the
        normalised relation) then skipped the correction/topic_switch
        double-check precisely when two signals disagreed.

        Otherwise a dependent relation is kept as-is — the follow-up still builds
        on the prior turn — and an independent one becomes `continuation`, since
        needing the earlier context to resolve the question means the turn was
        never independent.
        """
        current = updates.get("relation", contract.relation)
        if relation_settled or current in DEPENDENT_RELATIONS:
            return current
        return "continuation" if has_history else "new_topic"

    # requires_clarification duplicates the route; the route is authoritative.
    wants_clarification = contract.route == "clarification_required"
    if contract.requires_clarification != wants_clarification:
        updates["requires_clarification"] = wants_clarification
        notes.append("clarification_flag_synced")

    # A correction that NAMES what was wanted is a query, not a clarification.
    #
    # MEASURED (C040): "sorry, I wanted early departures not late arrivals" was
    # routed clarification_required - the assistant asked a question back at a
    # message that had just told it exactly what to run. The relation was already
    # being forced to `correction` by the marker above; the ROUTE was what got
    # lost, which is why fixing the relation alone did not fix the case.
    #
    # Placed AFTER the requires_clarification sync above, which reads
    # contract.route and would otherwise leave the flag set while the route moved
    # - so the flag is cleared explicitly here.
    #
    # Deliberately narrow: it only ever rescues a clarification_required, and only
    # when the message names something. "no I meant" and "no, I wanted that" name
    # nothing and remain clarifications, which is correct - there is nothing to
    # query.
    if (
        contract.route == "clarification_required"
        and correction_names_new_data(question)
    ):
        updates.update(route="sql_query", requires_clarification=False,
                       relation="correction" if has_history else "new_topic")
        notes.append("correction_with_new_data_rerouted_to_sql")

    # A chart type without a chart request carries no meaning; drop it.
    if contract.chart_type is not None and contract.presentation_action != "chart":
        updates["chart_type"] = None
        notes.append("chart_type_dropped")

    # "Which district is highest?" over hundreds of rows is a SQL question, not
    # a reading exercise for a model — route it to SQL generation instead.
    if (
        contract.route == "previous_result_action"
        and contract.result_operation == "answer"
        and previous_result.available
        and previous_result.row_count > settings.result_answer_max_rows
    ):
        updates.update(route="sql_query", result_operation=None, presentation_action="none",
                       relation=_rerouted_relation())
        notes.append("answer_result_too_large_rerouted_to_sql")

    # ...and the mirror image: a result too SMALL to contain the answer.
    #
    # MEASURED on eval/datasets/intent_gold.jsonl, structured variant: C011,
    # C018, C019 and C023 were all routed to previous_result_action/answer with
    # a SINGLE-ROW stored result - 'break that down by division' against one
    # count, 'list them' against a count of 6, 'and the least?' against the
    # single maximum. None is readable out of one row. Four of the nine route
    # errors in that run were this one shape.
    #
    # Gated on multi-row WORDING, not on row_count alone: a one-row result
    # legitimately answers a question about that row ('what is their
    # designation?'). Rerouting needlessly costs one query and still returns a
    # correct answer; failing to reroute reports a number the rows do not
    # contain. The guard is deliberately biased toward rerouting.
    #
    # `question` defaults to empty, which makes this inert. run_lightweight's
    # own normalize() call has only the compact history string, not the bare
    # question, and does not pass it - classify_turn re-normalizes the same
    # contract WITH the question, so the structured path still gets the guard.
    if (
        contract.route == "previous_result_action"
        and contract.result_operation == "answer"
        and previous_result.available
        and previous_result.row_count <= 1
        and needs_multiple_rows(question)
    ):
        updates.update(route="sql_query", result_operation=None,
                       presentation_action="none",
                       relation=_rerouted_relation())
        notes.append("answer_result_too_small_rerouted_to_sql")

    # ...and the stored result may simply be about something else.
    #
    # MEASURED: two route errors were the DANGEROUS direction - reusing a stored
    # result for a question it cannot answer, which returns a confident number
    # computed from the wrong rows and raises nothing.
    #
    #   C041  "how many employees are there in total?"   result columns ["HOLIDAYS"]
    #   C037  "same for the whole year"                  result ["LATE"], May only
    #
    # Distinct from the row_count guard above: both of those results are the right
    # SIZE. See result_cannot_answer() for why one signal cannot cover both - C037
    # names no noun, C041 names no new period.
    #
    # Skipped when the guard above already rerouted, so one turn cannot append two
    # contradictory notes for the same decision.
    if (
        contract.route == "previous_result_action"
        and contract.result_operation == "answer"
        and previous_result.available
        and "answer_result_too_small_rerouted_to_sql" not in notes
    ):
        why = result_cannot_answer(
            question, columns=previous_result.columns,
            previous_question=previous_question,
        )
        if why:
            updates.update(route="sql_query", result_operation=None,
                           presentation_action="none",
                           relation=_rerouted_relation())
            notes.append("answer_" + why + "_rerouted_to_sql")

    return (contract.model_copy(update=updates) if updates else contract), notes


def _escalate_relations() -> frozenset[str]:
    return frozenset(r.strip() for r in settings.intent_escalate_relations.split(",") if r.strip())


def escalation_reasons(
    contract: IntentContract,
    *,
    previous_result: PreviousResultMeta,
    export_format_hint: str,
    question: str = "",
) -> list[str]:
    """Observable risk signals (plan §7.1), as stable codes."""
    reasons = [f"inconsistent:{code}" for code in consistency_issues(contract)]

    # SQL-vs-schema / SQL-vs-conversation confusion is the costliest silent
    # error (plan §12 treats it as critical), so a value request on a non-data
    # route is double-checked rather than trusted.
    if contract.route in ("schema_exploration", "conversational") and _DATA_REQUEST_RE.search(question or ""):
        reasons.append(f"suspect:data_request_on_{contract.route}")

    # A bare instruction to produce data — "show me attendance", "list the
    # employees" — carries no quantity word, so the check above misses it.
    # Measured, and this is why it matters: "show me attendance" was routed
    # conversational, and that path (which runs no query) answered with an
    # invented markdown table of employees, IDs and dates. Anything that asks
    # to SEE data belongs on a data route or on a clarification, never on
    # chit-chat.
    if contract.route == "conversational" and _FETCH_DATA_RE.match((question or "").strip()):
        reasons.append("suspect:fetch_request_on_conversational")

    if contract.route == "previous_result_action" and not previous_result.available:
        reasons.append("no_previous_result")

    if contract.route == "clarification_required":
        # Asking the user costs a round trip; confirm before doing it. Both
        # benchmarked 3B models asked for clarification on clear corrections.
        reasons.append("model_requested_clarification")

    if contract.relation in _escalate_relations():
        reasons.append(f"cautious_relation:{contract.relation}")

    # Deterministic detectors vs the model. export_detector only lets a turn
    # through to classification when it is NOT a pure export of the prior
    # result, and its regex covers every export word the app supports.
    if export_format_hint and contract.route == "previous_result_action":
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
    try:
        llm = await get_chat(
            purpose="narrative",
            tenant_id=tenant_id,
            db=db,
            temperature=0.0,
            num_predict=settings.intent_verifier_max_tokens,
            format=model_output_schema(candidates),
            reasoning_effort="medium",
        )
        model = getattr(llm, "model_name", None) or getattr(llm, "model", None) or model
        raw = _content_text(await asyncio.wait_for(
            llm.ainvoke([
                SystemMessage(content=VERIFIER_SYSTEM_PROMPT),
                HumanMessage(content=build_verifier_input(user_input, light, reasons, candidates)),
            ]),
            timeout=float(settings.intent_verifier_timeout_seconds),
        ))
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        return ModelAttempt(None, "timeout", _elapsed_ms(started), str(model), "timeout")
    except Exception as exc:
        logger.warning("Intent verifier unavailable (%s: %s)", type(exc).__name__, str(exc)[:200])
        return ModelAttempt(None, "unavailable", _elapsed_ms(started), str(model), type(exc).__name__)

    contract, error = parse_contract(raw)
    if contract is None:
        return ModelAttempt(None, "invalid", _elapsed_ms(started), str(model), error)
    contract, _ = normalize(
        contract, has_history=has_history, previous_result=previous_result,
        answering_clarification=answering_clarification,
    )
    contract = drop_route_irrelevant_fields(contract)

    # The verifier gets NO benefit of the doubt: a route outside its candidates,
    # a contradiction, or a previous-result action with nothing to act on is a
    # failed verification, and the turn falls back to clarification.
    if contract.route not in candidates:
        return ModelAttempt(None, "invalid", _elapsed_ms(started), str(model), "route outside candidates")
    if consistency_issues(contract):
        return ModelAttempt(None, "invalid", _elapsed_ms(started), str(model), "inconsistent output")
    if contract.route == "previous_result_action" and not previous_result.available:
        return ModelAttempt(None, "invalid", _elapsed_ms(started), str(model), "no previous result")
    return ModelAttempt(contract, "valid", _elapsed_ms(started), str(model))


# ─────────────────────────────────────────────────────────────────────────────
# Orchestration
# ─────────────────────────────────────────────────────────────────────────────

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
    # A fact, not a guess: the previous assistant turn's persisted route says
    # it asked a question, and this message reads as an answer rather than a
    # new question of its own.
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
    if light.contract is None:
        reasons = [f"lightweight_{light.validation}"]
    else:
        light.contract, notes = normalize(
            light.contract, has_history=has_history, previous_result=previous_result,
            answering_clarification=answering_clarification, question=question,
            previous_question=previous_question,
        )
        reasons = escalation_reasons(
            light.contract, previous_result=previous_result,
            export_format_hint=export_format_hint, question=question,
        )
        if not reasons:
            return _finish(IntentDecision(light.contract, "lightweight", [], notes, light))

    candidates = candidate_routes(light.contract, reasons, previous_result)
    verifier = await run_verifier(
        user_input=user_input, light=light.contract, reasons=reasons, candidates=candidates,
        has_history=has_history, previous_result=previous_result,
        tenant_id=tenant_id, db=db, get_chat=get_chat,
        answering_clarification=answering_clarification,
    )

    if verifier.contract is not None:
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
        "continuation": its only downstream effect is to tell SQL generation the
        previous answer was wrong, and asserting that without verification can
        mislead the next query, whereas "continuation" keeps the same history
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
            return light.model_copy(update={"relation": "continuation"}), "verifier_unavailable_correction_neutralised"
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
