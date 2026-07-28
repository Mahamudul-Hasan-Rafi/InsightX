"""
agent/nodes/table_selector.py
──────────────────────────────
Selects which tables are relevant to the user question.

All actual selection logic (pgvector cosine similarity search, plus the
alphabetical/annotated-table fallback chain) lives in
context_builder.select_relevant_tables() — the same function the
(currently unused) SQL-preview endpoint calls. This node is a thin
LangGraph adapter around it so there is exactly one implementation of
"how do we pick relevant tables," instead of two copies that can drift.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_embeddings
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.state import NLQueryState

logger = logging.getLogger(__name__)

MAX_TABLES_IN_CONTEXT = 12


async def table_selector_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — returns selected_tables: list[str].

    Uses LangChain OllamaEmbeddings (replaces the custom httpx embed call)
    so the embedding model is configured in one place via LangChain.
    """
    db: AsyncSession   = config["configurable"]["db"]
    datasource_id      = state["datasource_id"]
    schema_name        = state["schema_name"]
    tenant_id          = state["tenant_id"]
    question           = state["question"]
    ds_uuid            = str(uuid.UUID(datasource_id))

    # table:{name}:read client roles — None means unrestricted (admin bypass).
    # Filtering happens IN the SQL (not as a post-filter) so ranking/limiting
    # to MAX_TABLES_IN_CONTEXT happens within the permitted set, not after —
    # a post-filter could silently return fewer than 12 relevant tables if
    # forbidden ones occupied ranked slots ahead of permitted-but-lower-ranked
    # ones. See app/core/guards.py::get_allowed_tables().
    raw_allowed = state.get("allowed_tables")
    allowed: set[str] | None = set(raw_allowed) if raw_allowed is not None else None

    # ── Check how many embeddings exist ──────────────────────────────────────
    count_res = await db.execute(
        text("""
            SELECT COUNT(*) FROM m3_table_embeddings
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        {"ds_id": ds_uuid, "tid": tenant_id, "schema": schema_name},
    )
    emb_count = count_res.scalar() or 0

    if emb_count == 0:
        # No embeddings — use every annotated table (alphabetical)
        logger.info(
            "No embeddings for %s/%s — falling back to annotated table list.",
            datasource_id, schema_name,
        )
        params: dict[str, Any] = {"ds_id": ds_uuid, "tid": tenant_id, "schema": schema_name, "k": MAX_TABLES_IN_CONTEXT}
        query = """
            SELECT DISTINCT table_name FROM (
                SELECT table_name FROM table_annotations
                WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
                UNION
                SELECT DISTINCT table_name FROM column_annotations
                WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
            ) t
        """
        if allowed is not None:
            query += " WHERE table_name = ANY(:allowed)"
            params["allowed"] = list(allowed)
        query += " ORDER BY table_name LIMIT :k"

        result = await db.execute(text(query), params)
        tables = [row[0] for row in result.all()]
        if not tables:
            return {
                "selected_tables": [],
                "error_message": await _no_tables_message(db, ds_uuid, tenant_id, schema_name),
            }
        return {"selected_tables": tables}

    # ── Embed the question via the tenant's chosen embedding model ────────────
    # M9 — always Ollama (embedding is dim-locked to vector(1024); see
    # app/core/llm_factory.py's get_embeddings docstring).
    try:
        embedder = await get_embeddings(tenant_id=tenant_id, db=db)
        q_vector: list[float] = await embedder.aembed_query(question)
        q_vec_str = "[" + ",".join(str(v) for v in q_vector) + "]"
    except Exception as exc:
        logger.warning(
            "Question embedding failed (%s) — alphabetical fallback.", exc
        )
        params = {"ds_id": ds_uuid, "tid": tenant_id, "schema": schema_name, "k": MAX_TABLES_IN_CONTEXT}
        query = "SELECT table_name FROM m3_table_embeddings WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema"
        if allowed is not None:
            query += " AND table_name = ANY(:allowed)"
            params["allowed"] = list(allowed)
        query += " ORDER BY table_name LIMIT :k"

        result = await db.execute(text(query), params)
        tables = [row[0] for row in result.all()]
        if not tables and allowed is not None:
            return {
                "selected_tables": [],
                "error_message": await _no_tables_message(db, ds_uuid, tenant_id, schema_name),
            }
        return {"selected_tables": tables}

    # ── pgvector cosine similarity search ─────────────────────────────────────
    params = {
        "q_vec":  q_vec_str,
        "ds_id":  ds_uuid,
        "tid":    tenant_id,
        "schema": schema_name,
        "k":      MAX_TABLES_IN_CONTEXT,
    }
    query = """
        SELECT table_name,
               1 - (embedding <=> CAST(:q_vec AS vector)) AS similarity
        FROM m3_table_embeddings
        WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
    """
    if allowed is not None:
        query += " AND table_name = ANY(:allowed)"
        params["allowed"] = list(allowed)
    query += " ORDER BY embedding <=> CAST(:q_vec AS vector) LIMIT :k"

    result = await db.execute(text(query), params)
    rows = result.mappings().all()
    selected = [r["table_name"] for r in rows]

    if rows:
        logger.info(
            "Table selection: %d tables via pgvector (top sim=%.3f) for: %.80s",
            len(selected),
            rows[0]["similarity"],
            question,
        )
    elif allowed is not None:
        return {
            "selected_tables": [],
            "error_message": await _no_tables_message(db, ds_uuid, tenant_id, schema_name),
        }

    return {"selected_tables": selected}


async def _no_tables_message(
    db: AsyncSession, ds_uuid: str, tenant_id: str, schema_name: str,
) -> str:
    """
    Distinguishes "no annotated tables exist at all" from "annotated tables
    exist but none are permitted" — the two have very different fixes
    (annotate the schema vs. request access) and shouldn't be conflated into
    one generic message.
    """
    unfiltered = await db.execute(
        text("""
            SELECT 1 FROM table_annotations
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
            LIMIT 1
        """),
        {"ds_id": ds_uuid, "tid": tenant_id, "schema": schema_name},
    )
    if unfiltered.first() is not None:
        return (
            "You don't have permission to query any tables relevant to this "
            "question. Contact your administrator to request access."
        )
    return (
        "No annotated tables found for this schema. "
        "Use the Data Dictionary (M2) to add descriptions, then retry."
    )
