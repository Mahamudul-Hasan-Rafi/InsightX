"""Independent M3 column metrics; no table selection, SQL, or KG calls."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from sqlalchemy import text
from app.db.session import AsyncSessionLocal
from app.modules.nl_query.column_retrieval import retrieve_columns
from eval.footprint import column_footprint
from eval.retrieval_metrics import column_search_metrics, aggregate


async def run(args, suite):
    from eval.runner import _select_cases, _resolve_datasource_id, RESULTS_DIR
    ids = {s.strip().upper() for s in args.case.split(",")} if args.case else None
    cases = _select_cases(suite, category=args.category, only_ids=ids, retrieval_only=True)
    records = []
    async with AsyncSessionLocal() as db:
        datasource_id = await _resolve_datasource_id(suite,db)
        from dataclasses import replace
        from eval.scope import evaluation_snapshot, assert_same_snapshot
        suite = replace(suite, datasource_id=datasource_id)
        target = await evaluation_snapshot(suite, db, require_tables=False)
        current = (await db.execute(text("""
            SELECT table_name,column_name FROM column_annotations
            WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tenant AND schema_name=:schema
                AND NOT coalesce(is_stale,false)
        """),{"ds":datasource_id,"tenant":suite.tenant,"schema":suite.schema})).all()
        physical = {(t.upper(),c.upper()) for t,c in current}
        for case in cases:
            fp = column_footprint(case,suite.name)
            unknown = sorted(fp.columns - physical)
            review = {"status":"validated" if fp.columns and not unknown and not fp.parse_error else "unresolved",
                      "unknown_columns":[list(c) for c in unknown],"parse_error":fp.parse_error}
            record = {"case_id":case["id"],"footprint_review":review}
            if review["status"] == "unresolved":
                records.append({**record,"retrieval":{}})
                print(f"{case['id']}: unresolved footprint ({len(unknown)} unknown columns)")
                continue
            metrics, traces = [], []
            start = time.perf_counter()
            for _ in range(max(1,args.repeat)):
                retrieved = await retrieve_columns(datasource_id,suite.schema,suite.tenant,
                    case["question"],db,top_k=100)
                metrics.append(column_search_metrics(fp,retrieved))
                traces.append(retrieved)
            elapsed = time.perf_counter()-start
            scored = {**metrics[-1],**aggregate(metrics)}
            records.append({**record,"retrieval":scored,"retrieval_trials":metrics,
                            "column_retrieval_trials":traces,"elapsed_s":round(elapsed,3)})
            print(f"{case['id']}: recall@20={scored['column_retrieval_recall@20']:.4f} "
                  f"mrr={scored['column_mrr']:.4f}")
        assert_same_snapshot(target, await evaluation_snapshot(suite, db, require_tables=False))
    sc = {"suite":suite.name,"column_retrieval_only":True,"candidate_horizon":100,
          "evaluation_target": target,
          "index_coverage":getattr(args,"index_coverage",None),
          "repeat":max(1,args.repeat),"generated_at":datetime.now(timezone.utc).isoformat(),
          "retrieval":aggregate([r["retrieval"] for r in records]),"cases":records,
          "reviewed_cases":sum(r["footprint_review"]["status"]=="validated" for r in records),
          "unresolved_cases":[r["case_id"] for r in records if r["footprint_review"]["status"]=="unresolved"]}
    RESULTS_DIR.mkdir(parents=True,exist_ok=True)
    stamp = sc["generated_at"].replace(":","-").replace(".","-")
    path = RESULTS_DIR / f"{suite.name}-column-retrieval-run-{stamp}.json"
    path.write_text(json.dumps(sc,indent=2,default=str),encoding="utf-8")
    lines = [f"# {suite.name} independent column retrieval", "",
             f"Reviewed cases: {sc['reviewed_cases']}; unresolved: {', '.join(sc['unresolved_cases']) or 'none'}.",
             "Column MRR uses the top-100 candidate horizon; no column evidence affected table selection.",
             "", "| Metric | Mean | Cases |", "| --- | --- | --- |"]
    for key in ("column_retrieval_recall@5","column_retrieval_recall@10","column_retrieval_recall@20","column_mrr"):
        lines.append(f"| {key} | {sc['retrieval'][key]} | {sc['retrieval'][key+'__n']} |")
    report = "\n".join(lines)+"\n"
    path.with_suffix(".md").write_text(report,encoding="utf-8")
    print(report); print(f"Written: {path}")
    return 0 if sc["reviewed_cases"] else 2
