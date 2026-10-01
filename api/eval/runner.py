"""
eval/runner.py
───────────────
E1 harness entry point. Executes the golden set against the live NL→SQL
pipeline and emits a scorecard.

    .venv/Scripts/python.exe -m eval.runner --baseline
    .venv/Scripts/python.exe -m eval.runner --compare
    .venv/Scripts/python.exe -m eval.runner --case P24 -v
    .venv/Scripts/python.exe -m eval.runner --category analytical

Design decisions worth knowing before editing
─────────────────────────────────────────────
1. **The compiled graph is invoked directly**, not `service.run_query()`.
   run_query() inserts an `NLQueryHistory` row per call, which would pollute
   production history AND feed the few-shot / suggestion stores with eval
   traffic — i.e. running the eval would change the thing being evaluated.
   Invoking the graph reproduces the identical pipeline without that write.

2. **Read-only.** The only statements this harness issues against the target
   datasource are the golden SELECT and whatever SELECT the pipeline generated.
   The pipeline's own safety_validator still blocks DML on the generated side;
   the golden side is asserted to be a lone SELECT before execution.

3. **Sequential, not concurrent.** Cases run one at a time. Concurrency would
   contend on the same Oracle pool and make latency measurements meaningless —
   and latency per case is part of the scorecard (spec §9).

4. **Golden failures are not model failures.** If the golden SQL itself errors,
   the case is recorded ERROR_GOLDEN and excluded from the accuracy denominator,
   so a harness/data defect can never be misread as a pipeline regression.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import traceback
from datetime import datetime, timezone
from typing import Any
from pathlib import Path

_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))

# Scorecards contain non-ASCII (arrows, box drawing) and Windows consoles
# default to cp1252, which raises UnicodeEncodeError mid-report — after the
# expensive run has already completed. Force UTF-8 so a 20-minute baseline is
# never lost to a console codec.
# Surface pipeline INFO logs (semantic-critic verdicts, retry reasons, join-path
# dedup counts). Without this the harness reports WHAT failed but gives no
# insight into WHY — and several nodes log their decisions at INFO.
import logging  # noqa: E402
logging.basicConfig(level=logging.INFO, format="  | %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from langchain_core.runnables import RunnableConfig  # noqa: E402

from eval import matcher  # noqa: E402
import importlib  # noqa: E402

# ── Which golden set to run ──────────────────────────────────────────────────
#
# EKYC was the only dataset for a long time, so this module imported its
# constants directly. ORBHRM is the schema every retrieval measurement in this
# project was actually taken on, so gating retrieval work needed a second one —
# and a gate that measures a different schema from the one being tuned is not
# a gate.
#
# The datasource is resolved by NAME at run time (_resolve_datasource_id); the
# recorded uuid is provenance only, because this harness has already been
# silently disarmed once by a datasource being deleted and re-registered under
# a new id.
_DATASETS: dict[str, dict] = {
    "ekyc": {
        "module":   "eval.datasets.ekyc_golden",
        "ds_name":  "EKYC",
        "id":       "EKYC_DATASOURCE_ID",
        "schema":   "EKYC_SCHEMA",
        "tenant":   "EKYC_TENANT",
        # Unchanged filename — the existing stored baseline stays valid.
        "baseline": "baseline.json",
    },
    "orbhrm": {
        "module":   "eval.datasets.orbhrm_golden",
        "ds_name":  "HR Database",
        "id":       "ORBHRM_DATASOURCE_ID",
        "schema":   "ORBHRM_SCHEMA",
        "tenant":   "ORBHRM_TENANT",
        # A SEPARATE baseline file, deliberately. One baseline per dataset, or
        # an ORBHRM run would overwrite the EKYC baseline and --compare would
        # silently diff two different schemas against each other.
        "baseline": "baseline-orbhrm.json",
    },
}


class _Active:
    """
    The dataset this process is running.

    Set once by main() before any case is loaded; every other function reads it
    rather than importing one dataset's constants directly. That indirection is
    the whole point — the previous shape made "which schema does the gate
    measure" an import statement, which is not a thing anyone thinks to check.
    """
    key       = "ekyc"
    ds_name   = ""
    ds_id     = ""
    schema    = ""
    tenant    = ""
    cases_for = staticmethod(lambda **kw: [])
    baseline_file: Path


def _select_dataset(key: str) -> None:
    spec = _DATASETS[key]
    mod  = importlib.import_module(spec["module"])
    _Active.key           = key
    _Active.ds_name       = spec["ds_name"]
    _Active.ds_id         = getattr(mod, spec["id"])
    _Active.schema        = getattr(mod, spec["schema"])
    _Active.tenant        = getattr(mod, spec["tenant"])
    _Active.cases_for     = mod.cases_for
    _Active.baseline_file = RESULTS_DIR / spec["baseline"]

RESULTS_DIR  = Path(__file__).resolve().parent / "results"

# Created at import, not lazily in _write(): callers routinely redirect this
# module's stdout into results/ (e.g. `-m eval.runner --baseline > results/x.log`),
# and the shell opens that file BEFORE Python starts. If the directory only
# appeared at write time, the redirect would fail and abort a 25-minute run
# before a single case executed.
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

# Default so an import, or a caller that never touches --dataset, behaves
# exactly as before this flag existed.
_select_dataset("ekyc")

# Populated by run_cases() from the pipeline's own resolution, so the scorecard
# reports the model that ACTUALLY served the run, not what config claims.
_MODEL_SEEN: dict[str, str] = {}

# Guardrail: the golden SQL is trusted input from a repo file, but assert it is
# a single read-only statement anyway. Cheap, and it means a bad edit to the
# dataset can never issue a write against a customer database.
def _assert_read_only(sql: str, case_id: str) -> None:
    stripped = sql.strip().rstrip(";").strip()
    if ";" in stripped:
        raise ValueError(f"{case_id}: golden SQL must be a single statement")
    if not stripped.upper().startswith(("SELECT", "WITH")):
        raise ValueError(f"{case_id}: golden SQL must start with SELECT/WITH")


async def _execute_sql(db_config: dict, sql: str) -> tuple[list, list, str]:
    """
    Run one SELECT against the target datasource via the pipeline's own executor
    (so dialect quirks/quoting behave identically to production).

    Returns (columns, rows, error). `error` is "" on success.
    """
    from app.modules.nl_query.executors import get_executor
    from app.modules.nl_query.sql_validator import qualify_oracle_tables

    engine = db_config.get("engine", "postgresql")
    if engine == "oracle":
        # Same AST-level transform sql_executor_node applies before handing off,
        # so the golden and generated sides are executed under identical rules.
        try:
            sql = qualify_oracle_tables(sql, db_config.get("schema_name", ""))
        except Exception:
            pass  # transform is best-effort; fall through with the raw SQL
    try:
        result = await get_executor(engine).execute(config=db_config, sql=sql)
        return list(result.columns), [list(r) for r in result.rows], ""
    except Exception as exc:
        return [], [], f"{type(exc).__name__}: {exc}"


async def _run_pipeline(question: str, datasource_id: str, schema: str,
                        tenant: str, db) -> tuple[str, list, str, float, dict]:
    """
    Invoke the compiled LangGraph exactly as chat/nl-query do, minus history
    persistence. Returns (sql, selected_tables, error, elapsed_s, raw_state).
    """
    from app.modules.nl_query.agent.graph import get_graph
    from app.modules.nl_query.service import _initial_state

    state = _initial_state(
        datasource_id, schema, question, tenant, "eval-harness",
        allowed_tables=None,          # unrestricted: eval measures the model, not RBAC
    )
    t0 = time.perf_counter()
    try:
        out = await get_graph().ainvoke(state, config=RunnableConfig(configurable={"db": db}))
    except Exception as exc:
        return "", [], f"{type(exc).__name__}: {exc}", time.perf_counter() - t0, {}
    elapsed = time.perf_counter() - t0
    return (
        out.get("generated_sql", "") or "",
        out.get("selected_tables") or [],
        out.get("error_message", "") or "",
        elapsed,
        out,
    )


async def _resolve_datasource_id(db) -> str:
    """
    Find the active dataset's datasource by NAME, falling back to its
    recorded id.

    The dataset's recorded id is the one its ORIGINAL run used, preserved in
    the dataset for provenance (it appears in `SQL Accuracy.md`'s own URLs).
    But a datasource that is deleted and re-registered gets a NEW uuid, and
    when that happened the whole harness died on its first call with
    "Data source '713582a3-...' not found." — so the gate that is supposed to
    catch regressions could not be run at all, which is a worse failure than
    any regression it exists to detect.

    Resolving by (name, tenant) survives a re-registration; the constant stays
    as the fallback so a renamed datasource still works if the old id is live.
    """
    from sqlalchemy import text

    row = (await db.execute(
        text("""
            SELECT id::text FROM datasources
            WHERE name = :name AND tenant_id = :tid AND is_active = true
            ORDER BY created_at DESC LIMIT 1
        """),
        {"name": _Active.ds_name, "tid": _Active.tenant},
    )).scalar()

    if row and row != _Active.ds_id:
        print(f"note: {_Active.ds_name} datasource resolved by name to {row} "
              f"(dataset records {_Active.ds_id})")
    return row or _Active.ds_id


async def run_cases(cases: list[dict], verbose: bool = False, repeat: int = 1) -> dict:
    """Execute every case and return the full scorecard payload."""
    from app.db.session import AsyncSessionLocal
    from app.modules.datasources.service import get_datasource_runtime_config

    records: list[dict] = []

    async with AsyncSessionLocal() as db:
        ds_id = await _resolve_datasource_id(db)
        db_config = await get_datasource_runtime_config(ds_id, _Active.tenant, db)
        db_config["schema_name"] = _Active.schema

        for n, case in enumerate(cases, 1):
            cid = case["id"]
            print(f"[{n:>2}/{len(cases)}] {cid} ({case['category']}) … ", end="", flush=True)

            if "sql" not in _MODEL_SEEN:
                from app.core.llm_factory import resolve_model_name
                try:
                    _MODEL_SEEN["sql"] = await resolve_model_name(
                        purpose="sql", tenant_id=_Active.tenant, db=db)
                except Exception:
                    _MODEL_SEEN["sql"] = "unresolved"

            _assert_read_only(case["golden_sql"], cid)
            g_cols, g_rows, g_err = await _execute_sql(db_config, case["golden_sql"])

            if g_err:
                # Harness/data defect — never counted against the model.
                rec = dict(case_id=cid, category=case["category"],
                           baseline_grade=case["baseline_grade"], tags=case["tags"],
                           outcome=matcher.ERROR_GOLDEN, detail=g_err,
                           elapsed_s=0.0, generated_sql="", selected_tables=[])
                records.append(rec)
                print(f"ERROR_GOLDEN — {g_err[:70]}")
                continue

            # ── Repeat runs ─────────────────────────────────────────────
            # The pipeline is non-deterministic even at temperature=0 (cloud
            # provider routing): the SAME question has produced materially
            # different SQL across consecutive runs — one with a spurious
            # status filter and a lookup join, another clean and minimal. A
            # single run therefore cannot distinguish a real change from noise,
            # so `repeat` trials are run and the MAJORITY outcome is scored.
            trials: list[tuple[Any, str, list, float]] = []
            for _ in range(repeat):
                sql, tables, perr, elapsed, _ = await _run_pipeline(
                    case["question"], ds_id, _Active.schema, _Active.tenant, db,
                )
                if not sql.strip():
                    r = matcher.MatchResult(outcome=matcher.FAIL_NO_SQL,
                                            detail=perr or "pipeline returned no SQL")
                else:
                    a_cols_t, a_rows_t, a_err = await _execute_sql(db_config, sql)
                    if a_err:
                        r = matcher.MatchResult(outcome=matcher.FAIL_EXEC, detail=a_err)
                    else:
                        r = matcher.compare_results(g_rows, a_rows_t, case["golden_sql"])
                trials.append((r, sql, tables, elapsed))

            # Majority vote on the outcome. Ties resolve to the FIRST trial's
            # outcome rather than to PASS: a case that only sometimes passes is
            # not a passing case, and optimistic tie-breaking would manufacture
            # exactly the false improvement this whole mechanism exists to
            # prevent.
            outcomes = [t[0].outcome for t in trials]
            winner = max(sorted(set(outcomes), key=outcomes.index), key=outcomes.count)
            res, sql, tables, elapsed = next(t for t in trials if t[0].outcome == winner)
            a_cols = []
            stability = outcomes.count(winner) / len(outcomes)

            rec = dict(
                case_id=cid, category=case["category"],
                baseline_grade=case["baseline_grade"], tags=case["tags"],
                outcome=res.outcome,
                match_unordered=res.match_unordered, match_ordered=res.match_ordered,
                golden_rows=res.golden_rows or len(g_rows), actual_rows=res.actual_rows,
                golden_cols=res.golden_cols or len(g_cols), actual_cols=res.actual_cols,
                detail=res.detail, pipeline_error=perr,
                elapsed_s=round(elapsed, 3),
                generated_sql=sql, selected_tables=tables,
                n_selected_tables=len(tables),
                trials=len(trials),
                # 1.0 = every trial agreed; <1.0 = the case is flaky and any
                # delta on it should be treated as noise until it stabilises.
                stability=round(stability, 2),
                trial_outcomes=outcomes,
            )
            records.append(rec)

            flag = "" if rec["outcome"] == matcher.PASS else "  <<"
            print(f"{rec['outcome']:<13} {elapsed:>6.2f}s{flag}")
            if verbose and rec["outcome"] != matcher.PASS:
                print(f"      detail : {res.detail}")
                print(f"      tables : {tables}")
                print(f"      sql    : {sql[:400]}")

    return _build_scorecard(records)


def _build_scorecard(records: list[dict]) -> dict:
    """Aggregate per-case records into the scorecard (spec §9 reporting shape)."""
    # Denominator excludes ERROR_GOLDEN (harness defect) and NA cases (vacuous).
    # A case is scored unless its GOLDEN sql failed (a harness/data defect must
    # never read as a pipeline regression).
    #
    # baseline_grade == "NA" is additionally excluded ONLY when the dataset has
    # human grades to stay comparable with. The exclusion exists so accuracy can
    # be compared against the human baseline run; a dataset with NO human
    # baseline has nothing to stay comparable to, and excluding every case there
    # reports "0.0% (0/0 scored)" while 11 cases passed — which is what the
    # ORBHRM set did on its first run, because every case in it is "NA" by
    # design (inventing grades for a schema nobody graded would put a number in
    # the scorecard that nothing measured).
    has_human_grades = any(r["baseline_grade"] in ("PASS", "FAIL") for r in records)
    scored = [
        r for r in records
        if r["outcome"] != matcher.ERROR_GOLDEN
        and (not has_human_grades or r["baseline_grade"] != "NA")
    ]
    passed = [r for r in scored if r["outcome"] == matcher.PASS]

    by_category: dict[str, dict] = {}
    for r in scored:
        b = by_category.setdefault(r["category"], {"total": 0, "passed": 0})
        b["total"] += 1
        b["passed"] += int(r["outcome"] == matcher.PASS)
    for b in by_category.values():
        b["accuracy"] = round(100.0 * b["passed"] / b["total"], 2) if b["total"] else 0.0

    outcomes: dict[str, int] = {}
    for r in records:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1

    lat = sorted(r["elapsed_s"] for r in records if r.get("elapsed_s"))
    def pct(p: float) -> float:
        if not lat:
            return 0.0
        return round(lat[min(len(lat) - 1, int(len(lat) * p))], 2)

    # Where the deterministic scorer disagrees with the human baseline grade.
    divergences = [
        {"case_id": r["case_id"], "human": r["baseline_grade"],
         "harness": r["outcome"], "detail": r["detail"]}
        for r in scored
        if (r["baseline_grade"] == "PASS") != (r["outcome"] == matcher.PASS)
    ]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # Was hardcoded "EKYC", so an ORBHRM run's scorecard claimed to be an
        # EKYC one while querying ORBHRM.PYEMPMAS — the surest way to file one
        # schema's numbers under the other.
        "datasource":   f"{_Active.ds_name} ({_Active.schema})",
        # Recorded per run: two scorecards are only comparable under the same
        # model. A config change mid-project silently invalidated an earlier
        # measurement, which is why this is captured rather than assumed.
        "sql_model":    _MODEL_SEEN.get("sql", "unknown"),
        "totals": {
            "cases_run": len(records),
            "scored":    len(scored),
            "passed":    len(passed),
            "accuracy":  round(100.0 * len(passed) / len(scored), 2) if scored else 0.0,
        },
        "by_category":   by_category,
        "outcomes":      outcomes,
        "latency_s":     {"p50": pct(0.50), "p95": pct(0.95),
                          "max": round(lat[-1], 2) if lat else 0.0},
        "divergence_from_human_baseline": divergences,
        "records": records,
    }


def _render_markdown(sc: dict) -> str:
    t = sc["totals"]
    out = [
        "# E1 Scorecard — InsightX NL→SQL",
        "",
        f"- Generated: `{sc['generated_at']}`",
        f"- SQL model: `{sc.get('sql_model','unknown')}`",
        f"- Datasource: **{sc['datasource']}** (single-datasource limitation — see eval/README.md §2)",
        f"- **Accuracy: {t['accuracy']}%** ({t['passed']}/{t['scored']} scored; {t['cases_run']} run)",
        f"- Latency: p50 {sc['latency_s']['p50']}s · p95 {sc['latency_s']['p95']}s · max {sc['latency_s']['max']}s",
        "",
        "## By category", "",
        "| Category | Passed | Total | Accuracy |", "| --- | --- | --- | --- |",
    ]
    for cat in ("simple", "join", "nested", "analytical"):
        b = sc["by_category"].get(cat)
        if b:
            out.append(f"| {cat} | {b['passed']} | {b['total']} | {b['accuracy']}% |")
    out += ["", "## Outcome distribution", "", "| Outcome | Count |", "| --- | --- |"]
    for k, v in sorted(sc["outcomes"].items(), key=lambda kv: -kv[1]):
        out.append(f"| `{k}` | {v} |")

    out += ["", "## Per-case", "",
            "| Case | Cat | Human | Harness | Rows g/a | Tables | Stability | Time |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in sc["records"]:
        out.append(
            f"| {r['case_id']} | {r['category']} | {r['baseline_grade']} | "
            f"`{r['outcome']}` | {r.get('golden_rows','?')}/{r.get('actual_rows','?')} | "
            f"{r.get('n_selected_tables','-')} | "
            f"{'—' if r.get('trials',1) < 2 else str(int(r.get('stability',1)*100)) + '%'} | "
            f"{r.get('elapsed_s','-')}s |"
        )

    if sc["divergence_from_human_baseline"]:
        out += ["", "## Divergence from the human baseline",
                "", "Expected — the human grade was a semantic judgment, the harness is "
                "deterministic (eval/README.md §2). Listed for transparency, not as errors.",
                "", "| Case | Human | Harness | Detail |", "| --- | --- | --- | --- |"]
        for d in sc["divergence_from_human_baseline"]:
            out.append(f"| {d['case_id']} | {d['human']} | `{d['harness']}` | {d['detail'][:90]} |")
    return "\n".join(out) + "\n"


def _write(sc: dict, baseline: bool) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = sc["generated_at"].replace(":", "-").replace(".", "-")
    jpath = RESULTS_DIR / (_Active.baseline_file.name if baseline
                       else f"run-{_Active.key}-{stamp}.json")
    jpath.write_text(json.dumps(sc, indent=2, default=str), encoding="utf8")
    mpath = jpath.with_suffix(".md")
    mpath.write_text(_render_markdown(sc), encoding="utf8")
    return jpath


def _compare(sc: dict) -> int:
    """Diff against the stored baseline. Returns a process exit code."""
    if not _Active.baseline_file.exists():
        print("No baseline found — run with --baseline first.")
        return 2
    base = json.loads(_Active.baseline_file.read_text(encoding="utf8"))
    bmap = {r["case_id"]: r["outcome"] for r in base["records"]}
    regressions, fixes = [], []
    for r in sc["records"]:
        was, now = bmap.get(r["case_id"]), r["outcome"]
        if was == matcher.PASS and now != matcher.PASS:
            regressions.append((r["case_id"], was, now))
        elif was and was != matcher.PASS and now == matcher.PASS:
            fixes.append((r["case_id"], was, now))

    print(f"\nBaseline {base['totals']['accuracy']}%  →  Now {sc['totals']['accuracy']}%")
    for cid, was, now in fixes:
        print(f"  FIXED       {cid}: {was} → {now}")
    for cid, was, now in regressions:
        print(f"  REGRESSION  {cid}: {was} → {now}")
    if regressions:
        print(f"\nFAIL — {len(regressions)} regression(s). Blocking per spec §5 (E1 is a blocking gate).")
        return 1
    print("\nOK — no regressions.")
    return 0


async def _amain(args) -> int:
    ids = ({c.strip().upper() for c in args.case.split(",") if c.strip()}
           if args.case else None)
    if args.failures:
        ids = {c["id"] for c in _Active.cases_for() if c["baseline_grade"] == "FAIL"}
        print("Fast loop: known-failure cases only. This measures LIFT, not "
              "regression — run a full pass before merging.\n")
    cases = _Active.cases_for(category=args.category, only_ids=ids)
    if not cases:
        print("No cases matched the filter.")
        return 2
    print(f"Running {len(cases)} case(s) against {_Active.ds_name} ({_Active.schema}) ..." + "\n")
    sc = await run_cases(cases, verbose=args.verbose, repeat=max(1, args.repeat))
    print("\n" + _render_markdown(sc))
    if args.baseline or args.compare:
        path = _write(sc, baseline=args.baseline)
        print(f"Written: {path}")
    return _compare(sc) if args.compare else 0


def main() -> int:
    p = argparse.ArgumentParser(description="E1 — NL→SQL execution-match eval harness")
    p.add_argument("--baseline", action="store_true", help="Store this run as THE baseline.")
    p.add_argument("--compare",  action="store_true", help="Diff against the stored baseline; non-zero exit on regression.")
    p.add_argument(
        "--case",
        help=(
            "Run specific case(s) by id — one (P24) or a comma-separated "
            "list (P01,P07,P09). A list is what makes bisecting a regression "
            "affordable: the 7 cases that actually regressed cost ~5 minutes "
            "per commit instead of the full 30."
        ),
    )
    p.add_argument("--category", choices=["simple", "join", "nested", "analytical"])
    p.add_argument(
        "--failures", action="store_true",
        help=(
            "Fast iteration loop: run ONLY the 5 cases that fail at baseline "
            "(P02/P10/P13/P24/P27). ~5 min instead of ~25. NOTE: this proves "
            "LIFT but cannot prove ZERO REGRESSION — the 24 passing cases are "
            "the regression guard. Run a full pass before merging a phase."
        ),
    )
    p.add_argument(
        "--repeat", type=int, default=1, metavar="N",
        help=(
            "Run each case N times and score the MAJORITY outcome. The pipeline "
            "is non-deterministic even at temperature=0 (cloud provider routing): "
            "the same question has produced materially different SQL across runs, "
            "so a single run cannot distinguish a real improvement from noise. "
            "N=3 is usually enough to stabilise a verdict."
        ),
    )
    p.add_argument(
        "--dataset", choices=sorted(_DATASETS), default="ekyc",
        help=(
            "Which golden set to run. ekyc (default) is the original 30-case "
            "set; orbhrm is the 20-case legacy-Oracle HR set that every "
            "retrieval measurement in this project was taken on. Each keeps "
            "its OWN baseline file, so --baseline/--compare never cross "
            "schemas."
        ),
    )
    p.add_argument("-v", "--verbose", action="store_true", help="Print SQL/tables for non-passing cases.")
    args = p.parse_args()
    _select_dataset(args.dataset)

    try:
        return asyncio.run(_amain(args))
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except Exception:
        traceback.print_exc()
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
