"""
tests/test_schema_exploration_metadata.py
──────────────────────────────────────────
The 2026-10-28 retrieval and grounding upgrade of `@schema-exploration`, which
brought the mode up to the metadata the rest of InsightX gained after it
shipped:

  * session safety     — each retrieval channel in its own savepoint; a
                         failing channel (or index) cannot fail the turn
  * column index       — the M3 column identity index is the column-vector
                         channel; Knowledge-Graph vectors are the fallback
  * provenance         — dense channels compare only same-model vectors
  * lexical            — synonyms / business descriptions / business domains,
                         and plural questions match singular names
  * exact pin          — a table the question names is ranked first
  * structured fields  — business_description fallback, synonyms, grain,
                         unit, code domain, lookup declarations
  * data quality       — stale / deprecated / masked flags reach the model
                         AND the answer, whatever the model writes
  * trusted joins      — relationships come from trusted_graph: a join on a
                         restricted column, or a curated condition naming a
                         hidden column, never surfaces; a curated condition
                         replaces the naive equality in `via`
  * budget             — a table that does not fit is shown compact first
  * empty cards        — a table named without columns gets its join keys
  * follow-ups         — "how does it relate to …" searches with the
                         previous exploration question
  * model purpose      — configurable narrative / sql

No database, no model: the FakeDB in schema_exploration_fakes mirrors the SQL.
"""
from __future__ import annotations

import asyncio
import copy
from dataclasses import replace

from langchain_core.messages import AIMessage, HumanMessage

from app.modules.nl_query.agent.nodes.schema_exploration_node import previous_exploration_question
from app.modules.nl_query.schema_exploration import context_builder, graph, retrieval, service
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig

from schema_exploration_fakes import (
    COLUMNS, DS_ID, RELATIONSHIPS, SCHEMA, TABLES, TENANT, VECTOR_ORDER,
    FakeDB, _c, fake_embeddings, good_reply, make_get_chat, scope_for, user_with,
)

CFG = SchemaExplorationConfig(
    table_top_k=20, column_top_k=40, channel_depth=30, seed_tables=6,
    graph_max_depth=2, graph_max_nodes=40, context_token_budget=6000,
    max_columns_per_table=40, llm_timeout_seconds=5.0, llm_max_tokens=500,
)


def _retrieve(question, db=None, user=None, **kw):
    scope = scope_for(user or user_with(admin=True))
    db = db or FakeDB()
    known = asyncio.run(context_builder.list_known_tables(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, db=db))
    res = asyncio.run(retrieval.retrieve(
        question, datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, cfg=CFG, db=db,
        embeddings_factory=kw.pop("embeddings_factory", fake_embeddings), known_tables=known, **kw))
    return res, db


def _explore(user=None, replies=None, question="where is branch information stored?", db=None, cfg=CFG, **kw):
    db = db or FakeDB()
    get_chat = make_get_chat(replies if replies is not None else [good_reply()])
    resp = asyncio.run(service.explore(
        question=question, datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, user_id="u1",
        scope=scope_for(user or user_with(admin=True)), db=db, cfg=cfg,
        get_chat_fn=get_chat, embeddings_factory=fake_embeddings, audit=False, **kw,
    ))
    return resp, db, get_chat


def _prompt(get_chat) -> str:
    return "\n".join(m.content for call in get_chat.llm.calls for m in call)


def _world(*, tables=None, columns=None, relationships=None, **db_kw) -> FakeDB:
    return FakeDB(
        tables=tables if tables is not None else copy.deepcopy(TABLES),
        columns=columns if columns is not None else copy.deepcopy(COLUMNS),
        relationships=relationships if relationships is not None else copy.deepcopy(RELATIONSHIPS),
        **db_kw,
    )


# ── Session safety ───────────────────────────────────────────────────────────

def test_every_channel_runs_in_its_own_savepoint():
    res, db = _retrieve("where is branch information stored?")
    # document, heading, column vector, lexical, column_lexical, table_lexical
    # — plus the KG fallback, because the default world has no M3 column rows.
    assert db.savepoints >= 6
    assert set(res.channel_sizes) == {"document", "heading", "column_vector", "lexical", "column_lexical", "table_lexical"}


