"""Capture real context assembly without substituting any pipeline component.

Run from api/: .venv/Scripts/python.exe -X utf8 -m eval.context_audit_live
The default cohort is 12 natural configuration runs and three labelled probes.
Raw evidence is append-only per attempt; failed attempts remain alongside reruns.
Factory callbacks capture visible application messages, never hidden reasoning.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import dataclasses
from datetime import datetime, timezone
import functools
import hashlib
import importlib
import inspect
import json
import logging
from pathlib import Path
import subprocess
import sys
import time
import uuid

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.embeddings import Embeddings
from sqlalchemy import text

from app.core import llm_factory
from app.core.config import settings
from app.db.session import AsyncSessionLocal, engine
from app.modules.nl_query.intent import diagnostics

ROOT = Path(__file__).resolve().parents[2]
ACTIVE = contextvars.ContextVar("context_audit_attempt", default=None)
OUT: Path | None = None
SECRET = {"db", "db_config", "config", "password", "credentials", "api_key", "q_vec_str"}
FIELDS = ["intent_classifier_mode", "conversational_gate_enabled", "code_domain_grounding_enabled",
          "intent_model", "intent_prefer_local", "query_requirements_mode", "query_requirements_planner_enabled",
          "query_definitions_max_chars", "result_judge_enabled", "result_judge_model_override",
          "result_judge_threshold", "result_judge_max_retries", "result_judge_timeout_seconds", "result_judge_max_tokens",
          "few_shot_enabled", "known_mistakes_enabled", "ddl_column_pruning_enabled",
          "ddl_column_match_budget", "ddl_column_min_table_columns", "ddl_column_annotation_max_chars",
          "ddl_table_prose_max_chars", "semantic_critic_enabled", "semantic_critic_model_override",
          "semantic_critic_reasoning_effort", "semantic_critic_max_tokens", "semantic_critic_timeout_seconds",
          "critic_schema_context_chars", "critic_fail_final_action", "critic_persist_mistakes_enabled",
          "query_rules_max_chars", "retrieval_plan_mode", "retrieval_plan_critic_enabled",
          "retrieval_sufficiency_enabled", "retrieval_hierarchical_fusion_enabled",
          "retrieval_graph_first_enabled", "retrieval_selective_context_enabled",
          "retrieval_model_first_enabled", "sql_prompt_layout",
          "retrieval_table_top_k",
          "nl_query_statement_timeout_seconds", "nl_query_max_result_rows"]


def clean(v):
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if dataclasses.is_dataclass(v):
        return clean(dataclasses.asdict(v))
    if hasattr(v, "model_dump"):
        return clean(v.model_dump())
    if isinstance(v, dict):
        return {str(k): clean(x) for k, x in v.items() if str(k) not in SECRET}
    if isinstance(v, (list, tuple, set)):
        return [clean(x) for x in v]
    if isinstance(v, (datetime, uuid.UUID)):
        return str(v)
    if hasattr(v, "type") and hasattr(v, "content"):
        return {"role": v.type, "content": clean(v.content)}
    return str(v) if type(v).__module__ in ("decimal", "datetime") else {"type": type(v).__name__}


def write_json(path, data):
    path.write_text(json.dumps(clean(data), ensure_ascii=False, indent=2), encoding="utf-8")


def event(kind, **data):
    ctx = ACTIVE.get()
    if OUT is None or ctx is None:
        return
    record = {"timestamp": datetime.now(timezone.utc).isoformat(), "event": kind, **ctx, **clean(data)}
    with (OUT / ctx["report_id"] / f'attempt-{ctx["attempt"]:02d}' / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


class Capture(AsyncCallbackHandler):
    def __init__(self, attribution):
        self.attribution = attribution

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        params = kwargs.get("invocation_params") or {}
        event("chat_request", call_id=str(run_id), node=(diagnostics._CONTEXT.get() or {}).get("node"),
              **self.attribution, messages=[[{"role": {"human": "user", "ai": "assistant"}.get(m.type, m.type),
                                            "content": m.content} for m in batch] for batch in messages],
              parameters={k: params[k] for k in ("model", "model_name", "temperature", "max_tokens", "num_predict",
                                                   "reasoning_effort", "seed", "format", "stop") if k in params})

    async def on_llm_end(self, response, *, run_id, **kwargs):
        outputs = [getattr(g, "message", None).content if getattr(g, "message", None) else getattr(g, "text", "")
                   for batch in response.generations for g in batch]
        metadata = []
        for batch in response.generations:
            for generation in batch:
                message = getattr(generation, "message", None)
                response_meta = getattr(message, "response_metadata", None) or {}
                metadata.append({"response": {k: response_meta[k] for k in (
                    "finish_reason", "model_name", "model_provider", "token_usage", "id") if k in response_meta},
                    "usage": getattr(message, "usage_metadata", None)})
        event("chat_response", call_id=str(run_id), outputs=outputs,
              usage=(response.llm_output or {}).get("token_usage"), metadata=metadata)

    async def on_llm_error(self, error, *, run_id, **kwargs):
        event("chat_error", call_id=str(run_id), **diagnostics.error_details(error))


class CaptureEmbeddings(Embeddings):
    def __init__(self, real):
        self.real = real

    def embed_documents(self, texts):
        return self.real.embed_documents(texts)

    def embed_query(self, text):
        return self.real.embed_query(text)

    async def _call(self, operation, inputs):
        call_id = str(uuid.uuid4())
        event("embedding_request", call_id=call_id, operation=operation, inputs=inputs,
              node=(diagnostics._CONTEXT.get() or {}).get("node"), model=getattr(self.real, "model", None))
        try:
            result = await (self.real.aembed_query(inputs[0]) if operation == "query" else self.real.aembed_documents(inputs))
            vectors = [result] if operation == "query" else result
            event("embedding_response", call_id=call_id, count=len(vectors), dimensions=len(vectors[0]) if vectors else 0)
            return result
        except Exception as exc:
            event("embedding_error", call_id=call_id, **diagnostics.error_details(exc))
            raise

    async def aembed_documents(self, texts):
        return await self._call("documents", texts)

    async def aembed_query(self, text):
        return await self._call("query", [text])


def instrument():
    # Install before consumers bind imports. Wrappers return the original values.
    real_chat, real_embed = llm_factory.get_chat, llm_factory.get_embeddings

    async def chat(**kwargs):
        event("model_resolution_request", inputs={k:v for k,v in kwargs.items() if k not in SECRET})
        try:
            model = await real_chat(**kwargs)
        except Exception as exc:
            event("model_resolution_error", **diagnostics.error_details(exc))
            raise
        model.callbacks = [*(model.callbacks or []), Capture({"purpose": kwargs.get("purpose"),
            "model": getattr(model, "model_name", None) or getattr(model, "model", None), "client": type(model).__name__})]
        return model

    async def embed(**kwargs):
        return CaptureEmbeddings(await real_embed(**kwargs))

    llm_factory.get_chat, llm_factory.get_embeddings = chat, embed

    def wrap(module_name, name):
        module = importlib.import_module(module_name)
        real = getattr(module, name)
        sig = inspect.signature(real)

        def inputs(args, kwargs):
            bound = dict(sig.bind_partial(*args, **kwargs).arguments)
            # Runtime config contains credentials, and vectors are not useful evidence.
            return clean({k: v for k, v in bound.items() if k not in SECRET})

        if inspect.iscoroutinefunction(real):
            @functools.wraps(real)
            async def wrapped(*args, **kwargs):
                start = time.perf_counter()
                given = inputs(args, kwargs)
                try:
                    result = await real(*args, **kwargs)
                    event("component", component=module_name + "." + name, inputs=given,
                          output=result, duration_ms=round((time.perf_counter()-start)*1000))
                    return result
                except Exception as exc:
                    event("component_error", component=module_name + "." + name, inputs=given,
                          **diagnostics.error_details(exc))
                    raise
        else:
            @functools.wraps(real)
            def wrapped(*args, **kwargs):
                result = real(*args, **kwargs)
                event("component", component=module_name + "." + name, inputs=inputs(args, kwargs), output=result)
                return result
        setattr(module, name, wrapped)

    base = "app.modules.nl_query."
    for module, names in [
        ("app.modules.code_domains.rendering", ["select_values_for_prompt", "render_code_domain_block", "render_resolved_terms_block"]),
        ("app.modules.code_domains.retrieval", ["ground_question"]),
    ]:
        for name in names:
            wrap(module, name)
    for module, names in [
        ("knowledge_base.few_shot", ["_format_examples", "fetch_few_shot_examples"]),
        ("knowledge_base.known_mistakes", ["_select_for_prompt", "_fetch_confirmed_findings", "fetch_known_mistakes"]),
        ("code_grounding", ["select_domains", "build_grounding_block", "grounding_for_question"]),
        ("column_pruner", ["select_ddl_columns"]),
        ("dialect", ["load_dialect"]),
        ("context_builder", ["_column_detail_targets", "_deep_column_annotation", "build_schema_context"]),
    ]:
        for name in names:
            wrap(base + module, name)

    graph = importlib.import_module(base + "agent.graph")
    real_traced = graph._traced

    def traced(name, fn):
        async def captured(state, config):
            start = time.perf_counter()
            event("node_start", node=name, inputs={k: state.get(k) for k in (
                "question", "effective_question", "selected_tables", "generated_sql", "retry_count",
                "exec_retry_count", "critic_retry_count", "grounded_semantic_contract", "retrieval_options")})
            try:
                result = await fn(state, config)
                event("node_end", node=name, output=result, duration_ms=round((time.perf_counter()-start)*1000))
                return result
            except BaseException as exc:
                event("node_error", node=name, **diagnostics.error_details(exc))
                raise
        return real_traced(name, captured)

    graph._traced = traced
    graph._COMPILED_GRAPH = None
    # A reviewer can fail during model resolution, before any callback sees a
    # message. Observe its final Python return to retain the prompt it actually
    # assembled; explicitly distinguish assembly from transmission to a model.
    previous_profile = sys.getprofile()

    def profile(frame, kind, value):
        if kind == "return" and frame.f_code.co_name == "_review" and frame.f_code.co_filename.endswith("semantic_critic.py"):
            if isinstance(value, tuple) and len(value) == 3:
                local = frame.f_locals
                event("critic_assembled_review", prompt=local.get("prompt"), verdict=value[0],
                      contract_enabled=local.get("contract_enabled"), grounded_contract=local.get("grounded_contract"),
                      schema_context=local.get("schema_text"), dropped_tables=local.get("dropped"),
                      note="Actual local variables at review return; assembly alone does not mean a model received this prompt")
        if previous_profile is not None:
            previous_profile(frame, kind, value)

    sys.setprofile(profile)
    return graph


async def snapshot(db, ds):
    """Only context-bearing tables; never datasource/model credentials or vectors."""
    output = {}
    tables = ["table_annotations", "column_annotations", "table_relationships", "m3_code_domains",
              "m3_code_lookup_sources", "m3_query_rules", "datasource_dialects", "nl_query_examples", "m3_known_mistakes"]
    for table in tables:
        async with db.begin_nested():
            try:
                result = await db.execute(text(f'SELECT * FROM {table} WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t'),
                                          {"d": ds, "t": "InsightX"})
                output[table] = [dict(r) for r in result.mappings()]
            except Exception as exc:
                output[table] = {"unavailable": type(exc).__name__}
    result = await db.execute(text('''SELECT id,question,executed_sql,generated_sql,error_message,error_kind,is_correct,created_at
        FROM nl_query_history WHERE datasource_id=CAST(:d AS uuid) AND tenant_id=:t AND schema_name='ORBHRM'
        ORDER BY created_at DESC,id DESC LIMIT 500'''), {"d": ds, "t": "InsightX"})
    output["nl_query_history"] = [dict(r) for r in result.mappings()]
    return clean(output)


def cohort():
    from eval.datasets.orbhrm_golden import GOLDEN_CASES
    gold = {c["id"]: c for c in GOLDEN_CASES}
    ids = ["H01", "H02", "H03", "H04", "H08", "H09", "H13", "H15", "H16", "H21", "H69", "H70"]
    cases = [{"report_id": f"E{i:02d}", "gold_id": key, "arm": "runtime", "overrides": {}, **gold[key]}
             for i, key in enumerate(ids, 1)]
    for i, key, overrides in [(13, "H02", {"ddl_column_pruning_enabled": True}),
                              (14, "H13", {"ddl_column_pruning_enabled": True}),
                              (15, "H04", {"code_domain_grounding_enabled": True})]:
        cases.append({"report_id": f"E{i:02d}", "gold_id": key, "arm": "process-only feature probe",
                      "overrides": overrides, **gold[key]})
    return cases


async def main():
    global OUT
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(ROOT / "artifacts" / "context-audit-live-2026-10-23"))
    ap.add_argument("--datasource", default="162fe678-d864-4e4e-bf65-ce8fdf885782")
    ap.add_argument("--cases", default="")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--attempts", type=int, default=5)
    ap.add_argument("--pause", type=int, default=15)
    ap.add_argument("--rerun-completed", action="store_true", help="Keep prior evidence and add another live attempt")
    ap.add_argument("--hierarchical-probes", action="store_true", help="Enable fusion/graph/selective context in E13-E15 only")
    ap.add_argument("--settings-json", help="Explicit process-only whitelisted settings for a new experiment")
    args = ap.parse_args()
    if args.settings_json:
        overrides = json.loads(Path(args.settings_json).read_text(encoding="utf-8"))
        if set(overrides) - set(FIELDS):
            raise ValueError("Experiment settings include a non-whitelisted field")
        for key, value in overrides.items():
            setattr(settings, key, value)
    OUT = Path(args.out).resolve()
    OUT.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=OUT / "pipeline.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", encoding="utf-8")
    # Diagnostics are the only global configuration changes for natural runs.
    settings.intent_diagnostics_enabled = True
    settings.intent_diagnostics_capture_text = True
    settings.intent_diagnostics_max_text_chars = 2_000_000
    settings.intent_diagnostics_max_bytes = 100_000_000
    settings.intent_diagnostics_dir = str(OUT / "diagnostics")
    baseline = {k: getattr(settings, k, None) for k in FIELDS}
    graph = instrument()
    from app.modules.datasources.service import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql
    from app.modules.nl_query.service import _initial_state
    from app.modules.nl_query.sql_validator import validate_sql, qualify_oracle_tables
    import sqlglot
    from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
    from eval.matcher import compare_results
    from eval.era_hr_benchmark import _hash, _column_digests

    cases = cohort()
    if args.hierarchical_probes:
        for case in cases:
            if case["report_id"] in {"E13", "E14", "E15"}:
                case["overrides"].update(retrieval_hierarchical_fusion_enabled=True,
                    retrieval_graph_first_enabled=True, retrieval_selective_context_enabled=True)
    wanted = set(args.cases.split(",")) if args.cases else {c["report_id"] for c in cases}
    if not wanted <= {c["report_id"] for c in cases}:
        raise ValueError("Unknown report id")
    if not (OUT / "manifest.json").exists():
        async with AsyncSessionLocal() as db:
            inventory = await snapshot(db, args.datasource)
            write_json(OUT / "metadata-before.json", inventory)
            cfg = await get_datasource_runtime_config(args.datasource, "InsightX", db)
            cfg["schema_name"] = "ORBHRM"
            ping = await execute_sql(cfg, "SELECT COUNT(*) AS employee_count FROM ORBHRM.PYEMPMAS")
        sources = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                   for folder in (ROOT/"api/app", ROOT/"api/eval") for p in folder.rglob("*.py")}
        write_json(OUT / "manifest.json", {"created_utc": datetime.now(timezone.utc).isoformat(),
            "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
            "datasource_id": args.datasource, "schema": "ORBHRM", "tenant": "InsightX", "settings": baseline,
            "cases": cases, "source_hashes": sources, "preflight": ping,
            "boundary": "Real compiled application graph and live tenant models/metadata/Oracle; bypasses HTTP/auth/UI. "
                        "Unrestricted table scope, no sensitive-data clearance. No mock responses, no injected SQL faults. "
                        "No query/chat history inserts; normal model usage accounting can write. "
                        "Reference SQL never enters graph state. Probes change only explicitly recorded in-process flags."})

    for case in cases:
        rid = case["report_id"]
        if rid not in wanted:
            continue
        case_dir = OUT / rid
        case_dir.mkdir(exist_ok=True)
        result_path = case_dir / "result.json"
        if not args.rerun_completed and result_path.exists() and json.loads(result_path.read_text(encoding="utf-8")).get("completed"):
            print(rid, "already completed", flush=True)
            continue
        for k, value in baseline.items():
            if hasattr(settings, k):
                setattr(settings, k, value)
        for k, value in case["overrides"].items():
            setattr(settings, k, value)
        existing = [int(p.name.split("-")[-1]) for p in case_dir.glob("attempt-*") if p.is_dir()]
        start_attempt = max(existing, default=0)+1
        completed = False
        for attempt in range(start_attempt, start_attempt + args.attempts):
            attempt_dir = case_dir / f"attempt-{attempt:02d}"
            attempt_dir.mkdir()
            token = ACTIVE.set({"report_id": rid, "attempt": attempt})
            print(f"START {rid} {case['gold_id']} attempt={attempt} {case['arm']}: {case['question']}", flush=True)
            record = {"report_id": rid, "gold_id": case["gold_id"], "question": case["question"],
                "reference_sql": case["golden_sql"], "reference_tags": case["tags"], "reference_note": case.get("note"),
                "arm": case["arm"], "overrides": case["overrides"], "attempt": attempt,
                "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "source_hashes": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in (ROOT/"api/app").rglob("*.py")},
                "settings": {k: getattr(settings,k,None) for k in FIELDS}, "started_utc": datetime.now(timezone.utc).isoformat()}
            started = time.perf_counter()
            try:
                async with AsyncSessionLocal() as db:
                    cfg = await get_datasource_runtime_config(args.datasource, "InsightX", db)
                    cfg["schema_name"] = "ORBHRM"
                    safety = validate_sql(case["golden_sql"], "oracle")
                    if not safety.is_valid:
                        raise ValueError(f"Reference refused: {safety}")
                    # Native references use unquoted Oracle identifiers. Normalize
                    # only this side, before the executor's identifier quoting;
                    # candidate SQL must follow the real pipeline unchanged.
                    reference_sql = normalize_identifiers(sqlglot.parse_one(case["golden_sql"], read="oracle"),
                                                          dialect="oracle").sql(dialect="oracle")
                    reference_sql = qualify_oracle_tables(reference_sql, "ORBHRM", [])
                    record["reference_execution_input"] = reference_sql
                    ref = await execute_sql(cfg, reference_sql, max_rows=10001)
                    write_json(attempt_dir / "reference-result.json", ref)
                    state = _initial_state(args.datasource, "ORBHRM", case["question"], "InsightX",
                                           "context-audit-live", allowed_tables=None)
                    record["diagnostic_id"] = state["intent_diagnostic_id"]
                    with diagnostics.diagnostic_scope(diagnostic_id=state["intent_diagnostic_id"]):
                        final = await asyncio.wait_for(graph.get_graph().ainvoke(state,
                            config={"configurable": {"db": db}, "recursion_limit": 80}), timeout=args.timeout)
                    write_json(attempt_dir / "state.json", final)
                    nodes = [json.loads(line) for line in (attempt_dir/"events.jsonl").read_text(encoding="utf-8").splitlines()]
                    reached = [e["node"] for e in nodes if e["event"] == "node_end"]
                    error = final.get("error_message")
                    completed = not error and "sql_executor" in reached and "result_analyzer" in reached and bool(final.get("generated_sql"))
                    gen = {"columns": final.get("columns") or [], "rows": final.get("rows") or []}
                    match = compare_results(ref["rows"], gen["rows"], case["golden_sql"])
                    record.update(completed=completed, generated_sql=final.get("generated_sql"), error=error,
                        nodes=reached, selected_tables=final.get("selected_tables"),
                        critic_verdict=final.get("critic_verdict"), critic_issues=final.get("critic_issues"),
                        reference_result={"columns": ref["columns"], "row_count":len(ref["rows"]),"hash":_hash(ref),"column_digests":_column_digests(ref)},
                        generated_result={"columns":gen["columns"],"row_count":len(gen["rows"]),"hash":_hash(gen),"column_digests":_column_digests(gen)},
                        comparison=match)
            except Exception as exc:
                record.update(completed=False, **diagnostics.error_details(exc))
                event("attempt_error", **diagnostics.error_details(exc))
            finally:
                # Transaction cleanup can fail after the executor/analyzer
                # returned. The exception record, not a stale local True,
                # decides whether another complete pipeline must be started.
                completed = bool(record.get("completed"))
                record["duration_ms"] = round((time.perf_counter()-started)*1000)
                record["finished_utc"] = datetime.now(timezone.utc).isoformat()
                write_json(attempt_dir / "attempt.json", record)
                write_json(result_path, record)
                ACTIVE.reset(token)
            print(f"END {rid} attempt={attempt} completed={record.get('completed')} duration={record['duration_ms']/1000:.1f}s error={record.get('error') or record.get('error_message') or ''}", flush=True)
            if completed:
                break
            await asyncio.sleep(args.pause)
        if not completed:
            print(f"INCOMPLETE {rid}: retained all attempts; resume this report after diagnosing evidence", flush=True)
        await asyncio.sleep(args.pause)
    async with AsyncSessionLocal() as db:
        write_json(OUT / "metadata-after.json", await snapshot(db, args.datasource))
    await engine.dispose()
    print("CAPTURE FINISHED", str(OUT), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
