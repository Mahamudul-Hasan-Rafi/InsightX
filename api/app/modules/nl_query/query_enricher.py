"""
app/modules/nl_query/query_enricher.py
───────────────────────────────────────
R1 — query enrichment before embedding.

THE PROBLEM (measured, not hypothetical)
────────────────────────────────────────
Table retrieval embeds the user's RAW question and compares it against table
documents that look nothing like a question — they are structured records of a
table's name, description, relationships and every column. A bare question and
a structured schema document occupy different regions of embedding space, so
similarity is dominated by incidental vocabulary overlap.

The failure this causes is concrete. For

    "Show me the number of distinct professions represented in each division."

retrieval returned:

    profession, division, union, applicant_address, upazila, district,
    risk_score, depository_address

`applicant` — the table that actually HOLDS the profession values — did not make
the cut, because the question never says "applicant". The model then had no
column to count and emitted a hardcoded `0`, producing a chart of zeros that
looked entirely plausible. The same gap shows up in the join-path logs as
"Dropped 3 AGE join edge(s) referencing unselected table(s) ['applicant']".

THE FIX
───────
Before embedding, expand the question into the vocabulary a schema document
would use: likely entity/table names, the column concepts implied by the
question, and expansions of domain jargon. Embed the ORIGINAL AND the EXPANSION
TOGETHER, so enrichment can only ADD signal — the raw question's own terms are
still fully present in the embedded text.

DESIGN CONSTRAINTS
──────────────────
* **Retrieval-only.** The enrichment never reaches the SQL-generation prompt.
  A hallucinated table name here can at worst pull an irrelevant table into
  the candidate set, which the existing top-k cut and the DDL manifest already
  tolerate. It can never put a fabricated name in front of the SQL model.
* **Fails open, always.** Any error, timeout, or empty response falls back to
  the raw question. Retrieval degrades to exactly today's behaviour rather than
  breaking — an accuracy feature must never become an availability risk.
* **Hard timeout.** Bounded by ENRICH_TIMEOUT_SECONDS so a slow provider cannot
  blow the latency budget; the spec allows ~0.4s p95 for this step.
* **Small output.** num_predict is deliberately tiny: this is keyword expansion,
  not prose, and a long expansion would dilute the original question's weight in
  the combined embedding.
"""

from __future__ import annotations

import asyncio
import logging
import re

from langchain_core.messages import HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import langfuse_tracing
from app.core.llm_factory import get_chat

logger = logging.getLogger(__name__)

# Wall-clock ceiling for the enrichment call. Past this we abandon it and embed
# the raw question — a late enrichment is worth less than a fast answer.
ENRICH_TIMEOUT_SECONDS = 6.0

# Model used for the expansion. Pinned to a SMALL local model rather than the
# tenant's configured narrative model, because the two are chosen for different
# things: the narrative model is picked for answer quality (a cloud model, or an
# 8B locally), while this output is never seen by anyone and only has to name a
# few entities. Measured warm on this deployment:
#     granite4.1 / llama3.1:8b  ~2000 ms
#     llama3.2:3b                ~460 ms   <- the spec's ~0.4s budget
# A cold Ollama load still exceeds the timeout on the first call after an idle
# period; that fails open to the raw question, which is correct — one degraded
# retrieval beats a 10-second stall.
ENRICH_MODEL = "llama3.2:3b"

# ── DISABLED — measured regression, not a rollout toggle ─────────────────────
# R1 was implemented, verified working (enrichment ran on 19/19 queries with 0
# timeouts, top similarity 0.326 -> 0.346, and the previously-missing
# `applicant` table was retrieved), and then MEASURED against the full 30-case
# baseline. It made accuracy WORSE:
#
#     overall   72.41% -> 62.07%
#     nested    71.43% -> 42.86%
#     join      70.00% -> 60.00%
#     p95 latency  72s -> 109s
#     3 regressions: P16, P17 (PASS->FAIL_ROWS), P23 (PASS->FAIL_EXEC)
#
# ROOT CAUSE: the expansion is generic ("people, organization, department,
# location") rather than schema-specific, so it pulls unrelated tables into the
# candidate set. With a FIXED top-k, every table added is a table evicted —
# so a vaguely-plausible table displaces one the query actually needed. Nested
# and join queries, which need the most tables, lost the most.
#
# WHAT WOULD MAKE IT WORK (do not re-enable without these):
#   1. Ground the expansion in the ACTUAL schema — feed the model the table
#      name list so it proposes real names instead of generic nouns.
#   2. Land R2 first (relative threshold + floor). Enrichment is only safe once
#      k can grow for a genuinely ambiguous question instead of evicting.
#   3. Re-measure against the full 30 and require zero regressions.
#
# Kept rather than deleted: the mechanism is sound and fully tested; it is the
# expansion CONTENT that is wrong. Flip to True only with the above done.
ENRICHMENT_ENABLED = False

