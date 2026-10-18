"""
tests/test_filter_carryover.py
───────────────────────────────
A refinement must not silently drop a filter it was not asked to drop.

THE MEASURED DEFECT
───────────────────
Real two-turn conversation, run through the live pipeline:

    T1  "How many late arrivals were recorded in May 2023?"
        WHERE PYLATEFL = 1 AND EXTRACT(YEAR FROM PYATNDTE) = 2023
                           AND EXTRACT(MONTH FROM PYATNDTE) = 5
    T2  "and in June?"
        WHERE PYLATEFL = 1 AND EXTRACT(MONTH FROM PYATNDTE) = 6      -> 3,916

The month moved and the YEAR predicate vanished, so it counted every June in the
table. The narrative reported it as June's figure: "3,916 late arrivals in June".
No error, no warning, a badly wrong number stated as fact.

Measured rate: 1 of 6 judgeable refinements — and NON-DETERMINISTIC. The holidays
pair dropped the year on one run and kept it on another.

NOT A CONTEXT DEFECT
────────────────────
format_conversation_history() renders the previous SQL into the prompt verbatim,
and sql_history_for() scoped the history correctly for a refinement. The model had
the right statement in front of it and dropped a conjunct while editing it. So the
fix is not more context — it is checking the edit.

WHY DETERMINISTIC AND NOT THE LLM CRITIC
────────────────────────────────────────
The LLM critic's single most frequent complaint was literally "MISSING FILTERS",
and it measured NET HARMFUL (+25 points from disabling it) because it guessed from
the question text alone and cried wolf on correct queries. Here BOTH statements
exist, so "did this predicate survive?" is arithmetic over two parse trees. The
check therefore lives beside the Cartesian check, which runs even when the LLM
critic is switched off.

THE KEY DISTINCTION
───────────────────
It keys on the COLUMN, never the value. A refinement is SUPPOSED to change 2023 to
2022. A column that had a predicate and now has none is the defect; a column whose
value changed is the feature. An earlier throwaway probe keyed on literals and
reported 4 of 8 — three of those were the changed value, i.e. correct behaviour.
"""
from __future__ import annotations

import inspect

import pytest

from app.modules.nl_query.sql_validator import dropped_filters, where_bindings

# Verbatim from the probe run — the best test data available.
LATE_MAY = (
    'SELECT COUNT(*) AS "late_arrivals_may_2023" FROM ORBHRM."PYATNYER" '
    'WHERE "PYLATEFL" = 1 AND EXTRACT(YEAR FROM "PYATNDTE") = 2023 '
    'AND EXTRACT(MONTH FROM "PYATNDTE") = 5'
)
LATE_JUNE_BROKEN = (
    'SELECT COUNT(*) AS "late_arrivals_june" FROM ORBHRM."PYATNYER" '
    'WHERE "PYLATEFL" = 1 AND EXTRACT(MONTH FROM "PYATNDTE") = 6'
)
LATE_JUNE_FIXED = (
    'SELECT COUNT(*) AS "late_arrivals_june" FROM ORBHRM."PYATNYER" '
    'WHERE "PYLATEFL" = 1 AND EXTRACT(YEAR FROM "PYATNDTE") = 2023 '
    'AND EXTRACT(MONTH FROM "PYATNDTE") = 6'
)
HOL_MARCH = ('SELECT COUNT(*) FROM ORBHRM."PYHOLTAB" '
             'WHERE EXTRACT(YEAR FROM "PYHOLDTE") = 2023 '
             'AND EXTRACT(MONTH FROM "PYHOLDTE") = 3')
HOL_APRIL = ('SELECT COUNT(*) AS "april_holiday_count" FROM ORBHRM."PYHOLTAB" '
             'WHERE EXTRACT(YEAR FROM "PYHOLDTE") = 2023 '
             'AND EXTRACT(MONTH FROM "PYHOLDTE") = 4')
JOINED_2021 = ('SELECT COUNT(DISTINCT "PYEMPCDE") FROM ORBHRM."PYEMPMAS" '
               'WHERE EXTRACT(YEAR FROM "PYJOINDT") = 2021')
JOINED_2022 = ('SELECT COUNT(DISTINCT "PYEMPCDE") FROM ORBHRM."PYEMPMAS" '
               'WHERE EXTRACT(YEAR FROM "PYJOINDT") = 2022')


# ── the measured defect ─────────────────────────────────────────────────────

def test_the_measured_defect_is_caught():
    lost = dropped_filters(LATE_MAY, LATE_JUNE_BROKEN, "and in June?")
    assert lost == ["PYATNDTE:YEAR = 2023"]


