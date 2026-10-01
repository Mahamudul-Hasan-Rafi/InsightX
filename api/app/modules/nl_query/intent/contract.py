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

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

# Bump whenever prompts.py or this contract changes meaning. Recorded with every
# decision so shadow logs and benchmark results are attributable to a version.
PROMPT_VERSION = "intent-v4"   # v2: named records; v3: verifier parity; v4: answering a clarification

Route = Literal[
    "sql_query",
    "schema_exploration",
    "previous_result_action",
    "conversational",
    "clarification_required",
]
Relation = Literal["new_topic", "continuation", "refinement", "correction", "topic_switch"]
AnalyticalOperation = Literal["retrieval", "aggregation", "trend", "comparison", "anomaly"]
PresentationAction = Literal["chart", "export_pdf", "export_excel", "export_csv", "none"]
ResultOperation = Literal["rerender", "export", "answer"]
# The 9 vizTypes the backend can actually build (visualization_builder.py). The
# other 3 in VISUALIZATION_SPEC.md have no producer, so offering them would let
# the model request a chart nothing can draw.
ChartType = Literal[
    "kpi_card", "pie_chart", "bar_chart", "stacked_bar_chart", "line_chart",
    "scatter_plot", "pivot_table", "map", "data_table",
]

ROUTES: tuple[str, ...] = get_args(Route)
RELATIONS: tuple[str, ...] = get_args(Relation)

MAX_EVIDENCE_ITEMS = 3
MAX_EVIDENCE_CHARS = 200
MAX_CLARIFICATION_CHARS = 300

# Relations that mean "this turn does not build on the previous one".
INDEPENDENT_RELATIONS = frozenset({"new_topic", "topic_switch"})
# Relations that mean "this turn needs the previous turn to be understood".
DEPENDENT_RELATIONS = frozenset({"continuation", "refinement", "correction"})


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
    chart_type: Optional[ChartType] = None
    result_operation: Optional[ResultOperation] = None
    requires_clarification: bool = False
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
    @field_validator("result_operation", "chart_type", mode="before")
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

    # "No value" is an explicit enum member "none", NOT `anyOf [enum, null]`.
    # Measured on llama3.2:3b against this deployment's Ollama: with the
    # nullable form the model filled result_operation with a real operation
    # even for "hey there" and for SQL questions, because under constrained
    # decoding an enum string is the path of least resistance. Making "none" a
    # first-class choice turns omission into a deliberate selection.
    props["result_operation"] = {"type": "string", "enum": [*get_args(ResultOperation), "none"]}
    props["chart_type"] = {"type": "string", "enum": [*get_args(ChartType), "none"]}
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


def consistency_issues(contract: IntentContract) -> list[str]:
    """
    Cross-field rules the schema cannot express. Any issue is an escalation
    signal (plan §7.1: "the output contains incompatible fields").

    Returned as stable codes, not prose, so they can be logged and counted
    without ever including user text.
    """
    issues: list[str] = []
    is_clarification = contract.route == "clarification_required"

    if contract.requires_clarification != is_clarification:
        issues.append("clarification_flag_mismatch")

    if contract.route == "previous_result_action":
        if contract.result_operation is None:
            issues.append("previous_result_without_operation")
    elif contract.result_operation is not None:
        issues.append("result_operation_outside_previous_result")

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

    if contract.chart_type is not None and contract.presentation_action != "chart":
        issues.append("chart_type_without_chart")

    return issues


def clarification_contract(*, has_history: bool) -> IntentContract:
    """The terminal fallback: ask, never guess (plan §2.6)."""
    return IntentContract(
        route="clarification_required",
        relation="continuation" if has_history else "new_topic",
        requires_clarification=True,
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
