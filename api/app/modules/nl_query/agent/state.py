"""
agent/state.py
──────────────
LangGraph shared state for the NL2SQL agent pipeline.

Every node receives the full state and returns a partial update dict.
LangGraph merges the update into the running state before calling the next node.

The `messages` field uses LangGraph's `add_messages` reducer so that each node
can append new messages without overwriting earlier ones.

SQL_INTENTS / CONVERSATIONAL_INTENTS are used by edges.py to route
after intent classification without repeating the string literals.
"""


from __future__ import annotations

from typing import Annotated, Any

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

# ── Intent routing sets (used by edges.py) ───────────────────────────────────

SQL_INTENTS: frozenset[str] = frozenset({
    "data_retrieval",
    "aggregation",
    "trend_analysis",
    "comparison",
    "anomaly_detection",
})

CONVERSATIONAL_INTENTS: frozenset[str] = frozenset({
    "schema_exploration",
    "conversational",
    "ambiguous",
})

# Max sql_generator <-> syntax_validator retry cycles before giving up.
# Single source of truth — edges.py uses it to decide "retry" vs "failed",
# syntax_validator.py uses it to know THIS failure is the terminal one (so it
# can set error_message), and sql_generator.py uses it only to format the
# "attempt N/MAX" text injected into the retry prompt.
MAX_SYNTAX_RETRIES: int = 3

# Max sql_generator <-> sql_executor retry cycles before giving up.
# Separate from MAX_SYNTAX_RETRIES on purpose: syntax_validator only catches
# grammar mistakes (sqlglot parsing) — a hallucinated-but-syntactically-valid
# column/table (e.g. a column name invented from the table's own name) sails
# straight through syntax validation and only fails once it hits the REAL
# database. That's a materially more expensive round trip (a live query
# against the target datasource, not a local parse), so this budget is kept
# smaller than the syntax one.
MAX_EXECUTION_RETRIES: int = 2

# V2 — how many times the semantic critic may send SQL back for revision.
#
# ONE, deliberately. Each critic round costs a full generate+review cycle, and
# measured p95 for a hard query is already ~60s+ on the cloud provider. A
# single revision captures the bulk of the benefit (the critic's issues are
# concrete and usually fixed in one pass) while bounding the worst case. This
# budget is INDEPENDENT of MAX_SYNTAX_RETRIES / MAX_EXECUTION_RETRIES so a
# semantic revision can never consume the budget those cycles rely on to
# recover from a genuinely broken query.
MAX_CRITIC_RETRIES: int = 1

# How many times a JOINED query that matched ZERO rows may be regenerated with
# a join hint (sql_executor.empty_join_hint). ONE: an empty result must stay
# reachable — plenty of questions genuinely have no matching rows — and a
# second empty answer is itself the evidence that the data, not the join, is
# what is empty. Its own counter, so this can never eat the budget the real
# error cycles rely on.
MAX_EMPTY_JOIN_RETRIES: int = 1

# How many times a query may be regenerated because it FILTERS or GROUPS on a
# column that is almost always NULL (column_quality). ONE: the alternative is
# named in the message, so a model that ignores it twice will ignore it three
# times, and some questions genuinely have no other column — those must still
# be answerable. Its own counter, so it cannot eat the syntax budget.
MAX_SPARSE_RETRIES: int = 1


# ── Agent state ───────────────────────────────────────────────────────────────

