"""Live PG/pgvector/FTS tests in a rollback-only scratch schema.

No target database is accessed. No real credentials or annotation values are
copied into test fixtures. Scratch DDL/data disappear with transaction rollback.
"""
from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db.models.annotation import TableAnnotation, ColumnAnnotation
from app.db.models.datasource import Datasource
from app.modules.annotations.schemas import TableAnnotationPutPayload, ColumnAnnotationItem
from app.modules.annotations.service import put_table_annotations
from app.modules.nl_query import context_builder as cb, column_retrieval as cr


class Embeddings:
    def __init__(self):
        self.calls=[]
    async def aembed_documents(self,texts):
        self.calls.append(list(texts))
        return [[1.0]+[0.0]*1023 for _ in texts]
    async def aembed_query(self,question):
        return [1.0]+[0.0]*1023


@pytest_asyncio.fixture
async def pg(monkeypatch):
    if not settings.database_url.startswith("postgresql"):
        pytest.skip("live PostgreSQL required")
    engine = create_async_engine(settings.database_url,poolclass=NullPool,connect_args={"timeout":5})
    try:
        conn = await engine.connect()
    except Exception:
        await engine.dispose()
        pytest.skip("metadata PostgreSQL unavailable")
    transaction = await conn.begin()
    db = AsyncSession(bind=conn,expire_on_commit=False,join_transaction_mode="create_savepoint")
    namespace = "m3_test_"+uuid.uuid4().hex
    try:
        await conn.execute(text(f'CREATE SCHEMA "{namespace}"'))
        await conn.execute(text(f'SET LOCAL search_path TO "{namespace}",public'))
        for name in ("datasources","table_annotations","column_annotations","table_relationships", "m3_table_embeddings","m3_column_embeddings"):
            await conn.execute(text(f'CREATE TABLE "{namespace}".{name} (LIKE public.{name} INCLUDING ALL)'))
        ds = uuid.uuid4()
        db.add(Datasource(id=ds,name="test-datasource",tenant_id="test-tenant",engine="postgresql",
            host="example.invalid",port=5432,database_name="test",auth_method="password",
            encrypted_credentials="synthetic-test-placeholder"))
        db.add(TableAnnotation(datasource_id=ds,tenant_id="test-tenant",schema_name="S",table_name="T",description="Employee master."))
        db.add(ColumnAnnotation(datasource_id=ds,tenant_id="test-tenant",schema_name="S",table_name="T",column_name="DAYS",
            annotation="Working days.",data_type="NUMBER",unit="days",business_description="Payroll working days",
            pii_flag=True,data_quality_flag="stale",coverage_note="synthetic coverage"))
        db.add(ColumnAnnotation(datasource_id=ds,tenant_id="test-tenant",schema_name="S",table_name="T",column_name="SECRET",
            annotation="Restricted identifier.",data_type="VARCHAR",sensitivity_tag="restricted"))
        await db.flush()
        embed = Embeddings()
        fingerprint = {"value":"ollama:test-v1"}
        async def get_embed(**kwargs): return embed
        async def get_model(**kwargs): return fingerprint["value"]
        for module in (cb,cr):
            monkeypatch.setattr(module,"get_embeddings",get_embed)
            monkeypatch.setattr(module,"get_embed_fingerprint",get_model)
        async def graph(*args): return "test (unchanged)"
        monkeypatch.setattr(cb,"_build_age_graph",graph)
        monkeypatch.setattr(settings,"m3_column_index_enabled",True)
        monkeypatch.setattr(settings,"retrieval_normalized_table_identity_enabled",False)
        yield db,str(ds),embed,fingerprint
    finally:
        await db.close()
        await transaction.rollback()
        await conn.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_save_presence_and_structured_only_retention(pg):
    db,ds,_,_=pg
    result = await put_table_annotations(ds,"S","T","test-tenant",
        TableAnnotationPutPayload(grain="one row per employee",annotations=[ColumnAnnotationItem(column_name="DAYS",synonyms=["paid days"])]),db)
    col=next(c for c in result["column_annotations"] if c["column_name"]=="DAYS")
    assert result["description"]=="Employee master." and result["grain"]=="one row per employee"
    assert col["annotation"]=="Working days." and col["pii_flag"] and col["data_quality_flag"]=="stale"
    await put_table_annotations(ds,"S","T","test-tenant",TableAnnotationPutPayload(annotations=[
        ColumnAnnotationItem(column_name="NEW",unit="days")]),db)
    result = await put_table_annotations(ds,"S","T","test-tenant",TableAnnotationPutPayload(annotations=[
        ColumnAnnotationItem(column_name="NEW",annotation=None)]),db)
    assert next(c for c in result["column_annotations"] if c["column_name"]=="NEW")["unit"]=="days"


