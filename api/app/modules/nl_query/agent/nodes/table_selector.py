"""
agent/nodes/table_selector.py
──────────────────────────────
Selects which tables are relevant to the user question.

A LangGraph adapter around the shared hierarchical retrieval service. Its
flag-off path retains context_builder.select_relevant_tables() and the existing
reranker; enabled experiments add bounded column, graph and planner evidence.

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
  * translating NLQueryState into the shared service's scoped arguments;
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

from app.modules.nl_query.intent.context_policy import segment_current_topic, without_schema_turns
from app.modules.nl_query.intent.contract import DEPENDENT_RELATIONS
from app.modules.nl_query.query_enricher import (
    build_embedding_text, enrich_question,
)
from app.core.config import settings
from app.modules.nl_query.agent.state import NLQueryState

from app.modules.nl_query.intent.diagnostics import emit

logger = logging.getLogger(__name__)

# Ceiling on ranked tables. Bounded join/lookup context completion may add at
# most two permitted dependencies; it does not change raw recall@12 scoring.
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

# ── A4 — retrieval tracing depth ─────────────────────────────────────────────
# Originally: the pgvector query read this many ranked rows so the eval
# harness could measure Recall@K and MRR PAST the MAX_TABLES_IN_CONTEXT cut (a
# gold table ranked 15th is a very different failure from one not ranked at
# all). Channel depths stay unchanged; shared-selector diagnostics now expose
# channel/fused ranks and this node adds the final selection rank. This older
# constant remains unused rather than changing candidate depths in Phase D.
TRACE_DEPTH = 40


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

    The opener supplies the entity; the latest substantive question and recent
    detail answers supply the current measure and period. The assembled text is
    used for RANKING only. It is never published as effective_question and
    never value-grounded: deciding what a follow-up carries over is
    question_resolver's job, and later stages read only its result.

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
    if state.get("effective_question"):
        return state["effective_question"]
    relation = (state.get("relation") or "").strip()
    if relation not in DEPENDENT_RELATIONS:
        return question

    messages = state.get("messages") or []
    if not messages:
        return question

    topic_questions = [str(m.content).strip() for m in without_schema_turns(segment_current_topic(messages))
                       if isinstance(m, HumanMessage) and str(m.content).strip()]
    opener = topic_questions[0] if topic_questions else ""

    if not opener or opener == question:
        return question
    # The opener identifies the entity but may not contain the latest measure.
    # Keep the latest substantive request plus recent detail answers (including
    # a separately supplied year), rather than reducing a clarification chain
    # to "tell me about Rafi" + "from October to December".
    from app.modules.nl_query.intent.history import looks_like_an_answer
    substantive = next((q for q in reversed(topic_questions) if not looks_like_an_answer(q)), opener)
    retained = {0, *range(max(0, len(topic_questions) - 4), len(topic_questions))}
    retained.add(topic_questions.index(substantive))
    parts = [topic_questions[i] for i in sorted(retained) if topic_questions[i] != question]
    return chr(10).join(dict.fromkeys([*parts, question]))


async def _missing_join_hubs(selected, datasource_id, tenant_id, schema_name, allowed, db):
    """At most two permitted hubs referenced by two distinct selected tables.

    This is context completion, not a changed raw retrieval score. Multiple
    approver FKs from one table count once, preventing an approval workflow from
    dominating the signal. None/empty grants keep their distinct meanings.
    """
    if not selected or db is None or (allowed is not None and not allowed):
        return []
    rows = (await db.execute(text("""
        WITH neighbors AS (
          SELECT UPPER(from_table) AS candidate, UPPER(to_table) AS neighbor
          FROM table_relationships WHERE datasource_id=CAST(:ds AS uuid)
            AND tenant_id=:tid AND schema_name=:schema
          UNION
          SELECT UPPER(to_table), UPPER(from_table)
          FROM table_relationships WHERE datasource_id=CAST(:ds AS uuid)
            AND tenant_id=:tid AND schema_name=:schema
        )
        SELECT n.candidate FROM neighbors n JOIN table_annotations a
          ON UPPER(a.table_name)=n.candidate AND a.datasource_id=CAST(:ds AS uuid)
            AND a.tenant_id=:tid AND a.schema_name=:schema AND a.is_stale=false
        WHERE n.neighbor=ANY(:selected) AND NOT(n.candidate=ANY(:selected))
          AND (:unrestricted OR n.candidate=ANY(:allowed))
        GROUP BY n.candidate HAVING COUNT(DISTINCT n.neighbor)>=2
        ORDER BY COUNT(DISTINCT n.neighbor) DESC, n.candidate LIMIT 2
    """), {"ds": datasource_id, "tid": tenant_id, "schema": schema_name,
             "selected": [t.upper() for t in selected], "unrestricted": allowed is None,
             "allowed": [t.upper() for t in allowed] if allowed is not None else []})).scalars().all()
    already = {t.upper() for t in selected}
    permitted = {t.upper() for t in allowed} if allowed is not None else None
    return [t for t in rows if t.upper() not in already and (permitted is None or t.upper() in permitted)
            ][:max(0, MAX_TABLES_IN_CONTEXT + 2 - len(selected))]


async def table_selector_node(
    state: NLQueryState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """
    LangGraph node — returns selected_tables: list[str].

    Uses the shared request-scoped service with centrally configured embedding
    provenance and reusable vectors. New stages are independently guarded.

    Also (ORBHRM accuracy plan):
      * A4 / Phase D — returns additive `retrieval_trace` channel/view ranks,
        column-parent support, graph/protection evidence and final ranks.
        `_hybrid_trace()` remains a compatibility fallback for older providers
        that return no ranked diagnostics.
      * B1/B2 — VALUE GROUNDING, via `_with_value_grounding`: retrieves code
        domains for the question (reusing the question vector
        select_relevant_tables() already computed — never embedding twice),
        matches glossary terms that carry a structured code binding, and
        appends any lookup table those need that is not already selected.
        Nothing is evicted. For a datasource with no declared lookup sources
        and no bound glossary terms this is a no-op and `selected_tables` is
        exactly what it was before.

    This node runs strictly AFTER intent classification, which is why value
    grounding lives here rather than anywhere the classifier can observe.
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

    # One request-scoped service supplies ranking to every public entrypoint.
    # The tuple-returning table selector remains its unchanged channel provider.
    #
    # It also owns what this node used to do inline: retrieve WIDER than the
    # prompt can hold when the LLM re-ranker is on (SEMANTIC_DEPTH, so a table
    # ranked below the cut — H17's PYEMPMAS, P07's applicant — can be rescued),
    # then let table_reranker reorder those candidates down to the twelve. It
    # adds permission/clearance-aware reranking, graph bridges and column
    # evidence on top, so the former inline select + rerank is not repeated.
    from app.core.clearance import Clearance
    from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions, retrieve_hierarchical

    options = config["configurable"].get("retrieval_options", state.get("retrieval_options"))
    result = await retrieve_hierarchical(
        datasource_id, schema_name, tenant_id, question, db,
        topic_question=retrieval_text, topic_source_question=retrieval_question, allowed_tables=allowed,
        clearance=Clearance.from_state(state), options=options,
        previous=state, retry=bool(state.get("retrieval_retry_count")),
        glossary_term_ids=state.get("glossary_term_ids") or [],
    )
    if not result.get("selected_tables"):
        if not result.get("error_message"):
            result["error_message"] = await _no_tables_message(db, ds_uuid, tenant_id, schema_name)
        # Always returned: keys merge into graph state, so omitting it would let
        # a previous attempt's hubs survive into a turn that selected nothing.
        result["join_context_tables"] = []
        return result
    if not result.get("retrieval_trace"):
        result["retrieval_trace"] = _hybrid_trace(result["selected_tables"])
    ranked_selection = list(result["selected_tables"])
    model_first = RetrievalOptions.resolve(result.get("retrieval_options")).model_first

    # JOIN-HUB COMPLETION. A referenced hub can fall outside the ranked twelve
    # while multiple selected facts depend on it (leave -> employee master).
    # Supplying its DDL avoids inventing a name lookup over a large transaction
    # table. This closes documented edges only; it never constructs or executes
    # a join. Bounded (at most two, permitted tables only, MAX + 2 overall) and
    # appended AFTER the ranked selection, so a ranked table is never evicted.
    #
    # Placed BEFORE value grounding and query rules on purpose: both of those
    # work from the FINAL selection, so a rule triggered by a hub table, or a
    # lookup a hub's code column needs, still applies.
    #
    # join_context_tables is ALWAYS returned (empty when nothing was added):
    # syntax_validator may swap an unused hub for a table the SQL needs, and a
    # stale list from an earlier attempt would point it at the wrong tables.
    # Compact graph retrieval already completes trusted paths between retained
    # endpoints. Reapplying a shared-neighbor heuristic would append unrelated
    # transaction tables and trigger their rule dependencies (13+ tables for
    # a two-table employee list in the live 2026-10-24 pilot).
    graph_completed = "selected_completion" in (result.get("graph_diagnostics") or {})
    bridges = [] if graph_completed or model_first else await _missing_join_hubs(
        result["selected_tables"], datasource_id, tenant_id, schema_name, allowed, db)
    result["join_context_tables"] = list(bridges)
    if bridges:
        selected = list(result["selected_tables"])
        trace = list(result.get("retrieval_trace") or [])
        for table in bridges:
            selected.append(table)
            trace.append({"table": table, "dense_rank": None, "final_rank": len(selected),
                          "similarity": None, "included": True, "reason": "join_context_append"})
        result.update(selected_tables=selected, retrieval_trace=trace)
        logger.info("Join-hub context added: %s", bridges)

    result = await _with_value_grounding(state, db, result, q_vec_str=result.get("q_vec_str"))
    # Datasource query rules: chosen from the FINAL selection (after value
    # grounding's appends), so a rule triggered by an appended lookup table
    # applies too. Rules add guidance text and — since 2026-10-18 — the
    # tables an APPLIED rule declares in required_tables (capped, permission-
    # filtered, appended after everything else): measured, a rule whose table
    # was not in the prompt was followed in 1 of 15 cases. Never rewrites SQL.
    result = await _with_query_rules(state, db, result)
    if model_first:
        result = await _complete_model_first_context(state, db, result)
    opts = result.get("retrieval_options") or {}
    if result.get("retrieval_plan") and opts.get("plan_mode") == "active" and (
            opts.get("plan_critic") or opts.get("sufficiency")):
        # Existing value grounding supplies code facts only after retrieval.
        # Resolve the plan against those authorized facts and the final lookup
        # appends; never let a generated plan manufacture a code binding.
        from app.modules.nl_query.retrieval_semantics import resolve_semantic_requirements
        from app.modules.nl_query.retrieval_errors import metadata_savepoint, RetrievalIndexUnavailable
        try:
            async with metadata_savepoint(db):
                result["grounded_semantic_contract"] = await resolve_semantic_requirements(
                    result["retrieval_plan"], question, datasource_id, schema_name, tenant_id, db,
                    allowed_tables=allowed, clearance=Clearance.from_state(state),
                    selected_tables=result["selected_tables"], resolved_terms=result.get("resolved_terms") or [])
        except RetrievalIndexUnavailable as exc:
            result.update(retrieval_status="index_unavailable", error_message=str(exc))
            result.setdefault("retrieval_diagnostics", []).append({"stage":"semantic_binding","error":"metadata_unavailable"})
        except Exception as exc:
            # The optional contract must not invent constraints on resolution
            # failure. Ordinary retrieval remains available with diagnostics.
            # Returned fields merge into agent state. Omission would retain a
            # prior retry's bindings even though this resolution failed.
            result["grounded_semantic_contract"] = {"bindings": [], "unresolved": []}
            result.setdefault("retrieval_diagnostics", []).append({"stage":"semantic_binding","error":type(exc).__name__})

    # effective_question is deliberately NOT written here. It belongs to
    # question_resolver: it is the one place that decides what a follow-up
    # carries over, and the SQL generator, semantic critic and code grounding
    # all treat it as the authoritative request. The assembled topic text
    # (retrieval_question) is a RANKING aid only — a concatenation of earlier
    # topic questions that may include restrictions the user has since
    # changed. Publishing it as effective_question would let ranking text
    # decide the request on every turn the resolver did not rebuild (legacy /
    # shadow intent modes, a resolver that stood down); those turns instead use
    # the raw message plus the relation-scoped conversation history, as before.

    # Intent diagnostics (scripts/inspect_intent_diagnostics.py reads this
    # event): what retrieval ranked on and what it selected, after every
    # append (join hubs, value grounding, rule-required tables).
    emit("retrieval_context", question=question, route=state.get("route"), relation=state.get("relation"),
         topic_question=retrieval_question, enrichment=enrichment, embedding_text=retrieval_text,
         ranked_candidates=ranked_selection, selected_tables=result["selected_tables"],
         reranker=result.get("reranker_diagnostics"), join_context_added=bridges,
         rule_required_added=result.get("rule_required_tables") or [],
         rules_omitted=result.get("query_rules_omitted") or [])
    logger.info("Table selection: %d table(s) via hierarchical retrieval for: %.80s",
                len(result["selected_tables"]), question)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# A4 — retrieval trace builders (pure; unit-tested)
