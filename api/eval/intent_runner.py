"""
eval/intent_runner.py
─────────────────────
Intent-classification benchmark: replays reviewed multi-turn cases through a
classifier variant and scores the routing decision (plan §12).

This is separate from eval/runner.py on purpose. That harness scores SQL by
executing it; this one scores ROUTING, which needs no datasource and no
execution. It only calls models, so it can compare candidates quickly.

NO GOLD CASES SHIP WITH THIS FILE
─────────────────────────────────
Expected labels must be human-reviewed (plan §9). The dataset is meant to be
accumulated from reviewed production turns later — this runner provides the
format and the scoring, and exits with a clear message when the file is absent.

CASE FORMAT — eval/datasets/intent_gold.jsonl, one JSON object per line
───────────────────────────────────────────────────────────────────────
  {
    "id": "C001",
    "history": [
      {"user": "applicants per district",
       "assistant_summary": "Dhaka has the most applicants (1,204)",
       "route": "sql_query", "outcome": "returned_result"}
    ],
    "previous_result": {"available": true, "row_count": 46,
                        "columns": ["district", "applicantCount"]},
    "glossary_terms": [],
    "question": "which district has the most?",
    "expected": {"route": "previous_result_action",
                 "relation": "follow_up",             # optional
                 "result_operation": "answer"}        # optional
  }

VARIANTS
────────
  structured   full policy: deterministic front end -> lightweight -> verifier -> fallback
  lightweight  front end + the small model alone (no escalation) — isolates the model
  legacy       front end + the original single-label classifier, projected onto routes

All variants share the same DETERMINISTIC front end (pure chart re-render / pure
export of an available previous result), because in production those turns
never reach any classifier; scoring a classifier on them would measure nothing
real. The front end uses the export-only HEURISTIC rather than its LLM check,
so replays are reproducible.

USAGE
─────
  .venv/Scripts/python.exe -m eval.intent_runner --variant structured --tenant InsightX
  .venv/Scripts/python.exe -m eval.intent_runner --variant lightweight --model llama3.2:3b
  .venv/Scripts/python.exe -m eval.intent_runner --variant structured --history-turns 1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.modules.nl_query.intent.contract import ROUTES

_EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_DATASET = _EVAL_DIR / "datasets" / "intent_gold.jsonl"
RESULTS_DIR = _EVAL_DIR / "results"


# ─────────────────────────────────────────────────────────────────────────────
# Dataset
# ─────────────────────────────────────────────────────────────────────────────

class DatasetError(ValueError):
    pass


def load_cases(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise DatasetError(
            f"No intent evaluation cases at {path}. Reviewed cases are accumulated "
            "from production turns later (see this module's docstring for the format)."
        )
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"{path.name}:{lineno}: invalid JSON ({exc.msg})") from exc
        validate_case(case, where=f"{path.name}:{lineno}")
        if case["id"] in seen:
            raise DatasetError(f"{path.name}:{lineno}: duplicate case id {case['id']!r}")
        seen.add(case["id"])
        cases.append(case)
    if not cases:
        raise DatasetError(f"{path} contains no cases.")
    return cases


def validate_case(case: Any, *, where: str = "case") -> None:
    if not isinstance(case, dict):
        raise DatasetError(f"{where}: a case must be a JSON object")
    for key in ("id", "question", "expected"):
        if key not in case:
            raise DatasetError(f"{where}: missing '{key}'")
    route = (case["expected"] or {}).get("route")
    if route not in ROUTES:
        raise DatasetError(f"{where}: expected.route {route!r} is not one of {ROUTES}")


# ─────────────────────────────────────────────────────────────────────────────
# Scoring (pure — unit tested)
# ─────────────────────────────────────────────────────────────────────────────

def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile; 0.0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return float(ordered[rank - 1])


def score(records: list[dict[str, Any]]) -> dict[str, Any]:
    """
    records: [{"id", "expected": {...}, "predicted": {"route", "relation",
    "result_operation"}, "latency_ms", "valid": bool, "escalated": bool}]
    """
    n = len(records)
    confusion: dict[str, Counter] = defaultdict(Counter)
    for r in records:
        confusion[r["expected"]["route"]][r["predicted"].get("route") or "(none)"] += 1

    per_route: dict[str, dict[str, float]] = {}
    labels = sorted({r["expected"]["route"] for r in records} | {r["predicted"].get("route") or "(none)" for r in records})
    for label in labels:
        tp = confusion[label][label]
        fp = sum(confusion[other][label] for other in confusion if other != label)
        fn = sum(count for pred, count in confusion[label].items() if pred != label)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_route[label] = {"precision": precision, "recall": recall, "f1": f1, "support": tp + fn}

    expected_labels = [l for l in labels if per_route[l]["support"] > 0]
    macro_f1 = sum(per_route[l]["f1"] for l in expected_labels) / len(expected_labels) if expected_labels else 0.0

    def _field_accuracy(field: str) -> Optional[float]:
        scored = [r for r in records if r["expected"].get(field) is not None]
        if not scored:
            return None
        return sum(1 for r in scored if r["predicted"].get(field) == r["expected"][field]) / len(scored)

    latencies = [float(r.get("latency_ms", 0)) for r in records]
    return {
        "cases": n,
        "route_accuracy": sum(1 for r in records if r["predicted"].get("route") == r["expected"]["route"]) / n if n else 0.0,
        "route_macro_f1": macro_f1,
        "relation_accuracy": _field_accuracy("relation"),
        "result_operation_accuracy": _field_accuracy("result_operation"),
        "previous_filters_accuracy": _field_accuracy("previous_filters"),
        "per_route": per_route,
        "confusion": {k: dict(v) for k, v in confusion.items()},
        "valid_output_rate": sum(1 for r in records if r.get("valid", True)) / n if n else 0.0,
        "escalation_rate": sum(1 for r in records if r.get("escalated")) / n if n else 0.0,
        "latency_ms": {p: percentile(latencies, q) for p, q in (("p50", 50), ("p90", 90), ("p95", 95))},
    }


def render_markdown(sc: dict[str, Any], meta: dict[str, Any]) -> str:
    def pct(v: Optional[float]) -> str:
        return "n/a" if v is None else f"{v * 100:.1f}%"

    lines = [
        f"# Intent benchmark — {meta['variant']}",
        "",
        f"- model: `{meta.get('model')}` · prompt: `{meta.get('prompt_version')}` · history turns: {meta.get('history_turns')}",
        f"- cases: {sc['cases']} · route accuracy {pct(sc['route_accuracy'])} · macro-F1 {pct(sc['route_macro_f1'])}",
        f"- relation accuracy {pct(sc['relation_accuracy'])} · result-operation accuracy {pct(sc['result_operation_accuracy'])}",
        f"- previous-filter accuracy {pct(sc['previous_filters_accuracy'])}",
        f"- valid output {pct(sc['valid_output_rate'])} · escalated {pct(sc['escalation_rate'])}",
        f"- latency p50/p90/p95: {sc['latency_ms']['p50']:.0f} / {sc['latency_ms']['p90']:.0f} / {sc['latency_ms']['p95']:.0f} ms",
        (f"- pacing: {meta.get('pause_s')}s between cases · up to {meta.get('attempts')} attempts per case"
         if meta.get("pause_s") is not None else "- pacing: none"),
        ("- **CLEAN RUN** — every case decided by the model, no provider errors"
         if meta.get("clean", True) else
         f"- **UNCLEAN RUN — DO NOT REPORT** — provider errors survived on: "
         f"{', '.join(meta.get('unclean_cases') or [])}"),
        "",
        "| route | precision | recall | F1 | support |",
        "|---|---|---|---|---|",
    ]
    for route, m in sorted(sc["per_route"].items()):
        lines.append(f"| {route} | {pct(m['precision'])} | {pct(m['recall'])} | {pct(m['f1'])} | {m['support']} |")
    lines += ["", "Confusion (expected → predicted):", ""]
    for exp, preds in sorted(sc["confusion"].items()):
        lines.append(f"- **{exp}** → " + ", ".join(f"{p}: {c}" for p, c in sorted(preds.items())))
    return "\n".join(lines) + "\n"


# ─────────────────────────────────────────────────────────────────────────────
# Replay
# ─────────────────────────────────────────────────────────────────────────────

def build_messages(history: list[dict[str, Any]]):
    from langchain_core.messages import AIMessage, HumanMessage

    messages = []
    for turn in history or []:
        if turn.get("user") is not None:
            messages.append(HumanMessage(content=turn["user"]))
        if turn.get("assistant_summary") is not None:
            outcome = turn.get("outcome", "answered")
            messages.append(AIMessage(content=turn["assistant_summary"], additional_kwargs={
                "route": turn.get("route"),
                "relation": turn.get("relation"),
                "failed": outcome == "failed",
                "has_result": outcome == "returned_result",
            }))
    return messages


def front_end_decision(case: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The deterministic detector's decision for this case, or None to classify."""
    from app.modules.nl_query.agent.nodes.export_detector import _heuristic_export_only, detect_export_format
    from app.modules.nl_query.intent.deterministic import (
        deterministic_conversational, is_negative_feedback, is_pure_reference,
        is_vague_request,
    )
    from app.modules.nl_query.viz_request import detect_viz_only_request

    available = bool((case.get("previous_result") or {}).get("available"))
    question = case["question"]

    # MIRROR export_detector_node's ACTIVE-MODE front end, in its order.
    #
    # This was missing, and it made the benchmark measure a path production does
    # not use: greetings, acknowledgements, bare back-references and criticism
    # are all decided deterministically BEFORE any classifier runs, so scoring a
    # model on them reported failures that could never happen in production. It
    # understated the structured variant by 8 of 65 cases.
    kind = deterministic_conversational(question)
    if kind:
        return {"route": "conversational",
                "relation": "follow_up" if case.get("history") else "new_topic"}
    if not (case.get("history") or []) and is_pure_reference(question):
        return {"route": "clarification_required", "relation": "new_topic"}
    if is_vague_request(question):
        return {"route": "clarification_required",
                "relation": "follow_up" if case.get("history") else "new_topic"}
    if is_negative_feedback(question):
        # Criticism with nothing to act on: no query answers "you are wrong", so
        # the only useful reply asks what was wrong. _clarify() in production.
        return {"route": "clarification_required",
                "relation": "correction" if case.get("history") else "new_topic"}
    if available and detect_viz_only_request(question):
        return {"route": "previous_result_action", "relation": "follow_up", "result_operation": "rerender"}
    if available and detect_export_format(question) and _heuristic_export_only(question):
        return {"route": "previous_result_action", "relation": "follow_up", "result_operation": "export"}
    return None