def test_a_failing_channel_contributes_nothing_and_the_turn_still_answers():
    db = _world(fail_on=("FROM m3_column_embeddings", "FROM m3_table_embeddings"))
    resp, db, _ = _explore(db=db)
    assert {t.table_name for t in resp.tables} >= {"BRANCH"}
    # The column channel fell back to the Knowledge-Graph vectors.
    assert any("FROM kg_column_embeddings" in sql for sql, _ in db.statements)


def test_relationships_unavailable_answers_without_joins_instead_of_failing():
    db = _world(fail_on=("FROM table_relationships r",))
    resp, _, _ = _explore(db=db)
    assert resp.tables and resp.relationships == [] and resp.join_paths == []


# ── Column index + provenance ────────────────────────────────────────────────

def test_m3_column_index_is_preferred_over_kg_vectors():
    order = dict(VECTOR_ORDER, m3_column_vector=[("REGION", "REGION_NAME")])
    res, db = _retrieve("where is branch information stored?", db=_world(vector_order=order))
    assert "REGION_NAME" in res.column_hits.get("REGION", [])
    assert not any("FROM kg_column_embeddings" in sql for sql, _ in db.statements)


def test_dense_channels_filter_by_embedding_model_when_known():
    async def fingerprint(**_kw):
        return "ollama:snowflake-arctic-embed2:latest"

    order = dict(VECTOR_ORDER, m3_column_vector=[("BRANCH", "BR_CD")])
    res, db = _retrieve("branch", db=_world(vector_order=order), embed_fingerprint_fn=fingerprint)
    assert res.embed_model == "ollama:snowflake-arctic-embed2:latest"
    dense = [(sql, p) for sql, p in db.statements if "<=>" in sql]
    assert dense and all(p.get("embed_model") == res.embed_model for _, p in dense)
    table_sql = [sql for sql, _ in dense if "FROM m3_table_embeddings" in sql]
    # Legacy rows (NULL embed_model) still compete on the table index…
    assert all("embed_model IS NULL OR embed_model = :embed_model" in sql for sql in table_sql)
    # …but the column index always records its model, so it is exact.
    assert any("e.embed_model = :embed_model" in sql for sql, _ in dense)


def test_unknown_embedding_model_means_no_filter_not_a_failure():
    async def broken(**_kw):
        raise RuntimeError("model config unavailable")

    res, db = _retrieve("branch", embed_fingerprint_fn=broken)
    assert res.embed_model is None and res.tables
    assert not any(":embed_model" in sql for sql, _ in db.statements)


# ── Lexical: synonyms, business text, plurals ────────────────────────────────

def test_singular_and_term_variants():
    assert retrieval.singular("BRANCHES") == "BRANCH"
    assert retrieval.singular("SALARIES") == "SALARY"
    assert retrieval.singular("ACCOUNTS") == "ACCOUNT"
    for unchanged in ("STATUS", "CLASS", "ANALYSIS", "DAYS"):
        assert retrieval.singular(unchanged) == unchanged
    terms, roots = retrieval.term_variants(["BRANCHES", "REGION"])
    assert terms == ["BRANCHES", "BRANCH", "REGION"] and roots == ["BRANCH", "BRANCH", "REGION"]


def test_curated_table_synonym_finds_the_table():
    tables = copy.deepcopy(TABLES)
    tables["CUSTOMER"]["synonyms"] = ["client", "account holder"]
    res, _ = _retrieve("where are clients kept?", db=_world(tables=tables))
    assert "CUSTOMER" in res.tables[:3]


def test_column_synonym_and_business_description_are_matched():
    columns = copy.deepcopy(COLUMNS) + [
        _c("BRANCH", "SOL_ID", annotation=None, business_description="Service outlet identifier",
           synonyms=["outlet code"]),
    ]
    res, _ = _retrieve("which column is the outlet code?", db=_world(columns=columns))
    assert "SOL_ID" in res.column_hits.get("BRANCH", [])


def test_description_prose_matches_only_at_a_word_start():
    tables = copy.deepcopy(TABLES)
    tables["REGION"]["description"] = "Subregional groupings"
    res, _ = _retrieve("regional", db=_world(tables=tables))
    # "REGIONAL" does not start a word in "Subregional groupings", and it is
    # not inside the NAME "REGION" either, so nothing matches it.
    assert res.channel_sizes.get("table_lexical", 0) == 0
    res, _ = _retrieve("groupings", db=_world(tables=tables))
    assert "REGION" in res.tables


