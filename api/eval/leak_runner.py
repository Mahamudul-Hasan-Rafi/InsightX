"""
eval/leak_runner.py
────────────────────
Multi-turn FILTER-LEAK benchmark: does a restriction from turn 1 survive into
turn 2's SQL when it should not — and vanish when it should not?

WHY THIS IS SEPARATE FROM intent_runner
───────────────────────────────────────
intent_runner scores LABELS. A label is only a proxy: what the user experiences
is the SQL that actually runs. A turn can be mislabelled and still produce the
right SQL (the model ignored the irrelevant history), or labelled correctly and
still leak (the model copied a WHERE clause anyway, or a downstream check put
one back). This harness scores the outcome directly, so it measures the intent
layer, context policy, SQL generation and the critic's carry-over check
TOGETHER — exactly the chain the leak travels through.

HOW A CASE RUNS
───────────────
Two turns through the compiled graph, exactly as chat does it:
  1. turn 1 runs with no history;
  2. its outcome is rehydrated into history the way chat/service.py's
     _load_recent_history() does — narrative as content, SQL / route /
     relation / has_result in additional_kwargs;
  3. turn 2 runs with that history.
No NLQueryHistory or chat_messages rows are written (same reason as
eval/runner.py design note 1: the eval must not feed the stores it measures).

THE PREVIOUS RESULT IS SERVED FROM MEMORY. In production, turn 2 can reuse
turn 1's rows (re-chart, export, or answer from them), and the classifier is
told whether such a result exists. Those reads go to chat_messages by
conversation_id. Running without a conversation_id made every
previous_result_action turn collapse into a clarification — scored as no_sql —
on precisely the follow-ups this benchmark exists to test. Instead each case
gets its own conversation_id and the three reuse loaders are pointed at an
in-memory copy of turn 1's result (_install_prior_result_store).

SCORING TURN 2's SQL
────────────────────
The literals bound in its WHERE/HAVING clauses (sql_validator.where_bindings):
  must_not_carry  any literal containing one of these  -> LEAK  (critical)
  must_carry      no literal containing one of these   -> LOST  (high)
Substring matching on purpose: a year survives as `DATE '2023-06-01'`, as
`EXTRACT(YEAR ...) = 2023` or as `TO_DATE('01-06-2023', ...)`, and all three
are the same filter.

A turn-2 that does not reach SQL (clarification, chat) is reported as its own
outcome, never silently scored as a pass.

USAGE
─────
  .venv/Scripts/python.exe -m eval.leak_runner --repeat 3 --label v5-baseline
  .venv/Scripts/python.exe -m eval.leak_runner --case D01 -v

All repeats run in ONE process, and every pipeline module is imported before
the first case. Editing source files while a run is in progress therefore
cannot change what the run measures.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

# Windows consoles default to cp1252; the report contains non-ASCII.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover - not a reconfigurable stream
    pass

logging.basicConfig(level=logging.WARNING, format="  | %(name)s: %(message)s")

DATASET = Path(__file__).resolve().parent / "datasets" / "orbhrm_leak.jsonl"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
DS_NAME, TENANT, SCHEMA = "HR Database", "InsightX", "ORBHRM"


# ── Pure scoring (unit tested) ───────────────────────────────────────────────

def literals_in_filters(sql: str) -> set[str] | None:
    """Every literal bound in WHERE/HAVING, upper-cased. None when unparseable."""
    from app.modules.nl_query.sql_validator import where_bindings
    bindings = where_bindings(sql or "", "oracle")
    if bindings is None:
        return None
    return {v for values in bindings.values() for v in values if v}


def score_turn(case: dict[str, Any], *, route: str, sql: str, error: str) -> dict[str, Any]:
    """
    outcome: pass | leak | lost | leak+lost | no_sql | sql_error | unparseable
    """
    if route != "sql_query" or not sql:
        return {"outcome": "no_sql", "leaked": [], "lost": []}
    if error:
        return {"outcome": "sql_error", "leaked": [], "lost": []}
    lits = literals_in_filters(sql)
    if lits is None:
        return {"outcome": "unparseable", "leaked": [], "lost": []}
    leaked = [v for v in case.get("must_not_carry", []) if any(v.upper() in lit for lit in lits)]
    lost = [v for v in case.get("must_carry", []) if not any(v.upper() in lit for lit in lits)]
    outcome = ("leak+lost" if leaked and lost else "leak" if leaked
               else "lost" if lost else "pass")
    return {"outcome": outcome, "leaked": leaked, "lost": lost}


def summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_outcome = Counter(r["outcome"] for r in records)
    by_group: dict[str, Counter] = defaultdict(Counter)
    for r in records:
        by_group[r["group"]][r["outcome"]] += 1
    leaks = sum(1 for r in records if r["leaked"])
    losts = sum(1 for r in records if r["lost"])
    return {
        "trials": len(records),
        "outcomes": dict(by_outcome),
        "by_group": {g: dict(c) for g, c in by_group.items()},
        "leak_trials": leaks,       # critical
        "lost_trials": losts,       # high
        "leaked_cases": sorted({r["id"] for r in records if r["leaked"]}),
        "lost_cases": sorted({r["id"] for r in records if r["lost"]}),
    }


# ── Replay ───────────────────────────────────────────────────────────────────

# conversation_id -> turn 1's result, in the shape previous_result.load_reusable_result returns.
_PRIOR: dict[str, dict[str, Any]] = {}


def _install_prior_result_store() -> None:
    """
    Point every previous-result loader at _PRIOR instead of chat_messages.

    The loaders are imported BY NAME into three node modules, so each binding is
    replaced where it is used, plus the source module for lazy importers.
    """
    from app.modules.nl_query import previous_result as pr
    from app.modules.nl_query.agent.nodes import export_detector, intent_classifier, previous_result_node
    from app.modules.nl_query.intent.history import PreviousResultMeta

    async def meta(conversation_id: str, db) -> PreviousResultMeta:
        prior = _PRIOR.get(conversation_id)
        if not prior or not prior["rows"]:
            return PreviousResultMeta()
        return PreviousResultMeta(True, int(prior["row_count"]), tuple(prior["columns"]))

    async def reusable(*, conversation_id: str, **_kw) -> "pr.ReuseOutcome":
        prior = _PRIOR.get(conversation_id)
        if not prior or not prior["rows"]:
            return pr.ReuseOutcome(None, "none")
        return pr.ReuseOutcome(dict(prior))

    pr.load_previous_result_meta = meta
    pr.load_reusable_result = reusable
    intent_classifier.load_previous_result_meta = meta
    export_detector.load_reusable_result = reusable
    previous_result_node.load_reusable_result = reusable


def _remember_prior(conversation_id: str, question: str, out: dict[str, Any]) -> None:
    sql, rows = out.get("generated_sql") or "", out.get("rows") or []
    if sql and rows and not out.get("error_message") and not out.get("execution_error"):
        _PRIOR[conversation_id] = {
            "question": question, "narrative": out.get("narrative") or "",
            "columns": list(out.get("columns") or []), "rows": rows,
            "row_count": out.get("row_count") or len(rows),
            "visualization": out.get("visualization"), "sql": sql,
        }


def _preload() -> None:
    """Import the whole pipeline now, so later file edits cannot affect this run."""
    import app.modules.nl_query.agent.graph as graph  # noqa: F401
    import app.modules.nl_query.service  # noqa: F401
    import app.modules.datasources.service  # noqa: F401
    graph.get_graph()
    _install_prior_result_store()


def _history_after(turn1_q: str, out: dict[str, Any]) -> list:
    """Rehydrate turn 1 exactly as chat/service.py:_load_recent_history does."""
    from langchain_core.messages import AIMessage, HumanMessage
    from app.modules.nl_query.intent.contract import legacy_intent_to_route

    sql = out.get("generated_sql") or ""
    kwargs: dict[str, Any] = {"sql": sql} if sql else {}
    route = out.get("route") or legacy_intent_to_route(out.get("intent"))
    if route:
        kwargs["route"] = route
    if out.get("relation"):
        kwargs["relation"] = out["relation"]
    kwargs["failed"] = bool(out.get("error_message"))
    kwargs["has_result"] = bool(sql and not out.get("error_message") and out.get("rows"))
    return [HumanMessage(content=turn1_q),
            AIMessage(content=out.get("narrative_summary") or out.get("narrative") or "",
                      additional_kwargs=kwargs)]


async def _invoke(question: str, history: list, ds_id: str, conversation_id: str) -> dict[str, Any]:
    """
    One turn, in its OWN metadata-DB session — exactly as chat does (one session
    per turn). MEASURED: sharing one session across the whole run let a single
    failed statement poison it (PendingRollbackError), after which every later
    turn's config lookups failed and the classifier fell back to a generic
    clarification — 29 of 42 trials scored no_sql for a reason that had nothing
    to do with the pipeline under test.
    """
    from langchain_core.runnables import RunnableConfig
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.agent.graph import get_graph
    from app.modules.nl_query.service import _initial_state

    state = _initial_state(ds_id, SCHEMA, question, TENANT, "eval-leak", history=history,
                           allowed_tables=None, conversation_id=conversation_id)
    async with AsyncSessionLocal() as db:
        try:
            return await get_graph().ainvoke(state, config=RunnableConfig(configurable={"db": db}))
        except Exception as exc:
            await db.rollback()
            return {"error_message": f"{type(exc).__name__}: {exc}"}


async def run_case(case: dict[str, Any], ds_id: str, verbose: bool) -> dict[str, Any]:
    t0 = time.perf_counter()
    import uuid
    q1, q2 = case["turns"]
    conv = str(uuid.uuid4())
    out1 = await _invoke(q1, [], ds_id, conv)
    _remember_prior(conv, q1, out1)
    out2 = await _invoke(q2, _history_after(q1, out1), ds_id, conv)
    _PRIOR.pop(conv, None)
    sql2 = out2.get("generated_sql") or ""
    err2 = out2.get("execution_error") or out2.get("error_message") or ""
    scored = score_turn(case, route=out2.get("route") or "", sql=sql2, error=err2)
    rec = {
        "id": case["id"], "group": case["group"], **scored,
        "turn1_sql": out1.get("generated_sql") or "", "turn1_error": out1.get("error_message") or "",
        "turn2_route": out2.get("route"), "turn2_relation": out2.get("relation"),
        "turn2_source": out2.get("intent_source"), "turn2_notes": out2.get("intent_notes") or [],
        "turn2_escalations": out2.get("intent_escalations") or [],
        "turn2_critic": out2.get("critic_issues") or [],
        # How turn 2 was interpreted (2026-10-29): without it a LOST outcome
        # cannot say whether the resolver or SQL generation dropped the filter.
        "turn2_effective_question": out2.get("effective_question") or "",
        "turn2_followup_resolved": bool(out2.get("followup_resolved")),
        "turn2_requirements_feedback": out2.get("requirements_feedback") or "",
        "turn2_requirements_issues": out2.get("requirements_issues") or [],
        "turn2_context_note": out2.get("critic_context_note") or "",
        "turn2_sql": sql2, "turn2_error": err2,
        "turn2_result_operation": out2.get("result_operation") or "",
        "turn2_narrative": (out2.get("narrative") or "")[:300],
        "seconds": round(time.perf_counter() - t0, 1),
    }
    if verbose:
        print(json.dumps(rec, indent=2, default=str))
    return rec


async def _resolve_ds(db, name: str = DS_NAME) -> str:
    """Datasource id by name; also sets SCHEMA from that registration's default_schema."""
    global SCHEMA
    from sqlalchemy import text
    row = (await db.execute(text(
        "SELECT id::text, default_schema FROM datasources WHERE name=:n AND tenant_id=:t AND is_active "
        "ORDER BY created_at DESC LIMIT 1"), {"n": name, "t": TENANT})).first()
    if not row:
        raise SystemExit(f"datasource {name!r} not found for tenant {TENANT!r}")
    SCHEMA = row[1] or SCHEMA
    return row[0]


