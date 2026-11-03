"""
app/modules/nl_query/intent/contract.py
────────────────────────────────────────
The structured intent decision, as defined in INTENT_CLASSIFICATION_IMPLEMENTATION_PLAN.md §3.

WHY FOUR DIMENSIONS INSTEAD OF ONE LABEL
────────────────────────────────────────
The legacy classifier produced one label from a flat list in which "where does
this turn go?" (conversational vs data) was mixed with "what flavour of
analysis is it?" (aggregation vs trend vs comparison). Those are different
questions with different consumers, so they are separate fields here:

  route                   where the turn goes            -> graph routing
  relation                how it relates to prior turns  -> history policy
  analytical_operations   flavour of analysis            -> narrative focus
  presentation_action     chart / export requested       -> post-processing

`result_operation` extends the plan's contract: `previous_result_action` needs
to say WHICH operation to perform on the previous result (re-render, export, or
answer a question from its rows), otherwise "export that" and "which district
is highest?" would be indistinguishable to the router.

ONE SCHEMA, TWO USES
────────────────────
`IntentContract` is simultaneously:
  * the JSON Schema passed to Ollama's `format=` — constrained decoding, so the
    lightweight model physically cannot emit an unknown route or a missing
    field (see `model_output_schema`);
  * the Pydantic validator for whatever actually comes back — because
    constrained decoding is not available on every provider, and grammar-level
    constraints do not express cross-field rules.
Deriving both from one class means they can never drift apart.

Model-reported confidence is deliberately NOT part of the contract (plan §2.5):
a generative model's self-reported number is not a calibrated probability, and
the legacy classifier already demonstrated that by requesting one and never
being able to use it. Escalation is driven by observable signals instead.
"""

from __future__ import annotations

import copy
from typing import Annotated, Any, Literal, Optional, Sequence, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

# Bump whenever prompts.py or this contract changes meaning. Recorded with every
# decision so shadow logs and benchmark results are attributable to a version.
PROMPT_VERSION = "intent-v14"  # v14: <resolved_request>/<reference_words> input enrichment; v13: route/relation-focused model output; v12: Markdown headings

Route = Literal[
    "sql_query",
    "schema_exploration",
    "previous_result_action",
    "conversational",
    "clarification_required",
]
# THREE relations, because THREE is what anything downstream acts on.
#
# context_policy.sql_history_for() has only ever distinguished three cases:
# no history, the current topic's history, and that history with the last
# answer flagged as wrong. The five-way taxonomy that preceded this (intent-v5)
# asked the model to also separate new_topic from topic_switch and continuation
# from refinement — distinctions nothing consumed. Measured: 10 of 13 relation
# errors were inert for exactly that reason, and the one consequential side
# effect was a COST — `topic_switch` sat in intent_escalate_relations, so a
# label that changed no context still summoned the 30-second verifier.
#
#   new_topic    answerable on its own -> SQL generation gets NO history
#   follow_up    needs the earlier turn (its period, person, filter, table...)
#                -> the current topic's history, SQL included
#   correction   the user says the previous answer was wrong -> the same
#                history, with that answer flagged so it is not imitated
Relation = Literal["new_topic", "follow_up", "correction"]

# Labels written before intent-v6. They still exist in chat_messages.relation
# for every turn persisted earlier, and context_policy reads those back to find
# topic boundaries — so they are TRANSLATED wherever a relation is read, never
# rejected. canonical_relation() is the one place that mapping lives.
LEGACY_RELATIONS: dict[str, str] = {
    "topic_switch": "new_topic",
    "continuation": "follow_up",
    "refinement":   "follow_up",
}
AnalyticalOperation = Literal["retrieval", "aggregation", "trend", "comparison", "anomaly"]
PresentationAction = Literal["chart", "export_pdf", "export_excel", "export_csv", "none"]
ResultOperation = Literal["rerender", "export", "answer"]

