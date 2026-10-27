"""
tests/test_intent_result_mismatch_guard.py
───────────────────────────────────────────
Can the stored result answer this follow-up AT ALL?

This is the dangerous direction of misroute. Reusing a result that cannot answer
the question returns a confident number computed from the wrong rows, raises
nothing, and logs nothing. The opposite mistake — re-querying when a stored
result would have served — costs one query and still returns the right answer.

MEASURED on eval/datasets/intent_gold.jsonl, structured variant:

    C041  "how many employees are there in total?"   stored columns ["HOLIDAYS"]
          from "How many holidays were there in March 2023?" — a different
          subject, so no reading of those rows answers it.
    C037  "same for the whole year"                  stored columns ["LATE"]
          from "How many late arrivals in May 2023?" — same subject, different
          PERIOD. One month cannot yield a year.

Route accuracy 92.3% -> 95.4%, macro-F1 93.8% -> 95.8%.

WHY TWO SIGNALS AND A REASON STRING
───────────────────────────────────
Neither case is visible to the other's check. C037 names no noun at all, so a
subject comparison sees nothing; C041's period is unchanged, so a period
comparison sees nothing. Period is tested FIRST because it is the narrower
signal — a message naming a new month or year wants different data whatever else
it says — and reporting "column_mismatch" there would point a reader at the wrong
thing.

WHAT MUST NEVER FIRE
────────────────────
A question made only of result meta-vocabulary — "how many rows did that
return?", "only the top 10 please", "sort them descending" — names no subject to
compare. The guard returns None there rather than guessing, because those are
answerable from any stored result and rerouting them would undo the whole point
of keeping one.
"""
from __future__ import annotations

import pytest

from app.modules.nl_query.intent.classifier import normalize
from app.modules.nl_query.intent.contract import IntentContract
from app.modules.nl_query.intent.deterministic import (
    periods_named,
    result_cannot_answer,
    subject_words,
)
from app.modules.nl_query.intent.history import PreviousResultMeta


def _reuse(**over) -> IntentContract:
    base = dict(route="previous_result_action", relation="continuation",
                result_operation="answer", requires_clarification=False)
    base.update(over)
    return IntentContract(**base)


# ── the two measured failures ───────────────────────────────────────────────

def test_C041_a_different_subject_is_a_column_mismatch():
    assert result_cannot_answer(
        "how many employees are there in total?",
        columns=["HOLIDAYS"],
        previous_question="How many holidays were there in March 2023?",
    ) == "column_mismatch"


def test_C037_a_different_period_is_a_period_change():
    assert result_cannot_answer(
        "same for the whole year",
        columns=["LATE"],
        previous_question="How many late arrivals in May 2023?",
    ) == "period_change"


def test_there_does_not_count_as_a_subject():
    """
    Measured: without "there" in the stopword set, C041's "are there" matched
    "were there in March" in the previous question and the guard silently did not
    fire. A stopword omission here is a wrong answer, not a style issue.
    """
    assert "there" not in subject_words("how many employees are there in total?")
    assert subject_words("how many employees are there in total?") == {"employees"}


# ── what must never fire ────────────────────────────────────────────────────

# Each triple is a REAL case from eval/datasets/intent_gold.jsonl, with its own
# columns and its own preceding question. An earlier version of this test reused
# one column set for all five, which made "sort them by present days descending"
# look like a mismatch purely because the fixture had the wrong columns - the
# guard was right and the test was wrong.
@pytest.mark.parametrize("question, columns, previous_question", [
    ("how many rows did that return?",
     ["DIVISION_NAME", "EMPLOYEE_COUNT"], "List each division with its employee count."),
    ("only the top 10 please",
     ["DIVISION_NAME", "EMPLOYEE_COUNT"], "Rank divisions by their employee count."),
    ("sort them by present days descending",
     ["PYEMPNAM", "PRESENT_DAYS"],
     "Which employees who joined in 2021 had more than 100 present days?"),
    ("which one has the most?",
     ["DIVISION_NAME", "EMPLOYEE_COUNT"], "List each division with its employee count."),
    ("which ones had more than 5?",
     ["DIVISION_NAME", "APPLICATIONS"],
     "Show leave applications by division for April 2023."),
])
def test_a_follow_up_the_stored_result_can_answer_is_left_alone(
    question, columns, previous_question,
):
    assert result_cannot_answer(
        question, columns=columns, previous_question=previous_question,
    ) is None


