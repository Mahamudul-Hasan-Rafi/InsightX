"""
eval/gate_runner.py
───────────────────
Scores the conversational gate (intent/conversational_gate.py) on the
destination each turn actually reaches, with the regex layer in front of it
exactly as production runs them.

    regex hit            -> its existing destination, no model call
    ACK                  -> conversational   (chat_node)
    NEGATIVE             -> clarification    (quotes the user's question back)
    DATA | NEUTRAL       -> classifier       (the normal pipeline)

TWO FAILURE KINDS, AND THEY ARE NOT EQUIVALENT — which is why this does not
report a single accuracy number and stop:

  DANGEROUS   a turn that needed the pipeline was diverted to chat or to a
              clarification. The user's question is silently never run. The
              regex layer's measured rate is 0 over 111 turns, and nothing may
              sit in front of the pipeline at a worse rate.
  SAFE        a conversational turn was handed to the classifier instead of
              being short-circuited. Costs one call; the classifier gets it
              right. This is what NEUTRAL is FOR.

CASES come from two places:
  * eval/datasets/intent_gold.jsonl and orbhrm_multiturn.jsonl — the reviewed
    routing sets, mapped to destinations;
  * eval/datasets/conversational_gate.jsonl — phrasings the regexes miss plus
    adversarial ones that merely look conversational. AUTHOR-WRITTEN, not
    reviewed: treat as directional until someone reads them.

  .venv/Scripts/python.exe -m eval.gate_runner
  .venv/Scripts/python.exe -m eval.gate_runner --model granite4.1:8b
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

_EVAL_DIR = Path(__file__).resolve().parent
_DATASETS = _EVAL_DIR / "datasets"


def expected_destination(route: str, question: str) -> str:
    """
    What the GATE should do with this turn — not where the turn finally ends up.

    The gate has exactly two jobs: divert, or hand on. A clarification_required
    turn that the CLASSIFIER produces is a correct pass-through, not a miss, so
    it is "classifier" here. Only criticism — which the deterministic layer
    answers with a clarification quoting the question back — is a divert.

    Turns the regexes decide before the gate are excluded from scoring entirely
    (see run()): the gate never sees them, and their behaviour is unchanged.
    """
    from app.modules.nl_query.intent.deterministic import is_negative_feedback

    if route == "conversational":
        return "conversational"
    if is_negative_feedback(question):
        return "clarification"
    return "classifier"


def load_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for name in ("intent_gold.jsonl", "orbhrm_multiturn.jsonl"):
        path = _DATASETS / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            case = json.loads(line)
            previous = ""
            for turn in reversed(case.get("history") or []):
                if turn.get("assistant_summary"):
                    previous = turn["assistant_summary"]
                    break
            cases.append({
                "id": case["id"], "question": case["question"], "previous_answer": previous,
                "want": expected_destination(case["expected"]["route"], case["question"]),
                "source": name.replace(".jsonl", ""),
            })

    gate_path = _DATASETS / "conversational_gate.jsonl"
    if gate_path.exists():
        for i, line in enumerate(gate_path.read_text(encoding="utf-8").splitlines()):
            if not line.strip():
                continue
            row = json.loads(line)
            cases.append({
                "id": f"G{i:02d}", "question": row["question"],
                "previous_answer": row.get("previous_answer", ""),
                "want": row["expected_destination"], "source": "gate-set",
            })
    return cases


async def run(cases: list[dict[str, Any]], model: str | None) -> list[dict[str, Any]]:
    from app.core.config import settings
    from app.modules.nl_query.intent.conversational_gate import DESTINATION, classify_conversational
    from app.modules.nl_query.intent.deterministic import (
        deterministic_conversational, is_negative_feedback, is_vague_request,
    )
    from app.db.session import AsyncSessionLocal

    if model:
        settings.conversational_gate_model = model

    out: list[dict[str, Any]] = []
    async with AsyncSessionLocal() as db:
        for case in cases:
            question = case["question"]
            # The free layer first — exactly the order deterministic_gate_node uses.
            # Decided before the gate — recorded for the coverage line, but not
            # scored: the gate never saw these and cannot have got them wrong.
            if deterministic_conversational(question):
                out.append({**case, "got": "conversational", "by": "regex", "label": "-", "ms": 0})
                continue
            if is_vague_request(question) or is_negative_feedback(question):
                out.append({**case, "got": "clarification", "by": "regex", "label": "-", "ms": 0})
                continue
            label, ms = await classify_conversational(
                question=question, previous_answer=case["previous_answer"],
                tenant_id="InsightX", db=db,
            )
            out.append({**case, "got": DESTINATION[label], "by": "gate", "label": label, "ms": ms})
    return out


def report(results: list[dict[str, Any]]) -> int:
    # Score ONLY the turns the gate actually decided. The regexes run first and
    # are unchanged, so including them would credit (or blame) the gate for
    # decisions it never made.
    scored = [r for r in results if r["by"] == "gate"]
    dangerous = [r for r in scored if r["want"] == "classifier" and r["got"] != "classifier"]
    safe = [r for r in scored if r["want"] != "classifier" and r["got"] == "classifier"]
    contained = [r for r in scored
                 if r["want"] != r["got"] and r not in dangerous and r not in safe]
    correct = sum(1 for r in scored if r["want"] == r["got"])
    latencies = sorted(r["ms"] for r in scored)

    print(f"cases                 {len(results)} total, "
          f"{len(results) - len(scored)} decided by regex before the gate, "
          f"{len(scored)} scored")
    print(f"scored mix            {dict(Counter(r['want'] for r in scored))}")
    print(f"correct destination   {correct}/{len(scored)} = {correct / len(scored) * 100:.1f}%")
    print(f"DANGEROUS diversions  {len(dangerous)}  <- needed the pipeline, short-circuited away")
    print(f"safe fall-throughs    {len(safe)}  <- handled by the classifier instead (one call)")
    print(f"wrong-but-contained   {len(contained)}  <- chat_node vs clarification mix-up")
    if latencies:
        p95 = latencies[max(0, int(len(latencies) * 0.95) - 1)]
        print(f"gate latency p50/p95  {latencies[len(latencies) // 2]} / {p95} ms")

    for tag, group in (("DANGEROUS", dangerous), ("safe fall-through", safe), ("contained", contained)):
        if group:
            print(f"\n{tag}:")
            for r in group:
                print(f"   {r['id']:7} [{r['source']:18}] {r['question'][:44]:46} "
                      f"want={r['want']:14} got={r['got']:14} ({r['label']})")

    # Non-zero exit on a dangerous diversion: this is the adoption gate, so it
    # must be able to fail a pipeline rather than print a number nobody reads.
    return 1 if dangerous else 0


# ─────────────────────────────────────────────────────────────────────────────
# The DOMAIN check — a second, separate question asked of the same small model
# ─────────────────────────────────────────────────────────────────────────────
#
# Scored apart from the reaction gate because its two failure kinds are not the
# reaction gate's, and are not each other's either:
#
#   REFUSED    a real question answered "Sorry — I can only answer questions
#              about the data in this source". The user is told, wrongly and with
#              apparent authority, that their question is out of scope. This is
#              the adoption gate: it must be ZERO, and a non-zero count fails the
#              run, exactly as a dangerous diversion does above.
#   MISSED     an out-of-domain question let through. Costs one pipeline run and
#              a confused answer — bad, which is why this exists, but recoverable
#              and already survivable: before this check existed, EVERY one of
#              these was missed.
#
# Two blurb fixtures, because the two SOURCES behave differently and only one of
# them is well-behaved. These are the real strings domain_blurb() produced on two
# live datasources on 2026-10-07.

_BLURBS: dict[str, str] = {
    # business_domains tags — curated, compact, and the better of the two.
    "hr": ("employee, payroll, attendance, leave, benefits, tax, organization, workflow, "
           "calendar, profile, history, gratuity, provident fund, leadership, promotion, "
           "audit, access control, movement"),
    # The description fallback, for a datasource with no tags at all. Kept
    # verbatim including its noise: this is the shape that broke the v1 prompt
    # (3/10), and a tidied-up version would not reproduce the failure. Note the
    # mid-word cuts are from the OLD [:70] slice and are deliberately preserved
    # as a regression fixture.
    "ai": ("Stores structured knowledge articles about banking products and servic; "
           "Stores conversation history between users and AI assistants, capturing; "
           "Stores support escalation tickets created when users encounter issues ; "
           "Stores definitions for AI-powered conversational flows that guide user; "
           "Stores segmented text chunks extracted from knowledge documents for AI; "
           "Stores structured knowledge documents about banking products and servi; "
           "Represents a single message exchanged within a user-AI conversation th; "
           "Stores configuration for the set of UI chips that appear on the applic; "
           "Stores the transient state of an active conversation session, linking "),
}


def load_domain_cases() -> list[dict[str, Any]]:
    path = _DATASETS / "domain_check.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


async def run_domain(cases: list[dict[str, Any]], model: str | None) -> list[dict[str, Any]]:
    from app.core.config import settings
    from app.db.session import AsyncSessionLocal
    from app.modules.nl_query.intent.conversational_gate import is_in_domain

    if model:
        settings.conversational_gate_model = model

    out: list[dict[str, Any]] = []
    async with AsyncSessionLocal() as db:
        for case in cases:
            verdict = await is_in_domain(
                question=case["question"],
                previous_answer=case.get("previous_answer", ""),
                blurb=_BLURBS[case["blurb"]],
                tenant_id="InsightX", db=db,
            )
            out.append({**case, "got": verdict or "NONE"})
    return out


def report_domain(results: list[dict[str, Any]]) -> int:
    # Only a confident OUTSIDE ends a turn, so that is the only verdict scored as
    # a decision. DOMAIN, UNSURE and None are all "the turn proceeds" and are
    # indistinguishable downstream — collapsing them here keeps the score honest
    # about what the node actually does with them.
    wanted_outside = [r for r in results if r["expected"] == "OUTSIDE"]
    wanted_domain = [r for r in results if r["expected"] == "DOMAIN"]
    caught = [r for r in wanted_outside if r["got"] == "OUTSIDE"]
    refused = [r for r in wanted_domain if r["got"] == "OUTSIDE"]

    # "NONE" is not a wrong answer — it is NO answer: a timeout, an outage or an
    # unreadable reply, all of which fail open to the turn proceeding. Reporting
    # it as a miss blames the PROMPT for what is an availability problem, and the
    # two have completely different remedies. MEASURED: four consecutive NONEs
    # opened a run that immediately followed the 120-call reaction benchmark, and
    # the same four came back OUTSIDE when run on their own — a cold first call
    # against conversational_gate_timeout_seconds, not a judgement at all.
    no_answer = [r for r in wanted_outside if r["got"] == "NONE"]
    missed = [r for r in wanted_outside if r["got"] not in ("OUTSIDE", "NONE")]
    judged = len(wanted_outside) - len(no_answer)

    print("\n── domain check ──────────────────────────────────────────────")
    print(f"cases                 {len(results)} "
          f"({len(wanted_outside)} out-of-domain, {len(wanted_domain)} real)")
    print(f"out-of-domain caught  {len(caught)}/{judged} of those JUDGED"
          + (f" = {len(caught) / judged * 100:.1f}%" if judged else ""))
    print(f"REFUSED real questions {len(refused)}  <- a real question told it is out of scope")
    print(f"missed                {len(missed)}  <- judged in-domain; one wasted pipeline run each")
    print(f"no judgement          {len(no_answer)}  <- timeout/outage; fails open, same as the check being off")
    print(f"verdict mix           {dict(Counter(r['got'] for r in results))}")

    for tag, group in (("REFUSED", refused), ("missed", missed), ("no judgement", no_answer)):
        if group:
            print(f"\n{tag}:")
            for r in group:
                print(f"   {r['id']:5} [{r['blurb']:3}] {r['question'][:52]:54} "
                      f"want={r['expected']:8} got={r['got']}")

    # Same discipline as the reaction gate: the asymmetric failure fails the run.
    return 1 if refused else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Conversational gate benchmark")
    parser.add_argument("--model", help="Override settings.conversational_gate_model.")
    parser.add_argument("--domain-only", action="store_true",
                        help="Skip the reaction gate and score only the domain check.")
    args = parser.parse_args()

    status = 0
    if not args.domain_only:
        cases = load_cases()
        if not cases:
            print("No cases found under eval/datasets/.", file=sys.stderr)
            return 2
        status |= report(asyncio.run(run(cases, args.model)))

    domain_cases = load_domain_cases()
    if domain_cases:
        status |= report_domain(asyncio.run(run_domain(domain_cases, args.model)))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