@pytest.mark.asyncio
async def test_live_d1_documents_reranker_context_and_ranking_unchanged(pg):
    from app.modules.nl_query.table_reranker import _catalogue
    db,ds,embed,model=pg
    await cb.index_schema(ds,"S","test-tenant",db,include_columns=False)
    before=(await db.execute(text("SELECT embedded_text,heading_text,embedding::text,heading_embedding::text FROM m3_table_embeddings"))).all()
    catalogue=await _catalogue(ds,"S","test-tenant",["T"],db)
    context=await cb.build_schema_context(ds,"S","test-tenant",["T"],db)
    ranking=await cb.select_relevant_tables(ds,"S","test-tenant","working days",db)
    await put_table_annotations(ds,"S","T","test-tenant",TableAnnotationPutPayload(
        business_description="Reviewed master",synonyms=["staff"],grain="one row per person",annotations=[
            ColumnAnnotationItem(column_name="DAYS",synonyms=["paid days"],extended_annotation="extended")]),db)
    embed.calls.clear()
    stats=await cb.index_schema(ds,"S","test-tenant",db,include_columns=False)
    assert stats["reembedded_tables"]==0 and not embed.calls
    assert before==(await db.execute(text("SELECT embedded_text,heading_text,embedding::text,heading_embedding::text FROM m3_table_embeddings"))).all()
    assert catalogue==await _catalogue(ds,"S","test-tenant",["T"],db)
    assert context==await cb.build_schema_context(ds,"S","test-tenant",["T"],db)
    assert ranking==await cb.select_relevant_tables(ds,"S","test-tenant","working days",db)


@pytest.mark.asyncio
async def test_live_column_dense_lexical_exact_scope_and_current_restriction(pg):
    db,ds,embed,model=pg
    stats=await cr.index_columns(ds,"S","test-tenant",db)
    assert stats["indexed_columns"]==1
    assert not any("SECRET" in t for batch in embed.calls for t in batch)
    result=await cr.retrieve_columns(ds,"S","test-tenant","paid working days DAYS",db,include_details=True)
    assert result["columns"][0]["exact_match"]
    assert result["columns"][0]["identity_dense_rank"]==1 and result["columns"][0]["lexical_rank"]==1
    assert result["columns"][0]["details"]["unit"]=="days"
    assert result["columns"][0]["details"]["extended_annotation"]=="Working days."
    assert result["columns"][0]["qualified_name"]=="S.T.DAYS"
    assert not (await cr.retrieve_columns(ds,"S","test-tenant","DAYS",db,allowed_tables=set()))["columns"]
    assert not (await cr.retrieve_columns(ds,"S","other-tenant","DAYS",db))["columns"]
    assert not (await cr.retrieve_columns(str(uuid.uuid4()),"S","test-tenant","DAYS",db))["columns"]
    # Classification change without reindex: all three channels must deny it.
    await db.execute(text("UPDATE column_annotations SET sensitivity_tag='restricted' WHERE column_name='DAYS'"))
    assert not (await cr.retrieve_columns(ds,"S","test-tenant","DAYS payroll working days",db))["columns"]


@pytest.mark.asyncio
async def test_live_degraded_model_scope_exact_schema_and_denials_before_limit(pg,monkeypatch):
    db,ds,embed,model=pg
    await cr.index_columns(ds,"S","test-tenant",db)
    model["value"]="ollama:test-v2"
    mismatched=await cr.retrieve_columns(ds,"S","test-tenant","S.T.DAYS",db,top_k=1)
    assert mismatched["columns"][0]["identity_dense_rank"] is None
    assert mismatched["columns"][0]["exact_match_evidence"]==["S.T.DAYS"]
    other=await cr.retrieve_columns(ds,"S","test-tenant","OTHER.T.DAYS",db)
    assert not any(c["exact_match"] for c in other["columns"])
    async def unavailable(**kwargs): raise RuntimeError("synthetic embedding outage")
    monkeypatch.setattr(cr,"get_embeddings",unavailable)
    degraded=await cr.retrieve_columns(ds,"S","test-tenant","working DAYS",db,top_k=1)
    assert degraded["columns"][0]["exact_match"] and degraded["degraded"]
    # A forbidden current source with an old vector must not consume top-k.
    await db.execute(text("UPDATE column_annotations SET sensitivity_tag='restricted' WHERE column_name='DAYS'"))
    assert not (await cr.retrieve_columns(ds,"S","test-tenant","working DAYS",db,top_k=1))["columns"]


