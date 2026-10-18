"""Bounded schema retry and clarification reuse; no database or model calls."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.modules.nl_query.agent.nodes import retrieval_sufficiency as rs
from app.modules.nl_query.agent.edges import route_after_retrieval_sufficiency


def state(**kwargs):
    return {"datasource_id":"00000000-0000-0000-0000-000000000001","tenant_id":"tenant",
            "schema_name":"orbhrm","question":"total working days","selected_tables":["A"],
            "retrieval_options":{"sufficiency":True},"retrieval_retry_count":0,**kwargs}


async def visible(*args,**kw):
    return {"A":{"ID":{},"DAYS":{}},"B":{"ID":{},"DAYS":{}},"LOOKUP":{"CODE":{},"DOMAIN":{}}},{}


@pytest.mark.asyncio
async def test_disabled_has_no_io_and_retains_legacy_table_outcome():
    out=await rs.retrieval_sufficiency_node(state(retrieval_options={"sufficiency":False}),{})
    assert out["retrieval_sufficiency"]["status"]=="disabled"
    assert route_after_retrieval_sufficiency({**state(),**out})=="ready"
    assert route_after_retrieval_sufficiency({**state(selected_tables=[]),**out})=="failed"


@pytest.mark.asyncio
async def test_exact_miss_retries_once_with_requirement_retained(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    config={"configurable":{"db":None}}
    initial=state(exact_tables=["B"],retrieval_vectors={"cached":"vector"})
    first=await rs.retrieval_sufficiency_node(initial,config)
    assert first["retrieval_retry_count"]==1
    assert first["retrieval_sufficiency"]["status"]=="retry"
    assert "retrieval_vectors" not in first
    assert route_after_retrieval_sufficiency({**initial,**first})=="retry"
    # A second ranking must not forget the exact requirement that triggered it.
    second=await rs.retrieval_sufficiency_node({**initial,**first,"exact_tables":[]},config)
    assert second["retrieval_sufficiency"]["status"]=="failed"
    assert "after one retry" in second["error_message"]
    recovered=await rs.retrieval_sufficiency_node({**initial,**first,"selected_tables":["A","B"]},config)
    assert recovered["retrieval_sufficiency"]["status"]=="ready"


@pytest.mark.asyncio
async def test_similarity_and_unresolved_guesses_never_retry():
    out=await rs.retrieval_sufficiency_node(state(retrieval_trace=[{"similarity":0.001}],
        grounded_semantic_contract={"bindings":[{"table":"B","validated":False}],
                                   "unresolved":[{"reason":"identity_unresolved"}]}),{})
    assert out["retrieval_sufficiency"]["status"]=="ready"
    assert "retrieval_retry_count" not in out


@pytest.mark.asyncio
async def test_exact_column_becoming_unavailable_is_operational(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    out = await rs.retrieval_sufficiency_node(state(exact_columns=[
        {"table":"A","column":"REMOVED","id":"synthetic"}]), {"configurable":{"db":None}})
    assert out["retrieval_sufficiency"]["status"] == "failed"
    assert out["retrieval_sufficiency"]["reasons"][0]["reason"] == "required_source_unavailable"
    assert out.get("route") != "clarification_required" and "retrieval_retry_count" not in out


@pytest.mark.asyncio
async def test_resolved_binding_and_lookup_miss_are_concrete(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    for extra in ({"grounded_semantic_contract":{"bindings":[{"table":"B","column":"DAYS",
                    "validated":True,"selected":False}]}},
                  {"code_domain_hits":[{"table":"LOOKUP","domain_id":"domain","code_column":"CODE","discriminator":"DOMAIN"}]}):
        out=await rs.retrieval_sufficiency_node(state(**extra),{"configurable":{"db":None}})
        assert out["retrieval_sufficiency"]["status"]=="retry"


@pytest.mark.asyncio
async def test_resolved_lookup_preserves_independent_append_budget(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    out=await rs.retrieval_sufficiency_node(state(grounded_semantic_contract={"bindings":[{
        "table":"LOOKUP","column":"CODE","kind":"lookup","validated":True,"selected":False}]}),
        {"configurable":{"db":None}})
    assert out["retrieval_sufficiency"]["status"]=="retry"
    assert out["retrieval_sufficiency"]["required_objects"][0]["reason"]=="required_lookup_missing"


@pytest.mark.asyncio
async def test_operational_errors_and_new_restrictions_are_not_ambiguity(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    denied=await rs.retrieval_sufficiency_node(state(error_message="Authorization denied",
        grounded_semantic_contract={"unresolved":[{"reason":"ambiguous_identity"}]}),{})
    assert denied["retrieval_sufficiency"]["status"]=="failed"
    assert "clarification_question" not in denied and "retrieval_retry_count" not in denied
    hidden=await rs.retrieval_sufficiency_node(state(grounded_semantic_contract={"bindings":[{
        "table":"A","column":"SECRET","validated":True}]}),{"configurable":{"db":None}})
    assert hidden["retrieval_sufficiency"]["reasons"][0]["reason"]=="required_source_unavailable"
    assert hidden["retrieval_sufficiency"]["status"]=="failed"


@pytest.mark.asyncio
async def test_bridge_component_includes_transformed_rule_columns(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    extra={"graph_diagnostics":{"admitted_components":[{"tables":["A","B"],"relationship_ids":["AB"]}]},
           "trusted_join_paths":[{"id":"AB","from_table":"A","from_column":"ID","to_table":"B","to_column":"ID",
                "join_condition":"A.ID=B.ID AND B.DAYS > 0"}]}
    out=await rs.retrieval_sufficiency_node(state(**extra),{"configurable":{"db":None}})
    assert out["retrieval_sufficiency"]["status"]=="retry"
    assert any(o.get("column")=="DAYS" for o in out["retrieval_sufficiency"]["required_objects"])


class Rows:
    def __init__(self,rows):self.rows=rows
    def mappings(self):return self
    def all(self):return self.rows


class DB:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def begin_nested(self):
        yield

    async def execute(self,statement,params):
        return Rows([{"schema_name":"orbhrm","table_name":t,"column_name":"DAYS","synonyms":["working days"],
                      "business_description":desc,"unit":"days","temporal_role":None}
                     for t,desc in [("A","Attendance working days"),("B","Payroll proration working days")]])


def ambiguous_state(**kwargs):
    return state(selected_tables=["A","B"],grounded_semantic_contract={"unresolved":[{
        "reason":"ambiguous_identity","target":"working days","source_quote":"total working days"}]},**kwargs)


@pytest.mark.asyncio
async def test_verified_ambiguity_reuses_existing_chat_route_and_projection(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    out=await rs.retrieval_sufficiency_node(ambiguous_state(),{"configurable":{"db":DB()}})
    assert out["route"]=="clarification_required" and out["intent"]=="ambiguous"
    assert out["retrieval_sufficiency"]["status"]=="clarify"
    assert "A.DAYS" in out["clarification_question"] and "B.DAYS" in out["clarification_question"]
    assert out["export_format"]=="" and out["export_only"] is False
    assert route_after_retrieval_sufficiency({**ambiguous_state(),**out})=="clarify"


@pytest.mark.asyncio
async def test_pending_clarification_is_not_repeated(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    messages=[HumanMessage(content="total working days"),AIMessage(content="Which working days?",
        additional_kwargs={"route":"clarification_required"})]
    out=await rs.retrieval_sufficiency_node(ambiguous_state(messages=messages),{"configurable":{"db":DB()}})
    assert out["retrieval_sufficiency"]["status"]=="failed"
    assert "clarification_question" not in out


@pytest.mark.asyncio
async def test_exact_parent_resolves_business_identity_choice(monkeypatch):
    monkeypatch.setattr(rs,"load_column_visibility",visible)
    out=await rs.retrieval_sufficiency_node(ambiguous_state(exact_tables=["A"]),{"configurable":{"db":DB()}})
    assert out["retrieval_sufficiency"]["status"]=="ready"


def test_graph_routes_retrieval_retry_and_existing_clarification():
    from app.modules.nl_query.agent.graph import get_graph
    graph=get_graph().get_graph()
    assert any(e.source=="table_selector" and e.target=="retrieval_sufficiency" for e in graph.edges)
    for destination in ("table_selector","sql_generator","chat_node","__end__"):
        assert any(e.source=="retrieval_sufficiency" and e.target==destination for e in graph.edges)
