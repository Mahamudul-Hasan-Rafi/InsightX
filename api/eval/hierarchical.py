"""Paired Phase D checkpoints without SQL generation or target execution.

The only model invocations are question embeddings, the existing table reranker
when explicitly requested, and the bounded RetrievalPlan. Metadata/index caches
are read, never repaired, and each run owns an immutable option snapshot.
"""
from __future__ import annotations

import time
import hashlib
from dataclasses import replace

from langchain_core.runnables import RunnableConfig
from sqlalchemy import text

from app.core.clearance import Clearance
from eval.footprint import column_footprint, extract_footprint
from eval.retrieval_metrics import aggregate, column_search_metrics, compute_all, ddl_columns
from eval.scope import assert_same_snapshot, evaluation_snapshot

CHECKPOINTS = ("baseline", "fusion", "graph", "selective", "shadow", "active", "critic", "sufficiency")
RERANKER_CASES = ("H01", "H06", "H12", "H14", "H17", "H20", "H61", "H62")


def checkpoint_options(name: str, *, rerank=False) -> RetrievalOptions:
    from app.modules.nl_query.hierarchical_retrieval import RetrievalOptions
    if name not in CHECKPOINTS:
        raise ValueError("Unknown hierarchical retrieval checkpoint")
    n = CHECKPOINTS.index(name)
    return RetrievalOptions(fusion=n >= 1, graph_first=n >= 2, selective_context=n >= 3,
        plan_mode="shadow" if name == "shadow" else "active" if n >= 5 else "off",
        plan_critic=n >= 6, sufficiency=n >= 7, rerank=rerank)


def footprint_review(fp, physical: set[tuple[str, str]]) -> dict:
    unknown = sorted(required for required in fp.columns
                     if not ({required} | fp.acceptable_columns.get(required, set())) & physical)
    reason = "no_reference_footprint" if not fp.tables else "reference_parse_failed" if fp.parse_error else (
        "unknown_physical_columns" if unknown else None)
    return {"status": "unresolved" if reason else "validated", "reason": reason,
            "unknown_columns": [list(c) for c in unknown], "parse_error": fp.parse_error or None}


def column_result_from_state(state) -> dict | None:
    """Keep independent column ranks; never count per-table support as votes.

    Multi-view columns are measured in the raw view. Topic/facet ranks remain
    trace evidence rather than being silently relabelled as raw-question ranks.
    """
    views = state.get("retrieval_views") or []
    raw = next((v for v in views if v.get("origin") == "raw"), None)
    view = raw or next((v for v in views if not v.get("origin", "").startswith("plan:")), None)
    if view is None or not view.get("columns"):
        return None
    hits = view["columns"]
    parent = {}
    for hit in hits:
        parent.setdefault(hit["table_name"], hit["fused_rank"])
    return {"columns": hits, "parent_table_best_rank": parent,
            "best_parent_table_hit": hits[0]["table_name"] if hits else None}


def paired_changes(baseline: list[dict], candidate: list[dict]) -> dict:
    old = {r["case_id"]: r for r in baseline}
    comparisons = []
    for row in candidate:
        before = old.get(row["case_id"])
        if not before or row.get("error") or before.get("error"):
            continue
        previous, current = before["retrieval"], row["retrieval"]
        keys = ("table_recall@5", "table_recall@8", "table_recall@12", "table_mrr",
                "selected_recall", "column_recall", "bridge_recall", "prompt_chars")
        deltas = {k: round(current[k] - previous[k], 6) for k in keys
                  if current.get(k) is not None and previous.get(k) is not None}
        recovered = sorted(set(previous.get("missing_tables", [])) - set(current.get("missing_tables", [])))
        displaced = sorted(set(current.get("missing_tables", [])) - set(previous.get("missing_tables", [])))
        comparisons.append({"case_id": row["case_id"], "deltas": deltas,
                            "recovered_required_tables": recovered,
                            "displaced_required_tables": displaced})
    return {"comparisons": comparisons,
            "regressions": [r["case_id"] for r in comparisons if r["displaced_required_tables"]],
            "recoveries": [r["case_id"] for r in comparisons if r["recovered_required_tables"]]}


