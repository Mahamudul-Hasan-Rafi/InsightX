"""
tests/test_schema_exploration_access.py
────────────────────────────────────────
Access control for `@schema-exploration`, end to end over the FakeDB:
inaccessible datasources, tables and restricted columns never reach
retrieval, the graph, the model's context, or the response; the grant filter
is INSIDE every SQL statement that returns table rows; join paths that would
need an inaccessible table are dropped; and the comparison is
case-insensitive.
"""
from __future__ import annotations

import asyncio

from app.modules.nl_query.schema_exploration import context_builder, graph, retrieval, service
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig

from schema_exploration_fakes import (
    DS_ID, SCHEMA, TENANT, FakeDB, fake_embeddings, good_reply, make_get_chat, scope_for, user_with,
)

CFG = SchemaExplorationConfig(
    table_top_k=20, column_top_k=40, channel_depth=30, seed_tables=6,
    graph_max_depth=2, graph_max_nodes=40, context_token_budget=6000,
    max_columns_per_table=40, llm_timeout_seconds=5.0, llm_max_tokens=500,
)
QUESTION = "which tables hold branch information and how do they relate to accounts?"


def explore(user, replies=None, question=QUESTION, db=None, ds_name="corebank"):
    db = db or FakeDB(ds_name=ds_name)
    get_chat = make_get_chat(replies if replies is not None else [good_reply()])
    resp = asyncio.run(service.explore(
        question=question, datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, user_id="u1",
        scope=scope_for(user, ds_name), db=db, cfg=CFG,
        get_chat_fn=get_chat, embeddings_factory=fake_embeddings, audit=False,
    ))
    return resp, db, get_chat


def _prompt_text(get_chat) -> str:
    return "\n".join(m.content for call in get_chat.llm.calls for m in call)


# ── Retrieval: the filter is in the SQL, and top_k fills with accessible rows ─

def test_retrieval_applies_grant_inside_every_table_query():
    scope = scope_for(user_with(["BRANCH", "ACCOUNTS"]))
    db = FakeDB()
    res = asyncio.run(retrieval.retrieve(
        QUESTION, datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT,
        scope=scope, cfg=CFG, db=db, embeddings_factory=fake_embeddings))
    assert set(res.tables) <= {"BRANCH", "ACCOUNTS"}
    assert set(res.column_hits) <= {"BRANCH", "ACCOUNTS"}
    assert db.statements, "retrieval issued no SQL"
    for sql, params in db.statements:
        assert "ANY(:allowed_upper)" in sql, sql[:120]
        assert set(params["allowed_upper"]) == {"BRANCH", "ACCOUNTS"}
    # All six channels ran.
    assert set(res.channel_sizes) == {"document", "heading", "column_vector", "lexical", "column_lexical", "table_lexical"}


def test_admin_has_no_grant_predicate_and_sees_everything():
    scope = scope_for(user_with(admin=True))
    db = FakeDB()
    res = asyncio.run(retrieval.retrieve(
        QUESTION, datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT,
        scope=scope, cfg=CFG, db=db, embeddings_factory=fake_embeddings))
    assert all("allowed_upper" not in sql for sql, _ in db.statements)
    assert "SALARY_SECRETS" in res.tables


def test_identifier_matching_finds_abbreviated_column_names():
    # "branch" -> BR_CD via the underscore-part prefix rule; "accounts" -> ACCOUNTS.
    scope = scope_for(user_with(admin=True))
    db = FakeDB()
    res = asyncio.run(retrieval.retrieve(
        "where is the branch of each account stored?", datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT,
        scope=scope, cfg=CFG, db=db, embeddings_factory=fake_embeddings))
    assert "BR_CD" in res.column_hits.get("ACCOUNTS", []) or "BR_CD" in res.column_hits.get("BRANCH", [])
    assert res.terms == ["BRANCH", "ACCOUNT"]


def test_case_insensitive_grants():
    scope = scope_for(user_with(["branch", "accounts"]))       # lowercase roles, uppercase metadata
    assert scope.table_allowed("BRANCH") and scope.table_allowed("Accounts")
    resp, _, _ = explore(user_with(["branch", "accounts"]))
    assert {t.table_name for t in resp.tables} == {"BRANCH", "ACCOUNTS"}


# ── Datasource grant ─────────────────────────────────────────────────────────

def test_missing_datasource_grant_is_refused_before_any_retrieval():
    resp, db, get_chat = explore(user_with(["BRANCH", "ACCOUNTS"], ds=False))
    assert resp.tables == [] and "permission" in resp.summary
    assert db.statements == []                     # nothing was read
    assert get_chat.llm.calls == []                # no model call


def test_unresolvable_datasource_name_is_refused_for_non_admin_but_not_admin():
    resp, _, _ = explore(user_with(["BRANCH"]), ds_name=None)
    assert resp.tables == [] and "permission" in resp.summary
    resp, _, _ = explore(user_with(admin=True), ds_name=None)
    assert resp.tables


# ── Tables + columns never reach the model or the answer ─────────────────────

def test_inaccessible_tables_never_reach_context_or_response():
    resp, db, get_chat = explore(user_with(["BRANCH", "ACCOUNTS", "CUSTOMER"]))
    prompt = _prompt_text(get_chat)
    assert "SALARY_SECRETS" not in prompt and "Executive compensation" not in prompt
    # REGION is not granted: no table block, no description, and no edge
    # pointing at it — even though BRANCH's own REGION_CD column is shown.
    assert '<table name="REGION"' not in prompt and "Geographic regions" not in prompt
    assert "-> REGION." not in prompt
    assert "OLD_BRANCH" not in prompt                              # stale
    assert {t.table_name for t in resp.tables} <= {"BRANCH", "ACCOUNTS", "CUSTOMER"}
    assert not any("SALARY_SECRETS" in (r.from_table, r.to_table) for r in resp.relationships)
    assert not any("REGION" in p.path for p in resp.join_paths)