async def replay(case: dict[str, Any], *, variant: str, tenant_id: str, db: Any) -> dict[str, Any]:
    from app.core.llm_factory import get_chat
    from app.modules.nl_query.intent.classifier import classify_turn, normalize, run_lightweight
    from app.modules.nl_query.intent.contract import legacy_intent_to_route
    from app.modules.nl_query.intent.history import PreviousResultMeta, build_classifier_input
    from app.core.config import settings

    started = time.perf_counter()
    front = front_end_decision(case)
    if front is not None:
        return _record(case, front, started, valid=True, escalated=False)

    pr = case.get("previous_result") or {}
    meta = PreviousResultMeta(bool(pr.get("available")), int(pr.get("row_count") or 0), tuple(pr.get("columns") or ()))
    messages = build_messages(case.get("history") or [])

    if variant == "legacy":
        from app.modules.nl_query.agent.nodes.intent_classifier import _legacy_classify
        out = await _legacy_classify(
            {"question": case["question"], "tenant_id": tenant_id, "messages": messages, "glossary_context": ""}, db,
        )
        return _record(case, {"route": legacy_intent_to_route(out["intent"])}, started, valid=True, escalated=False)

    if variant == "lightweight":
        user_input = build_classifier_input(
            question=case["question"], messages=messages, previous_result=meta,
            glossary_terms=case.get("glossary_terms") or (),
            max_turns=settings.intent_history_turns, user_chars=settings.intent_history_user_chars,
            summary_chars=settings.intent_history_summary_chars,
        )
        attempt = await run_lightweight(user_input=user_input, tenant_id=tenant_id, db=db, get_chat=get_chat)
        if attempt.contract is None:
            return _record(case, {}, started, valid=False, escalated=False)
        hist = case.get("history") or []
        prev_q = hist[-1].get("user", "") if hist else ""
        contract, _ = normalize(attempt.contract, has_history=bool(messages),
                                previous_result=meta, question=case["question"],
                                previous_question=prev_q)
        return _record(case, _pred(contract), started, valid=True, escalated=False)

    decision = await classify_turn(
        question=case["question"], messages=messages, previous_result=meta, tenant_id=tenant_id, db=db,
        glossary_terms=case.get("glossary_terms") or (),
    )
    valid = decision.lightweight is not None and decision.lightweight.contract is not None
    rec = _record(case, _pred(decision.contract), started, valid=valid, escalated=bool(decision.escalation_reasons))
    # Provenance, so an escalation or a misroute in a run can be explained from
    # the result file alone (the same three facts chat_messages now stores).
    light = decision.lightweight.contract if decision.lightweight else None
    rec.update(source=decision.source, escalation_reasons=list(decision.escalation_reasons),
               notes=list(decision.notes),
               light_predicted=_pred(light) if light is not None else {},
               light_validation=decision.lightweight.validation if decision.lightweight else None,
               light_model=decision.lightweight.model if decision.lightweight else None,
               verifier_validation=decision.verifier.validation if decision.verifier else None,
               verifier_model=decision.verifier.model if decision.verifier else None)
    return rec


