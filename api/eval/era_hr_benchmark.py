"""
eval/era_hr_benchmark.py
────────────────────────
End-to-end benchmark of the NL-to-SQL pipeline against the ERA HR DB, with
per-example result-set comparison against the golden reference SQL.

    cd api
    python -m eval.era_hr_benchmark --ids-file eval/reports/<dir>/selected_30.json \
                                    --out-dir  eval/reports/<dir> --gap 25

WHY A SEPARATE MODULE FROM eval.runner
──────────────────────────────────────
`eval.runner` grades against stored fingerprints and a scorecard, and its
preflight (`eval.scope.evaluation_snapshot`) refuses to run when the table
index is anything but exactly current — correct for a regression gate, but it
answers a different question than this one. Here the comparison is made
live and symmetrically: the generated SQL and the reference SQL are executed
against the SAME database in the same run, and the two RESULT SETS are
compared under explicit normalization rules. Nothing is graded against a
remembered value.

THE COMPARISON CONTRACT (never a string diff)
─────────────────────────────────────────────
Two different SQL texts that return the same information are both correct, so
SQL is never compared byte-for-byte. Both result sets are normalized first:
strings trimmed, column names case-folded, floats rounded to 4 dp, dates
rendered ISO, Decimal/datetime coerced to comparable primitives, NULL treated
as one canonical value.

Row ORDER is only significant when the reference itself uses ORDER BY *and*
the question asks for ordering/ranking/top-N — otherwise rows are compared as
multisets, because an unordered SQL result has no guaranteed order and
penalising a different permutation would be measuring nothing.

COLUMNS are compared by VALUE, not by name or position: a generated query may
legitimately carry an extra id, label or helper column, or omit a formatting
column, and still answer the question. `EQUIVALENT` is reserved for exactly
that case — every column the reference contributes is present with the same
values over the same row set, and the differences are additional or renamed
columns. A column the question actually asks for being absent or wrong is
`MISSING_KEY`, which is a failure.

Verdicts: EXACT, EQUIVALENT (both counted correct), WRONG_ROWS, MISSING_KEY,
EXEC_ERROR, EMPTY_MISMATCH, REF_ERROR.

RELIABILITY RULES
─────────────────
A timeout or error on one example re-runs THAT example only, with the
statement timeout escalated 120 -> 240 -> 480 -> 600s. Both the first failure
and the re-run are recorded; nothing is dropped and no fallback answer is ever
substituted — a fallback counts as a failure and is reported as one. A gap is
inserted between examples because one question costs many LLM calls across
several providers and back-to-back runs provoke rate limiting.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

DATASOURCE_ID = "162fe678-d864-4e4e-bf65-ce8fdf885782"   # ERA HR DB
SCHEMA        = "ORBHRM"
TENANT        = "InsightX"

# Escalation ladder for a single failing example (seconds).
TIMEOUT_LADDER = (120, 240, 480, 600)

# Row order matters only when the reference orders AND the question asks for it.
_ORDER_WORDS = re.compile(
    r"\b(top|highest|lowest|most|least|rank|ranked|ranking|first|last|best|worst|"
    r"order(ed)?|descending|ascending|maximum|minimum)\b", re.I)


# ── normalization ────────────────────────────────────────────────────────────
def _scalar(v):
    """One canonical Python value per cell, so equal data compares equal."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float):
        # Round before comparing: the two queries may aggregate in a different
        # order, and IEEE addition is not associative.
        return round(v + 0.0, 4)
    if isinstance(v, int):
        return v
    if isinstance(v, datetime):
        return v.replace(microsecond=0).isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    # A numeric string and the number itself are the same answer.
    try:
        f = float(s)
        return round(f, 4) if ("." in s or "e" in s.lower()) else int(f)
    except (TypeError, ValueError):
        return s


# Column names that carry an identifier rather than an answer. A reference
# query decoding a code to a label almost always SELECTs both; the question
# usually asks only for the label.
_HELPER_COLUMN = re.compile(
    r"(?:^|_)(?:code|cde|id|ids|no|num|number|key|seq|sequence|flag|rownum|rn)(?:$|_)", re.I)