# ── Exact pin ────────────────────────────────────────────────────────────────

def test_a_named_table_is_ranked_first():
    res, _ = _retrieve("what does REGION contain?")
    assert res.exact_tables == ["REGION"] and res.tables[0] == "REGION"


def test_plural_mention_pins_the_singular_table_and_stopwords_never_pin():
    res, _ = _retrieve("how are customers stored in the data tables?")
    assert res.exact_tables == ["CUSTOMER"]


def test_pin_never_names_an_ungranted_table():
    res, _ = _retrieve("what does SALARY_SECRETS contain?", user=user_with(["BRANCH", "ACCOUNTS"]))
    assert "SALARY_SECRETS" not in res.exact_tables and "SALARY_SECRETS" not in res.tables


# ── Structured metadata ──────────────────────────────────────────────────────

def test_business_description_is_the_fallback_description_and_synonyms_reach_the_model():
    tables = copy.deepcopy(TABLES)
    tables["REGION"] = {"description": None, "business_description": "Sales regions of the bank",
                        "synonyms": ["zone"], "grain": "one row per region", "stale": False}
    columns = [c for c in copy.deepcopy(COLUMNS) if c["table_name"] != "REGION"] + [
        _c("REGION", "REGION_CD", "VARCHAR2(5)", False, pk=True, annotation=None,
           business_description="Region code", synonyms=["zone code"], unit=None),
        _c("REGION", "AREA_KM2", "NUMBER", annotation="Area", unit="km²",
           value_semantics={"code_domain": "RG"}),
    ]
    reply = good_reply(tables=[{"table_name": "REGION", "purpose": "regions", "relevance": "primary",
                                "columns": [{"column_name": "REGION_CD", "why_relevant": "key"},
                                            {"column_name": "AREA_KM2", "why_relevant": "size"}]}],
                       relationships=[], join_paths=[])
    resp, _, get_chat = _explore(replies=[reply], question="what does REGION contain?",
                                 db=_world(tables=tables, columns=columns))
    prompt = _prompt(get_chat)
    assert "Sales regions of the bank" in prompt and "also called: <desc>zone</desc>" in prompt
    assert "grain: <desc>one row per region</desc>" in prompt
    assert "unit: km²" in prompt and "code domain: RG" in prompt and "also called: zone code" in prompt
    region = next(t for t in resp.tables if t.table_name == "REGION")
    assert region.synonyms == ["zone"] and region.grain == "one row per region"
    cols = {c.column_name: c for c in region.columns}
    assert cols["REGION_CD"].description == "Region code" and cols["REGION_CD"].synonyms == ["zone code"]
    assert cols["AREA_KM2"].unit == "km²"


def test_lookup_declaration_names_only_visible_columns():
    lookups = [{"table_name": "REGION", "code_column": "REGION_CD", "label_column": "REGION_NAME",
                "discriminator_column": None, "parent_column": None},
               # Label column is restricted: a declaration must not reveal it.
               {"table_name": "CUSTOMER", "code_column": "CUST_ID", "label_column": "NID",
                "discriminator_column": None, "parent_column": None}]
    resp, _, get_chat = _explore(user=user_with(["REGION", "CUSTOMER"]),
                                 question="what does REGION contain and where are customers?",
                                 db=_world(lookups=lookups), replies=[good_reply(
        tables=[{"table_name": "REGION", "purpose": "", "relevance": "supporting", "columns": []},
                {"table_name": "CUSTOMER", "purpose": "", "relevance": "primary", "columns": []}],
        relationships=[], join_paths=[])])
    prompt = _prompt(get_chat)
    assert "role: lookup table (code REGION_CD -&gt; label REGION_NAME)" in prompt
    assert "NID" not in prompt
    roles = {t.table_name: t.role for t in resp.tables}
    assert roles["REGION"] == "lookup table (code REGION_CD -> label REGION_NAME)"
    assert roles["CUSTOMER"] == "lookup table (code CUST_ID)"


