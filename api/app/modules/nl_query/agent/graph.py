"""
agent/graph.py
───────────────
Defines and compiles the LangGraph StateGraph for the NL2SQL pipeline.

Graph topology
──────────────

  START
    │
    ▼
  deterministic_gate  (certain from the message alone — no model call)
    │ viz_only → END      conversation → chat_node
    │ classify
    ▼
  export_detector  (export FORMAT + the certain "export the previous result" case)
    │ export_only → export_tool      conversation → chat_node
    │ classify
    ▼
  intent_classifier ────────────────────────────────────┐
    │ route_intent()                                     │
    │ previous_result   sql_pipeline      conversation   │
    ▼                       ▼                  ▼         │
  previous_result      question_resolver   chat_node     │
    │ export→export_tool    │                  │         │
    │ sql_pipeline→question_resolver           │         │
    │ done→END              │                  │         │
    ▼                       ▼                  ▼         │
                      context_loader       route_export()┤
                          │ (resolver clarification → chat_node)
                          ▼
                         table_selector
                          │ route_table_selection()       │
                          │ has_tables    no_tables        │
                          ▼                  │             │
                     query_requirements       │             │
                          │                   │             │
                     sql_generator ◄───┐     END           │
                          │            │ retry              │
                          ▼            │                    │
                     safety_validator──┤ (retry: empty/     │
                          │ route_safety()  unparseable      │
                          │ safe   unsafe │  output)         │
                          ▼      END     │                  │
                     syntax_validator────┘                  │
                          │ route_syntax()                   │
                          │ valid    failed                  │
                          ▼      END                         │
                     requirements_check ───► sql_generator (one revision)
                          │ (remaining proved violation → END)
                          ▼
                     semantic_critic ───► sql_generator (one revision)
                          │
                          ▼
                     sql_executor ──────► sql_generator (retry, same cycle)
                          │ route_execution()
                          │ success   failed
                          ▼      END
                     result_judge ─────────► sql_generator (bounded score revision)
                          │
                          ▼
                     visualization_node
                          │
                          ▼
                     result_analyzer ─────► route_export() ──────────────────┘
                                                │ export      none
                                                ▼              ▼
                                           export_tool        END
                                                │
                                                ▼
                                               END

export_detector_node (agent/nodes/export_detector.py) and export_tool_node
(agent/nodes/export_tool_node.py) implement the report-export "agent
looping" capability — a ReAct tool-calling sub-agent that decides which of
generate_pdf_report / generate_excel_export to invoke, given either this
turn's freshly-computed result or (for a standalone "now export that as
excel" follow-up) the previous turn's stored result.

The graph is compiled once at module import and cached as _COMPILED_GRAPH.
Call get_graph() to retrieve the compiled instance.
"""

from __future__ import annotations

import logging
import time

from langgraph.graph import END, START, StateGraph

from app.modules.nl_query.agent.edges import (
    route_after_turn_detection,
    route_execution,
    route_export,
    route_critic,
    route_intent,
    route_previous_result,
    route_question_resolution,
    route_safety,
    route_syntax,
    route_table_selection,
    route_requirements,
    route_result_judge,
)
from app.modules.nl_query.agent.nodes.chat_node import chat_node
from app.modules.nl_query.agent.nodes.context_loader import context_loader_node
from app.modules.nl_query.agent.nodes.deterministic_gate import deterministic_gate_node
from app.modules.nl_query.agent.nodes.export_detector import export_detector_node
from app.modules.nl_query.agent.nodes.export_tool_node import export_tool_node
from app.modules.nl_query.agent.nodes.intent_classifier import intent_classifier_node
from app.modules.nl_query.agent.nodes.previous_result_node import previous_result_node
from app.modules.nl_query.agent.nodes.question_resolver import question_resolver_node
from app.modules.nl_query.agent.nodes.result_analyzer import result_analyzer_node
from app.modules.nl_query.agent.nodes.safety_validator import safety_validator_node
from app.modules.nl_query.agent.nodes.schema_exploration_node import schema_exploration_node
from app.modules.nl_query.agent.nodes.semantic_critic import semantic_critic_node
from app.modules.nl_query.agent.nodes.sql_executor import sql_executor_node
from app.modules.nl_query.agent.nodes.sql_generator import sql_generator_node
from app.modules.nl_query.agent.nodes.syntax_validator import syntax_validator_node
from app.modules.nl_query.agent.nodes.table_selector import table_selector_node
from app.modules.nl_query.agent.nodes.visualization_node import visualization_node
from app.modules.nl_query.agent.nodes.result_judge import result_judge_node
from app.modules.nl_query.query_requirements import query_requirements_node, checked_requirements_node
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.intent.diagnostics import trace_node
from app.core.observability import (
    get_meter,
    get_tracer,
    record_exception,
    safe_set_attributes,
)

