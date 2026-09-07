"""
agent/nodes/context_loader.py
──────────────────────────────
Prepares the runtime environment before SQL generation begins.

Responsibilities
────────────────
1. Index freshness — reconcile which tables belong in the retrieval index
   (cheap, metadata-DB only) and index inline only when the schema has nothing
   usable yet. The first query against a fresh schema is slower; afterwards
   this costs two indexed SELECTs. Delegated to
   context_builder.ensure_index_fresh so the REST preview path shares it.

2. Credential resolution — decrypt and return the datasource runtime config
   (host, port, engine, credentials, TLS settings).  Stored in state["db_config"]
   so downstream nodes never touch the datasource service directly.

This node sits between intent_classifier and table_selector in the SQL pipeline.
It is NOT called for conversational intents (those go straight to chat_node).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.datasources.service import get_datasource_runtime_config
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.state import NLQueryState

logger = logging.getLogger(__name__)


async def context_loader_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — lazy index + credential resolution.

    Injects db_config into state so table_selector and sql_executor can
    reach the target datasource without re-fetching credentials.
    """
    db: AsyncSession     = config["configurable"]["db"]
    datasource_id: str   = state["datasource_id"]
    schema_name:   str   = state["schema_name"]
    tenant_id:     str   = state["tenant_id"]

    # ── 1. Keep the retrieval index honest ────────────────────────────────────
    #
    # This used to be `if _count_embeddings(...) == 0: index_schema(...)`, and
    # the count gate was the problem: ONE embedding row suppressed it forever.
    # So a table that stopped being indexable - soft-deleted by schema-drift
    # reconciliation, or its annotations removed - kept its row and went on
    # being retrieved indefinitely, and the only cure was an admin manually
    # calling POST /index. That is not a cosmetic leak: retrieval takes a
    # fixed top-12, so every stale row admitted evicts a real business table
    # from the prompt.
    #
    # ensure_index_fresh always reconciles MEMBERSHIP (cheap, metadata-DB
    # only) and blocks on embedding only when there is nothing to retrieve
    # with at all - preserving the old behaviour for a genuinely unindexed
    # schema without paying it on every question. It never raises.
    #
    # This node is the right home for it because every entry point reaches it:
    # socket chat, REST /query, a resumed conversation, and the external API.
    # The chat page's own POST /index on source selection cannot cover the
    # last two.
    await context_builder.ensure_index_fresh(
        datasource_id, schema_name, tenant_id, db
    )

    # ── 2. Resolve datasource credentials ─────────────────────────────────────
    db_config: dict[str, Any] = await get_datasource_runtime_config(
        datasource_id=datasource_id,
        tenant_id=tenant_id,
        db=db,
    )
    # Inject schema_name so Oracle executor can set CURRENT_SCHEMA session var
    db_config["schema_name"] = schema_name

    return {"db_config": db_config}


# ── Internal helpers ──────────────────────────────────────────────────────────

# _count_embeddings lived here. It is gone deliberately: a bare
# "are there any rows?" check is exactly the gate that let a stale index
# persist forever, and leaving the helper around invites its return.
# context_builder.reconcile_index_membership answers the useful question -
# "are they the RIGHT rows?" - instead.
