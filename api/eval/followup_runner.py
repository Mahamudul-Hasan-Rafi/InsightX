"""
eval/followup_runner.py
────────────────────────
Follow-ups answered from the PREVIOUS result, measured three ways on a real
datasource:

  read      flag off — the narrative model reads the stored table (the old path)
  inmemory  flag on  — SQL over an in-memory DuckDB copy (inmemory_result.py)
  requery   flag on, in-memory forced to refuse — every answer re-runs the full
            SQL pipeline against the database (the slow, always-correct reference)

DESIGN
──────
* Turn 1 is CONTROLLED: its verified golden SQL is executed and that result is
  served as "the previous result" (from memory — nothing is written to
  chat_messages). A turn-1 generation mistake therefore cannot contaminate a
  measurement that is about turn 2.
* Turn 2 runs through the WHOLE graph exactly as chat does: deterministic gate,
  classifier, guards, then previous_result_node or the SQL pipeline. Routing is
  part of what is measured, and every record says which path answered.
* The EXPECTED answer comes from Oracle: each case's answer_sql runs over the
  turn-1 query as a subquery. A case passes when every expected value is
  visible to the user — in the narrative, or in the result table when the turn
  re-queried. Numbers match within rounding; text matches case-insensitively.

USAGE
  .venv/Scripts/python.exe -m eval.followup_runner --datasource "HR Test DB Dump" --repeat 2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover
    pass

import logging  # noqa: E402
logging.basicConfig(level=logging.WARNING, format="  | %(name)s: %(message)s")

RESULTS_DIR = Path(__file__).resolve().parent / "results" / "final"
TENANT = "InsightX"
MODES = ("read", "inmemory", "requery")


# ── Scoring (pure, unit tested) ──────────────────────────────────────────────

_NUM_RE = re.compile(r"(?<![A-Za-z])[-+]?\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> list[float]:
    out = []
    for m in _NUM_RE.finditer(text or ""):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return out


def number_matches(expected: float, seen: list[float]) -> bool:
    """Equal, or the same value rounded to 2 / 1 / 0 decimals."""
    cands = {round(expected, 2), round(expected, 1), float(round(expected))}
    return any(abs(s - expected) < 0.006 or s in cands for s in seen)


def is_visible(expected_rows: list[list[Any]], narrative: str, table_rows: list[list[Any]]) -> tuple[bool, list[str]]:
    """Every expected value appears in what the user is shown. Returns (ok, missing)."""
    table_text = " ".join(" ".join("" if v is None else str(v) for v in r) for r in (table_rows or []))
    visible = f"{narrative or ''} {table_text}"
    seen_nums = numbers_in(visible)
    missing: list[str] = []
    for row in expected_rows:
        for v in row:
            if v is None:
                continue
            if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
                if not number_matches(float(v), seen_nums):
                    missing.append(str(v))
            elif str(v).strip().lower() not in visible.lower():
                missing.append(str(v))
    return (not missing), missing


# ── Replay ───────────────────────────────────────────────────────────────────

async def _resolve(name: str):
    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal
    from app.modules.datasources.service import get_datasource_runtime_config
    async with AsyncSessionLocal() as db:
        row = (await db.execute(text(
            "SELECT id::text, default_schema FROM datasources WHERE name=:n AND tenant_id=:t AND is_active "
            "ORDER BY created_at DESC LIMIT 1"), {"n": name, "t": TENANT})).first()
        if not row:
            raise SystemExit(f"datasource {name!r} not found")
        cfg = await get_datasource_runtime_config(row[0], TENANT, db)
    cfg["schema_name"] = row[1]
    return row[0], row[1], cfg


async def _sql(cfg: dict, sql: str) -> tuple[list[str], list[list[Any]]]:
    from app.modules.nl_query.executors import get_executor
    r = await get_executor(cfg["engine"]).execute(config=cfg, sql=sql)
    return list(r.columns), [list(x) for x in r.rows]


async def run_turn2(case, mode, ds_id, schema, cols1, rows1, recorder) -> dict:
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.runnables import RunnableConfig
    from app.core.config import settings
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.agent.graph import get_graph
    from app.modules.nl_query.service import _initial_state
    from eval.leak_runner import _PRIOR

    q1, sql1 = case["turn1"]
    conv = str(uuid.uuid4())
    _PRIOR[conv] = {"question": q1, "narrative": f"Returned {len(rows1)} rows.", "columns": cols1,
                    "rows": rows1, "row_count": len(rows1), "visualization": None, "sql": sql1,
                    "engine": "oracle", "masked_columns": []}
    history = [HumanMessage(content=q1),
               AIMessage(content=f"Returned {len(rows1)} rows.",
                         additional_kwargs={"sql": sql1, "route": "sql_query", "relation": "new_topic",
                                            "failed": False, "has_result": True})]
    settings.previous_result_inmemory_enabled = mode in ("inmemory", "requery")
    # NOT cleared here: the caller sets recorder["_force_refuse"] for requery
    # mode just before this call (clearing it was a harness bug — "requery"
    # silently ran the in-memory path).
    state = _initial_state(ds_id, schema, case["question"], TENANT, "eval-followup",
                           history=history, allowed_tables=None, conversation_id=conv)
    t0 = time.perf_counter()
    async with AsyncSessionLocal() as db:
        try:
            out = await get_graph().ainvoke(state, config=RunnableConfig(configurable={"db": db}))
        except Exception as exc:
            await db.rollback()
            out = {"error_message": f"{type(exc).__name__}: {exc}"}
    _PRIOR.pop(conv, None)
    requeried = bool(out.get("generated_sql"))
    return {
        "seconds": round(time.perf_counter() - t0, 1),
        "route": out.get("route"), "path": "sql_pipeline" if requeried else "previous_result",
        "narrative": out.get("narrative") or "", "table_rows": out.get("rows") if requeried else [],
        "generated_sql": out.get("generated_sql") or "", "error": out.get("error_message") or out.get("execution_error") or "",
        "intent_reason": out.get("intent_reason") or "", "notes": out.get("intent_notes") or [],
        "inmemory": dict(recorder),
    }


def _install_recorders(recorder: dict) -> None:
    """Record what the in-memory path did; in `requery` mode make it refuse."""
    from app.modules.nl_query.agent.nodes import previous_result_node as prn
    from app.modules.nl_query.inmemory_result import InMemoryOutcome, answer_from_previous

    async def wrapped(**kw):
        if recorder.get("_force_refuse"):
            recorder.update(refusal="forced_requery")
            return InMemoryOutcome(refusal="forced_requery")
        out = await answer_from_previous(**kw)
        recorder.update(refusal=out.refusal, sql=out.sql, rows=[[str(v) for v in r] for r in out.rows])
        return out

    prn.answer_from_previous = wrapped


async def _amain(a) -> int:
    from eval.datasets.orbhrm_followup import FOLLOWUP_CASES
    from eval.leak_runner import _preload

    _preload()                      # also installs the in-memory previous-result store
    recorder: dict = {}
    _install_recorders(recorder)
    ds_id, schema, cfg = await _resolve(a.datasource)
    cases = [c for c in FOLLOWUP_CASES if not a.case or c["id"] in a.case]
    modes = a.modes or list(MODES)
    print(f"Datasource {a.datasource} ({ds_id}, schema {schema}); {len(cases)} cases × {modes} × {a.repeat}")

    records = []
    for case in cases:
        q1, sql1 = case["turn1"]
        cols1, rows1 = await _sql(cfg, sql1)
        ans = case["answer_sql"].replace("{T_FULL}", case.get("t_full", sql1)).replace("{T}", sql1)
        _, expected = await _sql(cfg, ans)
        for rep in range(a.repeat):
            for mode in modes:
                recorder.clear()
                recorder["_force_refuse"] = mode == "requery"
                r = await run_turn2(case, mode, ds_id, schema, cols1, rows1, recorder)
                r["inmemory"].pop("_force_refuse", None)
                ok, missing = is_visible(expected, r["narrative"], r["table_rows"])
                rec = {"id": case["id"], "tags": case["tags"], "mode": mode, "repeat": rep + 1,
                       "turn1_rows": len(rows1), "expected": [[str(v) for v in row] for row in expected],
                       "pass": ok, "missing": missing, **r}
                rec["table_rows"] = [[str(v) for v in row] for row in (r["table_rows"] or [])][:30]
                records.append(rec)
                print(f"  {case['id']} r{rep + 1} {mode:8} {'PASS' if ok else 'FAIL':4} via {rec['path']:15} "
                      f"{rec['seconds']:6.1f}s  {('refusal=' + rec['inmemory'].get('refusal', '')) if rec['inmemory'] else ''}"
                      f"{'  missing=' + ','.join(missing) if missing else ''}", flush=True)

    summary = {}
    for mode in modes:
        rs = [r for r in records if r["mode"] == mode]
        secs = sorted(r["seconds"] for r in rs)
        summary[mode] = {
            "pass": sum(r["pass"] for r in rs), "trials": len(rs),
            "via_previous_result": sum(r["path"] == "previous_result" for r in rs),
            "p50_s": secs[len(secs) // 2] if secs else 0, "max_s": secs[-1] if secs else 0,
        }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"followup_{a.label}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps({"meta": {"datasource": a.datasource, "ds_id": ds_id, "schema": schema,
                                        "ran_at": datetime.now(timezone.utc).isoformat()},
                               "summary": summary, "records": records}, indent=2, default=str), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Written: {out}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Previous-result follow-up benchmark")
    p.add_argument("--datasource", default="HR Test DB Dump")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--modes", nargs="*", choices=MODES)
    p.add_argument("--case", nargs="*")
    p.add_argument("--label", default="run")
    return asyncio.run(_amain(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
