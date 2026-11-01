"""
agent/nodes/schema_exploration_node.py
───────────────────────────────────────
LangGraph adapter for the `@schema-exploration` mode: turns graph state into
a call to schema_exploration.service.explore() and its response back into
state. No logic of its own — the package's service is the single entry point.

Reached two ways: through route_after_turn_detection when deterministic_gate_node
(or, for direct callers, export_detector_node) found the token, and through
route_intent when the classifier decided an untagged question is about the
schema. Followed only by END (agent/graph.py). Its imports are part of the
isolation test: this file must not pull in context_loader, sql_executor or
anything else that reaches the target database.

The one thing it derives itself is `previous_question`: the question of the
conversation's previous turn, when that turn was ALSO answered by this mode.
service.explore() decides whether the current question is a follow-up to it.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query.agent.state import NLQueryState
from app.modules.nl_query.intent.deterministic import strip_schema_exploration_token
from app.modules.nl_query.schema_exploration import service
from app.modules.nl_query.schema_exploration.access import lookup_datasource_name, scope_from_state

logger = logging.getLogger(__name__)


def previous_exploration_question(messages: list[Any] | None) -> Optional[str]:
    """
    The user question of the last turn, when that turn's answer came from
    `@schema-exploration` (its AIMessage carries route="schema_exploration"
    in additional_kwargs — chat/service.py::_load_history). The token is
    stripped. None when the last assistant turn was anything else, so a
    schema question after a SQL turn is never mixed with that SQL topic.
    """
    msgs = list(messages or [])
    for i in range(len(msgs) - 1, -1, -1):
        if not isinstance(msgs[i], AIMessage):
            continue
        if (getattr(msgs[i], "additional_kwargs", None) or {}).get("route") != "schema_exploration":
            return None
        for j in range(i - 1, -1, -1):
            if isinstance(msgs[j], HumanMessage):
                _, cleaned = strip_schema_exploration_token(str(msgs[j].content or ""))
                return cleaned.strip() or None
        return None
    return None


async def schema_exploration_node(state: NLQueryState, config: RunnableConfig) -> dict[str, Any]:
    db: AsyncSession = config["configurable"]["db"]
    configurable = config.get("configurable", {}) or {}
    datasource_id = state["datasource_id"]
    tenant_id = state["tenant_id"]

    # The datasource NAME is the key every Keycloak grant is written against.
    ds_name = await lookup_datasource_name(datasource_id, tenant_id, db)
    scope = scope_from_state(state, datasource_name=ds_name)

    resp = await service.explore(
        question=state.get("question", ""),
        datasource_id=datasource_id,
        schema_name=state["schema_name"],
        tenant_id=tenant_id,
        user_id=state.get("user_id", ""),
        scope=scope,
        db=db,
        # Display name / IP for the activity trail, when the socket layer
        # supplied them through the run config; absent on the REST path.
        user_name=configurable.get("user_name"),
        ip_address=configurable.get("ip_address"),
        audit=configurable.get("audit_schema_exploration", True),
        previous_question=previous_exploration_question(state.get("messages")),
    )
    return {
        "narrative":          service.to_markdown(resp),
        "narrative_summary":  resp.summary[:300],
        "schema_exploration": resp.model_dump(mode="json"),
        # Recorded as tables_used on the chat message and in nl_query_history
        # — the audit-facing "which tables did this turn touch".
        "selected_tables":    [t.table_name for t in resp.tables],
    }
