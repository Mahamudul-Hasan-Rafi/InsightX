"""
agent/nodes/table_selector.py
──────────────────────────────
Selects which tables are relevant to the user question.

A thin LangGraph adapter around context_builder.select_relevant_tables() —
and, as of this change, genuinely one.

HISTORY, because this docstring asserted the opposite for a long time while
the code did something else. The node used to run a SECOND copy of table
selection: a single dense channel (`ORDER BY embedding <=> :q_vec LIMIT 12`)
plus its own no-embeddings and embed-failure fallbacks. The hybrid's three
fused channels — document vector, heading vector, lexical ts_rank_cd — were
reachable only from POST /{ds}/generate, so socket chat, REST /{ds}/query and
the external API, every path a user actually reaches, ran the weaker ranking.
Every retrieval number in CLAUDE.md had been measured by calling
select_relevant_tables() directly: against code no user executed.

What this node still owns, and why it is not zero code:
  * translating NLQueryState into that function's arguments;
  * turning an empty result into _no_tables_message(), which distinguishes
    "nothing is annotated here" from "annotated, but none permitted" — two
    states with completely different fixes;
  * MAX_TABLES_IN_CONTEXT, whose history is below and is why it is 12.

RBAC: allowed_tables is passed THROUGH, and select_relevant_tables applies it
inside each channel's SQL. Scoping must stay inside the ranking — a
post-filter can return fewer than k permitted tables whenever forbidden ones
hold ranked slots above permitted-but-lower-ranked ones.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.nl_query.intent.context_policy import segment_current_topic
from app.modules.nl_query.intent.contract import DEPENDENT_RELATIONS
from app.modules.nl_query.query_enricher import (
    build_embedding_text, enrich_question,
)
from app.core.config import settings
from app.modules.nl_query import context_builder
from app.modules.nl_query import table_reranker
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

# ── Narrowing k has been attempted THREE times, and failed every time ────────
#
# Recorded here because it is the single most likely "improvement" someone will
# reach for next, and because column-level pruning (Phase 3) is a fourth
# attempt at the same idea on a finer axis:
#
#   1. ceiling 12 -> 8            `applicant` fell out of the set; the model had
#                                 no column to count and emitted a hardcoded 0,
#                                 rendering a chart of zeros.
#   2. R1 enrichment              72.41% -> 62.07%, 3 regressions. Added tables
#                                 evicted needed ones under a fixed k.
#   3. R2 adaptive cut            72.41% -> 68.97%, 2 regressions (P16, P17)
#                                 against 1 fix (P25). Latency p95 also worsened
#                                 72.5s -> 82.6s. Its _adaptive_cut() helper and
#                                 SIMILARITY_RATIO lived here as a deliberate
#                                 no-op until this file stopped ranking at all.
#
# THE FINDING: on this schema the similarity ranking is not discriminative
# enough to trim safely. Observed top similarity is only ~0.32-0.45 and the tail
# is shallow, so rank 9-12 is not reliably less relevant than rank 5-8 — a
# needed table genuinely lives down there. Any cut, by any mechanism,
# eventually removes one.
#
# WHAT WOULD CHANGE THIS (do not narrow without one of them):
#   * Better table documents / embeddings, so the ranking actually separates
#     relevant from irrelevant and the tail becomes safe to drop. The hybrid
#     fusion this node now delegates to is the first real move in that
#     direction — re-measure before assuming the finding above still holds.
#   * Column-level retrieval: prune COLUMNS within a table rather than dropping
#     whole tables. That shrinks the prompt without ever removing a join target,
#     which is the real goal (the DDL, measured at 46.7k-57.4k chars for 12
#     tables, drives both latency and attention dilution).
#
# Tuning any of it until the 30 cases pass would be fitting the test set —
# explicitly forbidden by the anti-overfitting protocol.


# RETAINED, though this node no longer calls it. test_adaptive_k.py states the
# reason explicitly — the cases are "skipped rather than deleted so that
# re-enabling the cut immediately restores full coverage instead of shipping
# with untested behaviour" — and that decision is not this change's to reverse.
# Note where it would go NOW: ranking and limiting moved into
# context_builder.select_relevant_tables(), so re-enabling adaptive-k belongs
# there, applied to the FUSED ranking, not to one channel's raw cosine scores.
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


def _topic_aware_question(state: NLQueryState) -> str:
    """
    The text retrieval should RANK on — the current question, prefixed by the
    question that opened the current topic whenever this turn cannot stand
    alone.

    WHY. This node embedded state["question"] by itself: the current message,
    with no history, even though the intent classifier has already labelled
    the turn's `relation`. On a refinement like "and in April?" the retrieval
    text IS that fragment, so the topic's own table can fall out of the top-12.
    Measured on ORBHRM: recall@12 was 7/11 for follow-ups as typed versus 11/11
    with the topic question prepended (PYHOLTAB rank 22 -> 2, PYATNYER 26 -> 2).

    WHY IT WAS INVISIBLE. The turn usually still ANSWERS correctly, because the
    previous turn's SQL sits in the generation prompt and the model copies the
    table name out of it. But it is then writing SQL against a table whose DDL
    is NOT in context — and find_hallucinated_columns() skips any table it has
    no column list for, so column validation is silently off for precisely the
    table the query depends on. A wrong column there is unvalidated and
    unreported.

    "Which messages are the current topic" is deliberately NOT re-derived here.
    context_policy.segment_current_topic() already owns that definition, the
    intent module's tests cover it, and a second rule in a second file would
    drift from it exactly the way the two table-selection copies did.

    Falls back to the bare question — today's exact behaviour — whenever:
      * `relation` is absent or independent (new_topic / topic_switch). Note
        INTENT_CLASSIFIER_MODE=shadow leaves it empty, so shadow deployments
        are unaffected;
      * there is no history at all, which is the REST /{ds}/query and external
        API case;
      * the topic opener IS the current question, i.e. this turn opened it.
    """
    question = (state.get("question") or "").strip()
    relation = (state.get("relation") or "").strip()
    if relation not in DEPENDENT_RELATIONS:
        return question

    messages = state.get("messages") or []
    if not messages:
        return question

    opener = ""
    for m in segment_current_topic(messages):
        if isinstance(m, HumanMessage) and str(m.content).strip():
            opener = str(m.content).strip()
            break

    if not opener or opener == question:
        return question
    return opener + chr(10) + question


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

    # ── One implementation, at last ──────────────────────────────────────────
    #
    # Everything that stood here was a second, drifted copy of
    # context_builder.select_relevant_tables(): a single dense channel plus its
    # own no-embeddings and embed-failure fallbacks. The hybrid's three fused
    # channels were reachable ONLY from POST /{ds}/generate, so socket chat,
    # REST /{ds}/query and the external API — every path a user actually
    # reaches — ran the weaker ranking, and every retrieval number recorded in
    # CLAUDE.md was measured against code no user executed.
    #
    # select_relevant_tables() carries both fallbacks (no embeddings -> the
    # annotated table list; embedding failure -> alphabetical) and applies
    # allowed_tables IN the SQL of all three channels, so RBAC scoping still
    # happens INSIDE the ranking rather than as a post-filter — a post-filter
    # could silently return fewer than k permitted tables when forbidden ones
    # occupy ranked slots ahead of permitted-but-lower-ranked ones.
    #
    # The embedded text is unchanged in the default configuration: this node
    # embedded build_embedding_text(question, enrichment), and
    # ENRICHMENT_ENABLED is False, so enrich_question() returns "" and
    # build_embedding_text() hands back the raw question — byte-identical to
    # what select_relevant_tables() embeds. Re-enabling R1 enrichment now has
    # to be done in ONE place, which is the point.
    # R1 stays HERE, not in context_builder, and that placement is a safety
    # property test_query_enricher.py asserts: the expansion is a guess about
    # vocabulary, so if it reached the generation path a hallucinated table
    # name would be handed to the SQL model as fact. Retrieval may be wrong and
    # recover; generation may not. Enrichment therefore only ever shapes the
    # text used for RANKING, which is what gets passed below.
    #
    # ENRICHMENT_ENABLED is False today, so enrich_question() returns "" and
    # build_embedding_text() hands back the question unchanged — the ranking
    # text is byte-identical to the raw question. Keeping the call wired means
    # flipping that flag still reaches live chat; dropping it would have
    # silently disconnected R1 from every path a user can reach.
    # R3 — a dependent turn ranks against its TOPIC, not its fragment.
    retrieval_question = _topic_aware_question(state)
    if retrieval_question != question:
        logger.info("Retrieval uses the topic question for a %s turn.",
                    state.get("relation"))

    enrichment    = await enrich_question(retrieval_question, tenant_id, db)
    retrieval_text = build_embedding_text(retrieval_question, enrichment)

    # When the re-ranker is on, retrieve WIDER than the prompt can hold: its
    # whole purpose is to rescue a table ranked below the cut (H17's PYEMPMAS
    # and P07's applicant both sat outside the top 12 but inside the top 30
    # rank_fusion had already scored). With it off this is exactly
    # MAX_TABLES_IN_CONTEXT, so the call is unchanged.
    wide_k = (table_reranker._CANDIDATE_DEPTH
              if settings.retrieval_llm_rerank_enabled
              else MAX_TABLES_IN_CONTEXT)

    ranked = await context_builder.select_relevant_tables(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        question=retrieval_text,
        db=db,
        top_k=wide_k,
        allowed_tables=allowed,
    )

    # Reorders `ranked`; never selects. Disabled, failing, or naming nothing in
    # the candidate list it returns ranked[:MAX_TABLES_IN_CONTEXT] byte for
    # byte, so the flag off IS the pre-re-ranker pipeline.
    selected, _rr = await table_reranker.rerank_tables(
        datasource_id=datasource_id,
        schema_name=schema_name,
        tenant_id=tenant_id,
        question=retrieval_text,
        fused=ranked,
        top_k=MAX_TABLES_IN_CONTEXT,
        db=db,
    )

    if not selected:
        return {
            "selected_tables": [],
            "error_message": await _no_tables_message(
                db, ds_uuid, tenant_id, schema_name
            ),
        }

    logger.info(
        "Table selection: %d table(s) via hybrid retrieval for: %.80s",
        len(selected), question,
    )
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
