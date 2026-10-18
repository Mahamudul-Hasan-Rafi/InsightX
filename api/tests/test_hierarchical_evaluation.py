"""Focused scorecard safety/provenance tests; no database or LLM required."""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from eval.datasets import get_suite
from eval.footprint import Footprint
from eval.hierarchical import (
    CHECKPOINTS, RERANKER_CASES, checkpoint_options, column_result_from_state,
    footprint_review, paired_changes, shadow_neutrality, summarize,
)
from eval.scope import assert_same_snapshot, validate_column_index, validate_table_index


@pytest.mark.asyncio
async def test_explicit_datasource_id_wins_even_with_different_registered_name(monkeypatch):
    from eval.runner import _resolve_datasource_id
    selected = "ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd"
    monkeypatch.setenv("EVAL_ORBHRM_DATASOURCE_ID", selected)
    suite = replace(get_suite("orbhrm"), datasource_name="old registration")
    result = type("Result", (), {"scalar": lambda self: selected})()
    db = type("DB", (), {"execute": AsyncMock(return_value=result)})()
    assert await _resolve_datasource_id(suite, db) == selected
    assert db.execute.await_count == 1
    sql, params = db.execute.call_args.args
    assert "is_active=true" in str(sql) and "tenant_id=:tid" in str(sql)
    assert params == {"id": selected, "tid": suite.tenant}
    assert "name" not in params


@pytest.mark.asyncio
async def test_invalid_or_unavailable_explicit_target_never_falls_back(monkeypatch):
    from eval.runner import _resolve_datasource_id
    suite = get_suite("orbhrm")
    db = type("DB", (), {"execute": AsyncMock()})()
    monkeypatch.setenv("EVAL_ORBHRM_DATASOURCE_ID", "not-a-uuid")
    with pytest.raises(ValueError, match="not a UUID"):
        await _resolve_datasource_id(suite, db)
    assert not db.execute.called
    monkeypatch.setenv("EVAL_ORBHRM_DATASOURCE_ID", "ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd")
    db.execute.return_value = type("Result", (), {"scalar": lambda self: None})()
    with pytest.raises(ValueError, match="another tenant"):
        await _resolve_datasource_id(suite, db)
    assert db.execute.await_count == 1


@pytest.mark.asyncio
async def test_name_fallback_is_validated_and_recorded_id_remains_fallback(monkeypatch):
    from eval.runner import _resolve_datasource_id
    monkeypatch.delenv("EVAL_ORBHRM_DATASOURCE_ID", raising=False)
    suite = get_suite("orbhrm")
    result = lambda value: type("Result", (), {"scalar": lambda self: value})()
    db = type("DB", (), {"execute": AsyncMock(side_effect=[result(None), result(suite.datasource_id)])})()
    assert await _resolve_datasource_id(suite, db) == suite.datasource_id
    assert db.execute.await_count == 2


def table_fixture():
    from app.modules.nl_query.context_builder import _build_table_document, table_heading
    table = {"table_name": "EMP", "description": "Employee records", "business_description": "Current employee master"}
    col = {"id": "source", "schema_name": "orbhrm", "table_name": "EMP", "column_name": "ID", "annotation": "Employee identifier"}
    index = {"table_name": "EMP", "embed_model": "model", "document_vector": "digest",
             "identity_vector": "digest", "embedded_text": _build_table_document("orbhrm", "EMP", table["description"], [col], []),
             "heading_text": table_heading("orbhrm", "EMP", table["description"], table)}
    return table, col, index


def test_preflight_checks_source_text_model_and_both_channels():
    table, col, index = table_fixture()
    assert validate_table_index([table], [col], [], [index], "orbhrm", "model",
        normalized=True, hide_restricted=True) == {"tables": 1, "headings": 1, "model_current": True}
    for field, value in (("embed_model", "old-model"), ("document_vector", None),
                         ("identity_vector", None), ("heading_text", "old heading"),
                         ("embedded_text", "old document")):
        with pytest.raises(ValueError):
            validate_table_index([table], [col], [], [{**index, field: value}], "orbhrm", "model",
                                 normalized=True, hide_restricted=True)


