"""
tests/test_review_caveats.py
────────────────────────────
critic_fail_final_action="warn" (2026-10-14): when the semantic critic still
has concerns after its one revision, the query runs and the unresolved
concerns are shown as a short note BEFORE the narrative — on every exit path
of result_analyzer, exactly like data-quality caveats (and after them, so a
data-quality warning stays the very first thing the user reads).

Also pins the fix for the zero-aggregate exit, which used to drop the caveat
prefix entirely despite the module's "every exit path" contract.

Pure: compute_caveats, the narrative model and the stream writer are faked.
"""
from __future__ import annotations

import asyncio

import pytest

from app.modules.nl_query.agent.nodes import result_analyzer as ra


@pytest.fixture(autouse=True)
def show_banners(monkeypatch):
    # These tests pin how the banners are SHOWN. Showing them is opt-in since
    # 2026-11-02 (narrative_show_* settings, default off); the hidden default
    # is covered at the end of tests/test_review_caveats.py.
    from app.core.config import settings
    monkeypatch.setattr(settings, "narrative_show_review_caveats", True)
    monkeypatch.setattr(settings, "narrative_show_data_quality_caveats", True)

REVIEW = [{"issue": "UNREQUESTED FILTER - WHERE x = 1 (question: no mention)"}]
DQ = [{"object": "T.C", "flag": "masked_constant", "note": "constant 1"}]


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


def _analyze(monkeypatch, *, rows, llm, review=REVIEW, dq=(), missing=None):
    chunks: list[str] = []

    async def fake_caveats(**_k):
        return list(dq)

    async def fake_chat(**_k):
        return llm

    async def fake_summary(narrative, **_k):
        return "summary"

    async def fake_empty(*_a, **_k):
        return "No results for that question."

    async def fake_no_data(*_a, **_k):
        return missing

    monkeypatch.setattr(ra, "compute_caveats", fake_caveats)
    monkeypatch.setattr(ra, "get_chat", fake_chat)
    monkeypatch.setattr(ra, "_generate_summary", fake_summary)
    monkeypatch.setattr(ra, "empty_result_message", fake_empty)
    monkeypatch.setattr(ra, "no_data_for_period", fake_no_data)
    monkeypatch.setattr(ra, "get_stream_writer", lambda: (lambda d: chunks.append(d["chunk"])))
    state = {"question": "how many", "generated_sql": "SELECT COUNT(*) FROM T",
             "columns": ["N"], "rows": rows, "row_count": len(rows),
             "tenant_id": "t", "datasource_id": "00000000-0000-0000-0000-000000000000",
             "schema_name": "S", "db_config": {"engine": "postgresql"}, "review_caveats": review}
    out = asyncio.run(ra.result_analyzer_node(state, {"configurable": {"db": None}}))
    return out, chunks


NOTE = "Unresolved reviewer concern"
TEXT = "This is a plain, unmodified narrative sentence."


def test_note_on_the_normal_path_and_streamed_first(monkeypatch):
    out, chunks = _analyze(monkeypatch, rows=[[5]], llm=_LLM(TEXT))
    assert out["narrative"].startswith("⚠") and NOTE in out["narrative"]
    assert out["narrative"].endswith(TEXT) and NOTE in chunks[0]


def test_note_on_the_empty_result_path(monkeypatch):
    out, _ = _analyze(monkeypatch, rows=[], llm=_LLM("unused"))
    assert NOTE in out["narrative"] and "No results for that question." in out["narrative"]


def test_unresolved_reason_is_shown_even_for_zero_rows_but_not_stored_as_answer_summary(monkeypatch):
    review = [{"issue": "The year filter may be missing",
               "why": "The supported checks could not independently prove it."}]
    out, _ = _analyze(monkeypatch, rows=[], llm=_LLM("unused"), review=review)
    assert "Why it remains unresolved" in out["narrative"]
    assert review[0]["why"] in out["narrative"]
    assert out["narrative_summary"] == "No results for that question."


def test_note_on_the_llm_failure_path(monkeypatch):
    out, _ = _analyze(monkeypatch, rows=[[5], [6]], llm=_LLM(fail=True))
    assert NOTE in out["narrative"] and out["narrative"].endswith("Query returned 2 rows.")


def test_note_and_dq_caveat_on_the_zero_aggregate_path(monkeypatch):
    out, _ = _analyze(monkeypatch, rows=[[0]], llm=_LLM("unused"), dq=DQ,
                      missing="There is no data for that period.")
    assert out["narrative"].endswith("There is no data for that period.")
    assert NOTE in out["narrative"] and "Data-quality caveat" in out["narrative"]
    assert out["data_quality_caveats"] == DQ


def test_data_quality_caveat_stays_first(monkeypatch):
    out, _ = _analyze(monkeypatch, rows=[[5]], llm=_LLM(TEXT), dq=DQ)
    assert out["narrative"].index("Data-quality caveat") < out["narrative"].index(NOTE)


def test_no_review_caveats_means_no_note(monkeypatch):
    out, _ = _analyze(monkeypatch, rows=[[5]], llm=_LLM(TEXT), review=[])
    assert out["narrative"] == TEXT


# ── Default (2026-11-02): both banners hidden, structured data kept ──────────
def test_by_default_neither_banner_is_shown_but_both_are_kept(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "narrative_show_review_caveats", False)
    monkeypatch.setattr(settings, "narrative_show_data_quality_caveats", False)
    out, chunks = _analyze(monkeypatch, rows=[[5]], llm=_LLM(TEXT), dq=DQ)
    assert out["narrative"] == TEXT                       # the answer only
    assert NOTE not in "".join(chunks) and "Data-quality" not in "".join(chunks)
    assert out["data_quality_caveats"] == DQ              # still returned for audit


def test_hidden_banners_still_keep_the_empty_and_failure_paths_clean(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "narrative_show_review_caveats", False)
    monkeypatch.setattr(settings, "narrative_show_data_quality_caveats", False)
    empty, _ = _analyze(monkeypatch, rows=[], llm=_LLM(TEXT), dq=DQ)
    assert empty["narrative"] == "No results for that question."
    failed, _ = _analyze(monkeypatch, rows=[[5]], llm=_LLM(fail=True), dq=DQ)
    assert NOTE not in failed["narrative"] and "Data-quality" not in failed["narrative"]
