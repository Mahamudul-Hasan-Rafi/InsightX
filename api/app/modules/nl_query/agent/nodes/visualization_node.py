"""
agent/nodes/visualization_node.py
────────────────────────────────────
Decides whether the query result should be visualized and, if so, builds the
exact payload VISUALIZATION_SPEC.md defines — see visualization_builder.py
for the actual column-classification/candidate-detection/payload logic.
This node is a thin LangGraph adapter around it, same pattern as
table_selector_node wrapping context_builder.select_relevant_tables().

Runs after sql_executor succeeds, before result_analyzer — independent of
the narrative (result_analyzer reads state["rows"] directly, not this
node's output), so ordering relative to result_analyzer doesn't matter;
it's placed before purely so the socket "visualization" event reaches the
frontend slightly ahead of "narrative" in the stream.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.visualization_builder import build_visualization

logger = logging.getLogger(__name__)


async def visualization_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """LangGraph node — returns visualization: dict | None."""
    db: AsyncSession = config["configurable"]["db"]
    try:
        viz = await build_visualization(
            question=state.get("question", ""),
            columns=state.get("columns") or [],
            rows=state.get("rows") or [],
            row_count=state.get("row_count", 0),
            tenant_id=state["tenant_id"],
            db=db,
        )
    except Exception as exc:
        # Never let a visualization failure break the pipeline — the
        # narrative/table result is the thing that actually matters.
        logger.warning("Visualization build failed (non-fatal): %s", exc)
        viz = None

    return {"visualization": viz, "viz_substitution_note": _substitution_note(
        state.get("question", ""), (viz or {}).get("vizType", ""))}


def _substitution_note(question: str, actual: str) -> str:
    """
    One sentence when the chart the user NAMED was swapped for another, "" otherwise.

    The swap itself is correct and deliberate — a pie chart of 40 divisions is
    unreadable, and a map needs coordinates the result does not have — but until
    now it happened silently on this path. deterministic_gate already explains it
    on a RE-RENDER ("A pie chart does not suit this data, so it is shown as a bar
    chart instead."); a fresh question with the same wording got the substitute
    chart and no explanation at all. Same event, explained in one path and silent
    in the other, which reads as the assistant ignoring what was asked.

    Deterministic, not model-written: the builder already knows both halves, and
    the one thing this sentence must never do is be vague about which chart the
    user actually got.
    """
    # Imported here rather than at module scope: the builder is a heavier import
    # and this node already depends on it only through build_visualization.
    from app.modules.nl_query.visualization_builder import _extract_requested_chart_type

    requested = _extract_requested_chart_type(question or "")
    if not requested or not actual or requested == actual:
        return ""
    pretty = lambda t: t.replace("_", " ")          # noqa: E731
    return (f"A {pretty(requested)} does not suit this data, "
            f"so it is shown as a {pretty(actual)} instead.")
