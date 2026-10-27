"""
tests/test_intent_quality.py
─────────────────────────────
Does intent classification still route messages to the right place?

WHY THIS EXISTS
───────────────
Retrieval has had a gate for a while (tests/test_retrieval_quality.py) and intent
had none. Every intent number in this project was produced by running
eval/intent_runner.py by hand, so nothing would have noticed them regressing —
and an intent regression is the kind that hides. The pipeline still answers; it
just answers the wrong KIND of thing. A greeting runs a query, a complaint is sent
to SQL generation, a follow-up is answered out of a stored result that cannot
contain the answer. No error is raised in any of those cases.

Measured route accuracy went 72.3% -> 96.9% over one working session. Without a
gate, drifting back is invisible.

TWO TIERS, AND WHY
──────────────────
Tier 1 (always runs, no database, no model, milliseconds) checks the things that
break silently and cost nothing to verify: that the dataset still loads, has not
quietly shrunk, still covers every route and relation, and that the deterministic
front end still decides the cases that must never reach a model.

Tier 2 (opt-in, needs the metadata DB + Ollama, ~4-5 minutes) is the real accuracy
floor. It is opt-in rather than infra-gated because 65 cases at ~4.2s each is
roughly 30x the runtime of this entire test suite; making it default would stop
people running the suite at all. CI should set RUN_INTENT_GATE=1.

    RUN_INTENT_GATE=1 python -m pytest tests/test_intent_quality.py -q -s

SCORING IS REUSED, NOT REIMPLEMENTED
────────────────────────────────────
load_cases(), front_end_decision(), replay() and score() all come from
eval.intent_runner. A second copy of the metric here would drift from the CLI's,
and this codebase has already paid for that mistake once — two copies of table
selection disagreed for months while a docstring asserted there was only one.
"""
from __future__ import annotations

import asyncio
import os
from collections import Counter
from pathlib import Path

import pytest

from eval.intent_runner import (
    DEFAULT_DATASET,
    front_end_decision,
    load_cases,
    replay,
    score,
)

# ── floors ──────────────────────────────────────────────────────────────────
#
# MEASURED on the structured variant, 65 cases, granite4.1:3b:
#     route accuracy 96.9%   macro-F1 97.1%   relation 83.1%
#
# Each floor sits far enough below the measured value to absorb one or two cases
# of model noise without absorbing a real regression. n=65, so one case is ~1.5
# points.
#
# RAISE THESE when a change improves the numbers. A floor nobody ever tightens
# stops being a gate — the same convention test_retrieval_quality.py follows, and
# for the same reason.
MIN_ROUTE_ACCURACY = 0.95      # measured 96.9%  (63/65)
MIN_ROUTE_MACRO_F1 = 0.95      # measured 97.1%
MIN_RELATION_ACCURACY = 0.80   # measured 83.1%

# The dataset must not shrink to make the gate pass. Deleting an inconvenient case
# is the cheapest way to turn a red gate green, so the count is asserted too.
MIN_CASES = 65


# ─────────────────────────────────────────────────────────────────────────────
# Tier 1 — always runs. No database, no model.
# ─────────────────────────────────────────────────────────────────────────────

def _cases():
    return load_cases(Path(DEFAULT_DATASET))


def test_the_dataset_loads_and_validates():
    """
    Uses the runner's own loader, so the gate and the CLI cannot disagree about
    whether a case is well-formed. load_cases() raises DatasetError on invalid
    JSON, a missing field, an unknown route, or a duplicate id.
    """
    cases = _cases()
    assert len(cases) >= MIN_CASES, (
        f"intent gold set has {len(cases)} cases, expected at least {MIN_CASES}. "
        "Cases should be added, never removed to make a gate pass."
    )


def test_every_route_is_covered():
    """
    A route with no cases is a route with no gate. All five must be represented,
    and each with enough cases that one flip cannot swing its whole score.
    """
    counts = Counter(c["expected"]["route"] for c in _cases())
    for route in ("sql_query", "previous_result_action", "conversational",
                  "schema_exploration", "clarification_required"):
        assert counts.get(route, 0) >= 3, f"{route}: only {counts.get(route, 0)} case(s)"


