"""Paired retrieval remediation check, with the same datasource rules in both arms.

Run from api/. Preflight requires a working target before any generation calls.
The baseline is a frozen source snapshot, never a shared database rollback.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import logging
from pathlib import Path
import time

from sqlalchemy import text
from app.db.session import AsyncSessionLocal, engine
from app.modules.datasources.service import get_datasource_runtime_config
from app.modules.nl_query.executors import get_executor
from app.modules.nl_query.knowledge_base import few_shot, known_mistakes

ROOT = Path(__file__).resolve().parents[2]
DS, TENANT, SCHEMA = "4a969ece-60be-44fd-a011-3d388d3dabc5", "InsightX", "ORBHRM"
DEFAULT = ROOT / "artifacts/retrieval-remediation-2026-10-21"


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


async def inventory(db):
    params = {"ds": DS, "tid": TENANT, "schema": SCHEMA}
    scope = "datasource_id=CAST(:ds AS uuid) AND tenant_id=:tid AND schema_name=:schema"
    values = {}
    for name, query in {
        "curated": f"SELECT id,question,example_sql,created_at FROM nl_query_examples WHERE {scope} ORDER BY created_at DESC,id DESC",
        "history": f"SELECT id,question,executed_sql,generated_sql,is_correct,error_message,created_at FROM nl_query_history WHERE {scope} ORDER BY created_at DESC,id DESC",
        "rules": "SELECT version,updated_at,syntax_notes,business_rules FROM datasource_dialects WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tid AND UPPER(schema_name)=UPPER(:schema) AND is_active=TRUE",
    }.items():
        values[name] = [dict(r) for r in (await db.execute(text(query), params)).mappings().all()]
    return values


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


async def preflight(out, target_ds=DS):
    result = {"checked_at": datetime.now(timezone.utc).isoformat(), "execution_datasource_id": target_ds}
    try:
        async with AsyncSessionLocal() as db:
            cfg = await get_datasource_runtime_config(target_ds, TENANT, db)
        cfg["schema_name"] = SCHEMA
        rows = await get_executor("oracle").execute(config=cfg, sql="SELECT 1 FROM DUAL", max_rows=1)
        result.update(available=True, rows=[list(r) for r in rows.rows])
    except Exception as exc:
        result.update(available=False, error_type=type(exc).__name__, error=str(exc))
    save(out / "target-preflight.json", result)
    print(json.dumps(result), flush=True)
    return result["available"]


async def audit(out):
    """Live metadata retrieval, replaying 28 historical selected-table manifests.

    This is deliberately not described as SQL accuracy or fresh table selection.
    No generation model or target SQL execution participates in this audit.
    """
    old = ROOT / "artifacts/accuracy-validation-2026-10-19"
    traces = json.loads((old / "retrieval-audit.json").read_text(encoding="utf-8"))
    cases = [r for r in traces["per_prompt"] if r["arm"] == "current"]
    async with AsyncSessionLocal() as db:
        before = await inventory(db)
    save(out / "live-metadata-snapshot.json", before)
    records = []
    for case in cases:
        start = time.perf_counter()
        async with AsyncSessionLocal() as db:
            examples = await few_shot.fetch_few_shot_examples(DS, SCHEMA, TENANT, case["question"], db,
                                                              case["selected_tables"], engine="oracle")
            mistakes = await known_mistakes.fetch_known_mistakes(DS, SCHEMA, TENANT, case["selected_tables"], db,
                                                                 case["question"], engine="oracle")
        record = {"case_id": case["case_id"], "question": case["question"],
                  "selected_tables": case["selected_tables"], "retrieval_seconds": round(time.perf_counter()-start, 4),
                  "historical_baseline_examples": case["few_shot_count"],
                  "historical_baseline_mistakes": case["known_mistake_count"],
                  "fixed_examples": examples.count("-- Question:"), "fixed_mistakes": mistakes.count("-- Question:"),
                  "few_shot_block": examples, "known_mistakes_block": mistakes}
        records.append(record)
        save(out / "live-retrieval-audit.json", records)
        print(case["case_id"], record["fixed_examples"], record["fixed_mistakes"], flush=True)
    async with AsyncSessionLocal() as db:
        after = await inventory(db)
    summary = {"cases": len(records), "metadata_unchanged": digest(before) == digest(after),
               "scope": "Fresh metadata reads with historical manifests, compared descriptively to captured Oct19 prompts. Not a paired live accuracy benchmark.",
               "curated_rows": len(before["curated"]),
               "positive_history_rows": sum(r["is_correct"] is True for r in before["history"]),
               "fixed_example_entries": sum(r["fixed_examples"] for r in records),
               "fixed_mistake_entries": sum(r["fixed_mistakes"] for r in records),
               "historical_example_entries": sum(r["historical_baseline_examples"] for r in records),
               "historical_mistake_entries": sum(r["historical_baseline_mistakes"] for r in records)}
    save(out / "live-retrieval-summary.json", summary)
    print(json.dumps(summary), flush=True)


def load_baseline(out, name):
    path = out / "baseline" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"retrieval_baseline_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def benchmark(args):
    # Import only in benchmark modes: this module instruments chat callbacks.
    from eval import independent_validation as iv
    from app.modules.nl_query.agent.nodes import sql_generator
    from app.modules.nl_query.agent.nodes import context_loader
    iv.OUT = args.out
    old_few, old_known = load_baseline(args.out, "few_shot"), load_baseline(args.out, "known_mistakes")
    baseline_hashes = {name: hashlib.sha256((args.out / "baseline" / f"{name}.py").read_bytes()).hexdigest()
                       for name in ("few_shot", "known_mistakes")}

    async def examples(**kwargs):
        if iv.ARM == "baseline":
            kwargs.pop("engine", None)
            return await old_few.fetch_few_shot_examples(**kwargs)
        return await few_shot.fetch_few_shot_examples(**kwargs)

    async def mistakes(**kwargs):
        if iv.ARM == "baseline":
            kwargs.pop("engine", None)
            return await old_known.fetch_known_mistakes(**kwargs)
        return await known_mistakes.fetch_known_mistakes(**kwargs)

    async def same_rules(**kwargs):
        return iv.FROZEN_NOTES

    sql_generator.fetch_few_shot_examples = examples
    sql_generator.fetch_known_mistakes = mistakes
    sql_generator.load_dialect = same_rules
    async def target_runtime(datasource_id, tenant_id, db):
        if str(datasource_id) != DS or tenant_id != TENANT:
            raise ValueError("Unexpected benchmark datasource scope")
        return await get_datasource_runtime_config(args.target_datasource, tenant_id, db)

    # Explicit evaluation-only replica binding: metadata keeps its identity;
    # connection credentials come from the user-selected saved registration.
    # No registration, annotations, rules, permissions or history are changed.
    iv.get_datasource_runtime_config = target_runtime
    context_loader.get_datasource_runtime_config = target_runtime
    if not await preflight(args.out, args.target_datasource):
        raise RuntimeError("Target unavailable; generation benchmark not started. See target-preflight.json.")
    if args.mode == "prepare":
        if not (args.out / "document-cases.json").exists():
            raise RuntimeError("Copy document-cases.json from the prior report into the new output directory first.")
        await iv.prepare(args)
        manifest = json.loads((args.out / "manifest.json").read_text(encoding="utf-8"))
        async with AsyncSessionLocal() as db:
            frozen = await inventory(db)
        save(args.out / "retrieval-metadata-frozen.json", frozen)
        manifest.update(design="28 Word-suite cases, baseline versus fixed retrieval; identical current datasource rules, models, relationships and flags; paced 15s minimum; full compiled graph and exact SQL execution, no history inserts.",
                        baseline_source_hashes=baseline_hashes, retrieval_metadata_hash=digest(frozen),
                        execution_datasource_id=args.target_datasource, metadata_datasource_id=DS,
                        planned_cases=args.cases.split(",") if args.cases else list(iv.SELECTED),
                        run_arms=args.arms)
        save(args.out / "manifest.json", manifest)
        if any(c["document"].get("error") for c in json.loads((args.out / "prepared-cases.json").read_text(encoding="utf-8"))):
            raise RuntimeError("Reference execution errors exist; resolve before running the benchmark.")
    else:
        manifest = json.loads((args.out / "manifest.json").read_text(encoding="utf-8"))
        if manifest["execution_datasource_id"] != args.target_datasource:
            raise RuntimeError("Execution datasource differs from the prepared experiment")
        async with AsyncSessionLocal() as db:
            current = await inventory(db)
        if baseline_hashes != manifest["baseline_source_hashes"] or digest(current) != manifest["retrieval_metadata_hash"]:
            raise RuntimeError("Frozen baseline or retrieval metadata changed; use a new prepared experiment.")
        await iv.run(args)
        async with AsyncSessionLocal() as db:
            after = await inventory(db)
        save(args.out / "metadata-stability.json", {"unchanged": digest(after) == manifest["retrieval_metadata_hash"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["preflight", "audit", "prepare", "run"])
    parser.add_argument("--out", type=Path, default=DEFAULT)
    parser.add_argument("--pause", type=float, default=15)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--cases", default="")
    parser.add_argument("--arms", default="baseline,fixed",
                        help="Use fixed for a confirmation run; reused controls must be independently checked and labeled")
    parser.add_argument("--target-datasource", default=DS,
                        help="Saved registration for target execution; metadata/rules remain scoped to the reviewed source")
    args = parser.parse_args()
    if args.pause < 15:
        parser.error("Use at least 15 seconds between graph invocations")
    if not set(args.arms.split(",")) <= {"baseline", "fixed"} or not args.arms:
        parser.error("Arms must be baseline and/or fixed")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, filename=args.out / f"{args.mode}-runtime.log", encoding="utf-8")

    async def go():
        try:
            if args.mode == "audit":
                await audit(args.out)
            elif args.mode == "preflight":
                if not await preflight(args.out, args.target_datasource):
                    raise RuntimeError("Oracle target unavailable")
            else:
                await benchmark(args)
        finally:
            await engine.dispose()
    asyncio.run(go())


if __name__ == "__main__":
    main()