def test_restricted_column_hidden_without_clearance_and_shown_with_it():
    # An ordinary reader needs this datasource's column-clearance grant.
    # Administrators have full clearance under the merged guards contract.
    reply = good_reply(tables=[{"table_name": "CUSTOMER", "purpose": "kyc", "relevance": "primary", "columns": [
        {"column_name": "NID", "why_relevant": "national id"}, {"column_name": "CUST_NAME", "why_relevant": "name"}]}],
        relationships=[], join_paths=[])
    resp, db, get_chat = explore(user_with(["CUSTOMER"]), replies=[reply], question="where is customer identity stored?")
    assert "NID" not in _prompt_text(get_chat)
    cols = {c.column_name for t in resp.tables for c in t.columns}
    assert "NID" not in cols and "CUST_NAME" in cols
    assert all(params.get("hide_restricted") is True for sql, params in db.statements if "hide_restricted" in params)

    resp, _, get_chat = explore(user_with(["CUSTOMER"], restricted=True), replies=[reply], question="where is customer identity stored?")
    assert "NID" in _prompt_text(get_chat)
    cols = {c.column_name for t in resp.tables for c in t.columns}
    assert "NID" in cols


def test_column_clearance_from_another_datasource_does_not_grant_access():
    user = user_with(["CUSTOMER"])
    user["client_roles"].append("another-source:column:restricted:read")
    assert scope_for(user).hide_restricted is True
    assert scope_for(user_with(["CUSTOMER"], restricted=True)).hide_restricted is False


def test_restricted_table_is_removed_by_the_validator_even_if_the_model_names_it():
    # Defence in depth: feed the model a reply naming SALARY_SECRETS although
    # the grant excluded it from the context.
    reply = good_reply(tables=good_reply()["tables"] + [
        {"table_name": "SALARY_SECRETS", "purpose": "leak", "relevance": "primary", "columns": [{"column_name": "AMOUNT", "why_relevant": ""}]}],
        relationships=good_reply()["relationships"] + [
            {"from_table": "SALARY_SECRETS", "from_column": "ACCT_NO", "to_table": "ACCOUNTS", "to_column": "ACCT_NO", "explanation": ""}],
        join_paths=[{"description": "", "path": ["SALARY_SECRETS", "ACCOUNTS", "BRANCH"]}])
    resp, _, _ = explore(user_with(["BRANCH", "ACCOUNTS"]), replies=[reply])
    assert "SALARY_SECRETS" not in {t.table_name for t in resp.tables}
    assert not any("SALARY_SECRETS" in (r.from_table, r.to_table) for r in resp.relationships)
    assert not any("SALARY_SECRETS" in p.path for p in resp.join_paths)
    assert resp.stats["dropped_tables"] == 1 and resp.stats["dropped_relationships"] >= 1 and resp.stats["dropped_join_paths"] >= 1


# ── Graph: never through an inaccessible table ───────────────────────────────

def test_bfs_and_paths_never_cross_an_unpermitted_table():
    # ACCOUNTS and REGION granted, BRANCH (the only bridge) not.
    scope = scope_for(user_with(["ACCOUNTS", "REGION", "CUSTOMER"]))
    db = FakeDB()
    known = asyncio.run(context_builder.list_known_tables(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, db=db))
    assert "BRANCH" not in known
    edges = asyncio.run(graph.load_edges(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, known_tables=known, db=db))
    assert all(scope.table_allowed(e.from_table) and scope.table_allowed(e.to_table) for e in edges)
    ex = graph.expand(["ACCOUNTS"], edges, max_depth=3, max_nodes=50)
    assert "REGION" not in ex.tables and "BRANCH" not in ex.tables
    assert graph.shortest_paths(["ACCOUNTS", "REGION"], edges, max_hops=6) == []
    # The relationships SQL itself carried the grant on BOTH endpoints — as
    # trusted_graph's exact-case list, which is the known (already
    # case-insensitively granted) catalog in stored casing.
    rel_sql, rel_params = next((sql, p) for sql, p in db.statements if "FROM table_relationships" in sql)
    assert rel_sql.count("ANY(:allowed)") == 2
    assert set(rel_params["allowed"]) == set(known)
    vis_sql, vis_params = next((sql, p) for sql, p in db.statements if "c.data_type FROM column_annotations c" in sql)
    assert "ANY(:allowed)" in vis_sql and set(vis_params["allowed"]) == set(known)


def test_join_path_through_inaccessible_bridge_is_dropped_from_the_answer():
    reply = good_reply(
        tables=[{"table_name": "ACCOUNTS", "purpose": "", "relevance": "primary", "columns": []},
                {"table_name": "REGION", "purpose": "", "relevance": "supporting", "columns": []}],
        relationships=[], join_paths=[{"description": "via branch", "path": ["ACCOUNTS", "BRANCH", "REGION"]}])
    resp, _, get_chat = explore(user_with(["ACCOUNTS", "REGION"]), replies=[reply])
    assert "BRANCH" not in _prompt_text(get_chat)
    assert resp.join_paths == []
    assert resp.stats["dropped_join_paths"] == 1


# ── Stale metadata ───────────────────────────────────────────────────────────

def test_stale_tables_and_columns_are_invisible():
    resp, db, get_chat = explore(user_with(admin=True))
    assert "OLD_BRANCH" not in _prompt_text(get_chat)
    known = asyncio.run(context_builder.list_known_tables(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope_for(user_with(admin=True)), db=FakeDB()))
    assert "OLD_BRANCH" not in known and "AUDIT_TRAIL" in known       # column-only table IS known
