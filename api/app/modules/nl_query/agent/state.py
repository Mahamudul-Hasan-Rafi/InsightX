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
    query_as_of: str
    definition_catalog: dict[str, Any]
    definitions_context: str
    answer_requirements: dict[str, Any]
    # Frozen per SQL candidate, including exact generation evidence and scope.
    generation_evidence: dict[str, Any]
    critic_review_gate: dict[str, Any]
    result_judge_review_gate: dict[str, Any]
    requirements_diagnostics: dict[str, Any]
    requirements_verdict: str
    requirements_issues: list[str]
    requirements_feedback: str
    requirements_retry_count: int
    result_judge_verdict: str
    result_judge_score: float | None
    result_judge_retry_count: int
    result_judge_prior_sql: str
    result_judge_history: list[dict[str, Any]]
    result_judge_feedback: str
    result_judge_warning: str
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

    # Datasource NAMES this user may use, from feat:{datasource_name}:read
    # client roles (guards.get_allowed_datasources()). None means unrestricted
    # (admin bypass). Today only schema_exploration_node consumes it: the SQL
    # pipeline enforces datasource access INDIRECTLY (a user with no table
    # grants inside a datasource selects no tables), which is enough for a
    # query but not for a mode whose whole output is metadata — a table
    # listing must be refused outright when the datasource itself is not
    # granted. A list, not a set, for the same JSON-checkpoint reason as
    # allowed_tables.
    allowed_datasources: list[str] | None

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
                                              # (schema_exploration is ALSO set deterministically by the @schema-exploration token — see schema_exploration_mode below)
    relation:               str               # new_topic | continuation | refinement | correction | topic_switch
    intent_contract:        dict[str, Any] | None
    intent_source:          str               # deterministic | lightweight | verifier | fallback | legacy
    # ── Decision provenance — WHY this route/relation, not just WHAT ──────────
    # Persisted on chat_messages (alembic 0023) so "why did this turn get this
    # relation?" is one SELECT instead of a reconstruction from stored SQL.
    # Both lists hold stable CODES only ("cautious_relation:correction",
    # "relation_forced_new_topic") — never user text — which is what makes
    # them safe to store and to log. Lists rather than sets: LangGraph state
    # must survive a JSON round-trip.
    intent_escalations:     list[str]         # alarms that summoned the verifier
    intent_notes:           list[str]         # rules that overrode the model, or which detector decided
    intent_prompt_version:  str               # contract.PROMPT_VERSION when a classifier decided; "" otherwise
    intent_diagnostic_id:   str               # query_id / correlation id for JSONL diagnostic records
    clarification_question: str               # model-written question, used when it passes a sanity check
    clarification_reason:   str               # template key when no usable question exists
    # Ready-made reply composed IN CODE, shown verbatim. Separate from
    # clarification_question because that field holds MODEL output and is gated
    # by is_usable_question() — 10-300 chars, must contain "?", no markup — which
    # is right for a generated question and wrong for a multi-line formatted
    # message we wrote ourselves. Historically, routing the out-of-domain
    # refusal through the model-output check lost the formatted message; that
    # refusal now travels separately as conversational_message below.
    clarification_message:  str
    # Standalone request resolved before retrieval. Original user text is kept.
    effective_question: str
    followup_resolved: bool
    resolved_context_changes: list[dict[str, Any]]  # advisory audit, not authority for execution facts
    # Code-composed scope draft used to ground the conversational LLM response
    # and as the fallback if generation fails or fabricates results.
    # Kept separate from clarification: unsupported does not mean ambiguous.
    conversational_message: str

    # The question that produced the rows being exported, when they come from a
    # PRIOR turn ("now export that as excel"). Mirrors report_narrative, which
    # already splits "the prior turn's content" from "this turn's chat reply".
    #
    # It exists because export_detector_node used to achieve this by OVERWRITING
    # state["question"] with the prior question — and export_tool_node reads
    # that same field for TWO incompatible jobs: naming the file, which wants
    # the prior question, and deciding the FORMAT, which wants what the user
    # actually typed. MEASURED (2026-10-09): "generate an excel report" was
    # detected as excel, but the tool-calling agent was handed the replaced
    # question "Show me distribution of active and resigned employees in bar
    # chart" — the word "excel" was gone — and called generate_pdf_report,
    # whose description is the only one mentioning a chart. The user got a
    # Download PDF button under a sentence promising Excel.
    export_source_question: str

    # Set when the chart the user NAMED was not structurally valid for the
    # result and another was substituted. Appended to the narrative by
    # result_analyzer, so a fresh question gets the same explanation
    # deterministic_gate already gives on a re-render.
    viz_substitution_note: str
    result_operation:       str               # rerender | export | answer (previous_result_action only)

    # ── RAG context ───────────────────────────────────────────────────────────
    selected_tables:   list[str]
    join_context_tables: list[str]  # bounded hub DDL additions; repairs may replace unused hubs
    schema_context:    str
    join_paths:        list[dict[str, Any]]
    few_shot_examples: str          # formatted block injected into SQL prompt
    # Business-term definitions the user explicitly attached via the chat
    # composer's "@" picker (M8 — Tools Glossary), pre-formatted the same
    # way as few_shot_examples above. Empty string when none were attached.
    # See app/modules/nl_query/agent/nodes/sql_generator.py and
    # app/modules/glossary/service.py's format_glossary_context().
    glossary_context:  str

    # Curated per-datasource business rules (Alembic 0025), loaded once by
    # sql_generator and republished here so the SEMANTIC CRITIC reviews the
    # query against the same rules the generator was given. Without this the
    # critic was measured rejecting `PYCODMAS.PYCOMCDE = '999'` as "a
    # non-existent company code" — a filter the dialect requires and that
    # live data confirms is correct — and forcing a rewrite that dropped it.
    dialect_rules:     str

    # ── Prompt instrumentation (observability only) ──────────────────────────
    # Character count per block of the assembled SQL prompt, plus the layout
    # name that ordered them. NOTHING BRANCHES ON EITHER: they exist so a
    # scorecard row can say what the model was actually shown.
    #
    # Why it was needed: the prompt is assembled from eight or more blocks that
    # are prepended and appended in several places, and until this existed the
    # only recorded figure was the total length. A regression could move 4,000
    # characters from examples into retry text with no visible change.
    prompt_composition: dict[str, int]
    prompt_layout:      str

    # EVAL-HARNESS ONLY override of settings.sql_prompt_layout, so one process
    # can measure every layout without a restart. Deliberately not reachable
    # from any router or socket handler: an end user must never be able to
    # choose which prompt ordering their question is answered with.
    sql_prompt_layout:  str
    # IDs of the glossary terms attached via the "@" picker (the SAME terms
    # glossary_context above was formatted from). Carried separately so the
    # value-grounding step can pick up any attached term that carries a
    # structured `resolves_to` binding without re-parsing prose. Read ONLY by
    # table_selector_node — deliberately not by the intent classifier.
    glossary_term_ids: list[str]

    # ── Value grounding (Phase B1/B2 — ORBHRM accuracy plan) ─────────────────
    # All of these are populated by table_selector_node, i.e. strictly AFTER
    # intent classification, and are never read by intent_classifier_node.
    # They are empty for any datasource that declares no code lookup sources
    # and binds no glossary term to codes (EKYC today), in which case the SQL
    # prompt is byte-identical to the pre-grounding prompt.
    #
    # code_domain_context   pre-rendered "### CODE DOMAINS" prompt block
    # code_domain_hits      structured hits: [{domain_id, table, discriminator,
    #                       discriminator_value, code_column, label, similarity}]
    # resolved_terms_context pre-rendered "### RESOLVED BUSINESS TERMS" block
    # resolved_terms        structured bindings: [{term_id, keyword, table,
    #                       discriminator, discriminator_value, code_column,
    #                       codes, note}] — consumed by the semantic critic's
    #                       deterministic code check.
    # code_row_context      (0026) pre-rendered "### CODE VALUES" block of
    #                       annotated lookup rows. ALSO appended to
    #                       code_domain_context (which is what the prompt
    #                       reads); kept separately for tracing.
    # code_row_hits         [{row_id, table, row_key, similarity, reason}]
    code_domain_context:    str
    code_domain_hits:       list[dict[str, Any]]
    resolved_terms_context: str
    resolved_terms:         list[dict[str, Any]]
    code_row_context:       str
    code_row_hits:          list[dict[str, Any]]

    # ── Datasource query rules (m3_query_rules; app/modules/query_rules/) ────
    # Populated by table_selector_node AFTER value grounding, from the FINAL
    # selected_tables: every enabled 'always' rule plus every 'tables' rule
    # whose triggers intersect the selection, kept whole under
    # settings.query_rules_max_chars. Declared here because LangGraph silently
    # DROPS any key a node returns that the state schema does not declare.
    #
    # query_rules_context  pre-rendered "### DATA SOURCE RULES" block; "" when
    #                      no rule applies (the prompt is then byte-identical)
    # query_rules_applied  [{id, title}] rendered into the prompt
    # query_rules_dropped  [{id, title}] applicable but over the budget
    query_rules_context: str
    query_rules_applied: list[dict[str, Any]]
    query_rules_dropped: list[dict[str, Any]]
    # query_rules_omitted  [{id, title, matched_tables, via, offered}] scoped
    #                      rules a VALID model rule selection left out although
    #                      question-evidence tables (model picks, exact pins,
    #                      lookups — never filler) trigger them. Observability
    #                      only; see table_selector._omitted_question_rules.
    query_rules_omitted: list[dict[str, Any]]
    # rule_required_tables  tables APPENDED to selected_tables because an
    #                       applied rule declares them in required_tables
    #                       (2026-10-18; bounded by
    #                       settings.query_rules_max_required_tables). Each
    #                       query_rules_applied entry also carries its rule's
    #                       required_tables, which the critic's dependency
    #                       check (unresolved_rule_dependencies) reads.
    rule_required_tables: list[str]

    # ── Prompt composition (2026-10-18, Part 0) ──────────────────────────────
    # {schema, joins, rules, grounding, few_shot, known_mistakes, glossary,
    #  history, retry, critic, total, context_mode, selected_tables} — the
    # character count of each block of the LAST SQL-generation prompt.
    # Observability only; nothing branches on it.
    prompt_composition: dict[str, Any]

    # ── Retrieval tracing (Phase A4) ──────────────────────────────────────────
    # Pure observability — nothing in the pipeline branches on these. They let
    # the eval harness measure retrieval recall/MRR underneath the ±7pp
    # end-to-end noise floor instead of guessing which layer failed.
    #
    # retrieval_trace  [{table, dense_rank, similarity, included, reason}]
    #                  for every ranked candidate (deeper than the 12 kept).
    # join_trace       [{from_table, from_column, to_table, to_column, source,
    #                  has_join_rule}] for every edge that reached the prompt.
    # prompt_chars     length of the final SQL-generation prompt.
    retrieval_trace: list[dict[str, Any]]
    # Original fused order for optional RRF fill after model-first rule and
    # trusted-join completion. Never interpreted as an authorization grant.
    retrieval_rrf_candidates: list[str]
    # Question-supported tables that can activate rules; excludes RRF filler.
    rule_trigger_tables: list[str]
    join_trace:      list[dict[str, Any]]
    prompt_chars:    int

    # Phase D request-local evidence; none of these fields feed IntentContract.
    retrieval_options: dict[str, Any]
    retrieval_vectors: dict[str, str]
    retrieval_embed_model: str | None
    retrieval_views: list[dict[str, Any]]
    column_evidence: dict[str, Any]
    protected_tables: list[str]
    exact_tables: list[str]
    exact_columns: list[dict[str, Any]]
    trusted_join_paths: list[dict[str, Any]]
    graph_diagnostics: dict[str, Any]
    retrieval_plan: dict[str, Any] | None
    retrieval_plan_diagnostics: dict[str, Any]
    retrieval_shadow: dict[str, Any]
    grounded_semantic_contract: dict[str, Any]
    retrieval_diagnostics: list[dict[str, Any]]
    reranker_diagnostics: dict[str, Any]
    retrieval_status: str
    retrieval_retry_count: int
    retrieval_sufficiency: dict[str, Any]
    context_metrics: dict[str, Any]
    q_vec_str: str | None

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
    # WHY the last execution attempt failed — one of "timeout" |
    # "object_not_found" | "permission" | "db_error" (execution_errors.
    # classify_execution_error), "" on success. sql_generator picks its retry
    # advice from it: a slow query must be made faster, not have its "invented
    # column" hunted, and a missing object needs the object-not-found wording.
    #
    # Declared here, not just returned by the node: StateGraph(NLQueryState)
    # silently DROPS any key a node returns that this TypedDict does not
    # declare. The same is true of error_kind and review_caveats below.
    execution_error_kind: str
    # The kind that ENDED the turn, persisted to nl_query_history.error_kind
    # (vocabulary in app/db/models/nl_query.py). Set by the node that sets the
    # terminal error_message when it knows the cause: sql_executor on its last
    # attempt, the semantic critic for "critic_blocked". Everything else is
    # recorded as "other" by execution_errors.turn_error_kind().
    error_kind: str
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

    # ── B3 — critic re-verification ───────────────────────────────────────────
    # After the critic flags SQL once and sql_generator regenerates, the critic
    # used to hit its budget check and wave the regenerated SQL through
    # unreviewed. When settings.critic_reverify_enabled is on it now gets ONE
    # confirmation pass over the revision, producing:
    #   "verified_fix" — the revision resolved the issue (and the finding is
    #                    persisted to m3_known_mistakes as a confirmed habit)
    #   "fail_final"   — still wrong; executed anyway (no second revise hop),
    #                    issues recorded for telemetry
    # critic_verify_count bounds that pass to exactly one; critic_prior_issues
    # carries the ORIGINAL issues so a confirmed fix can be persisted with the
    # finding that was actually fixed.
    critic_verify_count: int
    critic_prior_issues: list[str]
    critic_prior_sql:    str        # the SQL the first-pass issues were found in

    # Unresolved reviewer concerns when critic_fail_final_action="warn":
    # [{"issue": str}]. result_analyzer shows them as a short note before the
    # narrative on every exit path (the data_quality_caveats pattern). Reset to
    # [] by every sql_generator run, so concerns about one statement never
    # stay attached to a regenerated one nobody reviewed.
    review_caveats: list[dict[str, Any]]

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

    # ── Schema exploration (@schema-exploration mode) ─────────────────────────
    # True when export_detector_node found the `@schema-exploration` token in
    # the message. The turn is then answered by schema_exploration_node from
    # InsightX's own metadata only — no SQL is generated or executed and the
    # target database is never contacted. `schema_exploration` carries the
    # validated structured answer (schema_exploration/schemas.py's
    # SchemaExplorationResponse, as a dict) that the frontend renders as table
    # cards; `narrative` still carries its plain-language summary so every
    # existing consumer of a turn keeps working unchanged.
    schema_exploration_mode: bool
    schema_exploration:      dict[str, Any] | None
    # Phase C1 — structured data-quality caveats for objects the executed SQL
    # touched that carry a data_quality_flag (masked_constant / stale /
    # deprecated): [{object, flag, note}]. The same caveats are prepended to
    # `narrative`; this structured copy exists so graders and the UI never
    # have to parse prose to know a caveat was raised.
    data_quality_caveats: list[dict[str, Any]]

    # ── Conversation history (append-only via add_messages) ───────────────────
    messages: Annotated[list[BaseMessage], add_messages]
    # The question_resolver's own, longer window (2026-10-29): the last
    # settings.question_resolver_history_turns exchanges, loaded by chat. Read
    # ONLY by question_resolver; every other stage keeps `messages`. Absent on
    # stateless paths, where the resolver falls back to `messages`.
    resolver_messages: list[BaseMessage]
    # Advisory reviewer note comparing this request with the PREVIOUS user
    # question (2026-10-29): "" or one sentence on an earlier constraint that
    # may have been dropped. Never a finding; shown as a review caveat only.
    critic_context_note: str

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