def test_every_relation_is_covered():
    """
    relation is not cosmetic: it decides what history SQL generation may see
    (intent/context_policy.py) and it gates table_selector's topic-aware
    retrieval, measured at recall@12 7/11 -> 11/11 for follow-ups. It is also the
    axis the small model does worst on, so thin coverage here would hide the most
    likely regression.
    """
    counts = Counter(c["expected"].get("relation") for c in _cases())
    # intent-v6: the three relations context_policy actually acts on.
    for relation in ("new_topic", "follow_up", "correction"):
        assert counts.get(relation, 0) >= 2, (
            f"{relation}: only {counts.get(relation, 0)} case(s)"
        )


def test_most_cases_carry_conversation_history():
    """
    Single-turn routing is the easy half, and the structured classifier already
    scored 20/20 on it while failing multi-turn. A gold set that drifted toward
    first-turn questions would report a healthy number and measure nothing.
    """
    cases = _cases()
    with_history = sum(1 for c in cases if c.get("history"))
    assert with_history >= len(cases) // 2, (
        f"only {with_history}/{len(cases)} cases have history"
    )


def test_the_deterministic_front_end_still_decides_what_it_must():
    """
    These never reach a model in production — export_detector_node settles them
    first — so they must be settled here too, with no infrastructure at all.

    Every one of these is a measured past failure:
      C012-shape  "thanks, that's helpful"      was routed clarification_required
      C021-shape  "that number looks wrong"     was routed sql_query
      C017-shape  "show me the data"            was routed sql_query
    """
    probes = [
        ("hello",                      {},                   "conversational"),
        ("thanks, that's helpful",     {"history": [{"user": "x"}]}, "conversational"),
        ("that number looks wrong",    {"history": [{"user": "x"}]}, "clarification_required"),
        ("show me the data",           {},                   "clarification_required"),
        ("do the same again",          {},                   "clarification_required"),
    ]
    for question, extra, expected in probes:
        case = {"id": "P", "question": question,
                "previous_result": {"available": False}, **extra}
        decision = front_end_decision(case)
        assert decision is not None, f"{question!r} reached the classifier"
        assert decision["route"] == expected, (
            f"{question!r}: front end said {decision['route']}, expected {expected}"
        )


