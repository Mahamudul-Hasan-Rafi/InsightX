"""Bounded planning and grounded semantic contracts, without model or DB calls."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.clearance import Clearance
from app.core.config import settings
from app.modules.nl_query import retrieval_plan as planner
from app.modules.nl_query import retrieval_semantics as semantics
from app.modules.nl_query.agent.nodes import semantic_critic as critic
from app.modules.nl_query.retrieval_plan import RetrievalPlan

DS = "11111111-1111-1111-1111-111111111111"


def requirement(kind="unit", **overrides):
    return {"kind": kind, "target": "duration", "source_quote": "duration more than 1 second",
            "operator": "gt", "value": 1, "unit": "second", **overrides}


def row(**overrides):
    return {"schema_name": "s", "table_name": "metrics", "column_name": "duration",
            "business_description": "Execution duration", "synonyms": ["duration"],
            "unit": "seconds", "temporal_role": None, "data_type": "NUMBER", **overrides}


class FakeDB:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def execute(self, sql, params):
        self.calls.append((str(sql), params))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: self.rows))


async def resolve(requirements, question="duration more than 1 second", rows=None, **kwargs):
    db = FakeDB([row()] if rows is None else rows)
    result = await semantics.resolve_semantic_requirements(
        RetrievalPlan(semantic_requirements=requirements), question, DS, "s", "tenant-a", db, **kwargs)
    return result, db


@pytest.mark.parametrize("payload", [
    {"facets": ["a", "b", "c", "d"]}, {"step_back_query": "a" * 513},
    {"facets": ["  "]}, {"version": 2}, {"sql": "SELECT * FROM t"},
    {"table": "invented"}, {"strategy": "unbounded"},
    {"facets": ["SELECT x FROM t"]},
    {"semantic_requirements": [requirement(value=float("inf"))]},
    {"semantic_requirements": [requirement(table="invented")]},
    {"semantic_requirements": [requirement() for _ in range(4)]},
])
def test_plan_rejects_overflow_sql_bindings_and_non_json_numbers(payload):
    with pytest.raises(ValidationError):
        RetrievalPlan.model_validate(payload)


@pytest.mark.parametrize("statement", [
    "UPDATE employees SET status = 'A'",
    "update s.employees set amount=1",
    "TRUNCATE TABLE employees",
    "CREATE TABLE employees (id INTEGER)",
    "CREATE TABLE snapshot AS SELECT 1",
    "CREATE VIEW current_staff AS SELECT 1",
    "CREATE OR REPLACE VIEW current_staff AS SELECT 1",
    "CREATE TEMPORARY TABLE snapshot (id INTEGER)",
])
def test_unmistakable_update_and_schema_sql_is_rejected_from_search_and_claims(statement):
    for payload in ({"facets": [statement]}, {"step_back_query": statement},
                    {"semantic_requirements": [requirement(source_quote=statement)]}):
        with pytest.raises(ValidationError):
            RetrievalPlan.model_validate(payload)


@pytest.mark.parametrize("text", [
    "update employee status", "select employees requiring review", "create monthly table summaries",
])
def test_ordinary_business_verbs_remain_valid_search_language(text):
    assert RetrievalPlan(facets=[text]).facets == [text]


def test_plan_is_separate_versioned_json_contract():
    plan = RetrievalPlan(step_back_query="  payroll trends  ", facets=["working days"],
                         semantic_requirements=[requirement()])
    assert plan.step_back_query == "payroll trends"
    assert RetrievalPlan.model_validate_json(plan.model_dump_json()) == plan
    assert "table" not in RetrievalPlan.model_fields


@pytest.mark.asyncio
async def test_one_nonstreamed_sql_model_call_and_safe_diagnostics(monkeypatch):
    calls = []
    async def chat(**kwargs):
        calls.append(kwargs)
        async def invoke(messages):
            assert "duration more than 1 second" in messages[0].content
            return SimpleNamespace(content=json.dumps({"facets": ["duration"]}))
        return SimpleNamespace(ainvoke=invoke)
    monkeypatch.setattr(planner, "get_chat", chat)
    plan, diagnostics = await planner.make_retrieval_plan("duration more than 1 second", "tenant-a", None)
    assert plan.facets == ["duration"] and diagnostics["status"] == "ok"
    assert len(calls) == 1 and calls[0]["purpose"] == "sql"
    assert calls[0]["extra_kwargs"]["max_retries"] == 0
    assert "duration" not in json.dumps(diagnostics)


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["not JSON", '{"sql":"SELECT * FROM secret"}', '{"facets":["a","b","c","d"]}'])
async def test_invalid_model_output_falls_back_without_retry(monkeypatch, reply):
    calls = []
    async def chat(**kwargs):
        async def invoke(messages):
            calls.append(1)
            return SimpleNamespace(content=reply)
        return SimpleNamespace(ainvoke=invoke)
    monkeypatch.setattr(planner, "get_chat", chat)
    plan, diagnostic = await planner.make_retrieval_plan("duration", "tenant-a", None)
    assert plan is None and diagnostic["status"] == "unavailable" and len(calls) == 1
    assert reply not in str(diagnostic)


@pytest.mark.asyncio
async def test_timeout_falls_back_once(monkeypatch):
    calls = []
    async def chat(**kwargs):
        async def invoke(messages):
            calls.append(1)
            await asyncio.sleep(1)
        return SimpleNamespace(ainvoke=invoke)
    monkeypatch.setattr(planner, "get_chat", chat)
    monkeypatch.setattr(planner, "_TIMEOUT_SECONDS", 0.001)
    plan, diagnostic = await planner.make_retrieval_plan("duration", "tenant-a", None)
    assert plan is None and diagnostic["status"] == "timeout" and len(calls) == 1


@pytest.mark.asyncio
async def test_unique_grounding_retains_outside_selection_and_scopes_current_sources():
    contract, db = await resolve([requirement()], allowed_tables=["metrics"], selected_tables=[])
    assert len(contract["bindings"]) == 1 and contract["bindings"][0]["selected"] is False
    sql, params = db.calls[0]
    assert "c.tenant_id=:tenant" in sql and "c.schema_name=:schema" in sql
    assert "c.table_name=ANY(:allowed)" in sql and "c.is_stale" in sql and "t.is_stale" in sql
    assert "sensitivity_tag" in sql and params["hide_restricted"] is True
    assert params["allowed"] == ["metrics"]


@pytest.mark.asyncio
async def test_clearance_matches_existing_column_visibility_policy():
    _, db = await resolve([requirement()], clearance=Clearance(restricted=True))
    assert db.calls[0][1]["hide_restricted"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("patch,question,reason", [
    ({"source_quote": "duration over 1000 seconds"}, "duration more than 1 second", "unsupported_utterance_span"),
    ({"value": 1000}, "duration more than 1 second", "literal_not_in_quote"),
    ({"target": "invented"}, "duration more than 1 second", "unsupported_utterance_span"),
    ({"operator": "eq"}, "duration more than 1 second", "operator_not_in_quote"),
])
async def test_generated_facts_do_not_become_constraints(patch, question, reason):
    contract, _ = await resolve([requirement(**patch)], question)
    assert contract["bindings"] == [] and contract["unresolved"][0]["reason"] == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("quote,operator", [
    ("duration is greater than 1 second", "eq"),
    ("duration no more than 1 second", "gt"),
    ("duration no less than 1 second", "lt"),
    ("duration is not equal to 1 second", "eq"),
    ("duration not greater than 1 second", "gt"),
    ("duration is greater than 1 second and less than 5 seconds", "gt"),
])
async def test_quoted_operator_fragments_and_unproven_negation_remain_advisory(quote, operator):
    contract, _ = await resolve([requirement(source_quote=quote, operator=operator)], quote)
    assert not contract["bindings"]
    assert contract["unresolved"][0]["reason"] == "operator_not_in_quote"


@pytest.mark.asyncio
@pytest.mark.parametrize("quote,operator", [
    ("duration is greater than 1 second", "gt"),
    ("duration no more than 1 second", "lte"),
    ("duration no less than 1 second", "gte"),
    ("duration is not equal to 1 second", "ne"),
])
async def test_longest_explicit_operator_retains_its_proven_meaning(quote, operator):
    contract, _ = await resolve([requirement(source_quote=quote, operator=operator)], quote)
    assert contract["bindings"][0]["operator"] == operator
    assert not contract["unresolved"]


@pytest.mark.asyncio
async def test_ambiguous_synonyms_are_unresolved_not_guessed():
    contract, _ = await resolve([requirement()], rows=[row(), row(table_name="other")])
    assert not contract["bindings"] and contract["unresolved"][0]["reason"] == "ambiguous_identity"


@pytest.mark.asyncio
async def test_unit_conversion_uses_known_curated_unit_only():
    contract, _ = await resolve([requirement(unit="minute", source_quote="duration more than 1 minute")],
                                "duration more than 1 minute")
    assert contract["bindings"][0]["value"] == "60"
    assert semantics.check_semantic_contract("SELECT duration FROM s.metrics WHERE duration > 60", contract) == []
    assert semantics.check_semantic_contract("SELECT duration FROM s.metrics WHERE duration > 1", contract)
    unknown, _ = await resolve([requirement()], rows=[row(unit="payroll periods")])
    assert not unknown["bindings"] and unknown["unresolved"][0]["reason"] == "unit_conversion_unknown"


@pytest.mark.asyncio
async def test_filter_cannot_drop_explicit_units_or_contradict_unit_requirement():
    req = requirement(kind="filter", unit="minute", source_quote="duration more than 1 minute")
    contract, _ = await resolve([req], "duration more than 1 minute")
    assert contract["bindings"][0]["value"] == "60"
    uncertain, _ = await resolve([{**req, "unit": None}], "duration more than 1 minute")
    assert not uncertain["bindings"] and uncertain["unresolved"][0]["reason"] == "unit_requires_grounding"


@pytest.mark.asyncio
async def test_exact_units_and_ast_alias_qualification():
    contract, _ = await resolve([requirement()])
    assert semantics.check_semantic_contract("SELECT m.duration FROM s.metrics m WHERE m.duration > 1", contract) == []
    assert semantics.check_semantic_contract("SELECT m.duration FROM s.metrics m WHERE 1 < m.duration", contract) == []
    assert semantics.check_semantic_contract("SELECT duration FROM s.metrics WHERE duration > 1000", contract)
    assert semantics.check_semantic_contract("SELECT duration FROM other_schema.metrics WHERE duration > 1000", contract) == []
    assert semantics.check_semantic_contract("invalid SQL (((", contract) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", [
    "SELECT duration FROM metrics m JOIN other o ON m.id=o.id WHERE duration>1000",
    "SELECT duration FROM metrics WHERE duration / 1000 > 1",
    "SELECT duration FROM metrics WHERE duration > 1000 OR id=1",
    "SELECT duration FROM metrics WHERE NOT duration > 1",
])
async def test_ambiguous_or_complex_predicates_fail_open(sql):
    contract, _ = await resolve([requirement()])
    assert semantics.check_semantic_contract(sql, contract) == []


@pytest.mark.asyncio
async def test_inner_join_predicate_counts_without_weakening_missing_where_checks():
    contract, _ = await resolve([requirement()])
    good = "SELECT m.duration FROM s.metrics m INNER JOIN other o ON m.id=o.id AND m.duration>1"
    wrong = "SELECT m.duration FROM s.metrics m JOIN other o ON m.id=o.id AND m.duration>1000"
    assert semantics.check_semantic_contract(good, contract) == []
    assert semantics.check_semantic_contract(wrong, contract)
    # The unrelated outer join cannot suppress a genuine missing restriction.
    unrelated = "SELECT m.duration FROM s.metrics m LEFT JOIN other o ON m.id=o.id"
    assert semantics.check_semantic_contract(unrelated, contract)


@pytest.mark.asyncio
@pytest.mark.parametrize("join", ["LEFT", "RIGHT", "FULL"])
async def test_bound_outer_join_predicate_is_advisory(join):
    contract, _ = await resolve([requirement()])
    sql = f"SELECT m.duration FROM s.metrics m {join} JOIN other o ON m.id=o.id AND m.duration>1"
    assert semantics.check_semantic_contract(sql, contract) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("quote,operator,value", [
    ("start date in 3 days", "month", 3),
    ("start date in 2023 days", "year", 2023),
    ("start date during year 3", "month", 3),
    ("start date not in year 2023", "year", 2023),
    ("start date after year 2023", "year", 2023),
])
async def test_relative_or_unsupported_calendar_interpretations_remain_advisory(quote, operator, value):
    req = requirement(kind="temporal", target="start date", source_quote=quote,
                      operator=operator, value=value, unit=None)
    contract, _ = await resolve([req], quote,
        [row(column_name="start_date", synonyms=["start date"], unit=None, data_type="DATE")])
    assert not contract["bindings"]
    assert contract["unresolved"][0]["reason"] == "calendar_context_not_explicit"


@pytest.mark.asyncio
@pytest.mark.parametrize("quote,operator,value", [
    ("start date during month 3", "month", 3),
    ("start date during year 2023", "year", 2023),
    ("start date in 2023", "year", 2023),
])
async def test_explicit_calendar_equality_retains_supported_constraint(quote, operator, value):
    req = requirement(kind="temporal", target="start date", source_quote=quote,
                      operator=operator, value=value, unit=None)
    contract, _ = await resolve([req], quote,
        [row(column_name="start_date", synonyms=["start date"], unit=None, data_type="DATE")])
    assert contract["bindings"][0]["operator"] == operator


@pytest.mark.asyncio
async def test_dimension_aggregation_and_temporal_contracts():
    question = "average duration by region during year 2023"
    requirements = [requirement(kind="measure", source_quote="average duration", aggregation="avg", unit=None,
                                operator=None, value=None),
        requirement(kind="dimension", target="region", source_quote="by region", unit=None, operator=None, value=None),
        requirement(kind="temporal", target="year", source_quote="during year 2023", operator="year", value=2023, unit=None)]
    rows = [row(), row(column_name="region", business_description="region", synonyms=[], unit=None),
            row(column_name="day", business_description="year", synonyms=[], unit=None, data_type="DATE")]
    contract, _ = await resolve(requirements, question, rows)
    assert len(contract["bindings"]) == 3
    good = "SELECT region,AVG(duration) FROM s.metrics WHERE EXTRACT(YEAR FROM day)=2023 GROUP BY region"
    assert semantics.check_semantic_contract(good, contract, "oracle") == []
    wrong = "SELECT region,SUM(duration) FROM s.metrics WHERE EXTRACT(YEAR FROM day)=2024 GROUP BY region"
    issues = semantics.check_semantic_contract(wrong, contract, "oracle")
    assert len(issues) == 2
    equivalent = "SELECT region,AVG(duration) FROM s.metrics WHERE day>=DATE '2023-01-01' AND day<DATE '2024-01-01' GROUP BY region"
    assert semantics.check_semantic_contract(equivalent, contract, "oracle") == []


@pytest.mark.asyncio
async def test_existing_lookup_binding_requires_visible_current_endpoints():
    req = {"kind": "lookup", "target": "sick leave", "source_quote": "sick leave"}
    term = {"keyword": "sick leave", "table": "codes", "code_column": "code", "discriminator": "domain",
            "discriminator_value": "LV", "codes": ["003"]}
    visible = [row(table_name="codes", column_name="code"), row(table_name="codes", column_name="domain")]
    contract, _ = await resolve([req], "show sick leave", visible, resolved_terms=[term])
    assert contract["resolved_terms"] == [term]
    denied, _ = await resolve([req], "show sick leave", visible[:1], resolved_terms=[term])
    assert not denied["bindings"] and not denied["resolved_terms"]


@pytest.mark.asyncio
async def test_critic_uses_one_revision_and_same_contract_for_verification(monkeypatch):
    contract, _ = await resolve([requirement()])
    monkeypatch.setattr(settings, "semantic_critic_enabled", False)
    monkeypatch.setattr(settings, "critic_reverify_enabled", True)
    monkeypatch.setattr(settings, "critic_persist_mistakes_enabled", False)
    state = {"question": "duration more than 1 second", "generated_sql": "SELECT duration FROM metrics WHERE duration>1000",
             "grounded_semantic_contract": contract, "retrieval_options": {"plan_mode": "active", "plan_critic": True},
             "critic_retry_count": 0}
    first = await critic.semantic_critic_node(state, {"configurable": {"db": None}})
    assert first["critic_verdict"] == "fail" and first["critic_retry_count"] == 1
    state.update(first)
    failed = await critic.semantic_critic_node(state, {"configurable": {"db": None}})
    assert failed["critic_verdict"] == "fail_final" and "critic_feedback" not in failed
    state["generated_sql"] = "SELECT duration FROM metrics WHERE duration>1"
    fixed = await critic.semantic_critic_node(state, {"configurable": {"db": None}})
    assert fixed["critic_verdict"] == "verified_fix"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,flag", [("shadow", True), ("off", True), ("active", False)])
async def test_shadow_and_explicit_snapshot_disable_contract(monkeypatch, mode, flag):
    contract, _ = await resolve([requirement()])
    monkeypatch.setattr(settings, "semantic_critic_enabled", False)
    monkeypatch.setattr(settings, "retrieval_plan_critic_enabled", True)
    state = {"question": "duration more than 1 second", "generated_sql": "SELECT duration FROM metrics WHERE duration>1000",
             "grounded_semantic_contract": contract, "retrieval_options": {"plan_mode": mode, "plan_critic": flag}}
    verdict, issues, _ = await critic._review(state, None, state["generated_sql"])
    assert verdict == "skipped_disabled" and not issues


def test_critic_contract_export_is_complete_bounded_json():
    contract = {"bindings": [{"validated": True, "target": "duration", "value": 1},
                              {"validated": True, "target": "a" * 6000, "value": 2}]}
    exported = semantics.render_semantic_contract(contract, max_chars=200)
    assert json.loads(exported.split("\n")[-2]) == [contract["bindings"][0]]
    assert "value" in exported
