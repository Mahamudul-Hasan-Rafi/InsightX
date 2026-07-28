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

    return {"visualization": viz}
