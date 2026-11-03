"""Request-scoped hierarchical retrieval experiments, separate from indexing.

The ordinary selector remains the table-channel implementation. This service
combines its *ranks*, M3 column evidence and trusted structural evidence without
coupling KG discovery to M3 or allowing generated query facets to create votes.
All options are internal: HTTP callers cannot choose grants, clearance or pins.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Literal

from sqlalchemy import text

from app.core.config import settings
from app.core.llm_factory import get_embed_fingerprint
from app.modules.nl_query import context_builder, table_reranker
from app.modules.nl_query.column_retrieval import exact_identifiers, retrieve_columns
from app.modules.nl_query.retrieval_errors import metadata_savepoint, RetrievalIndexUnavailable

VERSION = "hierarchical-v3-context-20261029"
SEMANTIC_DEPTH = 24
EXPANDED_DEPTH = 36


@dataclass(frozen=True)
class RetrievalOptions:
    """Immutable per-run options prevent concurrent evaluations changing globals."""
    fusion: bool = False
    graph_first: bool = False
    selective_context: bool = False
    plan_mode: Literal["off", "shadow", "active"] = "off"
    plan_critic: bool = False
    sufficiency: bool = False
    rerank: bool = True
    model_first: bool = False

    @classmethod
    def current(cls) -> "RetrievalOptions":
        return cls(settings.retrieval_hierarchical_fusion_enabled,
                   settings.retrieval_graph_first_enabled,
                   settings.retrieval_selective_context_enabled,
                   settings.retrieval_plan_mode,
                   settings.retrieval_plan_critic_enabled,
                   settings.retrieval_sufficiency_enabled,
                   settings.retrieval_llm_rerank_enabled,
                   settings.retrieval_model_first_enabled)

    @classmethod
    def resolve(cls, supplied=None) -> "RetrievalOptions":
        if supplied is None:
            return cls.current()
        if isinstance(supplied, cls):
            return supplied
        if not isinstance(supplied, dict) or set(supplied) - set(asdict(cls())):
            raise ValueError("Invalid internal retrieval options")
        merged = {**asdict(cls.current()), **supplied}
        if merged["plan_mode"] not in ("off", "shadow", "active"):
            raise ValueError("Invalid retrieval plan mode")
        if any(not isinstance(v, bool) for k, v in merged.items() if k != "plan_mode"):
            raise ValueError("Retrieval switches must be booleans")
        return cls(**merged)

    @property
    def ranking_experiment(self) -> bool:
        return (self.fusion or self.graph_first or self.plan_mode == "active" or
                self.sufficiency or self.model_first)

    def state(self) -> dict:
        return asdict(self)


def configuration_fingerprint(options=None) -> str:
    """Feature/mode switches must not reuse answers cached under another policy."""
    opts = RetrievalOptions.resolve(options)
    option_state = opts.state()
    if not opts.model_first:
        # Preserve the existing default cache identity. The opt-in policy
        # contributes its own switch and cannot reuse legacy answers.
        option_state.pop("model_first")
    payload = {"version": VERSION, **option_state,
               "hybrid": settings.retrieval_hybrid_enabled,
               "lexical_or": settings.retrieval_lexical_or_enabled,
               "table_identity": settings.retrieval_normalized_table_identity_enabled,
               "column_index": settings.m3_column_index_enabled,
               "legacy_pruning": settings.ddl_column_pruning_enabled,
               "table_top_k": settings.retrieval_table_top_k,
               "prompt_layout": settings.sql_prompt_layout,
               "requirements_mode": settings.query_requirements_mode,
               "requirements_planner": settings.query_requirements_planner_enabled,
               "definitions_budget": settings.query_definitions_max_chars,
               "result_judge": settings.result_judge_enabled,
               "result_judge_model": settings.result_judge_model_override,
               "result_judge_threshold": settings.result_judge_threshold,
               "result_judge_budget": settings.result_judge_max_retries,
               "result_judge_regeneration_mode": settings.result_judge_regeneration_mode,
               "review_evidence_policy": "review-evidence-v1/review-policy-v1",
               # 2026-10-18 — these change which tables / guidance blocks
               # reach the prompt, so an answer cached under another setting
               # must never be replayed.
               "rule_required_max": settings.query_rules_max_required_tables,
               "few_shot": settings.few_shot_enabled,
               "known_mistakes": settings.known_mistakes_enabled}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


async def effective_configuration_fingerprint(tenant_id, db, options=None) -> str:
    """Model changes invalidate answers even before the next indexing pass.

    Only an opaque digest leaves this function. Provider credentials never
    enter cache identity or diagnostics. Failure is handled by the caller by
    skipping cache reuse rather than assuming an unknown model is unchanged.
    """
    from app.modules.model_config import service as model_cfg_service
    async with metadata_savepoint(db):
        cfg = await model_cfg_service.get_effective_config(tenant_id=tenant_id, db=db)
        cloud_sql = cfg.provider_sql == "openrouter" and cfg.use_cloud
        sql_provider = "openrouter" if cloud_sql else "ollama"
        sql_model = cfg.openrouter_sql_model if cloud_sql else cfg.ollama_sql_model
        endpoint = (cfg.openrouter_endpoint or settings.openrouter_default_endpoint) if cloud_sql else cfg.ollama_base_url
        embed_endpoint = (cfg.openrouter_endpoint or settings.openrouter_default_endpoint) if (
            cfg.provider_embed == "openrouter" and cfg.use_cloud) else cfg.ollama_base_url
        payload = {"configuration": configuration_fingerprint(options),
                   "embedding": await get_embed_fingerprint(tenant_id=tenant_id, db=db),
                   "embedding_endpoint": hashlib.sha256(str(embed_endpoint or "").encode()).hexdigest(),
                   "sql": {"provider": sql_provider, "model": sql_model,
                           "endpoint": hashlib.sha256(str(endpoint or "").encode()).hexdigest()},
                   "tenant": tenant_id}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def any_generation_retry(state: dict) -> bool:
    """Every existing regeneration path receives full detail, not only syntax."""
    return any(state.get(k, 0) for k in ("retry_count", "exec_retry_count",
               "critic_retry_count", "empty_join_retry_count", "sparse_retry_count",
               "requirements_retry_count", "result_judge_retry_count")) or bool(
               state.get("empty_result_hint") or state.get("critic_feedback") or
               state.get("syntax_error") or state.get("execution_error"))


def generation_context_mode(state: dict) -> str | None:
    opts = RetrievalOptions.resolve(state.get("retrieval_options"))
    if not opts.selective_context:
        return None
    return "full" if any_generation_retry(state) else "selective"


def independent_views(question: str, topic_question: str | None = None) -> list[dict]:
    views = [{"origin": "raw", "text": question}]
    if topic_question and topic_question.strip() != question.strip():
        views.append({"origin": "topic", "text": topic_question})
    return views


def parent_evidence(hits: list[dict]) -> tuple[list[str], dict[str, list[dict]]]:
    """One parent vote regardless of table width; support does not add votes."""
    ordered = sorted(hits, key=lambda h: (h.get("fused_rank", 10**9),
                                         h["table_name"], h["column_name"]))
    support: dict[str, list[dict]] = {}
    for hit in ordered:
        support.setdefault(hit["table_name"], [])
        if len(support[hit["table_name"]]) < 3:
            support[hit["table_name"]].append(hit)
    return list(support), support


def channel_lists(trace: list[dict]) -> dict[str, list[str]]:
    channels = {}
    for name, field in (("document", "document_dense_rank"),
                        ("identity", "identity_dense_rank"), ("lexical", "lexical_rank")):
        channels[name] = [r["table"] for r in sorted(
            (r for r in trace if r.get(field)), key=lambda r: (r[field], r["table"]))]
    return channels


def supplemental_order(baseline: list[str], best_ranks: dict[str, int]) -> list[str]:
    """One supplemental channel, without displacing the baseline final window.

    Extra facets cannot multiply votes. The strongest baseline window keeps
    its order; one RRF channel orders the remaining candidates. The existing
    reranker may still promote a supplemental candidate after reviewing it.
    Baseline pool membership and all structural slots are preserved.
    """
    supplemental = sorted(best_ranks, key=lambda t: (best_ranks[t], t))
    admitted = list(dict.fromkeys(baseline + supplemental))[:EXPANDED_DEPTH]
    supplemental = [t for t in supplemental if t in admitted]
    fused = context_builder.rank_fusion({"baseline": baseline,
        "planner": supplemental}, top_k=len(admitted))
    return baseline[:12] + [t for t in fused if t in admitted and t not in baseline[:12]]


def exact_table_names(question: str, schema: str, known: set[str]) -> list[str]:
    """Case-insensitive boundary matching; another qualified schema is not a pin."""
    identifier = r'[A-Za-z_][A-Za-z0-9_$#]*'
    lookup = {t.casefold(): t for t in known}
    pins = set()
    dotted = rf'(?<![\w$#])"?({identifier})"?\."?({identifier})"?(?:\."?({identifier})"?)?(?![\w$#])'
    for first, second, third in re.findall(dotted, question):
        candidate = None
        if third:
            if first.casefold() == schema.casefold():
                candidate = second
        elif first.casefold() == schema.casefold():
            candidate = second
        elif first.casefold() in lookup:
            candidate = first
        if candidate and candidate.casefold() in lookup:
            pins.add(lookup[candidate.casefold()])
    bare = re.sub(dotted, ' ', question)
    for token in re.findall(rf'(?<![\w$#])({identifier})(?![\w$#])', bare):
        if token.casefold() in lookup:
            pins.add(lookup[token.casefold()])
    return sorted(pins)


async def current_tables(datasource_id, schema_name, tenant_id, db, allowed_tables=None):
    # Membership and grants are applied in SQL, before any candidate admission.
    params = {"ds": datasource_id, "schema": schema_name, "tenant": tenant_id}
    scope = ""
    if allowed_tables is not None:
        params["allowed"] = sorted(allowed_tables)
        scope = " WHERE table_name=ANY(:allowed)"
    rows = (await db.execute(text("""
        SELECT table_name FROM (
          SELECT table_name FROM table_annotations WHERE datasource_id=CAST(:ds AS uuid)
            AND tenant_id=:tenant AND schema_name=:schema AND NOT coalesce(is_stale,false)
          UNION
          SELECT c.table_name FROM column_annotations c WHERE c.datasource_id=CAST(:ds AS uuid)
            AND c.tenant_id=:tenant AND c.schema_name=:schema AND NOT coalesce(c.is_stale,false)
            AND NOT EXISTS (SELECT 1 FROM table_annotations t WHERE t.datasource_id=c.datasource_id
              AND t.tenant_id=c.tenant_id AND t.schema_name=c.schema_name AND t.table_name=c.table_name AND t.is_stale)
        ) permitted_schema
    """ + scope + " ORDER BY table_name"), params)).all()
    return {r[0] for r in rows}


async def retrieve_hierarchical(datasource_id, schema_name, tenant_id, question, db, *,
                               topic_question=None, topic_source_question=None, allowed_tables=None, clearance=None,
                               options=None, previous=None, retry=False, glossary_term_ids=None):
    opts = RetrievalOptions.resolve(options)
    kwargs = dict(topic_question=topic_question, topic_source_question=topic_source_question,
        allowed_tables=allowed_tables, clearance=clearance, options=opts, previous=previous,
        retry=retry, glossary_term_ids=glossary_term_ids)
    if not opts.ranking_experiment and not opts.selective_context and opts.plan_mode == "off":
        return await _retrieve_hierarchical(datasource_id, schema_name, tenant_id, question, db, **kwargs)
    try:
        # Optional planner/catalogue/support reads can catch exceptions inside
        # their services. The enclosing savepoint catches an aborted release as
        # well, guaranteeing the request cannot silently proceed with bad SQL.
        async with metadata_savepoint(db):
            return await _retrieve_hierarchical(datasource_id, schema_name, tenant_id, question, db, **kwargs)
    except RetrievalIndexUnavailable as exc:
        return {"selected_tables": [], "retrieval_trace": [], "retrieval_options": opts.state(),
                "retrieval_status": "index_unavailable", "error_message": str(exc),
                "retrieval_diagnostics": [{"stage": "metadata_index", "error": "unavailable"}]}


async def _check_index_availability(datasource_id, schema_name, tenant_id, db, opts,
                                    allowed_tables=None):
    """Check the permitted scope overall, never demand a vector for every parent.

    Unembedded current tables can still be promoted by independent column hits.
    Empty search results are valid; absent required scoped indexes are errors.
    """
    if db is None:
        return  # Pure injected orchestration tests do not own a metadata DB.
    params = {"ds": datasource_id, "tenant": tenant_id, "schema": schema_name}
    grant = ""
    if allowed_tables is not None:
        params["allowed"] = sorted(allowed_tables)
        grant = " AND e.table_name=ANY(:allowed)"
    table_count = (await db.execute(text("""
        SELECT count(*) FROM m3_table_embeddings e
        WHERE e.datasource_id=CAST(:ds AS uuid) AND e.tenant_id=:tenant AND e.schema_name=:schema
          AND NOT EXISTS (SELECT 1 FROM table_annotations t
              WHERE t.datasource_id=e.datasource_id AND t.tenant_id=e.tenant_id
                AND t.schema_name=e.schema_name AND t.table_name=e.table_name AND coalesce(t.is_stale,false))
          AND (EXISTS (SELECT 1 FROM table_annotations t WHERE t.datasource_id=e.datasource_id
              AND t.tenant_id=e.tenant_id AND t.schema_name=e.schema_name AND t.table_name=e.table_name
              AND NOT coalesce(t.is_stale,false)) OR EXISTS (SELECT 1 FROM column_annotations c
              WHERE c.datasource_id=e.datasource_id AND c.tenant_id=e.tenant_id
                AND c.schema_name=e.schema_name AND c.table_name=e.table_name AND NOT coalesce(c.is_stale,false)))
    """ + grant), params)).scalar() or 0
    if not table_count:
        raise RetrievalIndexUnavailable("The permitted table retrieval index is unavailable. Run an authorized index pass before using hierarchical retrieval.")
    if opts.fusion or opts.selective_context or opts.sufficiency:
        if not settings.m3_column_index_enabled:
            raise RetrievalIndexUnavailable("The M3 column index is disabled; hierarchical column retrieval is unavailable.")
        from app.modules.nl_query.column_retrieval import _SOURCE_SCOPE, _LIVE_JOIN
        column_count = (await db.execute(text(f"SELECT count(*) FROM m3_column_embeddings e {_LIVE_JOIN} "
            f"WHERE {_SOURCE_SCOPE}" + grant), params)).scalar() or 0
        if not column_count:
            source_grant = " AND c.table_name=ANY(:allowed)" if allowed_tables is not None else ""
            source_count = (await db.execute(text(f"SELECT count(*) FROM column_annotations c WHERE {_SOURCE_SCOPE}" +
                source_grant), params)).scalar() or 0
            if source_count:
                raise RetrievalIndexUnavailable("The permitted M3 column retrieval index is unavailable. Run an authorized index pass before using hierarchical retrieval.")


async def _retrieve_hierarchical(datasource_id, schema_name, tenant_id, question, db, *,
                               topic_question=None, topic_source_question=None, allowed_tables=None, clearance=None,
                               options=None, previous=None, retry=False, glossary_term_ids=None):
    """Single internal ranking pipeline; value-grounding rendering stays in its hook."""
    opts = RetrievalOptions.resolve(options)
    previous = previous or {}
    if not opts.ranking_experiment and not opts.selective_context and opts.plan_mode == "off":
        # Route the flag-off path through the same service without adding
        # metadata/model/provider calls or changing the old ranking inputs.
        trace = []
        ranked, vector = await context_builder.select_relevant_tables(
            datasource_id, schema_name, tenant_id, topic_question or question, db,
            top_k=SEMANTIC_DEPTH if opts.rerank else 12,
            allowed_tables=allowed_tables, diagnostics=trace)
        selected, reranker = await table_reranker.rerank_tables(
            datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id,
            question=topic_question or question, fused=ranked, top_k=settings.retrieval_table_top_k, db=db,
            allowed_tables=allowed_tables, clearance=clearance, enabled=opts.rerank)
        final = {t: i for i, t in enumerate(selected, 1)}
        for row in trace:
            row.update(final_rank=final.get(row["table"]), included=row["table"] in final,
                       reason="selected" if row["table"] in final else "outside_final_context")
        return {"selected_tables": selected, "retrieval_trace": trace,
                "retrieval_options": opts.state(), "reranker_diagnostics": reranker,
                "q_vec_str": vector, "retrieval_status": "ready" if selected else "empty"}
    model = None
    vectors = dict(previous.get("retrieval_vectors") or {})
    diagnostics = []
    known = await current_tables(datasource_id, schema_name, tenant_id, db, allowed_tables)
    if not known:
        return {"selected_tables": [], "retrieval_options": opts.state(),
                "retrieval_status": "no_permitted_metadata", "retrieval_trace": [],
                "error_message": "No permitted schema metadata is available for this request."}
    # Shadow-only planning cannot change a legacy fallback's outcome. Required
    # hierarchy stages, however, must not silently replace missing indexes with
    # alphabetical metadata or mistake an outage for user ambiguity.
    if opts.ranking_experiment or opts.selective_context:
        await _check_index_availability(datasource_id, schema_name, tenant_id, db, opts, allowed_tables)
    try:
        async with metadata_savepoint(db):
            model = await get_embed_fingerprint(tenant_id=tenant_id, db=db)
    except RetrievalIndexUnavailable:
        raise
    except Exception as exc:
        diagnostics.append({"stage": "model_provenance", "error": type(exc).__name__})

    async def retrieve_view(view, *, columns=True):
        origin, query = view["origin"], view["text"]
        key = hashlib.sha256((str(model) + '\x1f' + query).encode()).hexdigest()
        cached = vectors.get(key)
        trace = []
        table_channels = {}
        kwargs = {}
        if opts.ranking_experiment or origin.startswith("plan:"):
            kwargs.update(q_vec_str=cached, q_embed_model=model,
                          channel_depth=60 if retry else None)
        if origin.startswith("plan:"):
            kwargs["suppress_query_telemetry"] = True
        ranked, vector = await context_builder.select_relevant_tables(
            datasource_id, schema_name, tenant_id, query, db,
            top_k=SEMANTIC_DEPTH if opts.rerank or opts.ranking_experiment else 12,
            allowed_tables=allowed_tables, diagnostics=trace,
            channel_diagnostics=table_channels, **kwargs)
        attempted = list(table_channels.get("channels", {}).values())
        if attempted and all(c["status"] == "unavailable" for c in attempted):
            raise RetrievalIndexUnavailable("Table retrieval channels are temporarily unavailable.")
        if vector:
            vectors[key] = vector
        result = {"columns": [], "degraded": []}
        if columns and settings.m3_column_index_enabled:
            try:
                result = await retrieve_columns(datasource_id, schema_name, tenant_id, query, db,
                    allowed_tables=allowed_tables, top_k=100, q_vec_str=vector,
                    q_embed_model=model, skip_dense=not bool(vector))
            except RetrievalIndexUnavailable:
                raise
            except Exception as exc:
                result["degraded"] = ["column_unavailable:" + type(exc).__name__]
        hits = [h for h in result["columns"] if h["table_name"] in known]
        parents, support = parent_evidence(hits)
        channels = channel_lists(trace)
        if opts.fusion:
            channels["column_parent"] = parents
            ranked = context_builder.rank_fusion(channels, top_k=SEMANTIC_DEPTH)
        if not ranked:
            ranked = parents[:SEMANTIC_DEPTH] if opts.fusion else []
        return {"origin": origin, "ranked": ranked, "trace": trace,
                "columns": hits, "parents": parents, "support": support,
                "vector_key": key, "table_channels": table_channels,
                "degraded": table_channels.get("degraded", []) + result.get("degraded", [])}

    # Selective context alone does not change legacy table ranking. Fusion and
    # graph-first experiments preserve raw/topic views independently.
    views = independent_views(question, topic_question) if opts.ranking_experiment else [
        {"origin": "topic" if topic_question and topic_question != question else "raw",
         "text": topic_question or question}]
    results = [await retrieve_view(v, columns=opts.fusion or opts.selective_context or opts.sufficiency)
               for v in views]
    if len(results) == 1:
        semantic = list(results[0]["ranked"])
    else:
        semantic = context_builder.rank_fusion({r["origin"]: r["ranked"] for r in results}, top_k=SEMANTIC_DEPTH)
    exact = exact_table_names(question, schema_name, known) if opts.ranking_experiment else []
    if opts.ranking_experiment and (topic_source_question or topic_question):
        exact.extend(exact_table_names(topic_source_question or topic_question, schema_name, known))
    exact_columns = {}
    for result in results:
        if opts.ranking_experiment:
            # R1 enrichment may contain a guessed physical name. Exact
            # protection belongs only to the user's raw/topic wording.
            source = question if result["origin"] == "raw" else topic_source_question or topic_question or question
            bare, tables, columns = exact_identifiers(source, schema_name)
            qualified = set(zip(tables, columns))
            for hit in result["columns"]:
                if hit.get("exact_match") and (hit["column_name"].upper() in bare or
                    (hit["table_name"].upper(), hit["column_name"].upper()) in qualified):
                    exact.append(hit["table_name"])
                    exact_columns[hit["id"]] = {"id": hit["id"], "table": hit["table_name"],
                                                "column": hit["column_name"]}
    exact = sorted(set(exact))
    retry_required = []
    if retry:
        # The sufficiency node already verified these objects against current
        # authorization and metadata. A wider search must actually retain the
        # object it is recovering, rather than lose it at the same final cut.
        # Declared lookups keep their independent, historical append hook.
        retry_required = sorted({r["table"] for r in
            (previous.get("retrieval_sufficiency") or {}).get("required_objects", [])
            if r.get("table") in known and r.get("reason") != "required_lookup_missing"})
    required_pins = list(dict.fromkeys(exact + retry_required))
    pin_ceiling = 32 if opts.model_first else 12
    if len(required_pins) > pin_ceiling:
        return {"selected_tables": [], "error_message": f"The explicitly requested schema exceeds the {pin_ceiling}-table retrieval limit. Narrow the request.",
                "retrieval_status": "protected_overflow", "protected_tables": required_pins,
                "retrieval_options": opts.state(), "retrieval_trace": []}
    semantic = list(dict.fromkeys(required_pins + semantic))[:SEMANTIC_DEPTH]
    plan = None
    planner_diagnostics = {"status": "off"}
    plan_results = []
    if opts.plan_mode != "off":
        from app.modules.nl_query.retrieval_plan import RetrievalPlan, make_retrieval_plan
        if previous.get("retrieval_plan"):
            try:
                plan = RetrievalPlan.model_validate(previous["retrieval_plan"])
                planner_diagnostics = previous.get("retrieval_plan_diagnostics") or {"status": "reused"}
            except ValueError:
                planner_diagnostics = {"status": "invalid_cached_plan"}
        elif previous.get("retrieval_plan_diagnostics", {}).get("status") not in (None, "off"):
            # A failed planner call is not retried by the retrieval retry loop.
            planner_diagnostics = previous["retrieval_plan_diagnostics"]
        else:
            plan, planner_diagnostics = await make_retrieval_plan(question, tenant_id, db, topic_question=topic_question)
        if plan:
            queries = ([plan.step_back_query] if plan.step_back_query else []) + list(plan.facets)
            seen = {v["text"].strip().casefold() for v in views}
            for i, query in enumerate(queries):
                if query.strip().casefold() not in seen:
                    seen.add(query.strip().casefold())
                    plan_results.append(await retrieve_view({"origin": f"plan:{i}", "text": query}))
            if any(not vectors.get(r["vector_key"]) for r in plan_results):
                planner_diagnostics = {**planner_diagnostics, "status": "representation_embedding_unavailable"}
                plan_results = []
                plan = None

    compact = settings.retrieval_table_top_k < 12 or opts.model_first
    protected = list(required_pins)
    candidate_tables = list(semantic)
    join_paths = []
    graph_diagnostics = {}
    if opts.graph_first:
        from app.modules.nl_query.trusted_graph import expand_candidates
        graph = await expand_candidates(datasource_id, schema_name, tenant_id, db,
            semantic_candidates=semantic, protected_tables=protected, allowed_tables=allowed_tables,
            clearance=clearance, max_hops=3 if retry else 2,
            top_k=settings.retrieval_table_top_k if opts.model_first else 12, max_extra=12)
        candidate_tables = graph["candidate_tables"]
        # Graph expansion proposes candidates before reranking. In compact
        # mode, speculative semantic endpoints must not occupy every protected
        # slot. Complete and protect paths among the chosen endpoints below.
        protected = list(required_pins) if compact else graph["protected_tables"]
        join_paths = graph["join_paths"]
        graph_diagnostics = graph["diagnostics"]

    # Best facet rank is one supplemental channel. Baseline pool membership is
    # preserved, and trusted graph candidates take precedence over planner-only
    # candidates; generated physical names never become protected exact pins.
    supplemental = {}
    for result in plan_results:
        for rank, name in enumerate(result["ranked"], 1):
            supplemental[name] = min(rank, supplemental.get(name, rank))
    supplemental_ranked = sorted(supplemental, key=lambda n: (supplemental[n], n))
    shadow_candidates = supplemental_order(candidate_tables, supplemental)
    if opts.plan_mode == "active":
        if plan and plan.strategy == "graph_heavy" and opts.graph_first and supplemental_ranked:
            # Supplemental parents may reveal a missing trusted connecting path.
            # The original semantic pool is retained. Admit whole structural
            # components before allocating any planner-only remaining slots.
            strategy_seeds = list(dict.fromkeys(semantic[:8] + supplemental_ranked[:4] + semantic))[:24]
            graph = await expand_candidates(datasource_id, schema_name, tenant_id, db,
                semantic_candidates=strategy_seeds, protected_tables=protected,
                allowed_tables=allowed_tables, clearance=clearance,
                max_hops=3 if retry else 2,
                top_k=settings.retrieval_table_top_k if opts.model_first else 12, max_extra=12)
            for component in graph["diagnostics"]["admitted_components"]:
                required = component["tables"]
                if len(set(candidate_tables) | set(required)) <= EXPANDED_DEPTH:
                    candidate_tables += [t for t in required if t not in candidate_tables]
                    if not compact:
                        protected = sorted(set(protected) | set(required))
                    graph_diagnostics["admitted_components"].append(component)
                else:
                    graph_diagnostics["rejected_components"].append({**component,
                        "reason": "planner_structural_candidate_ceiling"})
            join_paths.extend(p for p in graph["join_paths"]
                if (set(p.get("required_tables") or ()) | set(p.get("path_tables") or ())) <= set(candidate_tables)
                and p not in join_paths)
            diagnostics.append({"stage": "graph_strategy", "additional_seeds":
                [t for t in strategy_seeds[:12] if t not in semantic[:12]]})
            shadow_candidates = supplemental_order(candidate_tables, supplemental)
        candidate_tables = shadow_candidates
        if plan and plan.strategy == "exact_heavy":
            candidate_tables = list(dict.fromkeys(exact + candidate_tables))
            diagnostics.append({"stage": "exact_strategy", "validated_tables": exact})
        if plan and plan.strategy == "lookup_heavy":
            # These are existing declared/curated facts, not generated bindings.
            from app.modules.code_domains.retrieval import ground_question
            compatibility_vector = vectors.get(results[-1]["vector_key"])
            try:
                grounding = await ground_question(question=question, q_vec_str=compatibility_vector,
                    datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id,
                    allowed_tables=allowed_tables, glossary_term_ids=glossary_term_ids or [],
                    selected_tables=semantic, db=db)
                lookup = [t for t in grounding.appended_tables if t in known]
                candidate_tables = list(dict.fromkeys(candidate_tables + lookup))[:EXPANDED_DEPTH]
                # Lookup tables retain their historical append protection after
                # selection, so they never displace a required exact/bridge slot.
                diagnostics.append({"stage": "lookup_strategy", "required_tables": lookup})
            except RetrievalIndexUnavailable:
                raise
            except Exception as exc:
                diagnostics.append({"stage": "lookup_strategy", "error": type(exc).__name__})

    selected, rerank_diagnostics = await table_reranker.rerank_tables(
        datasource_id=datasource_id, schema_name=schema_name, tenant_id=tenant_id,
        question=topic_question or question, fused=candidate_tables,
        top_k=max(settings.retrieval_table_top_k, len(protected)), db=db,
        allowed_tables=allowed_tables, clearance=clearance, protected_tables=protected,
        candidate_depth=EXPANDED_DEPTH if opts.ranking_experiment else SEMANTIC_DEPTH,
        enabled=opts.rerank, fill_budget=not compact)

    if compact and opts.graph_first and selected and not opts.model_first:
        # Reconnect only retained endpoints, preserving every selected table.
        # Necessary bridges may exceed the soft ranking budget, up to the
        # established twelve-table structural ceiling. Authorization and
        # transformed-key validation stay inside trusted_graph.
        graph = await expand_candidates(datasource_id, schema_name, tenant_id, db,
            semantic_candidates=selected, protected_tables=selected,
            allowed_tables=allowed_tables, clearance=clearance,
            max_hops=3 if retry else 2, top_k=12, max_extra=12)
        additions = [t for t in graph["protected_tables"] if t not in selected]
        selected += additions
        candidate_tables += [t for t in additions if t not in candidate_tables]
        protected = list(dict.fromkeys(required_pins + additions))
        join_paths = graph["join_paths"]
        graph_diagnostics = {"candidate_expansion": graph_diagnostics,
                             "selected_completion": graph["diagnostics"],
                             "completion_added": additions}

    support: dict[str, list[dict]] = {}
    global_by_id = {}
    for result in results:
        for hit in result["columns"]:
            prior = global_by_id.get(hit["id"])
            if prior is None or hit["fused_rank"] < prior["fused_rank"]:
                global_by_id[hit["id"]] = hit
        for parent, hits in result["support"].items():
            merged = {}
            for hit in hits + support.get(parent, []):
                if hit["id"] not in merged or hit["fused_rank"] < merged[hit["id"]]["fused_rank"]:
                    merged[hit["id"]] = hit
            support[parent] = sorted(merged.values(), key=lambda h: (
                h["fused_rank"], h["column_name"]))[:3]
    global_hits = sorted(global_by_id.values(), key=lambda h: (
        h["fused_rank"], h["table_name"], h["column_name"]))[:20]
    # Table -> column support is fetched within each permitted table, using the
    # cached vector. It cannot create parent votes because ranking already ended.
    if (opts.fusion or opts.selective_context) and settings.m3_column_index_enabled:
        primary = results[-1]
        vector = vectors.get(primary["vector_key"])
        for parent in candidate_tables:
            if parent in support:
                continue
            try:
                matched = await retrieve_columns(datasource_id, schema_name, tenant_id,
                    topic_question or question, db, allowed_tables={parent}, top_k=3,
                    q_vec_str=vector, q_embed_model=model, skip_dense=not bool(vector))
                support[parent] = matched["columns"]
            except RetrievalIndexUnavailable:
                raise
            except Exception as exc:
                diagnostics.append({"stage": "table_column_support", "table": parent,
                                    "error": type(exc).__name__})

    final_ranks = {t: i for i, t in enumerate(selected, 1)}
    trace_by_table = {}
    for result in results:
        for rank, table in enumerate(result["ranked"], 1):
            entry = trace_by_table.setdefault(table, {"table": table, "dense_rank": None,
                "document_dense_rank": None, "identity_dense_rank": None, "lexical_rank": None,
                "views": [], "parent_evidence": []})
            original = next((r for r in result["trace"] if r["table"] == table), {})
            for field in ("document_dense_rank", "identity_dense_rank", "lexical_rank"):
                if original.get(field):
                    entry[field] = min(original[field], entry[field] or original[field])
            entry["views"].append({"origin": result["origin"], "fused_rank": rank,
                **{field: original.get(field) for field in ("document_dense_rank", "identity_dense_rank", "lexical_rank")}})
            if table in result["parents"]:
                entry["parent_evidence"].append({"origin": result["origin"],
                    "parent_rank": result["parents"].index(table) + 1,
                    "columns": [h["id"] for h in result["support"][table]]})
    trace = []
    for rank, table in enumerate(candidate_tables, 1):
        entry = trace_by_table.get(table, {"table": table, "dense_rank": None,
            "document_dense_rank": None, "identity_dense_rank": None, "lexical_rank": None,
            "views": [], "parent_evidence": []})
        entry.update(fused_rank=rank, final_rank=final_ranks.get(table), included=table in final_ranks,
                     protected=table in protected, exact_pin=table in exact,
                     planner_best_rank=supplemental.get(table),
                     reason="selected" if table in final_ranks else "outside_final_context")
        entry["protection_reasons"] = (["exact_identifier"] if table in exact else []) + (
            ["retrieval_retry_requirement"] if table in retry_required else []) + (
            ["trusted_bridge_component"] if table in protected and table not in required_pins else [])
        if table not in semantic and any(table in (p.get("from_table"), p.get("to_table")) for p in join_paths):
            entry["graph_bridge"] = True
        trace.append(entry)
    grounded = {"bindings": [], "unresolved": []}
    if plan and opts.plan_mode == "active" and (opts.plan_critic or opts.sufficiency):
        from app.modules.nl_query.retrieval_semantics import resolve_semantic_requirements
        grounded = await resolve_semantic_requirements(plan, question, datasource_id, schema_name,
            tenant_id, db, allowed_tables=allowed_tables, clearance=clearance, selected_tables=selected)
    return {"selected_tables": selected, "retrieval_trace": trace,
            "retrieval_rrf_candidates": semantic if opts.model_first else [],
            "retrieval_options": opts.state(), "retrieval_vectors": vectors,
            "retrieval_embed_model": model, "retrieval_views": results,
            "column_evidence": {"columns": global_hits, "table_columns": support},
            "protected_tables": protected, "exact_tables": exact,
            "exact_columns": list(exact_columns.values()),
            "trusted_join_paths": join_paths, "graph_diagnostics": graph_diagnostics,
            "retrieval_plan": plan.model_dump(mode="json") if plan else None,
            "retrieval_plan_diagnostics": planner_diagnostics,
            "retrieval_shadow": {"candidate_tables": shadow_candidates,
                "supplemental_ranks": supplemental} if opts.plan_mode == "shadow" else {},
            "grounded_semantic_contract": grounded, "retrieval_diagnostics": diagnostics,
            "reranker_diagnostics": rerank_diagnostics,
            "retrieval_status": "ready" if selected else "empty",
            "q_vec_str": vectors.get(results[-1]["vector_key"])}
