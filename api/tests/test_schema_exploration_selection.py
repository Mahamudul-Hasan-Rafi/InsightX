"""
tests/test_schema_exploration_selection.py
───────────────────────────────────────────
The 2026-10-29 retrieval upgrade of `@schema-exploration`:

  * table selection by the SQL pipeline's re-ranker (selection.py) — the
    merge, the fail-open paths, and the service using the picked tables as
    graph seeds;
  * annotations taken into account: the lexical channels match the semantic
    role / unit / temporal role, extended annotations and grain, and the
    context shows business descriptions and extended notes within limits.
"""
from __future__ import annotations

import asyncio
import dataclasses

import pytest

from app.modules.nl_query import table_reranker
from app.modules.nl_query.schema_exploration import context_builder as cb
from app.modules.nl_query.schema_exploration import retrieval, selection, service
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig

from schema_exploration_fakes import (
    COLUMNS, DS_ID, SCHEMA, TABLES, TENANT, FakeDB, _c, fake_embeddings, good_reply, make_get_chat, scope_for,
    user_with,
)

CFG = SchemaExplorationConfig(
    table_top_k=20, column_top_k=40, channel_depth=30, seed_tables=2,
    graph_max_depth=2, graph_max_nodes=40, context_token_budget=6000,
    max_columns_per_table=40, llm_timeout_seconds=5.0, llm_max_tokens=500,
)
ON = dataclasses.replace(CFG, rerank_enabled=True)
SCOPE = scope_for(user_with(admin=True))
CANDIDATES = [f"T{i:02d}" for i in range(20)]


def select(candidates=CANDIDATES, *, cfg=ON, protected=(), rerank_fn=None):
    return asyncio.run(selection.select_tables(
        "which tables?", candidates, protected=protected, datasource_id=DS_ID, schema_name=SCHEMA,
        tenant_id=TENANT, scope=SCOPE, cfg=cfg, db=None, rerank_fn=rerank_fn,
    ))


