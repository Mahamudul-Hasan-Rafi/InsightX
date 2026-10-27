"""Elasticsearch prompt archive (app/core/prompt_archive.py) — offline tests.

The writer thread is replaced by a plain queue the test reads, so these check
exactly what one model call produces as a document, without a cluster.
"""
import asyncio
import queue

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.core import langfuse_tracing as lt
from app.core import prompt_archive as pa
from app.core.config import settings


@pytest.fixture
def archived(monkeypatch):
    """Archive ON, writing into a queue the test inspects."""
    q: queue.Queue = queue.Queue()
    monkeypatch.setattr(settings, "elastic_prompts_enabled", True)
    monkeypatch.setattr(settings, "elastic_prompts_max_text_chars", 1_000_000)
    monkeypatch.setattr(pa, "_queue", lambda: q)
    monkeypatch.setattr(settings, "langfuse_enabled", False)
    lt._reset_for_tests()

    def docs():
        out = []
        while not q.empty():
            out.append(q.get_nowait())
        return out
    return docs


def _llm(responses, purpose="sql"):
    return FakeListChatModel(responses=responses,
                             callbacks=pa.model_callbacks(purpose=purpose),
                             metadata={"insightx_purpose": purpose, "insightx_provider": "openrouter"})


def test_one_document_per_call_with_full_input_and_reply(archived):
    async def run():
        lt.label_next_call("sql_generation", prompt_composition={"schema": 120})
        await _llm(["SELECT 1 FROM DUAL"]).ainvoke(
            [SystemMessage(content="SYSTEM CONTRACT"), HumanMessage(content="### Question\nhow many?")])
    asyncio.run(run())
    [doc] = archived()
    assert [(m["role"], m["content"]) for m in doc["messages"]] == [
        ("system", "SYSTEM CONTRACT"), ("user", "### Question\nhow many?")]
    assert doc["system_prompt"] == "SYSTEM CONTRACT"
    assert doc["user_prompt"] == "### Question\nhow many?"
    assert doc["prompt"] == "[SYSTEM]\nSYSTEM CONTRACT\n\n[USER]\n### Question\nhow many?"
    assert doc["prompt_chars"] == len("SYSTEM CONTRACT") + len("### Question\nhow many?")
    assert doc["response"] == "SELECT 1 FROM DUAL" and doc["outcome"] == "ok"
    assert doc["stage"] == "sql_generation"
    assert doc["details"] == {"prompt_composition": {"schema": 120}}
    assert doc["purpose"] == "sql" and doc["provider"] == "openrouter"
    assert doc["latency_ms"] >= 0 and doc["truncated"] is False


def test_nothing_is_queued_until_the_call_ends(archived):
    handler = pa.PromptArchiveHandler(purpose="sql")
    handler.on_chat_model_start({}, [[HumanMessage(content="q")]], run_id="r1",
                                metadata={}, invocation_params={})
    assert archived() == []                       # held, not yet written
    handler.on_llm_error(RuntimeError("provider down"), run_id="r1")
    [doc] = archived()
    assert doc["outcome"] == "error" and "provider down" in doc["error"]
    assert doc["user_prompt"] == "q"


def test_label_is_shared_with_langfuse_but_never_leaks_to_the_next_call(archived):
    async def run():
        lt.label_next_call("critic_review")
        llm = _llm(["a", "b"])
        await llm.ainvoke([HumanMessage(content="first")])
        await llm.ainvoke([HumanMessage(content="second")])
    asyncio.run(run())
    first, second = archived()
    assert first["stage"] == "critic_review"
    assert second["stage"] is None


def test_long_text_is_cut_with_a_marker(archived, monkeypatch):
    monkeypatch.setattr(settings, "elastic_prompts_max_text_chars", 10_000)
    asyncio.run(_llm(["ok"]).ainvoke([HumanMessage(content="x" * 25_000)]))
    [doc] = archived()
    assert doc["truncated"] is True and doc["prompt_chars"] == 25_000
    assert doc["user_prompt"].startswith("x" * 10_000) and "25,000 chars total" in doc["user_prompt"]


def test_disabled_attaches_nothing(monkeypatch):
    monkeypatch.setattr(settings, "elastic_prompts_enabled", False)
    pa._reset_for_tests()
    assert pa.model_callbacks(purpose="sql") == []


def test_misconfigured_fails_open(monkeypatch):
    monkeypatch.setattr(settings, "elastic_prompts_enabled", True)
    monkeypatch.setattr(settings, "elastic_prompts_password", "")
    pa._reset_for_tests()
    try:
        assert pa.model_callbacks(purpose="sql") == []
    finally:
        pa._reset_for_tests()


# ─────────────────────────────────────────────────────────────────────────
# Cancelled / timed-out calls (2026-10-27: a result-judge timeout left no
# record — LangChain sends neither on_llm_end nor on_llm_error on cancel)
# ─────────────────────────────────────────────────────────────────────────

class _SlowChat(FakeListChatModel):
    """A model that never answers in time."""
    async def _agenerate(self, *args, **kwargs):
        await asyncio.sleep(10)
        return await super()._agenerate(*args, **kwargs)


def test_cancelled_call_is_archived_with_its_prompt(archived):
    import gc

    async def run():
        llm = _SlowChat(responses=["never"], callbacks=pa.model_callbacks(purpose="sql"),
                        metadata={"insightx_purpose": "sql"})
        lt.label_next_call("result_judge")
        try:
            async with asyncio.timeout(0.2):
                await llm.ainvoke([SystemMessage(content="JUDGE CONTRACT"),
                                   HumanMessage(content="judge this result")])
        except TimeoutError:
            pass
        assert archived() == []          # no end event arrived…
        del llm                           # …so the discarded handler records it
        gc.collect()
    asyncio.run(run())
    [doc] = archived()
    assert doc["outcome"] == "cancelled" and "cancelled or timed out" in doc["error"]
    assert doc["system_prompt"] == "JUDGE CONTRACT" and doc["stage"] == "result_judge"
    assert doc["latency_ms"] >= 150


def test_sweep_records_calls_that_never_end(archived, monkeypatch):
    handler = pa.PromptArchiveHandler(purpose="sql")
    handler.on_chat_model_start({}, [[HumanMessage(content="q")]], run_id="r-stuck",
                                metadata={}, invocation_params={})
    monkeypatch.setattr(pa, "_PENDING_MAX_AGE_SECONDS", -1)   # everything is "old"
    pa._sweep_stale_pending()
    [doc] = archived()
    assert doc["outcome"] == "no_end_event" and doc["user_prompt"] == "q"
    handler._run_ids.clear()             # nothing left for __del__ to write