# ── Data quality ─────────────────────────────────────────────────────────────

def test_data_quality_flags_reach_the_model_and_are_always_stated_in_the_answer():
    tables = copy.deepcopy(TABLES)
    tables["BRANCH"].update(data_quality_flag="deprecated", coverage_note="use BRANCH_V2")
    columns = copy.deepcopy(COLUMNS)
    for c in columns:
        if (c["table_name"], c["column_name"]) == ("BRANCH", "OPEN_DT"):
            c.update(data_quality_flag="stale", coverage_note="no data after 2023-11")
    reply = good_reply(tables=[{"table_name": "BRANCH", "purpose": "branches", "relevance": "primary",
                                "columns": [{"column_name": "OPEN_DT", "why_relevant": "opening date"}]}],
                       relationships=[], join_paths=[], caveats=[])
    resp, _, get_chat = _explore(replies=[reply], db=_world(tables=tables, columns=columns))
    prompt = _prompt(get_chat)
    assert "data quality: DEPRECATED — <desc>use BRANCH_V2</desc>" in prompt
    assert "[STALE]" in prompt and "Quality note: no data after 2023-11" in prompt
    branch = resp.tables[0]
    assert branch.data_quality.startswith("deprecated") and "use BRANCH_V2" in branch.data_quality
    assert branch.columns[0].data_quality == "no longer maintained (stale data): no data after 2023-11"
    assert any("`BRANCH`: deprecated" in c for c in resp.caveats)
    assert any("`BRANCH.OPEN_DT`: no longer maintained" in c for c in resp.caveats)


# ── Trusted joins ────────────────────────────────────────────────────────────

def _edges(user, db):
    scope = scope_for(user)
    known = asyncio.run(context_builder.list_known_tables(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, db=db))
    return asyncio.run(graph.load_edges(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, known_tables=known, db=db))


def test_a_join_on_a_restricted_column_is_hidden_without_clearance():
    rels = copy.deepcopy(RELATIONSHIPS) + [
        {"from_table": "ACCOUNTS", "from_column": "CUST_ID", "to_table": "CUSTOMER", "to_column": "NID",
         "relationship_type": "many-to-one", "discovery_method": "manual", "join_condition": None},
    ]
    keys = {(e.to_table, e.to_column) for e in _edges(user_with(list(TABLES)), _world(relationships=rels))}
    assert ("CUSTOMER", "NID") not in keys
    keys = {(e.to_table, e.to_column) for e in _edges(user_with(admin=True, restricted=True), _world(relationships=rels))}
    assert ("CUSTOMER", "NID") in keys


def test_only_approved_discovery_methods_and_visible_columns_are_edges():
    edges = _edges(user_with(admin=True), _world())
    pairs = {(e.from_table, e.to_table) for e in edges}
    # discovery_method NULL (never written since migration 014) is not trusted.
    assert ("SALARY_SECRETS", "CUSTOMER") not in pairs
    assert ("ACCOUNTS", "BRANCH") in pairs and ("BRANCH", "REGION") in pairs
    assert not any("OLD_BRANCH" in p for p in pairs)


def test_curated_join_condition_replaces_the_equality_and_its_note_becomes_a_caveat():
    rels = [r for r in copy.deepcopy(RELATIONSHIPS) if r["from_table"] != "BRANCH"] + [
        {"from_table": "BRANCH", "from_column": "REGION_CD", "to_table": "REGION", "to_column": "REGION_CD",
         "relationship_type": "many-to-one", "discovery_method": "manual",
         "join_condition": "'R' || BRANCH.REGION_CD = REGION.REGION_CD\nNOTE: branch codes omit the R prefix"},
    ]
    edge = next(e for e in _edges(user_with(admin=True), _world(relationships=rels)) if e.to_table == "REGION")
    assert edge.condition == "'R' || BRANCH.REGION_CD = REGION.REGION_CD"
    assert edge.note == "branch codes omit the R prefix"
    reply = good_reply(
        tables=[{"table_name": "BRANCH", "purpose": "", "relevance": "primary", "columns": []},
                {"table_name": "REGION", "purpose": "", "relevance": "supporting", "columns": []}],
        relationships=[{"from_table": "BRANCH", "from_column": "REGION_CD", "to_table": "REGION",
                        "to_column": "REGION_CD", "explanation": ""}],
        join_paths=[{"description": "branches with their region", "path": ["BRANCH", "REGION"]}])
    resp, _, get_chat = _explore(replies=[reply], question="how do branches relate to REGION?",
                                 db=_world(relationships=rels))
    assert resp.join_paths[0].via == ["'R' || BRANCH.REGION_CD = REGION.REGION_CD"]
    assert any("branch codes omit the R prefix" in c for c in resp.caveats)
    assert "join: &apos;R&apos;" in _prompt(get_chat) or "join: 'R'" in _prompt(get_chat)