def render(summary: dict[str, Any], meta: dict[str, Any], records: list[dict[str, Any]]) -> str:
    lines = [
        f"# Filter-leak benchmark — {meta['label']}",
        "",
        f"- trials: {summary['trials']} ({meta['cases']} cases × {meta['repeat']} repeats)",
        f"- **LEAK trials (critical): {summary['leak_trials']}**  cases: {', '.join(summary['leaked_cases']) or 'none'}",
        f"- **LOST trials (high): {summary['lost_trials']}**  cases: {', '.join(summary['lost_cases']) or 'none'}",
        f"- outcomes: {summary['outcomes']}",
        "",
        "| case | group | outcome | relation | source | notes | leaked | lost |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in records:
        lines.append(
            f"| {r['id']} | {r['group']} | {r['outcome']} | {r['turn2_relation']} | {r['turn2_source']} | "
            f"{','.join(r['turn2_notes']) or '—'} | {','.join(r['leaked']) or '—'} | {','.join(r['lost']) or '—'} |"
        )
    return "\n".join(lines) + "\n"


async def _amain(a: argparse.Namespace) -> int:
    from app.db.session import AsyncSessionLocal
    from eval import hr_override

    # In-memory repoint of the HR registration (env vars) - see eval/hr_override.py.
    if hr_override.install():
        print("note: HR Database connection overridden from HR_DB_* environment variables")
    _preload()
    dataset = Path(a.dataset) if a.dataset else DATASET
    cases = [json.loads(l) for l in dataset.read_text(encoding="utf-8").splitlines() if l.strip()]
    if a.case:
        cases = [c for c in cases if c["id"] in set(a.case)]
    records: list[dict[str, Any]] = []
    async with AsyncSessionLocal() as db:
        ds_id = await _resolve_ds(db, a.datasource)
    # Each turn opens its own session inside run_case (see _invoke).
    for rep in range(a.repeat):
        for case in cases:
            rec = await run_case(case, ds_id, a.verbose)
            rec["repeat"] = rep + 1
            records.append(rec)
            print(f"  [{rep + 1}/{a.repeat}] {rec['id']:4} {rec['outcome']:10} "
                  f"rel={rec['turn2_relation']} {rec['seconds']}s", flush=True)
    summary = summarise(records)
    meta = {"label": a.label, "cases": len(cases), "repeat": a.repeat,
            "ran_at": datetime.now(timezone.utc).isoformat()}
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    base = RESULTS_DIR / f"leak_{a.label}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    base.with_suffix(".json").write_text(
        json.dumps({"meta": meta, "summary": summary, "records": records}, indent=2, default=str),
        encoding="utf-8")
    text_ = render(summary, meta, records)
    base.with_suffix(".md").write_text(text_, encoding="utf-8")
    print(text_)
    print(f"Written: {base.with_suffix('.json')}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Multi-turn filter-leak benchmark (ORBHRM)")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--label", default="run")
    p.add_argument("--datasource", default=DS_NAME, help="Registered datasource name; schema is read from it.")
    p.add_argument("--case", nargs="*")
    # A different case file in the same format (2026-10-29: the refinement
    # follow-up set, eval/datasets/orbhrm_refinement.jsonl).
    p.add_argument("--dataset", default="", help="JSONL case file; default orbhrm_leak.jsonl")
    p.add_argument("-v", "--verbose", action="store_true")
    return asyncio.run(_amain(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
