"""Read-only live follow-up replay, without inserting chat/query history.

Run from api/: python -m eval.followup_live --stage resolve|data [--case F01].
Histories are controlled fixtures; model calls, metadata retrieval and (data
stage) Oracle queries are live. Result values stay in memory: reports contain
questions, SQL, node decisions and comparison outcomes, never raw result rows.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time
import uuid

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select

from app.db.models.annotation import TableAnnotation
from app.db.session import AsyncSessionLocal, engine
from app.modules.datasources.service import get_datasource_runtime_config
from app.modules.nl_query.agent.graph import get_graph
from app.modules.nl_query.agent.nodes.sql_executor import sql_executor_node
from app.modules.nl_query.intent.diagnostics import diagnostic_path
from app.modules.nl_query.service import _initial_state
from app.modules.nl_query.sql_validator import validate_sql, find_unauthorized_tables
from eval.matcher import compare_results
from eval.datasets.orbhrm_golden import GOLDEN_CASES

DS = "4a969ece-60be-44fd-a011-3d388d3dabc5"
TENANT = "InsightX"
SCHEMA = "ORBHRM"


def employee(name="Rafi", code="000468"):
    return [HumanMessage(content=f"Who is {name}?"), AIMessage(
        content=f"Employee code {code} belongs to {name}.", additional_kwargs={
            "route": "sql_query", "relation": "new_topic", "has_result": True,
            "sql": f"SELECT PYEMPCDE, PYEMPNAM FROM ORBHRM.PYEMPMAS WHERE PYEMPCDE='{code}'",
        })]


def clarification():
    return [*employee(), HumanMessage(content="Is he active or resigned?"),
            AIMessage(content="Which period do you mean?", additional_kwargs={
                "route": "clarification_required", "relation": "follow_up"}),
            HumanMessage(content="for 2025"), AIMessage(content="Which months?", additional_kwargs={
                "route": "clarification_required", "relation": "follow_up"})]


CASES = [
    {"id": "F01", "question": "He is under which department?", "gold": "PYDEPCDE"},
    {"id": "F02", "question": "Is he active or resigned?", "gold_sql":
     "SELECT s.PYCODDES FROM ORBHRM.PYEMPMAS e LEFT JOIN ORBHRM.PYCODMAS s "
     "ON s.PYHDRCDE='ST' AND s.PYHDRCDE||s.PYSOFCDE=e.PYSTATUS WHERE e.PYEMPCDE='000468'"},
    {"id": "F03", "question": "What is his joining date, birth date, age and blood group?",
     "gold": "PYJOINDT, PYEMPDOB, FLOOR(MONTHS_BETWEEN(SYSDATE,PYEMPDOB)/12), PYBLDGRP"},
    {"id": "F04", "question": "What is his joining date, birth date, age and blood group?",
     "name": "Sayeed Anwar", "code": "000429", "gold": "PYJOINDT, PYEMPDOB, FLOOR(MONTHS_BETWEEN(SYSDATE,PYEMPDOB)/12), PYBLDGRP"},
    {"id": "F05", "question": "No, I meant Sayeed Anwar. What is his blood group?",
     "entity": "Sayeed", "relation": "correction", "gold": "PYBLDGRP", "gold_code": "000429"},
    {"id": "F06", "question": "Show the status distribution for all employees",
     "relation": "new_topic", "exclude": "000468", "gold_sql":
     "SELECT s.PYCODDES, COUNT(*) FROM ORBHRM.PYEMPMAS e LEFT JOIN ORBHRM.PYCODMAS s "
     "ON s.PYHDRCDE='ST' AND s.PYHDRCDE||s.PYSOFCDE=e.PYSTATUS GROUP BY s.PYCODDES"},
    {"id": "F07", "question": "from October to November", "history": clarification,
     "contains": ["2025", "October", "November", "status"], "exclude": "attendance"},
    {"id": "F08", "question": "from October to December", "history": clarification,
     "contains": ["2025", "October", "December", "status"], "exclude": "attendance"},
    {"id": "F09", "question": "Thanks!", "route": "conversational", "relation": None},
    {"id": "F10", "question": "Hello, who are you?", "route": "conversational", "relation": None},
    {"id": "F11", "question": "What is the weather in Dhaka?", "route": "conversational", "relation": None},
    {"id": "F12", "question": "Among these rows, how many employees are active?",
     "route": "clarification_required", "relation": None},
    {"id": "F13", "question": "Is he active?", "history": lambda: [],
     "route": "clarification_required", "relation": None},
    {"id": "F14", "question": "What is his blood group?", "history": lambda: [
        HumanMessage(content="Tell me about Rafi and Sayeed Anwar"),
        AIMessage(content="Rafi and Sayeed Anwar are two employees.", additional_kwargs={
            "route": "sql_query", "relation": "new_topic", "has_result": True})],
     "route": "clarification_required", "relation": None},
]
CASES.append({"id": "F17", "question": "What is 7 times 9?", "route": "conversational", "relation": None})

# Exercise the two known raw-retrieval recall misses through the complete
# pipeline as scope-widening turns. Runtime reranking/join completion can rescue
# a raw top-12 miss, so the raw recall gate and execution match are separate.
for case_id, golden_id in (("F18", "H19"), ("F19", "H20")):
    golden = next(c for c in GOLDEN_CASES if c["id"] == golden_id)
    CASES.append({"id": case_id, "question": golden["question"], "relation": "new_topic",
                  "exclude": "000468", "gold_sql": golden["golden_sql"]})
    if golden_id == "H19":
        # H19's original golden SQL also projects an employee count the question
        # never requested. Score the requested name/percentage only, and compare
        # percentages at the golden query's declared two-decimal precision.
        CASES[-1]["gold_sql"] = "SELECT DIVISION_NAME, PCT FROM (" + golden["golden_sql"] + ")"
        CASES[-1]["comparison_round_digits"] = 2

CHAIN = [
    {"id": "C00", "question": "Who is Rafi?", "history": lambda: [],
     "relation": "new_topic", "gold": "PYEMPCDE, PYEMPNAM"},
    *[case for case in CASES if case["id"] in {"F01", "F02", "F03"}],
    {"id": "C04", "question": "What is his blood group?", "gold": "PYBLDGRP"},
    {"id": "C05", "question": "And his joining date?", "gold": "PYJOINDT"},
]


def excluded_domain_history(kind):
    """Realistic rejected turns must not become domain evidence."""
    history = employee()
    if kind == "incorrect":
        history[-1].additional_kwargs["is_correct"] = False
        return history
    question, reply, route = (
        ("Is Sayeed active?", "Which employee named Sayeed do you mean?", "clarification_required")
        if kind == "ambiguous" else
        ("What is the weather in Dhaka?", "Weather is outside this datasource.", "conversational")
    )
    return [*history, HumanMessage(content=question), AIMessage(content=reply,
        additional_kwargs={"route": route})]


CASES.extend([
    {"id": "F20", "question": "What is Sayeed Anwar's blood group?", "relation": "new_topic",
     "history": lambda: excluded_domain_history("ambiguous"), "entity": "Sayeed",
     "exclude": "000468", "gold": "PYBLDGRP", "gold_code": "000429"},
    {"id": "F21", "question": "What is Rafi's joining date?", "relation": "new_topic",
     "history": lambda: excluded_domain_history("unrelated"), "gold": "PYJOINDT"},
    {"id": "F22", "question": "What is Rafi's blood group?", "relation": "new_topic",
     "history": lambda: excluded_domain_history("incorrect"), "gold": "PYBLDGRP"},
    {"id": "F23", "question": "Which blood groups can donate to each other?",
     "route": "conversational", "relation": None},
    {"id": "F24", "question": "for 2025", "history": lambda: clarification()[:4],
     "contains": ["2025", "status"]},
])


def department_counts():
    return [HumanMessage(content="Give me the distribution of employees according to departments"),
        AIMessage(content="Department 201 has 511 employees.", additional_kwargs={
            "route": "sql_query", "relation": "new_topic", "has_result": True,
            "sql": "SELECT PYDEPCDE, COUNT(*) FROM ORBHRM.PYEMPMAS GROUP BY PYDEPCDE"})]


STATUS_LOOKUP = ("FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS s "
                 "ON s.PYHDRCDE='ST' AND s.PYHDRCDE||s.PYSOFCDE=e.PYSTATUS ")


def status_counts():
    return [*department_counts(), HumanMessage(content="Distribution of active and resigned employees"),
        AIMessage(content="There are 164 active employees and 336 resigned employees.", additional_kwargs={
            "route": "sql_query", "relation": "new_topic", "has_result": True,
            "sql": "SELECT s.PYCODDES,COUNT(*) " + STATUS_LOOKUP +
                   "WHERE UPPER(s.PYCODDES) IN ('ACTIVE','RESIGNED') GROUP BY s.PYCODDES"})]


def leave_type_clarification():
    return [*status_counts(), HumanMessage(content="Who took most leave in 2024?"),
        AIMessage(content="Which type of leave (e.g., annual, sick, maternity) are you referring to, "
                  "and do you want the count of employees or total leave days?", additional_kwargs={
            # Reproduce the already-persisted wrong relation from the incident,
            # not only a clean conversation created after the repair.
            "route": "clarification_required", "relation": "follow_up"})]


# Independent reference for the documented approved/effective date range.
# Score calendar days inside 2024; this does not claim to implement payroll's
# working-day/holiday deduction rules or deduplicate inconsistent source rows.
LEAVE_DAYS = ("SELECT PYEMPCDE, SUM(LEAST(PYCLSDTE, DATE '2024-12-31') - "
              "GREATEST(PYSTRDTE, DATE '2024-01-01') + 1) AS LEAVE_DAYS "
              "FROM ORBHRM.PYLEVAPR WHERE PYSTRDTE < DATE '2025-01-01' "
              "AND PYCLSDTE >= DATE '2024-01-01' ")
ANNUAL_FILTER = ("AND PYLEVCDE IN (SELECT PYHDRCDE||PYSOFCDE FROM ORBHRM.PYCODMAS "
                 "WHERE PYHDRCDE='LV' AND UPPER(PYCODDES)='ANNUAL LEAVE') ")
LEAVE_RANK = "GROUP BY PYEMPCDE ORDER BY LEAVE_DAYS DESC FETCH FIRST 1 ROW ONLY"


CASES.extend([
    {"id": "F25", "question": "Distribution of active and resigned employees", "history": department_counts,
     "relation": "new_topic", "exclude": "department", "gold_sql": "SELECT s.PYCODDES, COUNT(*) " +
     STATUS_LOOKUP + "WHERE UPPER(s.PYCODDES) IN ('ACTIVE','RESIGNED') GROUP BY s.PYCODDES"},
    {"id": "F26", "question": "how many are resigned?", "history": status_counts,
     "entity": "employees", "contains": ["resigned"], "exclude": "ST03",
     "gold_sql": "SELECT COUNT(*) " + STATUS_LOOKUP + "WHERE UPPER(s.PYCODDES)='RESIGNED'"},
    {"id": "F27", "question": "Who took most leave in 2024?", "history": status_counts,
     "relation": "new_topic", "exclude": "department", "contains": ["2024"],
     "gold_sql": LEAVE_DAYS + LEAVE_RANK},
    {"id": "F28", "question": "annual", "history": leave_type_clarification,
     "entity": None, "contains": ["annual", "2024", "most", "leave"], "exclude": "resigned",
     "gold_sql": LEAVE_DAYS + ANNUAL_FILTER + LEAVE_RANK, "required_sql_table": "PYCODMAS"},
    {"id": "F29", "question": "Distribution of active and resigned employees", "history": leave_type_clarification,
     "relation": "new_topic", "exclude": "2024"},
])


async def run_case(case, stage, allowed, history_override=None):
    question = case["question"]
    history = case.get("history", lambda: employee(case.get("name", "Rafi"), case.get("code", "000468")))()
    if history_override is not None:
        history = history_override
    state = _initial_state(DS, SCHEMA, question, TENANT, "live-followup-eval",
                           history=history, allowed_tables=allowed)
    state["intent_diagnostic_id"] = str(uuid.uuid4())
    record = {"id": case["id"], "question": question, "stage": stage,
              "diagnostic_id": state["intent_diagnostic_id"], "nodes": []}
    started = time.monotonic()
    async with AsyncSessionLocal() as db:
        config = {"configurable": {"db": db}, "recursion_limit": 40}
        try:
            # Stop before conversational generation for route probes; data
            # cases run through narrative generation and normal safety guards.
            stream = get_graph().astream(state, config=config)
            async with asyncio.timeout(300):
                async for update in stream:
                    for node, delta in update.items():
                        state.update(delta)
                        record["nodes"].append({"node": node, **{key: state.get(key) for key in (
                            "route", "relation", "effective_question", "intent_notes", "selected_tables",
                            "generated_sql", "error_message", "execution_error", "critic_verdict")}})
                    if stage == "resolve" and ("question_resolver" in update or state.get("route") in {
                            "conversational", "clarification_required", "schema_exploration"}):
                        break
                await stream.aclose()
            errors = []
            expected_route = case.get("route", "sql_query")
            if state.get("route") != expected_route:
                errors.append(f"route: expected {expected_route}, got {state.get('route')}")
            relation = case.get("relation", "follow_up")
            if relation and state.get("relation") != relation:
                errors.append(f"relation: expected {relation}, got {state.get('relation')}")
            effective = state.get("effective_question", "")
            if expected_route == "sql_query":
                entity = case.get("entity", case.get("name", "Rafi"))
                if entity and relation != "new_topic" and entity.lower() not in effective.lower() and case.get("code", "000468") not in effective:
                    errors.append("referenced employee lost")
                for word in case.get("contains", []):
                    if word.lower() not in effective.lower():
                        errors.append(f"missing context: {word}")
                if case.get("exclude") and case["exclude"].lower() in effective.lower():
                    errors.append(f"unwanted context: {case['exclude']}")
            if stage == "data" and expected_route == "sql_query":
                if case.get("required_sql_table"):
                    # A top-one value match can be coincidental (EL001/Earned
                    # happened to match annual's winner). Require the declared
                    # lookup path as well, rather than approving an alias guess.
                    from app.modules.nl_query.sql_validator import _source_table_names
                    if case["required_sql_table"] not in _source_table_names(state.get("generated_sql") or ""):
                        errors.append("missing authoritative label lookup")
                gold = case.get("gold_sql") or (
                    f"SELECT {case['gold']} FROM ORBHRM.PYEMPMAS WHERE PYEMPCDE='{case.get('gold_code', case.get('code', '000468'))}'")
                cfg = await get_datasource_runtime_config(DS, TENANT, db)
                validated = validate_sql(gold, engine=cfg["engine"])
                if not validated.is_valid or find_unauthorized_tables(validated.sql, allowed, engine=cfg["engine"]):
                    raise ValueError("Invalid or unauthorized golden SQL")
                golden = await sql_executor_node({**state, "db_config": cfg, "generated_sql": validated.sql,
                    "selected_tables": ["PYEMPMAS", "PYCODMAS"], "exec_retry_count": 0}, config)
                if golden.get("execution_error") or golden.get("error_message"):
                    raise ValueError("Golden SQL failed: " + str(golden.get("execution_error") or golden.get("error_message")))
                g_rows, a_rows = golden.get("rows", []), state.get("rows", [])
                digits = case.get("comparison_round_digits")
                if digits is not None:
                    from decimal import Decimal
                    def rounded(rows):
                        return [[round(float(v), digits) if isinstance(v, (float, Decimal)) else v for v in row] for row in rows]
                    g_rows, a_rows = rounded(g_rows), rounded(a_rows)
                matched = compare_results(g_rows, a_rows, gold)
                record["comparison"] = vars(matched)
                record["row_count"] = state.get("row_count")
                record["columns"] = state.get("columns")
                record["narrative_present"] = bool(state.get("narrative"))
                if matched.outcome != "PASS":
                    errors.append("golden result mismatch: " + matched.outcome)
                if state.get("error_message") or state.get("execution_error"):
                    errors.append("pipeline execution failed")
            record.update(route=state.get("route"), relation=state.get("relation"),
                          effective_question=effective, errors=errors, passed=not errors)
        except Exception as exc:
            record.update(passed=False, errors=[f"{type(exc).__name__}: {exc}"])
    record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    # Keep the exact history projection consumed by chat (including its short
    # recap), in memory only. A chain catches loss of the entity after the
    # classifier's three-turn window no longer includes the opening question.
    record["_next_history"] = [*history, HumanMessage(content=question), AIMessage(
        content=(state.get("narrative") if state.get("route") == "clarification_required" else
                 state.get("narrative_summary") or state.get("narrative")) or "",
        additional_kwargs={"route": state.get("route"), "relation": state.get("relation"),
            "sql": state.get("generated_sql"), "failed": bool(state.get("error_message") or state.get("execution_error")),
            "has_result": bool(state.get("generated_sql") and state.get("row_count"))})]
    return record


async def main(args):
    async with AsyncSessionLocal() as db:
        allowed = set((await db.execute(select(TableAnnotation.table_name).where(
            TableAnnotation.datasource_id == DS, TableAnnotation.schema_name == SCHEMA,
            TableAnnotation.tenant_id == TENANT, TableAnnotation.is_stale.is_(False)))).scalars())
    if not allowed:
        raise ValueError("No annotated tables available for evaluation")
    cases = [c for c in (CHAIN if args.chain else CASES) if (not args.case or c["id"] in args.case)
             and (args.stage != "data" or c.get("gold") or c.get("gold_sql"))]
    if not cases:
        raise ValueError("No matching evaluation cases")
    path = Path(args.output or f"eval/results/followup-{args.stage}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {"stage": args.stage, "fixture_history": not args.chain, "chain": args.chain, "live_models": True,
              "narrative_wording_scored": False,
              "live_target_execution": args.stage == "data", "datasource_id": DS,
              "allowed_table_count": len(allowed), "diagnostics": str(diagnostic_path()), "cases": []}
    history = [] if args.chain else None
    for case in cases:
        result = await run_case(case, args.stage, allowed, history_override=history)
        next_history = result.pop("_next_history")
        if args.chain:
            history = next_history
        report["cases"].append(result)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"{case['id']} {'PASS' if result['passed'] else 'FAIL'} {result['elapsed_ms']}ms "
              f"{result.get('route')}/{result.get('relation')} "
              f"{result.get('effective_question', '')} {result.get('errors', [])}", flush=True)
    await engine.dispose()
    print(f"Report: {path}", flush=True)
    return 0 if all(c["passed"] for c in report["cases"]) else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["resolve", "data"], default="resolve")
    parser.add_argument("--case", action="append")
    parser.add_argument("--output")
    parser.add_argument("--chain", action="store_true", help="Replay successive turns using actual model answers")
    raise SystemExit(asyncio.run(main(parser.parse_args())))