# ─────────────────────────────────────────────────────────────────────────────

def _ranked_trace(ranked: list, selected: list[str]) -> list[dict[str, Any]]:
    """
    One entry per pgvector candidate, in rank order, recording whether it was
    selected and why not:
      top_k        — kept (inside the ceiling and not trimmed)
      adaptive_cut — inside the ceiling but trimmed by _adaptive_cut (currently
                     unreachable: the cut is disabled, see MIN_TABLES_IN_CONTEXT)
      below_k      — ranked past MAX_TABLES_IN_CONTEXT; never eligible

    Not called from table_selector_node any more — select_relevant_tables()
    does its own fusion internally now and doesn't surface a single ranked
    pgvector candidate list at this layer. Kept because test_data_quality_
    caveats.py tests its shape directly, and because it documents what a
    real A4 trace over the hybrid pipeline would need to reconstruct.
    """
    kept = set(selected)
    trace: list[dict[str, Any]] = []
    for i, r in enumerate(ranked):
        name = r["table_name"]
        sim = r["similarity"]
        if name in kept:
            reason = "top_k"
        elif i < MAX_TABLES_IN_CONTEXT:
            reason = "adaptive_cut"
        else:
            reason = "below_k"
        trace.append({
            "table": name,
            "dense_rank": i + 1,
            "similarity": round(float(sim), 4) if sim is not None else None,
            "included": name in kept,
            "reason": reason,
        })
    return trace


