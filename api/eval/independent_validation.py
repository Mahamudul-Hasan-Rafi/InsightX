"""Paced paired validation of Word-suite cases without shared dialect updates.

The treatment is the current frozen datasource notes versus EMPTY notes in
generation/review. All other current code, relationships and runtime flags stay
in place. This is an incremental rules ablation, not a historical rollback.
Run prepare first; reference SQL and policy alternatives are frozen before LLMs.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import random
import re
import time
import uuid

from langchain_core.callbacks import AsyncCallbackHandler
from sqlalchemy import text
import sqlglot
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from app.core import llm_factory
from app.core.config import settings
from app.db.session import AsyncSessionLocal, engine
from app.modules.nl_query import dialect
from app.modules.nl_query.intent import diagnostics

ROOT = Path(__file__).resolve().parents[2]
DS = "4a969ece-60be-44fd-a011-3d388d3dabc5"
TENANT, SCHEMA = "InsightX", "ORBHRM"
ACTIVE = contextvars.ContextVar("independent_validation", default=None)
OUT: Path | None = None
ARM = "current"
FROZEN_NOTES = dialect.EMPTY
REAL_CHAT = llm_factory.get_chat
REAL_DIALECT = dialect.load_dialect
SELECTED = [1,2,3,4,5,6,7,8,9,11,12,14,15,16,18,21,22,23,25,26,27,29,30,31,32,33,34,38]


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def event(item):
    item = {"timestamp": datetime.now(timezone.utc).isoformat(), "trial": ACTIVE.get(), **item}
    with (OUT / "model-calls.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")


class Capture(AsyncCallbackHandler):
    def __init__(self, attribution):
        self.attribution = attribution

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        p = kwargs.get("invocation_params") or {}
        event({"event": "request", "call_id": str(run_id), "node": diagnostics._CONTEXT.get().get("node"),
               **self.attribution, "messages": [[{"role": m.type, "content": m.content} for m in b] for b in messages],
               "parameters": {k: p[k] for k in ("model","temperature","max_tokens","reasoning_effort") if k in p}})

    async def on_llm_end(self, response, *, run_id, **kwargs):
        answers = []
        for batch in response.generations:
            for g in batch:
                m = getattr(g, "message", None)
                answers.append({"content": getattr(m,"content",None) if m else g.text,
                                "usage": getattr(m,"usage_metadata",None),
                                "metadata": {k:v for k,v in (getattr(m,"response_metadata",{}) or {}).items()
                                             if k in ("token_usage","model_name","finish_reason","system_fingerprint")}})
        event({"event":"response","call_id":str(run_id),**self.attribution,"answers":answers})

    async def on_llm_error(self, error, *, run_id, **kwargs):
        event({"event":"error","call_id":str(run_id),**self.attribution,
               "error_type":type(error).__name__,"error":str(error)})


async def captured_chat(**kwargs):
    model = await REAL_CHAT(**kwargs)
    model.callbacks = [*(model.callbacks or []), Capture({"purpose":kwargs.get("purpose"),
        "model":getattr(model,"model_name",None) or getattr(model,"model",None),"client":type(model).__name__})]
    return model


async def local_dialect(**kwargs):
    return FROZEN_NOTES if ARM == "current" else dialect.EMPTY


# Bind instrumentation before importing graph consumers. No model/SQL generation
# behavior is replaced; only the experimental dialect treatment changes.
llm_factory.get_chat = captured_chat
dialect.load_dialect = local_dialect

from app.modules.datasources.service import get_datasource_runtime_config  # noqa: E402
from app.modules.nl_query.agent.graph import get_graph  # noqa: E402
from app.modules.nl_query.service import _initial_state  # noqa: E402
from app.modules.nl_query.executors import get_executor  # noqa: E402
from app.modules.nl_query.sql_validator import qualify_oracle_tables, validate_sql  # noqa: E402
from eval import matcher  # noqa: E402


def hashes():
    paths = [p for folder in (ROOT/"api/app", ROOT/"api/eval") for p in folder.rglob("*.py")]
    return {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}


async def execute(cfg, sql, *, reference=False):
    # The suite is input data, never authority to execute writes or procedures.
    checked = validate_sql(sql, engine="oracle")
    if not checked.is_valid:
        raise ValueError(checked.error)
    if reference:
        # Native reference SQL needs Oracle's unquoted-name semantics before
        # the application's quoting pass (e.g. unquoted dual means DUAL).
        # Candidates already ran through that application path: normalizing
        # them can uppercase alias definitions while leaving quoted lowercase
        # references unchanged. Q27 demonstrated that false measurement error.
        sql = normalize_identifiers(sqlglot.parse_one(sql, read="oracle"), dialect="oracle").sql(dialect="oracle")
        sql = qualify_oracle_tables(sql, SCHEMA, [])
    result = await get_executor("oracle").execute(config=cfg, sql=sql, max_rows=10001)
    return {"columns":list(result.columns),"rows":[[matcher.normalize_value(v) for v in r] for r in result.rows],"sql":sql,"error":""}


def policy_reference(c):
    """Predeclared alternatives, not corrections made after seeing generations."""
    q = int(c["id"][1:])
    d = "ORBHRM.PYLEVDTL"
    if q == 9:
        return (f"SELECT PYEMPCDE,COUNT(*) N FROM {d} WHERE PYCOMCDE='200' AND PYLEVSTS IN ('APR','CLO') AND PYAPPDTE>=DATE '2022-01-01' AND PYAPPDTE<DATE '2023-01-01' GROUP BY PYEMPCDE ORDER BY N DESC FETCH FIRST 1 ROW ONLY",
                "Current owner-approved leave source/status; document uses legacy PYLEVAPR. Top-one ties remain an interpretation limitation.")
    if q == 18:
        return ("SELECT c.PYCODDES,COUNT(*) FROM ORBHRM.ABSENT_APPROVAL_APPLICATION a JOIN ORBHRM.PYEMPMAS e ON e.PYCOMCDE=a.COMPANY_CODE AND e.PYEMPCDE=a.EMPLOYEE_CODE JOIN ORBHRM.PYCODMAS c ON c.PYCOMCDE='999' AND c.PYHDRCDE='CT' AND c.PYHDRCDE||c.PYSOFCDE=e.PYCATCDE WHERE a.APPLY_STATUS='APR' AND a.COMPANY_CODE='200' GROUP BY c.PYCODDES",
                "Same document population and measure; decode category as current rules request.")
    if q == 21:
        return (f"SELECT c.PYCODDES,COUNT(*) FROM {d} f LEFT JOIN ORBHRM.PYCODMAS c ON c.PYCOMCDE='999' AND c.PYHDRCDE='DV' AND c.PYHDRCDE||c.PYSOFCDE=f.PYDEPCDE WHERE f.PYCOMCDE='200' AND f.PYLEVSTS IN ('APR','CLO') AND f.PYAPPDTE>=DATE '2022-01-01' AND f.PYAPPDTE<DATE '2023-01-01' GROUP BY c.PYCODDES",
                "Current approval definition and division labels; retains document company-200 scope.")
    if q == 23:
        return ("SELECT x.ACTVDESC,e.PYEMPNAM,c.PYCODDES FROM ORBHRM.PYEXTCUR x JOIN ORBHRM.PYEMPMAS e ON e.PYCOMCDE=x.COMPCODE AND e.PYEMPCDE=x.EMPLCODE LEFT JOIN ORBHRM.PYCODMAS c ON c.PYCOMCDE='999' AND c.PYHDRCDE='DG' AND c.PYHDRCDE||c.PYSOFCDE=e.PYDESCDE WHERE x.COMPCODE='200' AND x.ACTVCODE LIKE 'LG%'",
                "Decode current designation; preserves language source and population.")
    if q == 32:
        return (f"SELECT NVL(c.PYCODDES,'UNCLASSIFIED'),COUNT(*),ROUND(AVG(f.PYFRMDTE-f.PYAPPDTE),1) FROM {d} f LEFT JOIN ORBHRM.PYCODMAS c ON c.PYCOMCDE='999' AND c.PYHDRCDE='LV' AND c.PYHDRCDE||c.PYSOFCDE=f.PYLEVCDE WHERE f.PYCOMCDE='200' AND f.PYLEVSTS IN ('APR','CLO') GROUP BY NVL(c.PYCODDES,'UNCLASSIFIED')",
                "Canonical leave labels plus unclassified group; approved APR/CLO; start minus application for advance notice. Document uses inconsistent legacy type and reverses date subtraction.")
    if q == 34:
        return ("SELECT COUNT(*) FROM ORBHRM.PYEMPMAS WHERE PYCOMCDE='200' AND PYSTATUS='ST001'",
                "Current-headcount convention explicitly defined by current datasource rules; document uses PYDOPPRO flag.")
    if q == 38:
        return ("SELECT c.PYCODDES,COUNT(*) FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c ON c.PYCOMCDE='999' AND c.PYHDRCDE='SX' AND c.PYSOFCDE=e.PYEMPSEX WHERE e.PYCOMCDE='200' GROUP BY c.PYCODDES",
                "Current rules prohibit adding active-only filter to breakdowns and require labels; document uses an active-population flag and raw sex codes. Population is ambiguous.")
    return None


async def prepare(args):
    if (OUT/"trials.jsonl").exists():
        raise RuntimeError("Completed/live trial evidence exists; prepare a new --out directory")
    cases = json.loads((OUT/"document-cases.json").read_text(encoding="utf-8"))
    cases = [c for c in cases if int(c["id"][1:]) in SELECTED]
    assert len(cases)==28
    async with AsyncSessionLocal() as db:
        cfg = await get_datasource_runtime_config(DS,TENANT,db)
        cfg["schema_name"] = SCHEMA
        notes = await REAL_DIALECT(datasource_id=DS,schema_name=SCHEMA,tenant_id=TENANT,db=db)
        config = (await db.execute(text("SELECT use_cloud,provider_sql,provider_narrative,provider_embed,openrouter_sql_model,openrouter_narrative_model,ollama_embed_model FROM tenant_model_config WHERE tenant_id=:tid"),{"tid":TENANT})).mappings().one()
        rel = (await db.execute(text("SELECT from_table,from_column,to_table,to_column,join_condition,join_rule FROM table_relationships WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tid AND UPPER(schema_name)='ORBHRM' ORDER BY from_table,from_column,to_table,to_column"),{"ds":DS,"tid":TENANT})).mappings().all()
        examples = (await db.execute(text("SELECT question,example_sql FROM nl_query_examples WHERE datasource_id=CAST(:ds AS uuid) AND tenant_id=:tid AND schema_name=:sc"),{"ds":DS,"tid":TENANT,"sc":SCHEMA})).mappings().all()
    manifest = {"prepared_at":datetime.now(timezone.utc).isoformat(),"source_hashes":hashes(),"model_config":dict(config),
                "target":{k:cfg[k] for k in ("host","port","database")},"datasource_id":DS,"tenant_id":TENANT,
                "dialect":asdict(notes),"relationship_hash":hashlib.sha256(json.dumps([dict(r) for r in rel],sort_keys=True,default=str).encode()).hexdigest(),
                "relationships":[dict(r) for r in rel],"curated_examples":[dict(r) for r in examples],
                "settings":{k:getattr(settings,k) for k in ("sql_prompt_layout","semantic_critic_enabled","semantic_critic_timeout_seconds","ddl_column_pruning_enabled","code_domain_grounding_enabled","nl_query_max_result_rows")},
                "design":"28 Word-suite cases, process-only current vs no_rules, seeded balanced arm order, 15-second minimum pause before every graph invocation; no history persistence. Incremental prose ablation, not historical rollback."}
    write_json(OUT/"manifest.json",manifest)
    for c in cases:
        c.pop("source_block",None)
        for name,sql in [("document",c["reference_sql"])]:
            try:c[name]=await execute(cfg,sql,reference=True)
            except Exception as exc:c[name]={"sql":sql,"error":str(exc),"columns":[],"rows":[]}
        alt=policy_reference(c)
        if alt:
            try:c["policy"]=await execute(cfg,alt[0],reference=True)
            except Exception as exc:c["policy"]={"sql":alt[0],"error":str(exc),"columns":[],"rows":[]}
            c["policy_note"]=alt[1]
        print(c["id"],"reference rows",len(c["document"]["rows"]),"error",c["document"]["error"][:120],flush=True)
        write_json(OUT/"prepared-cases.json",cases)
    print("Prepared",len(cases),"cases",flush=True)


def score(reference, actual, sql):
    if reference.get("error"):return {"outcome":"ERROR_REFERENCE","detail":reference["error"]}
    if actual.get("error"):return {"outcome":"FAIL_PIPELINE","detail":actual["error"]}
    r=matcher.compare_results(reference["rows"],actual["rows"],sql)
    result=asdict(r)
    # Missing requested values are not silently accepted as a projection.
    result["strict_pass"] = r.outcome == matcher.PASS
    result["lenient_pass"] = r.outcome in (matcher.PASS,getattr(matcher,"PASS_COLUMN_SUBSET",""))
    result["both_empty"] = not reference["rows"] and not actual["rows"]
    return result


async def run(args):
    global ARM,FROZEN_NOTES
    manifest=json.loads((OUT/"manifest.json").read_text(encoding="utf-8"))
    if hashes()!=manifest["source_hashes"]:raise RuntimeError("Source changed after preparation; review and re-prepare before testing")
    FROZEN_NOTES=dialect.DialectNotes(**manifest["dialect"])
    settings.intent_diagnostics_enabled=True
    settings.intent_diagnostics_capture_text=True
    settings.intent_diagnostics_dir=str(OUT/"diagnostics")
    settings.intent_diagnostics_max_text_chars=2_000_000
    settings.intent_diagnostics_max_bytes=100_000_000
    cases=json.loads((OUT/"prepared-cases.json").read_text(encoding="utf-8"))
    if args.cases:cases=[c for c in cases if c["id"] in args.cases.split(",")]
    arms=args.arms.split(",")
    randomizer=random.Random(20261019)
    completed=set()
    results_path=OUT/"trials.jsonl"
    if results_path.exists():completed={r["trial"] for r in map(json.loads,results_path.read_text(encoding="utf-8").splitlines())}
    async with AsyncSessionLocal() as db:
        cfg=await get_datasource_runtime_config(DS,TENANT,db);cfg["schema_name"]=SCHEMA
    for index,c in enumerate(cases):
        order=list(arms);randomizer.shuffle(order)
        for repeat in range(1,args.repeat+1):
            for arm in order:
                trial=f'{c["id"]}-{arm}-r{repeat}'
                if trial in completed:continue
                ARM=arm
                print(f'PAUSE {args.pause}s | {trial} | {c["question"]}',flush=True)
                await asyncio.sleep(args.pause)
                ACTIVE.set(trial)
                state=_initial_state(DS,SCHEMA,c["question"],TENANT,"independent-eval",allowed_tables=None)
                started=time.perf_counter();error=""
                try:
                    async with AsyncSessionLocal() as db:
                        async with asyncio.timeout(args.timeout):
                            out=await get_graph().ainvoke(state,config={"configurable":{"db":db}})
                    error=out.get("error_message") or out.get("execution_error") or ""
                except Exception as exc:
                    out={};error=f'{type(exc).__name__}: {exc}'
                sql=out.get("generated_sql","")
                accepted=bool(sql.strip()) and not error and bool(out.get("safety_passed")) and bool(out.get("syntax_passed"))
                if accepted:
                    try:actual=await execute(cfg,sql)
                    except Exception as exc:actual={"columns":[],"rows":[],"error":str(exc)}
                else:actual={"columns":[],"rows":[],"error":error or out.get("clarification_question") or out.get("narrative") or "No accepted SQL"}
                record={"trial":trial,"case_id":c["id"],"arm":arm,"repeat":repeat,"question":c["question"],
                        "elapsed_s":round(time.perf_counter()-started,3),"diagnostic_id":out.get("intent_diagnostic_id",state["intent_diagnostic_id"]),
                        "sql":sql,"accepted":accepted,"actual":actual,"document_score":score(c["document"],actual,c["reference_sql"]),
                        "state":{k:out.get(k) for k in ("route","relation","effective_question","selected_tables","retry_count","exec_retry_count","empty_join_retry_count","critic_verdict","critic_issues","critic_retry_count","prompt_composition","prompt_layout","sql_model","narrative","narrative_summary","row_count","error_message")}}
                if c.get("policy"):record["policy_score"]=score(c["policy"],actual,c["policy"]["sql"])
                with results_path.open("a",encoding="utf-8") as f:f.write(json.dumps(record,ensure_ascii=False,default=str)+"\n")
                write_json(OUT/(trial+".json"),record)
                print(f'DONE {trial} | accepted={accepted} | document={record["document_score"]["outcome"]} | policy={record.get("policy_score",{}).get("outcome","same")} | {record["elapsed_s"]}s',flush=True)
                if any(x in str(actual.get("error","")).lower() for x in ("key limit exceeded","invalid_api_key","insufficient_quota","error code: 401","error code: 403")):
                    raise RuntimeError("Provider account unavailable; partial evidence saved; run stopped")
    write_json(OUT/"completion.json",{"finished_at":datetime.now(timezone.utc).isoformat(),"source_unchanged":hashes()==manifest["source_hashes"]})


def main():
    global OUT
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=["prepare","run"])
    p.add_argument("--out",type=Path,default=ROOT/"artifacts/accuracy-validation-2026-10-19")
    p.add_argument("--pause",type=float,default=15)
    p.add_argument("--timeout",type=float,default=600)
    p.add_argument("--repeat",type=int,default=1)
    p.add_argument("--arms",default="current,no_rules")
    p.add_argument("--cases",default="")
    a=p.parse_args();OUT=a.out.resolve();OUT.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(level=logging.WARNING, filename=OUT/("preflight-runtime.log" if a.mode=="prepare" else "runtime.log"), encoding="utf-8", force=True)
    async def go():
        try:await (prepare(a) if a.mode=="prepare" else run(a))
        finally:await engine.dispose()
    asyncio.run(go())


if __name__=="__main__":main()
