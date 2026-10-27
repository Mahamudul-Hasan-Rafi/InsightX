"""
tests/test_stream_empty_node_update.py
───────────────────────────────────────
Regression: a graph node that returns {} must not kill the chat turn.

MEASURED IN PRODUCTION (2026-10-05). `deterministic_gate` ends with `return {}`
on its "nothing certain, let the classifier decide" path — which is every
ordinary data question. LangGraph's "updates" stream represents that as None,
not {}, and chat/service.py did:

    for node_name, node_out in chunk.items():
        final.update(node_out)          # TypeError: 'NoneType' object is not iterable

The turn died immediately after `start`, before a single stage ran, and the user
saw a bare "'NoneType' object is not iterable". Every chat question that was not
settled by the deterministic gate failed this way.

WHY NOTHING CAUGHT IT. The REST path (nl_query.service.run_query) uses
graph.ainvoke, which returns the final state and never surfaces per-node
updates. Only the socket path streams them — so the endpoints and the whole test
suite stayed green while the product was broken for users. These two tests cover
the two halves that have to stay true:

  1. LangGraph really does yield None for an empty-dict return (if a future
     version yields {} instead, the guard becomes dead code and this test says
     so rather than leaving a mystery);
  2. the consumer normalises it before use.

The guard belongs at the consumer, not in deterministic_gate: returning {} is
legitimate for ANY node with nothing to add, and the next one to do so would
reintroduce exactly this crash.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import TypedDict

from langgraph.graph import END, START, StateGraph


class _S(TypedDict, total=False):
    a: str


def test_langgraph_yields_none_for_an_empty_node_return():
    """The upstream behaviour the guard exists for. Not our code — theirs."""
    builder = StateGraph(_S)
    builder.add_node("empty", lambda state: {})
    builder.add_node("normal", lambda state: {"a": "x"})
    builder.add_edge(START, "empty")
    builder.add_edge("empty", "normal")
    builder.add_edge("normal", END)
    graph = builder.compile()

    seen: dict[str, object] = {}

    async def drive() -> None:
        async for _mode, chunk in graph.astream({}, stream_mode=["updates"]):
            if isinstance(chunk, dict):
                seen.update(chunk)

    asyncio.run(drive())

    assert seen["empty"] is None, (
        "LangGraph no longer reports an empty node return as None — re-check the "
        "guard in chat/service.run_message_pipeline, which may now be dead code."
    )
    assert seen["normal"] == {"a": "x"}


def test_the_chat_stream_loop_normalises_a_none_node_output():
    """
    The consumer must coerce before the first use. Asserted on the source because
    driving run_message_pipeline needs a datasource, an LLM and a live database —
    none of which belong in a unit test, and all of which were green while this
    bug was live.
    """
    from app.modules.chat import service

    src = inspect.getsource(service.run_message_pipeline)
    loop = src[src.index("for node_name, node_out in chunk.items():"):]
    body = loop[: loop.index("final.update(node_out)")]

    assert "node_out = node_out or {}" in body, (
        "node_out must be normalised BEFORE final.update() and the node_out.get(...) "
        "calls below it — LangGraph yields None for a node that returned {}."
    )