def _alpha_trace(tables: list[str]) -> list[dict[str, Any]]:
    """
    Trace for the no-embedding alphabetical fallback — there is no rank.
    Not called from table_selector_node any more (see _ranked_trace's
    docstring); kept for test_data_quality_caveats.py.
    """
    return [
        {"table": t, "dense_rank": None, "similarity": None,
         "included": True, "reason": "fallback_alpha"}
        for t in tables
    ]


def _hybrid_trace(tables: list[str]) -> list[dict[str, Any]]:
    """
    Best-effort trace for a selection made by the fused + reranked hybrid
    pipeline (select_relevant_tables + table_reranker.rerank_tables), which
    exposes no per-candidate rank or similarity at this layer. Same shape as
    _alpha_trace (dense_rank/similarity both None), distinct `reason` so a
    scorecard can tell "no embeddings existed" apart from "embeddings existed
    but the fused rank wasn't surfaced here".
    """
    return [
        {"table": t, "dense_rank": None, "similarity": None,
         "included": True, "reason": "hybrid_retrieval"}
        for t in tables
    ]


# ─────────────────────────────────────────────────────────────────────────────
# B1/B2 — value grounding hook
# ─────────────────────────────────────────────────────────────────────────────

def _without_grounding(result: dict[str, Any]) -> dict[str, Any]:
    """
    The result with every value-grounding key reset to empty.

    Returned keys merge into graph state, so OMITTING them keeps whatever an
    earlier pass wrote. This used to return `result` unchanged on the empty /
    failure path, so after a retrieval retry (retrieval_sufficiency ->
    table_selector) the FIRST pass's code-domain block and resolved terms
    could survive into a turn whose selection no longer warranted them — the
    same reason _with_query_rules always returns its keys. (2026-10-18.)
    """
    out = dict(result)
    out.update(code_domain_context="", code_domain_hits=[],
               resolved_terms_context="", resolved_terms=[],
               code_row_context="", code_row_hits=[])
    return out