def test_preflight_rejects_empty_and_stale_membership():
    table, col, index = table_fixture()
    with pytest.raises(ValueError, match="empty"):
        validate_table_index([], [], [], [], "orbhrm", "model", normalized=True, hide_restricted=True)
    with pytest.raises(ValueError, match="membership"):
        validate_table_index([table], [col], [], [], "orbhrm", "model", normalized=True, hide_restricted=True)
    with pytest.raises(ValueError, match="membership"):
        validate_table_index([table], [col], [], [index, {**index, "table_name": "STALE"}],
                             "orbhrm", "model", normalized=True, hide_restricted=True)


def test_preflight_preserves_database_collation_order_and_deduplicates_relationships():
    from app.modules.nl_query.context_builder import _build_table_document
    table, col, index = table_fixture()
    # Simulate PostgreSQL collation ordering that differs from Python lexical
    # sorting. Exact document bytes must preserve the database's source order.
    columns = [{**col, "column_name": "ID_2"}, {**col, "column_name": "ID1"}]
    relationships = [{"from_table": "EMP", "from_column": "ID_2", "to_table": "Z", "to_column": "ID"},
                     {"from_table": "EMP", "from_column": "ID1", "to_table": "A", "to_column": "ID"}]
    index["embedded_text"] = _build_table_document("orbhrm", "EMP", table["description"], columns, relationships)
    validate_table_index([table], columns, relationships + [relationships[-1]], [index],
                         "orbhrm", "model", normalized=True, hide_restricted=True)


def test_column_preflight_rechecks_card_source_and_restricted_policy():
    from app.modules.nl_query.column_retrieval import column_identity
    table, col, _ = table_fixture()
    index = {"table_name": "EMP", "column_name": "ID", "column_annotation_id": "source",
             "embed_model": "model", "vector_digest": "digest", "identity_text": column_identity(col)}
    coverage = validate_column_index([col], [table], [index], "model")
    assert coverage["columns"] == 1 and coverage["legacy_description_fallback"] == 1
    for field, value in (("column_annotation_id", "other"), ("embed_model", "old"),
                         ("vector_digest", None), ("identity_text", "stale")):
        with pytest.raises(ValueError, match="stale"):
            validate_column_index([col], [table], [{**index, field: value}], "model")
    with pytest.raises(ValueError, match="empty"):
        validate_column_index([{**col, "sensitivity_tag": "restricted"}], [table], [index], "model")
    with pytest.raises(ValueError, match="empty"):
        validate_column_index([col], [{**table, "is_stale": True}], [index], "model")


@pytest.mark.parametrize("field", ("datasource_id", "tenant", "schema", "embedding_model", "sql_model",
    "model_config_fingerprint", "metadata_fingerprint", "table_index_fingerprint", "column_index_fingerprint"))
def test_comparison_rejects_scope_or_provenance_drift(field):
    snapshot = {field: "before"}
    assert_same_snapshot(snapshot, dict(snapshot))
    with pytest.raises(ValueError, match="changed"):
        assert_same_snapshot(snapshot, {field: "after"})


def test_checkpoint_options_are_bounded_isolated_and_shadow_has_no_critic():
    baseline = checkpoint_options("baseline")
    active = checkpoint_options("active")
    shadow = checkpoint_options("shadow")
    assert not baseline.fusion and not baseline.graph_first and baseline.plan_mode == "off"
    assert active.fusion and active.graph_first and active.selective_context and active.plan_mode == "active"
    assert not active.plan_critic and not active.sufficiency
    assert shadow.plan_mode == "shadow" and not shadow.plan_critic
    assert checkpoint_options("sufficiency").sufficiency
    assert not any(checkpoint_options(name).rerank for name in CHECKPOINTS)
    assert len(RERANKER_CASES) == len(set(RERANKER_CASES)) == 8
    with pytest.raises(ValueError):
        checkpoint_options("sql")


def test_unresolved_footprints_are_reported_and_alternatives_are_reviewed():
    missing = Footprint(tables={"EMP"}, columns={("EMP", "X")})
    assert footprint_review(missing, set())["reason"] == "unknown_physical_columns"
    missing.acceptable_columns[("EMP", "X")] = {("EMP", "Y")}
    assert footprint_review(missing, {("EMP", "Y")})["status"] == "validated"
    assert footprint_review(Footprint(), set())["reason"] == "no_reference_footprint"