# Does answering this turn require keeping the PREVIOUS turn's restrictions?
#
# MEASURED IN PRODUCTION: after several turns about employee 000041, "give me
# distribution of active and resigned employees" was labelled relation=
# continuation, so context_policy handed SQL generation the prior turn's SQL and
# the query inherited `WHERE PYEMPCDE = '000041'`. It returned one row - that
# employee's status - presented as the workforce distribution. The real answer is
# 336 RESIGNED / 164 ACTIVE / 6 ON HOLD / 3 TERMINATED / 2 NEW JOINED.
#
# Asked as the 5-way `relation` taxonomy the same 3B says "continuation" and
# cannot be separated from a genuine refinement. Asked as THIS question it
# answers correctly - measured on the live failure plus three control
# refinements, 4/4, on the local 3B and on the tenant verifier alike. The model
# always had the information; the abstraction was throwing it away.
#
# A concrete question about a consequence beats an abstract label about a
# category, and this is the only thing context_policy actually needs to decide.
PreviousFilters = Literal["keep", "drop"]

ROUTES: tuple[str, ...] = get_args(Route)
RELATIONS: tuple[str, ...] = get_args(Relation)

MAX_EVIDENCE_ITEMS = 3
MAX_EVIDENCE_CHARS = 200
MAX_CLARIFICATION_CHARS = 300

# Relations that mean "this turn does not build on the previous one".
# Legacy spellings included on purpose: these sets are consulted on STORED
# history (context_policy.segment_current_topic reads each earlier turn's
# persisted relation), and a conversation that began before intent-v6 still
# carries the old labels.
INDEPENDENT_RELATIONS = frozenset({"new_topic", "topic_switch"})
# Relations that mean "this turn needs the previous turn to be understood".
DEPENDENT_RELATIONS = frozenset({"follow_up", "correction", "continuation", "refinement"})


def canonical_relation(relation: Optional[str]) -> str:
    """
    The intent-v6 spelling of any relation label, old or new; "" when absent.

    Unknown labels pass through unchanged rather than being guessed at — a
    caller comparing against the three Relation values then simply finds no
    match, which is the same outcome an unrecognised label always had.
    """
    r = (relation or "").strip()
    return LEGACY_RELATIONS.get(r, r)