# Wording that means the question really does want the identifier itself.
_ASKS_FOR_ID = re.compile(r"\b(code|codes|id|ids|identifier|number|numbers|no\.)\b", re.I)
# A human-readable label column.
_NAME_COLUMN = re.compile(r"(?:^|_)(?:name|names|desc|description|label|title)(?:$|_)", re.I)
# Wording that means the answer must identify or enumerate its subjects.
_ASKS_TO_IDENTIFY = re.compile(
    r"\b(who|whose|which|whom|list|show|name|names|each|every|per|breakdown|"
    r"break\s*down|by\s+\w+|top|rank|ranked|identify)\b", re.I)


def _essential_column(name: str, question: str, values=None) -> bool:
    """Does the QUESTION ask for this reference column?

    Three non-essential shapes, all drawn from the comparison contract:

    1. An identifier/helper column (`*_code`, `*_id`, `*_no`, …) unless the
       question asks for an id or code outright.
    2. A column that merely ECHOES a value the question already supplied. For
       "how many days was Mohammad Nazim Ullah absent in 2024", the reference
       SELECTs `employee_name` holding exactly that name — it identifies the
       row the question already identified, and omitting it loses nothing.
    3. A name/label column when the question is not asking to identify or
       enumerate anything (no "who"/"which"/"list"/"name" wording).

    Everything else is essential, so the comparison errs toward reporting a
    real difference rather than excusing one.
    """
    name = name or ""
    question = question or ""
    if _HELPER_COLUMN.search(name):
        return bool(_ASKS_FOR_ID.search(question))
    # (2) every distinct value of this column appears verbatim in the question.
    vals = [v for v in {str(x) for x in (values or []) if x is not None and str(x).strip()}]
    if vals and all(len(v) > 2 and v.casefold() in question.casefold() for v in vals):
        return False
    # (3) a label column nobody asked to see.
    if _NAME_COLUMN.search(name) and not _ASKS_TO_IDENTIFY.search(question):
        return False
    return True


def _as_rows(result) -> tuple[list[str], list[list]]:
    cols = [str(c).strip().casefold() for c in (result.get("columns") or [])]
    out = []
    for r in result.get("rows") or []:
        if isinstance(r, dict):
            out.append([_scalar(r.get(c)) for c in (result.get("columns") or [])])
        else:
            out.append([_scalar(x) for x in r])
    return cols, out


def _col_multisets(cols, rows) -> dict:
    """value-multiset per column, keyed by position — names are not trusted."""
    return {i: sorted((repr(r[i]) for r in rows)) for i in range(len(cols))}