logger = logging.getLogger(__name__)

_COMPILED_GRAPH = None

_TRACER = get_tracer("insightx.nl_query.graph")

# Per-stage duration as a METRIC, not just a span.
#
# The span alone gives the stage-by-stage waterfall in Tempo, but that requires
# a trace backend. Recording the same duration as a histogram means the
# stage-by-stage breakdown the story asks for also works in a metrics-only
# deployment (Prometheus, no Tempo) — and gives aggregate p95-per-stage across
# all runs, which a trace waterfall can't show you.
_NODE_LATENCY_MS = get_meter("insightx.nl_query").create_histogram(
    name="insightx.nl_query.node.duration",
    unit="ms",
    description="NL-to-SQL pipeline stage wall-clock duration, by graph node",
)


def _traced(name: str, fn):
    """
    Wrap one graph node in an OpenTelemetry span (Story 116917 — "each stage
    of the NL-to-SQL pipeline is a separately visible span with duration").

    Every graph node has the identical signature
    `async def f(state, config) -> dict`, which is what lets a single wrapper
    cover all of them without touching a single node file.

    No enabled/disabled branch here: when instrumentation is off, get_tracer()
    hands back a no-op tracer and start_as_current_span() is a do-nothing
    context manager (see app/core/observability.py).

    Attributes are STRUCTURE only — ids, the intent label, retry count. Never
    the question text, the SQL, or any result values.
    """
    @trace_node(name)
    async def _wrapped(state, config):
        started = time.perf_counter()
        failed = False
        with _TRACER.start_as_current_span(f"nl_query.{name}") as span:
            safe_set_attributes(span, {
                "insightx.node":          name,
                "insightx.tenant_id":     state.get("tenant_id"),
                "insightx.datasource_id": state.get("datasource_id"),
                "insightx.schema_name":   state.get("schema_name"),
                "insightx.intent":        state.get("intent"),
                # sql_generator is a retry target from BOTH syntax_validator
                # and sql_executor, so it can emit several sibling spans in
                # one turn — this is how you tell them apart.
                "insightx.retry_count":   state.get("retry_count"),
                # ── Correlation ids ──────────────────────────────────────
                # Both existed in state all along and neither was recorded,
                # which made end-to-end traceability impossible in practice:
                # conversation_id lived ONLY on the chat.send_message root
                # span, and user_id appeared nowhere at all. Without these you
                # can see that some stage was slow but not whose question it
                # belonged to, and answering "what happened to this user's
                # query" meant reading the waterfall by timestamp.
                #
                # SPAN attributes only — deliberately NOT added to
                # _NODE_LATENCY_MS below. A per-conversation or per-user label
                # on a Prometheus histogram is unbounded cardinality; the
                # place to slice by identity is Tempo.
                "insightx.conversation_id": state.get("conversation_id"),
                "insightx.user_id":         state.get("user_id"),
            })
            try:
                result = await fn(state, config)
                # ── Returned failures count too ──────────────────────────────
                # These nodes almost NEVER raise: the pipeline's whole design is
                # that a node returns {"error_message": ...} and the graph's
                # conditional edges route on it (see route_safety/route_syntax/
                # route_execution). Marking `failed` only in the `except` branch
                # therefore meant insightx.failed was False for every real
                # failure — a governance rejection, a DML block, an exhausted
                # retry budget all recorded as successes, and the
                # `insightx_failed="true"` series never existed at all.
                #
                # `error_message` specifically, NOT syntax_error/execution_error:
                # those two are set on RETRY paths where the pipeline recovers on
                # the next attempt, and counting a successful self-correction as
                # a failure would make the panel alarming rather than useful.
                # error_message is the terminal signal — it is what the routers
                # treat as "this turn is over".
                if isinstance(result, dict) and result.get("error_message"):
                    failed = True
                    span.set_attribute("insightx.error_kind", "returned")
            except Exception as exc:
                failed = True
                span.set_attribute("insightx.error_kind", "raised")
                record_exception(span, exc)
                raise
            finally:
                # perf_counter, not the span's timestamps: this must also work
                # in metrics-only mode and is independent of sampling.
                _NODE_LATENCY_MS.record(
                    (time.perf_counter() - started) * 1000.0,
                    {"insightx.node": name, "insightx.failed": failed},
                )
            if isinstance(result, dict):
                safe_set_attributes(span, {
                    "insightx.row_count": result.get("row_count"),
                    "insightx.exec_ms":   result.get("exec_ms"),
                    "insightx.error":     result.get("error"),
                })
            return result

    # Keep the original name for anything that introspects the node function
    # (LangGraph logs, tracebacks) rather than showing every node as "_wrapped".
    _wrapped.__name__ = getattr(fn, "__name__", name)
    return _wrapped