def fake_rerank(window, picked, *, used=True, calls=None):
    async def rerank(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        return list(window), {"used": used, "picked": list(picked), "promoted": [], "reason": "ok"}
    return rerank


# ── selection.select_tables ──────────────────────────────────────────────────

def test_disabled_selection_keeps_the_order_and_makes_no_call():
    calls = []
    sel = select(cfg=CFG, rerank_fn=fake_rerank(["T05"], ["T05"], calls=calls))
    assert sel.ordered == CANDIDATES and sel.picked == [] and calls == []


def test_no_call_when_every_candidate_fits_the_window():
    calls = []
    sel = select(CANDIDATES[:12], rerank_fn=fake_rerank(["T05"], ["T05"], calls=calls))
    assert sel.ordered == CANDIDATES[:12] and calls == []


def test_picked_tables_move_to_the_front_and_the_rest_keep_their_order():
    calls = []
    window = ["T15", "T07", "T00", "T01", "T02", "T03", "T04", "T05", "T06", "T08", "T09", "T10"]
    sel = select(rerank_fn=fake_rerank(window, ["T15", "INVENTED", "T07"], calls=calls))
    assert sel.ordered[:3] == ["T15", "T07", "T00"]
    assert sorted(sel.ordered) == sorted(CANDIDATES)          # a permutation: nothing added or lost
    assert sel.ordered[12:] == [t for t in CANDIDATES if t not in window]
    assert sel.picked == ["T15", "T07"]                       # an invented name is dropped
    # The shared re-ranker is called with the caller's grants and clearance,
    # the chat window, the protected exact mentions and the configured purpose.
    kw = calls[0]
    assert kw["top_k"] == 12 and kw["fused"] == CANDIDATES and kw["purpose"] == "sql"
    assert kw["allowed_tables"] is SCOPE.allowed_tables and kw["clearance"] is SCOPE.clearance


def test_candidate_depth_follows_the_config():
    calls = []
    select(CANDIDATES, cfg=dataclasses.replace(ON, rerank_candidates=15),
           rerank_fn=fake_rerank(CANDIDATES[:12], [], used=False, calls=calls))
    assert calls[0]["fused"] == CANDIDATES[:15] and calls[0]["candidate_depth"] == 15


def test_a_failing_reranker_leaves_the_order_unchanged():
    async def boom(**_kw):
        raise ValueError("retrieval_insufficient: protected tables exceed table ceiling")
    sel = select(rerank_fn=boom)
    assert sel.ordered == CANDIDATES and sel.picked == [] and sel.diagnostics["reason"].startswith("error")


def test_the_real_reranker_fails_open_to_the_fused_order(monkeypatch):
    # No model available: rerank_tables' own fail-open path, through selection.
    async def catalogue(*_a, **_k):
        return "TABLE: T00"
    async def no_model(**_k):
        raise RuntimeError("provider down")
    monkeypatch.setattr(table_reranker, "_catalogue", catalogue)
    monkeypatch.setattr(table_reranker, "get_chat", no_model)
    sel = select()
    assert sel.ordered == CANDIDATES and sel.picked == []


def test_the_real_reranker_uses_the_requested_purpose(monkeypatch):
    seen = {}
    async def catalogue(*_a, **_k):
        return "TABLE: T00"
    class LLM:
        async def ainvoke(self, _prompt):
            return type("R", (), {"content": "T18\nT03"})()
    async def get_chat(**kw):
        seen.update(kw)
        return LLM()
    monkeypatch.setattr(table_reranker, "_catalogue", catalogue)
    monkeypatch.setattr(table_reranker, "get_chat", get_chat)
    sel = select(cfg=dataclasses.replace(ON, rerank_purpose="narrative"))
    assert seen["purpose"] == "narrative"
    assert seen["model_stage"] is None  # SQL stage overrides must not hijack this caller.
    assert sel.ordered[:2] == ["T18", "T03"] and sel.picked == ["T18", "T03"]


# ── service: the picked tables lead the context and seed the graph ───────────

def test_service_renders_picked_tables_first_and_seeds_the_graph_with_them(monkeypatch):
    # REGION ranks last in the fake world; with seed_tables=2 it would not be
    # a seed, so no path would reach it. Picked, it leads and is a seed.
    monkeypatch.setattr(selection, "_WINDOW", 2)
    calls = []

    async def rerank(**kwargs):
        calls.append(kwargs)
        fused = kwargs["fused"]
        return ["REGION", *[t for t in fused if t != "REGION"]][: kwargs["top_k"]], \
            {"used": True, "picked": ["REGION"], "promoted": ["REGION"], "reason": "ok"}
    monkeypatch.setattr(table_reranker, "rerank_tables", rerank)

    seen = {}
    real_render = cb.render_context
    def spy(*a, **k):
        seen["r"] = real_render(*a, **k)
        return seen["r"]
    monkeypatch.setattr(service.context_builder, "render_context", spy)
    real_paths = service.graph.shortest_paths
    def paths_spy(seeds, *a, **k):
        seen.setdefault("seeds", list(seeds))
        return real_paths(seeds, *a, **k)
    monkeypatch.setattr(service.graph, "shortest_paths", paths_spy)

    asyncio.run(service.explore(
        question="which tables hold branch information?", datasource_id=DS_ID, schema_name=SCHEMA,
        tenant_id=TENANT, user_id="u1", scope=SCOPE, db=FakeDB(), cfg=ON,
        get_chat_fn=make_get_chat([good_reply()]), embeddings_factory=fake_embeddings, audit=False,
    ))
    assert len(calls) == 1
    assert seen["r"].shown_tables[0] == "REGION"
    assert "REGION" in seen["seeds"]


def test_service_with_selection_off_never_calls_the_reranker(monkeypatch):
    monkeypatch.setattr(selection, "_WINDOW", 2)
    async def rerank(**_kw):
        raise AssertionError("must not be called")
    monkeypatch.setattr(table_reranker, "rerank_tables", rerank)
    resp = asyncio.run(service.explore(
        question="which tables hold branch information?", datasource_id=DS_ID, schema_name=SCHEMA,
        tenant_id=TENANT, user_id="u1", scope=SCOPE, db=FakeDB(), cfg=CFG,
        get_chat_fn=make_get_chat([good_reply()]), embeddings_factory=fake_embeddings, audit=False,
    ))
    assert [t.table_name for t in resp.tables] == ["BRANCH", "ACCOUNTS"]


def test_restricted_grants_never_reach_the_reranker(monkeypatch):
    monkeypatch.setattr(selection, "_WINDOW", 1)
    calls = []
    async def rerank(**kwargs):
        calls.append(kwargs)
        return kwargs["fused"][: kwargs["top_k"]], {"used": False, "picked": [], "reason": "x"}
    monkeypatch.setattr(table_reranker, "rerank_tables", rerank)
    scope = scope_for(user_with(["BRANCH", "ACCOUNTS"]))
    asyncio.run(service.explore(
        question="which tables hold branch information?", datasource_id=DS_ID, schema_name=SCHEMA,
        tenant_id=TENANT, user_id="u1", scope=scope, db=FakeDB(), cfg=ON,
        get_chat_fn=make_get_chat([good_reply()]), embeddings_factory=fake_embeddings, audit=False,
    ))
    assert {t.upper() for t in calls[0]["fused"]} <= {"BRANCH", "ACCOUNTS"}
    assert calls[0]["allowed_tables"] == scope.allowed_tables


# ── context: business description and extended notes ────────────────────────

def test_distinct_text():
    assert cb.distinct_text("Branch code.", "Branch code") is None          # same sentence
    assert cb.distinct_text("Branch", "Three-character branch code") is None  # contained
    assert cb.distinct_text("Owning branch of the account", "Branch code") == "Owning branch of the account"
    assert cb.distinct_text("x", None) is None and cb.distinct_text(None, "y") is None


def _catalog(**table_extra):
    world = dict(TABLES)
    world["BRANCH"] = {**world["BRANCH"], **table_extra}
    cols = [c for c in COLUMNS if c["table_name"] != "BRANCH"] + [
        _c("BRANCH", "BR_CD", "VARCHAR2(5)", False, pk=True, annotation="Branch code", tag="public",
           business_description="Primary identifier of a bank branch in every ledger",
           extended_annotation="Joins to ACCOUNTS.BR_CD; zero-padded to five characters."),
        _c("BRANCH", "BR_NAME", annotation="Branch name",
           business_description="Display name printed on statements",
           extended_annotation="Never translated."),
    ]
    db = FakeDB(tables=world, columns=cols)
    return asyncio.run(cb.load_catalog(["BRANCH"], datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT,
                                       scope=SCOPE, db=db))


def test_table_notes_and_business_description_are_shown_in_full_blocks_only():
    catalog = _catalog(business_description="Every branch office of the bank, open or closed",
                       extended_annotation="Authoritative branch list; OLD_BRANCH is retired. " + "x" * 900,
                       semantic_role="dimension", business_domains=["branches"])
    t = catalog.get("BRANCH")
    assert t.business_description and t.extended and t.extended.startswith("Authoritative")
    full = cb._table_block(t, 1, [], matched=[], max_columns=40, compact=False)
    assert "business description: <desc>Every branch office" in full
    notes = next(l for l in full.splitlines() if l.startswith("  notes: "))
    assert "Authoritative branch list" in notes and len(notes) < cb._TABLE_EXTENDED_MAX_CHARS + 40
    compact = cb._table_block(t, 1, [], matched=[], max_columns=40, compact=True)
    assert "notes:" not in compact and "business description:" not in compact
    # The cheap classification lines survive compaction.
    assert "  role: dimension" in compact and "  business domains: branches" in compact


def test_column_business_description_and_notes_only_on_matched_columns():
    t = _catalog().get("BRANCH")
    block = cb._table_block(t, 1, [], matched=["BR_CD"], max_columns=40, compact=False)
    br_cd = next(l for l in block.splitlines() if "- BR_CD" in l)
    br_name = next(l for l in block.splitlines() if "- BR_NAME" in l)
    assert "Primary identifier of a bank branch" in br_cd and "Notes: Joins to ACCOUNTS.BR_CD" in br_cd
    assert "Display name printed" not in br_name and "Never translated" not in br_name


def test_unmatched_columns_render_exactly_as_before():
    t = _catalog().get("BRANCH")
    col = t.column("BR_NAME")
    plain = dataclasses.replace(col, business_description=None, extended=None)
    assert cb._column_line(col) == cb._column_line(plain)


# ── retrieval: annotation fields reach the lexical channels ──────────────────

def test_lexical_sql_reads_the_structured_annotation_fields():
    db = FakeDB()
    asyncio.run(retrieval.retrieve(
        "where is branch information stored?", datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT,
        scope=SCOPE, cfg=CFG, db=db, embeddings_factory=fake_embeddings, known_tables=list(TABLES),
    ))
    col_sql = next(s for s, _ in db.statements if s.startswith("WITH t AS") and "u AS (" not in s)
    tab_sql = next(s for s, _ in db.statements if s.startswith("WITH t AS") and "u AS (" in s)
    for field in ("ca.semantic_role", "ca.unit", "ca.temporal_role", "ca.extended_annotation", "ca.value_semantics"):
        assert field in col_sql
    for field in ("ta.grain", "ta.semantic_role", "ta.extended_annotation"):
        assert field in tab_sql
    # Free prose matches at a word start only (PostgreSQL \m).
    assert col_sql.count("~ ('\\m' || t.term)") == 1


def test_a_table_found_only_through_its_extended_annotation():
    world = dict(TABLES)
    world["REGION"] = {**world["REGION"], "extended_annotation": "Holds the punctuality targets of each region."}
    r = asyncio.run(retrieval.retrieve(
        "where are punctuality targets?", datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT,
        scope=SCOPE, cfg=CFG, db=FakeDB(tables=world), embeddings_factory=fake_embeddings,
        known_tables=list(world),
    ))
    assert r.channel_sizes["table_lexical"] == 1 and "REGION" in r.tables


def test_a_column_found_through_its_semantic_role_and_notes():
    cols = list(COLUMNS) + [_c("REGION", "LATE_CUTOFF", "DATE", semantic_role="threshold",
                               extended_annotation="Arrivals after this time count as tardiness.")]
    r = asyncio.run(retrieval.retrieve(
        "which column is the tardiness threshold?", datasource_id=DS_ID, schema_name=SCHEMA, tenant_id=TENANT,
        scope=SCOPE, cfg=CFG, db=FakeDB(columns=cols), embeddings_factory=fake_embeddings,
        known_tables=list(TABLES),
    ))
    assert "LATE_CUTOFF" in r.column_hits.get("REGION", [])


# ── A failed metadata read leaves the session usable ─────────────────────────

class _Savepoint:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        self.db.savepoints += 1
        return self.db

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.db.aborted = False
        elif self.db.aborted:
            raise RuntimeError("cannot release a savepoint in an aborted transaction")
        return False


class PostgresLikeDB(FakeDB):
    """
    Behaves as PostgreSQL does after a failed statement: every later statement
    fails until a rollback, and only leaving a savepoint with an error rolls back.
    Swallowing the exception does not make the session usable again.
    """

    def __init__(self, **kw):
        super().__init__(**kw)
        self.aborted = False

    async def execute(self, stmt, params=None):
        if self.aborted:
            raise RuntimeError("current transaction is aborted")
        try:
            return await super().execute(stmt, params)
        except Exception:
            self.aborted = True
            raise

    def begin_nested(self):
        return _Savepoint(self)


def test_a_failed_reranker_read_fails_open_and_leaves_the_session_usable():
    db = PostgresLikeDB(fail_on=("c.sensitivity_tag,c.data_type FROM column_annotations c",))
    sel = asyncio.run(selection.select_tables(
        "which tables?", CANDIDATES, protected=(), datasource_id=DS_ID, schema_name=SCHEMA,
        tenant_id=TENANT, scope=SCOPE, cfg=ON, db=db,
    ))
    assert sel.ordered[:12] == CANDIDATES[:12] and sel.picked == []
    assert not db.aborted
    asyncio.run(db.execute("SELECT name FROM datasources WHERE id = :id", {"id": DS_ID}))


def test_a_failed_datasource_lookup_denies_and_leaves_the_session_usable():
    from app.modules.nl_query.schema_exploration.access import lookup_datasource_name

    db = PostgresLikeDB(fail_on=("FROM datasources",))
    assert asyncio.run(lookup_datasource_name(DS_ID, TENANT, db)) is None
    assert not db.aborted


def test_a_slow_reranker_is_cut_off_and_the_order_kept():
    async def slow(**_kwargs):
        await asyncio.sleep(5)

    sel = select(cfg=dataclasses.replace(ON, rerank_timeout_seconds=0.01), rerank_fn=slow)
    assert sel.ordered == CANDIDATES and "TimeoutError" in sel.diagnostics["reason"]


def test_a_failed_index_check_leaves_the_session_usable():
    from app.modules.nl_query.context_builder import ensure_index_fresh

    db = PostgresLikeDB(fail_on=("table_annotations",))
    state = asyncio.run(ensure_index_fresh(DS_ID, SCHEMA, TENANT, db))
    assert state["status"] == "check-failed"
    assert not db.aborted