def compare(ref, gen, question: str, ref_sql: str) -> tuple[str, str, str]:
    """Return (verdict, reason, column_notes) per the module docstring."""
    rcols, rrows = _as_rows(ref)
    gcols, grows = _as_rows(gen)

    if not rrows and not grows:
        return "EXACT", "both result sets are empty", ""
    if bool(rrows) != bool(grows):
        return ("EMPTY_MISMATCH",
                f"reference returned {len(rrows)} row(s), generated returned {len(grows)}", "")

    ordered = bool(re.search(r"\bORDER\s+BY\b", ref_sql or "", re.I)) and \
              bool(_ORDER_WORDS.search(question or ""))

    # Fast path: identical shape and identical content in the same column order.
    if rcols == gcols:
        if (rrows == grows) if ordered else (sorted(map(repr, rrows)) == sorted(map(repr, grows))):
            return "EXACT", "same columns and same rows after normalization", ""

    # Value-based column matching. Every reference column must be reproduced by
    # SOME generated column over the same row set; extra generated columns are
    # permitted and reported.
    if len(rrows) != len(grows):
        return ("WRONG_ROWS",
                f"row count differs: reference {len(rrows)}, generated {len(grows)}", "")

    rms, gms = _col_multisets(rcols, rrows), _col_multisets(gcols, grows)
    used, matched, unmatched = set(), {}, []
    for i in range(len(rcols)):
        hit = next((j for j in gms if j not in used and gms[j] == rms[i]), None)
        if hit is None:
            # Carry the column's own values so an echo of the question can be
            # recognised, not just its name.
            unmatched.append((rcols[i] or f"col{i}", [r[i] for r in rrows]))
        else:
            used.add(hit); matched[rcols[i] or f"col{i}"] = gcols[hit] or f"col{hit}"

    # An unmatched reference column is only a failure when the QUESTION asks
    # for it. A reference query routinely carries an id/code alongside the
    # label it decodes; omitting that id still answers "list the leave types
    # and their entitlement". Judging those as failures would mark correct
    # answers wrong, which the comparison contract explicitly forbids.
    essential = [c for c, vals in unmatched if _essential_column(c, question, vals)]
    inessential = [c for c, _ in unmatched if c not in essential]
    if essential:
        extra_note = (f"; also omitted non-essential {', '.join(inessential)}"
                      if inessential else "")
        return ("MISSING_KEY",
                "reference column(s) the question asks for were not reproduced: "
                + ", ".join(essential) + extra_note,
                f"matched {len(matched)}/{len(rcols)} reference columns")
    unmatched = inessential

    extra = [gcols[j] or f"col{j}" for j in gms if j not in used]
    renamed = [f"{k}->{v}" for k, v in matched.items() if k != v]
    notes = []
    if extra:     notes.append("extra generated column(s): " + ", ".join(extra))
    if unmatched: notes.append("omitted non-essential reference column(s): "
                               + ", ".join(unmatched))
    if renamed:   notes.append("renamed: " + ", ".join(renamed))

    if ordered:
        # Reproject the generated rows onto the reference column order before
        # judging sequence, otherwise a column permutation reads as misordering.
        order = [gcols.index(matched[rcols[i]]) if matched[rcols[i]] in gcols else i
                 for i in range(len(rcols))]
        if [[r[o] for o in order] for r in grows] != rrows:
            return "WRONG_ROWS", "same values but a different row order where the question asks for ranking", "; ".join(notes)

    return "EQUIVALENT", "same answer; only non-essential columns or names differ", "; ".join(notes)


def _hash(result) -> str:
    cols, rows = _as_rows(result)
    return hashlib.sha256(json.dumps(
        {"cols": sorted(cols), "rows": sorted(map(repr, rows))},
        sort_keys=True).encode()).hexdigest()[:16]


def _column_digests(result) -> dict[str, str]:
    """Per-column digest of the value multiset.

    Stored instead of the values themselves: this is live HR data, and
    `eval/verify_golden.py` follows the same rule. Digests still let a verdict
    be re-derived offline — two columns matched iff their digests are equal —
    so a change to the comparison rules does not force a whole re-run.
    """
    cols, rows = _as_rows(result)
    out = {}
    for i, name in enumerate(cols):
        payload = json.dumps(sorted(repr(r[i]) for r in rows), sort_keys=True)
        out[name or f"col{i}"] = hashlib.sha256(payload.encode()).hexdigest()[:16]
    return out


def _column_flags(result, question: str) -> dict[str, dict]:
    """Why each reference column is (not) essential, recorded as flags only."""
    cols, rows = _as_rows(result)
    flags = {}
    for i, name in enumerate(cols):
        key = name or f"col{i}"
        vals = [r[i] for r in rows]
        flags[key] = {
            "helper_id": bool(_HELPER_COLUMN.search(key)),
            "name_like": bool(_NAME_COLUMN.search(key)),
            "echoes_question": not _essential_column(key, question, vals)
                               and not _HELPER_COLUMN.search(key),
            "essential": _essential_column(key, question, vals),
        }
    return flags