# Fields that existed before intent-v6; see IntentContract._accept_pre_v6_output.
_REMOVED_FIELDS = frozenset({"requires_clarification", "chart_type"})


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class IntentContract(BaseModel):
    """The structured decision. See the module docstring for the field roles."""

    model_config = ConfigDict(extra="forbid")

    route: Route
    relation: Relation
    analytical_operations: list[AnalyticalOperation] = Field(default_factory=list)
    presentation_action: PresentationAction = "none"
    result_operation: Optional[ResultOperation] = None
    previous_filters: Optional[PreviousFilters] = None
    # REMOVED in intent-v6, and why:
    #   requires_clarification  duplicated `route == "clarification_required"`;
    #                           normalize() overwrote it on every turn, so the
    #                           only thing it could ever do was disagree.
    #   chart_type              had no consumer. The chart actually drawn is
    #                           chosen by visualization_builder's own keyword
    #                           match on the question, never from this field.
    # Both cost the 3B model output tokens and each needed a sync rule plus a
    # consistency check that, run after the sync, could never fire.
    clarification_question: Optional[
        Annotated[str, StringConstraints(max_length=MAX_CLARIFICATION_CHARS)]
    ] = None
    evidence: list[Annotated[str, StringConstraints(max_length=MAX_EVIDENCE_CHARS)]] = Field(
        default_factory=list, max_length=MAX_EVIDENCE_ITEMS,
    )

    # Over-long free text is TRUNCATED rather than rejected. Evidence and the
    # clarification question are for review and display; failing an otherwise
    # correct routing decision because a string ran long would convert a
    # cosmetic overrun into an escalation or a clarification.
    @field_validator("evidence", mode="before")
    @classmethod
    def _bound_evidence(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return []
        items = [_clip(v, MAX_EVIDENCE_CHARS) for v in value if str(v).strip()]
        return items[:MAX_EVIDENCE_ITEMS]

    @field_validator("clarification_question", mode="before")
    @classmethod
    def _bound_clarification(cls, value: Any) -> Optional[str]:
        if value is None or not str(value).strip():
            return None
        return _clip(value, MAX_CLARIFICATION_CHARS)

    # The model-facing schema spells "no value" as the string "none" rather
    # than JSON null (see model_output_schema for why); normalise it here.
    # Tolerant input, strict output. A model that has not caught up with v6 (a
    # cloud verifier without constrained decoding, or a cached prompt) may still
    # emit an old relation or one of the two removed fields. Rejecting that
    # would turn a vocabulary lag into an escalation or a clarification for a
    # turn whose decision is otherwise fine, so the old relation is translated
    # and the removed fields are dropped. Every OTHER unknown key still fails
    # under extra="forbid".
    @model_validator(mode="before")
    @classmethod
    def _accept_pre_v6_output(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k not in _REMOVED_FIELDS}
            if isinstance(data.get("relation"), str):
                data["relation"] = canonical_relation(data["relation"])
        return data

    @field_validator("result_operation", "previous_filters", mode="before")
    @classmethod
    def _none_string_is_null(cls, value: Any) -> Any:
        if value is None or (isinstance(value, str) and value.strip().lower() in ("", "none", "null")):
            return None
        return value

    @field_validator("analytical_operations", mode="after")
    @classmethod
    def _dedupe_operations(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


def model_output_schema(routes: Optional[Sequence[str]] = None) -> dict[str, Any]:
    """
    JSON Schema handed to the model as its output format.

    Every key is REQUIRED here, even ones with Pydantic defaults. For a small
    model that makes output uniform (nulls are explicit, never silently
    omitted) and keeps the decoding grammar simple. Validation still accepts
    omissions, so a provider that ignores the schema is not penalised for them.

    `routes` narrows the route enum — used for the verifier, which may only
    choose among the candidates the escalation policy allowed (plan §7.2).
    """
    schema = copy.deepcopy(IntentContract.model_json_schema())
    _strip_titles(schema)
    schema.pop("description", None)   # the class docstring — noise to a model
    props = schema["properties"]

    # SQL planning and field-level context resolution own these decisions now.
    # Keep the fields on IntentContract for stored decisions/legacy callers, but
    # do not require the routing model to manufacture them on every turn.
    props.pop("analytical_operations", None)
    props.pop("previous_filters", None)
    props.pop("presentation_action", None)

    # "No value" is an explicit enum member "none", NOT `anyOf [enum, null]`.
    # Measured on llama3.2:3b against this deployment's Ollama: with the
    # nullable form the model filled result_operation with a real operation
    # even for "hey there" and for SQL questions, because under constrained
    # decoding an enum string is the path of least resistance. Making "none" a
    # first-class choice turns omission into a deliberate selection.
    props["result_operation"] = {"type": "string", "enum": [*get_args(ResultOperation), "none"]}
    props["clarification_question"] = {"type": "string", "maxLength": MAX_CLARIFICATION_CHARS}
    for p in props.values():
        p.pop("default", None)

    schema["required"] = list(props.keys())
    if routes:
        schema["properties"]["route"] = {"type": "string", "enum": list(dict.fromkeys(routes))}
    return schema


def _strip_titles(node: Any) -> None:
    """Pydantic adds cosmetic `title`s; they are prompt noise for a 3B model."""
    if isinstance(node, dict):
        node.pop("title", None)
        for child in node.values():
            _strip_titles(child)
    elif isinstance(node, list):
        for child in node:
            _strip_titles(child)


def consistency_issues(contract: IntentContract, *, has_history: bool = False) -> list[str]:
    """
    Cross-field rules the schema cannot express. Any issue is an escalation
    signal (plan §7.1: "the output contains incompatible fields").

    Returned as stable codes, not prose, so they can be logged and counted
    without ever including user text.

    `has_history` enables the one rule that depends on the conversation rather
    than on the contract alone (previous_filters vs relation, below).
    """
    issues: list[str] = []

    if contract.route == "previous_result_action" and contract.result_operation is None:
        issues.append("previous_result_without_operation")
    # A result_operation OFF previous_result_action is no longer an issue here:
    # normalize() clears it with certainty before this check ever runs (see
    # classifier._rule_stray_result_operation), so a check for it could only be
    # dead code that looks like protection.

    if contract.result_operation == "rerender" and contract.presentation_action != "chart":
        issues.append("rerender_without_chart")
    if contract.result_operation == "export" and not contract.presentation_action.startswith("export_"):
        issues.append("export_without_export_action")
    if contract.result_operation == "answer" and contract.presentation_action != "none":
        issues.append("answer_with_presentation_action")

    if contract.analytical_operations and contract.route in (
        "conversational", "schema_exploration", "clarification_required",
    ):
        issues.append("operations_on_non_data_route")

    # The model's two answers about the previous turn contradict each other:
    # "the earlier restriction still applies" (keep) yet "this question stands
    # alone" (new_topic). new_topic hands SQL generation NO history, so if keep
    # is the true answer the follow-up is stranded and its filter is guessed.
    # Which one is right is a judgement call - exactly the verifier's job.
    #
    # Only meaningful with history: with none there is no earlier restriction,
    # and normalize() clears previous_filters in that case anyway.
    if has_history and contract.previous_filters == "keep" and contract.relation == "new_topic":
        issues.append("previous_filters_keep_on_new_topic")

    return issues


def clarification_contract(*, has_history: bool) -> IntentContract:
    """The terminal fallback: ask, never guess (plan §2.6)."""
    return IntentContract(
        route="clarification_required",
        relation="follow_up" if has_history else "new_topic",
    )


# ── Legacy compatibility ─────────────────────────────────────────────────────
#
# `intent` (the legacy single label) is still consumed by: the frontend's
# pending-stage label, result_analyzer's narrative focus, the reasoning trace,
# chat_messages.intent, and the REST response. The contract is therefore
# projected onto a legacy label rather than every consumer being rewritten.

_LEGACY_SQL_INTENTS = frozenset({
    "data_retrieval", "aggregation", "trend_analysis", "comparison", "anomaly_detection",
})

# Order matters: the most specific analytical flavour wins the single label.
_OPERATION_TO_LEGACY = (
    ("anomaly", "anomaly_detection"),
    ("trend", "trend_analysis"),
    ("comparison", "comparison"),
    ("aggregation", "aggregation"),
    ("retrieval", "data_retrieval"),
)


def to_legacy_intent(contract: IntentContract) -> str:
    if contract.route == "sql_query":
        ops = set(contract.analytical_operations)
        for op, legacy in _OPERATION_TO_LEGACY:
            if op in ops:
                return legacy
        return "data_retrieval"
    if contract.route == "clarification_required":
        return "ambiguous"
    # schema_exploration, conversational, previous_result_action keep their name.
    return contract.route


def legacy_intent_to_route(intent: Optional[str]) -> Optional[str]:
    """Route for a stored legacy label — lets history show a route for old turns."""
    if not intent:
        return None
    if intent in _LEGACY_SQL_INTENTS:
        return "sql_query"
    if intent == "ambiguous":
        return "clarification_required"
    if intent in ("schema_exploration", "conversational", "previous_result_action"):
        return intent
    return None


EXPORT_FORMAT_BY_ACTION = {"export_pdf": "pdf", "export_excel": "excel", "export_csv": "csv"}