def _build_graph():
    """Construct and compile the StateGraph.  Called once."""
    builder = StateGraph(NLQueryState)

    # ── Register nodes ────────────────────────────────────────────────────────
    # Node NAMES are load-bearing beyond the graph: chat/service.py dispatches
    # its socket events on these exact strings. Span names reuse them so a
    # Grafana trace lines up with what the client saw.
    builder.add_node("deterministic_gate", _traced("deterministic_gate", deterministic_gate_node))
    builder.add_node("intent_classifier", _traced("intent_classifier", intent_classifier_node))
    builder.add_node("export_detector",   _traced("export_detector",   export_detector_node))
    builder.add_node("context_loader",    _traced("context_loader",    context_loader_node))
    builder.add_node("question_resolver", _traced("question_resolver", question_resolver_node))
    builder.add_node("table_selector",    _traced("table_selector",    table_selector_node))
    builder.add_node("query_requirements", _traced("query_requirements", query_requirements_node))
    builder.add_node("requirements_check", _traced("requirements_check", checked_requirements_node))
    builder.add_node("result_judge", _traced("result_judge", result_judge_node))
    builder.add_node("sql_generator",     _traced("sql_generator",     sql_generator_node))
    builder.add_node("safety_validator",  _traced("safety_validator",  safety_validator_node))
    builder.add_node("syntax_validator",  _traced("syntax_validator",  syntax_validator_node))
    builder.add_node("semantic_critic",   _traced("semantic_critic",   semantic_critic_node))
    builder.add_node("sql_executor",      _traced("sql_executor",      sql_executor_node))
    builder.add_node("visualization",     _traced("visualization",     visualization_node))
    builder.add_node("result_analyzer",   _traced("result_analyzer",   result_analyzer_node))
    builder.add_node("chat_node",         _traced("chat_node",         chat_node))
    builder.add_node("export_tool",       _traced("export_tool",       export_tool_node))
    builder.add_node("previous_result",   _traced("previous_result",   previous_result_node))
    # @schema-exploration mode: answers from metadata only. Deliberately has no
    # edge to context_loader, sql_generator or export_tool — the only thing
    # downstream of it is END, so no path from this node can reach the target
    # database (tests/test_schema_exploration_isolation.py asserts this).
    builder.add_node("schema_exploration", _traced("schema_exploration", schema_exploration_node))

    # ── Entry: certain decisions BEFORE classification ────────────────────────
    # Two deterministic nodes, each doing the one job its name says (they were
    # one 465-line node until the split). Turns they decide never pay for a
    # classifier call. One router serves both: each node can only produce some
    # of its outcomes, and the unreachable ones are mapped for completeness.
    builder.add_edge(START, "deterministic_gate")

    builder.add_conditional_edges(
        "deterministic_gate",
        route_after_turn_detection,
        {
            # Straight to END: the gate has already re-rendered the previous
            # turn's rows with the requested chart type — no SQL, no execution,
            # no narrative to write.
            "viz_only":     END,
            "export_only":  "export_tool",     # not produced by the gate
            "conversation": "chat_node",
            "classify":     "export_detector",
            "schema_exploration": "schema_exploration",
        },
    )

    builder.add_conditional_edges(
        "export_detector",
        route_after_turn_detection,
        {
            "viz_only":     END,               # not produced by export_detector
            "export_only":  "export_tool",
            "conversation": "chat_node",
            "classify":     "intent_classifier",
            # The @schema-exploration token: straight to the metadata-only
            # node, never through the classifier or the SQL pipeline.
            "schema_exploration": "schema_exploration",
        },
    )
    builder.add_edge("schema_exploration", END)

    # ── Intent routing ────────────────────────────────────────────────────────
    builder.add_conditional_edges(
        "intent_classifier",
        route_intent,
        {
            "sql_pipeline":    "question_resolver",
            "previous_result": "previous_result",
            "schema_exploration": "schema_exploration",
            "conversation":    "chat_node",
        },
    )

    builder.add_conditional_edges(
        "previous_result",
        route_previous_result,
        {
            "export":       "export_tool",
            "sql_pipeline": "question_resolver",
            "done":         END,
        },
    )

    # ── SQL pipeline edges ────────────────────────────────────────────────────
    builder.add_conditional_edges("question_resolver", route_question_resolution,
                                  {"ready": "context_loader", "clarify": "chat_node"})
    builder.add_edge("context_loader", "table_selector")

    builder.add_conditional_edges(
        "table_selector",
        route_table_selection,
        {
            "has_tables": "query_requirements",
            "no_tables":  END,
        },
    )

    builder.add_edge("sql_generator", "safety_validator")
    builder.add_edge("query_requirements", "sql_generator")

    builder.add_conditional_edges(
        "safety_validator",
        route_safety,
        {
            "safe":   "syntax_validator",
            "retry":  "sql_generator",   # empty/unparseable output → give the model another try
            "unsafe": END,
        },
    )

    builder.add_conditional_edges(
        "syntax_validator",
        route_syntax,
        {
            # V2 — valid SQL now goes to the semantic critic BEFORE execution,
            # not straight to it. The critic is the only gate that compares the
            # SQL back against the QUESTION; every gate before it checks the
            # SQL in isolation (writes / parses / columns exist).
            "valid":  "requirements_check",
            "retry":  "sql_generator",   # cycle — LangGraph supports this
            "failed": END,
        },
    )

    builder.add_conditional_edges("requirements_check", route_requirements,
        {"ready":"semantic_critic", "revise":"sql_generator", "blocked":END})

    # Critic outcome: revise once, or proceed. See route_critic()'s docstring
    # for why every non-"fail" state (including all three skip reasons) routes
    # to execution — the critic must never block a query by accident. The one
    # exception is the explicit opt-in critic_fail_final_action="block", whose
    # "blocked" outcome ends the turn with the concerns as its error message.
    # Every value route_critic can return MUST be a key here: LangGraph raises
    # on an unmapped branch, so a missing "blocked" turned the opt-in into a
    # crash instead of a refusal.
    builder.add_conditional_edges(
        "semantic_critic",
        route_critic,
        {
            "execute": "sql_executor",
            "revise":  "sql_generator",   # bounded by MAX_CRITIC_RETRIES=1
            "blocked": END,               # opt-in only (critic_fail_final_action="block")
        },
    )

    builder.add_conditional_edges(
        "sql_executor",
        route_execution,
        {
            "success": "result_judge",
            "retry":   "sql_generator",   # real-DB error → give the model a chance to self-correct
            "failed":  END,
        },
    )
    builder.add_edge("visualization", "result_analyzer")
    builder.add_conditional_edges("result_judge", route_result_judge,
        {"ready":"visualization", "revise":"sql_generator"})

    # ── Export routing — after either terminal branch, check whether an
    # export was requested for THIS turn's result (route_export()) before
    # ending. export_only requests never reach here — they routed straight
    # to export_tool above with the PRIOR turn's result already loaded.
    builder.add_conditional_edges(
        "result_analyzer",
        route_export,
        {"export": "export_tool", "none": END},
    )
    builder.add_conditional_edges(
        "chat_node",
        route_export,
        {"export": "export_tool", "none": END},
    )
    builder.add_edge("export_tool", END)

    # LangGraph's default 25 steps is below the bounded worst-case sum of
    # syntax/execution/critic/requirements/judge revisions. This is a ceiling,
    # not another retry budget; individual counters remain authoritative.
    compiled = builder.compile().with_config({"recursion_limit":96})
    logger.info("NL2SQL LangGraph compiled successfully.")
    return compiled


def get_graph():
    """Return the compiled graph singleton (lazy initialised)."""
    global _COMPILED_GRAPH
    if _COMPILED_GRAPH is None:
        _COMPILED_GRAPH = _build_graph()
    return _COMPILED_GRAPH