async def _with_value_grounding(
    state: NLQueryState,
    db: AsyncSession,
    result: dict[str, Any],
    q_vec_str: str | None,
) -> dict[str, Any]:
    """
    Attach code-domain and resolved-business-term context to a table-selection
    result, appending any lookup table they need.

    WHICH QUESTION IS GROUNDED. question_resolver's effective_question when it
    rebuilt this turn, otherwise the user's own message — and deliberately
    NEVER _topic_aware_question()'s assembled topic text. Resolved business
    terms become HARD constraints (sql_generator's RESOLVED BUSINESS TERMS
    block; semantic_critic's deterministic check_resolved_codes), so grounding
    a concatenation of earlier topic questions could bind a code from an
    earlier turn ("sick leave") onto a later one ("and casual leave?").
    Deciding what carries over into a follow-up is question_resolver's job;
    this function only grounds the request it produced. Ranking may still use
    the assembled text: a wrongly retrieved table is recoverable, a wrongly
    forced code is not.

    `state` here is the state BEFORE this node returns, so effective_question
    is the resolver's value, never the one this node sets for later stages.

    Best-effort by construction: value grounding only ADDS information, so if
    it fails for any reason the turn proceeds with exactly the pre-grounding
    selection rather than failing a question that would otherwise have been
    answered. The failure is logged at WARNING so it cannot stay broken
    silently.
    """
    # Imported lazily: code_domains imports from nl_query, and a module-level
    # import here would create a cycle when the graph is compiled.
    from app.modules.code_domains.retrieval import ground_question

    try:
        grounding = await ground_question(
            question=state.get("effective_question") or state["question"],
            q_vec_str=q_vec_str,
            datasource_id=state["datasource_id"],
            schema_name=state["schema_name"],
            tenant_id=state["tenant_id"],
            allowed_tables=state.get("allowed_tables"),
            glossary_term_ids=state.get("glossary_term_ids") or [],
            selected_tables=list(result.get("selected_tables") or []),
            db=db,
        )
    except Exception as exc:  # noqa: BLE001 — additive feature, never fatal
        logger.warning("Value grounding failed (%s) — continuing without it.", exc)
        return _without_grounding(result)

    if grounding.is_empty():
        # The common case for every datasource without grounding metadata.
        return _without_grounding(result)

    selected = list(result.get("selected_tables") or [])
    trace = list(result.get("retrieval_trace") or [])
    # Tables pulled in ONLY by an annotated lookup row (0026) are traced
    # separately from domain/term appends, so retrieval-only runs can measure
    # the row channel on its own.
    domain_tables = {h["table"].upper() for h in grounding.code_domain_hits} | \
                    {t["table"].upper() for t in grounding.resolved_terms}
    for t in grounding.appended_tables:
        if t not in selected:
            # Appended AFTER the semantic top-k — a ranked table is never evicted.
            selected.append(t)
            reason = "code_domain_append" if t.upper() in domain_tables else "code_row_append"
            trace.append({"table": t, "dense_rank": None, "final_rank":len(selected), "similarity": None,
                          "included": True, "reason": reason})

    out = dict(result)
    out.update({
        "selected_tables":        selected,
        "retrieval_trace":        trace,
        # The annotated-row block (0026) is rendered DIRECTLY AFTER the domain
        # block inside code_domain_context, so every consumer of that field —
        # build_sql_prompt, the SQL preview, eval harnesses — carries it with
        # no new parameter. Both are "" when nothing matched, so a datasource
        # without lookup metadata keeps a byte-identical prompt.
        "code_domain_context":    grounding.code_domain_context + grounding.code_row_context,
        "code_domain_hits":       grounding.code_domain_hits,
        "code_row_context":       grounding.code_row_context,
        "code_row_hits":          grounding.code_row_hits,
        "resolved_terms_context": grounding.resolved_terms_context,
        "resolved_terms":         grounding.resolved_terms,
    })
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Datasource query rules hook
# ─────────────────────────────────────────────────────────────────────────────

