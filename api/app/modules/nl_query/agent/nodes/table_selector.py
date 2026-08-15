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
from app.modules.nl_query.query_enricher import (
    build_embedding_text, enrich_question,
)
from app.modules.nl_query import context_builder
from app.modules.nl_query.agent.state import NLQueryState

logger = logging.getLogger(__name__)

# Ceiling on tables injected into the SQL-generation prompt.
#
# REVERTED 8 -> 12. Lowering this to 8 for latency caused a real accuracy
# regression: "number of distinct professions per division" retrieved
# [profession, division, union, applicant_address, upazila, district,
# risk_score, depository_address] — WITHOUT `applicant`, the table that
# actually holds the profession values. With no way to count, the model
# emitted a hardcoded `0` placeholder and produced a chart of zeros.
#
# The lesson is that the tail of the ranking is not reliably noise: current
# retrieval embeds the bare question against table documents, and a table can
# be essential yet rank 9th. Trimming k is only safe AFTER retrieval ranks the
# needed table highly — i.e. after R1 (query enrichment) and R2 (relative
# threshold with a recall-validated floor), both of which are tuned on the eval
# harness. Cutting k first optimised latency by breaking correctness.
MAX_TABLES_IN_CONTEXT = 12

# ── R2 — adaptive-k ──────────────────────────────────────────────────────────
# Retrieval previously returned EXACTLY MAX_TABLES_IN_CONTEXT every time,
# regardless of whether table 12 had any relevance at all. Two costs:
#   * irrelevant tables are prompt tokens the model must read past, and it can
#     wrongly join to them (P10's CROSS JOIN of division x profession);
#   * with a hard ceiling, adding a table EVICTS one — which is exactly how R1's
#     enrichment regressed accuracy.
#
# So the cut is RELATIVE to the best match rather than an absolute similarity
# threshold. An absolute number cannot be chosen safely: cosine scores shift with
# the datasource, the embedding model and the phrasing (observed top similarity
# ranges ~0.32-0.45 on this schema alone), so any constant would be wrong
# somewhere. A ratio adapts automatically.
#
# MIN_TABLES is the safety net that makes this non-destructive: the cut only
# operates on the TAIL, never below the floor. B3's measured lesson is that a
# needed table can rank 9th, so the floor is deliberately generous — this trims
# obvious noise, it does not aggressively minimise k.
# ── DISABLED — measured regression ───────────────────────────────────────────
# MIN_TABLES_IN_CONTEXT == MAX_TABLES_IN_CONTEXT makes _adaptive_cut() a no-op:
# the floor protects the entire ranking, so nothing is ever trimmed.
#
# WHY. Trimming retrieval has now been attempted THREE independent ways, and all
# three regressed accuracy on the full 30-case gate:
#
#   1. ceiling 12 -> 8            `applicant` fell out of the set; the model had
#                                 no column to count and emitted a hardcoded 0,
#                                 rendering a chart of zeros.
#   2. R1 enrichment              72.41% -> 62.07%, 3 regressions. Added tables
#                                 evicted needed ones under a fixed k.
#   3. R2 adaptive cut (this)     72.41% -> 68.97%, 2 regressions (P16, P17)
#                                 against 1 fix (P25). Latency p95 also worsened
#                                 72.5s -> 82.6s.
#
# THE FINDING: on this schema the similarity ranking is not discriminative
# enough to trim safely. Observed top similarity is only ~0.32-0.45 and the tail
# is shallow, so rank 9-12 is not reliably less relevant than rank 5-8 — a
# needed table genuinely lives down there (measured in B3). Any cut, by any
# mechanism, eventually removes one.
#
# WHAT WOULD CHANGE THIS (do not re-enable without one of them):
#   * Better table documents / embeddings, so the ranking actually separates
#     relevant from irrelevant and the tail becomes safe to drop.
#   * Column-level retrieval: prune COLUMNS within a table rather than dropping
#     whole tables. That shrinks the prompt without ever removing a join target,
#     which is the real goal (the ~25k-char prompt drives the latency).
#
# Tuning MIN/RATIO until the 30 cases pass would be fitting the test set —
# explicitly forbidden by the anti-overfitting protocol — so the values are left
# at a safe no-op instead of quietly nudged.
MIN_TABLES_IN_CONTEXT = MAX_TABLES_IN_CONTEXT
SIMILARITY_RATIO = 0.75


def _adaptive_cut(rows: list) -> list[str]:
    """
    R2 — keep the head of the ranking, drop the clearly-irrelevant tail.

    Rules, in order:
      1. Always keep the first MIN_TABLES_IN_CONTEXT rows. The floor is what
         makes this safe: B3 measured a case where the table the query needed
         (`applicant`) ranked 9th, so anything that can cut below ~8 risks
         removing a required table and producing a confidently wrong answer.
      2. Beyond the floor, keep a row only while its similarity is within
         SIMILARITY_RATIO of the BEST row's similarity.
      3. Stop at the first row that falls below — the list is already sorted by
         similarity, so everything after it is worse. This is an elbow cut, not
         a filter: it never keeps a low-scoring row just because a later one
         happens to score higher (it cannot).

    Relative rather than absolute by design — see SIMILARITY_RATIO's comment.
    """
    if not rows:
        return []

    top = rows[0]["similarity"]
    # A non-positive or missing top score means the similarity signal is
    # meaningless for this query; fall back to the full ranked list rather than
    # inventing a cut from noise.
    if not top or top <= 0:
        return [r["table_name"] for r in rows]

    cutoff = top * SIMILARITY_RATIO
    kept: list[str] = []
    for i, r in enumerate(rows):
        if i < MIN_TABLES_IN_CONTEXT or r["similarity"] >= cutoff:
            kept.append(r["table_name"])
        else:
            break
    return kept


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
        # ── R1 — query enrichment ────────────────────────────────────────────
        # The raw question and a table DOCUMENT (name + description +
        # relationships + every column) live in different regions of embedding
        # space, so similarity is driven by incidental vocabulary overlap. A
        # question about "professions per division" never says "applicant", so
        # the table actually holding professions did not rank — and the model,
        # with nothing to count, emitted a hardcoded 0.
        #
        # The expansion is appended to the question, never substituted for it,
        # so this can only ADD retrieval signal. Enrichment failures return ""
        # and the embedded text is byte-identical to pre-R1 behaviour.
        enrichment = await enrich_question(question, tenant_id, db)
        embed_text = build_embedding_text(question, enrichment)

        embedder = await get_embeddings(tenant_id=tenant_id, db=db)
        q_vector: list[float] = await embedder.aembed_query(embed_text)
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
    selected = _adaptive_cut(rows)

    if rows:
        logger.info(
            "Table selection: %d of %d tables kept via pgvector "
            "(top sim=%.3f, cut below %.3f) for: %.80s",
            len(selected), len(rows),
            rows[0]["similarity"],
            rows[0]["similarity"] * SIMILARITY_RATIO,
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
