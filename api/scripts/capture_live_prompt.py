"""
scripts/capture_live_prompt.py
───────────────────────────────
Run ONE real question through the compiled NL-to-SQL graph and write out the
EXACT prompt the model received, plus the SQL it produced and the rows the
database returned.

    cd api
    python -m scripts.capture_live_prompt --question "How many employees are there currently?"

WHY THIS EXISTS
───────────────
Any description of "what context we send the model" is second-hand until
somebody captures the bytes. This runs the production path — the same compiled
graph chat and /nl-query use — and dumps what actually went over the wire, so a
reader can audit the context rather than take a summary on trust.

The prompt is read from the intent-diagnostics `sql_context` event, which
sql_generator already emits with the fully assembled prompt. Its text cap is
raised for this process only (the default truncates at 64 KiB and a real
ORBHRM prompt exceeds that), and the diagnostics directory is redirected to a
scratch path so a capture never interleaves with production diagnostics.

READ-ONLY against the target: the only statement issued is whatever SELECT the
pipeline generates, under the same safety validator as any user question.

EVERY MODEL CALL, NOT JUST SQL GENERATION
─────────────────────────────────────────
The diagnostics `sql_context` event holds only the USER message of the SQL
call. Under the `context_v3` layout (the default) the instructions travel as a
separate SYSTEM message (sql_prompt_contract.generation_messages), and a turn
also makes other model calls: the domain/conversational gates, the intent
classifier, the table re-ranker, the semantic critic (and its re-check) and the
narrative. ModelCallRecorder below is a LangChain callback attached to the
graph run; LangGraph propagates run callbacks into every chat model invoked
inside a node, so it sees each call's exact message list, roles included, plus
the reply. Those are written to a second file, `<out>_all_calls.txt`, in call
order. Embedding calls are not chat calls and are not captured.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.callbacks import AsyncCallbackHandler

OUT_DIR = Path(__file__).resolve().parents[2] / "artifacts"

DATASOURCE_ID = "4a969ece-60be-44fd-a011-3d388d3dabc5"   # HR Database
SCHEMA        = "ORBHRM"
TENANT        = "InsightX"


class ModelCallRecorder(AsyncCallbackHandler):
    """Records every chat-model call made during one graph run.

    on_chat_model_start receives the messages exactly as the client will send
    them (after the node has assembled them), so this is the wire-level view —
    not a reconstruction. Each call is keyed by LangChain's run_id so the reply
    from on_llm_end / on_llm_error lands on the right request even when calls
    overlap.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._by_run: dict[Any, dict[str, Any]] = {}

    async def on_chat_model_start(self, serialized, messages, *, run_id,
                                  parent_run_id=None, tags=None, metadata=None,
                                  **kwargs) -> None:
        params = kwargs.get("invocation_params") or {}
        meta = metadata or {}
        call = {
            "index": len(self.calls) + 1,
            # LangGraph stamps the emitting node into the run metadata.
            "node": meta.get("langgraph_node") or "(outside graph node)",
            "model": params.get("model") or params.get("model_name")
                     or meta.get("ls_model_name") or "?",
            "provider": meta.get("ls_provider") or params.get("_type") or "?",
            "temperature": params.get("temperature"),
            # Bound tools (the export ReAct agent) are part of the request too.
            "tools": [t.get("function", {}).get("name") or t.get("name")
                      for t in (params.get("tools") or []) if isinstance(t, dict)],
            # `messages` is a batch: one list of BaseMessage per prompt. The
            # pipeline never batches, but record all of them to be exact.
            "messages": [[(m.type, m.content if isinstance(m.content, str)
                           else json.dumps(m.content, ensure_ascii=False))
                          for m in batch] for batch in messages],
            "started": time.monotonic(),
            "response": None,
            "error": None,
            "latency_ms": None,
        }
        self.calls.append(call)
        self._by_run[run_id] = call

    async def on_llm_end(self, response, *, run_id, **kwargs) -> None:
        call = self._by_run.get(run_id)
        if call is None:
            return
        texts = [g.text for gens in response.generations for g in gens]
        call["response"] = "\n".join(texts)
        call["latency_ms"] = int((time.monotonic() - call["started"]) * 1000)

    async def on_llm_error(self, error, *, run_id, **kwargs) -> None:
        call = self._by_run.get(run_id)
        if call is None:
            return
        call["error"] = f"{type(error).__name__}: {error}"
        call["latency_ms"] = int((time.monotonic() - call["started"]) * 1000)