def test_a_matching_subject_passes_on_a_four_character_prefix():
    """No stemmer: "employees" reaches "employee" and "divisions" reaches
    "division" on a four-character prefix, which is why both of these pass."""
    assert result_cannot_answer(
        "which divisions have the most employees?",
        columns=["DIVISION_NAME", "EMPLOYEE_COUNT"],
        previous_question="List each division with its employee count.",
    ) is None


def test_an_unchanged_period_is_not_a_change():
    assert result_cannot_answer(
        "which division had the most in May 2023?",
        columns=["DIVISION_NAME", "LATE"],
        previous_question="Show late arrivals by division for May 2023.",
    ) is None


def test_periods_named_finds_months_years_and_phrases():
    assert periods_named("in May 2023") == {"may", "2023"}
    assert periods_named("for the whole year") == {"whole year"}
    assert periods_named("no period here") == set()
    # Must not match inside a longer word.
    assert periods_named("maybe") == set()
    assert periods_named("decimal") == set()


# ── the guard inside normalize() ────────────────────────────────────────────

def test_the_guard_reroutes_a_mismatched_reuse_to_sql():
    meta = PreviousResultMeta(available=True, row_count=1, columns=("HOLIDAYS",))
    out, notes = normalize(
        _reuse(), has_history=True, previous_result=meta,
        question="how many employees are there in total?",
        previous_question="How many holidays were there in March 2023?",
    )
    assert out.route == "sql_query"
    assert out.result_operation is None
    assert "answer_column_mismatch_rerouted_to_sql" in notes


def test_only_the_answer_operation_is_guarded():
    """A chart re-render or an export acts on the stored rows whatever they
    contain — rerouting those would rebuild something already in hand."""
    meta = PreviousResultMeta(available=True, row_count=78, columns=("HOLIDAYS",))
    for op in ("rerender", "export"):
        out, notes = normalize(
            _reuse(result_operation=op), has_history=True, previous_result=meta,
            question="how many employees are there in total?",
            previous_question="How many holidays were there in March 2023?",
        )
        assert out.route == "previous_result_action", op
        assert not [n for n in notes if "rerouted_to_sql" in n], op


def test_the_two_reroute_guards_never_both_fire():
    """
    One turn must not append two contradictory notes for the same decision. The
    row_count guard runs first; this one is skipped when it already rerouted.
    """
    meta = PreviousResultMeta(available=True, row_count=1, columns=("HOLIDAYS",))
    out, notes = normalize(
        _reuse(), has_history=True, previous_result=meta,
        question="list them all",
        previous_question="How many holidays were there in March 2023?",
    )
    assert out.route == "sql_query"
    reroutes = [n for n in notes if n.endswith("_rerouted_to_sql")]
    assert len(reroutes) == 1, reroutes


def test_a_dependent_relation_survives_the_reroute():
    """relation decides what history SQL generation may see (context_policy), so
    the reroute must keep a dependent label as it is. `correction` is the probe
    because it differs from the reroute's own fallback (`follow_up`): if the
    guard recomputed the relation, this is the label that would visibly change."""
    meta = PreviousResultMeta(available=True, row_count=12, columns=("LATE",))
    out, _ = normalize(
        _reuse(relation="correction"), has_history=True, previous_result=meta,
        question="same for the whole year",
        previous_question="How many late arrivals in May 2023?",
    )
    assert out.route == "sql_query"
    assert out.relation == "correction"


def test_without_a_previous_question_only_the_columns_are_compared():
    """Fewer signals, never a wrong one: the caller may not have the previous
    question, and the guard degrades rather than guessing."""
    meta = PreviousResultMeta(available=True, row_count=1, columns=("HOLIDAYS",))
    out, notes = normalize(
        _reuse(), has_history=True, previous_result=meta,
        question="how many employees?",
    )
    assert out.route == "sql_query"
    assert "answer_column_mismatch_rerouted_to_sql" in notes


def test_the_classifier_derives_the_previous_question_from_messages():
    import inspect

    from app.modules.nl_query.intent import classifier as C

    src = inspect.getsource(C.classify_turn)
    assert "previous_question" in src
    assert "isinstance(_m, HumanMessage)" in src
    # Both normalize() call sites must receive it, or the verifier path loses it.
    assert src.count("previous_question=previous_question") == 2
