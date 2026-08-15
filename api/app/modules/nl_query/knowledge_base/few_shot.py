"""
knowledge_base/few_shot.py
───────────────────────────
Self-improving few-shot example retrieval.

How it works
────────────
Two sources feed the candidate pool, both scoped to one datasource + schema:

  1. nl_query_examples — curated examples seeded up front (e.g. from
     domain-expert training data). Available immediately, even before any
     query has ever been run against this schema.
  2. nl_query_history          — past queries the user explicitly marked
     correct (is_correct=True). The system improves automatically: every
     thumbs-up the analyst gives becomes a training signal for subsequent
     queries on the same datasource/schema.

Retrieval strategy
──────────────────
1. Fetch all golden examples + the 20 most recent correct history queries.
2. Embed each candidate question using OllamaEmbeddings.
3. Score against the current question by cosine similarity.
4. Return the top-3 most similar (from either source) as formatted examples.

Fallback: if there are no candidates yet, or if the embedding call fails,
return an empty string — the prompt works without few-shot examples.

Formatted output (injected before the main SQL prompt)
──────────────────────────────────────────────────────
  ### Reference Examples (verified correct queries for this schema)
  -- Question: total deposits by branch last month
  SELECT branch_code, SUM(amount) AS total
  FROM EKYC.transactions
  WHERE trx_date >= ADD_MONTHS(TRUNC(SYSDATE,'MM'),-1)
    AND trx_type = 'DEPOSIT'
  GROUP BY branch_code;

  -- Question: how many accounts were opened this week
  SELECT COUNT(*) AS new_accounts
  FROM EKYC.account
  WHERE open_date >= TRUNC(SYSDATE,'IW');
"""

from __future__ import annotations

import logging
import math
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_embeddings

logger = logging.getLogger(__name__)

# ── Sizing ───────────────────────────────────────────────────────────────────
# Raised from 20/3. Example queries are the single best-evidenced context lever
# in the literature: LinkedIn's production ablation measured +13pp from adding
# them (vs +2pp for written table descriptions), and Pinterest's finding was
# blunter — "your analysts already wrote the perfect prompt". This pipeline had
# the whole mechanism built and was running it at its narrowest setting.
#
# _CANDIDATE_POOL 20 -> 60
#   Only the 20 most RECENT verified queries were eligible for ranking, so a
#   perfect precedent from two months ago could never be retrieved. Cost is one
#   larger SELECT on an indexed table plus cosine over 40 more short strings —
#   microseconds, and it happens once per query.
#
# _TOP_K_EXAMPLES 3 -> 6
#   Three examples is thin coverage for a schema spanning simple counts through
#   window functions and nested aggregates: the top-3 are often all the same
#   SHAPE, so a question needing an unusual construct sees no precedent for it.
#   Cost is ~4 short SQL statements of prompt — on a prompt already running
#   25k-44k characters this is under 5%, and unlike a retrieved TABLE, an extra
#   example cannot evict anything or introduce a joinable-looking wrong table.
#
# NOT raised: the `is_correct = TRUE` filter below. 367 history rows executed
# cleanly but only 40 are user-verified, and "the database accepted it" is not
# evidence of correctness — most of this project's failures ran perfectly and
# returned wrong numbers. Feeding unverified SQL back as exemplars would teach
# the model its own mistakes, which is exactly what known_mistakes.py exists to
# prevent.
_CANDIDATE_POOL  = 60   # rank over this many verified queries
_TOP_K_EXAMPLES  = 6    # inject this many into the prompt


async def fetch_few_shot_examples(
    datasource_id: str,
    schema_name:   str,
    tenant_id:     str,
    question:      str,
    db:            AsyncSession,
) -> str:
    """
    Return a formatted few-shot block (empty string if no examples available).

    Pulls candidates from nl_query_golden_examples (curated) and nl_query_history
    (self-improving, is_correct=True), ranks the combined pool by semantic
    similarity to the current question, and formats the top-K as SQL comments.
    """
    ds_uuid = str(uuid.UUID(datasource_id))
    params  = {"ds_id": ds_uuid, "tid": tenant_id, "schema": schema_name}

    # ── Curated examples (always in the pool, not subject to recency limit) ───
    golden_result = await db.execute(
        text("""
            SELECT question, example_sql AS executed_sql
            FROM nl_query_examples
            WHERE datasource_id = :ds_id AND tenant_id = :tid AND schema_name = :schema
        """),
        params,
    )
    candidates = [dict(r) for r in golden_result.mappings().all()]

    # ── Self-improving history (queries the user marked correct) ──────────────
    history_result = await db.execute(
        text("""
            SELECT question, executed_sql
            FROM nl_query_history
            WHERE datasource_id = :ds_id
              AND tenant_id     = :tid
              AND schema_name   = :schema
              AND is_correct    = TRUE
              AND executed_sql IS NOT NULL
              AND question     IS NOT NULL
            ORDER BY created_at DESC
            LIMIT :pool
        """),
        {**params, "pool": _CANDIDATE_POOL},
    )
    candidates.extend(dict(r) for r in history_result.mappings().all())

    if not candidates:
        return ""   # no examples yet — that's fine

    if len(candidates) == 1:
        # Single example — skip embedding, just use it
        return _format_examples([candidates[0]])

    # ── Semantic ranking ──────────────────────────────────────────────────────
    try:
        # M9 — factory picks the tenant's chosen embed model + base_url.
        embedder = await get_embeddings(tenant_id=tenant_id, db=db)

        # Embed current question and all candidate questions in parallel
        all_texts  = [question] + [c["question"] for c in candidates]
        all_vecs   = await embedder.aembed_documents(all_texts)
        q_vec      = all_vecs[0]
        cand_vecs  = all_vecs[1:]

        scored = [
            (candidates[i], _cosine_sim(q_vec, cand_vecs[i]))
            for i in range(len(candidates))
        ]
        scored.sort(key=lambda x: x[1], reverse=True)
        top_k = [item[0] for item in scored[:_TOP_K_EXAMPLES]]
        return _format_examples([dict(r) for r in top_k])

    except Exception as exc:
        logger.warning("Few-shot embedding failed (%s) — using recency fallback.", exc)
        return _format_examples([dict(c) for c in candidates[:_TOP_K_EXAMPLES]])


# ── Helpers ───────────────────────────────────────────────────────────────────

def _cosine_sim(a: list[float], b: list[float]) -> float:
    dot   = sum(x * y for x, y in zip(a, b))
    mag_a = math.sqrt(sum(x * x for x in a))
    mag_b = math.sqrt(sum(x * x for x in b))
    if mag_a == 0 or mag_b == 0:
        return 0.0
    return dot / (mag_a * mag_b)


def _format_examples(examples: list[dict[str, Any]]) -> str:
    if not examples:
        return ""
    lines = ["### Reference Examples (verified correct queries for this schema)"]
    for ex in examples:
        q   = ex.get("question", "").strip()
        sql = ex.get("executed_sql", "").strip()
        if q and sql:
            lines.append(f"-- Question: {q}")
            lines.append(sql)
            lines.append("")
    return "\n".join(lines)