def _pred(contract) -> dict[str, Any]:
    return {
        "route": contract.route,
        "relation": contract.relation,
        "result_operation": contract.result_operation,
        "previous_filters": contract.previous_filters,
        "presentation_action": contract.presentation_action,
        "analytical_operations": list(contract.analytical_operations),
    }


def _record(case, predicted, started, *, valid, escalated) -> dict[str, Any]:
    return {
        "id": case["id"], "expected": case["expected"], "predicted": predicted,
        "latency_ms": int((time.perf_counter() - started) * 1000), "valid": valid, "escalated": escalated,
    }


_INFRA_FAILURES = ("unavailable", "timeout")


def _infra_failed(rec: dict[str, Any]) -> bool:
    """True when a model call failed for transport reasons (rate limit, timeout).

    Such a record describes the PROVIDER, not the classifier: the turn silently
    falls through to the verifier/fallback path, so its route is not evidence
    about the prompt version under test.
    """
    return (rec.get("light_validation") in _INFRA_FAILURES
            or rec.get("verifier_validation") in _INFRA_FAILURES)


def _infra_reason(rec: dict[str, Any]) -> str:
    bits = [f"{stage}={rec.get(f'{stage}_validation')}"
            for stage in ("light", "verifier")
            if rec.get(f"{stage}_validation") in _INFRA_FAILURES]
    return ", ".join(bits) or "provider error"


