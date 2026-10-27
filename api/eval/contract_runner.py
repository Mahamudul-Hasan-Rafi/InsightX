"""
eval/contract_runner.py
────────────────────────
Full-pipeline CONTRACT COVERAGE: drive reviewed cases through the REAL compiled
graph and record what every dimension of IntentContract actually resolved to —
route, relation, previous_filters, analytical_operations, presentation_action,
result_operation — alongside the SQL that ran.

    .venv/Scripts/python.exe -m eval.contract_runner
    .venv/Scripts/python.exe -m eval.contract_runner --limit 32
    .venv/Scripts/python.exe -m eval.contract_runner --case G012 M3T2 X05
    .venv/Scripts/python.exe -m eval.contract_runner --restart --pause 5

WHY THIS IS SEPARATE FROM THE EXISTING HARNESSES
────────────────────────────────────────────────
  intent_runner   scores route/relation LABELS. The classifier only — it never
                  runs retrieval, SQL generation or execution.
  gate_runner     scores the conversational gate's DESTINATION.
  leak_runner     scores ONE outcome (did a filter survive?) on designed pairs.

None answers "does every field of the contract resolve correctly, end to end,
and does the turn then actually produce the right SQL?" A label is a proxy: a
turn can be labelled correctly and still answer wrong, or be mislabelled and
still produce the right query because the model ignored irrelevant history.
This harness records the label AND the SQL AND the resolver's rewritten
question, so the two can disagree visibly.

CASES COME FROM THE REVIEWED DATASETS
─────────────────────────────────────
`intent_gold.jsonl` (65) and `orbhrm_multiturn.jsonl` (50) carry reviewed
route/relation/result_operation expectations. Those are the gold here. An
earlier draft of this file hand-wrote its own 32 cases; that made the
expectations one author's opinion rather than reviewed labels, which is exactly
the weakness a benchmark must not have.

`EXTRA` below is the deliberate exception: a small set of turns covering contract
dimensions the label datasets do not exercise end to end — `presentation_action`
(chart/pdf/excel/csv on a FRESH question, where the flag must survive the whole
pipeline) and `previous_filters=drop`. These are AUTHOR-WRITTEN and marked
`reviewed=False` in the output so nobody mistakes them for gold.

DESIGNED FOR A RUN THAT MUST FINISH
───────────────────────────────────
  * PREFLIGHT refuses to start unless the datasource answers a live query, the
    schema has an index, and the embedding model responds. A run that cannot
    embed cannot retrieve, so every case would fail for a reason that has
    nothing to do with the contract — a scorecard that looks like a verdict on
    the pipeline but is really a verdict on an Ollama host.
  * RETRY with backoff per case, for transient provider failures.
  * CHECKPOINT after every case; a re-run resumes and fills only the gaps.
  * PAUSE between cases, to stay under provider rate limits.
  * Exits NON-ZERO if any case is UNFINISHED. A missing case is not a result.

WHAT IS AND IS NOT SCORED
─────────────────────────
`route` and `relation` are scored against the dataset's reviewed expectation
(and `result_operation` where the dataset states one). The remaining contract
fields are RECORDED, not scored — there is no reviewed gold for them, and
inventing one here would turn an observation into a false gate.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

from eval import leak_runner as LR
from eval.intent_runner import build_messages

_DATASETS = Path(__file__).resolve().parent / "datasets"
_RESULTS = Path(__file__).resolve().parent / "results"

# Contract dimensions the reviewed label datasets do not exercise end to end.
# AUTHOR-WRITTEN — reported as reviewed=False.
EXTRA: list[dict[str, Any]] = [
    dict(id="X01", question="Show the distribution of employee status as a pie chart",
         history=[], expected={"route": "sql_query", "relation": "new_topic"},
         probes="presentation_action: chart"),
    dict(id="X02", question="How many employees joined in 2023 and generate a pdf report",
         history=[], expected={"route": "sql_query", "relation": "new_topic"},
         probes="presentation_action: export_pdf (combined request)"),
    dict(id="X03", question="Show employee counts by division and build an excel report",
         history=[], expected={"route": "sql_query", "relation": "new_topic"},
         probes="presentation_action: export_excel (combined request)"),
    dict(id="X04", question="List all designations and export that as csv",
         history=[], expected={"route": "sql_query", "relation": "new_topic"},
         probes="presentation_action: export_csv (combined request)"),
    # Regression probe: the MEASURE must be kept while the employee FILTER is
    # dropped. The field-level resolver should preserve follow_up and compose
    # a standalone request without that employee restriction.
    dict(id="X05", question="Show the same count for all employees",
         history=[{"user": "How many leave days did employee 000041 take in 2023?",
                   "assistant_summary": "Employee 000041 took 12 leave days in 2023.",
                   "route": "sql_query", "relation": "new_topic", "outcome": "returned_result"}],
         previous_result={"available": True, "row_count": 1, "columns": ["LEAVE_DAYS"]},
         expected={"route": "sql_query", "relation": "follow_up"},
         probes="previous_filters: drop (measure kept, filter dropped)"),
    dict(id="X06", question="What is the capital of Bangladesh?", history=[],
         expected={"route": "clarification_required"},
         probes="out-of-domain refusal reaches the user"),
]


def load_cases(sources: list[str]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for name in sources:
        if name == "extra":
            for c in EXTRA:
                cases.append({**c, "source": "extra", "reviewed": False})
            continue
        path = _DATASETS / f"{name}.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                cases.append({**row, "source": name, "reviewed": True,
                              "probes": row.get("probe") or row.get("conversation_desc") or ""})
    return cases



def select(cases: list[dict[str, Any]], *, multiturn: bool, limit: int | None) -> list[dict[str, Any]]:
    """
    Filter to multi-turn cases and, when limiting, spread the subset across
    (route, relation) groups instead of taking the first N.

    Taking the first N would silently skew the run toward whichever file was
    loaded first and whichever routes happen to cluster at the top of it — a
    scorecard over an unrepresentative slice. Round-robin over the groups is
    deterministic, so two runs of the same limit are comparable.
    """
    if multiturn:
        cases = [c for c in cases if c.get("history")]
    if not limit or limit >= len(cases):
        return cases

    groups: dict[tuple[str, str], list[dict]] = {}
    for c in cases:
        exp = c.get("expected") or {}
        groups.setdefault((exp.get("route", ""), exp.get("relation", "")), []).append(c)

    picked, keys = [], sorted(groups)
    while len(picked) < limit:
        progressed = False
        for k in keys:
            if groups[k]:
                picked.append(groups[k].pop(0))
                progressed = True
                if len(picked) == limit:
                    break
        if not progressed:
            break
    # Keep the dataset's own order in the report, not the round-robin order.
    order = {id(c): i for i, c in enumerate(cases)}
    return sorted(picked, key=lambda c: order[id(c)])


# ── Preflight ────────────────────────────────────────────────────────────────

async def preflight(ds_name: str) -> str:
    """Refuse to start unless the pipeline can actually run. Returns datasource id."""
    import httpx
    from sqlalchemy import text

    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.agent.nodes.context_loader import get_datasource_runtime_config
    from app.modules.nl_query.executor import execute_sql

    print("preflight")
    async with AsyncSessionLocal() as db:
        ds_id = await LR._resolve_ds(db, ds_name)
        cfg = await get_datasource_runtime_config(ds_id, LR.TENANT, db)
        cfg["schema_name"] = LR.SCHEMA

        t0 = time.perf_counter()
        result = await execute_sql(cfg, f"SELECT COUNT(*) AS n FROM {LR.SCHEMA}.PYEMPMAS")
        print(f"   datasource   {ds_name}/{LR.SCHEMA}: {result['rows'][0][0]} employees "
              f"({int((time.perf_counter() - t0) * 1000)}ms)")

        indexed = (await db.execute(text(
            "SELECT count(*) FROM m3_table_embeddings WHERE datasource_id = :d AND schema_name = :s"
        ), {"d": ds_id, "s": LR.SCHEMA})).scalar()
        if not indexed:
            raise SystemExit(f"ABORT: {ds_name}/{LR.SCHEMA} has no indexed tables.")
        print(f"   index        {indexed} tables")

        host, embed_model = (await db.execute(text(
            "SELECT ollama_base_url, ollama_embed_model FROM tenant_model_config "
            "WHERE tenant_id = :t"), {"t": LR.TENANT})).fetchone()

    # Embeddings are the one component still on Ollama. MEASURED 2026-10-13: on a
    # wedged host a cold load exceeded 300s against budgets of seconds, and every
    # case then failed at retrieval. Warm it here, with a generous timeout, so no
    # case pays that cost — and abort loudly if it cannot be warmed.
    async with httpx.AsyncClient(timeout=900) as c:
        t0 = time.perf_counter()
        try:
            r = await c.post(f"{host}/api/embed",
                             json={"model": embed_model, "input": "preflight",
                                   "keep_alive": "120m"})
            dim = len((r.json().get("embeddings") or [[]])[0])
        except Exception as exc:
            raise SystemExit(
                f"ABORT: {embed_model} on {host} did not respond ({type(exc).__name__}). "
                f"Every case would fail at retrieval. Warm it, or point "
                f"tenant_model_config.ollama_base_url at a host that serves it."
            ) from exc
        print(f"   embeddings   {embed_model} on {host}: dim={dim} "
              f"in {int((time.perf_counter() - t0) * 1000)}ms\n")
    return ds_id


# ── One case ─────────────────────────────────────────────────────────────────

def _contract(out: dict) -> dict:
    c = out.get("intent_contract") or {}
    return {
        "route":            out.get("route") or "",
        "relation":         out.get("relation") or "",
        "previous_filters": c.get("previous_filters") or "",
        "operations":       ",".join(c.get("analytical_operations") or []),
        "presentation":     c.get("presentation_action") or "",
        "result_operation": c.get("result_operation") or "",
    }


def _install_prior(conv: str, case: dict) -> None:
    """
    Make the dataset's `previous_result` metadata reusable by the graph.

    The datasets describe a prior result (row_count, columns) without carrying
    its rows. previous_result_action turns need something to reuse, so synthesise
    rows of the stated shape — the CONTRACT is what is under test here, not the
    values.
    """
    meta = case.get("previous_result") or {}
    if not meta.get("available"):
        return
    cols = list(meta.get("columns") or ["VALUE"])
    rows = [[f"r{i}c{j}" for j in range(len(cols))]
            for i in range(min(int(meta.get("row_count") or 1), 20))]
    prior_q = ""
    for turn in reversed(case.get("history") or []):
        if turn.get("user"):
            prior_q = turn["user"]
            break
    LR._PRIOR[conv] = {
        "question": prior_q, "narrative": "", "columns": cols, "rows": rows,
        "row_count": int(meta.get("row_count") or len(rows)),
        "visualization": None, "sql": f"SELECT {', '.join(cols)} FROM prior",
    }


async def _attempt(case: dict, ds_id: str) -> dict:
    conv = str(uuid.uuid4())
    _install_prior(conv, case)
    try:
        out = await LR._invoke(case["question"], build_messages(case.get("history")), ds_id, conv)
    finally:
        LR._PRIOR.pop(conv, None)

    exp = case.get("expected") or {}
    got = _contract(out)
    scored_rel = bool(exp.get("relation"))
    scored_rop = bool(exp.get("result_operation"))
    return {
        "id": case["id"], "source": case["source"], "reviewed": case["reviewed"],
        "question": case["question"], "probes": case.get("probes", ""),
        "expected_route": exp.get("route", ""), "expected_relation": exp.get("relation", ""),
        "expected_result_operation": exp.get("result_operation", ""),
        **got,
        "route_ok":    got["route"] == exp.get("route", ""),
        "relation_ok": (not scored_rel) or got["relation"] == exp["relation"],
        "result_operation_ok": (not scored_rop) or got["result_operation"] == exp["result_operation"],
        "source_stage": out.get("intent_source") or "",
        "escalations": ",".join(out.get("intent_escalations") or []),
        "notes":       ",".join(out.get("intent_notes") or []),
        "effective_question": out.get("effective_question") or "",
        "sql":        (out.get("generated_sql") or "").replace("\n", " ")[:400],
        "row_count":  out.get("row_count"),
        "narrative":  (out.get("narrative") or "")[:200],
        "error":      (out.get("error_message") or out.get("execution_error") or "")[:200],
    }


async def run_case(case: dict, ds_id: str, attempts: int) -> dict:
    """Retry with backoff — a transient provider failure is not a verdict."""
    last = ""
    for attempt in range(1, attempts + 1):
        t0 = time.perf_counter()
        try:
            r = await _attempt(case, ds_id)
            if r["error"].startswith(("TimeoutError", "ReadTimeout", "ConnectError",
                                      "APIConnectionError", "RateLimitError")):
                raise RuntimeError(r["error"])
            r["attempts"], r["ms"] = attempt, int((time.perf_counter() - t0) * 1000)
            return r
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                backoff = 10 * attempt
                print(f"      attempt {attempt} failed ({last[:70]}) — retry in {backoff}s",
                      flush=True)
                await asyncio.sleep(backoff)
    exp = case.get("expected") or {}
    return {"id": case["id"], "source": case["source"], "reviewed": case["reviewed"],
            "question": case["question"], "probes": case.get("probes", ""),
            "expected_route": exp.get("route", ""), "expected_relation": exp.get("relation", ""),
            "route": "", "relation": "", "route_ok": False, "relation_ok": False,
            "result_operation_ok": False, "attempts": attempts,
            "error": f"UNFINISHED after {attempts} attempts: {last}"}


# ── Report ───────────────────────────────────────────────────────────────────

def report(results: list[dict]) -> int:
    unfinished = [r for r in results if str(r.get("error", "")).startswith("UNFINISHED")]
    done = [r for r in results if r not in unfinished]
    reviewed = [r for r in done if r["reviewed"]]

    def pct(ok, n):
        return f"{ok}/{n} = {ok / n * 100:.1f}%" if n else "-"

    print("\n" + "─" * 78)
    print(f"cases                {len(results)}  ({len(done)} completed, {len(unfinished)} UNFINISHED)")
    print(f"route    (reviewed)  {pct(sum(r['route_ok'] for r in reviewed), len(reviewed))}")
    rel = [r for r in reviewed if r["expected_relation"]]
    print(f"relation (reviewed)  {pct(sum(r['relation_ok'] for r in rel), len(rel))}")
    rop = [r for r in reviewed if r.get("expected_result_operation")]
    print(f"result_op(reviewed)  {pct(sum(r['result_operation_ok'] for r in rop), len(rop))}")
    extra = [r for r in done if not r["reviewed"]]
    if extra:
        print(f"route    (authored)  {pct(sum(r['route_ok'] for r in extra), len(extra))}"
              f"   <- author-written, not reviewed gold")

    errored = [r for r in done if r.get("error")]
    no_sql = [r for r in done if r["route"] == "sql_query" and not r.get("sql")]
    print(f"turns with an error  {len(errored)}")
    print(f"sql_query, no SQL    {len(no_sql)}  <- routed to the pipeline, produced nothing")

    for field in ("route", "relation", "previous_filters", "presentation", "result_operation"):
        print(f"{field:20} seen: {', '.join(sorted({r.get(field) or '-' for r in done}))}")

    for title, group in (
        ("ROUTE MISMATCH", [r for r in done if not r["route_ok"]]),
        ("RELATION MISMATCH", [r for r in rel if not r["relation_ok"]]),
        ("ERRORED", errored), ("UNFINISHED", unfinished),
    ):
        if group:
            print(f"\n{title}:")
            for r in group:
                tag = "" if r["reviewed"] else " (authored)"
                print(f"   {r['id']:6}{tag} {r['question'][:48]:50} "
                      f"want={r['expected_route']}/{r['expected_relation'] or '-'}  "
                      f"got={r.get('route') or '-'}/{r.get('relation') or '-'}")
                if r.get("error"):
                    print(f"          {r['error'][:110]}")
    return 1 if unfinished else 0


# ── Entry point ──────────────────────────────────────────────────────────────

async def amain(args) -> int:
    LR._preload()
    ds_id = await preflight(args.datasource)

    out_path = Path(args.out) if args.out else _RESULTS / "contract_coverage.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    previous: dict[str, dict] = {}
    if out_path.exists() and not args.restart:
        previous = {r["id"]: r for r in json.loads(out_path.read_text(encoding="utf-8"))
                    if not str(r.get("error", "")).startswith("UNFINISHED")}
        if previous:
            print(f"resuming — {len(previous)} case(s) already completed\n")

    cases = load_cases(args.source)
    if args.case:
        cases = [c for c in cases if c["id"] in args.case]
    if args.exclude_from:
        # Re-test on turns a previous run never saw. Measuring a fix on the very
        # cases it was designed against proves only that it was designed against
        # them; a held-out set is what shows it generalised.
        seen = {r["id"] for r in json.loads(Path(args.exclude_from).read_text(encoding="utf-8"))}
        cases = [c for c in cases if c["id"] not in seen]
        print(f"excluding {len(seen)} case(s) already run in {Path(args.exclude_from).name}")
    cases = select(cases, multiturn=args.multiturn, limit=args.limit)

    results: list[dict] = []
    for i, case in enumerate(cases, 1):
        if case["id"] in previous:
            results.append(previous[case["id"]])
            continue
        r = await run_case(case, ds_id, args.attempts)
        results.append(r)
        ok = r.get("route_ok") and r.get("relation_ok") and r.get("result_operation_ok")
        print(f"{'ok' if ok else 'XX'} {r['id']:6} [{i:3}/{len(cases)}] {r.get('ms', 0):6}ms  "
              f"route={r.get('route') or '-':22} rel={r.get('relation') or '-':10} "
              f"src={r.get('source_stage') or '-':22} {r['probes'][:34]}", flush=True)
        out_path.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
        if i < len(cases):
            await asyncio.sleep(args.pause)

    out_path.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    print(f"\nwrote {out_path}")
    return report(results)


def main() -> int:
    p = argparse.ArgumentParser(description="Full-pipeline intent-contract coverage")
    p.add_argument("--datasource", default="HR Database")
    p.add_argument("--source", nargs="*",
                   default=["intent_gold", "orbhrm_multiturn", "extra"],
                   help="Datasets to draw from; 'extra' adds the author-written dimension cases.")
    p.add_argument("--case", nargs="*")
    p.add_argument("--limit", type=int,
                   help="Cap the run at N cases, spread across (route, relation) groups.")
    p.add_argument("--multiturn", action="store_true",
                   help="Only cases that carry conversation history.")
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--pause", type=float, default=3.0)
    p.add_argument("--restart", action="store_true")
    p.add_argument("--exclude-from", help="Skip case ids present in this results JSON.")
    p.add_argument("--out")
    return asyncio.run(amain(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
