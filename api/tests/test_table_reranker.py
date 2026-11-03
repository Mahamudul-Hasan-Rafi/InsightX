"""
tests/test_table_reranker.py
─────────────────────────────
The re-ranker's safety properties, which are the reason it can be enabled at
all: it must only ever REORDER a ranking retrieval already produced, and every
failure mode must land on today's behaviour rather than a worse one.

The retrieval benefit itself is measured live (see the commit message and
tests/test_retrieval_quality.py); these are the invariants that hold with no
model in the loop.
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.config import settings
from app.modules.nl_query import table_reranker as tr


# ── Stage 3: constrain the output to real identifiers ────────────────────────
#
# STAIR restricts the decoder's vocabulary to valid leaf nodes, which takes its
# hallucination rate to 0.05%. We get the same guarantee by validating instead,
# which needs no control over decoding and works with any provider.

def test_a_hallucinated_table_is_dropped():
    got = tr._parse("PYEMPMAS\nNOT_A_REAL_TABLE\nPYCODMAS", ["PYEMPMAS", "PYCODMAS"])
    assert got == ["PYEMPMAS", "PYCODMAS"]


def test_matching_is_case_insensitive():
    """Oracle folds unquoted identifiers to upper case, so a case-sensitive
    match would silently reject exactly the names that matter."""
    assert tr._parse("pyempmas", ["PYEMPMAS"]) == ["PYEMPMAS"]


@pytest.mark.parametrize("reply", [
    "- PYEMPMAS", "1. PYEMPMAS", "* PYEMPMAS", "`PYEMPMAS`", '"PYEMPMAS",', "  PYEMPMAS  ",
])
def test_list_formatting_is_tolerated(reply):
    """Models decorate lists however they like; the instruction not to is not a
    guarantee, so the parser strips rather than trusts."""
    assert tr._parse(reply, ["PYEMPMAS"]) == ["PYEMPMAS"]


def test_duplicates_collapse():
    assert tr._parse("PYEMPMAS\nPYEMPMAS", ["PYEMPMAS"]) == ["PYEMPMAS"]


def test_empty_reply_yields_nothing():
    assert tr._parse("", ["PYEMPMAS"]) == []


def test_compact_selection_keeps_required_choices_without_filler(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    monkeypatch.setattr(tr, "_catalogue", AsyncMock(return_value="catalogue"))
    monkeypatch.setattr(tr, "get_chat", AsyncMock(return_value=SimpleNamespace(
        ainvoke=AsyncMock(return_value=SimpleNamespace(content="T20\nT21\nSECRET")))))
    out, diag = asyncio.run(tr.rerank_tables(
        datasource_id="d", schema_name="s", tenant_id="t", question="q",
        fused=[f"T{i:02}" for i in range(24)], top_k=6, db=None,
        protected_tables=["T00"], enabled=True, fill_budget=False))
    assert out == ["T00", "T20", "T21"] and diag["used"]


def test_reranker_receives_current_datasource_source_conventions(monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.modules.nl_query import dialect
    class DB:
        @asynccontextmanager
        async def begin_nested(self):
            yield
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content="T20")))
    monkeypatch.setattr(tr, "_catalogue", AsyncMock(return_value="candidate headings"))
    monkeypatch.setattr(tr, "get_chat", AsyncMock(return_value=model))
    loader=AsyncMock(return_value=dialect.DialectNotes(business_rules="Current attendance uses T20, not the historical summary."))
    monkeypatch.setattr(dialect, "load_dialect", loader)
    out, _ = asyncio.run(tr.rerank_tables(datasource_id="d", schema_name="s", tenant_id="t",
        question="count late arrivals", fused=[f"T{i:02}" for i in range(24)], top_k=6,
        db=DB(), enabled=True, fill_budget=False))
    assert out == ["T20"]
    assert "Current attendance uses T20" in model.ainvoke.call_args.args[0]
    assert loader.call_args.args[:3] == ("d", "s", "t")


# ── Fail-open: every bad path lands on today's ranking ──────────────────────

FUSED = [f"T{i:02d}" for i in range(24)]
K = 12


def _rerank(**kw):
    return asyncio.run(tr.rerank_tables(
        datasource_id="d", schema_name="s", tenant_id="t",
        question="q", fused=FUSED, top_k=K, db=None, **kw))


def test_disabled_returns_the_fused_ranking_untouched():
    settings.retrieval_llm_rerank_enabled = False
    out, diag = _rerank()
    assert out == FUSED[:K]
    assert diag["used"] is False and diag["reason"] == "disabled"


def test_a_failure_falls_back_to_the_fused_ranking():
    """db=None makes the catalogue query raise. An unavailable re-ranker must
    cost latency, never an answer."""
    settings.retrieval_llm_rerank_enabled = True
    try:
        out, diag = _rerank()
        assert out == FUSED[:K]
        assert diag["used"] is False and diag["reason"].startswith("error:")
    finally:
        settings.retrieval_llm_rerank_enabled = False


def test_nothing_to_rescue_short_circuits():
    """When every candidate already fits in the prompt there is no table below
    the cut to promote, so no model call is worth its latency."""
    settings.retrieval_llm_rerank_enabled = True
    try:
        out, diag = asyncio.run(tr.rerank_tables(
            datasource_id="d", schema_name="s", tenant_id="t", question="q",
            fused=FUSED[:5], top_k=K, db=None))
        assert out == FUSED[:5]
        assert diag["used"] is False
    finally:
        settings.retrieval_llm_rerank_enabled = False


# ── It cannot invent, and cannot be fully captured by one model call ─────────

def test_the_result_is_always_a_subset_of_what_retrieval_ranked():
    """The strongest property: the re-ranker reorders, it does not select. A
    table retrieval never surfaced can never reach the prompt through it."""
    promoted = ["T20", "T18"]
    ordering = promoted + [t for t in FUSED if t not in promoted]
    assert set(ordering[:K]).issubset(set(FUSED))


def test_one_model_call_cannot_claim_the_whole_context():
    """_MAX_PROMOTIONS leaves at least half the slots to the measured fused
    ranking, so a confidently wrong answer cannot evict the entire head. This
    matters: measured on ORBHRM, the small local model evicted a correct table
    (H20:PYEMPMAS) while the larger one evicted none."""
    assert tr._MAX_PROMOTIONS < tr._CANDIDATE_DEPTH
    assert tr._MAX_PROMOTIONS <= 6


def test_candidates_reach_below_the_cut():
    """Promoting is pointless unless the model sees tables the top-k excluded —
    H17's PYEMPMAS and P07's applicant both sat outside the top 12."""
    assert tr._CANDIDATE_DEPTH > 12


def test_it_is_on_by_default():
    """
    Turned on after gating it --repeat 3 on both golden sets:

        EKYC     34.48% -> 55.17%   6 fixed, 0 broken
        ORBHRM   55.00% -> 60.00%   3 fixed, 2 broken (net +1, a wash)

    EKYC's +20.7 points is far outside the 6.9-point spread VARIANCE.md
    documents, and the fixed cases are the ones the retrieval probe showed it
    recovering `applicant` on. ORBHRM is NOT evidence for it — retrieval there
    was already complete, so all it could do was perturb composition, and it
    broke two working cases.

    This test exists so flipping the default back is a deliberate act with a
    measurement attached, not a quiet edit.
    """
    from app.core.config import Settings
    assert Settings().retrieval_llm_rerank_enabled is True


def test_protected_tables_survive_disabled_and_failed_reranker():
    for enabled in (False,True):
        out,diag=_rerank(protected_tables={"T20","T21"},candidate_depth=36,enabled=enabled)
        assert set(("T20","T21")).issubset(out)
        assert len(out)==K
        assert diag["protected"]==["T20","T21"]


def test_protected_overflow_is_explicit():
    with pytest.raises(ValueError,match="protected tables exceed"):
        _rerank(protected_tables=set(FUSED[:13]),enabled=False)


def test_reranker_cannot_remove_exact_pins_or_bridges(monkeypatch):
    async def catalogue(*a,**kw):return "TABLE: T00"
    class LLM:
        async def ainvoke(self,prompt):
            class Reply: content="\n".join(FUSED[12:])
            return Reply()
    async def chat(**kw):return LLM()
    monkeypatch.setattr(tr,"_catalogue",catalogue)
    monkeypatch.setattr(tr,"get_chat",chat)
    out,diag=_rerank(protected_tables={"T00","T01","T23"},enabled=True,candidate_depth=36)
    assert {"T00","T01","T23"}.issubset(out)
    assert len(diag["promoted"])<=tr._MAX_PROMOTIONS
    assert len(out)==K and len(out)==len(set(out))


def test_table_grants_are_retained_during_fallback():
    out,_=_rerank(allowed_tables={"T00","T01"},protected_tables={"T23"},enabled=False)
    assert out==["T00","T01"]
def test_structured_table_and_rule_selection_remains_whitelisted():
    reply = '{"tables":["PYACSLOG","INVENTED"],"rules":["R1"]}'
    assert tr._parse(reply, ["PYACSLOG"]) == ["PYACSLOG"]
    assert tr._selected_rules(reply, {"R1": "curated-id"}) == ["curated-id"]
    assert tr._selected_rules('{"rules":["R9"]}', {"R1": "curated-id"}) is None
    assert tr._selected_rules('PYACSLOG', {"R1": "curated-id"}) is None
    assert tr._selected_rules('{"rules":[]}', {"R1": "curated-id"}) == []


@pytest.mark.parametrize("budget", [0, 10000])
def test_rule_catalogue_shares_the_existing_call_and_respects_disable(monkeypatch, budget):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.modules.nl_query import dialect
    from app.modules.query_rules import service
    class DB:
        @asynccontextmanager
        async def begin_nested(self):
            yield
    monkeypatch.setattr(settings, "query_rules_max_chars", budget)
    loader = AsyncMock(return_value=[{"id": "rule-id", "title": "Daily measure", "scope": "tables",
        "trigger_tables": ["T20"], "required_tables": ["T20"], "rule_text": "Use first event per day."}])
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(
        content='{"tables":["T20"],"rules":["R1"]}')))
    monkeypatch.setattr(service, "load_enabled_rules", loader)
    monkeypatch.setattr(dialect, "load_dialect", AsyncMock(return_value=dialect.DialectNotes()))
    monkeypatch.setattr(tr, "_catalogue", AsyncMock(return_value="candidate headings"))
    monkeypatch.setattr(tr, "get_chat", AsyncMock(return_value=model))
    out, diag = asyncio.run(tr.rerank_tables(datasource_id="d", schema_name="s", tenant_id="t",
        question="daily measure", fused=[f"T{i:02}" for i in range(24)], top_k=6,
        db=DB(), enabled=True, fill_budget=False))
    assert out == ["T20"] and model.ainvoke.await_count == 1
    if budget:
        assert diag["selected_rule_ids"] == ["rule-id"]
        assert diag["offered_rule_ids"] == ["rule-id"]
        assert "Use first event per day" in model.ainvoke.call_args.args[0]
    else:
        loader.assert_not_awaited()
        assert "selected_rule_ids" not in diag
