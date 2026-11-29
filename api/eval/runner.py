"""
eval/runner.py
───────────────
E1 harness entry point. Executes a golden suite against the live NL→SQL
pipeline and emits a scorecard.

    .venv/Scripts/python.exe -m eval.runner --baseline                 # EKYC (default suite)
    .venv/Scripts/python.exe -m eval.runner --compare
    .venv/Scripts/python.exe -m eval.runner --case P24 -v
    .venv/Scripts/python.exe -m eval.runner --category analytical
    .venv/Scripts/python.exe -m eval.runner --suite orbhrm --repeat 3 --baseline
    .venv/Scripts/python.exe -m eval.runner --suite orbhrm --retrieval-only
    .venv/Scripts/python.exe -m eval.runner --suite orbhrm_dump --retrieval-only
    .venv/Scripts/python.exe -m eval.runner --suite orbhrm_codelookup --layout v2a --repeat 2
    .venv/Scripts/python.exe -m eval.runner --dataset orbhrm-codelookup     # legacy spelling, same suite

Design decisions worth knowing before editing
─────────────────────────────────────────────
1. **The compiled graph is invoked directly**, not `service.run_query()`.
   run_query() inserts an `NLQueryHistory` row per call, which would pollute
   production history AND feed the few-shot / suggestion stores with eval
   traffic — i.e. running the eval would change the thing being evaluated.
   Invoking the graph reproduces the identical pipeline without that write.

   (Known, accepted exception, ORBHRM plan §B3: when the semantic critic's
   re-verification CONFIRMS a fix, the pipeline records that finding in
   m3_known_mistakes. Disable with CRITIC_PERSIST_MISTAKES_ENABLED=false for a
   perfectly side-effect-free run.)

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

5. **Suites (ORBHRM plan §A3).** `--suite` selects the dataset, datasource and
   baseline file (eval/datasets/__init__.py). The default stays `ekyc`, so every
   pre-existing command and `results/baseline.json` keep their meaning.

6. **Noise floor, not a single number (plan §A1).** With `--repeat N` the
   scorecard reports per-trial accuracy mean/min/max, the spread between them
   (`noise_floor_pp`) and a per-case flip count. The same code has measured
   75.86% and 68.97% ninety minutes apart; a later change whose effect is
   smaller than the measured spread is reported as NOT MEASURABLE.

7. **Grades (plan §A2).** Outcomes stay the scoring primitive; every record
   also carries a grade — EXEC_FAIL / EXEC_OK_VALUES_WRONG / PASS /
   CAVEAT_EXPECTED — so "ran but returned the wrong numbers" is never hidden
   inside a generic failure count. Trap cases (`grade_kind="caveat"`) are graded
   structurally by matcher.grade_caveat_case and reported separately.

8. **Retrieval metrics (plan §A4).** Every record carries Recall@K / MRR /
   column / bridge recall against the case's gold footprint, read from the
   pipeline's own trace fields, plus an automatic failure-layer tag.
   `--retrieval-only` runs just context loading, table selection and schema
   context — no generation, no execution — for a cheap, near-deterministic
   signal underneath the end-to-end noise.

9. **No session outlives set-up.** The metadata-DB session used to resolve the
   datasource and record the model is CLOSED before the first case runs; every
   pipeline run (and every retrieval-only trial) opens its own. A run takes
   over an hour, and one session held idle that long had its connection closed
   by the server — the final rollback then raised and a completed 60-trial
   run's scorecard was never written. One shared session was also poisoned by
   a single failed statement (PendingRollbackError), failing every later case.

10. **A refused provider key aborts the run** (ProviderUnavailable) instead of
   scoring every remaining case FAIL_NO_SQL — a partial scorecard from an
   exhausted key reads as a plausible accuracy number that measured nothing.

11. **Per-run SQL prompt layout.** `--layout` overrides
   settings.sql_prompt_layout for one run and is recorded in the scorecard
   (`prompt_layout`); eval/layout_experiment.py drives the A/B. `--dataset`
   is accepted as an alias of `--suite` (hyphens read as underscores) because
   layout_experiment.py and dialect_ab.py invoke the runner that way.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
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
import os
from dataclasses import replace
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
from eval.datasets import SUITE_NAMES, Suite, get_suite  # noqa: E402
from eval.fingerprint import drift, fingerprint_rows, load_fingerprints  # noqa: E402
from eval.footprint import extract_footprint  # noqa: E402
from eval import retrieval_metrics  # noqa: E402
from eval.retrieval_metrics import aggregate as aggregate_retrieval  # noqa: E402
from eval.retrieval_metrics import compute_all as compute_retrieval  # noqa: E402
from eval.taxonomy import classify_failure  # noqa: E402
from app.core.config import settings  # noqa: E402

RESULTS_DIR   = Path(__file__).resolve().parent / "results"
DATASETS_DIR  = Path(__file__).resolve().parent / "datasets"
# Kept for backwards compatibility with anything importing it: the EKYC baseline.
BASELINE_FILE = RESULTS_DIR / "baseline.json"

# Created at import, not lazily in _write(): callers routinely redirect this
# module's stdout into results/ (e.g. `-m eval.runner --baseline > results/x.log`),
# and the shell opens that file BEFORE Python starts. If the directory only
# appeared at write time, the redirect would fail and abort a 25-minute run
# before a single case executed.
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

# Populated by run_cases() from the pipeline's own resolution, so the scorecard
# reports the model that ACTUALLY served the run, not what config claims.
_MODEL_SEEN: dict[str, Any] = {}

# The section ordering this process ran under. Module-level for the same
# reason as _MODEL_SEEN: _build_scorecard is called without the run args,
# and a scorecard that cannot say which layout produced it is a scorecard
# whose numbers can be misattributed later.
_LAYOUT_SEEN: dict[str, str] = {}

# Which compiled graph answers each case: "full" (agent/graph.py, exactly what
# chat runs) or "sql_only" (eval/sql_only_graph.py — the same SQL path with the
# conversation routing and the chart/narrative steps removed; --sql-only).
# Module-level for the same reason as _LAYOUT_SEEN, and recorded in the
# scorecard so a sql-only number is never compared against a full-graph one.
_PIPELINE_MODE: dict[str, str] = {"mode": "full"}

# Outcomes that count as passing for accuracy purposes: every value-graded
# pass-like outcome the matcher defines (PASS and PASS_COLUMN_SUBSET — a
# faithful projection of the golden result) plus a caveat-graded trap pass.
# Built from matcher.PASSING_OUTCOMES rather than listed, so a new pass-like
# outcome added there cannot silently stop counting here.
_PASSING = set(matcher.PASSING_OUTCOMES) | {matcher.CAVEAT_PASS}


def _grade(res: "matcher.MatchResult") -> str:
    """
    Reporting grade for one value/caveat result.

    matcher.grade_of() maps unknown outcomes to EXEC_FAIL, and it has no entry
    for PASS_COLUMN_SUBSET — so a counted pass would be reported under the
    EXEC_FAIL grade. Every passing value outcome grades as PASS here.
    """
    if res.partial:
        return matcher.PARTIAL_MATCH
    if res.outcome in matcher.PASSING_OUTCOMES:
        return matcher.grade_of(matcher.PASS)
    return matcher.grade_of(res.outcome)

# The app caps chat results at NL_QUERY_MAX_RESULT_ROWS (2000) to protect the UI.
# That is a product limit, not a property of the reference: H20's reference
# legitimately returns ~2,245 rows (confirmed in Toad), and capping BOTH sides at
# 2000 compares two arbitrary prefixes. The evaluator therefore runs every
# reference AND every generated query under a much higher ceiling.
EVAL_MAX_ROWS = 100_000


def _golden_truncated(n_rows: int) -> bool:
    """True only if a reference hit even the (much higher) EVAL ceiling."""
    return n_rows >= EVAL_MAX_ROWS


# Guardrail: the golden SQL is trusted input from a repo file, but assert it is
# a single read-only statement anyway. Cheap, and it means a bad edit to the
# dataset can never issue a write against a customer database.
def _assert_read_only(sql: str, case_id: str) -> None:
    stripped = sql.strip().rstrip(";").strip()
    if ";" in stripped:
        raise ValueError(f"{case_id}: golden SQL must be a single statement")
    if not stripped.upper().startswith(("SELECT", "WITH")):
        raise ValueError(f"{case_id}: golden SQL must start with SELECT/WITH")


async def _execute_sql(db_config: dict, sql: str, timeout_s: int | None = None) -> tuple[list, list, str]:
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
    # Per-case timeout override (heavy reference queries). The executors read
    # settings at call time, so a scoped swap is enough; always restored.
    from app.core.config import settings
    saved = settings.nl_query_statement_timeout_seconds
    if timeout_s:
        settings.nl_query_statement_timeout_seconds = timeout_s
    try:
        result = await get_executor(engine).execute(config=db_config, sql=sql, max_rows=EVAL_MAX_ROWS)
        return list(result.columns), [list(r) for r in result.rows], ""
    except Exception as exc:
        return [], [], f"{type(exc).__name__}: {exc}"
    finally:
        settings.nl_query_statement_timeout_seconds = saved


class ProviderUnavailable(RuntimeError):
    """The model provider refused the key itself, not this one request.

    Raised to ABORT the whole run rather than score the remaining cases.

    Measured 2026-10-19: an OpenRouter key hit its total limit a third of the
    way through a 15-case run. The harness carried on, every later case
    returned no SQL, and the scorecard read 8/15 — a plausible-looking number
    that was entirely an infrastructure failure. A run that cannot complete
    must say so, not publish a verdict.
    """


# Substrings that mean the KEY is refused, not that this prompt was bad. Kept
# narrow on purpose: a transient 429 or a model-specific error should still be
# retried/scored normally, and only an account-level refusal aborts the run.
_PROVIDER_DEAD = ("key limit exceeded", "permissiondenied", "insufficient_quota",
                  "invalid_api_key", "401", "403")


def _is_provider_dead(err: str) -> bool:
    low = (err or "").lower()
    return any(m in low for m in _PROVIDER_DEAD[:4]) or (
        "error code: 403" in low or "error code: 401" in low)


async def _run_pipeline(question: str, suite: Suite, db=None,
                        layout: str = "") -> tuple[str, list, str, float, dict]:
    """
    Invoke the compiled LangGraph exactly as chat/nl-query do, minus history
    persistence. Returns (sql, selected_tables, error, elapsed_s, raw_state).

    `db` is accepted for call-site compatibility but NOT used by the graph:
    each run opens its own metadata-DB session (see below). `layout` overrides
    settings.sql_prompt_layout for this run only; "" leaves config in charge.
    """
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.agent.graph import get_graph
    from app.modules.nl_query.service import _initial_state

    state = _initial_state(
        suite.datasource_id, suite.schema, question, suite.tenant, "eval-harness",
        allowed_tables=None,          # unrestricted: eval measures the model, not RBAC
    )
    # Per-run layout override (Phase 2). "" leaves settings.sql_prompt_layout
    # in charge, so a run without --layout behaves exactly as before.
    if layout:
        state["sql_prompt_layout"] = layout
    t0 = time.perf_counter()
    # Its OWN metadata-DB session per pipeline run, as chat uses one per turn.
    # MEASURED in eval/leak_runner.py: one shared session was poisoned by a single
    # failed statement (PendingRollbackError) and every later run then failed its
    # config lookups — two-thirds of a benchmark scored as a pipeline failure.
    # --sql-only swaps in the benchmark graph; every node it runs is the
    # production node function (see eval/sql_only_graph.py).
    if _PIPELINE_MODE["mode"] == "sql_only":
        from eval.sql_only_graph import get_sql_only_graph
        graph = get_sql_only_graph()
    else:
        graph = get_graph()
    async with AsyncSessionLocal() as run_db:
        try:
            out = await graph.ainvoke(state, config=RunnableConfig(configurable={"db": run_db}))
        except Exception as exc:
            await run_db.rollback()
            return "", [], f"{type(exc).__name__}: {exc}", time.perf_counter() - t0, {}
    elapsed = time.perf_counter() - t0
    return (
        out.get("generated_sql", "") or "",
        out.get("selected_tables") or [],
        out.get("error_message", "") or "",
        elapsed,
        out,
    )


async def _resolve_datasource_id(suite: Suite, db) -> str:
    """
    Honor an explicit ID; otherwise resolve NAME and validate the ID fallback.

    The dataset's recorded id is the one its ORIGINAL run used, preserved for
    provenance. But a datasource that is deleted and re-registered gets a NEW
    uuid, and when that happened the whole harness died on its first call
    with "Data source '713582a3-...' not found." — so the gate that is
    supposed to catch regressions could not be run at all, which is a worse
    failure than any regression it exists to detect (this is exactly the
    EKYC incident CLAUDE.local.md §1a worked around with an
    EVAL_EKYC_DATASOURCE_ID env override; this resolves it generally).

    Resolving by (name, tenant) survives a re-registration; the recorded id
    stays as the fallback so a renamed datasource still works if the old id
    is live, and so a suite with no reliable *_DATASOURCE_NAME degrades to
    exactly today's behaviour rather than failing differently.
    """
    from sqlalchemy import text
    import uuid

    # A human-selected ID is authoritative. A name fallback must never silently
    # redirect an experiment to a different registration or metadata scope.
    explicit = os.environ.get(f"EVAL_{suite.name.upper()}_DATASOURCE_ID")
    if explicit:
        try:
            selected = str(uuid.UUID(explicit))
        except ValueError as exc:
            raise ValueError("Explicit evaluation datasource ID is not a UUID") from exc
        row = (await db.execute(text("""
            SELECT id::text FROM datasources
            WHERE id=CAST(:id AS uuid) AND tenant_id=:tid AND is_active=true
        """), {"id": selected, "tid": suite.tenant})).scalar()
        if not row:
            raise ValueError("Explicit evaluation datasource is absent, inactive, or belongs to another tenant")
        return row

    row = (await db.execute(
        text("""
            SELECT id::text FROM datasources
            WHERE name = :name AND tenant_id = :tid AND is_active = true
            ORDER BY created_at DESC LIMIT 1
        """),
        {"name": suite.datasource_name, "tid": suite.tenant},
    )).scalar()

    if row and row != suite.datasource_id:
        print(f"note: {suite.datasource_name} datasource resolved by name to {row} "
              f"(dataset records {suite.datasource_id})")
    selected = row or suite.datasource_id
    valid = (await db.execute(text("""
        SELECT id::text FROM datasources
        WHERE id=CAST(:id AS uuid) AND tenant_id=:tid AND is_active=true
    """), {"id": selected, "tid": suite.tenant})).scalar()
    if not valid:
        raise ValueError("Evaluation datasource is absent, inactive, or belongs to another tenant")
    return valid


async def _run_retrieval_only(question: str, suite: Suite, db) -> tuple[dict, float, str]:
    """
    A4 — retrieval without generation: context_loader -> table_selector ->
    build_schema_context, called as plain functions (not the graph). Returns
    (state, elapsed_s, error). The configured table reranker calls its LLM;
    SQL generation and target-database execution are skipped.
    """
    from app.core.clearance import Clearance
    from app.modules.nl_query import context_builder
    from app.modules.nl_query.agent.nodes.table_selector import table_selector_node
    from app.modules.nl_query.hierarchical_retrieval import generation_context_mode
    from app.modules.nl_query.service import _initial_state

    state = _initial_state(suite.datasource_id, suite.schema, question, suite.tenant,
                           "eval-harness", allowed_tables=None)
    cfg = RunnableConfig(configurable={"db": db})
    t0 = time.perf_counter()
    try:
        # The enclosing run validates freshness. Evaluation must not reconcile,
        # delete or re-embed shared index rows merely to measure them.
        from sqlalchemy import text
        engine = (await db.execute(text("SELECT engine FROM datasources "
            "WHERE id=CAST(:ds AS uuid) AND tenant_id=:tenant AND is_active=true"),
            {"ds": suite.datasource_id, "tenant": suite.tenant})).scalar()
        state["db_config"] = {"engine": engine, "schema_name": suite.schema}
        state.update(await table_selector_node(state, cfg))
        tables = state.get("selected_tables") or []
        if tables:
            extras = {}
            if mode := generation_context_mode(state):
                extras = {"context_mode": mode, "column_evidence": state.get("column_evidence"),
                          "diagnostics": {}}
            if state.get("retrieval_options", {}).get("graph_first"):
                extras["trusted_join_paths"] = state.get("trusted_join_paths") or []
            ctx, joins = await context_builder.build_schema_context(
                datasource_id=suite.datasource_id, schema_name=suite.schema,
                tenant_id=suite.tenant, table_names=tables, db=db,
                engine=(state.get("db_config") or {}).get("engine", "postgresql"),
                clearance=Clearance.from_state(state),
                **extras,
            )
            state["schema_context"], state["join_paths"] = ctx, joins
            state["prompt_chars"] = len(ctx)
    except Exception as exc:
        return state, time.perf_counter() - t0, type(exc).__name__
    return state, time.perf_counter() - t0, ""


async def _record_sql_model(suite: Suite, db) -> None:
    """A1 — capture the model, provider and the temperature the client carries."""
    from app.core.llm_factory import get_chat, resolve_model_name
    try:
        _MODEL_SEEN["sql"] = await resolve_model_name(purpose="sql", tenant_id=suite.tenant, db=db)
    except Exception:
        _MODEL_SEEN["sql"] = "unresolved"
    try:
        # Building the client makes no network call; it only resolves config.
        llm = await get_chat(purpose="sql", tenant_id=suite.tenant, db=db, temperature=0)
        _MODEL_SEEN["sql_client"] = type(llm).__name__
        _MODEL_SEEN["effective_temperature"] = getattr(llm, "temperature", None)
    except Exception as exc:
        _MODEL_SEEN["sql_client"] = f"unresolved ({type(exc).__name__})"
        _MODEL_SEEN["effective_temperature"] = None


async def run_cases(cases: list[dict], suite: Suite, verbose: bool = False, repeat: int = 1,
                    retrieval_only: bool = False, layout: str = "") -> dict:
    """Execute every case and return the full scorecard payload."""
    from app.db.session import AsyncSessionLocal
    from app.modules.datasources.service import get_datasource_runtime_config
    from eval.scope import assert_same_snapshot, evaluation_snapshot

    _LAYOUT_SEEN["sql"] = layout or settings.sql_prompt_layout
    records: list[dict] = []
    stored_fps = load_fingerprints(DATASETS_DIR / f"{suite.name}_fingerprints.json")

    # Set-up only. This session is CLOSED before the cases run: a run takes over
    # an hour, and a session held idle that long had its connection closed by
    # the server — the final rollback then raised and the scorecard was never
    # written, losing a completed 60-trial run. Each pipeline call (and each
    # retrieval-only trial) opens its own session instead.
    async with AsyncSessionLocal() as db:
        ds_id = await _resolve_datasource_id(suite, db)
        # Suite is frozen: make a request-local replacement rather than mutating
        # the global dataset or continuing retrieval against its obsolete ID.
        suite = replace(suite, datasource_id=ds_id)
        snapshot = await evaluation_snapshot(suite, db, require_columns=False,
                                             require_indexes=retrieval_only)
        _MODEL_SEEN["evaluation_target"] = snapshot
        db_config = await get_datasource_runtime_config(ds_id, suite.tenant, db)
        db_config["schema_name"] = suite.schema
        engine = db_config.get("engine", "postgresql")
        await _record_sql_model(suite, db)

    for n, case in enumerate(cases, 1):
        cid = case["id"]
        grade_kind = case.get("grade_kind", "values")
        base = dict(case_id=cid, category=case["category"],
                    baseline_grade=case.get("baseline_grade", "UNGRADED"),
                    tags=case.get("tags", []), grade_kind=grade_kind)
        fp = extract_footprint(case["golden_sql"], case.get("footprint"),
                               dialect="oracle" if engine == "oracle" else "postgres")
        print(f"[{n:>2}/{len(cases)}] {cid} ({case['category']}) … ", end="", flush=True)

        # ── Retrieval-only mode ─────────────────────────────────────────────
        if retrieval_only:
            # A placeholder reference (`SELECT 1 FROM DUAL`) yields no gold
            # footprint, so there is nothing to measure recall against.
            if not fp.tables:
                print("skipped — no gold footprint (placeholder reference)")
                continue
            trials = []
            trace_trials = []
            elapsed = 0.0
            errors = []
            for _ in range(max(1, repeat)):
                # One short-lived session per trial: a lost connection or a
                # failed statement must not poison every subsequent case, and
                # none may sit idle across the whole run. Retrieval-only mode
                # writes no annotations/configuration; the rollback discards
                # anything a node may have left pending.
                async with AsyncSessionLocal() as trial_db:
                    state, trial_elapsed, err = await _run_retrieval_only(case["question"], suite, trial_db)
                    await trial_db.rollback()
                if _is_provider_dead(err):
                    # The table reranker calls the LLM; a refused key would
                    # otherwise surface as a recall drop on every later case.
                    raise ProviderUnavailable(
                        f"model provider refused the key on case {cid}: {err[:200]}")
                trials.append(compute_retrieval(fp, state))
                trace_trials.append(state.get("retrieval_trace", []))
                elapsed += trial_elapsed
                if err:
                    errors.append(err)
            metrics = {**trials[-1], **aggregate_retrieval(trials)}
            elapsed /= len(trials)
            err = "; ".join(errors)
            records.append({**base, "outcome": "RETRIEVAL_ONLY", "grade": "",
                            "detail": err, "elapsed_s": round(elapsed, 3),
                            "selected_tables": state.get("selected_tables") or [],
                            "retrieval": metrics, "retrieval_trials":trials,
                            "retrieval_trace_trials":trace_trials,
                            "retrieval_trace":state.get("retrieval_trace", [])})
            print(f"recall@12={metrics['table_recall@12']} mrr={metrics['table_mrr']} "
                  f"sel={metrics['selected_recall']} {elapsed:.2f}s")
            continue

        # ── Golden side (values cases only) ─────────────────────────────────
        g_cols: list = []
        g_rows: list = []
        fp_drift = ""
        if grade_kind == "values":
            _assert_read_only(case["golden_sql"], cid)
            g_cols, g_rows, g_err = await _execute_sql(db_config, case["golden_sql"], case.get("timeout_s"))
            if g_err:
                # Harness/data defect — never counted against the model.
                records.append({**base, "outcome": matcher.ERROR_GOLDEN,
                                "grade": matcher.grade_of(matcher.ERROR_GOLDEN),
                                "detail": g_err, "elapsed_s": 0.0, "generated_sql": "",
                                "selected_tables": [], "failure_layer": "golden_error"})
                print(f"ERROR_GOLDEN — {g_err[:70]}")
                continue
            if _golden_truncated(len(g_rows)):
                msg = (f"reference returned {len(g_rows)} rows = the NL_QUERY_MAX_RESULT_ROWS cap, "
                       "so it is truncated and cannot be compared")
                records.append({**base, "outcome": matcher.ERROR_GOLDEN,
                                "grade": matcher.grade_of(matcher.ERROR_GOLDEN),
                                "detail": msg, "elapsed_s": 0.0, "generated_sql": "",
                                "selected_tables": [], "failure_layer": "golden_error"})
                print(f"ERROR_GOLDEN — {msg[:70]}")
                continue
            fp_drift = drift(stored_fps.get(cid), fingerprint_rows(g_cols, g_rows))
            if fp_drift:
                print(f"(WARNING: {fp_drift}) ", end="")

        # ── Repeat runs ─────────────────────────────────────────────────────
        # The pipeline is non-deterministic even at temperature=0 (cloud
        # provider routing): the SAME question has produced materially
        # different SQL across consecutive runs — one with a spurious
        # status filter and a lookup join, another clean and minimal. A
        # single run therefore cannot distinguish a real change from noise,
        # so `repeat` trials are run and the MAJORITY outcome is scored.
        trials: list[tuple[Any, str, list, float, dict, str]] = []
        for _ in range(repeat):
            sql, tables, perr, elapsed, out = await _run_pipeline(
                case["question"], suite, None, layout=layout,  # each run opens its own session
            )
            if _is_provider_dead(perr):
                # Abort rather than score. Everything after this point would
                # be FAIL_NO_SQL for a reason that has nothing to do with the
                # pipeline, and a partial scorecard invites exactly the
                # misreading this guard exists to prevent.
                raise ProviderUnavailable(
                    f"model provider refused the key on case {cid}: {perr[:200]}")
            if grade_kind == "caveat":
                outcome, detail = matcher.grade_caveat_case(
                    case.get("trap_objects") or [], out.get("data_quality_caveats") or [], sql, engine,
                )
                r = matcher.MatchResult(outcome=outcome, detail=detail)
            elif not sql.strip():
                r = matcher.MatchResult(outcome=matcher.FAIL_NO_SQL,
                                        detail=perr or "pipeline returned no SQL")
            else:
                _, a_rows_t, a_err = await _execute_sql(db_config, sql, case.get("timeout_s"))
                if a_err:
                    r = matcher.MatchResult(outcome=matcher.FAIL_EXEC, detail=a_err)
                else:
                    r = matcher.compare_results(g_rows, a_rows_t, case["golden_sql"])
            trials.append((r, sql, tables, elapsed, out, perr))

        # Majority vote on the outcome. Ties resolve to the FIRST trial's
        # outcome rather than to PASS: a case that only sometimes passes is
        # not a passing case, and optimistic tie-breaking would manufacture
        # exactly the false improvement this whole mechanism exists to
        # prevent.
        outcomes = [t[0].outcome for t in trials]
        winner = max(sorted(set(outcomes), key=outcomes.index), key=outcomes.count)
        res, sql, tables, elapsed, out, perr = next(t for t in trials if t[0].outcome == winner)
        stability = outcomes.count(winner) / len(outcomes)
        metrics = compute_retrieval(fp, out)

        rec = {
            **base,
            "outcome": res.outcome,
            "partial": res.partial,
            "grade": _grade(res),
            "match_unordered": res.match_unordered, "match_ordered": res.match_ordered,
            "golden_rows": res.golden_rows or len(g_rows), "actual_rows": res.actual_rows,
            "golden_cols": res.golden_cols or len(g_cols), "actual_cols": res.actual_cols,
            "detail": res.detail, "pipeline_error": perr,
            "elapsed_s": round(elapsed, 3),
            "generated_sql": sql, "selected_tables": tables,
            "n_selected_tables": len(tables),
            "trials": len(trials),
            # 1.0 = every trial agreed; <1.0 = the case is flaky and any
            # delta on it should be treated as noise until it stabilises.
            "stability": round(stability, 2),
            "trial_outcomes": outcomes,
            # EVERY trial's statement, not just the winner's. A case at 67%
            # stability produced two different queries; keeping only the
            # majority one makes the disagreement — which is the thing worth
            # explaining — unrecoverable. Collapsed whitespace so a diff
            # between trials is readable.
            "trial_sql": [" ".join((t[1] or "").split()) for t in trials],
            "trial_details": [t[0].detail for t in trials],
            # A1 — trials disagreeing with the majority.
            "flips": len(outcomes) - outcomes.count(winner),
            "critic_verdict": out.get("critic_verdict", ""),
            "critic_issues": out.get("critic_issues") or [],
            "data_quality_caveats": out.get("data_quality_caveats") or [],
            "join_trace": out.get("join_trace") or [],
            "retrieval": metrics,
            "reference_drift": fp_drift,
        }
        # A passing outcome has no failure layer. Checked here rather than left
        # to classify_failure, which recognises PASS/CAVEAT_PASS but not
        # PASS_COLUMN_SUBSET (the same rule rescore() applies).
        rec["failure_layer"] = None if res.outcome in _PASSING else classify_failure(
            case=case, outcome=res.outcome, metrics=metrics, generated_sql=sql,
            error_detail=res.detail, critic_verdict=rec["critic_verdict"], footprint=fp,
        )
        records.append(rec)

        flag = "" if rec["outcome"] in _PASSING else "  <<"
        print(f"{rec['outcome']:<13} {elapsed:>6.2f}s{flag}")
        if verbose and rec["outcome"] not in _PASSING:
            print(f"      detail : {res.detail}")
            print(f"      layer  : {rec['failure_layer']}")
            print(f"      tables : {tables}")
            print(f"      sql    : {sql[:400]}")

    if retrieval_only:
        # A fresh session for the closing check, for the same reason the
        # set-up one was closed: nothing is held open across the run.
        async with AsyncSessionLocal() as db:
            assert_same_snapshot(snapshot, await evaluation_snapshot(suite, db, require_columns=False))

    return _build_scorecard(records, suite, repeat, retrieval_only)


def _suite_cases(suite: Suite) -> list[dict]:
    """
    Every case the suite defines, excluded ones included where the suite
    supports that parameter (the code-lookup and EKYC sets do not take
    `include_excluded`; same fallback as _select_cases).
    """
    try:
        return suite.cases_for(include_excluded=True)
    except TypeError:
        return suite.cases_for()


def _na_excludes(suite: Suite) -> bool:
    """
    Does baseline_grade "NA" mean "excluded from scoring" for this suite?

    Yes for EKYC (NA = vacuous case) and ORBHRM (NA = tagged "excluded").
    NO for a suite whose EVERY case is NA — orbhrm_codelookup is NA throughout
    because nobody human-graded it, and inventing grades would put a number in
    the scorecard that nothing measured. Excluding NA there reports
    "0.0% (0/0 scored)" while cases genuinely pass, which is exactly what the
    first ungraded ORBHRM set did. Decided from the SUITE definition, not from
    the run's records, so a --case filter that happens to select only NA cases
    of a graded suite cannot flip the rule.
    """
    cases = _suite_cases(suite)
    return not cases or any(c.get("baseline_grade", "UNGRADED") != "NA" for c in cases)


def _is_scored(r: dict, na_excludes: bool = True) -> bool:
    if r["outcome"] == matcher.ERROR_GOLDEN:
        return False
    return not na_excludes or r["baseline_grade"] != "NA"


def _is_core(r: dict, na_excludes: bool = True) -> bool:
    """Every scored case counts toward the headline (attendance included)."""
    return _is_scored(r, na_excludes)


def _trial_accuracy(records: list[dict], na_excludes: bool = True) -> dict[str, Any]:
    """
    A1 — per-trial accuracy across all scored cases. Trial i's accuracy counts
    each case's i-th outcome. Reports mean/min/max and their spread, which is
    the empirical noise floor for THIS configuration.
    """
    scored = [r for r in records if _is_core(r, na_excludes) and r.get("trial_outcomes")]
    n_trials = min((len(r["trial_outcomes"]) for r in scored), default=0)
    if not scored or n_trials < 2:
        return {"trials": n_trials, "per_trial": [], "mean": None, "min": None, "max": None,
                "noise_floor_pp": None, "unstable_cases": []}
    per_trial = [
        round(100.0 * sum(1 for r in scored if r["trial_outcomes"][i] in _PASSING) / len(scored), 2)
        for i in range(n_trials)
    ]
    return {
        "trials": n_trials,
        "per_trial": per_trial,
        "mean": round(statistics.mean(per_trial), 2),
        "min": min(per_trial),
        "max": max(per_trial),
        "noise_floor_pp": round(max(per_trial) - min(per_trial), 2),
        "unstable_cases": sorted(r["case_id"] for r in scored if r.get("flips")),
    }


def _build_scorecard(records: list[dict], suite: Suite, repeat: int = 1,
                     retrieval_only: bool = False) -> dict:
    """Aggregate per-case records into the scorecard (spec §9 reporting shape)."""
    retrieval_agg = aggregate_retrieval([r["retrieval"] for r in records if r.get("retrieval")])
    common = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "suite":        suite.name,
        # Includes the registered datasource NAME, not just the schema — a
        # scorecard used to say only "ORBHRM", which doesn't distinguish it
        # from a differently-registered datasource pointed at the same schema.
        "datasource":   f"{suite.datasource_name} ({suite.schema})",
        "evaluation_target": _MODEL_SEEN.get("evaluation_target"),
        # Recorded per run: two scorecards are only comparable under the same
        # model. A config change mid-project silently invalidated an earlier
        # measurement, which is why this is captured rather than assumed.
        "sql_model":    _MODEL_SEEN.get("sql", "unknown"),
        "sql_client":   _MODEL_SEEN.get("sql_client", "unknown"),
        # A1 — what we SENT. Whether the provider honoured it is measured by
        # `repeat_stats` (flip counts), not assumed.
        "effective_temperature": _MODEL_SEEN.get("effective_temperature"),
        # Which SQL-prompt section ordering produced these numbers. Recorded
        # even when unset, so an old scorecard cannot be mistaken for a v2 one.
        "prompt_layout": _LAYOUT_SEEN.get("sql") or settings.sql_prompt_layout,
        # full = the chat graph; sql_only = eval/sql_only_graph.py (--sql-only).
        "pipeline_mode": _PIPELINE_MODE["mode"],
        "repeat": repeat,
        "retrieval_only": retrieval_only,
        "retrieval": retrieval_agg,
    }
    if retrieval_only:
        return {**common, "totals": {"cases_run": len(records)}, "records": records}

    # Denominator excludes ERROR_GOLDEN (harness defect) and NA cases (vacuous).
    #
    # orbhrm_golden.py's own _case() helper sets baseline_grade="NA" if and
    # only if the case is tagged "excluded" (reference-mismatch, no-reference,
    # open-ended, etc.) — unlike an earlier, discarded ORBHRM dataset where
    # EVERY case used "NA" as a blanket "nobody graded this schema" marker
    # (which would have made _is_scored() exclude everything and report
    # "0.0% (0/0 scored)" while cases genuinely passed). Because "NA" means
    # "excluded" in EKYC and ORBHRM, those suites exclude it unconditionally.
    #
    # The one carve-out is a suite that is NA THROUGHOUT (orbhrm_codelookup:
    # no human-graded run exists for it). There NA means "ungraded", not
    # "excluded", and every non-golden-error case is scored — see _na_excludes.
    na_excludes = _na_excludes(suite)
    scored = [r for r in records if _is_scored(r, na_excludes)]
    value_scored = [r for r in scored if r.get("grade_kind", "values") == "values"]
    caveat_scored = [r for r in scored if r.get("grade_kind") == "caveat"]
    passed = [r for r in scored if r["outcome"] in _PASSING]

    by_category: dict[str, dict] = {}
    for r in scored:
        b = by_category.setdefault(r["category"], {"total": 0, "passed": 0})
        b["total"] += 1
        b["passed"] += int(r["outcome"] in _PASSING)
    for b in by_category.values():
        b["accuracy"] = round(100.0 * b["passed"] / b["total"], 2) if b["total"] else 0.0

    outcomes: dict[str, int] = {}
    grades: dict[str, int] = {}
    layers: dict[str, int] = {}
    for r in records:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
        if r.get("grade"):
            grades[r["grade"]] = grades.get(r["grade"], 0) + 1
        if r.get("failure_layer"):
            layers[r["failure_layer"]] = layers.get(r["failure_layer"], 0) + 1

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
        if r["baseline_grade"] in ("PASS", "FAIL")
        and (r["baseline_grade"] == "PASS") != (r["outcome"] in _PASSING)
    ]

    def acc(rows: list[dict]) -> float:
        return round(100.0 * sum(1 for r in rows if r["outcome"] in _PASSING) / len(rows), 2) if rows else 0.0

    def lenient(rows: list[dict]) -> float:
        """Strict passes + near-misses (right rows and numbers, labels differ)."""
        ok = sum(1 for r in rows if r["outcome"] in _PASSING or r.get("partial"))
        return round(100.0 * ok / len(rows), 2) if rows else 0.0

    core = scored

    return {
        **common,
        "totals": {
            "cases_run": len(records),
            # HEADLINE = strict execution match over EVERY scored case.
            "scored":    len(core),
            "passed":    sum(1 for r in core if r["outcome"] in _PASSING),
            "accuracy":  acc(core),
            "lenient_accuracy": lenient(core),
            "partial":   sum(1 for r in core if r.get("partial") and r["outcome"] not in _PASSING),
            # A2 — value-graded and caveat-graded accuracy reported apart: a
            # trap "pass" (a caveat was raised) is a different claim from
            # "returned the right numbers".
            "value_accuracy":  acc(value_scored),
            "value_scored":    len(value_scored),
            "caveat_accuracy": acc(caveat_scored),
            "caveat_scored":   len(caveat_scored),
        },
        "repeat_stats":  _trial_accuracy(records, na_excludes),
        "by_category":   by_category,
        "outcomes":      outcomes,
        "grades":        grades,
        "failure_layers": layers,
        "latency_s":     {"p50": pct(0.50), "p95": pct(0.95),
                          "max": round(lat[-1], 2) if lat else 0.0},
        "divergence_from_human_baseline": divergences,
        "reference_drift": [r["case_id"] for r in records if r.get("reference_drift")],
        "records": records,
    }


async def rescore(path: Path, suite: Suite) -> dict:
    """
    Re-grade an EXISTING end-to-end run under the CURRENT scoring rules,
    without calling the LLM again.

    Each record keeps the SQL the pipeline generated; this re-executes that SQL
    and the (possibly since-edited) reference against the live database and
    re-runs the comparison, so a change to the matcher, the golden set or the
    scoring rules can be measured on results you already paid for.

    What is NOT recomputed: per-trial outcomes / flips / stability (only the
    winning trial's SQL is stored) and the prompt-derived retrieval metrics
    (column recall, bridge recall, prompt size) — those are carried over. Table
    recall@K and MRR ARE recomputed, from the stored selection order.
    """
    from app.db.session import AsyncSessionLocal
    from app.modules.datasources.service import get_datasource_runtime_config

    old = json.loads(path.read_text(encoding="utf8"))
    _MODEL_SEEN.update(sql=old.get("sql_model"), sql_client=old.get("sql_client"),
                       effective_temperature=old.get("effective_temperature"))
    # The SQL being re-graded was generated under the ORIGINAL run's layout,
    # not whatever is configured now. A scorecard written before layouts were
    # recorded was necessarily produced by the only ordering that then
    # existed, "legacy".
    _LAYOUT_SEEN["sql"] = old.get("prompt_layout") or "legacy"
    cases = {c["id"]: c for c in _suite_cases(suite)}
    na_excludes = _na_excludes(suite)
    records = old["records"]

    # Set-up only, then CLOSED — same reason as run_cases(): the loop below
    # talks only to the target database, and a metadata session left idle for
    # the whole re-grade can be closed under us by the server.
    async with AsyncSessionLocal() as db:
        ds_id = await _resolve_datasource_id(suite, db)
        db_config = await get_datasource_runtime_config(ds_id, suite.tenant, db)
        db_config["schema_name"] = suite.schema
        engine = db_config.get("engine", "postgresql")

    kept: list[dict] = []
    for n, rec in enumerate(records, 1):
        case = cases.get(rec["case_id"])
        if case is None or rec.get("outcome") == "RETRIEVAL_ONLY":
            continue
        # Dataset-derived fields follow the CURRENT dataset (tags drive the
        # exclusion; baseline_grade "NA" drives exclusion).
        rec.update(category=case["category"], tags=case.get("tags", []),
                   baseline_grade=case.get("baseline_grade", "UNGRADED"),
                   grade_kind=case.get("grade_kind", "values"))
        if na_excludes and rec["baseline_grade"] == "NA":
            continue                       # excluded from scoring entirely
        print(f"[{n:>2}/{len(records)}] {rec['case_id']} … ", end="", flush=True)
        if rec["grade_kind"] == "values":
            _, g_rows, g_err = await _execute_sql(db_config, case["golden_sql"], case.get("timeout_s"))
            if not g_err and _golden_truncated(len(g_rows)):
                g_err = f"reference returned {len(g_rows)} rows = the row cap; truncated, cannot be compared"
            if g_err:
                rec.update(outcome=matcher.ERROR_GOLDEN, partial=False,
                           grade=matcher.grade_of(matcher.ERROR_GOLDEN),
                           detail=g_err, failure_layer="golden_error")
                print("ERROR_GOLDEN")
                kept.append(rec)
                continue
            sql = rec.get("generated_sql") or ""
            if not sql.strip():
                res = matcher.MatchResult(outcome=matcher.FAIL_NO_SQL,
                                          detail=rec.get("pipeline_error") or "pipeline returned no SQL")
            else:
                _, a_rows, a_err = await _execute_sql(db_config, sql, case.get("timeout_s"))
                res = (matcher.MatchResult(outcome=matcher.FAIL_EXEC, detail=a_err) if a_err
                       else matcher.compare_results(g_rows, a_rows, case["golden_sql"]))
            rec.update(outcome=res.outcome, partial=res.partial,
                       grade=_grade(res),
                       match_unordered=res.match_unordered, match_ordered=res.match_ordered,
                       golden_rows=res.golden_rows or len(g_rows), actual_rows=res.actual_rows,
                       golden_cols=res.golden_cols, actual_cols=res.actual_cols, detail=res.detail)
        # Table recall@K / MRR from the stored selection order.
        fp = extract_footprint(case["golden_sql"], case.get("footprint"),
                               dialect="oracle" if engine == "oracle" else "postgres")
        m = rec.get("retrieval") or {}
        sel = rec.get("selected_tables") or []
        m.update({f"table_recall@{k}": retrieval_metrics.table_recall_at_k(fp, [], k, sel)
                  for k in retrieval_metrics.RECALL_KS})
        m["table_mrr"] = retrieval_metrics.table_mrr(fp, [], sel)
        rec["retrieval"] = m
        rec["failure_layer"] = None if rec["outcome"] in _PASSING else classify_failure(
            case=case, outcome=rec["outcome"], metrics=m, generated_sql=rec.get("generated_sql") or "",
            error_detail=rec.get("detail") or "", critic_verdict=rec.get("critic_verdict") or "",
            footprint=fp,
        )
        print(f"{rec['outcome']}{'  (near-miss)' if rec.get('partial') else ''}")
        kept.append(rec)
    return _build_scorecard(kept, suite, old.get("repeat", 1), False)


def _fmt(v: Any) -> str:
    return "—" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))


def _render_markdown(sc: dict, categories: tuple[str, ...] = ()) -> str:
    ret = sc.get("retrieval") or {}
    out = [
        f"# E1 Scorecard — InsightX NL→SQL ({sc.get('suite', 'ekyc').upper()})",
        "",
        f"- Generated: `{sc['generated_at']}`",
        f"- SQL model: `{sc.get('sql_model','unknown')}` via `{sc.get('sql_client','?')}`, "
        f"temperature sent: `{sc.get('effective_temperature')}` "
        "(providers may ignore it — see repeat stats)",
        # Which SQL-prompt ordering produced the numbers below; "unrecorded"
        # only for a scorecard written before layouts existed.
        f"- SQL prompt layout: `{sc.get('prompt_layout') or 'unrecorded'}`",
        f"- Pipeline: `{sc.get('pipeline_mode') or 'full'}`",
        f"- Datasource: **{sc['datasource']}**",
    ]
    if sc.get("retrieval_only"):
        out += [f"- **Retrieval-only run** — {sc['totals']['cases_run']} case(s), no generation/execution", ""]
    else:
        t = sc["totals"]
        out += [
            f"- **Accuracy (strict): {t['accuracy']}%** ({t['passed']}/{t['scored']} scored; {t['cases_run']} run)",
            f"- Lenient (strict + near-miss — right rows & numbers, labels/codes differ): "
            f"**{t.get('lenient_accuracy', t['accuracy'])}%** ({t.get('partial', 0)} near-miss)",
            f"- Value-graded: {t['value_accuracy']}% of {t['value_scored']} · "
            f"Caveat-graded (traps): {t['caveat_accuracy']}% of {t['caveat_scored']}",
            f"- Latency: p50 {sc['latency_s']['p50']}s · p95 {sc['latency_s']['p95']}s · max {sc['latency_s']['max']}s",
        ]
        rs = sc.get("repeat_stats") or {}
        if rs.get("trials", 0) >= 2:
            out += [
                f"- **Noise floor** over {rs['trials']} trials: mean {rs['mean']}% · "
                f"min {rs['min']}% · max {rs['max']}% · spread **{rs['noise_floor_pp']}pp**. "
                "Any change smaller than this spread is NOT MEASURABLE.",
                f"- Unstable cases (≥1 flip): {', '.join(rs['unstable_cases']) or 'none'}",
            ]
        if sc.get("reference_drift"):
            out.append(f"- ⚠ Reference results drifted since verification: {', '.join(sc['reference_drift'])}")
        out.append("")

    out += ["## Retrieval (vs gold footprint)", "",
            "| Metric | Mean | Cases |", "| --- | --- | --- |"]
    for key in ("table_recall@5", "table_recall@8", "table_recall@12", "table_mrr",
                "selected_recall", "column_recall", "bridge_recall", "candidate_precision", "prompt_chars",
                "column_retrieval_recall@5", "column_retrieval_recall@10", "column_retrieval_recall@20", "column_mrr"):
        out.append(f"| {key} | {_fmt(ret.get(key))} | {ret.get(key + '__n', 0)} |")

    if not sc.get("retrieval_only"):
        out += ["", "## By category", "",
                "| Category | Passed | Total | Accuracy |", "| --- | --- | --- | --- |"]
        for cat in categories or tuple(sc["by_category"]):
            b = sc["by_category"].get(cat)
            if b:
                out.append(f"| {cat} | {b['passed']} | {b['total']} | {b['accuracy']}% |")
        out += ["", "## Grades", "", "| Grade | Count |", "| --- | --- |"]
        for k, v in sorted(sc["grades"].items(), key=lambda kv: -kv[1]):
            out.append(f"| `{k}` | {v} |")
        out += ["", "## Failure layers", "", "| Layer | Count |", "| --- | --- |"]
        for k, v in sorted(sc["failure_layers"].items(), key=lambda kv: -kv[1]):
            out.append(f"| `{k}` | {v} |")

    out += ["", "## Per-case", ""]
    if sc.get("retrieval_only"):
        out += ["| Case | Cat | R@5 | R@12 | MRR | Sel | Col | Bridge | Missing | Time |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for r in sc["records"]:
            m = r.get("retrieval") or {}
            out.append(
                f"| {r['case_id']} | {r['category']} | {_fmt(m.get('table_recall@5'))} | "
                f"{_fmt(m.get('table_recall@12'))} | {_fmt(m.get('table_mrr'))} | "
                f"{_fmt(m.get('selected_recall'))} | {_fmt(m.get('column_recall'))} | "
                f"{_fmt(m.get('bridge_recall'))} | {', '.join(m.get('missing_tables') or []) or '—'} | "
                f"{r.get('elapsed_s','-')}s |"
            )
    else:
        out += ["| Case | Cat | Human | Harness | Grade | Layer | Rows g/a | R@12 | Stability | Time |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for r in sc["records"]:
            m = r.get("retrieval") or {}
            out.append(
                f"| {r['case_id']} | {r['category']} | {r['baseline_grade']} | "
                f"`{r['outcome']}` | {r.get('grade','')} | {r.get('failure_layer') or ''} | "
                f"{r.get('golden_rows','?')}/{r.get('actual_rows','?')} | "
                f"{_fmt(m.get('table_recall@12'))} | "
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


def _baseline_path(suite: Suite) -> Path:
    return RESULTS_DIR / suite.baseline_name


def _write(sc: dict, baseline: bool, suite: Suite) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = sc["generated_at"].replace(":", "-").replace(".", "-")
    kind = "retrieval-" if sc.get("retrieval_only") else ""
    # Keep every run, including --baseline runs, as a unique JSON/Markdown
    # pair. The canonical baseline remains a separate comparison reference.
    archive_path = RESULTS_DIR / f"{suite.name}-{kind}run-{stamp}.json"
    payload = json.dumps(sc, indent=2, default=str)
    archive_path.write_text(payload, encoding="utf8")
    archive_path.with_suffix(".md").write_text(
        _render_markdown(sc, suite.categories), encoding="utf8"
    )

    if baseline:
        _baseline_path(suite).write_text(payload, encoding="utf8")

    return archive_path


def _compare(sc: dict, suite: Suite) -> int:
    """Diff against the stored baseline. Returns a process exit code."""
    path = _baseline_path(suite)
    if not path.exists():
        print("No baseline found — run with --baseline first.")
        return 2
    base = json.loads(path.read_text(encoding="utf8"))
    bmap = {r["case_id"]: r["outcome"] for r in base["records"]}
    regressions, fixes = [], []
    for r in sc["records"]:
        was, now = bmap.get(r["case_id"]), r["outcome"]
        if was in _PASSING and now not in _PASSING:
            regressions.append((r["case_id"], was, now))
        elif was and was not in _PASSING and now in _PASSING:
            fixes.append((r["case_id"], was, now))

    delta = round(sc["totals"]["accuracy"] - base["totals"]["accuracy"], 2)
    print(f"\nBaseline {base['totals']['accuracy']}%  →  Now {sc['totals']['accuracy']}%  (Δ {delta:+}pp)")
    # A1 — a delta inside the measured noise floor is not a finding.
    floors = [f for f in ((base.get("repeat_stats") or {}).get("noise_floor_pp"),
                          (sc.get("repeat_stats") or {}).get("noise_floor_pp")) if f is not None]
    if floors and abs(delta) <= max(floors):
        print(f"  NOT MEASURABLE — |Δ| {abs(delta)}pp is within the measured noise floor "
              f"({max(floors)}pp). Do not report this as an improvement or a regression.")
    elif not floors:
        print("  (no noise floor measured — re-run both sides with --repeat 3 before trusting Δ)")
    for cid, was, now in fixes:
        print(f"  FIXED       {cid}: {was} → {now}")
    for cid, was, now in regressions:
        print(f"  REGRESSION  {cid}: {was} → {now}")
    if regressions:
        print(f"\nFAIL — {len(regressions)} regression(s). Blocking per spec §5 (E1 is a blocking gate).")
        return 1
    print("\nOK — no regressions.")
    return 0


def _suite_arg(name: str) -> str:
    """
    argparse `type=` for --suite/--dataset: hyphens read as underscores.

    The registry (eval/datasets/__init__.py) names suites with underscores;
    the per-run layout/dialect experiment drivers were written against an
    earlier inline registry that used hyphens (orbhrm-codelookup,
    orbhrm-dump). Normalising here keeps both spellings working without a
    second name table that could drift from SUITE_NAMES.
    """
    return name.strip().replace("-", "_")


def _select_cases(suite: Suite, *, category: str | None, only_ids: set[str] | None,
                  retrieval_only: bool) -> list[dict]:
    """
    Which cases to run.

    In RETRIEVAL-ONLY mode, cases excluded from value scoring are still included
    when they have a usable reference: retrieval is measured against the gold
    footprint, which an unscoreable-but-real reference still provides. ORBHRM's
    "tell me about <person>" case is the clearest example — no single correct
    result set exists, so it can never be value-graded, yet its footprint spans
    eight tables and makes it the suite's strongest recall test. Cases whose
    reference is a placeholder (`SELECT 1 FROM DUAL`, i.e. no footprint) are
    dropped in the run loop, which is where the footprint is computed.

    Suites without the `include_excluded` parameter (EKYC) are unaffected.
    """
    if not retrieval_only:
        return suite.cases_for(category=category, only_ids=only_ids)
    try:
        return suite.cases_for(category=category, only_ids=only_ids, include_excluded=True)
    except TypeError:
        return suite.cases_for(category=category, only_ids=only_ids)


async def _amain(args) -> int:
    # In-memory repoint of the HR registration (env vars) - see eval/hr_override.py.
    # Installed before ANY path below (end-to-end, retrieval-only, rescore,
    # column-retrieval) so every one of them reaches the same server.
    from eval import hr_override
    if hr_override.install():
        print("note: HR Database connection overridden from HR_DB_* environment variables")
    suite = get_suite(args.suite)
    if getattr(args, "column_retrieval_only", False):
        from eval.column_runner import run
        return await run(args, suite)
    if args.category and args.category not in suite.categories:
        print(f"Unknown category {args.category!r} for suite {suite.name}; "
              f"expected one of {', '.join(suite.categories)}")
        return 2
    # Comma-separated list, not just one id — what makes bisecting a
    # regression affordable: the 7 cases that actually regressed cost ~5
    # minutes per commit instead of the full ~30.
    ids = ({c.strip().upper() for c in args.case.split(",") if c.strip()}
           if args.case else None)
    if args.failures:
        ids = {c["id"] for c in suite.cases_for() if c.get("baseline_grade") == "FAIL"}
        print("Fast loop: known-failure cases only. This measures LIFT, not "
              "regression — run a full pass before merging.\n")
    if args.rescore:
        sc = await rescore(Path(args.rescore), suite)
        print("\n" + _render_markdown(sc, suite.categories))
        print(f"Written: {_write(sc, baseline=args.baseline, suite=suite)}")
        return 0
    cases = _select_cases(suite, category=args.category, only_ids=ids,
                          retrieval_only=args.retrieval_only)
    if not cases:
        print("No cases matched the filter.")
        return 2
    if getattr(args, "sql_only", False):
        _PIPELINE_MODE["mode"] = "sql_only"
    mode = "retrieval-only" if args.retrieval_only else "end-to-end"
    if _PIPELINE_MODE["mode"] == "sql_only" and not args.retrieval_only:
        mode += ", sql-only graph"
    print(f"Running {len(cases)} case(s) against {suite.datasource_name} ({suite.schema}) ({mode}) …\n")
    sc = await run_cases(cases, suite, verbose=args.verbose, repeat=max(1, args.repeat),
                         retrieval_only=args.retrieval_only, layout=args.layout)
    print("\n" + _render_markdown(sc, suite.categories))
    if args.baseline and args.retrieval_only:
        print("--baseline is ignored for --retrieval-only (it does not grade accuracy).")
    # ALWAYS persist, not only for --baseline/--compare.
    #
    # Every record carries `generated_sql`, `detail` and `trial_outcomes` —
    # the only evidence that can explain WHY a case failed. Writing it solely
    # on those two flags meant an ordinary run printed a verdict and discarded
    # its reasons, so diagnosing a failure meant re-running the case and
    # hoping the non-deterministic pipeline produced the same SQL again. It
    # usually does not. Measured 2026-10-18: three separate re-runs of HL12
    # produced three different statements, two of which returned the CORRECT
    # answer, while the scored run kept failing — unexplainable because its
    # statement was gone.
    #
    # A results file is a few hundred KB. Losing the explanation is the
    # expensive option. (_write archives every run under a unique timestamped
    # name and only touches the suite's baseline file when asked to.)
    path = _write(sc, baseline=args.baseline and not args.retrieval_only, suite=suite)
    print(f"Written: {path}")
    return _compare(sc, suite) if args.compare and not args.retrieval_only else 0


def main() -> int:
    p = argparse.ArgumentParser(description="E1 — NL→SQL execution-match eval harness")
    p.add_argument(
        "--suite", "--dataset", dest="suite", type=_suite_arg, choices=SUITE_NAMES, default="ekyc",
        help=(
            "Golden suite to run (default: ekyc). Each keeps its OWN baseline "
            "file, so --baseline/--compare never cross schemas. --dataset is the "
            "older spelling of this flag and hyphens are read as underscores "
            "(orbhrm-codelookup == orbhrm_codelookup), because "
            "eval/layout_experiment.py and eval/dialect_ab.py invoke it that way."
        ),
    )
    p.add_argument("--column-retrieval-only", action="store_true",
                   help="Evaluate the independent M3 column index; never selects tables or generates SQL.")
    p.add_argument("--baseline", action="store_true", help="Store this run as THE baseline for the suite.")
    p.add_argument("--compare",  action="store_true", help="Diff against the stored baseline; non-zero exit on regression.")
    p.add_argument(
        "--case",
        help=(
            "Run specific case(s) by id — one (P24, H18) or a comma-separated "
            "list (P01,P07,P09). A list is what makes bisecting a regression "
            "affordable: the 7 cases that actually regressed cost ~5 minutes "
            "per commit instead of the full 30."
        ),
    )
    # No `choices=` here — categories are suite-specific (EKYC's are
    # simple/join/nested/analytical, ORBHRM's are easy/medium/hard/...) and
    # validated dynamically against suite.categories inside _amain, which
    # names the actually-expected set for whichever --suite was given.
    p.add_argument("--category", help="Filter by category (suite-specific).")
    p.add_argument(
        "--failures", action="store_true",
        help=(
            "Fast iteration loop: run ONLY the cases graded FAIL at baseline. "
            "NOTE: this proves LIFT but cannot prove ZERO REGRESSION — the "
            "passing cases are the regression guard. Run a full pass before merging a phase."
        ),
    )
    p.add_argument(
        "--repeat", type=int, default=1, metavar="N",
        help=(
            "Run each case N times and score the MAJORITY outcome. The pipeline "
            "is non-deterministic even at temperature=0 (cloud provider routing): "
            "the same question has produced materially different SQL across runs, "
            "so a single run cannot distinguish a real improvement from noise. "
            "N=3 also yields the noise floor (per-trial mean/min/max and flips)."
        ),
    )
    p.add_argument(
        "--retrieval-only", action="store_true",
        help=("Run only context loading, table selection and schema context — no "
              "generation or execution — and report Recall@K/MRR/column/bridge recall."),
    )
    p.add_argument(
        "--rescore", metavar="RESULT_JSON",
        help=("Re-grade a saved end-to-end run under the CURRENT scoring rules and "
              "dataset, WITHOUT calling the LLM again (re-executes the stored "
              "generated SQL and the references). Add --baseline to store the "
              "re-graded scorecard as the baseline."),
    )
    p.add_argument(
        "--layout", default="",
        choices=["", "legacy", "v2a", "v2b", "v2c"],
        help=(
            "Override settings.sql_prompt_layout for THIS run. Empty (the "
            "default) leaves the configured layout in charge, so a run without "
            "this flag behaves exactly as before it existed. See "
            "agent/prompt_layout.py; eval/layout_experiment.py drives the A/B."
        ),
    )
    p.add_argument(
        "--sql-only", action="store_true",
        help=("Answer every case with eval/sql_only_graph.py: the production SQL "
              "path (retrieval, pruning, context build, all validators, the "
              "semantic critic and every retry loop) without the conversation "
              "routing in front or the chart/narrative steps after it. Each "
              "question is treated as standalone. Recorded as pipeline_mode."),
    )
    p.add_argument("-v", "--verbose", action="store_true", help="Print SQL/tables for non-passing cases.")
    args = p.parse_args()

    try:
        return asyncio.run(_amain(args))
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except ProviderUnavailable as exc:
        # Deliberately NO scorecard: a partial one from a refused key reads as
        # a plausible accuracy number that measured only the infrastructure.
        print(f"\nABORTED — {exc}\nNo scorecard was written; fix the provider key and re-run.")
        return 3
    except Exception:
        traceback.print_exc()
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