async def _amain(args: argparse.Namespace) -> int:
    from app.core.config import settings
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.intent.contract import PROMPT_VERSION

    try:
        cases = load_cases(Path(args.dataset))
    except DatasetError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.model:
        settings.intent_model = args.model
    if args.history_turns is not None:
        settings.intent_history_turns = args.history_turns

    # Resume support: keep the prior run's records for every case we are not
    # replaying, so filling a provider-error gap yields a COMPLETE scorecard
    # rather than a second partial one (contract_runner's checkpoint rule).
    prior: dict[str, dict[str, Any]] = {}
    if args.merge_into:
        prior_doc = json.loads(Path(args.merge_into).read_text(encoding="utf-8"))
        prior = {r["id"]: r for r in prior_doc.get("records", [])}
        print(f"merging into {args.merge_into} ({len(prior)} prior records)")
    if args.case:
        wanted = set(args.case)
        missing = wanted - {c["id"] for c in cases}
        if missing:
            print(f"unknown case id(s): {', '.join(sorted(missing))}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c["id"] in wanted]
        print(f"replaying {len(cases)} case(s): {', '.join(c['id'] for c in cases)}")

    records = []
    unclean: list[str] = []
    async with AsyncSessionLocal() as db:
        for i, case in enumerate(cases):
            if i and args.pause:
                await asyncio.sleep(args.pause)
            rec = await replay(case, variant=args.variant, tenant_id=args.tenant, db=db)
            # A 429/timeout is provider health, NOT the classifier's judgment.
            # Scoring such a record measures the fallback path instead of the
            # thing under test, so retry it with backoff before accepting it.
            for attempt in range(2, args.attempts + 1):
                if not _infra_failed(rec):
                    break
                delay = args.retry_backoff * (attempt - 1)
                print(f"  {case['id']}: {_infra_reason(rec)} — retry {attempt}/{args.attempts} "
                      f"in {delay:.0f}s", file=sys.stderr, flush=True)
                await asyncio.sleep(delay)
                rec = await replay(case, variant=args.variant, tenant_id=args.tenant, db=db)
            if _infra_failed(rec):
                unclean.append(case["id"])
            records.append(rec)

    if prior:
        # Replayed records win; everything else carries over, then the combined
        # set is re-scored as a whole.
        replayed = {r["id"] for r in records}
        merged = [r for r in prior.values() if r["id"] not in replayed] + records
        order = {c["id"]: i for i, c in enumerate(load_cases(Path(args.dataset)))}
        records = sorted(merged, key=lambda r: order.get(r["id"], 1 << 30))
        unclean = [r["id"] for r in records if _infra_failed(r)]

    meta = {
        "variant": args.variant, "model": settings.intent_model, "prompt_version": PROMPT_VERSION,
        "history_turns": settings.intent_history_turns, "dataset": str(args.dataset),
        "ran_at": datetime.now(timezone.utc).isoformat(),
        "pause_s": args.pause, "attempts": args.attempts,
        "clean": not unclean, "unclean_cases": unclean,
    }
    sc = score(records)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = RESULTS_DIR / f"intent_{args.variant}_{stamp}"
    base.with_suffix(".json").write_text(json.dumps({"meta": meta, "score": sc, "records": records}, indent=2), encoding="utf-8")
    base.with_suffix(".md").write_text(render_markdown(sc, meta), encoding="utf-8")
    print(render_markdown(sc, meta))
    print(f"Written: {base.with_suffix('.json')}")
    if unclean:
        print(f"\nUNCLEAN RUN — {len(unclean)} case(s) still hit provider errors after "
              f"{args.attempts} attempts: {', '.join(unclean)}", file=sys.stderr)
        print("The scores above measure the fallback path, not the classifier. "
              "Do not report them.", file=sys.stderr)
        return 3
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Intent-classification routing benchmark")
    p.add_argument("--variant", choices=["structured", "lightweight", "legacy"], default="structured")
    p.add_argument("--dataset", default=str(DEFAULT_DATASET))
    p.add_argument("--tenant", default="InsightX", help="Tenant whose model configuration is used.")
    p.add_argument("--model", help="Override settings.intent_model for this run.")
    p.add_argument("--history-turns", type=int, help="Override settings.intent_history_turns for this run.")
    p.add_argument("--pause", type=float, default=2.0,
                   help="Seconds between cases, to stay under provider rate limits.")
    p.add_argument("--attempts", type=int, default=4,
                   help="Attempts per case when a model call fails on rate limit/timeout.")
    p.add_argument("--retry-backoff", type=float, default=20.0,
                   help="Backoff seconds, multiplied by the attempt number.")
    p.add_argument("--case", nargs="*",
                   help="Replay only these case ids (use with --merge-into to fill a gap).")
    p.add_argument("--merge-into",
                   help="Prior results JSON; re-run cases replace their old records and the "
                        "whole set is re-scored, so a topped-up run is still a complete one.")
    return asyncio.run(_amain(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