# ── pipeline + reference execution ───────────────────────────────────────────
async def run_pipeline(question: str, db):
    from app.modules.nl_query.agent.graph import get_graph
    from app.modules.nl_query.service import _initial_state
    from langchain_core.runnables import RunnableConfig
    state = _initial_state(DATASOURCE_ID, SCHEMA, question, TENANT, "era-benchmark",
                           allowed_tables=None)
    t0 = time.perf_counter()
    result = await get_graph().ainvoke(state, config=RunnableConfig(configurable={"db": db}))
    return result, (time.perf_counter() - t0) * 1000


def stage_records(state: dict, latency_ms: float) -> list[dict]:
    comp = state.get("prompt_composition") or {}
    return [
        {"stage": "intent", "route": state.get("route"),
         "relation": (state.get("intent_contract") or {}).get("relation"),
         "reason": state.get("intent_reason")},
        {"stage": "schema_retrieval",
         "output": state.get("selected_tables"),
         "status": state.get("retrieval_status"),
         "channels": {k: v for k, v in (state.get("reranker_diagnostics") or {}).items()
                      if k in ("used", "picked", "promoted", "reason")},
         "trace_rows": len(state.get("retrieval_trace") or [])},
        {"stage": "query_rules",
         "applied": [r.get("title") for r in (state.get("query_rules_applied") or [])],
         "dropped": [r.get("title") for r in (state.get("query_rules_dropped") or [])],
         # Question-triggered rules the model's rule selection left out.
         "omitted": state.get("query_rules_omitted") or []},
        {"stage": "sql_generation", "model": state.get("sql_model"),
         "prompt_chars": comp.get("total"), "composition": comp,
         "extracted_sql": (state.get("generated_sql") or "").strip()},
        {"stage": "validation", "passed": not state.get("syntax_error"),
         "details": state.get("syntax_error") or "ok"},
        {"stage": "critic", "verdict": state.get("critic_verdict"),
         "issues": state.get("critic_issues") or [],
         "retries": state.get("critic_retry_count", 0)},
        {"stage": "execution",
         "status": "error" if state.get("execution_error") else "ok",
         "row_count": len(state.get("rows") or []),
         "error": state.get("execution_error"),
         "error_kind": state.get("execution_error_kind")},
        {"stage": "retry_gate",
         "triggered": bool(state.get("retry_count") or state.get("exec_retry_count")
                           or state.get("critic_retry_count")),
         "syntax_retries": state.get("retry_count", 0),
         "exec_retries": state.get("exec_retry_count", 0),
         "critic_retries": state.get("critic_retry_count", 0),
         "reason": state.get("syntax_error") or state.get("execution_error")
                   or (state.get("critic_feedback") and "critic_feedback") or None},
        {"stage": "total", "latency_ms": round(latency_ms)},
    ]