def test_a_curated_condition_naming_a_hidden_column_drops_the_whole_edge():
    rels = [r for r in copy.deepcopy(RELATIONSHIPS) if r["to_table"] != "CUSTOMER"] + [
        {"from_table": "ACCOUNTS", "from_column": "CUST_ID", "to_table": "CUSTOMER", "to_column": "CUST_ID",
         "relationship_type": "many-to-one", "discovery_method": "manual",
         "join_condition": "ACCOUNTS.CUST_ID = CUSTOMER.CUST_ID AND CUSTOMER.NID IS NOT NULL"},
    ]
    assert not any(e.to_table == "CUSTOMER" for e in _edges(user_with(list(TABLES)), _world(relationships=rels)))
    assert any(e.to_table == "CUSTOMER"
               for e in _edges(user_with(admin=True, restricted=True), _world(relationships=rels)))


# ── Budget: compact before omitted ───────────────────────────────────────────

def test_a_table_that_does_not_fit_is_shown_compact_before_it_is_omitted():
    scope = scope_for(user_with(admin=True))
    db = FakeDB()
    known = asyncio.run(context_builder.list_known_tables(
        datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, db=db))
    catalog = asyncio.run(context_builder.load_catalog(
        known, datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT, scope=scope, db=db))
    def cost(name, rank, compact):
        block = context_builder._table_block(catalog.get(name), rank, [], matched=(), max_columns=40, compact=compact)
        return context_builder.estimate_tokens(block) + 1

    first, full, compact = cost("BRANCH", 1, False), cost("ACCOUNTS", 2, False), cost("ACCOUNTS", 2, True)
    assert compact < full
    # Room for the second table's compact block, but not its full one.
    tight = context_builder.render_context(catalog, ["BRANCH", "ACCOUNTS"], [], column_hits={},
                                           budget_tokens=first + compact, max_columns=40)
    assert tight.shown_tables == ["BRANCH", "ACCOUNTS"] and tight.compact_tables == ["ACCOUNTS"]
    assert 'detail="compact"' in tight.text
    # Compact keeps keys, drops the rest.
    compact_block = tight.text.split('<table name="ACCOUNTS"')[1]
    assert "ACCT_NO" in compact_block and "BALANCE" not in compact_block


# ── Empty cards are filled from metadata ─────────────────────────────────────

def test_a_table_named_without_columns_gets_its_join_and_key_columns():
    reply = good_reply(tables=[
        {"table_name": "BRANCH", "purpose": "", "relevance": "primary", "columns": []},
        {"table_name": "ACCOUNTS", "purpose": "", "relevance": "supporting", "columns": []}])
    resp, _, _ = _explore(replies=[reply])
    cols = {t.table_name: [c.column_name for c in t.columns] for t in resp.tables}
    assert "BR_CD" in cols["ACCOUNTS"] and "ACCT_NO" in cols["ACCOUNTS"]
    assert cols["BRANCH"][0] == "BR_CD"
    assert resp.stats["filled_tables"] == 2


# ── Follow-ups ───────────────────────────────────────────────────────────────

def test_followup_detection():
    prev = "where is branch information stored?"
    assert retrieval.followup_context("how does it relate to regions?", prev) == prev
    assert retrieval.followup_context("and the accounts?", prev) == prev
    assert retrieval.followup_context("what about?", prev) == prev           # no terms of its own
    assert retrieval.followup_context("where are customers stored?", prev) is None
    assert retrieval.followup_context("how does it relate to regions?", None) is None