async def retrieve_case(case, suite, db, target, options, column_fp, review) -> tuple[dict, dict]:
    """Invoke shared retrieval nodes, then render/measure context locally.

    No graph invocation is used, so neither SQL generation nor an executor can
    become reachable if a production edge changes. No context_loader runs: its
    index-repair side effects are replaced by the read-only preflight.
    """
    from app.modules.nl_query import context_builder as cb
    from app.modules.nl_query.agent.nodes.table_selector import table_selector_node
    from app.modules.nl_query.column_retrieval import retrieve_columns
    from app.modules.nl_query.service import _initial_state
    from app.modules.nl_query.hierarchical_retrieval import generation_context_mode
    state = _initial_state(suite.datasource_id, suite.schema, case["question"],
                           suite.tenant, "hierarchical-retrieval-evaluation", clearance=Clearance.none())
    state["retrieval_options"] = options.state()
    state["db_config"] = {"engine": target["engine"], "schema_name": suite.schema}
    cfg = RunnableConfig(configurable={"db": db, "retrieval_options": options})
    start = time.perf_counter()
    error = None
    try:
        state.update(await table_selector_node(state, cfg))
        if options.sufficiency:
            from app.modules.nl_query.agent.nodes.retrieval_sufficiency import retrieval_sufficiency_node
            # The node sets one retry counter. The hard loop bound additionally
            # protects this standalone evaluator from accidental lifecycle drift.
            for attempt in range(2):
                state.update(await retrieval_sufficiency_node(state, cfg))
                if (state.get("retrieval_sufficiency") or {}).get("status") != "retry":
                    break
                if attempt == 0:
                    state.update(await table_selector_node(state, cfg))
        if state.get("error_message"):
            error = state["error_message"]
        tables = state.get("selected_tables") or []
        if tables and not error and state.get("route") != "clarification_required":
            context_metrics = {}
            extras = {"diagnostics": context_metrics}
            if mode := generation_context_mode(state):
                extras.update(context_mode=mode, column_evidence=state.get("column_evidence"))
            if options.graph_first:
                extras["trusted_join_paths"] = state.get("trusted_join_paths") or []
            ctx, joins = await cb.build_schema_context(suite.datasource_id, suite.schema, suite.tenant,
                tables, db, engine=target["engine"], clearance=Clearance.none(),
                question=case["question"], **extras)
            state.update(schema_context=ctx, join_paths=joins, context_metrics=context_metrics)
            known = await cb.get_known_columns(suite.datasource_id, suite.schema, suite.tenant,
                tables, db, clearance=Clearance.none(), question=case["question"],
                context_mode=generation_context_mode(state))
            expected_visible = {(t.upper(), c.upper()) for t, cols in known.items() for c in cols}
            actual_visible = ddl_columns(ctx)
            context_metrics["visible_column_set_matches_validation"] = actual_visible == expected_visible
            context_metrics["visible_column_coverage"] = (
                len(actual_visible & expected_visible) / len(expected_visible) if expected_visible else None)
            # Measure the same base prompt renderer without calling a SQL model.
            # Few-shot/known-mistake blocks are excluded and labelled explicitly.
            prompt = cb.build_sql_prompt(question=case["question"], schema_name=suite.schema,
                schema_context=ctx, join_paths=joins, engine=target["engine"],
                sql_model=target["sql_model"], code_domain_context=state.get("code_domain_context") or "",
                resolved_terms_context=state.get("resolved_terms_context") or "")
            state["prompt_chars"] = len(prompt)
            state["evaluation_prompt_fingerprint"] = hashlib.sha256(prompt.encode()).hexdigest()
        independent = column_result_from_state(state)
        if independent is None:
            # The baseline service intentionally does not call column retrieval.
            # Evaluation measures it independently and reuses the table vector.
            independent = await retrieve_columns(suite.datasource_id, suite.schema, suite.tenant,
                case["question"], db, top_k=100, q_vec_str=state.get("q_vec_str"),
                q_embed_model=target["embedding_model"], skip_dense=not bool(state.get("q_vec_str")))
        state["column_retrieval"] = independent
    except Exception as exc:
        # Exception strings can include connection URLs; record only safe type.
        error = type(exc).__name__
    elapsed = time.perf_counter() - start
    table_fp = extract_footprint(case["golden_sql"], case.get("footprint"))
    metrics = compute_all(table_fp, state)
    # Reviewed overrides apply only to the independent column metric. Existing
    # DDL coverage remains based on the unchanged historical table footprint.
    for key in tuple(metrics):
        if key.startswith("column_retrieval_recall@") or key == "column_mrr":
            metrics.pop(key)
    if review["status"] == "validated":
        metrics.update(column_search_metrics(column_fp, state.get("column_retrieval")))
    selected = set(state.get("selected_tables") or [])
    protected = set(state.get("protected_tables") or [])
    exact = set(state.get("exact_tables") or [])
    lookup = {r["table"] for r in state.get("retrieval_trace") or []
              if r.get("reason") == "code_domain_append"}
    paths = state.get("trusted_join_paths") or []
    bridge_tables = set()
    for component in (state.get("graph_diagnostics") or {}).get("admitted_components", []):
        bridge_tables.update(component.get("bridges") or [])
    shown = {table for table, _ in ddl_columns(state.get("schema_context") or "")}
    detail = {"case_id": case["id"], "footprint_review": review, "error": error,
        "elapsed_s": round(elapsed, 3), "retrieval": metrics,
        "selected_tables": state.get("selected_tables") or [],
        "protected_tables": sorted(protected),
        "protected_survival": len(protected & selected) / len(protected) if protected else None,
        "exact_survival": len(exact & selected) / len(exact) if exact else None,
        "lookup_survival": len(lookup & selected) / len(lookup) if lookup else None,
        "bridge_table_context_coverage": len(bridge_tables & shown) / len(bridge_tables) if bridge_tables else None,
        "context_metrics": state.get("context_metrics") or {},
        "prompt_fingerprint": state.get("evaluation_prompt_fingerprint"),
        "planner_diagnostics": state.get("retrieval_plan_diagnostics") or {"status": "off"},
        "retrieval_diagnostics": state.get("retrieval_diagnostics") or [],
        "view_diagnostics": [{"origin": v.get("origin"), "degraded": v.get("degraded") or [],
                              "column_candidates": len(v.get("columns") or []),
                              "parent_candidates": len(v.get("parents") or [])}
                             for v in state.get("retrieval_views") or []],
        "retrieval_status": state.get("retrieval_status"),
        "retrieval_retry_count": state.get("retrieval_retry_count", 0),
        "sufficiency": state.get("retrieval_sufficiency") or {},
        "reranker_diagnostics": state.get("reranker_diagnostics") or {},
        "retrieval_trace": state.get("retrieval_trace") or [],
        "graph_diagnostics": state.get("graph_diagnostics") or {},
        "join_provenance": [{**{k: p.get(k) for k in ("from_table", "from_column", "to_table", "to_column",
            "discovery_method", "graph_source", "path_tables", "path_hops")},
            "relationship_id": p.get("relationship_id") or str(p.get("id") or "")} for p in paths],
        "prompt_measurement": "base SQL prompt including grounding; excludes few-shot/known-mistake blocks"}
    # Explicit debug output can contain plans and context, but never vectors.
    debug = {"case_id": case["id"], "retrieval_plan": state.get("retrieval_plan"),
             "grounded_semantic_contract": state.get("grounded_semantic_contract"),
             "retrieval_shadow": state.get("retrieval_shadow"),
             "column_evidence": state.get("column_evidence"),
             "schema_context": state.get("schema_context")}
    return detail, debug