async def one_case(case, cfg, db, out_dir: Path):
    from app.core.config import settings
    from app.modules.nl_query.executor import execute_sql

    rec = {"example_id": case["id"], "question": case["question"],
           "reference_sql": case["golden_sql"],
           "db": {"host": "10.11.200.37", "database": "ORCLPDB1", "schema": SCHEMA},
           "category": case.get("category") or case.get("difficulty") or "unknown",
           "domain": case["_domain"],
           "features": case["_features"], "tags": case["tags"],
           "attempts": [], "timeouts_or_reruns": []}

    # Reference side first: a broken reference is an eval-item defect, not a
    # pipeline result, and must not be reported as a pipeline failure.
    try:
        settings.nl_query_statement_timeout_seconds = 300
        ref = await execute_sql(cfg, case["golden_sql"])
        rcols, rrows = _as_rows(ref)
        rec["reference_result"] = {"columns": ref.get("columns"), "row_count": len(rrows),
                                   "hash": _hash(ref),
                                   "column_digests": _column_digests(ref),
                                   "column_flags": _column_flags(ref, case["question"])}
    except Exception as exc:
        rec.update(verdict="REF_ERROR",
                   verdict_reason=f"reference SQL failed: {type(exc).__name__}: {str(exc)[:200]}",
                   final_sql=None, stages=[], column_notes="")
        return rec

    state = None
    for attempt, budget in enumerate(TIMEOUT_LADDER, 1):
        settings.nl_query_statement_timeout_seconds = budget
        try:
            state, ms = await run_pipeline(case["question"], db)
        except Exception as exc:
            rec["attempts"].append({"n": attempt, "sql": None,
                                    "verdict": "EXEC_ERROR",
                                    "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            rec["timeouts_or_reruns"].append(
                {"n": attempt, "statement_timeout_s": budget,
                 "outcome": f"pipeline raised {type(exc).__name__}"})
            if attempt == len(TIMEOUT_LADDER):
                rec.update(verdict="EXEC_ERROR",
                           verdict_reason=f"pipeline raised on every attempt: {type(exc).__name__}",
                           final_sql=None, stages=[], column_notes="")
                return rec
            await asyncio.sleep(10)
            continue

        rec["stages"] = stage_records(state, ms)
        sql = (state.get("generated_sql") or "").strip()
        err = state.get("execution_error") or state.get("error_message")
        if sql and not err:
            break
        rec["attempts"].append({"n": attempt, "sql": sql or None, "verdict": "EXEC_ERROR",
                                "error": (err or "no SQL produced")[:300]})
        rec["timeouts_or_reruns"].append(
            {"n": attempt, "statement_timeout_s": budget,
             "outcome": (err or "no SQL produced")[:200],
             "error_kind": state.get("execution_error_kind") or state.get("error_kind")})
        if attempt == len(TIMEOUT_LADDER):
            rec.update(verdict="EXEC_ERROR",
                       verdict_reason=(err or "no SQL produced after all retries")[:300],
                       final_sql=sql or None, column_notes="")
            return rec
        await asyncio.sleep(15)

    sql = (state.get("generated_sql") or "").strip()
    gen = {"columns": state.get("columns") or [], "rows": state.get("rows") or []}
    gcols, grows = _as_rows(gen)
    verdict, reason, notes = compare(ref, gen, case["question"], case["golden_sql"])
    rec["attempts"].append({"n": len(rec["attempts"]) + 1, "sql": sql, "verdict": verdict})
    rec.update(final_sql=sql,
               generated_result={"columns": gen["columns"], "row_count": len(grows),
                                 "hash": _hash(gen),
                                 "column_digests": _column_digests(gen)},
               verdict=verdict, verdict_reason=reason, column_notes=notes)
    return rec


# -- measurement arms -------------------------------------------------------
#
# An arm is a set of `settings` overrides applied for the whole run and written
# to run_meta.json, so a scorecard can never be read without knowing which
# configuration produced it. Only FLAG-GATED bindings can be reverted this way:
# the 81 PYCODMAS join rules and the curated few-shot / known-failure ROWS are
# data, so `baseline` turns off the blocks that READ them rather than deleting
# them. `query_rules_max_chars = 0` drops every rule because the renderer keeps
# whole rules only, never a partial one.
_ARMS: dict[str, dict] = {
    # Paired table-selection comparison: all other tenant configuration,
    # metadata, models and SQL/critic behavior remain identical.
    "table_control_12": {"retrieval_model_first_enabled": False,
                         "retrieval_table_top_k": 12},
    "table_model_first_14": {"retrieval_model_first_enabled": True,
                             "retrieval_table_top_k": 14},
    # Same policy with two fewer RRF filler slots (2026-10-29). Required
    # tables are never cut; H13 is the case whose needed tables arrived only
    # as filler at positions 13-14 in the pre-rule-selection 14-table run.
    "table_model_first_12": {"retrieval_model_first_enabled": True,
                             "retrieval_table_top_k": 12},
    # ── query-requirements planner A/B (2026-10-26) ────────────────────────
    #
    # The ONLY difference is whether query_requirements calls the LLM to
    # extract quote-anchored semantic requirements. With it off the contract
    # still carries the deterministic curated-metadata bindings and the
    # definitions block, so the result judge and the requirements check keep
    # those; what is removed is only the LLM-proposed requirements on top.
    "req_planner_on":  {"query_requirements_planner_enabled": True},
    "req_planner_off": {"query_requirements_planner_enabled": False},
    "baseline": {
        "few_shot_enabled": False,
        "known_mistakes_enabled": False,
        "code_domain_grounding_enabled": False,
        "query_rules_max_chars": 0,
    },
    "full": {
        "few_shot_enabled": True,
        "known_mistakes_enabled": True,
        "code_domain_grounding_enabled": True,
        "query_rules_max_chars": 12000,
    },
    # ── schema-context arms (2026-10-23) ───────────────────────────────────
    #
    # The curation flags are identical to `full` in all three, so the ONLY
    # thing that varies is how much of the schema reaches the prompt. Stated
    # explicitly rather than inherited from the config defaults, so a run's
    # run_meta.json records which schema arm produced it.
    "ddl_baseline": {
        "few_shot_enabled": True, "known_mistakes_enabled": True,
        "code_domain_grounding_enabled": True, "query_rules_max_chars": 12000,
        "ddl_column_pruning_enabled": False,
        "ddl_column_annotation_max_chars": 0,
        "ddl_table_prose_max_chars": 0,
    },
    "ddl_caps_only": {
        "few_shot_enabled": True, "known_mistakes_enabled": True,
        "code_domain_grounding_enabled": True, "query_rules_max_chars": 12000,
        "ddl_column_pruning_enabled": False,
        "ddl_column_annotation_max_chars": 160,
        "ddl_table_prose_max_chars": 400,
    },
    # Prose caps relaxed 160/400 -> 250/800. The tight arm measured 16/27 vs
    # the baseline's 18/27, and attribution showed 2 of its 3 regressions
    # (H17, H37) lost NO needed column — they were prose/context effects, not
    # pruning failures. This arm keeps the column pruning (which costs nothing
    # on recall) while returning most of the business prose.
    # Column pruning ONLY, prose untouched. The two capped arms both landed at
    # 16/27 against the baseline's 18/27 while breaking DIFFERENT cases
    # (H17/H37/H45 vs H13/H17/H73), which points at run-to-run variance rather
    # than a systematic cost. This arm isolates the half of the change that is
    # provably recall-neutral: needed-column recall 0.994, identical to the
    # full DDL, for roughly -13% of the schema text.
    "ddl_prune_only": {
        "few_shot_enabled": True, "known_mistakes_enabled": True,
        "code_domain_grounding_enabled": True, "query_rules_max_chars": 12000,
        "ddl_column_pruning_enabled": True,
        "ddl_column_annotation_max_chars": 0,
        "ddl_table_prose_max_chars": 0,
    },
    "ddl_moderate": {
        "few_shot_enabled": True, "known_mistakes_enabled": True,
        "code_domain_grounding_enabled": True, "query_rules_max_chars": 12000,
        "ddl_column_pruning_enabled": True,
        "ddl_column_annotation_max_chars": 250,
        "ddl_table_prose_max_chars": 800,
    },
    "ddl_pruned": {
        "few_shot_enabled": True, "known_mistakes_enabled": True,
        "code_domain_grounding_enabled": True, "query_rules_max_chars": 12000,
        "ddl_column_pruning_enabled": True,
        "ddl_column_annotation_max_chars": 160,
        "ddl_table_prose_max_chars": 400,
    },
}


def apply_arm(name):
    """Override settings for this process; return {key: {from, to}} applied."""
    if not name:
        return {}
    from app.core.config import settings
    applied = {}
    for key, value in _ARMS[name].items():
        before = getattr(settings, key)
        object.__setattr__(settings, key, value)
        applied[key] = {"from": before, "to": value}
    return applied


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ids-file", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--gap", type=float, default=25.0,
                    help="seconds between examples (rate-limit headroom)")
    ap.add_argument("--resume", action="store_true",
                    help="skip ids already present in examples.jsonl")
    ap.add_argument("--repeat", type=int, default=1,
                    help="run the whole id list N times. Every reported number "
                         "needs this: four earlier single-pass runs scored "
                         "55.2 to 65.5 percent, and a repeat-3 check on the "
                         "cases that moved showed three of four movements were "
                         "noise rather than signal.")
    ap.add_argument("--dataset", choices=["golden", "heldout"], default="golden",
                    help="which case set to run. 'heldout' is the 35-case test "
                         "split in eval/datasets/orbhrm_heldout_test.py and is "
                         "run ONCE, at the end, on the final configuration.")
    ap.add_argument("--arm", choices=sorted(_ARMS), default=None,
                    help="named set of config overrides for this run (see "
                         "_ARMS). Omit to use the shipped defaults.")
    args = ap.parse_args()

    out_dir = Path(args.out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "examples.jsonl"
    # The resume key carries the repeat index. Without it, repeat 2 of an id
    # would be skipped as "already done" and an N=3 run would silently collapse
    # to a single pass — the exact failure this flag exists to prevent.
    done = set()
    if args.resume and jsonl.exists():
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            try:
                _rec = json.loads(line)
                done.add((_rec["example_id"], _rec.get("repeat", 1)))
            except ValueError: pass

    applied = apply_arm(args.arm)
    (out_dir / "run_meta.json").write_text(json.dumps(
        {"arm": args.arm, "repeat": args.repeat, "overrides": applied,
         "ids_file": args.ids_file, "gap": args.gap}, indent=1), encoding="utf-8")
    if applied:
        print("arm '" + str(args.arm) + "': " + ", ".join(
            f"{k} {v['from']}->{v['to']}" for k, v in applied.items()), flush=True)

    ids = json.load(open(args.ids_file, encoding="utf-8"))

    import importlib
    module = ("eval.datasets.orbhrm_heldout_test" if args.dataset == "heldout"
              else "eval.datasets.orbhrm_golden")
    g = importlib.import_module(module)
    cases = {c["id"]: c for c in g.cases_for()}

    # case_features.json is a hand-built per-case feature table for the golden
    # set; the held-out cases carry their own `domain` and `difficulty`, so it
    # is synthesised for them rather than requiring a parallel file that could
    # drift from the dataset. A missing feature row must never silently drop a
    # case — that is how a test set quietly shrinks.
    feat_file = out_dir / "case_features.json"
    feats = {}
    if feat_file.exists():
        feats = {r["id"]: r for r in json.load(open(feat_file, encoding="utf-8"))}
    missing = [i for i in ids if i not in feats]
    if missing:
        for i in missing:
            c = cases.get(i)
            if c is None:
                continue
            feats[i] = {"id": i,
                        "domain": c.get("domain") or c.get("category") or "unknown",
                        "features": sorted(set(c.get("tags") or []))
                                    + ([c["difficulty"]] if c.get("difficulty") else [])}
        json.dump(list(feats.values()), open(feat_file, "w", encoding="utf-8"), indent=1)
        print(f"synthesised case features for {len(missing)} case(s)", flush=True)

    unknown = [i for i in ids if i not in cases]
    if unknown:
        print(f"ABORT: {len(unknown)} id(s) not in {module}: {unknown[:8]}")
        return 1

    # ── Test-set access log (brief 6.3) ────────────────────────────────────
    #
    # Stamped automatically rather than by hand, because the one moment this
    # matters is the moment it is easiest to forget. Running the held-out set
    # also ABORTS if any id is simultaneously a dev or few_shot case — a case
    # holding two roles fails the run outright per the measurement rules, and
    # discovering that after the fact would invalidate the number.
    if args.dataset == "heldout":
        splits_p = Path("eval/splits.jsonl")
        if splits_p.exists():
            rows = [json.loads(l) for l in
                    splits_p.read_text(encoding="utf-8").splitlines() if l.strip()]
            roles: dict[str, set] = {}
            for r in rows:
                roles.setdefault(r["case_id"], set()).add(r["role"])
            leaked = [i for i in ids if roles.get(i, set()) - {"test"}]
            if leaked:
                print(f"ABORT: test id(s) also hold another role: {leaked}")
                return 1
            stamp = {"run": str(out_dir), "arm": args.arm,
                     "at": datetime.now().isoformat(timespec="seconds")}
            touched = resumed = 0
            for r in rows:
                if r["role"] == "test" and r["case_id"] in set(ids):
                    r.setdefault("used_in", [])
                    if not isinstance(r["used_in"], list):
                        r["used_in"] = [r["used_in"]] if r["used_in"] else []
                    # A resume pass over the SAME output directory is a
                    # continuation of one run, not a second exposure of the
                    # test set. Counting it as a fresh access would wrongly
                    # report the held-out set as used twice — and the recovery
                    # step for infrastructure failures always re-invokes the
                    # harness, so this fires on every properly-recovered run.
                    prior = [u for u in r["used_in"]
                             if isinstance(u, dict) and u.get("run") == str(out_dir)]
                    if prior:
                        prior[-1]["resumed_at"] = stamp["at"]
                        resumed += 1
                    else:
                        r["used_in"].append(stamp)
                        touched += 1
            splits_p.write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            distinct = max((len(r.get("used_in") or []) for r in rows
                            if r["role"] == "test"), default=0)
            print(f"TEST-SET ACCESS LOGGED: {touched} new, {resumed} resumed; "
                  f"{distinct} distinct run(s) for the most-used test case.",
                  flush=True)
            if distinct > 1:
                print("  WARNING: the held-out set has now been run more than "
                      "once. The brief allows ONE run; later runs are no longer "
                      "clean and must be reported as such.", flush=True)
    todo = []
    for rep in range(1, args.repeat + 1):
        for i in ids:
            if (i, rep) in done:
                continue
            c = dict(cases[i])
            c["_domain"] = feats[i]["domain"]; c["_features"] = feats[i]["features"]
            c["_repeat"] = rep
            todo.append(c)

    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.db.models.datasource import Datasource
    from app.modules.datasources.service import _datasource_runtime_config

    print(f"ERA HR DB benchmark — {len(todo)} example(s), gap {args.gap}s "
          f"({len(done)} already done)\n", flush=True)
    async with AsyncSessionLocal() as db:
        ds = (await db.execute(select(Datasource).where(
            Datasource.id == uuid.UUID(DATASOURCE_ID)))).scalar_one()
        cfg = _datasource_runtime_config(ds)
        for n, case in enumerate(todo, 1):
            t0 = time.perf_counter()
            try:
                rec = await one_case(case, cfg, db, out_dir)
            except Exception as exc:                      # never lose an example
                rec = {"example_id": case["id"], "question": case["question"],
                       "verdict": "EXEC_ERROR", "stages": [], "attempts": [],
                       "verdict_reason": f"harness error {type(exc).__name__}: {str(exc)[:200]}",
                       "category": case.get("category") or case.get("difficulty") or "unknown",
                       "domain": case["_domain"],
                       "features": case["_features"], "tags": case.get("tags", []),
                       "timeouts_or_reruns": []}
            # Stamp provenance on every record, including the harness-error
            # path above: a row whose arm or repeat is unknown cannot be scored.
            rec["repeat"] = case["_repeat"]
            rec["arm"] = args.arm
            # Append-as-you-go: a crash on example 20 must not cost the first 19.
            with jsonl.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")
            secs = time.perf_counter() - t0
            print(f"[{n:2}/{len(todo)}] {rec['example_id']:5} {rec['verdict']:15} "
                  f"{secs:6.1f}s  ref={(rec.get('reference_result') or {}).get('row_count','-'):>5} "
                  f"gen={(rec.get('generated_result') or {}).get('row_count','-'):>5}  "
                  f"{rec.get('verdict_reason','')[:70]}", flush=True)
            if n < len(todo):
                await asyncio.sleep(args.gap)
    print(f"\nwrote {jsonl}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
