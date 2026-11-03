"""Request orchestration contracts, without a provider or target SQL call."""
import json
from unittest.mock import AsyncMock

import pytest

from app.modules.nl_query import hierarchical_retrieval as hr
from app.modules.nl_query.retrieval_plan import RetrievalPlan
from app.modules.nl_query.result_cache import make_key


def hit(table, column, rank=1, exact=False):
    return {"id": f"{table}.{column}", "table_name": table, "column_name": column,
            "fused_rank": rank, "exact_match": exact}


@pytest.fixture
def pipeline(monkeypatch):
    tables = [f"T{i:02}" for i in range(24)] + ["EXTRA", "SUPPORT", "BRIDGE"]
    monkeypatch.setattr(hr, "current_tables", AsyncMock(return_value=set(tables)))
    monkeypatch.setattr(hr, "get_embed_fingerprint", AsyncMock(return_value="test:model-1"))
    monkeypatch.setattr(hr.settings, "m3_column_index_enabled", True)
    monkeypatch.setattr(hr.settings, "retrieval_table_top_k", 12)
    calls = []
    async def select(ds, schema, tenant, question, db, **kwargs):
        calls.append((question, kwargs))
        ordered = list(tables[:24])
        if question == "a facet":
            ordered = ["EXTRA"] + ordered
        kwargs["diagnostics"].extend({"table": table, "document_dense_rank": i,
            "identity_dense_rank": i, "lexical_rank": i, "fused_rank": i}
            for i, table in enumerate(ordered, 1))
        return ordered[:kwargs["top_k"]], json.dumps([1.] + [0.] * 1023)
    monkeypatch.setattr(hr.context_builder, "select_relevant_tables", select)
    async def columns(*args, **kwargs):
        if kwargs["allowed_tables"] is not None:
            table = next(iter(kwargs["allowed_tables"]))
            return {"columns": [hit(table, "DETAIL")], "degraded": []}
        return {"columns": [hit("EXTRA", "DAYS")], "degraded": []}
    monkeypatch.setattr(hr, "retrieve_columns", columns)
    async def rerank(**kwargs):
        protected = kwargs.get("protected_tables") or []
        return list(dict.fromkeys(protected + kwargs["fused"]))[:12], {"used": False}
    monkeypatch.setattr(hr.table_reranker, "rerank_tables", rerank)
    return calls


def test_column_count_is_one_parent_vote():
    narrow = [hit("A", "C", 1), hit("B", "C", 2)]
    wide = narrow + [hit("A", f"C{i}", i + 3) for i in range(115)]
    assert hr.parent_evidence(narrow)[0] == hr.parent_evidence(wide)[0]
    assert len(hr.parent_evidence(wide)[1]["A"]) == 3


