"""Selective metadata is a prose policy, never an existence/authorization policy."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest

from app.modules.nl_query import context_builder as cb
from app.modules.nl_query import trusted_graph

DS = "11111111-1111-1111-1111-111111111111"
MODEL = "ollama:test-identity"


class Rows:
    def __init__(self, rows=(), scalar=0):
        self.rows, self.value = list(rows), scalar

    def mappings(self):
        return self

    def all(self):
        return self.rows

    def scalar(self):
        return self.value


class ContextDB:
    def __init__(self, columns, table=None, details=None, lookups=None):
        self.columns, self.details = columns, details or {}
        self.table = table or {"table_name":"T", "description":"Legacy table semantics",
                              "data_quality_flag":None, "coverage_note":None}
        self.lookups, self.calls = lookups or [], []

    async def execute(self, sql, params=None):
        query = str(sql)
        self.calls.append((query, params or {}))
        if "FROM table_annotations" in query and "SELECT table_name, description" in query:
            return Rows([self.table])
        if "c.id=ANY" in query:
            return Rows([{"id":key, **value} for key, value in self.details.items()
                         if str(key) in params["detail_ids"]])
        if "SELECT table_name, column_name" in query:
            return Rows([{"table_name":row["table_name"], "column_name":row["column_name"]}
                         for row in self.columns])
        if "FROM column_annotations" in query:
            return Rows(self.columns)
        if "FROM m3_code_lookup_sources" in query:
            return Rows(self.lookups)
        return Rows()


def column(name, **fields):
    return {"id":uuid.uuid4(), "table_name":"T", "column_name":name, "annotation":"legacy " + name,
            "data_type":"VARCHAR2(20)", "is_nullable":True, "is_primary_key":False,
            "is_foreign_key":False, "data_quality_flag":None, "coverage_note":None, **fields}


@pytest.fixture
def trusted(monkeypatch):
    mock = AsyncMock(return_value=[])
    monkeypatch.setattr(trusted_graph, "load_trusted_relationships", mock)
    return mock


@pytest.mark.asyncio
async def test_selective_keeps_all_column_existence_and_validation_parity(monkeypatch, trusted):
    rows = [column("A"), column("B"), column("C")]
    pruner = AsyncMock(return_value={"T":{"A"}})
    monkeypatch.setattr(cb.column_pruner, "select_ddl_columns", pruner)
    db = ContextDB(rows)
    diagnostics = {}
    text, _ = await cb.build_schema_context(DS, "S", "tenant", ["T"], db,
        context_mode="selective", column_evidence=[{"table_name":"T", "column_name":"A"}], diagnostics=diagnostics)
    known = await cb.get_known_columns(DS, "S", "tenant", ["T"], db, context_mode="selective")
    assert known == {"T":{"A", "B", "C"}}
    assert all(f"    {name} VARCHAR2(20)" in text for name in known["T"])
    assert "legacy A" in text and "legacy B" not in text and "legacy C" not in text
    pruner.assert_not_awaited()
    assert diagnostics["visible_column_count"] == 3
    assert diagnostics["deep_column_count"] == 1
    assert diagnostics["complete_visible_columns"]


@pytest.mark.asyncio
async def test_full_retry_restores_all_prose_and_still_bypasses_pruning(monkeypatch, trusted):
    legacy = "Long operational detail. " * 30
    pruner = AsyncMock(return_value={"T":set()})
    monkeypatch.setattr(cb.column_pruner, "select_ddl_columns", pruner)
    db = ContextDB([column("A", annotation=legacy), column("B")])
    text, _ = await cb.build_schema_context(DS, "S", "tenant", ["T"], db, context_mode="full")
    assert " ".join(legacy.split()) in text and "legacy B" in text
    pruner.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_mode_renders_prior_context_and_prunes_as_before(monkeypatch):
    monkeypatch.setattr(cb.column_pruner, "select_ddl_columns", AsyncMock(return_value={"T":{"A"}}))
    db = ContextDB([column("A"), column("B")])
    text, _ = await cb.build_schema_context(DS, "S", "tenant", ["T"], db, context_mode="legacy")
    expected = (
        "-- Available tables in schema S (ONLY use these):\n--   S.T\n"
        "-- Do NOT invent or guess table names. Use ONLY the tables listed above.\n\n"
        "-- Table: S.T\n-- Description: Legacy table semantics\nCREATE TABLE S.T (\n"
        "    A VARCHAR2(20)  -- legacy A\n);\n"
    )
    assert text == expected
    assert all("business_description" not in query for query, _ in db.calls)


@pytest.mark.asyncio
async def test_normalized_deep_fields_and_table_semantics_are_used(trusted):
    row = column("AMOUNT", is_nullable=False)
    details = {row["id"]:{"business_description":"Payroll amount", "synonyms":["salary", "pay", "salary"],
                          "semantic_role":"measure", "unit":"BDT", "temporal_role":"pay period",
                          "value_semantics":{"sentinel_values":{"0":"not paid"}},
                          "extended_annotation":"Use approved payroll amounts."}}
    table = {"table_name":"T", "description":"Legacy operational table instructions",
             "business_description":"Payroll", "synonyms":["salary"], "grain":"one row per payment",
             "semantic_role":"transaction", "business_domains":["HR"],
             "extended_annotation":"Approved salary records", "data_quality_flag":None, "coverage_note":None}
    text, _ = await cb.build_schema_context(DS, "S", "tenant", ["T"], ContextDB([row], table, details),
        context_mode="selective", column_evidence=[str(row["id"])])
    for expected in ("Legacy operational table instructions", "Business description: Payroll",
                     "Grain: one row per payment", "Role: transaction", "Domains: HR", "Approved salary records",
                     "AMOUNT VARCHAR2(20) NOT NULL", "Payroll amount", "Synonyms: pay, salary",
                     "Unit: BDT", "Temporal role: pay period", '"sentinel_values"', "Use approved payroll amounts."):
        assert expected in text


def test_global_evidence_is_bounded_without_dropping_table_support():
    rows = [column(f"C{i}") for i in range(115)]
    targets = cb._column_detail_targets(
        [{"table_name":"T", "column_name":f"C{i}", "fused_rank":i+1} for i in range(115)], {"T":rows}, [], [])
    assert targets == {("T", f"C{i}") for i in range(20)}
    # Global budget never prevents the independent strongest matching columns
    # of another selected table from receiving detail.
    other = [{**column(f"X{i}"), "table_name":"U"} for i in range(5)]
    evidence = {"columns":[{"table_name":"T", "column_name":f"C{i}"} for i in range(25)],
                "table_support":{"U":[{"table_name":"U", "column_name":f"X{i}"} for i in range(5)]}}
    targets = cb._column_detail_targets(evidence, {"T":rows, "U":other}, [], [])
    assert {pair for pair in targets if pair[0] == "U"} == {("U", "X0"), ("U", "X1"), ("U", "X2")}


def test_ids_qualified_names_and_unauthorized_evidence_resolve_only_visible_rows():
    row = column("A", retrieval_id=uuid.uuid4())
    targets = cb._column_detail_targets({"columns":[str(row["retrieval_id"]), "S.T.A", "S.SECRET.PII"]},
                                        {"T":[row]}, [], [])
    assert targets == {("T", "A")}


def test_structural_temporal_and_declared_lookup_columns_always_get_detail():
    rows = [column("PK", is_primary_key=True), column("FK", is_foreign_key=True),
            column("DATE", data_type="DATE"), column("PERIOD", temporal_role="effective_start"),
            column("DATE_NUMBER", data_type="NUMBER", semantic_role="date"),
            column("JOIN"), column("DISCR"), column("CODE"), column("LABEL"), column("FILTER"), column("OTHER")]
    targets = cb._column_detail_targets(None, {"T":rows},
        [{"from_table":"T", "from_column":"JOIN", "to_table":"U", "to_column":"ID"}],
        [{"table_name":"T", "discriminator_column":"DISCR", "code_column":"CODE",
          "label_column":"LABEL", "filter_column":"FILTER"}])
    assert targets == {("T", row["column_name"]) for row in rows if row["column_name"] != "OTHER"}


@pytest.mark.asyncio
async def test_quality_and_runtime_warnings_survive_without_matching_evidence(trusted):
    rows = [column("MASKED", data_quality_flag="masked_constant", coverage_note="Constant 1; totals are fake"),
            column("SPARSE", annotation="SPARSELY POPULATED: only 1.0% of rows have a value — do not filter by it. Definition.")]
    text, _ = await cb.build_schema_context(DS, "S", "tenant", ["T"], ContextDB(rows), context_mode="selective")
    assert "Constant 1; totals are fake" in text and "SPARSELY POPULATED:" in text
    assert "Definition." not in text


@pytest.mark.asyncio
async def test_runtime_warning_is_not_replaced_by_normalized_deep_metadata(trusted):
    row = column("SPARSE", annotation="SPARSELY POPULATED: only 1.0% of rows have a value — do not filter by it. Definition.")
    details = {row["id"]:{"business_description":"Normalized definition", "extended_annotation":"Curated semantics"}}
    text, _ = await cb.build_schema_context(DS, "S", "tenant", ["T"], ContextDB([row], details=details),
        context_mode="selective", column_evidence=[str(row["id"])])
    assert "SPARSELY POPULATED:" in text and "Normalized definition" in text and "Curated semantics" in text


@pytest.mark.asyncio
async def test_deep_fetch_rechecks_current_authorization_before_id_filter(trusted):
    row = column("A")
    db = ContextDB([row])
    await cb.build_schema_context(DS, "S", "tenant", ["T"], db, context_mode="selective", column_evidence=[str(row["id"])])
    query, params = next((q, p) for q, p in db.calls if "c.id=ANY" in q)
    assert "c.datasource_id=:ds_id" in query and "c.tenant_id=:tid" in query
    assert "c.schema_name=:schema" in query and "c.table_name=ANY(:tables)" in query
    assert "c.sensitivity_tag IS DISTINCT FROM 'restricted'" in query and "NOT coalesce(c.is_stale,false)" in query
    assert params["hide_restricted"] and params["detail_ids"] == [str(row["id"])]
    assert all("SELECT *" not in q for q, _ in db.calls)


@pytest.mark.asyncio
async def test_trusted_bridges_revalidated_and_composite_extra_columns_receive_detail(monkeypatch):
    rows = [column("FK"), column("DOMAIN"), {**column("ID"), "table_name":"U"}]
    edge = {"from_table":"T", "from_column":"FK", "to_table":"U", "to_column":"ID",
            "relationship_type":"many-to-one", "discovery_method":"manual",
            "join_condition":"S.T.FK = S.U.ID AND S.T.DOMAIN = 'DV'"}
    loader = AsyncMock(return_value=[edge])
    monkeypatch.setattr(trusted_graph, "load_trusted_relationships", loader)
    supplied = [{**edge, "source":"age"}, {"from_table":"T", "from_column":"FK", "to_table":"HIDDEN", "to_column":"SECRET"}]
    diagnostics = {}
    db = ContextDB(rows)
    text, joins = await cb.build_schema_context(DS, "S", "tenant", ["T", "U"], db,
        context_mode="selective", trusted_join_paths=supplied, diagnostics=diagnostics)
    assert len(joins) == 1 and joins[0]["source"] == "age"
    assert joins[0]["join_condition"] == edge["join_condition"]
    assert "legacy DOMAIN" in text and "CREATE TABLE S.U" in text
    assert diagnostics["deep_column_count"] == 3
    assert loader.call_args.kwargs["allowed_tables"] == {"T", "U"}


class RetrievalDB:
    def __init__(self, *, fail_dense=False):
        self.calls, self.fail_dense = [], fail_dense
        self.savepoints = 0

    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints += 1
        yield

    async def execute(self, sql, params=None):
        query = str(sql)
        self.calls.append((query, dict(params or {})))
        if "COUNT(*)" in query:
            return Rows(scalar=2)
        if "ORDER BY embedding <=>" in query:
            if self.fail_dense:
                raise RuntimeError("dense failure")
            return Rows([{"table_name":"A"}, {"table_name":"B"}])
        if "heading_embedding <=>" in query:
            return Rows([{"table_name":"B"}, {"table_name":"A"}])
        if "ts_rank_cd" in query:
            return Rows([{"table_name":"B"}])
        return Rows([("A",), ("B",)])


@pytest.fixture
def embedding(monkeypatch):
    embedder = SimpleNamespace(aembed_query=AsyncMock(return_value=[0.0]*1024))
    factory = AsyncMock(return_value=embedder)
    monkeypatch.setattr(cb, "get_embeddings", factory)
    monkeypatch.setattr(cb, "get_embed_fingerprint", AsyncMock(return_value=MODEL))
    return factory, embedder


@pytest.mark.asyncio
async def test_selector_reuses_valid_vector_and_model_before_dense_limits(embedding):
    factory, embedder = embedding
    vector = json.dumps([0.0]*1024)
    db, diagnostics = RetrievalDB(), []
    names, returned = await cb.select_relevant_tables(DS, "S", "tenant", "amount", db,
        allowed_tables={"A", "B"}, diagnostics=diagnostics, q_vec_str=vector, q_embed_model=MODEL, channel_depth=60)
    assert returned == vector and names == ["B", "A"]
    factory.assert_not_awaited()
    embedder.aembed_query.assert_not_awaited()
    dense = [(sql, p) for sql, p in db.calls if "<=>" in sql]
    assert all("embed_model = :query_model" in sql for sql, _ in dense)
    assert all(params["query_model"] == MODEL and params["k"] == 60 for _, params in dense)
    assert all("table_name = ANY(:allowed)" in sql for sql, _ in dense)
    assert all("NOT coalesce(t.is_stale,false)" in sql for sql, _ in dense)
    assert next(params for sql, params in db.calls if "ts_rank_cd" in sql)["lex_k"] == 60
    assert diagnostics[0]["query_embed_model"] == MODEL


@pytest.mark.asyncio
@pytest.mark.parametrize("vector, model", [
    ("[1]", MODEL), (json.dumps([True]*1024), MODEL),
    (json.dumps([float("nan")]*1024), MODEL), (json.dumps([0.0]*1024), "different-model"),
])
async def test_invalid_reused_vector_uses_lexical_and_explicit_degraded_diagnostic(embedding, vector, model):
    db, diagnostics = RetrievalDB(), []
    names, returned = await cb.select_relevant_tables(DS, "S", "tenant", "amount", db,
        diagnostics=diagnostics, q_vec_str=vector, q_embed_model=model)
    assert names == ["B"] and returned is None
    assert not any("<=>" in query for query, _ in db.calls)
    assert diagnostics[0]["degraded"] == ["dense_unavailable:ValueError"]


@pytest.mark.asyncio
async def test_embedding_failure_preserves_new_lexical_but_legacy_fallback(embedding):
    factory, embedder = embedding
    embedder.aembed_query.side_effect = RuntimeError("unavailable")
    current, _ = await cb.select_relevant_tables(DS, "S", "tenant", "amount", RetrievalDB(), channel_depth=30)
    legacy, _ = await cb.select_relevant_tables(DS, "S", "tenant", "amount", RetrievalDB())
    assert current == ["B"] and legacy == ["A", "B"]


@pytest.mark.asyncio
async def test_explicit_degraded_path_keeps_lexical_even_when_hybrid_disabled(monkeypatch, embedding):
    monkeypatch.setattr(cb.settings, "retrieval_hybrid_enabled", False)
    embedding[1].aembed_query.side_effect = RuntimeError("unavailable")
    names, vector = await cb.select_relevant_tables(DS, "S", "tenant", "amount", RetrievalDB(), channel_depth=30)
    assert names == ["B"] and vector is None


@pytest.mark.asyncio
async def test_channel_failure_does_not_destroy_remaining_retrieval(embedding):
    db, diagnostics = RetrievalDB(fail_dense=True), []
    names, _ = await cb.select_relevant_tables(DS, "S", "tenant", "amount", db,
        q_vec_str=json.dumps([0.0]*1024), q_embed_model=MODEL, diagnostics=diagnostics)
    # Provenance lookup plus three independent channel reads are isolated.
    assert names == ["B", "A"] and db.savepoints == 4
    assert diagnostics[0]["degraded"] == ["document_unavailable:RuntimeError"]


@pytest.mark.asyncio
async def test_normal_depths_and_legacy_tuple_remain_compatible(embedding):
    db = RetrievalDB()
    result = await cb.select_relevant_tables(DS, "S", "tenant", "amount", db)
    assert isinstance(result, tuple) and len(result) == 2
    assert next(p for q, p in db.calls if "ORDER BY embedding <=>" in q)["k"] == 30
    assert next(p for q, p in db.calls if "ts_rank_cd" in q)["lex_k"] == 12
    assert db.savepoints == 0


@pytest.mark.asyncio
async def test_selector_depth_must_be_bounded(embedding):
    with pytest.raises(ValueError, match="channel_depth"):
        await cb.select_relevant_tables(DS, "S", "tenant", "amount", RetrievalDB(), channel_depth=101)
