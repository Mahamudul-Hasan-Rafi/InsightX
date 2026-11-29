"""
eval/sql_only_graph.py
───────────────────────
The SQL-only pipeline used by `python -m eval.runner --sql-only`: the
production NL→SQL path with the CONVERSATION routing in front and the
PRESENTATION steps behind it removed, and nothing else changed.

Why a separate graph instead of switches in the production graph
─────────────────────────────────────────────────────────────────
The question being measured is "given one standalone question, how good is
the SQL this system writes?". The production graph also decides WHETHER a
turn is a SQL question at all (deterministic gate, export detector, intent
classifier), rewrites follow-ups against chat history (question resolver),
and after execution draws a chart and writes a narrative. None of those
change the SQL, but they cost model calls and add failure modes (a misrouted
question never reaches SQL generation) that would blur the number. Compiling
a second graph from the SAME node functions keeps the production graph
byte-for-byte untouched and makes the benchmark path explicit and reviewable
in one place — this file.

    START
      ▼
    benchmark_entry      NEW, no model call. Every question is a standalone
                         data question: route=sql_query, relation=new_topic,
                         empty history. Adds the same deterministic analytical
                         labels the question resolver adds for such a turn.
      ▼
    context_loader       unchanged — index freshness + datasource credentials
      ▼
    table_selector       unchanged — hybrid retrieval, graph-first, LLM rerank,
      │ no tables → END              column index
      ▼
    query_requirements   unchanged — curated definitions into the prompt.
                         (The extra LLM planner inside it is switched off for
                         benchmark runs with QUERY_REQUIREMENTS_PLANNER_ENABLED=false.)
      ▼
    sql_generator ◄──────────────────────────────────────────┐ unchanged context
      ▼                                                       │ build: DDL column
    safety_validator ── retry (empty/unparseable output) ─────┤ pruning, KG join
      ▼ unsafe → END                                          │ paths, query rules,
    syntax_validator ── retry (≤3) ───────────────────────────┤ dialect notes,
      ▼ failed → END                                          │ few-shot, known
    requirements_check ─ revise (1) ──────────────────────────┤ mistakes
      ▼ blocked → END                                         │
    semantic_critic ─── revise (1) ───────────────────────────┤
      ▼ blocked → END (opt-in only)                           │
    sql_executor ────── retry (≤2, incl. empty result) ───────┤
      ▼ failed → END                                          │
    result_judge ────── revise (only if RESULT_JUDGE_ENABLED) ┘
      ▼
    END                  no visualization, no narrative, no export

Every edge router is the production one (agent/edges.py), so the retry
budgets, the critic's single revision and every gate behave exactly as in
chat. Nodes are wrapped with the same `_traced` decorator production uses, so
per-stage timing/diagnostics are identical too.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.modules.nl_query.agent.edges import (
    route_critic,
    route_execution,
    route_requirements,
    route_result_judge,
    route_safety,
    route_syntax,
    route_table_selection,
)
from app.modules.nl_query.agent.graph import _traced
from app.modules.nl_query.agent.nodes.context_loader import context_loader_node
from app.modules.nl_query.agent.nodes.result_judge import result_judge_node
from app.modules.nl_query.agent.nodes.safety_validator import safety_validator_node
from app.modules.nl_query.agent.nodes.semantic_critic import semantic_critic_node
from app.modules.nl_query.agent.nodes.sql_executor import sql_executor_node
from app.modules.nl_query.agent.nodes.sql_generator import sql_generator_node
from app.modules.nl_query.agent.nodes.syntax_validator import syntax_validator_node
from app.modules.nl_query.agent.nodes.table_selector import table_selector_node
from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.intent.analytical import analytical_label
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.query_requirements import (
    checked_requirements_node,
    query_requirements_node,
)

_COMPILED: Any = None


async def benchmark_entry_node(state: NLQueryState, config: RunnableConfig) -> dict[str, Any]:
    """
    Stand in for deterministic_gate + export_detector + intent_classifier +
    question_resolver for a turn that is, by construction, one standalone
    data question.

    Produces the SAME state shape those nodes produce for such a turn:
      - intent_classifier.IntentDecision.to_state() for route=sql_query,
        relation=new_topic (the contract, route, relation, empty
        clarification/result-operation fields);
      - question_resolver's bypass for an independent turn: the question is
        forwarded verbatim as effective_question, followup_resolved=False,
        and analytical_label() adds the analytical operation + legacy intent
        label that downstream prompts use.
    No model is called and no history is read — `messages` is forced empty so
    nothing a previous case produced can leak into this one.
    """
    question = state["question"]
    operations, legacy_intent = analytical_label(question)
    contract = IntentContract(route="sql_query", relation="new_topic").model_dump()
    contract["analytical_operations"] = operations
    return {
        "intent":                 legacy_intent,
        "intent_reason":          "benchmark: standalone data question",
        "intent_source":          "benchmark",
        "intent_escalations":     [],
        "intent_notes":           [],
        "route":                  "sql_query",
        "relation":               "new_topic",
        "intent_contract":        contract,
        "clarification_question": "",
        "clarification_reason":   "",
        "result_operation":       "",
        "effective_question":     question,
        "followup_resolved":      False,
        "messages":               [],
    }


def _build() -> Any:
    b = StateGraph(NLQueryState)
    b.add_node("benchmark_entry",    _traced("benchmark_entry",    benchmark_entry_node))
    b.add_node("context_loader",     _traced("context_loader",     context_loader_node))
    b.add_node("table_selector",     _traced("table_selector",     table_selector_node))
    b.add_node("query_requirements", _traced("query_requirements", query_requirements_node))
    b.add_node("sql_generator",      _traced("sql_generator",      sql_generator_node))
    b.add_node("safety_validator",   _traced("safety_validator",   safety_validator_node))
    b.add_node("syntax_validator",   _traced("syntax_validator",   syntax_validator_node))
    b.add_node("requirements_check", _traced("requirements_check", checked_requirements_node))
    b.add_node("semantic_critic",    _traced("semantic_critic",    semantic_critic_node))
    b.add_node("sql_executor",       _traced("sql_executor",       sql_executor_node))
    b.add_node("result_judge",       _traced("result_judge",       result_judge_node))

    b.add_edge(START, "benchmark_entry")
    b.add_edge("benchmark_entry", "context_loader")
    b.add_edge("context_loader", "table_selector")
    b.add_conditional_edges("table_selector", route_table_selection,
                            {"has_tables": "query_requirements", "no_tables": END})
    b.add_edge("query_requirements", "sql_generator")
    b.add_edge("sql_generator", "safety_validator")
    b.add_conditional_edges("safety_validator", route_safety,
                            {"safe": "syntax_validator", "retry": "sql_generator", "unsafe": END})
    b.add_conditional_edges("syntax_validator", route_syntax,
                            {"valid": "requirements_check", "retry": "sql_generator", "failed": END})
    b.add_conditional_edges("requirements_check", route_requirements,
                            {"ready": "semantic_critic", "revise": "sql_generator", "blocked": END})
    b.add_conditional_edges("semantic_critic", route_critic,
                            {"execute": "sql_executor", "revise": "sql_generator", "blocked": END})
    b.add_conditional_edges("sql_executor", route_execution,
                            {"success": "result_judge", "retry": "sql_generator", "failed": END})
    # The judge ends the turn instead of handing on to visualization.
    b.add_conditional_edges("result_judge", route_result_judge,
                            {"ready": END, "revise": "sql_generator"})
    # Same ceiling as production (agent/graph.py): the bounded worst case of
    # every revision loop combined exceeds LangGraph's default 25 steps.
    return b.compile().with_config({"recursion_limit": 96})


def get_sql_only_graph() -> Any:
    """Compiled once per process, like agent.graph.get_graph()."""
    global _COMPILED
    if _COMPILED is None:
        _COMPILED = _build()
    return _COMPILED
