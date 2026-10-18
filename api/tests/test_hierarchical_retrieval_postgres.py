"""Rollback-only PostgreSQL checks for hierarchical retrieval security.

The imported fixture creates a unique scratch schema, copies only metadata
table definitions and rolls its entire outer transaction back. Every annotation
and embedding here is synthetic. No target connection or real LLM is used.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.core.clearance import Clearance
from app.db.models.annotation import ColumnAnnotation, TableAnnotation, TableRelationship
from app.modules.nl_query import column_retrieval as cr, context_builder as cb, hierarchical_retrieval as hr
from app.modules.nl_query.retrieval_errors import RetrievalIndexUnavailable
from app.modules.nl_query.trusted_graph import load_column_visibility, load_trusted_relationships
from test_hierarchical_identity_postgres import pg  # noqa: F401 — shared scratch fixture


async def add_table(db, ds, name, *, schema="S", tenant="test-tenant", columns=None):
    db.add(TableAnnotation(datasource_id=uuid.UUID(ds), tenant_id=tenant, schema_name=schema,
                           table_name=name, description="Synthetic retrieval table."))
    rows = []
    for column, fields in (columns or {"ID":{}}).items():
        row = ColumnAnnotation(datasource_id=uuid.UUID(ds), tenant_id=tenant, schema_name=schema,
            table_name=name, column_name=column, annotation="Synthetic payroll working days.",
            business_description="Synthetic payroll working days", data_type="NUMBER", **fields)
        db.add(row)
        rows.append(row)
    await db.flush()
    return rows


async def add_relationship(db, ds, *, to_column="ID", method="manual", condition=None,
                           schema="S", tenant="test-tenant"):
    row = TableRelationship(datasource_id=uuid.UUID(ds), tenant_id=tenant, schema_name=schema,
        from_table="T", from_column="DAYS", to_table="U", to_column=to_column,
        relationship_type="many-to-one", discovery_method=method, join_condition=condition,
        is_discovered=method != "manual")
    db.add(row)
    await db.flush()
    return row


@pytest.mark.asyncio
async def test_live_all_column_channels_authorize_before_candidate_limit(pg):
    db, ds, _, _ = pg
    # More forbidden exact/dense/FTS candidates than the service's depth20.
    # A post-LIMIT grant filter would leave the permitted result missing.
    for index in range(25):
        await add_table(db, ds, f"A_DENIED_{index:02}", columns={"MATCHCODE":{}})
    await add_table(db, ds, "Z_ALLOWED", columns={"MATCHCODE":{}})
    await cr.index_columns(ds, "S", "test-tenant", db)
    unrestricted = await cr.retrieve_columns(ds, "S", "test-tenant", "payroll working days MATCHCODE", db, top_k=1)
    assert unrestricted["columns"][0]["table_name"].startswith("A_DENIED_")
    result = await cr.retrieve_columns(ds, "S", "test-tenant", "payroll working days MATCHCODE", db,
                                       allowed_tables={"Z_ALLOWED"}, top_k=1)
    (hit,) = result["columns"]
    assert hit["qualified_name"] == "S.Z_ALLOWED.MATCHCODE"
    assert hit["exact_rank"] == hit["identity_dense_rank"] == hit["lexical_rank"] == 1
    assert not (await cr.retrieve_columns(ds, "S", "test-tenant", "MATCHCODE", db,
                                          allowed_tables=set(), top_k=1))["columns"]


@pytest.mark.asyncio
async def test_live_shared_column_index_excludes_restricted_even_for_cleared_metadata(pg):
    db, ds, embed, _ = pg
    await cr.index_columns(ds, "S", "test-tenant", db)
    # Clearance permits SQL context to see SECRET; it deliberately does not
    # change the shared first-stage column-index policy.
    visible, _ = await load_column_visibility(ds, "S", "test-tenant", db,
        allowed_tables={"T"}, clearance=Clearance(restricted=True))
    assert "SECRET" in visible["T"]
    indexed = (await db.execute(text("SELECT column_name FROM m3_column_embeddings"))).scalars().all()
    assert indexed == ["DAYS"]
    assert not any("SECRET" in card for batch in embed.calls for card in batch)
    result = await cr.retrieve_columns(ds, "S", "test-tenant", "S.T.SECRET restricted identifier", db, include_details=True)
    assert all(hit["column_name"] != "SECRET" and not hit["exact_match"] for hit in result["columns"])
    # A classification edit takes effect immediately, before reindex evicts
    # the previous vector/FTS text; all three candidate channels recheck it.
    await db.execute(text("UPDATE column_annotations SET sensitivity_tag='restricted' WHERE column_name='DAYS'"))
    assert (await db.execute(text("SELECT count(*) FROM m3_column_embeddings"))).scalar() == 1
    assert not (await cr.retrieve_columns(ds, "S", "test-tenant", "S.T.DAYS payroll working days", db))["columns"]
    assert (await cr.index_columns(ds, "S", "test-tenant", db))["evicted_columns"] == 1


@pytest.mark.asyncio
async def test_live_exact_schema_case_tenant_and_datasource_isolation(pg):
    db, ds, _, _ = pg
    await add_table(db, ds, "T", schema="s", columns={"LOWER_SCOPE_ONLY":{}})
    await add_table(db, ds, "OTHER_TENANT", tenant="other-tenant", columns={"OTHER_TENANT_ONLY":{}})
    for schema, tenant in (("S", "test-tenant"), ("s", "test-tenant"), ("S", "other-tenant")):
        await cr.index_columns(ds, schema, tenant, db)
    upper = await cr.retrieve_columns(ds, "S", "test-tenant", "LOWER_SCOPE_ONLY OTHER_TENANT_ONLY DAYS", db)
    assert {hit["qualified_name"] for hit in upper["columns"]} == {"S.T.DAYS"}
    lower = await cr.retrieve_columns(ds, "s", "test-tenant", "LOWER_SCOPE_ONLY DAYS", db)
    assert {hit["qualified_name"] for hit in lower["columns"]} == {"s.T.LOWER_SCOPE_ONLY"}
    other = await cr.retrieve_columns(ds, "S", "other-tenant", "OTHER_TENANT_ONLY DAYS", db)
    assert {hit["qualified_name"] for hit in other["columns"]} == {"S.OTHER_TENANT.OTHER_TENANT_ONLY"}
    assert not (await cr.retrieve_columns(str(uuid.uuid4()), "S", "test-tenant", "DAYS", db))["columns"]
    assert not (await cr.retrieve_columns(ds, "S", "unknown-tenant", "DAYS", db))["columns"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["stale_column", "stale_table", "deleted_column"])
async def test_live_stale_or_deleted_source_cannot_survive_as_index_evidence(pg, change):
    db, ds, _, _ = pg
    await cr.index_columns(ds, "S", "test-tenant", db)
    sql = {
        "stale_column":"UPDATE column_annotations SET is_stale=true WHERE column_name='DAYS'",
        "stale_table":"UPDATE table_annotations SET is_stale=true WHERE table_name='T'",
        "deleted_column":"DELETE FROM column_annotations WHERE column_name='DAYS'",
    }[change]
    await db.execute(text(sql))
    assert (await db.execute(text("SELECT count(*) FROM m3_column_embeddings"))).scalar() == 1
    result = await cr.retrieve_columns(ds, "S", "test-tenant", "S.T.DAYS payroll working days", db, top_k=1)
    assert not result["columns"]
    assert (await cr.index_columns(ds, "S", "test-tenant", db))["evicted_columns"] == 1


@pytest.mark.asyncio
async def test_live_dense_model_provenance_filters_before_limit_and_preserves_exact_lexical(pg):
    db, ds, _, model = pg
    await add_table(db, ds, "U", columns={"HOURS":{}})
    await cr.index_columns(ds, "S", "test-tenant", db)
    await db.execute(text("UPDATE m3_column_embeddings SET embed_model='ollama:previous-test-model' WHERE table_name='T'"))
    dense = await cr.retrieve_columns(ds, "S", "test-tenant", "nonmatching synthetic query", db, top_k=1)
    (hit,) = dense["columns"]
    assert hit["table_name"] == "U" and hit["identity_dense_rank"] == 1
    assert hit["embed_model"] == model["value"]
    exact = await cr.retrieve_columns(ds, "S", "test-tenant", "S.T.DAYS working days", db, top_k=1)
    (hit,) = exact["columns"]
    assert hit["exact_match"] and hit["lexical_rank"] is not None and hit["identity_dense_rank"] is None
    assert hit["embed_model"] == "ollama:previous-test-model"
    assert exact["embed_model"] == model["value"]


@pytest.mark.asyncio
async def test_live_trusted_relationships_reject_unapproved_hidden_missing_and_foreign_rule_endpoints(pg):
    db, ds, _, _ = pg
    await add_table(db, ds, "U", columns={"ID":{}, "DOMAIN":{}, "SECRET_LINK":{"sensitivity_tag":"restricted"}})
    await add_table(db, ds, "PRIVATE", columns={"CODE":{}})
    manual = await add_relationship(db, ds, condition="S.T.DAYS = S.U.ID AND S.U.DOMAIN = 'DV'")
    fk = await add_relationship(db, ds, to_column="DOMAIN", method="fk_constraint")
    await add_relationship(db, ds, to_column="SECRET_LINK", method="value_overlap_verified")
    await add_relationship(db, ds, method="raw_candidate")
    await add_relationship(db, ds, to_column="MISSING")
    await add_relationship(db, ds, condition="S.T.DAYS = S.U.ID AND S.PRIVATE.CODE = 'DV'")
    await add_relationship(db, ds, condition="S.T.DAYS = S.U.ID AND S.U.SECRET_LINK = 1")
    edges = await load_trusted_relationships(ds, "S", "test-tenant", db, allowed_tables={"T", "U"})
    assert {edge["id"] for edge in edges} == {str(manual.id), str(fk.id)}
    assert not await load_trusted_relationships(ds, "S", "test-tenant", db, allowed_tables={"T"})
    assert not await load_trusted_relationships(ds, "s", "test-tenant", db, allowed_tables={"T", "U"})
    assert not await load_trusted_relationships(ds, "S", "other-tenant", db, allowed_tables={"T", "U"})
    await db.execute(text("UPDATE column_annotations SET is_stale=true WHERE table_name='U' AND column_name='DOMAIN'"))
    # The transformed manual rule becomes unusable along with the FK endpoint.
    assert not await load_trusted_relationships(ds, "S", "test-tenant", db, allowed_tables={"T", "U"})


@pytest.mark.asyncio
async def test_live_context_uses_current_authoritative_join_rule_instead_of_supplied_age_prose(pg):
    db, ds, _, _ = pg
    await add_table(db, ds, "U", columns={"ID":{}, "DOMAIN":{}})
    row = await add_relationship(db, ds, condition="S.T.DAYS = S.U.ID AND S.U.DOMAIN = 'DV'")
    supplied = [{"from_table":"T", "from_column":"DAYS", "to_table":"U", "to_column":"ID",
                 "join_condition":"S.T.DAYS = S.U.ID AND S.U.DOMAIN = 'OLD'", "source":"age"}]
    context, paths = await cb.build_schema_context(ds, "S", "test-tenant", ["T", "U"], db,
                                                   context_mode="legacy", trusted_join_paths=supplied)
    assert "CREATE TABLE S.U" in context and "SECRET" not in context
    assert len(paths) == 1 and paths[0]["join_condition"] == row.join_condition
    await db.execute(text("DELETE FROM table_relationships WHERE id=:id"), {"id":row.id})
    _, paths = await cb.build_schema_context(ds, "S", "test-tenant", ["T", "U"], db,
                                             context_mode="legacy", trusted_join_paths=supplied)
    assert paths == []


@pytest.mark.asyncio
async def test_live_current_table_membership_is_scoped_and_includes_unembedded_parents(pg):
    db, ds, _, _ = pg
    await add_table(db, ds, "ALLOWED")
    await add_table(db, ds, "DENIED")
    await add_table(db, ds, "STALE")
    await add_table(db, ds, "OTHER_SCHEMA", schema="s")
    db.add(ColumnAnnotation(datasource_id=uuid.UUID(ds), tenant_id="test-tenant", schema_name="S",
        table_name="COLUMN_ONLY", column_name="ID", data_type="NUMBER", annotation=""))
    await db.flush()
    await db.execute(text("UPDATE table_annotations SET is_stale=true WHERE table_name='STALE'"))
    permitted = {"T", "ALLOWED", "COLUMN_ONLY", "STALE"}
    assert await hr.current_tables(ds, "S", "test-tenant", db, permitted) == {"T", "ALLOWED", "COLUMN_ONLY"}
    assert await hr.current_tables(ds, "S", "test-tenant", db, set()) == set()
    assert await hr.current_tables(ds, "S", "other-tenant", db, permitted) == set()
    assert await hr.current_tables(ds, "s", "test-tenant", db, None) == {"OTHER_SCHEMA"}
    await db.execute(text("UPDATE column_annotations SET is_stale=true WHERE table_name='COLUMN_ONLY'"))
    assert "COLUMN_ONLY" not in await hr.current_tables(ds, "S", "test-tenant", db, permitted)


@pytest.mark.asyncio
async def test_live_table_lexical_fallback_filters_current_sources_and_grants_before_limit(pg):
    db, ds, embed, _ = pg
    from unittest.mock import AsyncMock
    for name in ("A_STALE", "A_DELETED", "A_DENIED", "Z_ALLOWED"):
        await add_table(db, ds, name)
    await cb.index_schema(ds, "S", "test-tenant", db, include_columns=False)
    await db.execute(text("UPDATE table_annotations SET is_stale=true WHERE table_name='A_STALE'"))
    await db.execute(text("DELETE FROM column_annotations WHERE table_name='A_DELETED'"))
    await db.execute(text("DELETE FROM table_annotations WHERE table_name='A_DELETED'"))
    # Keep obsolete vectors deliberately; current metadata and table grants
    # must be checked before lexical ranking/limits after a provider outage.
    embed.aembed_query = AsyncMock(side_effect=RuntimeError("synthetic provider outage"))
    channels = {}
    tables, vector = await cb.select_relevant_tables(ds, "S", "test-tenant", "synthetic retrieval", db,
        top_k=1, allowed_tables={"A_STALE", "A_DELETED", "Z_ALLOWED"},
        channel_depth=30, channel_diagnostics=channels)
    assert tables == ["Z_ALLOWED"] and vector is None
    assert channels["channels"]["lexical"] == {"status": "ok", "count": 1}


@pytest.mark.asyncio
async def test_live_column_fts_failure_preserves_outer_request_transaction(pg):
    db, ds, _, _ = pg
    await cr.index_columns(ds, "S", "test-tenant", db)
    # Fault injection is confined to the fixture's rollback-only scratch copy.
    await db.execute(text("ALTER TABLE m3_column_embeddings RENAME COLUMN identity_text TO unavailable_identity_text"))
    with pytest.raises(RetrievalIndexUnavailable, match="temporarily unavailable"):
        await cr.retrieve_columns(ds, "S", "test-tenant", "working days", db)
    assert (await db.execute(text("SELECT 1"))).scalar() == 1
    assert (await db.execute(text("SELECT count(*) FROM table_annotations WHERE table_name='T'"))).scalar() == 1