def test_the_front_end_does_not_swallow_real_questions():
    """
    The mirror risk, and the more dangerous one. Every detector in
    intent/deterministic.py is whole-message for this reason: a false positive
    silently routes a real question somewhere wrong, while a miss only costs one
    classifier call.
    """
    for question in (
        "hi, how many employees joined in 2023?",
        "thanks, now show me the totals",
        "that is wrong, I meant 2022",
        "show me the data for 2023",
        "how many employees joined in 2023?",
    ):
        case = {"id": "P", "question": question,
                "history": [{"user": "previous question"}],
                "previous_result": {"available": False}}
        assert front_end_decision(case) is None, (
            f"the front end claimed {question!r}; it must reach the classifier"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Tier 2 — the live accuracy floor.
# ─────────────────────────────────────────────────────────────────────────────

def _infra_available() -> bool:
    try:
        import psycopg2  # noqa: F401

        from app.core.config import settings

        dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
        conn = psycopg2.connect(dsn, connect_timeout=3)
        conn.close()
        return True
    except Exception:
        return False


requires_gate = pytest.mark.skipif(
    os.getenv("RUN_INTENT_GATE") != "1" or not _infra_available(),
    reason="set RUN_INTENT_GATE=1 with the metadata DB and Ollama reachable "
           "(~4-5 minutes; ~30x this suite's total runtime)",
)


@pytest.fixture(scope="module")
def replayed():
    """
    ONE replay of the gold set, shared by every tier-2 test.

    Module-scoped deliberately: each test asserting its own concern is worth
    having, but each re-running 65 classifications is not — that would make the
    gate ~9 minutes instead of ~4.5 for no extra coverage.

    A DEDICATED ENGINE, not app.db.session.AsyncSessionLocal. That module-level
    engine binds to the first event loop that touches it and is disposed when that
    loop closes, so a second asyncio.run() elsewhere in the suite dies with "Event
    loop is closed". That exact failure already happened here: a live test using
    the shared engine left tests/test_retrieval_quality.py's recall gate SKIPPING —
    a green suite with the real measurement silently switched off.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.core.config import settings

    cases = _cases()

    async def measure():
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        Session = async_sessionmaker(engine, expire_on_commit=False)
        try:
            records = []
            async with Session() as db:
                for case in cases:
                    records.append(await replay(
                        case, variant="structured", tenant_id="InsightX", db=db,
                    ))
            return records
        finally:
            await engine.dispose()

    try:
        return asyncio.run(measure())
    except Exception as exc:                     # Ollama down, model missing, ...
        pytest.skip(f"intent classification unavailable: {type(exc).__name__}: {exc}")


@requires_gate
def test_structured_intent_accuracy_on_the_gold_set(replayed):
    """
    Runs the REAL classification path — eval.intent_runner.replay(), the same
    function the CLI uses — so this measures what production would do in active
    mode, not a parallel implementation.
    """
    records = replayed
    sc = score(records)
    print(
        f"\n  cases {sc['cases']}"
        f" · route {sc['route_accuracy']:.1%}"
        f" · macro-F1 {sc['route_macro_f1']:.1%}"
        f" · relation {sc['relation_accuracy']:.1%}"
        f" · result-op {sc['result_operation_accuracy']:.1%}"
        f" · escalated {sc['escalation_rate']:.1%}"
        f" · p95 {sc['latency_ms']['p95']:.0f}ms"
    )
    wrong = [
        f"{r['id']}({r['expected']['route']}->{r['predicted'].get('route')})"
        for r in records
        if r["predicted"].get("route") != r["expected"]["route"]
    ]
    if wrong:
        print("  route errors:", ", ".join(wrong))

    # Every model output must be schema-valid; the contract is schema-constrained,
    # so an invalid one means the model or the schema changed underneath us.
    assert sc["valid_output_rate"] == 1.0, (
        f"valid output rate {sc['valid_output_rate']:.1%} — the contract schema "
        "and the model disagree"
    )
    assert sc["route_accuracy"] >= MIN_ROUTE_ACCURACY, (
        f"route accuracy fell to {sc['route_accuracy']:.1%} "
        f"(floor {MIN_ROUTE_ACCURACY:.0%}). Errors: {wrong}"
    )
    assert sc["route_macro_f1"] >= MIN_ROUTE_MACRO_F1, (
        f"macro-F1 fell to {sc['route_macro_f1']:.1%} "
        f"(floor {MIN_ROUTE_MACRO_F1:.0%}) — a whole route may have collapsed "
        f"while overall accuracy held. Per-route: {sc['per_route']}"
    )
    assert sc["relation_accuracy"] >= MIN_RELATION_ACCURACY, (
        f"relation accuracy fell to {sc['relation_accuracy']:.1%} "
        f"(floor {MIN_RELATION_ACCURACY:.0%}). relation gates context_policy and "
        "table_selector's topic-aware retrieval, so this is not cosmetic."
    )


@requires_gate
def test_the_latency_budget_is_not_being_exceeded(replayed):
    """
    The historical 12s budget was close to a measured p95 of ~10s and later
    cancelled a valid follow-up that replayed in 17.2s. The budget is now
    configurable with a 30s default. A timeout does not fail loudly: it
    becomes a clarification the user did not need, which reads as the assistant
    being obtuse. Asserted separately from accuracy so a latency regression is
    reported as one and not blamed on the model's judgement.
    """
    from app.core.config import settings

    sc = score(replayed)
    budget_ms = settings.intent_timeout_seconds * 1000
    p95 = sc["latency_ms"]["p95"]
    print(f"\n  p50 {sc['latency_ms']['p50']:.0f}ms · p95 {p95:.0f}ms "
          f"· budget {budget_ms:.0f}ms · escalated {sc['escalation_rate']:.1%}")
    assert p95 < budget_ms, (
        f"p95 {p95:.0f}ms has reached the {budget_ms:.0f}ms classifier budget; "
        "turns are timing out into clarifications"
    )