def summarize(records) -> dict:
    valid = [r for r in records if not r.get("error") and r.get("retrieval")]
    metrics = aggregate([r["retrieval"] for r in valid])
    for field in ("elapsed_s", "protected_survival", "exact_survival", "lookup_survival", "bridge_table_context_coverage"):
        values = [r[field] for r in valid if r.get(field) is not None]
        metrics[field] = round(sum(values) / len(values), 4) if values else None
        metrics[field + "__n"] = len(values)
    for field in ("characters", "estimated_tokens", "visible_column_count", "deep_column_count"):
        values = [r["context_metrics"][field] for r in valid if r.get("context_metrics", {}).get(field) is not None]
        metrics["context_" + field] = round(sum(values) / len(values), 4) if values else None
    coverage = [r["context_metrics"]["visible_column_coverage"] for r in valid
                if r.get("context_metrics", {}).get("visible_column_coverage") is not None]
    metrics["visible_column_coverage"] = round(sum(coverage) / len(coverage), 4) if coverage else None
    variability = {}
    for metric in ("table_recall@5", "table_recall@8", "table_recall@12", "table_mrr"):
        means = []
        for trial in sorted({r.get("trial", 1) for r in valid}):
            values = [r["retrieval"][metric] for r in valid if r.get("trial", 1) == trial
                      and r["retrieval"].get(metric) is not None]
            if values:
                means.append(sum(values) / len(values))
        variability[metric] = {"per_trial": [round(v, 4) for v in means],
            "min": round(min(means), 4) if means else None,
            "max": round(max(means), 4) if means else None,
            "spread": round(max(means) - min(means), 4) if len(means) > 1 else None}
    selections = {}
    for row in valid:
        selections.setdefault(row["case_id"], set()).add(tuple(row.get("selected_tables") or []))
    return {"metrics": metrics, "cases": len({r["case_id"] for r in valid}),
            "scored_trials": len(valid),
            "reranker_variability": variability,
            "unstable_selection_cases": sorted(cid for cid, choices in selections.items() if len(choices) > 1),
            "scorecard_valid": not any(r.get("error") for r in records) and bool(valid),
            "adaptive_k_readiness": {"recall@8": metrics.get("table_recall@8"),
                "recall@12": metrics.get("table_recall@12"), "bridge_coverage": metrics.get("bridge_recall"),
                "exact_survival": metrics.get("exact_survival"), "lookup_survival": metrics.get("lookup_survival"),
                "semantic_ceiling": 12, "manual_sql_validation_pending": True},
            "failed_cases": sorted({r["case_id"] for r in records if r.get("error")}),
            "unresolved_column_footprints": sorted({r["case_id"] for r in records
                if r.get("footprint_review", {}).get("status") == "unresolved"})}


