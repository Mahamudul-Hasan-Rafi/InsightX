"""Replay captured resolver inputs/outputs, never SQL generation/execution.

Run from api/. Harvest is offline; live requires --live and calls tenant models
through the factory. Both arms use identical captured context, with randomized
arm order, a pause before each trial and frozen baseline resolver source. A
rewrite passing guards is not evidence of semantic or downstream SQL accuracy.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import random
import sys
import time
import xml.etree.ElementTree as ET

from langchain_core.messages import AIMessage, HumanMessage
from app.db.session import AsyncSessionLocal, engine
from app.modules.nl_query.agent.nodes import question_resolver as current
from app.core.config import settings

ROOT = Path(__file__).resolve().parents[2]


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def read_module(path):
    spec = importlib.util.spec_from_file_location("frozen_resolver_baseline", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def context(assembled):
    root = ET.fromstring("<root>" + assembled + "</root>")
    history = root.find("history")
    if history is None:
        raise ValueError("missing history")
    messages, source = [], []
    for item in history:
        value = item.text or ""
        source.append(value)
        if item.tag == "previous_sql_reference":
            if messages and isinstance(messages[-1], AIMessage):
                messages[-1].additional_kwargs["sql"] = value
        else:
            messages.append(HumanMessage(content=value) if item.tag == "user" else AIMessage(
                content=value, additional_kwargs={"route": "sql_query", "relation": "follow_up"}))
    return messages, "\n".join(source), "".join(ET.tostring(e, encoding="unicode") for e in history)


def harvest(out):
    turns, active, decisions, invalid = [], {}, Counter(), 0
    for path in sorted((ROOT / "api/logs").glob("intent-diagnostics-*.jsonl")):
        with path.open(encoding="utf-8-sig") as stream:
            for line_index, line in enumerate(stream, 1):
                try:
                    record = json.loads(line)
                except ValueError:
                    invalid += 1
                    continue
                event, data = record.get("event"), record.get("data") or {}
                key = (str(path.name), str(record.get("diagnostic_id")))
                if event == "question_rewrite_context":
                    case = {"id": f"{record.get('diagnostic_id') or 'unscoped'}:{line_index}",
                                  "diagnostic_id": record.get("diagnostic_id"), "file": path.name,
                                  "timestamp": record.get("timestamp"), "question": data.get("question"),
                                  "relation": data.get("relation"), "input": data.get("assembled_input"),
                                  "responses": [], "decision": None}
                    turns.append(case)
                    active[key] = case
                elif event == "model_response" and data.get("stage") == "question_rewrite" and key in active:
                    active[key]["responses"].append(data.get("content"))
                elif event == "question_rewrite_decision":
                    decisions[data.get("validation", "unknown")] += 1
                    if key in active:
                        active[key]["decision"] = data
    cases, skipped = [], []
    for case in turns:
        try:
            messages, source, history = context(case["input"])
            assert messages and case["question"] and case["relation"]
            case["source"] = source
            case["history_xml"] = history
            case["messages"] = [{"role": "user" if isinstance(m, HumanMessage) else "assistant",
                                 "content": m.content, "metadata": m.additional_kwargs} for m in messages]
            cases.append(case)
        except (TypeError, ValueError, AssertionError, ET.ParseError) as exc:
            skipped.append({"id": case["id"], "reason": type(exc).__name__})
    save(out / "cases.json", cases)
    save(out / "harvest.json", {"captured_contexts": len(turns), "replayable": len(cases),
         "logged_decisions": dict(decisions), "unreplayable": skipped, "malformed_lines": invalid,
         "boundary": "All current diagnostic files; historical outcomes are not current-code failure rates."})
    print(json.dumps({"contexts": len(turns), "replayable": len(cases), "decisions": dict(decisions), "skipped": len(skipped)}))


def offline(out, baseline):
    cases = json.loads((out / "cases.json").read_text(encoding="utf-8"))
    checked = []
    for case in cases:
        for attempt, content in enumerate(case["responses"], 1):
            row = {"id": case["id"], "question": case["question"], "attempt": attempt, "arms": {}}
            for name, module in (("baseline", baseline), ("fixed", current)):
                try:
                    value = module._parse_result(content)[0] if name == "fixed" else module.ResolvedQuestion.model_validate_json(content)
                    row["candidate"] = value.question
                    if value.status == "resolved":
                        module._validate(value, case["source"], case["question"])
                        module._validate_changes(value, case["source"], case["question"])
                        row["arms"][name] = {"status": "passes_guards"}
                    else:
                        row["arms"][name] = {"status": value.status}
                except (ValueError, TypeError) as exc:
                    row["arms"][name] = {"status": "rejected", "error": str(exc)[:450]}
            checked.append(row)
    save(out / "offline-validation.json", checked)
    summary = {"recorded_responses": len(checked), "arms": {name: dict(Counter(r["arms"][name]["status"] for r in checked)) for name in ("baseline", "fixed")},
               "changed": sum(r["arms"]["baseline"]["status"] != r["arms"]["fixed"]["status"] for r in checked),
               "boundary": "Revalidates recorded model outputs. No new model calls; passing guards is not a correctness judgement."}
    save(out / "offline-summary.json", summary)
    print(json.dumps(summary))


async def live(args, baseline):
    cases = json.loads((args.out / "cases.json").read_text(encoding="utf-8"))
    if args.deduplicate:
        unique = {}
        for case in cases:
            unique.setdefault((case["relation"], case["input"]), case)
        cases = list(unique.values())
        save(args.out / "live-input-map.json", {"captured": len(json.loads((args.out / "cases.json").read_text(encoding="utf-8"))),
            "distinct_inputs": len(cases), "representatives": [{"file": c["file"], "id": c["id"],
            "input_sha256": hashlib.sha256(c["input"].encode()).hexdigest()} for c in cases],
            "boundary": "Identical recorded inputs replayed once per arm. Not independent fresh trials for all 189 historical decisions."})
    # Replay each captured decision, including repeated questions with different
    # history. Deterministic ordering and per-arm checkpoints support resumption.
    if args.limit:
        # Prioritize examples with a historical failed/clarification outcome,
        # then interleave chronological contexts; do not call this representative
        # sample a replay of all logged requests.
        cases.sort(key=lambda c: ((c.get("decision") or {}).get("validation") == "resolved", c["timestamp"] or ""))
        cases = cases[:args.limit]
    trial_file = args.out / "live-trials.jsonl"
    done = set()
    if trial_file.exists():
        done = {(r["file"], r["id"], r["arm"]) for line in trial_file.read_text(encoding="utf-8").splitlines() if line.strip() for r in [json.loads(line)]}
    rng = random.Random(20261027)
    for case in cases:
        arms = [("baseline", baseline), ("fixed", current)]
        rng.shuffle(arms)
        for arm, module in arms:
            key = (case["file"], case["id"], arm)
            if key in done:
                continue
            await asyncio.sleep(args.pause)
            events = []
            old_emit, old_reference = module.emit, module._reference
            module.emit = lambda event, **data: events.append({"event": event, **data})
            module._reference = lambda _messages: (case["history_xml"], case["source"])
            messages = [HumanMessage(content=m["content"]) if m["role"] == "user" else AIMessage(content=m["content"], additional_kwargs=m["metadata"]) for m in case["messages"]]
            state = {"question": case["question"], "messages": messages, "relation": case["relation"],
                     "route": "sql_query", "tenant_id": "InsightX", "datasource_id": "162fe678-d864-4e4e-bf65-ce8fdf885782", "schema_name": "ORBHRM"}
            started = time.monotonic()
            try:
                async with AsyncSessionLocal() as db:
                    try:
                        result = await asyncio.wait_for(module.question_resolver_node(
                            state, {"configurable": {"db": db}}), timeout=settings.question_rewrite_timeout_seconds + 2)
                    except Exception as exc:
                        result = {"route": "clarification_required", "followup_resolved": False,
                                  "replay_error_type": type(exc).__name__}
                    await db.rollback()
            finally:
                module.emit, module._reference = old_emit, old_reference
            row = {"file": case["file"], "id": case["id"], "arm": arm, "question": case["question"],
                   "result": result, "seconds": round(time.monotonic()-started, 3), "events": events}
            with trial_file.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            print(arm, case["id"], "resolved" if result.get("followup_resolved") else result.get("route", "standalone"), flush=True)
    await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--harvest", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--deduplicate", action="store_true", help="Replay identical captured inputs once, retaining the mapping")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--pause", type=float, default=2)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    baseline = read_module(args.out / "baseline_question_resolver.py")
    # Captured original input goes straight to the existing resolver. Every
    # model call still uses the factory and ordinary usage attribution.
    if args.harvest:
        harvest(args.out)
    offline(args.out, baseline)
    if args.live:
        save(args.out / "live-manifest.json", {"time": datetime.now(timezone.utc), "limit": args.limit, "pause": args.pause,
            "baseline_sha256": hashlib.sha256((args.out / "baseline_question_resolver.py").read_bytes()).hexdigest(),
            "fixed_sha256": hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest(),
            "timeout": settings.question_rewrite_timeout_seconds, "model_override": settings.conversational_gate_model,
            "boundary": "Resolver-only, frozen captured inputs, no SQL execution/history writes. Raw trials include changed rewrites for human review. Live models are nondeterministic; request success is not semantic accuracy."})
        asyncio.run(live(args, baseline))


if __name__ == "__main__":
    main()