class NLQueryState(TypedDict):
    # ── Input ─────────────────────────────────────────────────────────────────
    question:      str
    datasource_id: str
    schema_name:   str
    tenant_id:     str
    user_id:       str
    # Table names this user's queries may touch (from table:{name}:read
    # client roles — see app/core/guards.py::get_allowed_tables()). None
    # means unrestricted (admin bypass). Consumed by table_selector_node
    # (scopes candidates before the LLM ever sees them) and
    # syntax_validator_node (hard gate on the actual generated SQL).
    allowed_tables: list[str] | None

    # Data-clearance grants held by the caller: {"confidential": bool,
    # "restricted": bool}, from guards.get_data_clearance(). Governs which
    # COLUMNS this caller may see and read, which is a different question from
    # allowed_tables above — and unlike every other guard in this app,
    # insightx-admin does NOT set either flag (see app/core/clearance.py).
    #
    # A plain dict of bools rather than a Clearance object for the same reason
    # allowed_tables is a list and not a set: LangGraph checkpoints this
    # TypedDict, so every value has to survive a JSON round-trip.
    # Clearance.from_state() rebuilds it at the nodes that need it.
    clearance: dict[str, bool]

    # ── Resolved runtime config (credentials, engine) ─────────────────────────
    db_config: dict[str, Any]

    # ── Intent classification ─────────────────────────────────────────────────
    # Legacy single label — still what the frontend, narrative focus, reasoning
    # trace and chat_messages.intent consume. Includes "previous_result_action"
    # for turns that reuse the previous result.
    intent:        str   # one of SQL_INTENTS | CONVERSATIONAL_INTENTS | previous_result_action
    intent_reason: str   # one-sentence explanation from the classifier

    # Structured decision (nl_query/intent/contract.py). Empty in legacy/shadow
    # mode unless a deterministic detector decided the turn; routing prefers
    # `route` when it is set and falls back to `intent` otherwise.
    route:                  str               # sql_query | schema_exploration | previous_result_action | conversational | clarification_required
    relation:               str               # new_topic | continuation | refinement | correction | topic_switch
    intent_contract:        dict[str, Any] | None
    intent_source:          str               # deterministic | lightweight | verifier | fallback | legacy
    clarification_question: str               # model-written question, used when it passes a sanity check
    clarification_reason:   str               # template key when no usable question exists
    result_operation:       str               # rerender | export | answer (previous_result_action only)

    # ── RAG context ───────────────────────────────────────────────────────────
    selected_tables:   list[str]
    schema_context:    str
    join_paths:        list[dict[str, Any]]
    few_shot_examples: str          # formatted block injected into SQL prompt
    # Business-term definitions the user explicitly attached via the chat
    # composer's "@" picker (M8 — Tools Glossary), pre-formatted the same
    # way as few_shot_examples above. Empty string when none were attached.
    # See app/modules/nl_query/agent/nodes/sql_generator.py and
    # app/modules/glossary/service.py's format_glossary_context().
    glossary_context:  str

    # ── SQL generation ────────────────────────────────────────────────────────
    generated_sql:   str
    sql_explanation: str
    retry_count:     int            # incremented by syntax_validator on failure

    # The EXACT model that generated the SQL for this turn — an Ollama tag
    # ("sqlcoder:7b") or an OpenRouter model id ("z-ai/glm-5.2"), whichever
    # the tenant's provider_sql resolves to right now.
    #
    # sql_generator_node already computes this (it needs the name for
    # model-specific prompt formatting) but used to keep it local, so the
    # chat/Socket.IO path had no way to read it back and left
    # nl_query_history.model_used NULL on every chat-originated row. The REST
    # path recorded it correctly, which is why the column looked populated
    # for some rows and not others. Publishing it here is what lets both
    # paths write the same value from one source of truth.
    sql_model:       str

    # ── Validation ────────────────────────────────────────────────────────────
    safety_passed: bool
    safety_reason: str
    syntax_passed: bool
    syntax_error:  str

    # ── Execution results ─────────────────────────────────────────────────────
    columns:   list[str]
    rows:      list[list[Any]]
    row_count: int
    exec_ms:   int
    execution_error:  str   # last real-DB execution error; cleared ("") on success
    exec_retry_count: int   # incremented by sql_executor on failure
    # A query that RAN FINE but matched zero rows while containing a JOIN:
    # the hint fed back to sql_generator, and its own small budget. Both are
    # rewritten on every execution, so a hint can never outlive its attempt.
    empty_result_hint:      str
    empty_join_retry_count: int
    # Regenerations spent because the SQL filtered a sparsely-populated column.
    sparse_retry_count: int

    # ── V2 — semantic critic (agent/nodes/semantic_critic.py) ────────────────
    # Reviews the generated SQL against the QUESTION (grain, unrequested
    # filters/joins, units, row limits) — the one check no other gate performs.
    # verdict: "pass" | "fail" | "skipped_simple" | "skipped_budget" | "skipped_error"
    # The skipped_* values are distinct on purpose: they let a scorecard tell
    # "the critic reviewed this and approved it" apart from "the critic never
    # ran", which are very different statements about a result's trustworthiness.
    # Set when the turn is a pure "show that as a <chart>" follow-up: the
    # previous result is re-rendered and the SQL pipeline is skipped entirely.
    viz_only: bool

    critic_verdict:     str
    critic_feedback:    str        # prose fed into the next sql_generator prompt
    critic_issues:      list[str]  # structured issues, for logging/telemetry
    critic_retry_count: int        # incremented by semantic_critic on failure

    # Visualization envelope matching VISUALIZATION_SPEC.md (vizType/title/data),
    # or None when there's nothing to visualize (empty result). Built by
    # visualization_node from the real columns/rows above — see
    # nl_query/visualization_builder.py.
    visualization: dict[str, Any] | None

    # ── Final output ─────────────────────────────────────────────────────────
    narrative:         str
    # One short sentence capturing the finding — generated alongside
    # narrative by result_analyzer_node in the SAME LLM call (no extra
    # round trip). Persisted separately and used in place of the full
    # narrative when rehydrating conversation history, so a long analytical
    # session doesn't balloon future prompts with N full paragraphs — the
    # SQL itself (needed for follow-up corrections) is still kept verbatim,
    # only the prose gets compacted. See chat/service.py:_load_recent_history.
    narrative_summary: str
    error_message:     str

    # ── Conversation history (append-only via add_messages) ───────────────────
    messages: Annotated[list[BaseMessage], add_messages]

    # ── Report export (agent tool-calling loop) ───────────────────────────────
    # "" for the stateless one-shot /nl-query/{id}/query endpoint (which has
    # no conversation to draw a PRIOR result from); populated for every
    # chat-driven invocation. See agent/nodes/export_detector.py and
    # agent/nodes/export_tool_node.py.
    conversation_id: str

    # "" | "pdf" | "excel" | "both" — export_detector_node's deterministic
    # keyword hint. The export_tool_node's ReAct tool-calling loop is the
    # actual decision-maker (it sees the full original phrasing) and may end
    # up calling a different/additional tool than this hint suggests — this
    # value is only used as export_tool_node's fallback if tool-calling
    # itself is unavailable or the model calls nothing.
    export_format: str
    # True when this message has NO fresh data component of its own (a
    # standalone "now export that as excel" follow-up, as opposed to "show X
    # and export it"). export_detector_node then pre-loads the PRIOR turn's
    # result into columns/rows/visualization/report_narrative below and the
    # graph routes straight to export_tool_node, skipping the SQL pipeline.
    export_only: bool
    # The text embedded INSIDE a generated PDF/Excel — distinct from
    # `narrative` (always what's shown as THIS turn's chat reply). Empty for
    # a combined request ("show X and export it"), where the freshly-
    # generated `narrative` IS the report content too. Populated by
    # export_detector_node with the PRIOR turn's full narrative for a
    # standalone export-only follow-up, since `narrative` there is instead a
    # short "generating your export…" confirmation, not the actual finding.
    report_narrative: str
    # Raw generated files (bytes + metadata) produced by export_tool_node —
    # uploaded to MinIO and turned into chat_artifacts rows by
    # chat/service.py AFTER the main assistant message commits (same
    # best-effort, isolated-session pattern as the automatic CSV/chart-spec
    # artifacts — see artifacts/service.py's create_artifacts_for_message()).
    export_artifacts_pending: list[dict[str, Any]]