@pytest.mark.asyncio
async def test_compact_graph_proposals_cannot_pin_out_reranker_choices(pipeline, monkeypatch):
    from app.modules.nl_query import trusted_graph
    monkeypatch.setattr(hr.settings, "retrieval_table_top_k", 6)
    calls = []
    async def expand(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return {"candidate_tables": [f"T{i:02}" for i in range(24)] + ["BRIDGE"],
                    "protected_tables": [f"T{i:02}" for i in range(11)],
                    "join_paths": [], "diagnostics": {}}
        assert kwargs["semantic_candidates"] == ["T00", "T20"]
        assert kwargs["protected_tables"] == ["T00", "T20"]
        return {"candidate_tables": ["T00", "T20", "BRIDGE"],
                "protected_tables": ["T00", "T20", "BRIDGE"],
                "join_paths": [], "diagnostics": {}}
    async def rerank(**kwargs):
        assert kwargs["top_k"] == 6 and not kwargs["fill_budget"]
        assert kwargs["protected_tables"] == []
        return ["T00", "T20"], {"used": True}
    monkeypatch.setattr(trusted_graph, "expand_candidates", expand)
    monkeypatch.setattr(hr.table_reranker, "rerank_tables", rerank)
    out = await hr.retrieve_hierarchical("11111111-1111-1111-1111-111111111111", "S", "tenant", "question", None,
        options=hr.RetrievalOptions(graph_first=True))
    assert out["selected_tables"] == ["T00", "T20", "BRIDGE"]
    assert out["graph_diagnostics"]["completion_added"] == ["BRIDGE"]


def test_compact_policy_changes_cache_identity(monkeypatch):
    before = hr.configuration_fingerprint()
    monkeypatch.setattr(hr.settings, "retrieval_table_top_k", 6 if hr.settings.retrieval_table_top_k != 6 else 12)
    assert hr.configuration_fingerprint() != before


def test_model_first_policy_changes_cache_identity(monkeypatch):
    monkeypatch.setattr(hr.settings, "retrieval_model_first_enabled", False)
    before = hr.configuration_fingerprint()
    monkeypatch.setattr(hr.settings, "retrieval_model_first_enabled", True)
    assert hr.configuration_fingerprint() != before


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [14, 18])
async def test_model_first_completes_rules_and_bridges_before_rrf_fill(monkeypatch, target):
    from app.modules.nl_query.agent.nodes import table_selector as selector
    from app.modules.nl_query import trusted_graph

    monkeypatch.setattr(hr.settings, "retrieval_table_top_k", target)
    calls = []

    async def expand(*args, **kwargs):
        seeds = list(kwargs["semantic_candidates"])
        calls.append(seeds)
        bridge = "BRIDGE" if len(calls) == 1 else "SECOND_BRIDGE"
        edge = {"id": str(len(calls)), "from_table": seeds[0],
                "to_table": bridge, "from_column": "ID", "to_column": "ID"}
        return {"protected_tables": sorted(set(seeds + [bridge])),
                "join_paths": [edge], "diagnostics": {"admitted_components": [
                    {"tables": [seeds[0], bridge], "relationship_ids": [edge["id"]]}]}}

    async def grounding(state, db, result, q_vec_str):
        return result

    async def rules(state, db, result):
        return {**result, "selected_tables": [*result["selected_tables"], "NEW_RULE_DEP"],
                "rule_required_tables": ["NEW_RULE_DEP"]}

    monkeypatch.setattr(trusted_graph, "expand_candidates", expand)
    monkeypatch.setattr(selector, "_with_value_grounding", grounding)
    monkeypatch.setattr(selector, "_with_query_rules", rules)
    result = await selector._complete_model_first_context(
        {"datasource_id": "11111111-1111-1111-1111-111111111111",
         "schema_name": "S", "tenant_id": "tenant", "allowed_tables": None}, None,
        {"selected_tables": ["EXACT", "MODEL", "RULE"], "protected_tables": ["EXACT"],
         "rule_required_tables": ["RULE"], "retrieval_rrf_candidates": [f"R{i}" for i in range(20)],
         "retrieval_trace": [], "retrieval_options": hr.RetrievalOptions(
             graph_first=True, model_first=True).state()})
    assert calls[0] == ["EXACT", "MODEL", "RULE"]
    assert calls[1] == ["EXACT", "MODEL", "RULE", "BRIDGE", "NEW_RULE_DEP"]
    assert result["selected_tables"][:4] == ["EXACT", "MODEL", "RULE", "BRIDGE"]
    assert result["selected_tables"][4:target] == [f"R{i}" for i in range(target - 4)]
    assert result["selected_tables"][target:] == ["NEW_RULE_DEP", "SECOND_BRIDGE"]
    assert {"EXACT", "RULE", "NEW_RULE_DEP", "BRIDGE", "SECOND_BRIDGE"} <= set(result["protected_tables"])
    assert result["graph_diagnostics"]["rrf_fill"] == [f"R{i}" for i in range(target - 4)]
    assert len(result["graph_diagnostics"]["admitted_components"]) == 2
    assert {path["id"] for path in result["trusted_join_paths"]} == {"1", "2"}


def test_best_facet_channel_preserves_baseline_window_and_pool():
    baseline = [f"T{i:02}" for i in range(24)] + ["BRIDGE"]
    order = hr.supplemental_order(baseline, {"EXTRA": 1, "T20": 2})
    assert order[:12] == baseline[:12]
    assert set(baseline) <= set(order)
    assert len(order) <= 36 and "EXTRA" in order


@pytest.mark.parametrize("count", [24, 36])
def test_disjoint_planner_results_cannot_consume_baseline_pool_slots(count):
    baseline = [f"B{i:02}" for i in range(count)]
    order = hr.supplemental_order(baseline, {f"P{i:02}": i+1 for i in range(24)})
    assert set(baseline) <= set(order) and len(order) == 36


