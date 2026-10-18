"""Preview shares retrieval/generation nodes and has no target execution path."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest

from app.core.clearance import Clearance
from app.modules.nl_query import service
from app.modules.nl_query.agent.nodes import sql_generator, table_selector
from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions

DS = "11111111-1111-1111-1111-111111111111"


class PreviewDB:
    def __init__(self):
        self.added = []
        self.flush_count = 0

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        self.flush_count += 1
        for row in self.added:
            if row.id is None:
                row.id = uuid.uuid4()


@pytest.fixture
def preview(monkeypatch):
    monkeypatch.setattr(service, "_assert_datasource_exists", AsyncMock())
    monkeypatch.setattr(service.context_builder, "ensure_index_fresh", AsyncMock())
    monkeypatch.setattr(service, "get_datasource_runtime_config", AsyncMock(return_value={"engine":"postgresql"}))
    selector = AsyncMock(return_value={"selected_tables":["T"], "code_domain_context":"code domains",
        "resolved_terms_context":"resolved terms", "column_evidence":{"columns":[], "table_columns":{}},
        "trusted_join_paths":[{"from_table":"T", "from_column":"ID", "to_table":"U", "to_column":"ID"}],
        "retrieval_vectors":{"cached":"[vector]"}})
    generator = AsyncMock(return_value={"generated_sql":"SELECT COUNT(*) AS n FROM S.T", "sql_model":"tenant-sql-model",
        "context_metrics":{"mode":"selective", "characters":100, "visible_column_count":3}})
    monkeypatch.setattr(table_selector, "table_selector_node", selector)
    monkeypatch.setattr(sql_generator, "sql_generator_node", generator)
    executor = AsyncMock()
    monkeypatch.setattr(service, "execute_sql", executor)
    graph = SimpleNamespace(ainvoke=AsyncMock())
    monkeypatch.setattr(service, "get_graph", lambda:graph)
    options = RetrievalOptions(fusion=True, graph_first=True, selective_context=True, rerank=False)
    monkeypatch.setattr(RetrievalOptions, "current", classmethod(lambda cls:options))
    return SimpleNamespace(db=PreviewDB(), selector=selector, generator=generator, executor=executor,
                           graph=graph, options=options)


async def generate(db, **kwargs):
    return await service.generate_sql_preview(DS, "S", "employee count", "tenant", "user", db, **kwargs)


@pytest.mark.asyncio
async def test_preview_reuses_shared_nodes_with_scope_clearance_grounding_and_context(preview):
    clearance = Clearance(confidential=True, restricted=True)
    result = await generate(preview.db, allowed_tables={"T", "U"}, clearance=clearance)
    preview.selector.assert_awaited_once()
    preview.generator.assert_awaited_once()
    state, config = preview.generator.call_args.args
    assert state["clearance"] == clearance.as_dict() and set(state["allowed_tables"]) == {"T", "U"}
    assert state["code_domain_context"] == "code domains" and state["resolved_terms_context"] == "resolved terms"
    assert state["column_evidence"] == {"columns":[], "table_columns":{}}
    assert state["trusted_join_paths"] and state["db_config"]["schema_name"] == "S"
    assert config["configurable"]["retrieval_options"] == preview.options
    assert set(result) == {"query_id", "sql", "tables_used", "model_used", "warning"}
    assert result["tables_used"] == ["T"] and result["model_used"] == "tenant-sql-model"
    assert result["warning"] is None
    assert preview.db.added[0].generated_sql == result["sql"]
    assert preview.db.added[0].tables_selected == ["T"]
    preview.executor.assert_not_awaited()
    preview.graph.ainvoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_preview_defaults_to_no_clearance_and_snapshots_server_options(preview, monkeypatch):
    async def selector(state, config):
        # Concurrent runtime configuration changes cannot change this request's
        # context policy after its table selection begins.
        monkeypatch.setattr(RetrievalOptions, "current", classmethod(lambda cls:RetrievalOptions()))
        return {"selected_tables":["T"]}
    preview.selector.side_effect = selector
    await generate(preview.db)
    state, config = preview.generator.call_args.args
    assert state["clearance"] == Clearance.none().as_dict()
    assert state["allowed_tables"] is None
    assert state["retrieval_options"]["selective_context"]
    assert config["configurable"]["retrieval_options"].selective_context


def enable_sufficiency(monkeypatch, preview, node):
    options = RetrievalOptions(fusion=True, graph_first=True, selective_context=True,
                               sufficiency=True, rerank=False)
    monkeypatch.setattr(RetrievalOptions, "current", classmethod(lambda cls:options))
    monkeypatch.setitem(sys.modules, "app.modules.nl_query.agent.nodes.retrieval_sufficiency",
                        SimpleNamespace(retrieval_sufficiency_node=node))


@pytest.mark.asyncio
async def test_preview_allows_one_sufficiency_retry_and_reuses_request_evidence(monkeypatch, preview):
    sufficiency = AsyncMock(side_effect=[
        {"retrieval_sufficiency":{"status":"retry"}, "retrieval_retry_count":1},
        {"retrieval_sufficiency":{"status":"ready"}},
    ])
    enable_sufficiency(monkeypatch, preview, sufficiency)
    selector_counts = []
    async def selector(state, config):
        selector_counts.append(state["retrieval_retry_count"])
        if len(selector_counts) > 1:
            assert state["retrieval_vectors"] == {"cached":"[vector]"}
        return {"selected_tables":["T"], "retrieval_vectors":{"cached":"[vector]"}}
    preview.selector.side_effect = selector
    await generate(preview.db)
    assert selector_counts == [0, 1]
    assert sufficiency.await_count == 2
    preview.generator.assert_awaited_once()
    preview.executor.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status, field, message", [
    ("clarify", "clarification_question", "Which accounting period?"),
    ("failed", "error_message", "Required schema objects are unavailable."),
])
async def test_preview_sufficiency_stops_before_generation_and_preserves_existing_shape(monkeypatch, preview, status, field, message):
    sufficiency = AsyncMock(return_value={"retrieval_sufficiency":{"status":status}, field:message})
    enable_sufficiency(monkeypatch, preview, sufficiency)
    with pytest.raises(RuntimeError, match=message.replace("?", r"\?")):
        await generate(preview.db)
    preview.generator.assert_not_awaited()
    preview.executor.assert_not_awaited()
    assert preview.db.added[0].error_message == message


@pytest.mark.asyncio
async def test_preview_never_retries_sufficiency_more_than_once(monkeypatch, preview):
    sufficiency = AsyncMock(return_value={"retrieval_sufficiency":{"status":"retry"}, "retrieval_retry_count":1})
    enable_sufficiency(monkeypatch, preview, sufficiency)
    with pytest.raises(RuntimeError, match="insufficient"):
        await generate(preview.db)
    assert preview.selector.await_count == 2 and sufficiency.await_count == 2
    preview.generator.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_permitted_tables_stop_preview_without_generation(preview):
    preview.selector.return_value = {"selected_tables":[], "error_message":"No permitted schema metadata."}
    with pytest.raises(RuntimeError, match="No permitted schema metadata"):
        await generate(preview.db, allowed_tables=set())
    preview.generator.assert_not_awaited()
    preview.executor.assert_not_awaited()


@pytest.mark.asyncio
async def test_preview_retains_sql_validation_warning_contract(preview):
    preview.generator.return_value = {"generated_sql":"DROP TABLE S.T", "sql_model":"tenant-sql-model"}
    result = await generate(preview.db)
    assert result["warning"].startswith("SQL validation warning:")
    assert result["sql"] == "DROP TABLE S.T"
    preview.executor.assert_not_awaited()


@pytest.mark.asyncio
async def test_preview_retains_unauthorized_table_warning_without_executing(preview):
    preview.generator.return_value = {"generated_sql":"SELECT id FROM S.OTHER", "sql_model":"tenant-sql-model"}
    result = await generate(preview.db, allowed_tables={"T"})
    assert "permission" in result["warning"] and "OTHER" in result["warning"]
    preview.executor.assert_not_awaited()
