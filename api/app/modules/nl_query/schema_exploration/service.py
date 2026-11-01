"""
schema_exploration/service.py
──────────────────────────────
The only entry point of the package: `explore()` runs steps 2-7 of the
`@schema-exploration` pipeline and returns the validated response.

    [2] access scope      — resolved once (access.py), reused by every step
    [3] hybrid retrieval  — tables + column votes, access-filtered in SQL,
                            exact table mentions pinned first; a follow-up
                            turn is searched together with its earlier question
    [4] graph expansion   — trusted relationships (trusted_graph), bounded BFS,
                            shortest join paths
    [5] LLM reasoning     — M9 client, JSON, one repair retry, ≤1 expansion
    [6] grounding         — validator.py; stored PII flags win
    [7] response          — SchemaExplorationResponse + a markdown summary
        audit             — existing activity trail (query_executed, source=schema_exploration)

What this file must never do is also what the package docstring says: no
SQL against the target datasource, no connection, no sampling. Every
`db.execute` here and in the sibling modules runs on the METADATA session
the graph hands in.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_factory import get_embed_fingerprint
from app.modules.nl_query.intent.classifier import requests_data_values
from app.modules.nl_query.schema_exploration import context_builder, graph, retrieval, selection, validator
from app.modules.nl_query.schema_exploration.access import AccessScope
from app.modules.nl_query.schema_exploration.config import SchemaExplorationConfig
from app.modules.nl_query.schema_exploration.reasoner import ReasonResult, reason
from app.modules.nl_query.schema_exploration.schemas import LLMOutput, SchemaExplorationResponse

logger = logging.getLogger(__name__)

LIVE_DATA_NOTE = (
    "Live data retrieval is disabled in schema-exploration mode — only the schema part of "
    "the question was answered. To run a query, ask for the data itself as a plain question, "
    "without @schema-exploration."
)

# What a question is about when its OBJECT is the schema rather than the data.
_SCHEMA_OBJECT = (
    r"(?:tables?|columns?|fields?|relationships?|relations?|joins?|join\s+paths?|keys?|"
    r"schemas?|data\s+dictionary|entit(?:y|ies)|erd)"
)
_SCHEMA_QUESTION_RE = re.compile(
    # "list the columns of X", "show me the primary keys", "give me the relationship ..."
    r"^(?:please\s+|now\s+|ok(?:ay)?,?\s+)*(?:show|list|give|display|fetch|pull|bring|get)\s+"
    r"(?:(?:me|us|all|the|a|an|any|every|of|list)\s+)*(?:\w+\s+){0,2}?" + _SCHEMA_OBJECT + r"\b"
    # "how many columns does X have"
    r"|\b(?:how\s+many|number\s+of|count\s+of)\s+(?:\w+\s+){0,2}?" + _SCHEMA_OBJECT + r"\b"
    # "which table holds the total salary", "what columns store the highest grade"
    r"|^(?:which|what)\s+(?:\w+\s+){0,2}?" + _SCHEMA_OBJECT + r"\b"
    # "where is the average score stored": asks for a location, never a value
    r"|^where\b",
    re.IGNORECASE,
)


def asks_for_live_data(question: str) -> bool:
    """
    True when the question wants actual VALUES, so the answer must say none
    were fetched. requests_data_values() was written for the SQL classifier,
    where "list ..." is a reliable sign of a data request. In this mode the same
    wording usually asks about the schema ("list the columns of PYEMPMAS"), and
    telling that user to go and run a query sends them to the wrong pipeline.
    """
    return requests_data_values(question) and not _SCHEMA_QUESTION_RE.search(question or "")

DENIED_SUMMARY = "You don't have permission to explore this data source. Contact your administrator to request access."
EMPTY_QUESTION_SUMMARY = (
    "Schema-exploration mode is on. Ask a question about the schema — for example "
    "\"where is branch information stored?\" or \"how do accounts relate to customers?\" — "
    "and I'll answer from the data dictionary without querying any data."
)
# Below this there is no point starting another model call in the shared budget.
_MIN_MODEL_CALL_SECONDS = 2.0
FIRST_PASS_CAVEAT = (
    "The model asked to read more tables but could not finish in time, so this answer "
    "is based on the tables it read first."
)
NO_METADATA_SUMMARY = (
    "No accessible tables in this schema have data-dictionary entries yet, so there is nothing "
    "to explore. Add table and column descriptions in the Data Dictionary (or run a reconcile) first."
)


def _empty(question: str, summary: str, *, live_data_note: Optional[str] = None, candidates: list[str] = ()) -> SchemaExplorationResponse:
    return SchemaExplorationResponse(
        question=question, summary=summary, confidence="low",
        live_data_note=live_data_note, candidate_tables=list(candidates),
    )


def to_markdown(resp: SchemaExplorationResponse) -> str:
    """
    The narrative for `chat_messages.content` — what a client without the
    structured renderer (REST, the external API, an old frontend build)
    shows. Plain markdown of the kind web/lib/utils/markdown.utils.tsx
    renders: paragraphs, **bold**, bullets.
    """
    lines = [resp.summary.strip()]
    if resp.tables:
        lines.append("")
        for t in resp.tables:
            cols = ", ".join(
                c.column_name + (" (PII)" if c.is_pii else "") for c in t.columns[:8]
            )
            more = f" …+{len(t.columns) - 8}" if len(t.columns) > 8 else ""
            tag = "primary" if t.relevance == "primary" else "supporting"
            lines.append(f"• **{t.table_name}** ({tag}) — {t.purpose or 'relevant table'}" + (f": {cols}{more}" if cols else "")
                         + (f" ⚠ {t.data_quality}" if t.data_quality else ""))
    if resp.join_paths:
        lines.append("")
        lines.append("**Join paths**")
        for p in resp.join_paths[:6]:
            lines.append("• " + " → ".join(p.path) + (f" — {p.description}" if p.description else ""))
    if resp.candidate_tables:
        lines.append("")
        lines.append("Closest accessible tables: " + ", ".join(resp.candidate_tables))
    if resp.live_data_note:
        lines.append("")
        lines.append(f"_{resp.live_data_note}_")
    lines.append("")
    lines.append("_Schema only — no data was queried._")
    return "\n".join(lines)


def _merge_candidates(ranked: list[str], reached: list[str]) -> list[str]:
    """`ranked` in order, then the graph-reached tables it lacks (case-insensitively)."""
    have = {t.upper() for t in ranked}
    return list(dict.fromkeys([*ranked, *[t for t in reached if t.upper() not in have]]))


async def _audit(
    *,
    tenant_id: str, user_id: str, user_name: Optional[str], ip_address: Optional[str],
    datasource_id: str, schema_name: str, question: str, resp: SchemaExplorationResponse, elapsed: float,
    outcome: Optional[str] = None,
) -> None:
    """Existing M7 activity trail; best-effort by construction (log_activity swallows failures)."""
    from app.modules.notifications.activity_service import log_activity

    await log_activity(
        tenant_id=tenant_id,
        user_id=user_id,
        user_name=user_name,
        ip_address=ip_address,
        action="query_executed",
        resource_type="datasource",
        resource_id=datasource_id,
        details={
            "source":          "schema_exploration",
            "schema_name":     schema_name,
            "question":        question[:500],
            "tables":          [t.table_name for t in resp.tables],
            "confidence":      resp.confidence,
            "elapsed_seconds": round(elapsed, 1),
            **({"outcome": outcome} if outcome else {}),
        },
    )


def activity_details(payload: Optional[dict[str, Any]]) -> dict[str, Any]:
    """
    What REST and the external API add to their own activity row for a schema
    turn. Those entry points write that row themselves (with the key name or
    client address this service does not have), so they run explore() with
    audit=False, and this keeps the same facts on their single row.
    """
    if not payload:
        return {}
    stats = payload.get("stats") or {}
    return {
        "mode":       "schema_exploration",
        "tables":     [t.get("table_name") for t in payload.get("tables") or []],
        "confidence": payload.get("confidence"),
        **({"outcome": "denied"} if stats.get("denied") else {}),
    }


async def _index_caveat(
    *, datasource_id: str, schema_name: str, tenant_id: str, known: list[str], db: AsyncSession,
) -> Optional[str]:
    """
    Keep the retrieval index honest, exactly as the SQL pipeline's context_loader
    does, and say so when it is incomplete: the vector and index channels then
    return little, which otherwise reads as a confident answer from the rest.
    Metadata and the embedding model only, never the target database.
    """
    from app.modules.nl_query.context_builder import ensure_index_fresh

    state = await ensure_index_fresh(datasource_id, schema_name, tenant_id, db)
    if state.get("status") in ("check-failed", "index-failed"):
        return "The search index could not be checked, so some tables may only be matched by name."
    # Counted within the caller's grants: this must not reveal how many other tables exist.
    granted = {t.upper() for t in known}
    missing = [t for t in state.get("missing") or () if t.upper() in granted]
    if state.get("status") == "partial" and missing:
        return f"{len(missing)} documented table(s) are not in the search index yet, so they can only be matched by name."
    return None


async def explore(
    *,
    question: str,
    datasource_id: str,
    schema_name: str,
    tenant_id: str,
    user_id: str,
    scope: AccessScope,
    db: AsyncSession,
    cfg: Optional[SchemaExplorationConfig] = None,
    user_name: Optional[str] = None,
    ip_address: Optional[str] = None,
    get_chat_fn: Optional[Callable[..., Awaitable[Any]]] = None,
    embeddings_factory: Optional[Callable[..., Awaitable[Any]]] = None,
    audit: bool = True,
    previous_question: Optional[str] = None,
) -> SchemaExplorationResponse:
    """
    Answer a schema question from metadata, within `scope`.

    `previous_question` is the question of the conversation's previous
    `@schema-exploration` turn, if that was the last assistant turn (the
    graph node finds it). It is used only when the current question reads as
    a follow-up (retrieval.followup_context) — then retrieval searches both,
    and the model sees it as context.

    get_chat_fn / embeddings_factory are injection points for tests (a fake
    model, a fake embedder); production callers leave them None.
    """
    cfg = cfg or SchemaExplorationConfig.from_settings()
    started = time.monotonic()
    question = (question or "").strip()
    live_note = LIVE_DATA_NOTE if asks_for_live_data(question) else None

    async def record(resp: SchemaExplorationResponse, outcome: Optional[str] = None) -> None:
        if audit:
            await _audit(tenant_id=tenant_id, user_id=user_id, user_name=user_name, ip_address=ip_address,
                         datasource_id=datasource_id, schema_name=schema_name, question=question,
                         resp=resp, elapsed=time.monotonic() - started, outcome=outcome)

    # ── [2] access ──────────────────────────────────────────────────────────
    # A refusal is audited like any answer: the chat layer skips its generic row
    # for every schema turn, so otherwise a probe of a datasource would leave no
    # trace in the Activity Log.
    if not scope.datasource_allowed:
        logger.info("Schema exploration refused: datasource %s not granted to user %s.", datasource_id, user_id)
        resp = _empty(question, DENIED_SUMMARY)
        resp.stats["denied"] = 1
        await record(resp, "denied")
        return resp
    if not question:
        resp = _empty(question, EMPTY_QUESTION_SUMMARY)
        await record(resp, "empty_question")
        return resp

    known = await context_builder.list_known_tables(
        datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id, scope=scope, db=db,
    )
    if not known:
        resp = _empty(question, NO_METADATA_SUMMARY, live_data_note=live_note)
        await record(resp)
        return resp

    # ── [3] retrieval ───────────────────────────────────────────────────────
    context_question = retrieval.followup_context(question, previous_question)
    extra_caveats: list[str] = []
    r_kwargs: dict[str, Any] = {}
    if embeddings_factory is not None:
        r_kwargs["embeddings_factory"] = embeddings_factory
    else:
        # The real embedder: compare its vector only with vectors of the same
        # model. (An injected test embedder has no fingerprint to compare.)
        r_kwargs["embed_fingerprint_fn"] = get_embed_fingerprint
        # And the real index: an injected embedder means there is none to check.
        index_caveat = await _index_caveat(
            datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id, known=known, db=db,
        )
        if index_caveat:
            extra_caveats.append(index_caveat)
    retrieved = await retrieval.retrieve(
        question, datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id,
        scope=scope, cfg=cfg, db=db, known_tables=known, context_question=context_question, **r_kwargs,
    )

    # ── [4] graph ───────────────────────────────────────────────────────────
    edges = await graph.load_edges(
        datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id,
        scope=scope, known_tables=known, db=db,
    )
    # Seeds: the top fused tables, always including every table the question
    # named, so a join path between two named tables is never missed because
    # one of them ranked below the seed cut.
    seeds = list(dict.fromkeys([*retrieved.exact_tables, *retrieved.tables[: cfg.seed_tables]]))
    expansion = graph.expand(seeds, edges, max_depth=cfg.graph_max_depth, max_nodes=cfg.graph_max_nodes)

    # Candidate order: fused ranking first, then expansion tables by hop distance.
    ordered = _merge_candidates(retrieved.tables, expansion.tables)
    retrieval_ms = int((time.monotonic() - started) * 1000)

    # ── [3b] table selection (the SQL pipeline's re-ranker) ─────────────────
    # A model reads the candidates' annotation cards (business description,
    # synonyms, grain, role, domains, joins) and names the tables the question
    # needs; they move to the front so they are rendered in full. On a
    # multi-topic question this is what stops one topic from taking every
    # full block (see selection.py). Off or failing: the order is unchanged.
    selected = await selection.select_tables(
        "\n".join(q for q in (context_question, question) if q), ordered,
        protected=retrieved.exact_tables, datasource_id=datasource_id, schema_name=schema_name,
        tenant_id=tenant_id, scope=scope, cfg=cfg, db=db,
    )
    ordered = selected.ordered
    if selected.picked:
        # Join paths are computed between the seeds, so the tables the model
        # judged necessary replace the fused head as seeds — otherwise a
        # needed table ranked below the seed cut would get no path to the
        # others. The seed count stays near seed_tables,
        # so the walk's node cap is not reached any sooner.
        seeds = list(dict.fromkeys([*retrieved.exact_tables, *selected.picked]))
        seeds += [t for t in retrieved.tables if t not in seeds][: max(0, cfg.seed_tables - len(seeds))]
        expansion = graph.expand(seeds, edges, max_depth=cfg.graph_max_depth, max_nodes=cfg.graph_max_nodes)
        ordered = _merge_candidates(ordered, expansion.tables)
    paths = graph.shortest_paths(seeds, expansion.edges, max_hops=cfg.graph_max_depth * 2)
    selection_ms = int((time.monotonic() - started) * 1000) - retrieval_ms

    # ── context (for [5]) ───────────────────────────────────────────────────
    catalog = await context_builder.load_catalog(
        ordered, datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id, scope=scope, db=db,
    )
    # Names reached by the graph are canonicalised to the catalog's casing.
    ordered = [catalog.get(t).name for t in ordered if catalog.get(t)]   # type: ignore[union-attr]
    rendered = context_builder.render_context(
        catalog, ordered, expansion.edges,
        column_hits=retrieved.column_hits,
        budget_tokens=cfg.context_token_budget,
        max_columns=cfg.max_columns_per_table,
    )
    logger.info(
        "Schema exploration: retrieval+graph %d ms, selection %d ms (%s), %d candidates, %d shown "
        "(%d compact, ~%d tokens), %d edges, %d paths%s.",
        retrieval_ms, selection_ms, selected.diagnostics.get("reason") or "-", len(ordered),
        len(rendered.shown_tables), len(rendered.compact_tables),
        rendered.approx_tokens, len(expansion.edges), len(paths),
        ", follow-up" if context_question else "",
    )

    if not rendered.shown_tables:
        resp = _empty(question, validator.NO_MATCH_SUMMARY, live_data_note=live_note, candidates=known[:10])
        await record(resp)
        return resp

    # ── [5] reasoning (+ at most one expansion round) ──────────────────────
    reason_kwargs: dict[str, Any] = {}
    if get_chat_fn is not None:
        reason_kwargs["get_chat_fn"] = get_chat_fn

    def with_paths(context_text: str) -> str:
        # The graph's shortest join paths ride along so the model can say what
        # each one returns; the join conditions are attached by the validator.
        block = context_builder.render_suggested_paths(paths, expansion.edges, catalog)
        return context_text + ("\n" + block if block else "")

    # One budget for the whole step, so the expansion round cannot double the wait.
    deadline = time.monotonic() + float(cfg.llm_timeout_seconds)
    result: ReasonResult = await reason(
        question=question, schema_name=schema_name, context_text=with_paths(rendered.text),
        table_count=len(rendered.shown_tables), tenant_id=tenant_id, db=db, cfg=cfg,
        previous_question=context_question, **reason_kwargs,
    )
    if result.output is not None and result.output.request_expansion:
        wanted = [
            t for t in result.output.request_expansion
            if t and scope.table_allowed(t) and t.upper() in {k.upper() for k in known}
            and t.upper() not in {s.upper() for s in rendered.shown_tables}
        ]
        remaining = deadline - time.monotonic()
        if wanted and remaining < _MIN_MODEL_CALL_SECONDS:
            extra_caveats.append(FIRST_PASS_CAVEAT)
        elif wanted:
            # Expand the graph from the requested tables too, re-load and
            # re-render, and ask once more — the final round. The requested
            # tables are forced into the context (must_show) and the original
            # candidates stay in the catalog, so a relationship the first
            # round showed is still groundable in the second.
            more = graph.expand(wanted, edges, max_depth=1, max_nodes=cfg.graph_max_nodes)
            ordered2 = list(dict.fromkeys([*rendered.shown_tables, *wanted, *more.tables, *ordered]))
            catalog = await context_builder.load_catalog(
                ordered2, datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id, scope=scope, db=db,
            )
            ordered2 = [catalog.get(t).name for t in ordered2 if catalog.get(t)]   # type: ignore[union-attr]
            all_edges = list({e.key: e for e in [*expansion.edges, *more.edges]}.values())
            rendered = context_builder.render_context(
                catalog, ordered2, all_edges,
                column_hits=retrieved.column_hits,
                budget_tokens=cfg.context_token_budget,
                max_columns=cfg.max_columns_per_table,
                must_show=wanted,
            )
            expansion.edges = all_edges
            paths = graph.shortest_paths([*seeds, *wanted], all_edges, max_hops=cfg.graph_max_depth * 2)
            expanded = await reason(
                question=question, schema_name=schema_name, context_text=with_paths(rendered.text),
                table_count=len(rendered.shown_tables), tenant_id=tenant_id, db=db, cfg=cfg,
                expansion_round=True, previous_question=context_question, budget_seconds=remaining,
                **reason_kwargs,
            )
            # A failed extra round must not cost the valid answer already in
            # hand. Its tables are still in the catalog (ordered2 kept them), so
            # it grounds as before; only the fallback would say the model was down.
            if expanded.output is not None:
                result = expanded
            else:
                logger.warning("Schema exploration: expansion round failed (%s) — keeping the first answer.",
                               expanded.status)
                extra_caveats.append(FIRST_PASS_CAVEAT)

    output: Optional[LLMOutput] = result.output
    if output is None:
        logger.warning("Schema exploration: model gave no usable answer (%s: %s) — deterministic fallback.",
                       result.status, result.error)
        output = validator.deterministic_output(
            catalog=catalog, ordered_tables=rendered.shown_tables,
            column_hits=retrieved.column_hits, edges=expansion.edges,
            exact_tables=retrieved.exact_tables,
            model_status=result.status,
        )
    if not retrieved.embedding_ok:
        extra_caveats.append("The embedding service was unavailable, so matching used column and table names only.")
    if expansion.truncated:
        extra_caveats.append("The relationship graph around these tables is large and was truncated.")

    # ── [6] grounding ───────────────────────────────────────────────────────
    resp = validator.ground(
        output,
        question=question,
        catalog=catalog,
        shown_tables=rendered.shown_tables,
        edges=expansion.edges,
        scope=scope,
        computed_paths=paths,
        candidate_tables=rendered.shown_tables,
        live_data_note=live_note,
        extra_caveats=extra_caveats,
        column_hits=retrieved.column_hits,
        known_tables=known,
    )
    resp.stats.update({
        # 1 when this answer had no model judgement in it, so a recurrence can be
        # counted from the stored turns without matching on summary wording.
        "model_fallback": int(result.output is None),
        "exact_tables": len(retrieved.exact_tables),
        "compact_tables": len(rendered.compact_tables),
        "followup": int(bool(context_question)),
    })

    # ── [7] audit ───────────────────────────────────────────────────────────
    await record(resp)
    return resp