@pytest.mark.asyncio
async def test_live_column_incremental_model_change_and_stale_eviction(pg):
    db,ds,embed,model=pg
    await cr.index_columns(ds,"S","test-tenant",db)
    row_id=(await db.execute(text("SELECT id FROM m3_column_embeddings"))).scalar()
    count=len(embed.calls)
    assert (await cr.index_columns(ds,"S","test-tenant",db))["reembedded_columns"]==0
    assert len(embed.calls)==count
    await db.execute(text("UPDATE column_annotations SET unit='hours' WHERE column_name='DAYS'"))
    assert (await cr.index_columns(ds,"S","test-tenant",db,table_name="T"))["reembedded_columns"]==1
    assert (await db.execute(text("SELECT id FROM m3_column_embeddings"))).scalar()==row_id
    model["value"]="ollama:test-v2"
    assert (await cr.index_columns(ds,"S","test-tenant",db))["reembedded_columns"]==1
    await db.execute(text("UPDATE column_annotations SET is_stale=true WHERE column_name='DAYS'"))
    assert (await cr.index_columns(ds,"S","test-tenant",db))["evicted_columns"]==1


@pytest.mark.asyncio
async def test_live_table_identity_only_refresh_and_model_changes_both_vectors(pg):
    db,ds,embed,model=pg
    await cb.index_schema(ds,"S","test-tenant",db,include_columns=False)
    embed.calls.clear()
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(settings,"retrieval_normalized_table_identity_enabled",True)
        await db.execute(text("UPDATE table_annotations SET synonyms='[\"staff\"]'::jsonb"))
        before=(await db.execute(text("SELECT embedded_text,embedding::text AS vector FROM m3_table_embeddings"))).first()
        stats=await cb.index_schema(ds,"S","test-tenant",db,include_columns=False)
        assert stats["reembedded_tables"]==1 and len(embed.calls)==1 and len(embed.calls[0])==1
        assert "SYNONYMS: staff" in embed.calls[0][0]
        after=(await db.execute(text("SELECT embedded_text,embedding::text AS vector FROM m3_table_embeddings"))).first()
        assert before==after
        embed.calls.clear()
        await db.execute(text("UPDATE table_annotations SET grain='one row per employee'"))
        assert await cb.index_single_table(ds,"S","T","test-tenant",db)
        # One column refresh and one table-identity refresh; full doc unchanged.
        assert any("GRAIN: one row per employee" in t for batch in embed.calls for t in batch)
        embed.calls.clear(); model["value"]="ollama:test-v2"
        await cb.index_schema(ds,"S","test-tenant",db,include_columns=False)
        assert len(embed.calls[0])==2
        assert not any("SECRET" in t for batch in embed.calls for t in batch)
    finally:
        monkey.undo()


@pytest.mark.asyncio
async def test_live_migration_downgrade_upgrade_preserves_legacy_and_quality(pg,monkeypatch):
    db,ds,_,_=pg
    root=Path(__file__).resolve().parents[1]/"alembic/versions"
    for name in ("0022_m3_column_identity_index","0021_normalized_annotations"):
        spec=importlib.util.spec_from_file_location(name,root/(name+".py")); module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        statements=[]
        monkeypatch.setattr(module,"op",SimpleNamespace(execute=statements.append))
        module.downgrade()
        for statement in statements: await db.execute(text(statement))
        statements.clear(); module.upgrade()
        for sql in statements:
            for statement in sql.split(";"):
                if statement.strip(): await db.execute(text(statement))
    row=(await db.execute(text("SELECT annotation,unit,data_quality_flag,coverage_note FROM column_annotations WHERE column_name='DAYS'"))).first()
    assert tuple(row)==("Working days.",None,"stale","synthetic coverage")