def render_calls(question: str, calls: list[dict[str, Any]]) -> str:
    """Plain-text dump of every recorded call: request messages, then reply."""
    total_in = sum(len(c) for call in calls for batch in call["messages"] for _, c in batch)
    out = ["=" * 78, "EVERY MODEL CALL IN THIS TURN (in call order)", "=" * 78,
           f"question : {question}",
           f"calls    : {len(calls)}   total input chars: {total_in:,}", "",
           "SUMMARY", "-" * 78]
    for c in calls:
        chars = sum(len(t) for batch in c["messages"] for _, t in batch)
        out.append(f"  #{c['index']:<3}{c['node']:<22}{c['model']:<40}"
                   f"{chars:>9,} chars  {c['latency_ms'] or '-':>7} ms")
    for c in calls:
        out += ["", "#" * 78,
                f"# CALL {c['index']} — node={c['node']}  model={c['model']}  "
                f"provider={c['provider']}  temperature={c['temperature']}",
                "#" * 78]
        if c["tools"]:
            out.append(f"bound tools: {', '.join(t for t in c['tools'] if t)}")
        for batch in c["messages"]:
            for role, content in batch:
                out += ["", f"----- [{role.upper()} MESSAGE] ({len(content):,} chars) -----", content]
        out += ["", "----- [MODEL REPLY] -----",
                c["error"] and f"ERROR: {c['error']}" or (c["response"] or "(empty)")]
    return "\n".join(out) + "\n"