def shadow_neutrality(reference_records, shadow_records):
    """Report neutrality only when every expected retrieval trial is proven.

    Unresolved footprints have no trial and are not comparisons. Failed,
    unmatched, or incomplete trials cannot turn an empty differences list into
    proof that shadow preserved selection and prompt input.
    """
    reference = {(r["case_id"], r["trial"]): r for r in reference_records if r.get("trial") is not None}
    shadow = {(r["case_id"], r["trial"]): r for r in shadow_records if r.get("trial") is not None}
    expected = set(reference) | set(shadow)
    differences, compared = [], 0
    for key in sorted(expected):
        old, row = reference.get(key), shadow.get(key)
        if (old is None or row is None or old.get("error") or row.get("error")
                or not isinstance(old.get("selected_tables"), list) or not isinstance(row.get("selected_tables"), list)
                or not isinstance(old.get("prompt_fingerprint"), str) or not old["prompt_fingerprint"]
                or not isinstance(row.get("prompt_fingerprint"), str) or not row["prompt_fingerprint"]):
            continue
        compared += 1
        if (old["selected_tables"] != row["selected_tables"]
                or old["prompt_fingerprint"] != row["prompt_fingerprint"]):
            differences.append({"case_id": key[0], "trial": key[1]})
    complete = bool(expected) and compared == len(expected)
    return {"comparator": "selective", "compared_trials": compared,
            "complete": complete,
            "selected_tables_and_prompt_unchanged": False if differences else True if complete else None,
            "differences": differences}