def test_the_corrected_query_passes():
    assert dropped_filters(LATE_MAY, LATE_JUNE_FIXED, "and in June?") == []


# ── what must NOT be flagged ────────────────────────────────────────────────

def test_a_changed_value_is_not_a_dropped_filter():
    """
    The whole point of a refinement. An earlier literal-keyed probe called this a
    drop and reported a rate three times too high.
    """
    assert dropped_filters(HOL_MARCH, HOL_APRIL, "and in April?") == []
    assert dropped_filters(JOINED_2021, JOINED_2022, "no I meant 2022") == []


@pytest.mark.parametrize("follow_up", [
    "and in June across all years",
    "June, any year",
    "how about June regardless of year",
    "June for every year",
    "ignore the year, just June",
])
def test_an_explicit_widening_is_honoured(follow_up):
    """The user asking for the filter to go is not the model losing it."""
    assert dropped_filters(LATE_MAY, LATE_JUNE_BROKEN, follow_up) == []


def test_naming_the_column_excuses_the_drop():
    assert dropped_filters(LATE_MAY, LATE_JUNE_BROKEN, "drop PYATNDTE and show June") == []


def test_naming_the_value_excuses_the_drop():
    assert dropped_filters(LATE_MAY, LATE_JUNE_BROKEN, "June, not just 2023") == []


# ── fail open, always ───────────────────────────────────────────────────────

@pytest.mark.parametrize("prev, new", [
    ("", LATE_JUNE_BROKEN),
    (LATE_MAY, ""),
    ("SELECT ??? FROM", LATE_JUNE_BROKEN),
    (LATE_MAY, "SELECT FETCH FIRST ???"),
])
def test_uncertainty_never_raises_an_alarm(prev, new):
    """
    A false alarm costs one regeneration; silence on a genuine drop is a wrong
    number presented as fact. But an UNPARSEABLE statement says nothing either
    way, so the check must stay quiet rather than guess — two of the eight probe
    pairs could not be parsed by sqlglot at all.
    """
    assert dropped_filters(prev, new, "and in June?") == []


def test_a_different_table_disables_the_comparison():
    """A refinement that changes the tables is a different question; comparing
    its predicates against the previous one's would invent a defect."""
    other = ('SELECT COUNT(*) FROM ORBHRM."PYHOLTAB" '
             'WHERE EXTRACT(MONTH FROM "PYHOLDTE") = 6')
    assert dropped_filters(LATE_MAY, other, "and holidays in June?") == []


# ── the binding extractor ───────────────────────────────────────────────────

def test_extract_part_is_part_of_the_key():
    """
    YEAR and MONTH on one column are different filters. Without the part in the
    key, changing the month would look like the year surviving.
    """
    b = where_bindings(LATE_MAY)
    assert b == {"PYLATEFL": {"1"},
                 "PYATNDTE:YEAR": {"2023"},
                 "PYATNDTE:MONTH": {"5"}}


def test_unparseable_sql_yields_none_not_an_empty_dict():
    """None means 'cannot tell'; {} would mean 'no filters', and the two must not
    be confused — the second would report every previous filter as dropped."""
    assert where_bindings("SELECT ??? FROM") is None


# ── wiring ──────────────────────────────────────────────────────────────────

def test_the_check_runs_even_when_the_llm_critic_is_disabled():
    """
    It sits beside the Cartesian check, ahead of the semantic_critic_enabled
    gate. The LLM critic is off by measurement; this check must not be.

    Lives in _review() (shared by semantic_critic_node's first pass and the
    B3 verification pass), not semantic_critic_node itself — that split
    happened after this check was first written; see
    test_it_shares_the_critic_retry_budget for the bug that caused.
    """
    from app.modules.nl_query.agent.nodes import semantic_critic

    src = inspect.getsource(semantic_critic._review)
    assert src.index("dropped_filters(") < src.index("settings.semantic_critic_enabled")


def test_it_only_runs_on_a_dependent_turn():
    """A new topic has no filters to carry over, and comparing against an
    unrelated question's query would invent a defect."""
    from app.modules.nl_query.agent.nodes import semantic_critic

    src = inspect.getsource(semantic_critic._previous_turn_sql)
    assert "DEPENDENT_RELATIONS" in src