def test_independent_column_metrics_use_raw_view_and_ignore_support_votes():
    hit = {"id": "a", "table_name": "EMP", "column_name": "ID", "fused_rank": 3}
    other = {**hit, "table_name": "OTHER", "fused_rank": 1}
    state = {"retrieval_views": [{"origin": "topic", "columns": [other]},
        {"origin": "raw", "columns": [hit]}, {"origin": "plan:0", "columns": [other]}],
        "column_evidence": {"table_columns": {"OTHER": [other]}}}
    result = column_result_from_state(state)
    assert result["columns"] == [hit] and result["parent_table_best_rank"] == {"EMP": 3}


def test_paired_required_displacement_and_summary_exclude_operational_failures():
    base = [{"case_id": "A", "retrieval": {"missing_tables": ["X"], "table_recall@12": .5}}]
    new = [{"case_id": "A", "retrieval": {"missing_tables": ["Y"], "table_recall@12": .5}}]
    paired = paired_changes(base, new)
    assert paired["regressions"] == paired["recoveries"] == ["A"]
    records = [{**new[0], "error": None, "elapsed_s": 2.0, "context_metrics": {}},
               {"case_id": "B", "error": "TimeoutError", "retrieval": {"table_recall@12": 0}}]
    summary = summarize(records)
    assert summary["cases"] == 1 and summary["failed_cases"] == ["B"]
    assert summary["metrics"]["table_recall@12"] == .5


def shadow_trial(case_id="A", trial=1, **changes):
    return {"case_id": case_id, "trial": trial, "selected_tables": ["EMP"],
            "prompt_fingerprint": "prompt", "error": None, **changes}


def test_complete_shadow_comparison_preserves_neutrality_and_detects_changes():
    reference = [shadow_trial(), shadow_trial(trial=2)]
    result = shadow_neutrality(reference, [dict(row) for row in reference])
    assert result["compared_trials"] == 2 and result["complete"] is True
    assert result["selected_tables_and_prompt_unchanged"] is True and result["differences"] == []
    changed = shadow_neutrality(reference, [shadow_trial(), shadow_trial(trial=2, prompt_fingerprint="changed")])
    assert changed["complete"] is True and changed["selected_tables_and_prompt_unchanged"] is False
    assert changed["differences"] == [{"case_id": "A", "trial": 2}]


@pytest.mark.parametrize("reference,shadow,compared", [
    ([], [], 0),
    ([shadow_trial()], [], 0),
    ([], [shadow_trial()], 0),
    ([shadow_trial()], [shadow_trial(error="TimeoutError")], 0),
    ([shadow_trial(error="TimeoutError")], [shadow_trial()], 0),
    ([shadow_trial()], [shadow_trial(prompt_fingerprint=None)], 0),
    ([shadow_trial()], [shadow_trial(selected_tables=None)], 0),
    ([shadow_trial(), shadow_trial(trial=2)], [shadow_trial()], 1),
    ([shadow_trial()], [shadow_trial(), shadow_trial("unmatched")], 1),
])
def test_incomplete_shadow_comparison_cannot_claim_neutrality(reference, shadow, compared):
    result = shadow_neutrality(reference, shadow)
    assert result["compared_trials"] == compared and result["complete"] is False
    assert result["selected_tables_and_prompt_unchanged"] is None


def test_partial_shadow_comparison_can_still_report_a_proven_difference():
    result = shadow_neutrality([shadow_trial(), shadow_trial(trial=2)],
        [shadow_trial(selected_tables=["OTHER"]), shadow_trial(trial=2, error="TimeoutError")])
    assert result["compared_trials"] == 1 and result["complete"] is False
    assert result["selected_tables_and_prompt_unchanged"] is False


def test_unresolved_footprints_without_trials_are_not_neutrality_evidence():
    placeholder = {"case_id": "unresolved", "retrieval": {}, "error": None}
    empty = shadow_neutrality([placeholder], [placeholder])
    assert empty["compared_trials"] == 0 and empty["selected_tables_and_prompt_unchanged"] is None
    valid = shadow_neutrality([placeholder, shadow_trial()], [placeholder, shadow_trial()])
    assert valid["compared_trials"] == 1 and valid["complete"] is True


