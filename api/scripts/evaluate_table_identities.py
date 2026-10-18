"""Run the opt-in identity/reranker experiment and restore legacy headings.

From api/: python scripts/evaluate_table_identities.py --suite orbhrm_dump --repeat 3
Only index caches are written. Annotation/model configuration must remain fixed.
Explicit debug artifacts include identity cards; routine request traces do not.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone

from _orbhrm_seed_common import assert_datasource
from sqlalchemy import text

from app.core.config import settings
from app.core.llm_factory import get_embed_fingerprint, resolve_model_name
from app.db.session import AsyncSessionLocal
from app.modules.nl_query import context_builder as cb
from eval.datasets import SUITE_NAMES, get_suite
from eval.footprint import extract_footprint
from eval.runner import _select_cases, _write, _build_scorecard, run_cases, RESULTS_DIR, _resolve_datasource_id


FIXED_SETTINGS = ("retrieval_hybrid_enabled", "retrieval_lexical_or_enabled",
                  "retrieval_llm_rerank_enabled", "ddl_column_pruning_enabled")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


async def snapshot(suite):
    params = {"ds":suite.datasource_id,"schema":suite.schema,"tenant":suite.tenant}
    async with AsyncSessionLocal() as db:
        await assert_datasource(db, suite.datasource_id, suite.tenant)
        model = await get_embed_fingerprint(tenant_id=suite.tenant, db=db)
        reranker_model = await resolve_model_name(purpose="sql", tenant_id=suite.tenant, db=db)
        from app.modules.model_config.service import get_effective_config
        config = await get_effective_config(tenant_id=suite.tenant, db=db)
        # Do not serialize credentials. A config timestamp detects key changes
        # without reading or hashing the encrypted key itself.
        config_digest = digest({key: getattr(config, key) for key in (
            "use_cloud", "provider_sql", "provider_embed", "ollama_base_url",
            "ollama_sql_model", "ollama_embed_model", "openrouter_endpoint",
            "openrouter_sql_model", "openrouter_embed_model", "updated_at")})
        annotations = []
        for name in ("table_annotations", "column_annotations", "table_relationships"):
            rows = (await db.execute(text(f"SELECT to_jsonb(a) AS row FROM {name} a "
                "WHERE datasource_id=CAST(:ds AS uuid) AND schema_name=:schema AND tenant_id=:tenant "
                "ORDER BY id"),params)).scalars().all()
            annotations.append(rows)
        expected = (await db.execute(text(cb._ANNOTATION_ROWS_SQL),
            {"ds_id":suite.datasource_id,"tid":suite.tenant,"schema":suite.schema})).mappings().all()
        names = {r["table_name"] for r in expected if cb.is_indexable_table(
            r["table_description"], r["has_annotated_column"])}
        rows = (await db.execute(text("SELECT table_name,embedded_text,embedding::text AS document_vector,"
            "heading_text,heading_embedding::text AS identity_vector,embed_model FROM m3_table_embeddings "
            "WHERE datasource_id=CAST(:ds AS uuid) AND schema_name=:schema AND tenant_id=:tenant "
            "ORDER BY table_name"),params)).mappings().all()
        if {r["table_name"] for r in rows} != names:
            raise RuntimeError("table-index membership does not match current eligibility")
        if any(not r["document_vector"] or not r["identity_vector"] or r["embed_model"] != model for r in rows):
            raise RuntimeError("table vectors are missing or have different model provenance")
        normalized_tables = sum(bool(r.get("business_description") or r.get("synonyms") or
            r.get("grain") or r.get("semantic_role") or r.get("business_domains")) for r in annotations[0])
        return {"metadata_digest":digest(annotations),"embed_model":model,"tables":len(rows),
            "reranker_model":reranker_model,"model_config_digest":config_digest,
            "settings_digest":digest({key:getattr(settings,key) for key in FIXED_SETTINGS}),
            "heading_coverage":len(rows),"normalized_tables":normalized_tables,
            "document_digest":digest([(r["table_name"],r["embedded_text"],r["document_vector"]) for r in rows]),
            "identity_digest":digest([(r["table_name"],r["heading_text"],r["identity_vector"]) for r in rows]),
            "heading_cards":{r["table_name"]:r["heading_text"] for r in rows}}


async def refresh(suite, normalized):
    settings.retrieval_normalized_table_identity_enabled = normalized
    async with AsyncSessionLocal() as db:
        stats = await cb.index_schema(suite.datasource_id,suite.schema,suite.tenant,db,include_columns=False)
        await db.commit()
    print(f"Index normalized={normalized}: {json.dumps(stats,default=str)}",flush=True)
    return stats


def channel_metrics(scorecard,cases):
    gold = {c["id"]:extract_footprint(c["golden_sql"],c.get("footprint")) for c in cases}
    result = {}
    for channel in ("document_dense_rank","identity_dense_rank","lexical_rank","fused_rank","final_rank"):
        trials = []
        for record in scorecard["records"]:
            fp = gold[record["case_id"]]
            required = fp.tables
            if not required:
                continue
            for trace in record.get("retrieval_trace_trials",[record["retrieval_trace"]]):
                ranks = {r["table"].upper():r.get(channel) for r in trace if r.get(channel)}
                ranks = {table:min((ranks[option] for option in {table} | fp.acceptable.get(table,set())
                    if option in ranks),default=100000) for table in required}
                trials.append({**{f"recall@{k}":sum(ranks.get(t,100000)<=k for t in required)/len(required)
                    for k in (5,8,12)},"mrr":sum(1/ranks[t] if ranks[t] < 100000 else 0 for t in required)/len(required)})
        result[channel] = {key:sum(t[key] for t in trials)/len(trials) for key in trials[0]} if trials else {}
    return result


async def run(args):
    suite = get_suite(args.suite)
    async with AsyncSessionLocal() as db:
        suite = replace(suite,datasource_id=await _resolve_datasource_id(suite,db))
    cases = _select_cases(suite,category=None,only_ids=None,retrieval_only=True)
    original = settings.retrieval_normalized_table_identity_enabled
    checkpoints = {}
    try:
        checkpoints["baseline_index"] = await refresh(suite,False)
        baseline = await snapshot(suite)
        settings_fixed = {k:getattr(settings,k) for k in FIXED_SETTINGS}
        for label,normalized in (("legacy",False),("normalized",True)):
            if normalized:
                checkpoints["candidate_index"] = await refresh(suite,True)
            current = await snapshot(suite)
            frozen = ("metadata_digest","embed_model","document_digest","model_config_digest","settings_digest")
            if any(current[k] != baseline[k] for k in frozen):
                raise RuntimeError("metadata, model, or full-document channel changed during comparison")
            print(f"Measuring {label}: {len(cases)} cases x {args.repeat} live reranker trials",flush=True)
            semaphore = asyncio.Semaphore(args.concurrency)
            async def measure(case):
                async with semaphore:
                    # Each case owns its session; repeated live reranker trials
                    # stay sequential within the case. No AsyncSession is shared.
                    return await run_cases([case],suite,repeat=args.repeat,retrieval_only=True)
            results = await asyncio.gather(*(measure(case) for case in cases))
            sc = _build_scorecard([record for result in results for record in result["records"]],
                suite,repeat=args.repeat,retrieval_only=True)
            if any(r.get("detail") for r in sc["records"]):
                path = _write(sc,False,suite)
                checkpoints[label+"_failed_run"] = str(path)
                raise RuntimeError("retrieval errors invalidate the experiment; see failed scorecard")
            sc["identity_experiment"] = {"normalized":normalized,"snapshot":current,"settings":settings_fixed}
            path = _write(sc,False,suite)
            checkpoints[label] = {"path":str(path),"retrieval":sc["retrieval"],
                "channels":channel_metrics(sc,cases),"snapshot":current}
            after = await snapshot(suite)
            if any(after[k] != current[k] for k in (*frozen,"identity_digest")):
                raise RuntimeError("configuration/index changed while measuring")
    finally:
        # Deliberately restore the deployed/default legacy representation even
        # if measurement fails. The runtime flag itself is process-local.
        try:
            checkpoints["restore_index"] = await refresh(suite,False)
            checkpoints["restored"] = await snapshot(suite)
        except Exception as exc:
            checkpoints["restore_error"] = type(exc).__name__
            raise
        finally:
            settings.retrieval_normalized_table_identity_enabled = original
            RESULTS_DIR.mkdir(parents=True,exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            path = RESULTS_DIR / f"{suite.name}-table-identity-experiment-{stamp}.json"
            path.write_text(json.dumps(checkpoints,indent=2,default=str),encoding="utf-8")
            print(f"Experiment diagnostics: {path}",flush=True)
    for label in ("legacy","normalized"):
        print(label, {k:checkpoints[label]["retrieval"][k] for k in (
            "table_recall@5","table_recall@8","table_recall@12","table_mrr")})
    if checkpoints["restored"]["identity_digest"] != checkpoints["legacy"]["snapshot"]["identity_digest"]:
        raise RuntimeError("legacy identity restoration verification failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite",choices=SUITE_NAMES,default="orbhrm")
    parser.add_argument("--repeat",type=int,default=3)
    parser.add_argument("--concurrency",type=int,default=4)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    if not 1 <= args.concurrency <= 8:
        parser.error("concurrency must be between 1 and 8")
    asyncio.run(run(args))