def test_followup_searches_with_the_earlier_question_and_shows_it_to_the_model():
    resp, db, get_chat = _explore(question="how does it relate to regions?",
                                  previous_question="where is branch information stored?")
    prompt = _prompt(get_chat)
    assert "EARLIER QUESTION IN THIS CONVERSATION" in prompt and "where is branch information stored?" in prompt
    lexical = next(p for sql, p in db.statements if "ts_rank_cd" in sql)
    assert "branch" in lexical["q_text"] and "regions" in lexical["q_text"]
    assert resp.stats["followup"] == 1


def test_standalone_question_ignores_the_previous_topic():
    _, db, get_chat = _explore(question="where are customers stored?",
                               previous_question="where is branch information stored?")
    assert "EARLIER QUESTION" not in _prompt(get_chat)
    lexical = next(p for sql, p in db.statements if "ts_rank_cd" in sql)
    assert "branch" not in lexical["q_text"]


def test_node_finds_the_previous_exploration_question_only_after_an_exploration_turn():
    msgs = [HumanMessage(content="@schema-exploration where is branch info?"),
            AIMessage(content="BRANCH holds it", additional_kwargs={"route": "schema_exploration"})]
    assert previous_exploration_question(msgs) == "where is branch info?"
    msgs.append(HumanMessage(content="how many branches?"))
    msgs.append(AIMessage(content="42", additional_kwargs={"route": "sql_query", "sql": "SELECT 42"}))
    assert previous_exploration_question(msgs) is None
    assert previous_exploration_question([]) is None


# ── Model purpose + fallback wording ─────────────────────────────────────────

def test_reasoning_model_purpose_is_configurable():
    _, _, get_chat = _explore()
    assert get_chat.calls[0]["purpose"] == "narrative"
    _, _, get_chat = _explore(cfg=replace(CFG, llm_purpose="sql"))
    assert get_chat.calls[0]["purpose"] == "sql"


def test_fallback_purpose_comes_from_the_stored_description():
    resp, _, _ = _explore(replies=["not json", "still not json"], question="what does REGION contain?")
    region = next(t for t in resp.tables if t.table_name == "REGION")
    assert region.relevance == "primary"
    assert region.purpose == "Geographic regions grouping branches"


# ── Schema turns and the SQL pipeline ────────────────────────────────────────

def _conversation():
    from langchain_core.messages import AIMessage, HumanMessage

    return [
        HumanMessage(content="how many employees joined in 2023?"),
        AIMessage(content="142.", additional_kwargs={"route": "sql_query", "relation": "new_topic", "sql": "SELECT 1"}),
        HumanMessage(content="where is leave data stored?"),
        AIMessage(content="In LEAVES.", additional_kwargs={"route": "schema_exploration"}),
    ]


def test_sql_generation_does_not_read_schema_turns():
    from app.modules.nl_query.intent.context_policy import sql_history_for

    scoped = sql_history_for(_conversation(), "follow_up")
    assert [m.content for m in scoped] == ["how many employees joined in 2023?", "142."]


def test_the_follow_up_resolver_still_reads_them():
    from app.modules.nl_query.intent.context_policy import sql_history_for

    scoped = sql_history_for(_conversation(), "follow_up", schema_turns=True)
    assert scoped[-1].content == "In LEAVES."


def test_legacy_turns_keep_their_exact_history():
    from app.modules.nl_query.intent.context_policy import sql_history_for

    assert len(sql_history_for(_conversation(), "")) == 4


def test_table_ranking_does_not_search_a_schema_turns_question():
    from app.modules.nl_query.agent.nodes.table_selector import _topic_aware_question

    state = {"question": "and in 2024?", "relation": "follow_up", "messages": _conversation()}
    assert "leave data" not in _topic_aware_question(state)


def test_loaded_history_has_no_mode_token():
    import uuid
    from types import SimpleNamespace

    from app.modules.chat.service import _load_recent_history

    rows = [SimpleNamespace(role="user", content="@schema-exploration where is leave data?", query_id=None)]

    class _Scalars:
        def all(self):
            return rows

    class _Session:
        async def execute(self, *_a, **_k):
            return SimpleNamespace(scalars=_Scalars)

    history = asyncio.run(_load_recent_history(uuid.uuid4(), _Session()))
    assert history[0].content == "where is leave data?"
