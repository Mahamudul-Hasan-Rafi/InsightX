"""Metadata outages stay operational and never discard prior request writes.

The fake models PostgreSQL's failed-transaction state: swallowing a SQL error
still makes savepoint release fail until that savepoint has been rolled back.
Provider calls and schema retrieval are injected; no target SQL is executed.
"""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.modules.nl_query import column_retrieval as cr, context_builder as cb
from app.modules.nl_query import hierarchical_retrieval as hr
from app.modules.nl_query.agent.nodes import retrieval_sufficiency as rs
from app.modules.nl_query.retrieval_errors import metadata_savepoint, RetrievalIndexUnavailable

DS = "00000000-0000-0000-0000-000000000001"
MODEL = "test:model"
VECTOR = json.dumps([0.0] * 1024)
HIT = dict(id="00000000-0000-0000-0000-000000000002", schema_name="S", table_name="T",
           column_name="DAYS", embed_model=MODEL)


class Rows:
    def __init__(self, rows=(), scalar=None):
        self.rows, self.value = list(rows), scalar

    def mappings(self):
        return self

    def all(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None

    def scalar(self):
        return self.value

    def scalars(self):
        # SQLAlchemy projects the first column for the join-hub read. Keep
        # that result API available so operational-failure tests reach their
        # injected semantic-binding fault instead of failing in the mock.
        values = [next(iter(row.values())) if isinstance(row, dict)
                  else row[0] if isinstance(row, (list, tuple)) else row
                  for row in self.rows]
        return Rows(values)


class TransactionDB:
    def __init__(self, *, fail=None, available=True, source=True, response=None):
        self.fail, self.available, self.source, self.response = fail, available, source, response
        self.aborted, self.local_rollbacks = False, 0
        self.pending_writes = ["earlier request-owned write"]
        self.calls = []

    @asynccontextmanager
    async def begin_nested(self):
        before = self.aborted
        try:
            yield
        except BaseException:
            self.aborted = before
            self.local_rollbacks += 1
            raise
        else:
            if self.aborted:
                self.aborted = before
                self.local_rollbacks += 1
                raise SQLAlchemyError("aborted savepoint")

    async def execute(self, sql, params=None):
        query = str(sql)
        self.calls.append((query, dict(params or {})))
        if self.aborted or (self.fail and self.fail in query):
            self.aborted = True
            raise SQLAlchemyError("private driver details must not reach the client")
        if self.response:
            result = self.response(query, params)
            if result is not None:
                return result
        if "AS has_index" in query:
            return Rows([{"has_index": self.available, "has_source": self.source}])
        if "SELECT count(*)" in query or "COUNT(*)" in query:
            return Rows(scalar=int(self.available))
        if "FROM m3_column_embeddings" in query:
            return Rows([HIT])
        return Rows()

    async def rollback(self):
        raise AssertionError("A retrieval savepoint must not roll back the outer request")


def assert_healthy(db):
    assert not db.aborted
    assert db.pending_writes == ["earlier request-owned write"]


@pytest.fixture
def column_providers(monkeypatch):
    monkeypatch.setattr(cr.settings, "m3_column_index_enabled", True)
    fingerprint = AsyncMock(return_value=MODEL)
    provider = SimpleNamespace(aembed_query=AsyncMock(return_value=[0.0] * 1024))
    monkeypatch.setattr(cr, "get_embed_fingerprint", fingerprint)
    monkeypatch.setattr(cr, "get_embeddings", AsyncMock(return_value=provider))
    return fingerprint, provider


@pytest.mark.asyncio
async def test_savepoint_detects_swallowed_sql_error_without_outer_rollback():
    db = TransactionDB(fail="broken")
    with pytest.raises(RetrievalIndexUnavailable) as exc:
        async with metadata_savepoint(db):
            try:
                await db.execute("broken")
            except SQLAlchemyError:
                pass
    assert "private" not in str(exc.value)
    assert_healthy(db)
    await db.execute("healthy read")


@pytest.mark.asyncio
@pytest.mark.parametrize("statement", ["unnest(", "to_tsvector("])
async def test_column_exact_and_fts_sql_failure_is_operational(column_providers, statement):
    db = TransactionDB(fail=statement)
    with pytest.raises(RetrievalIndexUnavailable) as exc:
        await cr.retrieve_columns(DS, "S", "tenant", "T.DAYS", db)
    assert "private" not in str(exc.value)
    assert_healthy(db)


@pytest.mark.asyncio
async def test_column_dense_sql_failure_is_local_degradation(column_providers):
    db = TransactionDB(fail="e.embedding <=>")
    out = await cr.retrieve_columns(DS, "S", "tenant", "T.DAYS", db)
    assert out["columns"][0]["exact_match"]
    assert out["degraded"] == ["dense_unavailable:SQLAlchemyError"]
    assert_healthy(db)


@pytest.mark.asyncio
async def test_provider_embedding_failure_retains_exact_and_lexical(column_providers):
    column_providers[1].aembed_query.side_effect = RuntimeError("provider temporarily unavailable")
    db = TransactionDB()
    out = await cr.retrieve_columns(DS, "S", "tenant", "T.DAYS", db)
    assert out["columns"][0]["exact_match"] and out["columns"][0]["lexical_rank"] == 1
    assert out["degraded"] == ["dense_unavailable:RuntimeError"]
    assert_healthy(db)


@pytest.mark.asyncio
async def test_column_model_config_sql_failure_is_not_provider_degradation(monkeypatch, column_providers):
    db = TransactionDB(fail="model lookup")

    async def fingerprint(**kwargs):
        await kwargs["db"].execute("model lookup")

    monkeypatch.setattr(cr, "get_embed_fingerprint", fingerprint)
    with pytest.raises(RetrievalIndexUnavailable):
        await cr.retrieve_columns(DS, "S", "tenant", "T.DAYS", db)
    assert_healthy(db)


@pytest.mark.asyncio
async def test_missing_column_index_differs_from_no_indexable_permitted_sources(column_providers):
    missing = TransactionDB(available=False)
    with pytest.raises(RetrievalIndexUnavailable):
        await cr.retrieve_columns(DS, "S", "tenant", "DAYS", missing, allowed_tables={"T"})
    assert_healthy(missing)
    empty = TransactionDB(available=False, source=False)
    out = await cr.retrieve_columns(DS, "S", "tenant", "DAYS", empty, allowed_tables=set())
    assert out["columns"] == [] and out["degraded"] == []
    column_providers[0].assert_not_awaited()
    sql, params = empty.calls[0]
    assert "c.table_name=ANY(:allowed)" in sql and params["allowed"] == []
    assert "NOT coalesce(c.is_stale, false)" in sql and "'restricted'" in sql


@pytest.fixture
def hierarchy(monkeypatch):
    monkeypatch.setattr(hr.settings, "m3_column_index_enabled", True)
    monkeypatch.setattr(hr, "current_tables", AsyncMock(return_value={"T", "UNEMBEDDED"}))
    monkeypatch.setattr(hr, "get_embed_fingerprint", AsyncMock(return_value=MODEL))
    monkeypatch.setattr(hr, "retrieve_columns", AsyncMock(return_value={"columns":[], "degraded":[]}))

    async def rerank(**kwargs):
        return kwargs["fused"][:12], {"used":False}

    monkeypatch.setattr(hr.table_reranker, "rerank_tables", rerank)


@pytest.mark.asyncio
async def test_enabled_missing_index_is_explicit_operational_failure(hierarchy):
    db = TransactionDB(available=False)
    out = await hr.retrieve_hierarchical(DS, "S", "tenant", "amount", db,
        options=hr.RetrievalOptions(fusion=True, rerank=False))
    assert out["retrieval_status"] == "index_unavailable"
    assert out["error_message"] and not out["selected_tables"]
    assert "clarification_question" not in out
    assert_healthy(db)


@pytest.mark.asyncio
async def test_index_availability_does_not_require_every_parent_vector(hierarchy):
    db = TransactionDB()
    await hr._check_index_availability(DS, "S", "tenant", db,
        hr.RetrievalOptions(fusion=True), {"T", "UNEMBEDDED"})
    assert len(db.calls) == 2
    assert all("e.table_name=ANY(:allowed)" in sql for sql, _ in db.calls)
    assert all(params["allowed"] == ["T", "UNEMBEDDED"] for _, params in db.calls)


@pytest.mark.asyncio
async def test_no_indexable_columns_is_valid_hierarchical_scope(hierarchy):
    def response(query, params):
        if "SELECT count(*)" in query:
            return Rows(scalar=1 if "FROM m3_table_embeddings" in query else 0)
    db = TransactionDB(response=response)
    await hr._check_index_availability(DS, "S", "tenant", db,
        hr.RetrievalOptions(fusion=True), {"T"})
    assert len(db.calls) == 3 and "FROM column_annotations c" in db.calls[-1][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_empty_lexical_results_are_distinct_from_all_channel_failure(monkeypatch, hierarchy, failed):
    async def select(*args, **kwargs):
        kwargs["channel_diagnostics"].update(channels={"lexical":{"status":"unavailable" if failed else "ok",
            "count":0}}, degraded=["lexical_unavailable:SQLAlchemyError"] if failed else [])
        return [], None
    monkeypatch.setattr(hr.context_builder, "select_relevant_tables", select)
    db = TransactionDB()
    out = await hr.retrieve_hierarchical(DS, "S", "tenant", "nonmatching words", db,
        options=hr.RetrievalOptions(fusion=True, rerank=False))
    assert out["retrieval_status"] == ("index_unavailable" if failed else "empty")
    assert_healthy(db)


@pytest.mark.asyncio
async def test_swallowed_reranker_catalogue_sql_failure_cannot_report_readiness(monkeypatch, hierarchy):
    async def select(*args, **kwargs):
        kwargs["diagnostics"].append({"table":"T","document_dense_rank":1})
        return ["T"], VECTOR
    async def rerank(**kwargs):
        try:
            await kwargs["db"].execute("broken catalogue")
        except SQLAlchemyError:
            return ["T"], {"used":False,"reason":"catalogue_failure"}
    monkeypatch.setattr(hr.context_builder, "select_relevant_tables", select)
    monkeypatch.setattr(hr.table_reranker, "rerank_tables", rerank)
    db = TransactionDB(fail="broken catalogue")
    out = await hr.retrieve_hierarchical(DS, "S", "tenant", "amount", db,
        options=hr.RetrievalOptions(fusion=True))
    assert out["retrieval_status"] == "index_unavailable"
    assert_healthy(db)


@pytest.mark.asyncio
async def test_cache_model_read_failure_preserves_request_transaction(monkeypatch):
    from app.modules.model_config import service
    db = TransactionDB(fail="broken model config")
    async def config(**kwargs):
        await kwargs["db"].execute("broken model config")
    monkeypatch.setattr(service, "get_effective_config", config)
    with pytest.raises(RetrievalIndexUnavailable):
        await hr.effective_configuration_fingerprint("tenant", db)
    assert_healthy(db)


@pytest.mark.asyncio
async def test_cache_isolates_effective_sql_provider_and_endpoint(monkeypatch):
    from app.modules.model_config import service
    cfg = SimpleNamespace(provider_sql="ollama", provider_embed="ollama", use_cloud=False,
        ollama_sql_model="same-model-name", openrouter_sql_model="same-model-name",
        ollama_base_url="http://fake-local", openrouter_endpoint="http://fake-cloud")
    monkeypatch.setattr(service, "get_effective_config", AsyncMock(return_value=cfg))
    monkeypatch.setattr(hr, "get_embed_fingerprint", AsyncMock(return_value=MODEL))
    first = await hr.effective_configuration_fingerprint("tenant", None)
    cfg.provider_sql, cfg.use_cloud = "openrouter", True
    second = await hr.effective_configuration_fingerprint("tenant", None)
    cfg.openrouter_endpoint = "http://another-fake-cloud"
    third = await hr.effective_configuration_fingerprint("tenant", None)
    assert len({first, second, third}) == 3
    assert all(len(value) == 64 and "fake" not in value for value in (first, second, third))


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["visibility", "ambiguity"])
async def test_sufficiency_metadata_outage_cannot_request_clarification(monkeypatch, read):
    db = TransactionDB(fail="broken sufficiency")
    async def visibility(*args, **kwargs):
        if read == "visibility":
            await args[3].execute("broken sufficiency")
        return {"T":{"DAYS":{}}}, {}
    async def ambiguity(*args):
        await args[1].execute("broken sufficiency")
    monkeypatch.setattr(rs, "load_column_visibility", visibility)
    monkeypatch.setattr(rs, "_genuine_ambiguity", ambiguity)
    state = dict(datasource_id=DS, schema_name="S", tenant_id="tenant", question="days", selected_tables=["T"],
        retrieval_options={"sufficiency":True}, grounded_semantic_contract={"unresolved":[{"reason":"ambiguous_identity"}]})
    out = await rs.retrieval_sufficiency_node(state, {"configurable":{"db":db}})
    assert out["retrieval_sufficiency"]["status"] == "failed" and out["error_message"]
    assert "clarification_question" not in out and "route" not in out
    assert_healthy(db)


@pytest.mark.asyncio
async def test_column_endpoint_maps_index_unavailable_to_safe_503(monkeypatch):
    from fastapi import HTTPException
    from app.modules.nl_query import router
    from app.modules.nl_query.schemas import ColumnRetrievalRequest
    monkeypatch.setattr(cr.settings, "m3_column_index_enabled", True)
    monkeypatch.setattr(router, "get_datasource_name", AsyncMock(return_value="HR"))
    monkeypatch.setattr(router, "get_allowed_datasources", lambda user: {"HR"})
    monkeypatch.setattr(router, "get_allowed_tables", lambda user, ds: {"T"})
    monkeypatch.setattr(cr, "retrieve_columns", AsyncMock(side_effect=RetrievalIndexUnavailable("Schema retrieval metadata is temporarily unavailable.")))
    with pytest.raises(HTTPException) as exc:
        await router.retrieve_columns_endpoint(DS, ColumnRetrievalRequest(schema_name="S", question="days"),
            None, {"tenant_id":"tenant"})
    assert exc.value.status_code == 503 and "private" not in exc.value.detail


@pytest.mark.asyncio
async def test_selector_channel_diagnostics_survive_zero_candidate_rows(monkeypatch):
    monkeypatch.setattr(cb, "get_embed_fingerprint", AsyncMock(return_value=MODEL))
    monkeypatch.setattr(cb.settings, "retrieval_hybrid_enabled", True)
    db = TransactionDB(fail="<=>")
    channel_diagnostics = {}
    names, vector = await cb.select_relevant_tables(DS, "S", "tenant", "words", db,
        q_vec_str=VECTOR, q_embed_model=MODEL, channel_diagnostics=channel_diagnostics)
    assert names == [] and vector == VECTOR
    assert channel_diagnostics["channels"]["document"]["status"] == "unavailable"
    assert channel_diagnostics["channels"]["heading"]["status"] == "unavailable"
    assert channel_diagnostics["channels"]["lexical"] == {"status":"ok","count":0}
    assert len(channel_diagnostics["degraded"]) == 2
    assert_healthy(db)


@pytest.mark.asyncio
async def test_post_grounding_binding_failure_is_operational_and_isolated(monkeypatch):
    from app.modules.nl_query.agent.nodes import table_selector as ts
    from app.modules.nl_query import retrieval_semantics
    monkeypatch.setattr(ts, "enrich_question", AsyncMock(return_value=""))
    result = {"selected_tables":["T"], "retrieval_plan":{"version":1},
        "retrieval_options":{"plan_mode":"active", "plan_critic":True}, "retrieval_trace":[]}
    monkeypatch.setattr(hr, "retrieve_hierarchical", AsyncMock(return_value=result))
    async def grounding(state, db, selected, **kwargs):
        return selected
    monkeypatch.setattr(ts, "_with_value_grounding", grounding)
    db = TransactionDB(fail="broken binding")
    async def resolve(*args, **kwargs):
        await args[5].execute("broken binding")
    monkeypatch.setattr(retrieval_semantics, "resolve_semantic_requirements", resolve)
    out = await ts.table_selector_node(dict(datasource_id=DS, schema_name="S", tenant_id="tenant", question="days"),
        {"configurable":{"db":db}})
    assert out["retrieval_status"] == "index_unavailable" and out["error_message"]
    assert "clarification_question" not in out
    assert_healthy(db)


@pytest.mark.asyncio
async def test_post_grounding_non_sql_failure_explicitly_clears_prior_contract(monkeypatch):
    from app.modules.nl_query.agent.nodes import table_selector as ts
    from app.modules.nl_query import retrieval_semantics
    monkeypatch.setattr(ts, "enrich_question", AsyncMock(return_value=""))
    old_contract = {"bindings":[{"table":"T", "column":"DAYS", "kind":"measure"}], "unresolved":[]}
    result = {"selected_tables":["T"], "retrieval_plan":{"version":1},
        "retrieval_options":{"plan_mode":"active", "plan_critic":True}, "retrieval_trace":[],
        "grounded_semantic_contract": old_contract}
    monkeypatch.setattr(hr, "retrieve_hierarchical", AsyncMock(return_value=result))

    async def grounding(state, db, selected, **kwargs):
        return selected

    monkeypatch.setattr(ts, "_with_value_grounding", grounding)
    monkeypatch.setattr(retrieval_semantics, "resolve_semantic_requirements",
        AsyncMock(side_effect=ValueError("synthetic optional resolver failure")))
    db = TransactionDB()
    state = dict(datasource_id=DS, schema_name="S", tenant_id="tenant", question="days",
        grounded_semantic_contract=old_contract, retrieval_retry_count=1)
    out = await ts.table_selector_node(state, {"configurable":{"db":db}})
    merged = {**state, **out}
    assert merged["grounded_semantic_contract"] == {"bindings":[], "unresolved":[]}
    assert merged["selected_tables"] == ["T"] and not merged.get("error_message")
    assert out["retrieval_diagnostics"][-1] == {"stage":"semantic_binding", "error":"ValueError"}
    assert_healthy(db)