async def _with_query_rules(
    state: NLQueryState,
    db: AsyncSession,
    result: dict[str, Any],
) -> dict[str, Any]:
    """
    Attach the applicable datasource query rules (app/modules/query_rules/)
    to a table-selection result as the pre-rendered `query_rules_context`
    block, plus `query_rules_applied` / `query_rules_dropped` for tracing —
    and APPEND the tables an applied rule's conditions need.

    Deterministic: every enabled 'always' rule, plus every 'tables' rule whose
    trigger tables intersect the question-supported `rule_trigger_tables`
    (reranker choices, exact pins and grounded lookups; case-insensitive),
    ordered by priority then title, whole rules only under
    settings.query_rules_max_chars. No similarity search, no model call.

    RULE-REQUIRED TABLES (2026-10-18). This used to add text only — "a rule
    never pulls a table into the context". Measured on six attendance
    questions: when a rule's table was listed in the prompt the model applied
    the rule's clause every time; when it was NOT listed, in 1 of 15 cases.
    The holiday and movement tables the rules name with full conditions were
    never selected by retrieval and never used in 6 of 6 runs, because the
    manifest ("ONLY use these") and rules 2/3 forbid unlisted tables. A rule
    can now declare `required_tables`; when the rule APPLIES they are appended
    after the existing selection (the same append pattern value grounding
    uses), so the model may use them and the validators know their columns.

    Not the withdrawn companion-tables feature, and the difference is why it
    is safe: it is tied to a curated definition the data team wrote, applies
    only when that rule applies, is visible in the rule itself, is capped
    (settings.query_rules_max_required_tables, 0 = off) and only adds tables
    the caller may read (state["allowed_tables"], None = unrestricted).
    Rules dropped over the character budget contribute nothing. After the
    append, filler and dependency tables do not activate further rules. The
    broader fused fallback is retained when no model selection is available.

    Fails OPEN: the read runs in one savepoint (so a failure cannot poison the
    request transaction), and any error — including a database that has not
    run migration 0024/0025 yet — logs a warning and yields no rules and no
    appended tables. The keys are ALWAYS returned, so a retrieval retry that
    selects different tables can never keep a previous attempt's rules.
    """
    out = dict(result)
    out.update(query_rules_context="", query_rules_applied=[], query_rules_dropped=[],
               rule_required_tables=[], query_rules_omitted=[])
    if db is None:
        out.setdefault("rule_trigger_tables", list(out.get("selected_tables") or []))
        return out  # pure callers (tests) without a session
    # Lazy imports: query_rules imports nothing from the agent, but keeping the
    # graph's import surface unchanged avoids any future cycle.
    from app.modules.nl_query.retrieval_errors import metadata_savepoint
    from app.modules.query_rules.service import compose_rules_for_selection, load_enabled_rules
    try:
        async with metadata_savepoint(db):
            rules = await load_enabled_rules(state["datasource_id"], state["tenant_id"],
                                             state["schema_name"], db)
    except Exception as exc:  # noqa: BLE001 — additive feature, never fatal
        logger.warning("Query rules could not be loaded (%s) — continuing without them.", exc)
        out.setdefault("rule_trigger_tables", list(out.get("selected_tables") or []))
        return out
    if not rules:
        out.setdefault("rule_trigger_tables", list(out.get("selected_tables") or []))
        return out  # the common case: a datasource with no rules

    selected = list(out.get("selected_tables") or [])
    reranker = out.get("reranker_diagnostics") or {}
    selected_rule_ids = reranker.get("selected_rule_ids")
    if selected_rule_ids is not None and not set(selected_rule_ids) <= {str(r["id"]) for r in rules}:
        selected_rule_ids = None
    if "rule_trigger_tables" in out:
        triggers = list(out["rule_trigger_tables"])
    else:
        picked = {str(t).casefold() for t in (reranker.get("picked") or [])[:6]}
        picked.update(str(t).casefold() for t in out.get("exact_tables") or [])
        # On model/provider failure the fused fallback is still all we know;
        # retain its rules rather than guessing that no rule is relevant.
        triggers = ([t for t in selected if t.casefold() in picked]
                    if reranker.get("used") and picked and selected_rule_ids is not None else list(selected))
    triggers = list(dict.fromkeys(triggers + [
        r["table"] for r in out.get("retrieval_trace") or []
        if r.get("reason") in ("code_domain_append", "code_row_append")]))
    out["rule_trigger_tables"] = triggers
    # OBSERVABILITY ONLY (2026-10-29): with a valid model selection, a scoped
    # rule triggered by question evidence but not chosen is suppressed. Record
    # it so evaluations can measure that gap; this never changes the rules.
    out["query_rules_omitted"] = _omitted_question_rules(rules, selected_rule_ids, triggers, out)
    if out["query_rules_omitted"]:
        logger.info("Rule selection omitted %d rule(s) triggered by question tables: %s",
                    len(out["query_rules_omitted"]),
                    [(r["title"], r["matched_tables"]) for r in out["query_rules_omitted"]])
    built = compose_rules_for_selection(
        rules, selected, state.get("allowed_tables"),
        settings.query_rules_max_chars, settings.query_rules_max_required_tables,
        trigger_tables=triggers,
        selected_rule_ids=selected_rule_ids,
    )
    appended = built["rule_required_tables"]
    if appended:
        # Same shape as value grounding's appends: AFTER the semantic top-k,
        # never evicting, each traced with its real final rank.
        trace = list(out.get("retrieval_trace") or [])
        for offset, table in enumerate(appended, start=1):
            trace.append({"table": table, "dense_rank": None, "final_rank": len(selected) + offset,
                          "similarity": None, "included": True, "reason": "rule_required_append"})
        out.update(selected_tables=built["selected_tables"], retrieval_trace=trace)
        logger.info("Rule-required tables added: %s (by rule: %s)", appended,
                    ", ".join(f"'{title}'" for title in built["by_rule"]))
    if built["skipped_permission"] or built["skipped_cap"]:
        logger.warning("Rule-required tables NOT added — no read permission: %s; over the cap of %d: %s",
                       built["skipped_permission"], settings.query_rules_max_required_tables,
                       built["skipped_cap"])
    if built["added_in_second_pass"]:
        logger.info("Query rules newly applying on the extended selection: %s",
                    built["added_in_second_pass"])
    if built["dropped"]:
        logger.warning("Query rules over the %d-char budget were dropped: %s",
                       settings.query_rules_max_chars, [r["title"] for r in built["dropped"]])
    if built["applied"]:
        logger.info("Applied %d query rule(s): %s", len(built["applied"]),
                    [r["title"] for r in built["applied"]])
    out.update(query_rules_context=built["block"], query_rules_applied=built["applied"],
               query_rules_dropped=built["dropped"], rule_required_tables=appended)
    return out