async def evaluate(suite, cases, checkpoints, *, repeat=1, rerank=False, debug=False):
    from app.db.session import AsyncSessionLocal
    from eval.runner import _resolve_datasource_id
    from app.modules.nl_query.hierarchical_retrieval import configuration_fingerprint
    outputs, debug_outputs = {}, {}
    previous_checkpoint = None
    async with AsyncSessionLocal() as db:
        suite = replace(suite, datasource_id=await _resolve_datasource_id(suite, db))
        target = await evaluation_snapshot(suite, db)
        physical = {(r[0].upper(), r[1].upper()) for r in (await db.execute(text("""
            SELECT c.table_name,c.column_name FROM column_annotations c
            WHERE c.datasource_id=CAST(:ds AS uuid) AND c.tenant_id=:tenant AND c.schema_name=:schema
              AND NOT coalesce(c.is_stale,false) AND lower(coalesce(c.sensitivity_tag,''))<>'restricted'
              AND NOT EXISTS (SELECT 1 FROM table_annotations t WHERE t.datasource_id=c.datasource_id
                AND t.tenant_id=c.tenant_id AND t.schema_name=c.schema_name
                AND t.table_name=c.table_name AND t.is_stale)
        """), {"ds": suite.datasource_id, "tenant": suite.tenant, "schema": suite.schema})).all()}
        await db.rollback()
        for checkpoint in checkpoints:
            options = checkpoint_options(checkpoint, rerank=rerank)
            records, details = [], []
            for case in cases:
                fp = column_footprint(case, suite.name)
                review = footprint_review(fp, physical)
                if not fp.tables or fp.parse_error:
                    records.append({"case_id": case["id"], "footprint_review": review,
                                    "retrieval": {}, "error": None})
                    continue
                for trial in range(1, repeat + 1):
                    record, detail = await retrieve_case(case, suite, db, target, options, fp, review)
                    record["trial"] = trial
                    records.append(record)
                    if debug:
                        details.append({**detail, "trial": trial})
                    await db.rollback()
                    print(f"{checkpoint} {case['id']} trial={trial} "
                          f"recall@12={record['retrieval'].get('table_recall@12')} "
                          f"latency={record.get('elapsed_s')} error={record.get('error')}", flush=True)
            assert_same_snapshot(target, await evaluation_snapshot(suite, db))
            await db.rollback()
            outputs[checkpoint] = {"options": options.state(),
                "configuration_fingerprint": configuration_fingerprint(options),
                **summarize(records), "records": records}
            if previous_checkpoint:
                outputs[checkpoint]["paired_previous_checkpoint"] = {"checkpoint": previous_checkpoint,
                    "trials": [{"trial": trial, **paired_changes(
                        [r for r in outputs[previous_checkpoint]["records"] if r.get("trial") == trial],
                        [r for r in records if r.get("trial") == trial])}
                        for trial in range(1, repeat + 1)]}
            if checkpoint == "shadow" and "selective" in outputs and not rerank:
                outputs[checkpoint]["shadow_neutrality"] = shadow_neutrality(
                    outputs["selective"]["records"], records)
            if "baseline" in outputs and checkpoint != "baseline":
                # Paired records compare the same trial rather than allowing a
                # later repeat to overwrite an earlier one by case ID.
                pairs = []
                for trial in range(1, repeat + 1):
                    pairs.append({"trial": trial, **paired_changes(
                        [r for r in outputs["baseline"]["records"] if r.get("trial") == trial],
                        [r for r in records if r.get("trial") == trial])})
                outputs[checkpoint]["paired_baseline"] = pairs
            debug_outputs[checkpoint] = details
            previous_checkpoint = checkpoint
    return {"suite": suite.name, "retrieval_only": True, "sql_generation": False,
            "target_execution": False, "evaluation_target": target,
            "repeat": repeat, "reranker_enabled": rerank, "candidate_horizon_columns": 100,
            "semantic_table_ceiling": 12, "rrf_constant": 60, "checkpoints": outputs,
            "limitations": ["SQL accuracy and production activation require manual evaluation.",
                "Critic checkpoint resolves/contracts requirements without authoring or testing generated SQL.",
                "Context token counts are character-based estimates, not provider token usage."]}, debug_outputs
