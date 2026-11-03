"""
tests/test_data_quality_caveats.py
──────────────────────────────────
ORBHRM accuracy plan, Phase C1 — data-quality caveats.

The failure these guard against is a confident answer over masked or stale
data ("the average base pay is 1"). Properties pinned here:
  * detection is structural and FAILS OPEN (a broken caveat lookup never
    fails an answer),
  * the caveat reaches the narrative on ALL THREE result_analyzer exit paths,
  * no flag touched -> narrative byte-identical to before,
  * a flag-only column annotation survives a save.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from app.modules.nl_query import data_quality
from app.modules.nl_query.agent.nodes import result_analyzer as ra
from app.modules.nl_query.agent.nodes.table_selector import _alpha_trace, _ranked_trace
from app.modules.nl_query.sql_validator import find_referenced_columns


@pytest.fixture(autouse=True)
def show_banners(monkeypatch):
    # These tests pin how the banners are SHOWN. Showing them is opt-in since
    # 2026-11-02 (narrative_show_* settings, default off); the hidden default
    # is covered at the end of tests/test_review_caveats.py.
    from app.core.config import settings
    monkeypatch.setattr(settings, "narrative_show_review_caveats", True)
    monkeypatch.setattr(settings, "narrative_show_data_quality_caveats", True)

FLAGS = {
    "tables": {"pylatdtl": {"table": "PYLATDTL", "flag": "stale", "note": "no data after 2023-11"}},
    "columns": {("pyempmas", "pybaspay"): {"table": "PYEMPMAS", "column": "PYBASPAY",
                                           "flag": "masked_constant", "note": "constant 1"}},
}


# ── referenced columns ───────────────────────────────────────────────────────

def test_referenced_columns_resolve_aliases_and_fail_open():
    cols, tables, star = find_referenced_columns(
        'SELECT AVG(e."PYBASPAY") FROM "ORBHRM"."PYEMPMAS" e WHERE e.PYCOMCDE = \'200\'', "oracle")
    assert ("pyempmas", "pybaspay") in cols and tables == {"pyempmas"} and star is False
    assert find_referenced_columns("SELEC ((( nope", "oracle") == (set(), set(), False)


def test_unqualified_columns_bind_to_every_source_table():
    cols, _, _ = find_referenced_columns("SELECT PYBASPAY FROM PYEMPMAS JOIN PYLEVMST ON 1=1", "oracle")
    assert ("pyempmas", "pybaspay") in cols and ("pylevmst", "pybaspay") in cols


# ── matching ─────────────────────────────────────────────────────────────────

def test_caveats_for_table_and_column():
    cols, tables, star = find_referenced_columns("SELECT AVG(PYBASPAY) FROM PYEMPMAS", "oracle")
    out = data_quality.caveats_for(cols, tables, star, FLAGS)
    assert out == [{"object": "PYEMPMAS.PYBASPAY", "flag": "masked_constant", "note": "constant 1"}]
    cols, tables, star = find_referenced_columns("SELECT SUM(PYTOTLAT) FROM PYLATDTL", "oracle")
    assert [c["object"] for c in data_quality.caveats_for(cols, tables, star, FLAGS)] == ["PYLATDTL"]


def test_select_star_touches_flagged_columns():
    cols, tables, star = find_referenced_columns("SELECT * FROM PYEMPMAS", "oracle")
    assert star is True
    assert [c["object"] for c in data_quality.caveats_for(cols, tables, star, FLAGS)] == ["PYEMPMAS.PYBASPAY"]


def test_unflagged_query_has_no_caveat():
    cols, tables, star = find_referenced_columns("SELECT PYEMPNAM FROM PYEMPMAS", "oracle")
    assert data_quality.caveats_for(cols, tables, star, FLAGS) == []
    assert data_quality.render_caveat_text([]) == ""


def test_caveat_text_is_explicit():
    text = data_quality.render_caveat_text([{"object": "PYEMPMAS.PYBASPAY", "flag": "masked_constant",
                                             "note": "constant 1"}])
    assert "Data-quality caveat" in text and "PYEMPMAS.PYBASPAY" in text and "not real" in text


def test_compute_caveats_never_raises(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(data_quality, "load_quality_flags", boom)
    out = asyncio.run(data_quality.compute_caveats(
        sql="SELECT PYBASPAY FROM PYEMPMAS", engine="oracle", datasource_id="00000000-0000-0000-0000-000000000000",
        tenant_id="t", schema_name="S", db=None))
    assert out == []


# ── result_analyzer: all three exit paths ────────────────────────────────────

CAVEAT = [{"object": "PYEMPMAS.PYBASPAY", "flag": "masked_constant", "note": "constant 1"}]


class _Chunk:
    def __init__(self, content):
        self.content = content


class _LLM:
    def __init__(self, text=None, fail=False):
        self.text, self.fail = text, fail

    async def astream(self, _msgs):
        if self.fail:
            raise RuntimeError("llm down")
        yield _Chunk(self.text)


def _analyze(monkeypatch, *, caveats, row_count, llm):
    chunks: list[str] = []

    async def fake_caveats(**_k):
        return caveats

    async def fake_chat(**_k):
        return llm

    async def fake_summary(narrative, **_k):
        return "summary"

    monkeypatch.setattr(ra, "compute_caveats", fake_caveats)
    monkeypatch.setattr(ra, "get_chat", fake_chat)
    monkeypatch.setattr(ra, "_generate_summary", fake_summary)
    monkeypatch.setattr(ra, "get_stream_writer", lambda: (lambda d: chunks.append(d["chunk"])))
    state = {"question": "avg base pay", "generated_sql": "SELECT AVG(PYBASPAY) FROM PYEMPMAS",
             "columns": ["AVG"], "rows": [[1]] * row_count, "row_count": row_count,
             "tenant_id": "t", "datasource_id": "00000000-0000-0000-0000-000000000000",
             "schema_name": "ORBHRM", "db_config": {"engine": "oracle"}}
    out = asyncio.run(ra.result_analyzer_node(state, {"configurable": {"db": None}}))
    return out, chunks


def test_caveat_on_normal_path(monkeypatch):
    out, chunks = _analyze(monkeypatch, caveats=CAVEAT, row_count=1, llm=_LLM("The average is 1."))
    assert out["narrative"].startswith("⚠") and out["narrative"].endswith("The average is 1.")
    assert chunks[0].startswith("⚠") and out["data_quality_caveats"] == CAVEAT


def test_caveat_on_empty_result_path(monkeypatch):
    # empty_result_message() (main's LLM-aware empty-result explainer) is
    # mocked directly rather than exercised through _LLM — this test's own
    # job is the caveat prefix/structuring, not empty_result_message's own
    # generation/fallback behaviour, which has its own coverage.
    async def fake_empty_message(*_a, **_k):
        return "No results for that question."
    monkeypatch.setattr(ra, "empty_result_message", fake_empty_message)
    out, chunks = _analyze(monkeypatch, caveats=CAVEAT, row_count=0, llm=_LLM("unused"))
    assert out["narrative"].startswith("⚠") and "No results for that question." in out["narrative"]
    assert chunks and chunks[0].startswith("⚠")


def test_caveat_on_llm_failure_path(monkeypatch):
    out, _ = _analyze(monkeypatch, caveats=CAVEAT, row_count=3, llm=_LLM(fail=True))
    assert out["narrative"].startswith("⚠") and out["narrative"].endswith("Query returned 3 rows.")


def test_no_caveat_leaves_narrative_unchanged(monkeypatch):
    # Text long enough (>=20 chars, >=3 words) to not trip is_degenerate_
    # narrative() (main's new check) — a short mock like "Plain answer."
    # trips the same "too little to be a summary of anything" rule a real
    # degenerate model response would, and falls through to the scalar
    # fallback instead of passing the narrative through unchanged, which is
    # not what this test is checking.
    text = "This is a plain, unmodified narrative sentence."
    out, chunks = _analyze(monkeypatch, caveats=[], row_count=1, llm=_LLM(text))
    assert out["narrative"] == text and chunks == [text]


# ── annotation save keeps flag-only columns ──────────────────────────────────

def test_flag_only_column_counts_as_content():
    from app.modules.annotations import service
    src = inspect.getsource(service.put_table_annotations)
    assert "bool(dq_flag) or bool(cov_note)" in src, (
        "put_table_annotations' has_content must count data-quality fields, or a "
        "column whose only annotation is 'masked' is deleted on the next save")


# ── A4 — retrieval trace (table_selector) ────────────────────────────────────

def test_ranked_trace_marks_kept_and_below_k():
    ranked = [{"table_name": f"T{i}", "similarity": 0.5 - i / 100} for i in range(15)]
    trace = _ranked_trace(ranked, [f"T{i}" for i in range(12)])
    assert trace[0] == {"table": "T0", "dense_rank": 1, "similarity": 0.5, "included": True, "reason": "top_k"}
    assert trace[13]["reason"] == "below_k" and trace[13]["included"] is False


def test_alpha_trace_has_no_rank():
    assert _alpha_trace(["A"]) == [{"table": "A", "dense_rank": None, "similarity": None,
                                    "included": True, "reason": "fallback_alpha"}]


@pytest.mark.parametrize("flag", ["masked_constant", "stale", "deprecated"])
def test_every_flag_has_user_facing_text(flag):
    assert flag in data_quality._FLAG_TEXT