def _omitted_question_rules(rules: list[dict[str, Any]], selected_rule_ids: list[str] | None,
                            triggers: list[str], result: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Scoped rules a VALID model selection left out although a question-evidence
    table triggers them. Pure; reports only, never applies a rule.

    Question evidence is `triggers` (rule_trigger_tables): retained model
    picks, exact identifier pins and grounded lookup appends. RRF filler,
    join bridges and rule-required tables are deliberately NOT evidence — their
    suppression is the intended behaviour (filler once activated every rule,
    e.g. all fifteen for a cutoff-only question), so they are not reported.

    Each entry: {id, title, matched_tables, via, offered}. `via` labels each
    matched table's origin; `offered` says whether the rule was in the
    reranker's catalogue (None when that is unknown, e.g. an older trace).
    No selection (None) means the table-trigger fallback ran: nothing omitted.
    """
    if selected_rule_ids is None:
        return []
    reranker = result.get("reranker_diagnostics") or {}
    chosen = {str(i) for i in selected_rule_ids}
    offered = reranker.get("offered_rule_ids")
    offered = None if offered is None else {str(i) for i in offered}
    # Origin labels for the evidence tables, most specific first.
    picked = {str(t).casefold() for t in (reranker.get("picked") or [])[:6]}
    exact = {str(t).casefold() for t in result.get("exact_tables") or []}
    evidence = {str(t).casefold(): t for t in triggers}
    omitted = []
    for rule in rules:
        if rule.get("scope") != "tables" or str(rule["id"]) in chosen:
            continue  # always-on rules are never omitted; chosen ones applied
        matched = [evidence[t.casefold()] for t in rule.get("trigger_tables") or []
                   if t.casefold() in evidence]
        if not matched:
            continue  # triggered only by filler / dependencies: intended
        via = {t: ("model_pick" if t.casefold() in picked else
                   "exact" if t.casefold() in exact else "lookup") for t in matched}
        omitted.append({"id": str(rule["id"]), "title": rule.get("title"), "matched_tables": matched,
                        "via": via, "offered": None if offered is None else str(rule["id"]) in offered})
    return omitted


async def _complete_model_first_context(state: NLQueryState, db: AsyncSession,
                                        result: dict[str, Any]) -> dict[str, Any]:
    """Close required paths, then fill the soft table budget from RRF.

    Rules and code lookups have already been applied to the model's choices.
    RRF filler can activate another rule, so refresh grounding/rules and close
    paths once more after filling. Mandatory additions may exceed the soft
    budget; no required table is evicted merely to meet fourteen.
    """
    from app.core.clearance import Clearance
    from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions
    from app.modules.nl_query.trusted_graph import expand_candidates

    opts = RetrievalOptions.resolve(result.get("retrieval_options"))
    out = dict(result)
    trace = list(out.get("retrieval_trace") or [])
    protected = list(out.get("protected_tables") or [])
    rule_required = list(out.get("rule_required_tables") or [])
    completion = []

    def mark(table: str, reason: str) -> None:
        row = next((r for r in trace if r.get("table", "").casefold() == table.casefold()), None)
        if row is None:
            row = {"table": table, "dense_rank": None}
            trace.append(row)
        row["reason"] = reason

    async def connect(phase: str, seeds: list[str]) -> None:
        if not opts.graph_first or not seeds:
            return
        if len(seeds) > 32:
            completion.append({"phase": phase, "reason": "too_many_required_seeds",
                               "seed_count": len(seeds)})
            return
        # Four additional bridge slots are available above the soft budget.
        # The trusted graph still enforces authorization and validates joins.
        graph = await expand_candidates(
            state["datasource_id"], state["schema_name"], state["tenant_id"], db,
            semantic_candidates=seeds, protected_tables=seeds,
            allowed_tables=state.get("allowed_tables"), clearance=Clearance.from_state(state),
            max_hops=3 if state.get("retrieval_retry_count") else 2,
            top_k=max(settings.retrieval_table_top_k, len(seeds) + 4), max_extra=4,
        )
        selected = list(out.get("selected_tables") or [])
        additions = [t for t in graph["protected_tables"] if t not in selected]
        for table in additions:
            mark(table, "trusted_bridge_component")
        out["selected_tables"] = selected + additions
        # A later completion pass must not discard the paths established in
        # the first pass; sufficiency and SQL context consume their union.
        paths = list(out.get("trusted_join_paths") or [])
        paths.extend(path for path in graph["join_paths"] if path not in paths)
        out["trusted_join_paths"] = paths
        protected.extend(additions)
        completion.append({"phase": phase, "added": additions,
                           "diagnostics": graph["diagnostics"]})

    await connect("model_and_required", list(out.get("selected_tables") or []))
    selected = list(out.get("selected_tables") or [])
    required_before_fill = list(selected)
    filler = []
    for table in out.get("retrieval_rrf_candidates") or []:
        if len(selected) >= settings.retrieval_table_top_k:
            break
        if table not in selected:
            selected.append(table)
            filler.append(table)
            mark(table, "rrf_fill")
    out["selected_tables"] = selected
    out["retrieval_trace"] = trace
    if filler:
        # Filler tables may introduce a newly applicable rule or lookup.
        # Recompose those blocks against the real final manifest, then close
        # paths among the enlarged selection before building SQL context.
        out = await _with_value_grounding(state, db, out, q_vec_str=out.get("q_vec_str"))
        out = await _with_query_rules(state, db, out)
        trace = list(out.get("retrieval_trace") or [])
        rule_required = list(dict.fromkeys(rule_required + list(out.get("rule_required_tables") or [])))
        # Filler is context padding, not evidence that its joins are needed.
        # Connect only newly verified rule/lookup dependencies to the model's
        # original choices; otherwise the filler can create a speculative hub.
        new_required = [t for t in out["selected_tables"] if t not in selected]
        if new_required:
            await connect("after_rrf_required", list(dict.fromkeys(required_before_fill + new_required)))
    out["rule_required_tables"] = rule_required
    out["protected_tables"] = list(dict.fromkeys(protected + rule_required + [
        row["table"] for row in trace if row.get("reason") in ("code_domain_append", "code_row_append")
    ]))
    final_rank = {table.casefold(): rank for rank, table in enumerate(out["selected_tables"], 1)}
    protected_names = {table.casefold() for table in out["protected_tables"]}
    for row in trace:
        rank = final_rank.get(row.get("table", "").casefold())
        row.update(final_rank=rank, included=rank is not None,
                   protected=row.get("table", "").casefold() in protected_names)
    out["retrieval_trace"] = trace
    # Sufficiency reads admitted_components at the top level. Expose only
    # components admitted for selected endpoints, not speculative candidates
    # from the earlier graph proposal pass.
    admitted = [component for phase in completion
                for component in phase.get("diagnostics", {}).get("admitted_components", [])]
    out["graph_diagnostics"] = {"candidate_expansion": result.get("graph_diagnostics") or {},
                                "selected_completion": completion, "rrf_fill": filler,
                                "admitted_components": admitted}
    return out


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