@pytest.mark.asyncio
async def test_it_shares_the_critic_retry_budget(monkeypatch):
    """
    MAX_CRITIC_RETRIES=1, so a regeneration that still drops the filter is
    accepted rather than looping a second time.

    Exercises this behaviourally rather than by introspecting source text:
    _review() has no `retries` local of its own (it is shared by the first
    pass AND the B3 verification pass, which checks its own separate budget)
    — a dropped-filter check written to read a bare `retries` name, or to
    return a raw dict instead of _review()'s (verdict, issues, feedback)
    contract, both raised at runtime on every follow-up turn with a previous
    SQL statement. This test would have caught either.
    """
    from langchain_core.messages import AIMessage, HumanMessage

    from app.core.config import settings
    from app.modules.nl_query.agent.nodes.semantic_critic import semantic_critic_node

    monkeypatch.setattr(settings, "semantic_critic_enabled", False)
    base_state = {
        "generated_sql": LATE_JUNE_BROKEN,
        "question": "and in June?",
        "relation": "refinement",
        "db_config": {"engine": "oracle"},
        "messages": [
            HumanMessage(content="How many late arrivals were recorded in May 2023?"),
            AIMessage(content="There were 412.", additional_kwargs={"sql": LATE_MAY}),
        ],
    }

    # First pass: budget not yet spent -> reviewed, fails, retry requested.
    first = await semantic_critic_node(
        {**base_state, "critic_retry_count": 0},
        {"configurable": {"db": None}},
    )
    assert first["critic_verdict"] == "fail"
    assert first["critic_retry_count"] == 1

    # Second pass: budget spent (critic_retry_count == MAX_CRITIC_RETRIES) and
    # the regenerated SQL STILL drops the filter. Must not request a third
    # attempt — critic_reverify_enabled defaults on, so this is the bounded
    # B3 re-check (fail_final, no feedback -> execute anyway), never a loop.
    second = await semantic_critic_node(
        {**base_state, "critic_retry_count": 1, "critic_verify_count": 0},
        {"configurable": {"db": None}},
    )
    assert second["critic_verdict"] != "fail"
    assert "critic_feedback" not in second


# ── the node, end to end, with the LLM critic OFF ───────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("sql, relation, expect_fail", [
    (LATE_JUNE_BROKEN, "refinement", True),    # the measured defect
    (LATE_JUNE_FIXED,  "refinement", False),   # corrected -> no alarm
    (LATE_JUNE_BROKEN, "new_topic",  False),   # nothing to carry over
    (LATE_JUNE_BROKEN, "",           False),   # legacy/shadow: no relation at all
])
async def test_the_node_catches_it_without_the_llm_critic(monkeypatch, sql, relation, expect_fail):
    """
    The LLM critic is disabled by measurement, so this check has to fire without
    it. db=None proves no database call happens on this path - it is pure parse
    comparison.
    """
    from langchain_core.messages import AIMessage, HumanMessage

    from app.core.config import settings
    from app.modules.nl_query.agent.nodes.semantic_critic import semantic_critic_node

    monkeypatch.setattr(settings, "semantic_critic_enabled", False)
    state = {
        "generated_sql": sql,
        "question": "and in June?",
        "relation": relation,
        "db_config": {"engine": "oracle"},
        "critic_retry_count": 0,
        "messages": [
            HumanMessage(content="How many late arrivals were recorded in May 2023?"),
            AIMessage(content="There were 412.", additional_kwargs={"sql": LATE_MAY}),
        ],
    }
    out = await semantic_critic_node(state, {"configurable": {"db": None}})
    if expect_fail:
        assert out["critic_verdict"] == "fail"
        assert "PYATNDTE:YEAR = 2023" in out["critic_issues"][0]
        assert "must be kept" in out["critic_feedback"]
        assert out["critic_retry_count"] == 1
    else:
        assert out["critic_verdict"] != "fail"
        assert not out.get("critic_issues")


@pytest.mark.asyncio
async def test_the_feedback_names_the_filter_so_the_retry_can_act(monkeypatch):
    """
    A retry hint saying "something is missing" gives the model nothing to fix.
    That was the LLM critic's failure mode: vague complaints that spent a
    regeneration and supplied no usable guidance.
    """
    from langchain_core.messages import AIMessage, HumanMessage

    from app.core.config import settings
    from app.modules.nl_query.agent.nodes.semantic_critic import semantic_critic_node

    monkeypatch.setattr(settings, "semantic_critic_enabled", False)
    out = await semantic_critic_node({
        "generated_sql": LATE_JUNE_BROKEN, "question": "and in June?",
        "relation": "refinement", "db_config": {"engine": "oracle"},
        "critic_retry_count": 0,
        "messages": [
            HumanMessage(content="How many late arrivals were recorded in May 2023?"),
            AIMessage(content="412.", additional_kwargs={"sql": LATE_MAY}),
        ],
    }, {"configurable": {"db": None}})
    fb = out["critic_feedback"]
    assert "PYATNDTE:YEAR" in fb and "2023" in fb
    assert "Change only what the user asked to change" in fb