@pytest.mark.asyncio
async def test_checkpoint_invokes_only_retrieval_and_context_with_one_sufficiency_retry(monkeypatch):
    from app.modules.nl_query import context_builder as cb
    from app.modules.nl_query.agent.nodes import table_selector, retrieval_sufficiency
    from app.modules.nl_query import column_retrieval
    from app.modules.nl_query import service
    from eval.hierarchical import retrieve_case
    from app.modules.nl_query.agent.nodes import sql_generator, sql_executor, context_loader

    async def forbidden(*args, **kwargs):
        raise AssertionError("SQL/index lifecycle must not run in retrieval evaluation")
    monkeypatch.setattr(sql_generator, "sql_generator_node", forbidden)
    monkeypatch.setattr(sql_executor, "sql_executor_node", forbidden)
    monkeypatch.setattr(context_loader, "context_loader_node", forbidden)
    monkeypatch.setattr(cb, "ensure_index_fresh", forbidden)
    monkeypatch.setattr(cb, "index_schema", forbidden)
    monkeypatch.setattr(service, "_initial_state", lambda *a, **kw: {
        "question": a[2], "datasource_id": a[0], "schema_name": a[1], "tenant_id": a[3],
        "clearance": {"read_restricted": False, "read_confidential": False}})
    hit = {"id": "c", "table_name": "EMP", "column_name": "ID", "fused_rank": 1}
    selection = AsyncMock(return_value={"selected_tables": ["EMP"], "q_vec_str": "cached-vector",
        "retrieval_vectors": {"cached": "cached-vector"},
        "retrieval_trace": [{"table": "EMP", "final_rank": 1}], "protected_tables": ["EMP"]})
    monkeypatch.setattr(table_selector, "table_selector_node", selection)
    sufficiency = AsyncMock(side_effect=[{"retrieval_retry_count": 1,
        "retrieval_sufficiency": {"status": "retry"}}, {"retrieval_sufficiency": {"status": "ready"}}])
    monkeypatch.setattr(retrieval_sufficiency, "retrieval_sufficiency_node", sufficiency)
    context = "-- Table: orbhrm.EMP\nCREATE TABLE EMP (\n    ID NUMBER\n);"
    render = AsyncMock(return_value=(context, []))
    monkeypatch.setattr(cb, "build_schema_context", render)
    monkeypatch.setattr(cb, "get_known_columns", AsyncMock(return_value={"EMP": {"ID"}}))
    monkeypatch.setattr(cb, "build_sql_prompt", lambda **kw: "local prompt " + kw["schema_context"])
    columns = AsyncMock(return_value={"columns": [hit]})
    monkeypatch.setattr(column_retrieval, "retrieve_columns", columns)
    case = {"id": "A", "question": "Show employees", "golden_sql": "SELECT ID FROM EMP"}
    suite = replace(get_suite("orbhrm"), schema="orbhrm")
    target = {"engine": "oracle", "sql_model": "sqlcoder", "embedding_model": "model"}
    fp = Footprint(tables={"EMP"}, columns={("EMP", "ID")})
    record, debug = await retrieve_case(case, suite, object(), target,
        checkpoint_options("sufficiency"), fp, {"status": "validated"})
    assert record["error"] is None and selection.await_count == sufficiency.await_count == 2
    assert selection.call_args.args[0]["retrieval_retry_count"] == 1
    assert selection.call_args.args[0]["retrieval_vectors"] == {"cached": "cached-vector"}
    assert columns.call_args.kwargs["q_vec_str"] == "cached-vector"
    assert columns.call_args.kwargs["q_embed_model"] == "model"
    assert render.call_args.kwargs["context_mode"] == "selective"
    assert record["context_metrics"]["visible_column_set_matches_validation"] is True
    assert record["retrieval"]["table_recall@12"] == 1
    assert record["retrieval"]["column_retrieval_recall@20"] == 1
    assert "retrieval_vectors" not in debug