# Expansion is keywords, not prose. Small on purpose (see module docstring).
_ENRICH_MAX_TOKENS = 120

_PROMPT = """You are matching a question to tables in a database schema.

AVAILABLE TABLES:
{tables}

QUESTION: {question}

Choose the tables needed to answer this question. Think about where each value
actually LIVES, not just which name sounds similar:
- a question about people's professions needs the table storing PEOPLE, even if
  a separate profession lookup table also exists
- "per X" needs the X table AND whatever links records to it (often an address
  or join table)

Reply with ONLY a comma-separated list of table names copied EXACTLY from the
list above. No other words. Maximum 8 names."""


def _clean(raw: str) -> str:
    """
    Reduce the model's reply to a bare keyword list.

    Tolerant by design: this runs on the hot path and a formatting quirk must
    degrade the expansion, never raise.
    """
    if not raw:
        return ""
    text = raw.strip()
    # Drop markdown fences / leading labels the model may add anyway.
    text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    text = re.sub(r"^(keywords?|answer|entities)\s*:\s*", "", text, flags=re.IGNORECASE)
    # Strip bullet markers FIRST, then collapse newlines. The other order turns
    # "- applicant\n- division" into "- applicant, - division", because once the
    # newlines are gone `^` no longer matches at each item.
    text = re.sub(r"^[ \t]*[-*•]+[ \t]*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[\n\r]+", ", ", text)
    parts = [p.strip().lower() for p in text.split(",")]
    # Drop empties, absurdly long fragments (a sentence slipped through), and
    # duplicates while preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if not p or len(p) > 40 or p in seen:
            continue
        seen.add(p)
        out.append(p)
    return ", ".join(out[:20])


def build_embedding_text(question: str, enrichment: str) -> str:
    """
    Combine the question and its expansion into the text that gets embedded.

    The question comes FIRST and is kept verbatim: enrichment augments, never
    replaces. If the expansion is empty this returns the question unchanged, so
    the fallback path is byte-identical to pre-R1 behaviour.
    """
    q = (question or "").strip()
    e = (enrichment or "").strip()
    if not e:
        return q
    return f"{q}\n{e}"


async def enrich_question(
    question: str,
    tenant_id: str,
    db: AsyncSession,
    table_names: list[str] | None = None,
) -> str:
    """
    Return a keyword expansion of `question`, or "" if enrichment is unavailable.

    Never raises. "" means "embed the raw question", which is exactly what the
    pipeline did before R1.
    """
    if not ENRICHMENT_ENABLED:
        # Off by default — see ENRICHMENT_ENABLED. Returning "" makes
        # build_embedding_text() hand back the raw question unchanged, so the
        # embedded text is byte-identical to pre-R1 behaviour.
        return ""

    if not question or not question.strip():
        return ""

    try:
        llm = await get_chat(
            purpose="narrative",       # comprehension task, not code generation
            tenant_id=tenant_id,
            db=db,
            temperature=0,
            num_predict=_ENRICH_MAX_TOKENS,
            reasoning_effort="low",    # keyword expansion needs no deliberation
            # Two-tier routing: run this on the tenant's LOCAL model. Measured
            # against the cloud provider this call exceeded the 6s timeout on
            # every request, so R1 degraded to a no-op — a feature that only
            # ever fell back is worse than no feature, because it still costs a
            # round-trip before giving up.
            prefer_local=True,
            model_override=ENRICH_MODEL,
        )
        # Names this model call in Langfuse traces (no effect on the request).
        langfuse_tracing.label_next_call("query_enricher")
        reply = await asyncio.wait_for(
            llm.ainvoke([HumanMessage(content=_PROMPT.format(
                question=question,
                # Grounding the expansion in the ACTUAL table list is the fix for
                # R1's measured regression: without it the model emitted generic
                # nouns ("people", "organization") that matched nothing and
                # evicted real tables from a fixed top-k. Given the real names it
                # can only propose names that exist.
                tables=", ".join(table_names or []) or "(unknown)",
            ))]),
            timeout=ENRICH_TIMEOUT_SECONDS,
        )
        enriched = _clean(getattr(reply, "content", "") or "")
        if enriched:
            logger.info("Query enrichment: %s", enriched[:160])
        else:
            logger.info("Query enrichment returned nothing — embedding raw question.")
        return enriched
    except asyncio.TimeoutError:
        logger.warning(
            "Query enrichment timed out after %.1fs — embedding raw question.",
            ENRICH_TIMEOUT_SECONDS,
        )
        return ""
    except Exception as exc:
        logger.warning("Query enrichment failed (%s) — embedding raw question.", exc)
        return ""