@pytest.mark.asyncio
async def test_topic_physical_pin_survives_but_generated_facet_does_not(pipeline, monkeypatch):
    from app.modules.nl_query import retrieval_plan as rp
    monkeypatch.setattr(rp, "make_retrieval_plan", AsyncMock(return_value=(
        RetrievalPlan(facets=["EXTRA"]), {"status": "ok"})))
    out = await hr.retrieve_hierarchical("ds", "S", "tenant", "follow up", None,
        topic_question="SUPPORT", options=hr.RetrievalOptions(plan_mode="active", rerank=False))
    assert "SUPPORT" in out["protected_tables"]
    assert "EXTRA" not in out["protected_tables"]
    assert next(c for c in pipeline if c[0] == "EXTRA")[1]["suppress_query_telemetry"]


@pytest.mark.parametrize("question, expected", [
    ("read pyempmas", ["PYEMPMAS"]),
    ("read orbhrm.PYEMPMAS.ID", ["PYEMPMAS"]),
    ("read OTHER.PYEMPMAS", []),
    ("read X_PYEMPMAS or PYEMPMAS2", []),
    ('read "orbhrm"."PYEMPMAS"', ["PYEMPMAS"]),
])
def test_exact_table_boundaries_and_qualified_scope(question, expected):
    assert hr.exact_table_names(question, "orbhrm", {"PYEMPMAS"}) == expected


@pytest.mark.asyncio
async def test_flag_off_does_not_fetch_column_metadata_or_plan(pipeline, monkeypatch):
    columns = AsyncMock()
    monkeypatch.setattr(hr, "retrieve_columns", columns)
    out = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        topic_question="topic", options=hr.RetrievalOptions(rerank=False))
    assert out["selected_tables"] == [f"T{i:02}" for i in range(12)]
    assert [c[0] for c in pipeline] == ["topic"]
    hr.current_tables.assert_not_awaited()
    hr.get_embed_fingerprint.assert_not_awaited()
    columns.assert_not_awaited()


@pytest.mark.asyncio
async def test_raw_topic_views_reuse_vectors_and_only_retry_expands_depth(pipeline):
    opts = hr.RetrievalOptions(fusion=True, rerank=False)
    first = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        topic_question="topic", options=opts)
    assert [v["origin"] for v in first["retrieval_views"]] == ["raw", "topic"]
    assert all(c[1]["channel_depth"] is None for c in pipeline)
    pipeline.clear()
    second = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        topic_question="topic", options=opts, previous=first, retry=True)
    assert all(c[1]["channel_depth"] == 60 and c[1]["q_vec_str"] for c in pipeline)
    assert second["retrieval_vectors"] == first["retrieval_vectors"]


@pytest.mark.asyncio
async def test_exact_column_parent_without_table_embedding_is_protected(pipeline, monkeypatch):
    async def columns(*args, **kwargs):
        return {"columns": [hit("EXTRA", "DAYS", exact=True)], "degraded": []}
    monkeypatch.setattr(hr, "retrieve_columns", columns)
    out = await hr.retrieve_hierarchical("ds", "S", "tenant", "DAYS", None,
        options=hr.RetrievalOptions(fusion=True, rerank=False))
    assert "EXTRA" in out["protected_tables"] and "EXTRA" in out["selected_tables"]
    assert next(t for t in out["retrieval_trace"] if t["table"] == "EXTRA")["exact_pin"]


@pytest.mark.asyncio
async def test_model_enrichment_cannot_manufacture_exact_protection(pipeline, monkeypatch):
    async def columns(*args, **kwargs):
        return {"columns": [hit("EXTRA", "DAYS", exact=True)], "degraded": []}
    monkeypatch.setattr(hr, "retrieve_columns", columns)
    out = await hr.retrieve_hierarchical("ds", "S", "tenant", "give totals", None,
        topic_question="give totals EXTRA.DAYS", topic_source_question="give totals",
        options=hr.RetrievalOptions(fusion=True, rerank=False))
    assert "EXTRA" not in out["protected_tables"]


@pytest.mark.asyncio
async def test_scoped_table_column_support_never_creates_parent_votes(pipeline):
    out = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        options=hr.RetrievalOptions(fusion=True, rerank=False))
    assert out["column_evidence"]["table_columns"]["T00"]
    row = next(t for t in out["retrieval_trace"] if t["table"] == "T00")
    assert row["parent_evidence"] == []