async def main(question: str, out: Path, datasource_id: str = DATASOURCE_ID,
               schema: str = SCHEMA) -> int:
    from app.core.config import settings

    # Capture the whole prompt, not the first 64 KiB, and keep this run's
    # diagnostics out of the production file.
    scratch = Path(__file__).resolve().parents[1] / "logs" / "capture"
    scratch.mkdir(parents=True, exist_ok=True)
    # Clear prior captures. Without this the scan below could pick up an
    # EARLIER run's prompt - sorted() orders by filename (the pid), not by
    # time - and silently report stale bytes as the current context. That is
    # the exact failure this script exists to prevent, so it must not have it.
    for stale in scratch.glob("intent-diagnostics-*.jsonl"):
        stale.unlink()
    settings.intent_diagnostics_enabled = True
    settings.intent_diagnostics_capture_text = True
    settings.intent_diagnostics_max_text_chars = 2_000_000
    settings.intent_diagnostics_dir = str(scratch)

    from app.modules.nl_query.intent import diagnostics
    diagnostics._HANDLER_KEY = None          # force a new handler at the new path
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.agent.graph import get_graph
    from app.modules.nl_query.service import _initial_state
    from langchain_core.runnables import RunnableConfig

    state = _initial_state(datasource_id, schema, question, TENANT, "prompt-capture",
                           allowed_tables=None)
    recorder = ModelCallRecorder()
    # When LANGFUSE_ENABLED=true this run is ALSO traced to Langfuse exactly as
    # a chat turn would be, so the two views of the same turn can be compared
    # call for call. A no-op handle otherwise.
    from app.core import langfuse_tracing
    lf_turn = langfuse_tracing.start_turn(
        name="prompt-capture", entry="capture", question=question, tenant_id=TENANT,
        user_id="prompt-capture", datasource_id=datasource_id, schema_name=schema)
    async with AsyncSessionLocal() as db:
        # callbacks= on the run config is inherited by every chat model the
        # nodes invoke, so the recorder sees all of them without node changes.
        try:
            result = await get_graph().ainvoke(
                state, config=lf_turn.apply(
                    RunnableConfig(configurable={"db": db}, callbacks=[recorder])))
        except BaseException as exc:
            lf_turn.finish(error=exc)
            raise
    lf_turn.finish(output=langfuse_tracing.turn_summary(result))
    langfuse_tracing.flush()
    if lf_turn.trace_id:
        print(f"langfuse : trace {lf_turn.trace_id}")

    # Pull the assembled prompt back out of the diagnostics stream.
    prompt, composition, layout = "", {}, ""
    for path in sorted(scratch.glob("intent-diagnostics-*.jsonl"),
                       key=lambda q: q.stat().st_mtime):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") != "sql_context":
                continue
            d = rec["data"]
            p = d.get("prompt")
            # A long string is stored as {text, sha256, original_chars}.
            prompt = p.get("text", "") if isinstance(p, dict) else (p or "")
            composition = {k: d.get(k) for k in ("prompt_chars", "schema_chars",
                                                 "selected_tables", "model")}

    layout = result.get("prompt_layout") or settings.sql_prompt_layout
    comp = result.get("prompt_composition") or {}
    sql = (result.get("generated_sql") or "").strip()
    rows = result.get("rows") or []
    cols = result.get("columns") or []

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    head = [
        "=" * 78,
        "LIVE PROMPT CAPTURE - InsightX NL-to-SQL",
        "=" * 78,
        f"captured_at   : {stamp}",
        f"question      : {question}",
        f"datasource    : HR Database (ORBHRM) 10.11.204.76:1525",
        f"sql_model     : {result.get('sql_model') or composition.get('model')}",
        f"prompt_layout : {layout}",
        "",
        "PROMPT COMPOSITION (characters)",
        "-" * 78,
    ]
    for k in ("total", "schema", "base", "few_shot", "known_mistakes",
              "grounding", "glossary", "history", "critic"):
        if k in comp:
            head.append(f"  {k:<16}{comp[k]:>8}")
    head += [
        "",
        f"TABLES RETRIEVED ({len(result.get('selected_tables') or [])})",
        "-" * 78,
        "  " + ", ".join(result.get("selected_tables") or []),
        "",
        "GENERATED SQL",
        "-" * 78,
        sql or "(none)",
        "",
        f"RESULT: {len(rows)} row(s), columns {cols}",
        "-" * 78,
    ]
    for r in rows[:5]:
        head.append("  " + str(r))
    head += ["", "=" * 78,
             "THE EXACT PROMPT SENT TO THE MODEL",
             "=" * 78, ""]

    # Under context_v3 the SQL call is [SystemMessage, HumanMessage]; `prompt`
    # above is only the human half. Show the system half too, taken from the
    # recorded wire messages of the LAST sql_generator call (the one whose SQL
    # was kept), so this file is the complete request rather than half of it.
    sql_calls = [c for c in recorder.calls if c["node"] == "sql_generator"]
    system_text = ""
    if sql_calls:
        system_text = "\n\n".join(t for r, t in sql_calls[-1]["messages"][0] if r == "system")
    body = (f"----- [SYSTEM MESSAGE] ({len(system_text):,} chars) -----\n{system_text}\n\n"
            f"----- [USER MESSAGE] ({len(prompt):,} chars) -----\n{prompt}"
            if system_text else prompt)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(head) + "\n" + body, encoding="utf-8")
    calls_out = out.with_name(out.stem + "_all_calls.txt")
    calls_out.write_text(render_calls(question, recorder.calls), encoding="utf-8")
    print(f"question : {question}")
    print(f"sql      : {sql[:110]}")
    print(f"rows     : {len(rows)}  -> {rows[:2]}")
    print(f"prompt   : {len(prompt):,} chars (+{len(system_text):,} system), layout={layout}")
    print(f"calls    : {len(recorder.calls)} model call(s)")
    print(f"written  : {out}")
    print(f"written  : {calls_out}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--question", default="How many employees are there currently?")
    ap.add_argument("--out", default=str(OUT_DIR / "live_prompt_capture.txt"))
    ap.add_argument("--datasource-id", default=DATASOURCE_ID)
    ap.add_argument("--schema", default=SCHEMA)
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.question, Path(a.out), a.datasource_id, a.schema)))
