"""Capture complete application-level prompts during five sequential live SQL turns.

Run from api/: .venv/Scripts/python.exe -X utf8 -m eval.prompt_trace_live
Uses real tenant models, metadata, read-only datasource execution and narratives.
No chat/query-history rows are inserted. Example 5 is explicitly instrumented:
catalog-backed grounding and one invalid-column fault exercise optional paths.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import time
import uuid
import zipfile

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import text
import sqlglot
from sqlglot import exp

from app.core import llm_factory
from app.core.clearance import Clearance
from app.core.config import settings
from app.db.session import AsyncSessionLocal, engine
from app.modules.nl_query.intent import diagnostics

ROOT = Path(__file__).resolve().parents[2]
ACTIVE = contextvars.ContextVar("prompt_trace_case", default=None)
OUT = None
CALLS = []


def save_event(event):
    event = {"timestamp": datetime.now(timezone.utc).isoformat(), **event}
    CALLS.append(event)
    with (OUT / "model-calls.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")


def roles(messages):
    return [{"role": {"human": "user", "ai": "assistant"}.get(m.type, m.type),
             "content": m.content} for m in messages]


class Capture(AsyncCallbackHandler):
    """Constructor callback sees direct, streamed and repaired model invocations."""
    def __init__(self, attribution):
        self.attribution = attribution

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        context = dict(diagnostics._CONTEXT.get() or {})
        params = kwargs.get("invocation_params") or {}
        save_event({"event": "chat_request", "case": ACTIVE.get(), "call_id": str(run_id),
                    "node": context.get("node"), "diagnostic_id": context.get("diagnostic_id"),
                    **self.attribution, "messages": [roles(batch) for batch in messages],
                    "parameters": {k: params[k] for k in ("model", "model_name", "temperature",
                        "max_tokens", "num_predict", "stop", "format", "reasoning_effort") if k in params}})

    async def on_llm_end(self, response, *, run_id, **kwargs):
        # Visible response only. Never export hidden reasoning or client configuration.
        outputs = [getattr(g, "message", None).content if getattr(g, "message", None)
                   else getattr(g, "text", "") for batch in response.generations for g in batch]
        save_event({"event": "chat_response", "case": ACTIVE.get(), "call_id": str(run_id),
                    "outputs": outputs})

    async def on_llm_error(self, error, *, run_id, **kwargs):
        save_event({"event": "chat_error", "case": ACTIVE.get(), "call_id": str(run_id),
                    **diagnostics.error_details(error)})


class CaptureEmbeddings(Embeddings):
    def __init__(self, real):
        self.real = real

    def embed_documents(self, texts):
        return self.real.embed_documents(texts)

    def embed_query(self, text):
        return self.real.embed_query(text)

    async def _call(self, kind, texts):
        call_id = str(uuid.uuid4())
        save_event({"event": "embedding_request", "case": ACTIVE.get(), "call_id": call_id,
                    "node": (diagnostics._CONTEXT.get() or {}).get("node"), "operation": kind,
                    "model": getattr(self.real, "_model_name", "see run configuration"),
                    "inputs": texts, "system_message": None})
        try:
            result = await (self.real.aembed_query(texts[0]) if kind == "query"
                            else self.real.aembed_documents(texts))
            vectors = [result] if kind == "query" else result
            save_event({"event": "embedding_response", "case": ACTIVE.get(), "call_id": call_id,
                        "vectors": len(vectors), "dimensions": len(vectors[0]) if vectors else 0})
            return result
        except Exception as error:
            save_event({"event": "embedding_error", "case": ACTIVE.get(), "call_id": call_id,
                        **diagnostics.error_details(error)})
            raise

    async def aembed_documents(self, texts):
        return await self._call("documents", texts)

    async def aembed_query(self, text):
        return await self._call("query", [text])


# Patch the factory before importing consumers that bind get_chat/get_embeddings.
REAL_CHAT, REAL_EMBED = llm_factory.get_chat, llm_factory.get_embeddings


async def captured_chat(**kwargs):
    model = await REAL_CHAT(**kwargs)
    callback = Capture({"purpose": kwargs.get("purpose"),
                        "model": getattr(model, "model_name", None) or getattr(model, "model", None),
                        "client": type(model).__name__})
    model.callbacks = [*(model.callbacks or []), callback]
    return model


async def captured_embed(**kwargs):
    return CaptureEmbeddings(await REAL_EMBED(**kwargs))


llm_factory.get_chat, llm_factory.get_embeddings = captured_chat, captured_embed

from app.modules.nl_query.agent import graph as graph_module  # noqa: E402
from app.modules.nl_query import code_grounding  # noqa: E402
from app.modules.nl_query.agent.nodes.sql_executor import sql_executor_node  # noqa: E402
from app.modules.nl_query.service import _initial_state  # noqa: E402
from app.modules.glossary.service import format_glossary_context  # noqa: E402
from eval.datasets.orbhrm_golden import GOLDEN_CASES  # noqa: E402
from eval.matcher import compare_results  # noqa: E402

GOLD = {c["id"]: c for c in GOLDEN_CASES}
REAL_GENERATOR = graph_module.sql_generator_node
REAL_GROUNDING = code_grounding.grounding_for_question
PROBE_DOMAIN = None
INJECTED = set()


async def probe_grounding(**kwargs):
    if ACTIVE.get() == "E05":
        return code_grounding.build_grounding_block([PROBE_DOMAIN], kwargs["question"])
    return await REAL_GROUNDING(**kwargs)


async def probe_generator(state, config):
    result = await REAL_GENERATOR(state, config)
    if ACTIVE.get() == "E05" and "E05" not in INJECTED and result.get("generated_sql"):
        INJECTED.add("E05")
        fault = 'SELECT "TRACE_NONEXISTENT_COLUMN" FROM ORBHRM."PYLEVDTL"'
        save_event({"event": "controlled_fault", "case": "E05",
                    "reason": "Harness-only invalid identifier to exercise validation/execution retry edges",
                    "original_model_sql": result["generated_sql"], "injected_sql": fault})
        result = {**result, "generated_sql": fault}
    return result


graph_module.sql_generator_node = probe_generator
code_grounding.grounding_for_question = probe_grounding


def tables(sql):
    try:
        return sorted({t.name for t in sqlglot.parse_one(sql, read="oracle").find_all(exp.Table)})
    except Exception:
        return []


def history_after(question, result):
    return [HumanMessage(content=question), AIMessage(
        content=result.get("narrative_summary") or result.get("narrative") or "",
        additional_kwargs={"sql": result.get("generated_sql", ""), "route": result.get("route"),
            "relation": result.get("relation"), "failed": bool(result.get("error_message")),
            "has_result": bool(result.get("rows") and not result.get("error_message"))})]


def read_diagnostics(query_id):
    result = []
    for path in (OUT / "diagnostics").glob("*.jsonl*"):
        for line in path.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if item.get("diagnostic_id") == query_id:
                result.append(item)
    return result


def write_case(record):
    events = read_diagnostics(record["diagnostic_id"])
    calls = [c for c in CALLS if c.get("case") == record["id"]]
    contexts = [e for e in events if e["event"] == "sql_context"]
    content = [f'InsightX LIVE PROMPT TRACE | {record["id"]}', json.dumps(record, indent=2, default=str),
        "Natural query\n=============\n" + record["question"],
        "Expected query\n==============\n" + record["expected_sql"],
        "Generated query\n===============\n" + (record.get("generated_sql") or "No SQL produced"),
        "Context before query generation\n==============================="]
    for i, e in enumerate(contexts, 1):
        d = e["data"]
        content += [f'GENERATION ATTEMPT {i} | components={d.get("context_components")}',
                    str(d.get("prompt", "Not recorded"))]
    content += ["Tables associated\n=================\n" + json.dumps(record.get("selected_tables")),
        "Tables referenced in final SQL: " + json.dumps(tables(record.get("generated_sql", ""))),
        "Expected table association\n==========================\n" + json.dumps(tables(record["expected_sql"])),
        "ALL MODEL CALLS IN CHRONOLOGICAL ORDER\n=====================================",
        "Roles below are the actual application message roles. If no system role is present, none was supplied as a separate application message. Embedded instructions remain in the user content. Embedding calls have inputs, not chat system prompts."]
    for index, call in enumerate(calls, 1):
        content.append(f'CALL EVENT {index}: {call["event"]} | {call.get("node", "")} | '
                       f'{call.get("model", "")} | id={call.get("call_id", "")}')
        if call["event"] == "chat_request":
            content.append(json.dumps({k: v for k, v in call.items() if k != "messages"},
                                      ensure_ascii=False, indent=2, default=str))
            for batch in call["messages"]:
                if not any(m["role"] == "system" for m in batch):
                    content.append("SEPARATE SYSTEM MESSAGE: none supplied by the application")
                for number, message in enumerate(batch, 1):
                    content += [f'MESSAGE {number} | ROLE: {message["role"].upper()}',
                                message["content"] if isinstance(message["content"], str)
                                else json.dumps(message["content"], ensure_ascii=False)]
        else:
            content.append(json.dumps(call, ensure_ascii=False, indent=2, default=str))
    content += ["PIPELINE EVENTS\n===============", json.dumps(events, ensure_ascii=False, indent=2)]
    (OUT / (record["id"] + ".txt")).write_text("\n\n".join(content) + "\n", encoding="utf-8")


async def main(args):
    global OUT, PROBE_DOMAIN
    OUT = ROOT / "artifacts" / ("live-prompt-trace-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    OUT.mkdir(parents=True)
    settings.intent_diagnostics_enabled = True
    settings.intent_diagnostics_capture_text = True
    settings.intent_diagnostics_dir = str(OUT / "diagnostics")
    settings.intent_diagnostics_max_text_chars = 2_000_000
    settings.intent_diagnostics_max_bytes = 100_000_000
    tid, schema = "InsightX", "ORBHRM"
    async with AsyncSessionLocal() as db:
        ds = (await db.execute(text("SELECT id FROM datasources WHERE tenant_id=:tid AND name='HR Database' AND is_active=true"), {"tid": tid})).scalar_one()
        allowed = set((await db.execute(text("SELECT table_name FROM table_annotations WHERE datasource_id=:ds AND tenant_id=:tid AND is_stale=false"), {"ds": ds, "tid": tid})).scalars())
        config = (await db.execute(text("SELECT use_cloud,provider_sql,provider_narrative,provider_embed,openrouter_sql_model,openrouter_narrative_model,ollama_embed_model FROM tenant_model_config WHERE tenant_id=:tid"), {"tid": tid})).mappings().one()
        term = dict((await db.execute(text("SELECT keyword,long_form,description FROM glossary_terms WHERE tenant_id=:tid AND keyword='Sick Leave / Medical Leave'"), {"tid": tid})).mappings().one())
        domain = dict((await db.execute(text("SELECT d.domain_label,d.discriminator_column,d.discriminator_value,d.code_column,d.label_column,d.value_count,d.values_json,d.join_idiom,d.table_name AS lookup_table FROM m3_code_domains d JOIN m3_code_lookup_sources s ON s.id=d.source_id WHERE s.datasource_id=:ds AND d.tenant_id=:tid AND d.label_status='approved' AND d.discriminator_value='LT'"), {"ds": ds, "tid": tid})).mappings().one())
        values = domain.pop("values_json")
        PROBE_DOMAIN = {**domain, "from_table": "PYLEVDTL", "from_column": "PYLEVTYP",
            "reference_format": "code_only", "values": json.loads(values) if isinstance(values, str) else values,
            "join_idiom": 'JOIN ORBHRM."PYCODMAS" cm ON cm."PYHDRCDE" = \'LT\' AND cm."PYSOFCDE" = <referencing column>'}
    flags = {k: getattr(settings, k) for k in ("code_domain_grounding_enabled", "ddl_column_pruning_enabled", "semantic_critic_enabled", "question_resolver_enabled", "question_resolver_degrade_on_refusal", "retrieval_llm_rerank_enabled")}
    metadata = {"started_at": datetime.now(timezone.utc).isoformat(), "models": dict(config), "production_flags": flags,
        "pause_seconds_before_each_case": args.pause, "scope": "compiled graph through actual target execution, visualization and narrative; no authenticated HTTP/UI or chat persistence",
        "overrides": {"all": "complete diagnostics and constructor callbacks; no prompt truncation", "E05": "catalog-backed code-only LT lookup fixture and one invalid-column injection, isolated to this process"},
        "grounding_gap": "Production flag is off; inspected HR lookup relationships have no discriminator conditions, so merely enabling the flag does not supply a code block.",
        "source_hashes": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT / "api/app").rglob("*.py")}}
    (OUT / "run-config.json").write_text(json.dumps(metadata, indent=2, default=str), encoding="utf-8")
    q1 = GOLD["H05"]
    rank = GOLD["H14"]
    cases = [
        {"id": "E01", "question": q1["question"], "gold": q1["golden_sql"], "source": "ORBHRM golden H05"},
        {"id": "E02", "question": "And in April 2023?", "parent": "E01", "gold": q1["golden_sql"].replace("2023-05-01", "2023-04-01").replace("2023-06-01", "2023-05-01"), "source": "H05 adapted to April; same measure"},
        {"id": "E03", "question": rank["question"], "gold": rank["golden_sql"], "source": "ORBHRM golden H14; joins and ranking"},
        {"id": "E04", "question": "No, show the top 2 for February 2023 instead.", "parent": "E03", "gold": rank["golden_sql"].replace("2023-02-01", "2023-03-01").replace("2023-01-01", "2023-02-01").replace("FIRST 3", "FIRST 2"), "source": "H14 adapted to February/top 2; correction"},
        {"id": "E05", "question": "How many Medical Leave applications were submitted in 2023?", "gold": "SELECT COUNT(*) AS APPLICATION_COUNT FROM ORBHRM.PYLEVDTL l JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE='LT' AND c.PYSOFCDE=l.PYLEVTYP WHERE UPPER(c.PYCODDES)=UPPER('MEDICAL LEAVE') AND l.PYAPPDTE >= DATE '2023-01-01' AND l.PYAPPDTE < DATE '2024-01-01'", "source": "Review reference using inspected application-date annotation and approved LT catalog; first validated in this run", "probe": True},
    ]
    outputs, records = {}, []
    print("OUTPUT", OUT, flush=True)
    for case in cases:
        print(f'PAUSE {args.pause}s before {case["id"]}', flush=True)
        await asyncio.sleep(args.pause)
        ACTIVE.set(case["id"])
        prior = cases[[c["id"] for c in cases].index(case["parent"])] if case.get("parent") else None
        history = history_after(prior["question"], outputs[prior["id"]]) if prior else []
        state = _initial_state(str(ds), schema, case["question"], tid, "eval-prompt-trace", history=history,
            allowed_tables=allowed, clearance=Clearance.none(), glossary_context=format_glossary_context([term]) if case.get("probe") else "")
        query_id = str(uuid.uuid4())
        state["intent_diagnostic_id"] = query_id
        started = time.monotonic()
        print("START", case["id"], query_id, case["question"], flush=True)
        result = {}
        try:
            async with AsyncSessionLocal() as db:
                async with asyncio.timeout(args.timeout):
                    result = await graph_module.get_graph().ainvoke(state, config={"configurable": {"db": db}, "recursion_limit": 50})
        except Exception as exc:
            result = {"error_message": type(exc).__name__ + ": " + str(exc)}
        outputs[case["id"]] = result
        # Independent read-only reference through the same governance/executor boundary.
        try:
            reference_state = {**state, "generated_sql": case["gold"], "selected_tables": tables(case["gold"])}
            async with AsyncSessionLocal() as db:
                from app.modules.datasources.service import get_datasource_runtime_config
                reference_state["db_config"] = await get_datasource_runtime_config(str(ds), tid, db)
                reference_state["db_config"]["schema_name"] = schema
                reference = await sql_executor_node(reference_state, {"configurable": {"db": db}})
            comparison = compare_results(reference.get("rows") or [], result.get("rows") or [], golden_sql=case["gold"])
            comparison = vars(comparison)
            if reference.get("execution_error") or reference.get("error_message"):
                comparison = {"reference_error": reference.get("execution_error") or reference.get("error_message")}
        except Exception as exc:
            comparison = {"reference_error": str(exc)}
        record = {"id": case["id"], "question": case["question"], "diagnostic_id": query_id,
            "expected_sql": case["gold"], "expected_source": case["source"], "controlled_probe": bool(case.get("probe")),
            "parent": case.get("parent"), "parent_succeeded": not bool(outputs.get(case.get("parent"), {}).get("error_message")),
            "elapsed_seconds": round(time.monotonic() - started, 2), "comparison": comparison,
            **{k: result.get(k) for k in ("effective_question", "route", "relation", "generated_sql", "selected_tables", "row_count", "error_message", "execution_error", "narrative", "narrative_summary", "retry_count", "exec_retry_count", "critic_retry_count", "critic_issues")}}
        records.append(record)
        write_case(record)
        (OUT / "results.json").write_text(json.dumps(records, indent=2, default=str), encoding="utf-8")
        print("DONE", case["id"], record["elapsed_seconds"], record.get("route"), comparison, record.get("error_message"), flush=True)
    await engine.dispose()
    from app.core.datasource_pool import pool_manager
    await pool_manager.close_all()
    archive = OUT.with_suffix(".zip")
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path in OUT.rglob("*"):
            if path.is_file():
                z.write(path, arcname=str(Path(OUT.name) / path.relative_to(OUT)))
    print("ARCHIVE", archive, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pause", type=float, default=20, help="Seconds before every test, including the first")
    parser.add_argument("--timeout", type=float, default=420, help="Whole-pipeline deadline per example")
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(parser.parse_args()))