@pytest.mark.asyncio
async def test_shadow_never_changes_final_ranks_or_reranker_pool(pipeline, monkeypatch):
    from app.modules.nl_query import retrieval_plan as rp
    monkeypatch.setattr(rp, "make_retrieval_plan", AsyncMock(return_value=(
        RetrievalPlan(facets=["a facet"]), {"status": "ok"})))
    off = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        options=hr.RetrievalOptions(rerank=False))
    shadow = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        options=hr.RetrievalOptions(plan_mode="shadow", rerank=False))
    assert off["selected_tables"] == shadow["selected_tables"]
    assert "EXTRA" in shadow["retrieval_shadow"]["candidate_tables"]
    assert all(t["table"] != "EXTRA" for t in shadow["retrieval_trace"])
    assert not shadow["grounded_semantic_contract"]["bindings"]


@pytest.mark.asyncio
async def test_planner_failure_is_not_retried_on_retrieval_retry(pipeline, monkeypatch):
    from app.modules.nl_query import retrieval_plan as rp
    planner = AsyncMock(return_value=(None, {"status": "timeout"}))
    monkeypatch.setattr(rp, "make_retrieval_plan", planner)
    opts = hr.RetrievalOptions(fusion=True, plan_mode="active", rerank=False)
    first = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None, options=opts)
    await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        options=opts, previous=first, retry=True)
    assert planner.await_count == 1


@pytest.mark.asyncio
async def test_retry_recovers_verified_required_object_at_final_cut(pipeline):
    previous = {"retrieval_sufficiency": {"required_objects": [
        {"table": "SUPPORT", "column": "AMOUNT", "reason": "resolved_object_missing"}]}}
    out = await hr.retrieve_hierarchical("ds", "S", "tenant", "raw", None,
        options=hr.RetrievalOptions(sufficiency=True, rerank=False), previous=previous, retry=True)
    assert "SUPPORT" in out["selected_tables"] and "SUPPORT" in out["protected_tables"]
    assert "retrieval_retry_requirement" in next(t for t in out["retrieval_trace"]
        if t["table"] == "SUPPORT")["protection_reasons"]


def test_all_existing_generation_retry_paths_restore_full_detail():
    for field in ("retry_count", "exec_retry_count", "critic_retry_count",
                  "empty_join_retry_count", "sparse_retry_count"):
        assert hr.generation_context_mode({"retrieval_options":
            hr.RetrievalOptions(selective_context=True).state(), field: 1}) == "full"


def test_cache_isolation_for_each_new_policy_and_version():
    opts = hr.RetrievalOptions(rerank=False)
    common = dict(question="raw", datasource_id="ds", schema_name="S", allowed_tables=None)
    base = make_key(**common, retrieval_fingerprint=hr.configuration_fingerprint(opts))
    for field, value in [("fusion", True), ("graph_first", True), ("selective_context", True),
                         ("plan_mode", "shadow"), ("plan_critic", True), ("sufficiency", True)]:
        changed = hr.RetrievalOptions.resolve({**opts.state(), field: value})
        assert make_key(**common, retrieval_fingerprint=hr.configuration_fingerprint(changed)) != base
    assert make_key(**common, retrieval_fingerprint="new-version") != base


@pytest.mark.asyncio
async def test_cache_fingerprint_carries_model_and_tenant_without_secret(monkeypatch):
    from types import SimpleNamespace
    from app.modules.model_config import service
    config = SimpleNamespace(provider_sql="ollama", provider_embed="ollama", use_cloud=False,
        ollama_sql_model="sql-A", ollama_base_url="http://test-endpoint", openrouter_sql_model="sql-A",
        openrouter_endpoint="http://cloud-endpoint")
    monkeypatch.setattr(service, "get_effective_config", AsyncMock(return_value=config))
    embed = AsyncMock(return_value="embed-A")
    monkeypatch.setattr(hr, "get_embed_fingerprint", embed)
    first = await hr.effective_configuration_fingerprint("tenant-A", None)
    embed.return_value = "embed-B"
    assert await hr.effective_configuration_fingerprint("tenant-A", None) != first
    assert len(first) == 64 and "sql-A" not in first
