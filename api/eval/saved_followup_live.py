"""Probe actual saved rows without creating chat messages or query history.

From api/: python -m eval.saved_followup_live --conversation UUID
Uses the normal loaders, table allowlist and strict default column clearance.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import uuid

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select

from app.core.clearance import Clearance
from app.db.models.chat import Conversation
from app.db.session import AsyncSessionLocal, engine
from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.intent.diagnostics import diagnostic_path
from app.modules.nl_query.inmemory_result import completeness_problem
from app.modules.nl_query.previous_result import load_reusable_result
from app.modules.nl_query.service import _initial_state
from eval.followup_live import DS, SCHEMA, TENANT
from eval.followup_runner import numbers_in, number_matches


async def main(args):
    allowed = {"PYEMPMAS", "PYCODMAS"}
    async with AsyncSessionLocal() as db:
        conv = (await db.execute(select(Conversation).where(Conversation.id == uuid.UUID(args.conversation),
            Conversation.tenant_id == TENANT, Conversation.datasource_id == uuid.UUID(DS)))).scalar_one()
        outcome = await load_reusable_result(conversation_id=args.conversation, tenant_id=TENANT,
            datasource_id=DS, schema_name=SCHEMA, allowed_tables=allowed, clearance=Clearance.none(), db=db)
        prior = outcome.result
        if not prior:
            raise ValueError("No authorized saved employee result: " + outcome.refusal)
        problem = completeness_problem(prior)
        lowered = [c.lower() for c in prior["columns"]]
        owner = str(conv.user_id)
    history = [HumanMessage(content=prior["question"]), AIMessage(content=prior["narrative"], additional_kwargs={
        "route": "sql_query", "relation": "new_topic", "has_result": True, "sql": prior["sql"]})]
    count_route = "clarification_required" if problem else "previous_result_action"
    count = None if problem else len(prior["rows"])
    cases = [("S01", "How many rows are in that result?", count_route, count)]
    if "employment_status" in lowered:
        index = lowered.index("employment_status")
        active = sum(str(row[index]).upper() == "ACTIVE" for row in prior["rows"])
        cases.append(("S02", "Among these rows, how many employees are active?", count_route,
                      None if problem else active))
    if "blood_group" not in lowered:
        cases.append(("S03", "From these rows, what is his blood group?", "clarification_required", None))
    report = {"source": "actual persisted result; normal authorized loader", "live_models": True,
              "conversation_id": args.conversation, "source_row_count": len(prior["rows"]),
              "source_completeness_refusal": problem, "diagnostics": str(diagnostic_path()), "cases": []}
    path = Path(f"eval/results/saved-followup-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    for case_id, question, route, expected in cases:
        state = _initial_state(DS, SCHEMA, question, TENANT, owner, history=history,
                               allowed_tables=allowed, conversation_id=args.conversation)
        state["intent_diagnostic_id"] = str(uuid.uuid4())
        started = time.monotonic()
        async with AsyncSessionLocal() as db:
            async with asyncio.timeout(180):
                out = await get_graph().ainvoke(state, config={"configurable": {"db": db}, "recursion_limit": 40})
        errors = []
        if out.get("route") != route:
            errors.append(f"Expected {route}, got {out.get('route')}")
        if out.get("generated_sql"):
            errors.append("Explicit subset incorrectly ran fresh datasource SQL")
        if expected is not None and not number_matches(expected, numbers_in(out.get("narrative", ""))):
            errors.append("Computed count absent from answer")
        events = [json.loads(line) for line in diagnostic_path().read_text(encoding="utf-8").splitlines()
                  if line.strip()]
        events = [e for e in events if e.get("diagnostic_id") == state["intent_diagnostic_id"]
                  and e.get("event") in {"previous_result_execution", "previous_result_outcome", "previous_result_fallback"}]
        if expected is not None and not any(e.get("event") == "previous_result_outcome"
               and e.get("data", {}).get("engine") == "duckdb" and e["data"].get("answered") for e in events):
            errors.append("No successful DuckDB computation recorded")
        rec = {"id": case_id, "question": question, "route": out.get("route"), "relation": out.get("relation"),
               "notes": out.get("intent_notes"), "errors": errors, "passed": not errors,
               "diagnostic_id": state["intent_diagnostic_id"], "elapsed_ms": round((time.monotonic()-started)*1000),
               "computation": events}
        report["cases"].append(rec)
        path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(case_id, "PASS" if not errors else "FAIL", rec["elapsed_ms"], rec["route"], errors, flush=True)
    await engine.dispose()
    print("Report:", path, flush=True)
    return 0 if all(c["passed"] for c in report["cases"]) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conversation", required=True)
    raise SystemExit(asyncio.run(main(parser.parse_args())))
